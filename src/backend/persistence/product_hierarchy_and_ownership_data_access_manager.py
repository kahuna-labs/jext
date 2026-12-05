from __future__ import annotations

import base64
import hmac
import json
import secrets
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, TypeAlias, TypedDict, cast

from sqlalchemy import bindparam, text
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

from backend.contracts.json_values import JsonValue
from backend.domain.categories import (
    ProductHorizonServerCategory,
    TaskWorkflowServerCategory,
)
from backend.domain.product import (
    EpicPriorityPlacementServerRecord,
    InitiativePlanningLaneServerRecord,
    OwnedProductPlanningServerRecord,
    ProductPersonaSelectionServerRecord,
    StoryPlanningIntentServerRecord,
    TaskDeliveryExecutionServerRecord,
)
from backend.domain.state_machines import TaskCompletionServerStateMachine

if TYPE_CHECKING:
    from backend.api.account_administration_controller import (
        ProductAdministrationChange,
        ProductAdministrationResult,
    )
    from backend.api.product_backlog_controller import (
        ProductContentChange,
        ProductContentResult,
        SplitResult,
        SplitResultInput,
    )
    from backend.api.product_organization_controller import (
        PlacementChange,
        PlacementResult,
    )
    from backend.persistence.sql_alchemy_persistence_boundary import (
        SqlAlchemyPersistenceBoundary,
    )

__all__ = ["ProductHierarchyAndOwnershipDataAccessManager"]

_ObjectType: TypeAlias = Literal["initiative", "epic", "story", "task"]
_HierarchyRecord: TypeAlias = (
    InitiativePlanningLaneServerRecord
    | EpicPriorityPlacementServerRecord
    | StoryPlanningIntentServerRecord
    | TaskDeliveryExecutionServerRecord
)
# False is a confirmed denial. Unavailable decisions must raise rather than
# silently turn an incomplete authorized result into an empty match set.
_FilterDisclosure: TypeAlias = Callable[[_HierarchyRecord, Mapping[str, str]], bool]


class _InitiativeOrderItem(TypedDict):
    id: str
    revision: int


class InitiativeOrderResult(TypedDict):
    """Persistence result; the controller adds committed activity metadata."""

    direction: Literal["up", "down"]
    initiatives: list[_InitiativeOrderItem]
    affectedObjectIds: list[str]


@dataclass(frozen=True)
class HierarchyBranchPage:
    records: list[_HierarchyRecord]
    personas: tuple[ProductPersonaSelectionServerRecord, ...]
    continuation: str | None


@dataclass(frozen=True)
class PlanningHierarchyPage:
    records: tuple[InitiativePlanningLaneServerRecord | EpicPriorityPlacementServerRecord | StoryPlanningIntentServerRecord, ...]
    continuation: str | None
    complete: bool


@dataclass(frozen=True)
class ProductHierarchyTaskPointInput:
    workspace_id: str
    product_id: str
    initiative_id: str
    epic_id: str
    story_id: str
    task_id: str
    story_points: float | None
    task_revision: int


@dataclass(frozen=True)
class SecurityItemRelationships:
    """Canonical item ancestry and its explicitly recorded delivery links."""

    ancestors: frozenset[str]
    kind: _ObjectType
    product_id: str
    parent_kind: Literal["product", "initiative", "epic", "story"]
    parent_id: str
    project_ids: frozenset[str]
    sprint_team_ids: frozenset[str]
    proposal_project_ids: frozenset[str]
    admitted_project_ids: frozenset[str]
    open_admitted_project_ids: frozenset[str]


_PlacementRecord: TypeAlias = EpicPriorityPlacementServerRecord | StoryPlanningIntentServerRecord


@dataclass(frozen=True)
class PlacementSiblingGroup:
    parent_id: str
    horizon: ProductHorizonServerCategory
    records: tuple[_PlacementRecord, ...]


@dataclass(frozen=True)
class PlacementSnapshot:
    object_type: Literal["epic", "story"]
    sources: tuple[_PlacementRecord, ...]
    destination: InitiativePlanningLaneServerRecord | EpicPriorityPlacementServerRecord
    before: _PlacementRecord | None
    groups: tuple[PlacementSiblingGroup, ...]


@dataclass(frozen=True)
class SearchHierarchyCandidates:
    products: tuple[OwnedProductPlanningServerRecord, ...]
    initiatives: tuple[InitiativePlanningLaneServerRecord, ...]
    epics: tuple[EpicPriorityPlacementServerRecord, ...]
    stories: tuple[StoryPlanningIntentServerRecord, ...]
    tasks: tuple[TaskDeliveryExecutionServerRecord, ...]


@dataclass(frozen=True)
class DeliveryObjects:
    stories: tuple[StoryPlanningIntentServerRecord, ...]
    tasks: tuple[TaskDeliveryExecutionServerRecord, ...]


@dataclass(frozen=True)
class OwnerAssociationRow:
    association_id: str
    association_revision: int
    workspace_id: str
    product_id: str
    account_id: str
    username: str
    account_revision: int


@dataclass(frozen=True)
class DeleteBranchResult:
    object_type: _ObjectType
    object_id: str
    product_id: str
    parent_type: Literal["product", "initiative", "epic", "story"]
    parent_id: str


@dataclass(frozen=True)
class ProductBranchMutationFacts:
    records: tuple[_HierarchyRecord, ...]
    protected: bool


_OBJECT_QUERIES: dict[_ObjectType, str] = {
    "initiative": (
        "SELECT o.* FROM initiatives AS o "
        "JOIN products AS p ON p.id = o.product_id "
    ),
    "epic": (
        "SELECT o.* FROM epics AS o "
        "JOIN products AS p ON p.id = o.product_id "
    ),
    "story": (
        "SELECT o.* FROM stories AS o "
        "JOIN products AS p ON p.id = o.product_id "
    ),
    "task": (
        "SELECT o.* FROM tasks AS o "
        "JOIN stories AS story ON story.id = o.story_id "
        "JOIN products AS p ON p.id = story.product_id "
    ),
}

_TREE_CTE = """
WITH RECURSIVE
nodes(object_type, object_id, parent_type, parent_id, horizon, rank) AS (
    SELECT 'initiative', i.id, 'product', i.product_id, NULL, i.rank
    FROM initiatives AS i
    JOIN products AS p ON p.id = i.product_id
    WHERE p.workspace_id = :workspace_id AND p.id = :product_id
    UNION ALL
    SELECT 'epic', e.id, 'initiative', e.initiative_id, e.horizon, e.rank
    FROM epics AS e
    JOIN products AS p ON p.id = e.product_id
    WHERE p.workspace_id = :workspace_id AND p.id = :product_id
    UNION ALL
    SELECT 'story', s.id, 'epic', s.epic_id, s.horizon, s.rank
    FROM stories AS s
    JOIN products AS p ON p.id = s.product_id
    WHERE p.workspace_id = :workspace_id AND p.id = :product_id
    UNION ALL
    SELECT 'task', t.id, 'story', t.story_id, NULL, NULL
    FROM tasks AS t
    JOIN stories AS s ON s.id = t.story_id
    JOIN products AS p ON p.id = s.product_id
    WHERE p.workspace_id = :workspace_id AND p.id = :product_id
),
ranked AS (
    SELECT nodes.*,
           row_number() OVER (
               PARTITION BY parent_type, parent_id
               ORDER BY CASE horizon
                   WHEN 'now' THEN 0 WHEN 'next' THEN 1
                   WHEN 'later' THEN 2 WHEN 'done' THEN 3 ELSE 0 END,
                   rank IS NULL, rank, object_id
           ) AS sibling_number
    FROM nodes
),
tree(object_type, object_id, path) AS (
    SELECT object_type, object_id, printf('%020d', sibling_number)
    FROM ranked
    WHERE parent_type = 'product' AND parent_id = :product_id
    UNION ALL
    SELECT child.object_type, child.object_id,
           tree.path || '/' || printf('%020d', child.sibling_number)
    FROM ranked AS child
    JOIN tree ON child.parent_type = tree.object_type
             AND child.parent_id = tree.object_id
)
"""


def _record(object_type: _ObjectType, row: RowMapping) -> _HierarchyRecord:
    if object_type == "initiative":
        return InitiativePlanningLaneServerRecord(
            id=row["id"],
            product_id=row["product_id"],
            title=row["title"],
            description=row["description"],
            notes=row["notes"],
            rank=row["rank"],
            revision=row["revision"],
        )
    if object_type == "epic":
        return EpicPriorityPlacementServerRecord(
            id=row["id"],
            product_id=row["product_id"],
            initiative_id=row["initiative_id"],
            default_project_id=row["default_project_id"],
            work_key=row["work_key"],
            title=row["title"],
            description=row["description"],
            business_value=row["business_value"],
            horizon=ProductHorizonServerCategory(row["horizon"]),
            rank=row["rank"],
            revision=row["revision"],
        )
    if object_type == "story":
        return StoryPlanningIntentServerRecord(
            id=row["id"],
            product_id=row["product_id"],
            epic_id=row["epic_id"],
            default_project_id=row["default_project_id"],
            persona_id=row["persona_id"],
            work_key=row["work_key"],
            title=row["title"],
            narrative=row["narrative"],
            description=row["description"],
            acceptance_criteria=row["acceptance_criteria"],
            horizon=ProductHorizonServerCategory(row["horizon"]),
            rank=row["rank"],
            product_complete=bool(row["product_complete"]),
            provisional_points=row["provisional_points"],
            revision=row["revision"],
        )
    return _task(row)


def _task(row: RowMapping) -> TaskDeliveryExecutionServerRecord:
    return TaskDeliveryExecutionServerRecord(
        id=row["id"],
        story_id=row["story_id"],
        work_key=row["work_key"],
        title=row["title"],
        description=row["description"],
        completion_criteria=row["completion_criteria"],
        story_points=row["story_points"],
        execution=TaskCompletionServerStateMachine(
            workflow_status=TaskWorkflowServerCategory(row["workflow_status"]),
            completion_percentage=row["completion_percentage"],
            completed=bool(row["completed"]),
        ),
        owner_id=row["owner_id"],
        blocked=bool(row["blocked"]),
        reassignment_pending=bool(row["reassignment_pending"]),
        reassignment_original_owner_id=row["reassignment_original_owner_id"],
        revision=row["revision"],
    )


def _persona(row: RowMapping) -> ProductPersonaSelectionServerRecord:
    attributes = json.loads(row["attributes"])
    if not isinstance(attributes, dict):
        raise ValueError("Persona attributes must be a JSON object")
    return ProductPersonaSelectionServerRecord(
        id=row["id"],
        product_id=row["product_id"],
        name=row["name"],
        description=row["description"],
        attributes=attributes,
        revision=row["revision"],
    )


def _require_string(value: JsonValue, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    return value


def _require_optional_string(value: JsonValue, field: str) -> str | None:
    if value is None:
        return None
    return _require_string(value, field)


def _require_number(value: JsonValue, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a number")
    return float(value)


def _require_bool(value: JsonValue, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{field} must be a boolean")
    return value


def _required_row(row: RowMapping | None, description: str) -> RowMapping:
    if row is None:
        raise LookupError(description)
    return row


def _cursor_encode(scope: list[str | None], path: str, key: bytes) -> str:
    data = json.dumps([scope, path], ensure_ascii=True, separators=(",", ":")).encode("utf-8")
    signature = hmac.digest(key, data, "sha256")
    return (
        base64.urlsafe_b64encode(data).decode("ascii").rstrip("=") + "." +
        base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
    )


def _cursor_decode(cursor: str, scope: list[str | None], key: bytes) -> str:
    try:
        payload_part, signature_part = cursor.split(".", 1)
        decoded = base64.b64decode(payload_part + "=" * (-len(payload_part) % 4), altchars=b"-_", validate=True)
        signature = base64.b64decode(signature_part + "=" * (-len(signature_part) % 4), altchars=b"-_", validate=True)
    except (ValueError, UnicodeEncodeError) as exc:
        raise ValueError("Invalid hierarchy continuation") from exc
    if not hmac.compare_digest(signature, hmac.digest(key, decoded, "sha256")):
        raise ValueError("Invalid hierarchy continuation signature")
    value = json.loads(decoded.decode("utf-8"))
    if (
        not isinstance(value, list)
        or len(value) != 2
        or value[0] != scope
        or not isinstance(value[1], str)
    ):
        raise ValueError("Hierarchy continuation does not match its originating scope")
    return value[1]


def _hierarchy_filters(filters: Mapping[str, JsonValue]) -> dict[str, str]:
    """Normalize the supported filters before matching or binding a cursor.

    The caller supplies current per-record field disclosure for matching;
    repository results are internal facts and still require projection.
    """
    if set(filters) - {"horizon", "search"}:
        raise ValueError("Unsupported hierarchy filter")
    normalized: dict[str, str] = {}
    if "horizon" in filters:
        horizon = filters["horizon"]
        if not isinstance(horizon, str) or horizon not in {item.value for item in ProductHorizonServerCategory}:
            raise ValueError("Invalid hierarchy horizon filter")
        normalized["horizon"] = horizon
    if "search" in filters:
        search = filters["search"]
        if not isinstance(search, str):
            raise ValueError("Invalid hierarchy search filter")
        # Empty search has the same scope as no search.
        if search.strip():
            normalized["search"] = search.strip().casefold()
    return normalized


def _matches_hierarchy_filters(
    record: _HierarchyRecord, filters: Mapping[str, str],
    field_disclosure: Callable[[_HierarchyRecord, str], bool] | None = None,
) -> bool:
    horizon = filters.get("horizon")
    if horizon is not None and (
        not isinstance(record, (EpicPriorityPlacementServerRecord, StoryPlanningIntentServerRecord))
        or (field_disclosure is not None and not field_disclosure(record, "horizon"))
        or record.horizon.value != horizon
    ):
        return False
    search = filters.get("search")
    if search is not None:
        values = [record.id]
        if field_disclosure is None or field_disclosure(record, "title"):
            values.append(record.title)
        if field_disclosure is None or field_disclosure(record, "workKey"):
            values.append(getattr(record, "work_key", ""))
        if not any(search in value.casefold() for value in values):
            return False
    return True


class ProductHierarchyAndOwnershipDataAccessManager:
    """Persistence operations run in the session supplied by their controller."""

    def __init__(self) -> None:
        # Matches the process-lifetime cursor key used by Sprint read pages.
        self._cursor_key = secrets.token_bytes(32)

    def readObject(
        self,
        session: Session,
        *,
        workspace_id: str,
        object_type: Literal["initiative", "epic", "story", "task"],
        object_id: str,
        product_id: str | None,
        project_id: str | None,
        sprint_id: str | None,
    ) -> _HierarchyRecord | None:
        # 
        sql = _OBJECT_QUERIES[object_type] + (
            "WHERE o.id = :object_id AND p.workspace_id = :workspace_id "
        )
        parameters: dict[str, object] = {
            "object_id": object_id,
            "workspace_id": workspace_id,
        }
        if product_id is not None:
            sql += "AND p.id = :product_id "
            parameters["product_id"] = product_id
        if project_id is not None:
            sql += (
                "AND EXISTS (SELECT 1 FROM projects AS pr "
                "WHERE pr.id = :project_id AND pr.workspace_id = p.workspace_id "
                "AND pr.product_id = p.id) "
            )
            parameters["project_id"] = project_id
        if sprint_id is not None:
            sql += (
                "AND EXISTS (SELECT 1 FROM sprints AS sp "
                "JOIN projects AS pr ON pr.id = sp.project_id "
                "AND pr.workspace_id = sp.workspace_id "
                "WHERE sp.id = :sprint_id AND sp.workspace_id = p.workspace_id "
                "AND pr.product_id = p.id "
            )
            if project_id is not None:
                sql += "AND pr.id = :project_id "
            sql += ") "
            parameters["sprint_id"] = sprint_id
        row = session.execute(text(sql), parameters).mappings().one_or_none()
        if row is None:
            return None
        return _record(object_type, row)

    def readInspectionObject(
        self, session: Session, *, workspace_id: str, object_type: _ObjectType, object_id: str,
        product_id: str | None, project_id: str | None, sprint_id: str | None,
    ) -> _HierarchyRecord | None:
        """Resolve an object in the exact Product or admitted Sprint context."""
        product_context = bool(product_id) and project_id is None and sprint_id is None
        delivery_context = product_id is None and bool(project_id) and bool(sprint_id)
        if not product_context and not delivery_context:
            raise ValueError("Inspection requires a Product or delivery context")
        if delivery_context and object_type not in ("story", "task"):
            raise ValueError("Invalid delivery inspection type")
        item = self.readObject(session, workspace_id=workspace_id, object_type=object_type, object_id=object_id,
                               product_id=product_id, project_id=project_id, sprint_id=sprint_id)
        if item is None or not delivery_context:
            return item
        if isinstance(item, StoryPlanningIntentServerRecord):
            sql = "SELECT 1 FROM sprint_stories WHERE sprint_id=:sprint_id AND story_id=:object_id AND removed_at_utc IS NULL"
            params = {"sprint_id": sprint_id, "object_id": object_id}
        elif isinstance(item, TaskDeliveryExecutionServerRecord):
            sql = ("SELECT 1 FROM sprint_tasks st JOIN sprint_stories ss ON ss.sprint_id=st.sprint_id "
                   "AND ss.story_id=st.story_id WHERE st.sprint_id=:sprint_id AND st.task_id=:object_id "
                   "AND st.story_id=:story_id AND st.removed_at_utc IS NULL AND ss.removed_at_utc IS NULL")
            params = {"sprint_id": sprint_id, "object_id": object_id, "story_id": item.story_id}
        else:
            return None
        return item if session.execute(text(sql), params).scalar_one_or_none() is not None else None

    def readSecurityItemRelationships(
        self, session: Session, *, workspace_id: str, item_id: str,
    ) -> SecurityItemRelationships:
        """Resolve an untyped security item ID without inventing membership."""
        types: tuple[_ObjectType, ...] = ("initiative", "epic", "story", "task")
        matches = [
            row for kind in types
            if (row := self.readObject(
                session, workspace_id=workspace_id, object_type=kind,
                object_id=item_id, product_id=None, project_id=None, sprint_id=None,
            )) is not None
        ]
        # Security item IDs do not include an object type, so a missing or
        # ambiguous identifier cannot establish its hierarchy.
        if len(matches) != 1:
            raise ValueError("Security item relationship is unavailable")
        item = matches[0]
        ancestors: set[str] = set()
        project_ids: set[str] = set()
        sprint_team_ids: set[str] = set()
        proposal_project_ids: set[str] = set()
        admitted_project_ids: set[str] = set()
        open_admitted_project_ids: set[str] = set()

        def parent(kind: _ObjectType, parent_id: str, product_id: str | None) -> _HierarchyRecord:
            result = self.readObject(
                session, workspace_id=workspace_id, object_type=kind,
                object_id=parent_id, product_id=product_id, project_id=None, sprint_id=None,
            )
            if result is None:
                raise ValueError("Security item ancestry is unavailable")
            ancestors.add(parent_id)
            return result

        story: StoryPlanningIntentServerRecord | None = None
        if isinstance(item, TaskDeliveryExecutionServerRecord):
            candidate = parent("story", item.story_id, None)
            if not isinstance(candidate, StoryPlanningIntentServerRecord):
                raise ValueError("Security item ancestry is unavailable")
            story = candidate
        elif isinstance(item, StoryPlanningIntentServerRecord):
            story = item

        epic: EpicPriorityPlacementServerRecord | None = None
        if story is not None:
            if story.default_project_id is not None:
                project_ids.add(story.default_project_id)
            candidate = parent("epic", story.epic_id, story.product_id)
            if not isinstance(candidate, EpicPriorityPlacementServerRecord):
                raise ValueError("Security item ancestry is unavailable")
            epic = candidate
        elif isinstance(item, EpicPriorityPlacementServerRecord):
            epic = item
            if epic.default_project_id is not None:
                project_ids.add(epic.default_project_id)

        if epic is not None:
            parent("initiative", epic.initiative_id, epic.product_id)

        if isinstance(item, InitiativePlanningLaneServerRecord):
            item_kind: _ObjectType = "initiative"
            product_id = item.product_id
            parent_kind: Literal["product", "initiative", "epic", "story"] = "product"
            parent_id = item.product_id
        elif isinstance(item, EpicPriorityPlacementServerRecord):
            item_kind = "epic"
            product_id = item.product_id
            parent_kind, parent_id = "initiative", item.initiative_id
        elif isinstance(item, StoryPlanningIntentServerRecord):
            item_kind = "story"
            product_id = item.product_id
            parent_kind, parent_id = "epic", item.epic_id
        else:
            item_kind = "task"
            if story is None:
                raise ValueError("Security item ancestry is unavailable")
            product_id = story.product_id
            parent_kind, parent_id = "story", item.story_id

        if story is not None:
            # A proposal and an admitted membership are distinct records. Both
            # identify a related Project, without turning either into the other.
            membership = (
                "SELECT st.sprint_id, 'admitted' AS link_kind FROM sprint_tasks st "
                "JOIN sprint_stories ss ON ss.sprint_id=st.sprint_id AND ss.story_id=st.story_id "
                "WHERE st.task_id=:item_id AND st.removed_at_utc IS NULL AND ss.removed_at_utc IS NULL"
                if isinstance(item, TaskDeliveryExecutionServerRecord) else
                "SELECT ss.sprint_id, 'admitted' AS link_kind FROM sprint_stories ss "
                "WHERE ss.story_id=:story_id AND ss.removed_at_utc IS NULL"
            )
            rows = session.execute(text(
                "SELECT sp.workspace_id, sp.project_id, sp.state, pr.product_id, teams.team_id, linked.link_kind "
                "FROM (SELECT sprint_id, 'proposal' AS link_kind FROM story_proposals WHERE story_id=:story_id UNION "
                + membership + ") linked "
                "JOIN sprints sp ON sp.id=linked.sprint_id "
                "JOIN projects pr ON pr.id=sp.project_id AND pr.workspace_id=sp.workspace_id "
                "LEFT JOIN sprint_teams teams ON teams.sprint_id=sp.id"
            ), {"story_id": story.id, "item_id": item_id}).mappings()
            for link_row in rows:
                if (link_row["workspace_id"] != workspace_id or link_row["product_id"] != story.product_id
                        or not isinstance(link_row["project_id"], str)
                        or not isinstance(link_row["team_id"], str)):
                    raise ValueError("Security item delivery relationship is unavailable")
                project_ids.add(link_row["project_id"])
                sprint_team_ids.add(link_row["team_id"])
                if link_row["link_kind"] == "proposal":
                    proposal_project_ids.add(link_row["project_id"])
                else:
                    admitted_project_ids.add(link_row["project_id"])
                    if link_row["state"] in ("draft", "planned", "active"):
                        open_admitted_project_ids.add(link_row["project_id"])

        return SecurityItemRelationships(
            ancestors=frozenset(ancestors), kind=item_kind, product_id=product_id,
            parent_kind=parent_kind, parent_id=parent_id,
            project_ids=frozenset(project_ids), sprint_team_ids=frozenset(sprint_team_ids),
            proposal_project_ids=frozenset(proposal_project_ids),
            admitted_project_ids=frozenset(admitted_project_ids),
            open_admitted_project_ids=frozenset(open_admitted_project_ids),
        )

    def _hierarchy_page(
        self,
        session: Session,
        *,
        actor_id: str | None,
        session_id: str | None,
        workspace_id: str,
        product_id: str,
        branch_type: str | None,
        branch_id: str | None,
        filters: Mapping[str, JsonValue],
        filter_disclosure: _FilterDisclosure | None,
        filter_field_disclosure: Callable[[_HierarchyRecord, str], bool] | None,
        record_disclosure: Callable[[_HierarchyRecord], bool] | None,
        continuation: str | None,
        limit: int,
    ) -> tuple[list[_HierarchyRecord], str | None]:
        if limit <= 0:
            raise ValueError("Hierarchy page size must be positive")
        normalized_filters = _hierarchy_filters(filters)
        if normalized_filters and filter_disclosure is None:
            raise ValueError("Hierarchy filters require current field disclosure")
        product = session.execute(
            text(
                "SELECT id FROM products "
                "WHERE id = :product_id AND workspace_id = :workspace_id"
            ),
            {"product_id": product_id, "workspace_id": workspace_id},
        ).scalar_one_or_none()
        if product is None:
            raise LookupError("Product not found in workspace")

        scope = [
            actor_id, session_id, workspace_id, product_id, branch_type, branch_id, str(limit),
            json.dumps(filters, sort_keys=True, separators=(",", ":")),
            json.dumps(normalized_filters, sort_keys=True, separators=(",", ":")),
        ]
        after = None if continuation is None else _cursor_decode(continuation, scope, self._cursor_key)
        parameters: dict[str, object] = {
            "workspace_id": workspace_id,
            "product_id": product_id,
        }
        branch_path: str | None = None
        if branch_type == "product":
            if branch_id != product_id:
                raise ValueError("Product branch does not match the selected Product")
        elif branch_id is not None:
            sql = _TREE_CTE + "SELECT object_type, path FROM tree WHERE object_id = :branch_id"
            parameters["branch_id"] = branch_id
            if branch_type is not None:
                if branch_type not in ("initiative", "epic", "story", "task"):
                    raise ValueError("Invalid hierarchy branch type")
                sql += " AND object_type = :branch_type"
                parameters["branch_type"] = branch_type
            matches = session.execute(text(sql), parameters).mappings().all()
            if not matches:
                return [], None
            if len(matches) != 1:
                raise ValueError("Branch ID is ambiguous without a branch type")
            branch_path = matches[0]["path"]
        elif branch_type is not None:
            raise ValueError("A hierarchy branch type requires a branch ID")

        sql = _TREE_CTE + "SELECT object_type, object_id, path FROM tree WHERE 1 = 1 "
        if branch_path is not None:
            sql += "AND substr(path, 1, length(:branch_path)) = :branch_path "
            parameters["branch_path"] = branch_path
        candidates: list[tuple[str, _HierarchyRecord]] = []
        batch_size = max(limit + 1, 50)
        if normalized_filters:
            sql += "ORDER BY path"
        else:
            sql += "AND (:scan_after IS NULL OR path > :scan_after) ORDER BY path LIMIT :page_limit"
            parameters["scan_after"] = after
            parameters["page_limit"] = batch_size
        while True:
            rows = session.execute(text(sql), parameters).mappings().all()
            for row in rows:
                object_type = row["object_type"]
                if object_type not in ("initiative", "epic", "story", "task"):
                    raise ValueError("Invalid hierarchy object type")
                item = self.readObject(session, workspace_id=workspace_id, object_type=object_type,
                    object_id=row["object_id"], product_id=product_id, project_id=None, sprint_id=None)
                if item is None:
                    raise RuntimeError("Hierarchy object disappeared during its read")
                if normalized_filters or record_disclosure is None or record_disclosure(item):
                    candidates.append((row["path"], item))
                if not normalized_filters and len(candidates) > limit:
                    break
            if normalized_filters or len(candidates) > limit or len(rows) < batch_size:
                break
            parameters["scan_after"] = rows[-1]["path"]

        if normalized_filters:
            # Retain the in-branch ancestors of every match, preserving a usable
            # hierarchy. Authorization and disclosure remain controller duties.
            included: set[str] = set()
            for path, item in candidates:
                if (
                    filter_disclosure is not None
                    and filter_disclosure(item, normalized_filters)
                    and _matches_hierarchy_filters(item, normalized_filters, filter_field_disclosure)
                ):
                    parent = path
                    while parent:
                        included.add(parent)
                        parent = parent.rpartition("/")[0]
            candidates = [
                (path, item) for path, item in candidates
                if path in included and (after is None or path > after)
                and (record_disclosure is None or record_disclosure(item))
            ]
        page = candidates[:limit]
        records = [item for _, item in page]
        next_cursor = None
        if len(candidates) > limit:
            next_cursor = _cursor_encode(scope, page[-1][0], self._cursor_key)
        return records, next_cursor

    def readHierarchy(
        self,
        session: Session,
        *,
        workspace_id: str,
        product_id: str,
        branch_id: str | None,
        filters: dict[str, JsonValue],
        continuation: str | None,
        limit: int,
        filter_disclosure: _FilterDisclosure | None = None,
    ) -> tuple[list[_HierarchyRecord], str | None]:
        # 
        return self._hierarchy_page(
            session,
            actor_id=None,
            session_id=None,
            workspace_id=workspace_id,
            product_id=product_id,
            branch_type=None,
            branch_id=branch_id,
            filters=filters,
            filter_disclosure=filter_disclosure,
            filter_field_disclosure=None,
            record_disclosure=None,
            continuation=continuation,
            limit=limit,
        )

    def readHierarchyBranch(
        self,
        db: Session,
        *,
        actor_id: str,
        workspace_id: str,
        product_id: str,
        branch_type: str | None,
        branch_id: str | None,
        filters: Mapping[str, JsonValue],
        continuation: str | None = None,
        page_size: int = 50,
        filter_disclosure: _FilterDisclosure | None = None,
        filter_field_disclosure: Callable[[_HierarchyRecord, str], bool] | None = None,
        session_id: str | None = None,
        record_disclosure: Callable[[_HierarchyRecord], bool] | None = None,
        include_personas: bool = True,
    ) -> HierarchyBranchPage:
        # 
        records, next_cursor = self._hierarchy_page(
            db,
            actor_id=actor_id,
            session_id=session_id,
            workspace_id=workspace_id,
            product_id=product_id,
            branch_type=branch_type,
            branch_id=branch_id,
            filters=filters,
            filter_disclosure=filter_disclosure,
            filter_field_disclosure=filter_field_disclosure,
            record_disclosure=record_disclosure,
            continuation=continuation,
            limit=page_size,
        )
        return HierarchyBranchPage(
            records=records,
            personas=self.readPersonas(db, product_id=product_id) if include_personas else (),
            continuation=next_cursor,
        )

    def readBranch(
        self, db: Session, *, actor_id: str, workspace_id: str, product_id: str,
        branch_type: str, branch_id: str, filters: Mapping[str, JsonValue],
        continuation: str | None = None, page_size: int = 50,
        filter_disclosure: _FilterDisclosure | None = None,
    ) -> HierarchyBranchPage:
        return self.readHierarchyBranch(
            db, actor_id=actor_id, workspace_id=workspace_id, product_id=product_id,
            branch_type=branch_type, branch_id=branch_id, filters=filters,
            continuation=continuation, page_size=page_size, filter_disclosure=filter_disclosure,
        )

    def readPlanningHierarchy(
        self,
        db: Session,
        *,
        actor_id: str,
        session_id: str,
        workspace_id: str,
        project_id: str | None,
        initiative_id: str | None,
        epic_id: str | None,
        collection: Literal["epics", "stories"],
        requested_collection: str | None = None,
        filters: Mapping[str, JsonValue],
        search: str,
        disclosure: _FilterDisclosure,
        field_disclosure: Callable[[_HierarchyRecord, str], bool] | None = None,
        continuation: str | None = None,
        page_size: int = 50,
    ) -> PlanningHierarchyPage:
        """Read independent, disclosure-filtered Epic or per-Epic Now Story pages."""
        if not actor_id or not session_id or page_size <= 0 or collection not in ("epics", "stories"):
            raise ValueError("Invalid planning hierarchy scope")
        if collection == "stories" and not epic_id:
            raise ValueError("A Story collection requires an Epic")
        normalized = _hierarchy_filters(filters)
        if search.strip():
            if "search" in normalized and normalized["search"] != search.strip().casefold():
                raise ValueError("Conflicting planning searches")
            normalized["search"] = search.strip().casefold()
        scope = ["planning", actor_id, session_id, workspace_id, project_id, initiative_id,
                 epic_id, collection, requested_collection, str(page_size), search, json.dumps(filters, sort_keys=True, separators=(",", ":")),
                 json.dumps(normalized, sort_keys=True, separators=(",", ":"))]
        position = 0
        if continuation is not None:
            decoded = _cursor_decode(continuation, scope, self._cursor_key)
            if not decoded.isdecimal() or int(decoded) < 1:
                raise ValueError("Invalid planning continuation")
            position = int(decoded)
        if collection == "epics":
            sql = """
                WITH source AS (
                    SELECT 'initiative' AS object_type, i.id AS object_id, i.rank AS initiative_rank,
                           i.id AS initiative_key, 0 AS child_order, NULL AS child_rank, i.id AS child_key
                    FROM initiatives i JOIN products p ON p.id=i.product_id
                    WHERE p.workspace_id=:workspace_id AND (:project_id IS NULL OR EXISTS
                        (SELECT 1 FROM projects pr WHERE pr.id=:project_id AND pr.workspace_id=p.workspace_id AND pr.product_id=p.id))
                      AND (:initiative_id IS NULL OR i.id=:initiative_id) AND :epic_id IS NULL
                    UNION ALL
                    SELECT 'epic', e.id, i.rank, i.id, 1, e.rank, e.id
                    FROM epics e JOIN initiatives i ON i.id=e.initiative_id AND i.product_id=e.product_id
                    JOIN products p ON p.id=e.product_id
                    WHERE p.workspace_id=:workspace_id AND (:project_id IS NULL OR EXISTS
                        (SELECT 1 FROM projects pr WHERE pr.id=:project_id AND pr.workspace_id=p.workspace_id AND pr.product_id=p.id))
                      AND (:initiative_id IS NULL OR i.id=:initiative_id) AND (:epic_id IS NULL OR e.id=:epic_id)
                ), candidates AS (
                    SELECT source.*, row_number() OVER (ORDER BY initiative_rank IS NULL, initiative_rank,
                        initiative_key, child_order, child_rank IS NULL, child_rank, child_key) AS page_position FROM source
                ) SELECT * FROM candidates WHERE page_position>:position ORDER BY page_position LIMIT :batch_size
            """
        else:
            source = ("stories AS o JOIN epics AS e ON e.id=o.epic_id AND e.product_id=o.product_id "
                      "JOIN initiatives AS i ON i.id=e.initiative_id AND i.product_id=e.product_id")
            conditions = "o.epic_id=:epic_id AND o.horizon='now'"
            ordering = "o.rank IS NULL, o.rank, o.id"
            sql = (
                "WITH candidates AS (SELECT o.*, row_number() OVER "
                "(ORDER BY " + ordering + ") AS page_position FROM " + source +
                " JOIN products AS p ON p.id=o.product_id WHERE p.workspace_id=:workspace_id "
                "AND (:project_id IS NULL OR EXISTS (SELECT 1 FROM projects AS pr "
                "WHERE pr.id=:project_id AND pr.workspace_id=p.workspace_id AND pr.product_id=p.id)) "
                "AND (:initiative_id IS NULL OR i.id=:initiative_id) AND " + conditions +
                ") SELECT * FROM candidates WHERE page_position>:position "
                "ORDER BY page_position LIMIT :batch_size"
            )
        batch_size = max(page_size, 50)
        parameters: dict[str, object] = {
            "workspace_id": workspace_id, "project_id": project_id,
            "initiative_id": initiative_id, "epic_id": epic_id,
            "position": position, "batch_size": batch_size,
        }
        items: list[tuple[int, InitiativePlanningLaneServerRecord | EpicPriorityPlacementServerRecord | StoryPlanningIntentServerRecord]] = []
        while len(items) <= page_size:
            rows = db.execute(text(sql), parameters).mappings().all()
            if not rows:
                break
            for row in rows:
                if collection == "epics":
                    object_type = row["object_type"]
                    if object_type not in ("initiative", "epic"):
                        raise ValueError("Invalid planning hierarchy type")
                    record = self.readObject(db, workspace_id=workspace_id, object_type=object_type,
                        object_id=row["object_id"], product_id=None, project_id=None, sprint_id=None)
                else:
                    record = _record("story", row)
                if not isinstance(record, (InitiativePlanningLaneServerRecord, EpicPriorityPlacementServerRecord, StoryPlanningIntentServerRecord)):
                    raise ValueError("Invalid planning hierarchy record")
                if disclosure(record, normalized) and _matches_hierarchy_filters(record, normalized, field_disclosure):
                    items.append((row["page_position"], record))
                    if len(items) > page_size:
                        break
            parameters["position"] = rows[-1]["page_position"]
            if len(rows) < batch_size:
                break
        more = len(items) > page_size
        page = items[:page_size]
        return PlanningHierarchyPage(
            records=tuple(record for _, record in page),
            continuation=_cursor_encode(scope, str(page[-1][0]), self._cursor_key) if more else None,
            complete=not more,
        )

    def readHierarchyTaskPointInputs(
        self, db: Session, *, workspace_id: str, product_id: str,
        branch_type: Literal["product", "initiative", "epic", "story", "task"] = "product",
        branch_id: str | None = None,
    ) -> tuple[ProductHierarchyTaskPointInput, ...]:
        """Return every Task estimate in the branch, independently of display pages."""
        if branch_type == "product":
            if branch_id is not None and branch_id != product_id:
                raise ValueError("Product branch does not match")
            if self.readProduct(db, workspace_id=workspace_id, product_id=product_id) is None:
                raise LookupError("Product not found in workspace")
        elif branch_type in ("initiative", "epic", "story", "task"):
            if not branch_id or self.readObject(
                db, workspace_id=workspace_id, product_id=product_id,
                object_type=branch_type, object_id=branch_id, project_id=None, sprint_id=None,
            ) is None:
                raise LookupError("Product branch not found")
        else:
            raise ValueError("Invalid Product branch type")
        branch_columns = {"product": "p.id", "initiative": "i.id", "epic": "e.id",
                          "story": "s.id", "task": "t.id"}
        rows = db.execute(text(
            "SELECT p.workspace_id, p.id AS product_id, i.id AS initiative_id, "
            "e.id AS epic_id, s.id AS story_id, t.id AS task_id, "
            "t.story_points, t.revision AS task_revision FROM tasks AS t "
            "JOIN stories AS s ON s.id=t.story_id "
            "JOIN epics AS e ON e.id=s.epic_id AND e.product_id=s.product_id "
            "JOIN initiatives AS i ON i.id=e.initiative_id AND i.product_id=e.product_id "
            "JOIN products AS p ON p.id=s.product_id "
            "WHERE p.workspace_id=:workspace_id AND p.id=:product_id AND "
            + branch_columns[branch_type] + "=:branch_id ORDER BY t.id"
        ), {"workspace_id": workspace_id, "product_id": product_id,
            "branch_id": product_id if branch_type == "product" else branch_id}).mappings()
        return tuple(ProductHierarchyTaskPointInput(**dict(row)) for row in rows)

    def readOwners(
        self, db: Session, *, workspace_id: str, product_id: str
    ) -> tuple[OwnerAssociationRow, ...]:
        # 
        rows = db.execute(
            text(
                "SELECT po.id AS association_id, po.revision AS association_revision, "
                "po.workspace_id, po.product_id, po.account_id, "
                "a.username, a.revision AS account_revision "
                "FROM product_owners AS po "
                "JOIN accounts AS a ON a.id = po.account_id "
                "WHERE po.workspace_id = :workspace_id "
                "AND po.product_id = :product_id "
                "ORDER BY po.account_id"
            ),
            {"workspace_id": workspace_id, "product_id": product_id},
        ).mappings()
        return tuple(
            OwnerAssociationRow(
                association_id=row["association_id"],
                association_revision=row["association_revision"],
                workspace_id=row["workspace_id"],
                product_id=row["product_id"],
                account_id=row["account_id"],
                username=row["username"],
                account_revision=row["account_revision"],
            )
            for row in rows
        )

    def readAdministrationProduct(
        self, db: Session, *, workspace_id: str, product_id: str
    ) -> OwnedProductPlanningServerRecord | None:
        params = {"workspace_id": workspace_id, "product_id": product_id}
        row = db.execute(text(
            "SELECT id, workspace_id, name, goal, summary, archived, revision "
            "FROM products WHERE workspace_id=:workspace_id AND id=:product_id"
        ), params).mappings().one_or_none()
        if row is None:
            return None
        owners = db.execute(text(
            "SELECT account_id FROM product_owners WHERE workspace_id=:workspace_id "
            "AND product_id=:product_id ORDER BY account_id"
        ), params).scalars()
        return OwnedProductPlanningServerRecord(
            id=row["id"], workspace_id=row["workspace_id"], name=row["name"],
            goal=row["goal"], summary=row["summary"], archived=bool(row["archived"]),
            owner_account_ids=tuple(owners), revision=row["revision"],
        )

    def readProduct(
        self, session: Session, *, workspace_id: str, product_id: str
    ) -> OwnedProductPlanningServerRecord | None:
        """Read current ownership and archived state in the caller's session."""
        return self.readAdministrationProduct(
            session, workspace_id=workspace_id, product_id=product_id
        )

    def readWorkspaceProductsForDiscovery(
        self, session: Session, *, workspace_id: str,
    ) -> tuple[OwnedProductPlanningServerRecord, ...]:
        ids = session.execute(text(
            "SELECT id FROM products WHERE workspace_id=:workspace_id ORDER BY id"
        ), {"workspace_id": workspace_id}).scalars()
        products: list[OwnedProductPlanningServerRecord] = []
        for product_id in ids:
            product = self.readProduct(session, workspace_id=workspace_id, product_id=product_id)
            if product is None:
                raise RuntimeError("Product disappeared during discovery")
            products.append(product)
        return tuple(products)

    def readSearchCandidates(self, session: Session, *, workspace_id: str) -> SearchHierarchyCandidates:
        """Read workspace facts; the search controller authorizes and matches fields."""
        product_ids = session.execute(text(
            "SELECT id FROM products WHERE workspace_id=:workspace_id ORDER BY id"
        ), {"workspace_id": workspace_id}).scalars()
        products: list[OwnedProductPlanningServerRecord] = []
        for product_id in product_ids:
            product = self.readProduct(session, workspace_id=workspace_id, product_id=product_id)
            if product is None:
                raise RuntimeError("Product disappeared during search read")
            products.append(product)
        records: dict[str, list[_HierarchyRecord]] = {}
        for kind in ("initiative", "epic", "story", "task"):
            rows = session.execute(text(_OBJECT_QUERIES[kind] +
                "WHERE p.workspace_id=:workspace_id ORDER BY o.id"),
                {"workspace_id": workspace_id}).mappings()
            records[kind] = [_record(kind, row) for row in rows]
        initiatives = records["initiative"]
        epics = records["epic"]
        stories = records["story"]
        tasks = records["task"]
        if (any(not isinstance(item, InitiativePlanningLaneServerRecord) for item in initiatives)
            or any(not isinstance(item, EpicPriorityPlacementServerRecord) for item in epics)
            or any(not isinstance(item, StoryPlanningIntentServerRecord) for item in stories)
            or any(not isinstance(item, TaskDeliveryExecutionServerRecord) for item in tasks)):
            raise ValueError("Invalid hierarchy search candidate")
        return SearchHierarchyCandidates(
            products=tuple(products),
            initiatives=tuple(item for item in initiatives if isinstance(item, InitiativePlanningLaneServerRecord)),
            epics=tuple(item for item in epics if isinstance(item, EpicPriorityPlacementServerRecord)),
            stories=tuple(item for item in stories if isinstance(item, StoryPlanningIntentServerRecord)),
            tasks=tuple(item for item in tasks if isinstance(item, TaskDeliveryExecutionServerRecord)),
        )

    def readDeliveryObjects(
        self, session: Session, *, workspace_id: str, project_id: str,
        sprint_id: str, story_ids: Sequence[str], task_ids: Sequence[str],
    ) -> DeliveryObjects:
        """Resolve a membership page from the Sprint repository in the same session.

        Pagination and full-scope point inputs belong to that repository; this
        read validates each supplied identity against current admitted membership.
        """
        if len(set(story_ids)) != len(story_ids) or len(set(task_ids)) != len(task_ids):
            raise ValueError("Duplicate delivery identity")
        sprint = session.execute(text(
            "SELECT sp.id FROM sprints AS sp JOIN projects AS pr "
            "ON pr.id=sp.project_id AND pr.workspace_id=sp.workspace_id "
            "WHERE sp.workspace_id=:workspace_id AND sp.project_id=:project_id AND sp.id=:sprint_id"
        ), {"workspace_id": workspace_id, "project_id": project_id,
            "sprint_id": sprint_id}).scalar_one_or_none()
        if sprint is None:
            raise LookupError("Delivery Sprint not found")
        params = {"workspace_id": workspace_id, "project_id": project_id, "sprint_id": sprint_id}
        stories: list[StoryPlanningIntentServerRecord] = []
        for story_id in story_ids:
            row = session.execute(text(
                "SELECT s.* FROM sprint_stories AS ss JOIN stories AS s ON s.id=ss.story_id "
                "JOIN sprints AS sp ON sp.id=ss.sprint_id "
                "JOIN projects AS pr ON pr.id=sp.project_id AND pr.workspace_id=sp.workspace_id "
                "AND pr.product_id=s.product_id WHERE sp.workspace_id=:workspace_id "
                "AND sp.project_id=:project_id AND sp.id=:sprint_id "
                "AND ss.story_id=:object_id AND ss.removed_at_utc IS NULL"
            ), {**params, "object_id": story_id}).mappings().one_or_none()
            record = _record("story", _required_row(row, "Admitted Story not found"))
            if not isinstance(record, StoryPlanningIntentServerRecord):
                raise ValueError("Invalid admitted Story")
            stories.append(record)
        tasks: list[TaskDeliveryExecutionServerRecord] = []
        for task_id in task_ids:
            row = session.execute(text(
                "SELECT t.* FROM sprint_tasks AS st JOIN sprint_stories AS ss "
                "ON ss.sprint_id=st.sprint_id AND ss.story_id=st.story_id "
                "JOIN tasks AS t ON t.id=st.task_id AND t.story_id=st.story_id "
                "JOIN stories AS s ON s.id=t.story_id JOIN sprints AS sp ON sp.id=st.sprint_id "
                "JOIN projects AS pr ON pr.id=sp.project_id AND pr.workspace_id=sp.workspace_id "
                "AND pr.product_id=s.product_id WHERE sp.workspace_id=:workspace_id "
                "AND sp.project_id=:project_id AND sp.id=:sprint_id AND st.task_id=:object_id "
                "AND st.removed_at_utc IS NULL AND ss.removed_at_utc IS NULL"
            ), {**params, "object_id": task_id}).mappings().one_or_none()
            tasks.append(_task(_required_row(row, "Admitted Task not found")))
        return DeliveryObjects(tuple(stories), tuple(tasks))

    def applyAdministrationChange(
        self, db: Session, *, change: ProductAdministrationChange
    ) -> ProductAdministrationResult:
        from backend.api.account_administration_controller import (
            ProductAdministrationResult,
            ProductOwnerChange,
            ProductRecordChange,
        )

        association_id: str | None = None
        association_revision: int | None = None
        account_id: str | None = None
        changed_fields: dict[str, str | bool]
        if isinstance(change, ProductRecordChange):
            product = change.product
            workspace_id, product_id = product.workspace_id, product.id
            params = {
                "id": product.id, "workspace_id": workspace_id,
                "name": product.name, "goal": product.goal, "summary": product.summary,
                "revision": change.expected_revision,
            }
            if change.operation == "product_create":
                fields = {"name": product.name, "goal": product.goal, "summary": product.summary}
                if (change.expected_revision is not None or product.revision != 0
                    or product.archived or product.owner_account_ids or change.changed_fields != fields):
                    raise ValueError("Invalid Product creation")
                db.execute(text(
                    "INSERT INTO products (id, workspace_id, name, goal, summary, archived, revision) "
                    "VALUES (:id, :workspace_id, :name, :goal, :summary, 0, 0)"
                ), params)
            else:
                current = self.readAdministrationProduct(db, workspace_id=workspace_id, product_id=product_id)
                if current is None or current.revision != change.expected_revision or product.revision != current.revision:
                    raise LookupError("Product not found or revision conflict")
                if product.owner_account_ids != current.owner_account_ids:
                    raise ValueError("Product edit cannot change owners")
                if change.operation == "product_edit":
                    if product.archived != current.archived or not change.changed_fields or not set(change.changed_fields).issubset({"name", "goal", "summary"}):
                        raise ValueError("Invalid Product fields")
                    for field in ("name", "goal", "summary"):
                        desired = getattr(product, field)
                        if field in change.changed_fields:
                            if change.changed_fields[field] != desired:
                                raise ValueError("Product field does not match change")
                        elif desired != getattr(current, field):
                            raise ValueError("Unspecified Product field changed")
                    statement = (
                        "UPDATE products SET name=:name, goal=:goal, summary=:summary, revision=revision+1 "
                        "WHERE id=:id AND workspace_id=:workspace_id AND revision=:revision RETURNING id"
                    )
                elif change.operation == "product_archive":
                    if (current.archived or not product.archived or change.changed_fields != {"archived": True}
                        or (product.name, product.goal, product.summary) != (current.name, current.goal, current.summary)):
                        raise ValueError("Invalid Product archive")
                    statement = (
                        "UPDATE products SET archived=1, revision=revision+1 "
                        "WHERE id=:id AND workspace_id=:workspace_id AND revision=:revision RETURNING id"
                    )
                else:
                    raise ValueError("Invalid Product operation")
                if db.execute(text(statement), params).scalar_one_or_none() is None:
                    raise LookupError("Product revision conflict")
            changed_fields = dict(change.changed_fields)
        elif isinstance(change, ProductOwnerChange):
            workspace_id, product_id, account_id = change.workspace_id, change.product_id, change.account_id
            current = self.readAdministrationProduct(db, workspace_id=workspace_id, product_id=product_id)
            if current is None or current.revision != change.expected_revision:
                raise LookupError("Product not found or revision conflict")
            params = {"workspace_id": workspace_id, "product_id": product_id,
                      "account_id": account_id, "revision": change.expected_revision}
            existing = db.execute(text(
                "SELECT id, revision FROM product_owners WHERE workspace_id=:workspace_id "
                "AND product_id=:product_id AND account_id=:account_id"
            ), params).mappings().one_or_none()
            if change.operation == "product_owner_add":
                if (existing is not None or change.candidate_revision is None
                    or change.association_id is not None or change.association_revision is not None):
                    raise LookupError("Owner association conflict")
                candidate = db.execute(text(
                    "SELECT a.revision FROM accounts AS a JOIN workspace_memberships AS m "
                    "ON m.account_id=a.id WHERE m.workspace_id=:workspace_id "
                    "AND a.id=:account_id AND a.active=1 AND m.active=1"
                ), params).scalar_one_or_none()
                if candidate is None or candidate != change.candidate_revision:
                    raise LookupError("Owner candidate unavailable or stale")
                association_id, association_revision = str(uuid.uuid4()), 0
            elif change.operation == "product_owner_remove":
                if (existing is None or change.candidate_revision is not None
                    or change.association_id != existing["id"]
                    or change.association_revision != existing["revision"]):
                    raise LookupError("Owner association conflict")
                association_id, association_revision = existing["id"], existing["revision"]
            else:
                raise ValueError("Invalid Product ownership operation")
            updated = db.execute(text(
                "UPDATE products SET revision=revision+1 WHERE workspace_id=:workspace_id "
                "AND id=:product_id AND revision=:revision RETURNING id"
            ), params).scalar_one_or_none()
            if updated is None:
                raise LookupError("Product revision conflict")
            if change.operation == "product_owner_add":
                db.execute(text(
                    "INSERT INTO product_owners (id, workspace_id, product_id, account_id, revision) "
                    "VALUES (:association_id, :workspace_id, :product_id, :account_id, 0)"
                ), {**params, "association_id": association_id})
            else:
                removed = db.execute(text(
                    "DELETE FROM product_owners WHERE workspace_id=:workspace_id "
                    "AND product_id=:product_id AND account_id=:account_id "
                    "AND id=:association_id AND revision=:association_revision RETURNING id"
                ), {**params, "association_id": change.association_id,
                    "association_revision": change.association_revision}).scalar_one_or_none()
                if removed != association_id:
                    raise LookupError("Owner association conflict")
            changed_fields = {"ownerAdded": change.operation == "product_owner_add"}
        else:
            raise ValueError("Invalid Product administration change")
        result = self.readAdministrationProduct(db, workspace_id=workspace_id, product_id=product_id)
        if result is None:
            raise ValueError("Invalid committed Product")
        return ProductAdministrationResult(
            operation=change.operation, product=result, account_id=account_id,
            association_id=association_id, association_revision=association_revision,
            changed_fields=changed_fields,
        )

    def saveContent(
        self, db: Session, *, change: ProductContentChange
    ) -> ProductContentResult:
        # Imported here to keep the controller/repository dependency one-way at
        # module initialization. The caller supplies already authorized fields.
        from backend.api.product_backlog_controller import (
            ProductContentCreate,
            ProductContentEdit,
            ProductContentResult,
            _content_fields,
        )

        if not isinstance(change, (ProductContentCreate, ProductContentEdit)):
            raise ValueError("Invalid Product content change")
        fields, columns = _content_fields(
            change.object_type, dict(change.fields),
            creating=isinstance(change, ProductContentCreate),
        )
        if columns != change.persistence_fields:
            raise ValueError("Product content field mapping does not match")
        product = db.execute(
            text("SELECT id FROM products WHERE id = :product_id AND workspace_id = :workspace_id"),
            {"product_id": change.product_id, "workspace_id": change.workspace_id},
        ).scalar_one_or_none()
        if product is None:
            raise LookupError("Product does not match workspace")

        tables = {"initiative": "initiatives", "epic": "epics", "story": "stories", "task": "tasks"}
        table = tables[change.object_type]
        if isinstance(change, ProductContentEdit):
            current = self.readObject(
                db, workspace_id=change.workspace_id, object_type=change.object_type,
                object_id=change.object_id, product_id=change.product_id,
                project_id=None, sprint_id=None,
            )
            if current is None or current.revision != change.expected_revision:
                raise LookupError("Product object or revision does not match")
            values: dict[str, object] = dict(columns)
            values.update(id=change.object_id, revision=change.expected_revision)
            assignments = ", ".join(f"{name} = :{name}" for name in columns)
            row = db.execute(
                text(f"UPDATE {table} SET {assignments}, revision = revision + 1 "
                     "WHERE id = :id AND revision = :revision RETURNING *"),
                values,
            ).mappings().one_or_none()
            record = _record(change.object_type, _required_row(row, "Product object revision changed"))
            return ProductContentResult(record, fields, False)

        parent_types: dict[_ObjectType, _ObjectType | None] = {
            "initiative": None, "epic": "initiative", "story": "epic", "task": "story",
        }
        parent_type = parent_types[change.object_type]
        if parent_type is None:
            if change.parent_id != change.product_id:
                raise ValueError("Initiative parent must be the Product")
            parent = None
        else:
            parent = self.readObject(
                db, workspace_id=change.workspace_id, object_type=parent_type,
                object_id=change.parent_id, product_id=change.product_id,
                project_id=None, sprint_id=None,
            )
            if parent is None:
                raise LookupError("Product parent does not exist")

        required: dict[_ObjectType, set[str]] = {
            "initiative": {"title", "description", "notes"},
            "epic": {"work_key", "title", "description", "business_value", "horizon"},
            "story": {"work_key", "title", "narrative", "description", "acceptance_criteria", "horizon"},
            "task": {"work_key", "title", "description", "completion_criteria"},
        }
        if not required[change.object_type].issubset(columns):
            raise ValueError("Product creation requires complete content fields")

        if change.object_type == "task":
            if not isinstance(parent, StoryPlanningIntentServerRecord):
                raise LookupError("Task creation requires a saved Story")
            task_fields: dict[str, JsonValue] = {
                **columns, "story_points": None, "workflow_status": "backlog",
                "completion_percentage": 0, "completed": False, "owner_id": None,
                "blocked": False, "reassignment_pending": False,
                "reassignment_original_owner_id": None,
            }
            record = self.createTask(db, story_id=parent.id, fields=task_fields,
                                     expected_story_revision=parent.revision)
            return ProductContentResult(record, fields, True)

        values = dict(columns)
        if change.object_type == "epic":
            values.setdefault("default_project_id", None)
        elif change.object_type == "story":
            values.setdefault("default_project_id", None)
            values.setdefault("persona_id", None)
            values.setdefault("product_complete", False)
            values.setdefault("provisional_points", None)
        values.update(id=str(uuid.uuid4()), product_id=change.product_id, rank=None, revision=0)
        if change.object_type == "epic":
            values["initiative_id"] = change.parent_id
        elif change.object_type == "story":
            values["epic_id"] = change.parent_id
        names = ", ".join(values)
        placeholders = ", ".join(f":{name}" for name in values)
        row = db.execute(
            text(f"INSERT INTO {table} ({names}) VALUES ({placeholders}) RETURNING *"), values
        ).mappings().one()
        return ProductContentResult(_record(change.object_type, row), fields, True)

    def saveTaskContent(
        self,
        db: Session,
        *,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        fields: Mapping[str, JsonValue],
        expected_revision: int,
    ) -> TaskDeliveryExecutionServerRecord:
        # 
        allowed = {"title", "description", "completion_criteria"}
        if not fields or set(fields) - allowed:
            raise ValueError("Invalid Task content fields")
        parameters: dict[str, object] = {
            name: _require_string(value, name) for name, value in fields.items()
        }
        parameters.update(
            workspace_id=workspace_id,
            project_id=project_id,
            sprint_id=sprint_id,
            task_id=task_id,
            expected_revision=expected_revision,
        )
        assignments = ", ".join(f"{name} = :{name}" for name in fields)
        row = db.execute(
            text(
                f"UPDATE tasks SET {assignments}, revision = revision + 1 "
                "WHERE id = :task_id AND revision = :expected_revision "
                "AND EXISTS ("
                "SELECT 1 FROM stories AS s "
                "JOIN products AS p ON p.id = s.product_id "
                "JOIN projects AS pr ON pr.product_id = p.id "
                "AND pr.workspace_id = p.workspace_id "
                "JOIN sprints AS sp ON sp.project_id = pr.id "
                "AND sp.workspace_id = pr.workspace_id "
                "WHERE s.id = tasks.story_id AND p.workspace_id = :workspace_id "
                "AND pr.id = :project_id AND sp.id = :sprint_id"
                ") RETURNING *"
            ),
            parameters,
        ).mappings().one_or_none()
        return _task(_required_row(row, "Task scope or revision does not match"))

    def readInitiativeOrder(self, db: Session, *, workspace_id: str, product_id: str) -> tuple[InitiativePlanningLaneServerRecord, ...]:
        rows = db.execute(text(
            "SELECT i.* FROM initiatives i JOIN products p ON p.id=i.product_id "
            "WHERE p.workspace_id=:workspace_id AND p.id=:product_id ORDER BY i.rank IS NULL, i.rank, i.id"
        ), {"workspace_id": workspace_id, "product_id": product_id}).mappings()
        records = tuple(_record("initiative", row) for row in rows)
        if not all(isinstance(record, InitiativePlanningLaneServerRecord) for record in records):
            raise ValueError("Invalid Initiative ordering facts")
        return cast(tuple[InitiativePlanningLaneServerRecord, ...], records)

    def saveInitiativeOrder(
        self,
        db: Session,
        *,
        product_id: str,
        initiative_id: str,
        direction: Literal["up", "down"],
        expected_revision: int,
        expected_sibling_id: str,
        expected_sibling_revision: int,
    ) -> InitiativeOrderResult:
        # 
        if direction not in ("up", "down"):
            raise ValueError("Invalid Initiative ordering direction")
        rows = db.execute(
            text(
                "SELECT id, rank, revision FROM initiatives "
                "WHERE product_id = :product_id ORDER BY rank IS NULL, rank, id"
            ),
            {"product_id": product_id},
        ).mappings().all()
        index = next(
            (position for position, row in enumerate(rows) if row["id"] == initiative_id),
            None,
        )
        if index is None:
            raise LookupError("Initiative not found in Product")
        if rows[index]["revision"] != expected_revision:
            raise LookupError("Initiative revision does not match")
        neighbor = index - 1 if direction == "up" else index + 1
        if neighbor < 0 or neighbor >= len(rows):
            raise ValueError("Initiative is already at the requested boundary")
        if (
            rows[neighbor]["id"] != expected_sibling_id
            or rows[neighbor]["revision"] != expected_sibling_revision
        ):
            raise LookupError("Initiative sibling or revision does not match")
        ordered = list(rows)
        ordered[index], ordered[neighbor] = ordered[neighbor], ordered[index]
        result: InitiativeOrderResult = {
            "direction": direction,
            "initiatives": [],
            "affectedObjectIds": [initiative_id, expected_sibling_id],
        }
        entries: list[_InitiativeOrderItem] = []
        for rank, row in enumerate(ordered):
            revision: int = row["revision"]
            if row["rank"] != rank:
                updated = db.execute(
                    text(
                        "UPDATE initiatives SET rank = :rank, revision = revision + 1 "
                        "WHERE id = :id AND product_id = :product_id "
                        "AND revision = :revision RETURNING revision"
                    ),
                    {
                        "rank": rank,
                        "id": row["id"],
                        "product_id": product_id,
                        "revision": revision,
                    },
                ).scalar_one_or_none()
                if updated is None:
                    raise LookupError("Initiative revision changed during ordering")
                revision = updated
                if row["id"] not in result["affectedObjectIds"]:
                    result["affectedObjectIds"].append(row["id"])
            entries.append({"id": row["id"], "revision": revision})
        result["initiatives"] = entries
        return result

    def readPlacement(
        self, db: Session, *, workspace_id: str, product_id: str,
        object_ids: Sequence[str], destination_parent_id: str,
        before_object_id: str | None,
    ) -> PlacementSnapshot:
        if not object_ids or len(set(object_ids)) != len(object_ids) or any(not value for value in object_ids):
            raise ValueError("Placement requires unique object IDs")
        if before_object_id in object_ids:
            raise ValueError("Insertion reference cannot be moved")
        sources: list[_PlacementRecord] = []
        placement_types: tuple[Literal["epic", "story"], ...] = ("epic", "story")
        for object_id in object_ids:
            matches = [item for kind in placement_types if (item := self.readObject(
                db, workspace_id=workspace_id, product_id=product_id, object_type=kind,
                object_id=object_id, project_id=None, sprint_id=None,
            )) is not None]
            if len(matches) != 1 or not isinstance(matches[0], (EpicPriorityPlacementServerRecord, StoryPlanningIntentServerRecord)):
                raise LookupError("Placement object is missing or ambiguous")
            sources.append(matches[0])
        object_type: Literal["epic", "story"] = "epic" if isinstance(sources[0], EpicPriorityPlacementServerRecord) else "story"
        if any(isinstance(item, EpicPriorityPlacementServerRecord) != (object_type == "epic") for item in sources):
            raise ValueError("Placement objects must have the same type")
        parent_type: Literal["initiative", "epic"] = "initiative" if object_type == "epic" else "epic"
        destination = self.readObject(
            db, workspace_id=workspace_id, product_id=product_id, object_type=parent_type,
            object_id=destination_parent_id, project_id=None, sprint_id=None,
        )
        if not isinstance(destination, (InitiativePlanningLaneServerRecord, EpicPriorityPlacementServerRecord)):
            raise LookupError("Placement destination not found")
        table, parent_column = (("epics", "initiative_id") if object_type == "epic"
                                else ("stories", "epic_id"))
        parent_ids = {destination_parent_id}
        parent_ids.update(item.initiative_id if isinstance(item, EpicPriorityPlacementServerRecord)
                          else item.epic_id for item in sources)
        grouped: dict[tuple[str, ProductHorizonServerCategory], list[_PlacementRecord]] = {}
        before: _PlacementRecord | None = None
        for parent_id in sorted(parent_ids):
            rows = db.execute(text(
                f"SELECT * FROM {table} WHERE product_id=:product_id AND {parent_column}=:parent_id "
                "ORDER BY horizon, rank IS NULL, rank, id"
            ), {"product_id": product_id, "parent_id": parent_id}).mappings()
            for row in rows:
                record = _record(object_type, row)
                if not isinstance(record, (EpicPriorityPlacementServerRecord, StoryPlanningIntentServerRecord)):
                    raise ValueError("Invalid placement record")
                grouped.setdefault((parent_id, record.horizon), []).append(record)
                if record.id == before_object_id and parent_id == destination_parent_id:
                    before = record
        if before_object_id is not None and before is None:
            raise LookupError("Insertion reference is not in the destination")
        return PlacementSnapshot(object_type, tuple(sources), destination, before,
            tuple(PlacementSiblingGroup(parent, horizon, tuple(records))
                  for (parent, horizon), records in grouped.items()))

    def savePlacement(self, db: Session, *, change: PlacementChange) -> PlacementResult:
        from backend.api.product_organization_controller import (
            PlacementResult,
            PlacementResultGroup,
        )

        snapshot = self.readPlacement(
            db, workspace_id=change.workspace_id, product_id=change.product_id,
            object_ids=change.object_ids, destination_parent_id=change.destination_parent_id,
            before_object_id=change.before_object_id,
        )
        if snapshot.object_type != change.object_type:
            raise ValueError("Placement object type does not match the source")
        horizon = ProductHorizonServerCategory(change.horizon)
        if snapshot.before is not None and snapshot.before.horizon != horizon:
            raise ValueError("Insertion reference is in another horizon")
        source_ids = set(change.object_ids)
        records_by_id = {record.id: record for group in snapshot.groups for record in group.records}
        if not source_ids.issubset(change.expected_revisions):
            raise ValueError("Missing source revisions")
        for object_id, revision in change.expected_revisions.items():
            record = records_by_id.get(object_id)
            if record is None or record.revision != revision:
                raise LookupError("Placement revision conflict")
        source_groups = {(item.initiative_id if isinstance(item, EpicPriorityPlacementServerRecord)
                          else item.epic_id, item.horizon) for item in snapshot.sources}
        destination_key = (change.destination_parent_id, horizon)
        affected_keys = source_groups | {destination_key}
        groups = {(group.parent_id, group.horizon): list(group.records) for group in snapshot.groups}
        for key in affected_keys:
            groups[key] = [item for item in groups.get(key, []) if item.id not in source_ids]
        destination_items = groups.setdefault(destination_key, [])
        insert_at = len(destination_items)
        if change.before_object_id is not None:
            insert_at = next((index for index, item in enumerate(destination_items)
                              if item.id == change.before_object_id), -1)
            if insert_at < 0:
                raise LookupError("Insertion reference disappeared")
        destination_items[insert_at:insert_at] = list(snapshot.sources)
        table, parent_column = (("epics", "initiative_id") if snapshot.object_type == "epic"
                                else ("stories", "epic_id"))
        changed: dict[str, _PlacementRecord] = {}
        ordered_keys = sorted(source_groups - {destination_key}, key=lambda key: (key[0], key[1].value)) + [destination_key]
        for parent_id, group_horizon in ordered_keys:
            for rank, item in enumerate(groups[(parent_id, group_horizon)]):
                old_parent = item.initiative_id if isinstance(item, EpicPriorityPlacementServerRecord) else item.epic_id
                if (old_parent, item.horizon, item.rank) != (parent_id, group_horizon, rank):
                    row = db.execute(text(
                        f"UPDATE {table} SET {parent_column}=:parent_id, horizon=:horizon, "
                        "rank=:rank, revision=revision+1 WHERE id=:id AND product_id=:product_id "
                        "AND revision=:revision RETURNING *"
                    ), {"parent_id": parent_id, "horizon": group_horizon.value, "rank": rank,
                        "id": item.id, "product_id": change.product_id, "revision": item.revision}).mappings().one_or_none()
                    updated = _record(snapshot.object_type, _required_row(row, "Placement revision changed"))
                    if not isinstance(updated, (EpicPriorityPlacementServerRecord, StoryPlanningIntentServerRecord)):
                        raise ValueError("Invalid saved placement")
                    changed[item.id] = updated
                elif item.id in source_ids:
                    changed[item.id] = item
        result_groups = tuple(PlacementResultGroup(
            parent, group_horizon,
            "source_and_destination" if (parent, group_horizon) in source_groups and (parent, group_horizon) == destination_key
            else "destination" if (parent, group_horizon) == destination_key else "source",
        ) for parent, group_horizon in ordered_keys)
        return PlacementResult(tuple(changed.values()), result_groups)

    def readBranchMutationFacts(
        self, db: Session, *, workspace_id: str, product_id: str,
        object_type: _ObjectType, object_id: str, splitting: bool,
    ) -> ProductBranchMutationFacts:
        """Read the exact branch and references that prevent replacing or deleting it."""
        parameters = {"workspace_id": workspace_id, "product_id": product_id,
                      "object_type": object_type, "object_id": object_id}
        root = db.execute(text(_TREE_CTE +
            "SELECT path FROM tree WHERE object_type=:object_type AND object_id=:object_id"), parameters).scalar_one_or_none()
        if root is None:
            raise LookupError("Product branch not found")
        rows = db.execute(text(_TREE_CTE +
            "SELECT object_type, object_id FROM tree WHERE substr(path,1,length(:root))=:root ORDER BY path"),
            {**parameters, "root": root}).mappings()
        records: list[_HierarchyRecord] = []
        ids: dict[str, list[str]] = {"initiative": [], "epic": [], "story": [], "task": []}
        for row in rows:
            kind = row["object_type"]
            if kind not in ("initiative", "epic", "story", "task"):
                raise ValueError("Invalid Product branch type")
            item = self.readObject(db, workspace_id=workspace_id, object_type=kind, object_id=row["object_id"],
                                   product_id=product_id, project_id=None, sprint_id=None)
            if item is None:
                raise LookupError("Product branch changed during read")
            records.append(item)
            ids[kind].append(item.id)

        def exists(table: str, column: str, values: list[str]) -> bool:
            if not values:
                return False
            statement = text(f"SELECT 1 FROM {table} WHERE {column} IN :ids LIMIT 1").bindparams(
                bindparam("ids", expanding=True))
            return db.execute(statement, {"ids": values}).first() is not None

        protected = any(exists(table, column, values) for table, column, values in (
            ("story_proposals", "story_id", ids["story"]),
            ("sprint_stories", "story_id", ids["story"]),
            ("sprint_scope_events", "story_id", ids["story"]),
            ("sprint_tasks", "task_id", ids["task"]),
            ("sprint_baseline_tasks", "task_id", ids["task"]),
            ("sprint_scope_events", "task_id", ids["task"]),
            ("task_execution_events", "task_id", ids["task"]),
        ))
        # A Story split retains its Tasks, messages and Task allocations; only
        # references to the replaced source itself prevent that replacement.
        message_epics = [] if splitting else ids["epic"]
        message_tasks = ([object_id] if splitting and object_type == "task" else [] if splitting else ids["task"])
        allocation_epics = [] if splitting else ids["epic"]
        allocation_stories = ([object_id] if splitting and object_type == "story" else [] if splitting else ids["story"])
        allocation_tasks = ([object_id] if splitting and object_type == "task" else [] if splitting else ids["task"])
        protected = protected or any(exists(table, column, values) for table, column, values in (
            ("work_messages", "epic_id", message_epics), ("work_messages", "task_id", message_tasks),
            ("work_allocations", "epic_id", allocation_epics), ("work_allocations", "story_id", allocation_stories),
            ("work_allocations", "task_id", allocation_tasks),
        ))
        scoped_ids = [object_id] if splitting else [record.id for record in records]
        if scoped_ids and not protected:
            for table in ("roles", "role_bindings", "security_policies"):
                statement = text(f"SELECT 1 FROM {table} WHERE workspace_id=:workspace_id "
                                 "AND scope_kind='item' AND scope_id IN :ids LIMIT 1").bindparams(
                    bindparam("ids", expanding=True))
                if db.execute(statement, {"workspace_id": workspace_id, "ids": scoped_ids}).first() is not None:
                    protected = True
                    break
        return ProductBranchMutationFacts(tuple(records), protected)

    def replaceSplitSource(
        self,
        db: Session,
        *,
        product_id: str,
        source_type: Literal["story", "task"],
        source_id: str,
        expected_revision: int,
        results: tuple[SplitResultInput, ...],
    ) -> SplitResult:
        from backend.api.product_backlog_controller import (
            SplitResult,
            SplitResultInput,
            _content_fields,
        )

        if source_type not in ("story", "task") or not 2 <= len(results) <= 50:
            raise ValueError("Invalid Product split")
        source_row = db.execute(
            text(_OBJECT_QUERIES[source_type] +
                 "WHERE o.id = :source_id AND p.id = :product_id AND o.revision = :revision"),
            {"source_id": source_id, "product_id": product_id, "revision": expected_revision},
        ).mappings().one_or_none()
        if source_row is None:
            raise LookupError("Split source or revision does not match")
        source = _record(source_type, source_row)
        if isinstance(source, StoryPlanningIntentServerRecord):
            parent_id = source.epic_id
            # A replacement retains context and content, but is new planning
            # work; completion and provisional points do not multiply.
            base: dict[str, JsonValue] = {
                "product_id": product_id, "epic_id": parent_id,
                "default_project_id": source.default_project_id, "persona_id": source.persona_id,
                "work_key": source.work_key, "narrative": source.narrative,
                "description": source.description, "acceptance_criteria": source.acceptance_criteria,
                "horizon": source.horizon.value, "product_complete": False,
                "provisional_points": None,
            }
            table = "stories"
        elif isinstance(source, TaskDeliveryExecutionServerRecord):
            parent_id = source.story_id
            base = {
                "story_id": parent_id, "work_key": source.work_key,
                "description": source.description, "completion_criteria": source.completion_criteria,
                "story_points": None, "workflow_status": "backlog", "completion_percentage": 0,
                "completed": False, "owner_id": None, "blocked": False,
                "reassignment_pending": False, "reassignment_original_owner_id": None,
            }
            table = "tasks"
        else:
            raise ValueError("Invalid split source record")

        replacement_ids: list[str] = []
        for index, result in enumerate(results):
            if not isinstance(result, SplitResultInput) or not isinstance(result.title, str) or not result.title.strip():
                raise ValueError("Each split replacement needs a title")
            fields, columns = _content_fields(source_type, dict(result.fields), creating=True, allow_empty=True)
            if ("title" in fields and fields["title"] != result.title) or columns != result.persistence_fields:
                raise ValueError("Invalid split replacement fields")
            values: dict[str, JsonValue] = {
                **base, **columns, "id": str(uuid.uuid4()), "title": result.title, "revision": 0,
            }
            if isinstance(source, StoryPlanningIntentServerRecord):
                # Preserve the source's placement for the first result; the
                # remaining new Stories are unranked within their horizon.
                values["rank"] = source.rank if index == 0 else None
            names = ", ".join(values)
            placeholders = ", ".join(f":{name}" for name in values)
            db.execute(text(f"INSERT INTO {table} ({names}) VALUES ({placeholders})"), values)
            replacement_ids.append(str(values["id"]))

        task_ids: tuple[str, ...] = ()
        if source_type == "story":
            task_ids = tuple(db.execute(
                text("SELECT id FROM tasks WHERE story_id = :source_id ORDER BY id"),
                {"source_id": source_id},
            ).scalars())
            db.execute(
                text("UPDATE tasks SET story_id = :replacement_id, revision = revision + 1 "
                     "WHERE story_id = :source_id"),
                {"replacement_id": replacement_ids[0], "source_id": source_id},
            )
        deleted = db.execute(
            text(f"DELETE FROM {table} WHERE id = :source_id AND revision = :revision RETURNING id"),
            {"source_id": source_id, "revision": expected_revision},
        ).scalar_one_or_none()
        if deleted is None:
            raise LookupError("Split source revision changed")
        return SplitResult(source_type, source_id, parent_id, tuple(replacement_ids), task_ids)

    def deleteEligibleBranch(
        self,
        db: Session,
        *,
        product_id: str,
        object_type: Literal["initiative", "epic", "story", "task"],
        object_id: str,
        expected_revision: int,
    ) -> DeleteBranchResult:
        # 
        sql = _OBJECT_QUERIES[object_type] + (
            "WHERE o.id = :object_id AND p.id = :product_id "
            "AND o.revision = :expected_revision"
        )
        parameters = {
            "object_id": object_id,
            "product_id": product_id,
            "expected_revision": expected_revision,
        }
        row = _required_row(
            db.execute(text(sql), parameters).mappings().one_or_none(),
            "Product object or revision does not match",
        )
        if object_type == "initiative":
            parent_type: Literal["product", "initiative", "epic", "story"] = "product"
            parent_id: str = row["product_id"]
            db.execute(
                text(
                    "DELETE FROM tasks WHERE story_id IN ("
                    "SELECT s.id FROM stories AS s JOIN epics AS e ON e.id = s.epic_id "
                    "WHERE e.initiative_id = :object_id AND e.product_id = :product_id)"
                ),
                parameters,
            )
            db.execute(
                text(
                    "DELETE FROM stories WHERE epic_id IN ("
                    "SELECT id FROM epics WHERE initiative_id = :object_id "
                    "AND product_id = :product_id)"
                ),
                parameters,
            )
            db.execute(
                text(
                    "DELETE FROM epics WHERE initiative_id = :object_id "
                    "AND product_id = :product_id"
                ),
                parameters,
            )
            table = "initiatives"
        elif object_type == "epic":
            parent_type = "initiative"
            parent_id = row["initiative_id"]
            db.execute(
                text(
                    "DELETE FROM tasks WHERE story_id IN ("
                    "SELECT id FROM stories WHERE epic_id = :object_id "
                    "AND product_id = :product_id)"
                ),
                parameters,
            )
            db.execute(
                text(
                    "DELETE FROM stories WHERE epic_id = :object_id "
                    "AND product_id = :product_id"
                ),
                parameters,
            )
            table = "epics"
        elif object_type == "story":
            parent_type = "epic"
            parent_id = row["epic_id"]
            db.execute(
                text("DELETE FROM tasks WHERE story_id = :object_id"), parameters
            )
            table = "stories"
        else:
            parent_type = "story"
            parent_id = row["story_id"]
            table = "tasks"

        deleted = db.execute(
            text(
                f"DELETE FROM {table} WHERE id = :object_id "
                "AND revision = :expected_revision RETURNING id"
            ),
            parameters,
        ).scalar_one_or_none()
        if deleted is None:
            raise LookupError("Product object revision changed during deletion")
        return DeleteBranchResult(
            object_type=object_type,
            object_id=object_id,
            product_id=product_id,
            parent_type=parent_type,
            parent_id=parent_id,
        )

    def deleteBranch(
        self, db: Session, *, product_id: str, object_type: _ObjectType,
        object_id: str, expected_revision: int,
    ) -> DeleteBranchResult:
        return self.deleteEligibleBranch(
            db, product_id=product_id, object_type=object_type,
            object_id=object_id, expected_revision=expected_revision,
        )

    def createTask(
        self,
        db: Session,
        *,
        story_id: str,
        fields: Mapping[str, JsonValue],
        expected_story_revision: int,
    ) -> TaskDeliveryExecutionServerRecord:
        # 
        required = {
            "work_key",
            "title",
            "description",
            "completion_criteria",
            "story_points",
            "workflow_status",
            "completion_percentage",
            "completed",
            "owner_id",
            "blocked",
            "reassignment_pending",
            "reassignment_original_owner_id",
        }
        if set(fields) != required:
            raise ValueError("Complete canonical Task creation fields are required")
        TaskDeliveryExecutionServerRecord.validate_initial_state(fields)
        raw_points = fields["story_points"]
        points = None if raw_points is None else _require_number(raw_points, "story_points")
        status = TaskWorkflowServerCategory(
            _require_string(fields["workflow_status"], "workflow_status")
        )
        parameters: dict[str, object] = {
            "id": str(uuid.uuid4()),
            "story_id": story_id,
            "expected_story_revision": expected_story_revision,
            "work_key": _require_string(fields["work_key"], "work_key"),
            "title": _require_string(fields["title"], "title"),
            "description": _require_string(fields["description"], "description"),
            "completion_criteria": _require_string(
                fields["completion_criteria"], "completion_criteria"
            ),
            "story_points": points,
            "workflow_status": status.value,
            "completion_percentage": _require_number(
                fields["completion_percentage"], "completion_percentage"
            ),
            "completed": int(_require_bool(fields["completed"], "completed")),
            "owner_id": _require_optional_string(fields["owner_id"], "owner_id"),
            "blocked": int(_require_bool(fields["blocked"], "blocked")),
            "reassignment_pending": int(
                _require_bool(fields["reassignment_pending"], "reassignment_pending")
            ),
            "reassignment_original_owner_id": _require_optional_string(
                fields["reassignment_original_owner_id"],
                "reassignment_original_owner_id",
            ),
        }
        row = db.execute(
            text(
                "INSERT INTO tasks (id, story_id, work_key, title, description, "
                "completion_criteria, story_points, workflow_status, "
                "completion_percentage, completed, owner_id, blocked, "
                "reassignment_pending, reassignment_original_owner_id, revision) "
                "SELECT :id, s.id, :work_key, :title, :description, "
                ":completion_criteria, :story_points, :workflow_status, "
                ":completion_percentage, :completed, :owner_id, :blocked, "
                ":reassignment_pending, :reassignment_original_owner_id, 0 "
                "FROM stories AS s WHERE s.id = :story_id "
                "AND s.revision = :expected_story_revision RETURNING *"
            ),
            parameters,
        ).mappings().one_or_none()
        return _task(_required_row(row, "Story or revision does not match"))

    def saveTask(
        self,
        db: Session,
        *,
        task: TaskDeliveryExecutionServerRecord,
        expected_revision: int,
    ) -> TaskDeliveryExecutionServerRecord:
        row = db.execute(
            text(
                "UPDATE tasks SET work_key = :work_key, title = :title, "
                "description = :description, completion_criteria = :completion_criteria, "
                "story_points = :story_points, workflow_status = :workflow_status, "
                "completion_percentage = :completion_percentage, completed = :completed, "
                "owner_id = :owner_id, blocked = :blocked, "
                "reassignment_pending = :reassignment_pending, "
                "reassignment_original_owner_id = :original_owner_id, "
                "revision = revision + 1 "
                "WHERE id = :id AND story_id = :story_id "
                "AND revision = :expected_revision RETURNING *"
            ),
            {
                "id": task.id,
                "story_id": task.story_id,
                "expected_revision": expected_revision,
                "work_key": task.work_key,
                "title": task.title,
                "description": task.description,
                "completion_criteria": task.completion_criteria,
                "story_points": task.story_points,
                "workflow_status": task.execution.workflow_status.value,
                "completion_percentage": task.execution.completion_percentage,
                "completed": int(task.execution.completed),
                "owner_id": task.owner_id,
                "blocked": int(task.blocked),
                "reassignment_pending": int(task.reassignment_pending),
                "original_owner_id": task.reassignment_original_owner_id,
            },
        ).mappings().one_or_none()
        return _task(_required_row(row, "Task parent or revision does not match"))

    def clearBlocker(
        self, db: Session, *, task_id: str, expected_revision: int
    ) -> TaskDeliveryExecutionServerRecord:
        row = db.execute(
            text(
                "UPDATE tasks SET blocked = 0, revision = revision + 1 "
                "WHERE id = :task_id AND revision = :expected_revision "
                "AND blocked = 1 RETURNING *"
            ),
            {"task_id": task_id, "expected_revision": expected_revision},
        ).mappings().one_or_none()
        return _task(_required_row(row, "Blocked Task or revision does not match"))

    def saveTaskPoints(
        self,
        db: Session,
        *,
        task_id: str,
        points: float | None,
        expected_revision: int,
    ) -> tuple[TaskDeliveryExecutionServerRecord, float | None]:
        # 
        before = db.execute(
            text(
                "SELECT story_points FROM tasks "
                "WHERE id = :task_id AND revision = :expected_revision"
            ),
            {"task_id": task_id, "expected_revision": expected_revision},
        ).mappings().one_or_none()
        previous = _required_row(before, "Task or revision does not match")["story_points"]
        row = db.execute(
            text(
                "UPDATE tasks SET story_points = :points, revision = revision + 1 "
                "WHERE id = :task_id AND revision = :expected_revision RETURNING *"
            ),
            {
                "task_id": task_id,
                "points": points,
                "expected_revision": expected_revision,
            },
        ).mappings().one_or_none()
        return _task(_required_row(row, "Task revision changed during estimate save")), previous

    def updateTaskPoints(
        self,
        db: Session,
        *,
        task_id: str,
        points: float | None,
        expected_revision: int,
    ) -> tuple[TaskDeliveryExecutionServerRecord, float | None]:
        return self.saveTaskPoints(
            db, task_id=task_id, points=points, expected_revision=expected_revision
        )

    def readPersonas(
        self, db: Session, *, product_id: str
    ) -> tuple[ProductPersonaSelectionServerRecord, ...]:
        # 
        rows = db.execute(
            text("SELECT * FROM personas WHERE product_id = :product_id ORDER BY id"),
            {"product_id": product_id},
        ).mappings()
        return tuple(_persona(row) for row in rows)

    def readPersona(
        self, db: Session, *, product_id: str, persona_id: str
    ) -> ProductPersonaSelectionServerRecord | None:
        row = db.execute(
            text("SELECT * FROM personas WHERE product_id = :product_id AND id = :id"),
            {"product_id": product_id, "id": persona_id},
        ).mappings().one_or_none()
        if row is None:
            return None
        return _persona(row)

    def readPersonaProductId(
        self, session: Session, *, workspace_id: str, persona_id: str,
    ) -> str | None:
        value = session.execute(text(
            "SELECT p.id FROM personas AS persona JOIN products AS p ON p.id=persona.product_id "
            "WHERE p.workspace_id=:workspace_id AND persona.id=:persona_id"
        ), {"workspace_id": workspace_id, "persona_id": persona_id}).scalar_one_or_none()
        if value is not None and not isinstance(value, str):
            raise ValueError("Invalid Persona Product relationship")
        return value

    def savePersona(
        self,
        db: Session,
        *,
        product_id: str,
        persona_id: str | None,
        fields: Mapping[str, JsonValue],
        expected_revision: int | None,
    ) -> ProductPersonaSelectionServerRecord:
        allowed = {"name", "description", "attributes"}
        if not fields or set(fields) - allowed:
            raise ValueError("Invalid Persona fields")
        values: dict[str, object] = {}
        for name, value in fields.items():
            if name == "attributes":
                if not isinstance(value, dict):
                    raise ValueError("Persona attributes must be a JSON object")
                values[name] = json.dumps(value, allow_nan=False, separators=(",", ":"))
            else:
                values[name] = _require_string(value, name)

        if persona_id is None:
            if expected_revision is not None or set(fields) != allowed:
                raise ValueError("Persona creation requires all fields and no revision")
            values.update(id=str(uuid.uuid4()), product_id=product_id)
            row = db.execute(
                text(
                    "INSERT INTO personas "
                    "(id, product_id, name, description, attributes, revision) "
                    "VALUES (:id, :product_id, :name, :description, :attributes, 0) "
                    "RETURNING *"
                ),
                values,
            ).mappings().one()
            return _persona(row)

        if expected_revision is None:
            raise ValueError("Persona editing requires an expected revision")
        values.update(
            id=persona_id, product_id=product_id, expected_revision=expected_revision
        )
        assignments = ", ".join(f"{name} = :{name}" for name in fields)
        updated_persona = db.execute(
            text(
                f"UPDATE personas SET {assignments}, revision = revision + 1 "
                "WHERE id = :id AND product_id = :product_id "
                "AND revision = :expected_revision RETURNING *"
            ),
            values,
        ).mappings().one_or_none()
        return _persona(_required_row(updated_persona, "Persona or revision does not match"))


# 
