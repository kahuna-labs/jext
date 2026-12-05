from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Literal, TypeAlias, TypeGuard, Union, cast
from uuid import uuid4

from fastapi import HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy.exc import NoResultFound
from sqlalchemy.orm import Session

from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.api.transport.work_reads import parse_product_hierarchy_query
from backend.contracts.json_values import JsonValue
from backend.domain.categories import AccessDecisionServerCategory, SprintLifecycleServerCategory
from backend.domain.invalidation import product_branch_invalidation, product_content_invalidation, product_persona_invalidation
from backend.domain.product import (
    EpicPriorityPlacementServerRecord,
    InitiativePlanningLaneServerRecord,
    OwnedProductPlanningServerRecord,
    ProductPersonaSelectionServerRecord,
    StoryPlanningIntentServerRecord,
    TaskDeliveryExecutionServerRecord,
)
from backend.domain.security import AUTHORIZATION_ACTION_RULES, PRODUCT_CONTENT_FIELDS, ScopedAccessDecisionServerValue, SecurityResourceScopeServerValue
from backend.domain.sprint import CurrentStoryProposalServerRecord
from backend.domain.work_activity import CanonicalWorkActivityServerRecord
from backend.persistence.product_hierarchy_and_ownership_data_access_manager import ProductHierarchyAndOwnershipDataAccessManager
from backend.persistence.project_and_team_participation_data_access_manager import ProjectAndTeamParticipationDataAccessManager
from backend.persistence.live_invalidation_outbox_data_access_manager import InvalidationCueInput, LiveInvalidationOutboxDataAccessManager
from backend.persistence.sprint_planning_and_delivery_execution_data_access_manager import SprintPlanningAndDeliveryExecutionDataAccessManager
from backend.persistence.sql_alchemy_persistence_boundary import SqlAlchemyPersistenceBoundary
from backend.persistence.work_messages_and_activity_data_access_manager import WorkMessagesAndActivityDataAccessManager
from backend.services.authorization_decision_producer import AuthorizationDecisionProducer

__all__ = ["ProductBacklogController"]

_ObjectType = Literal["initiative", "epic", "story", "task"]
_Record = Union[
    InitiativePlanningLaneServerRecord,
    EpicPriorityPlacementServerRecord,
    StoryPlanningIntentServerRecord,
    TaskDeliveryExecutionServerRecord,
]

# The command is an internal persistence input, not an authorization decision.
# The wire field names are retained for decisions and receipts; persistence uses
# their corresponding column names. Execution, ownership and Task estimates
# are deliberately absent from Product content writes.
_CONTENT_FIELDS: dict[_ObjectType, dict[str, str]] = {
    "initiative": {"title": "title", "description": "description", "notes": "notes"},
    "epic": {"workKey": "work_key", "title": "title", "description": "description",
             "businessValue": "business_value", "defaultProjectId": "default_project_id",
             "horizon": "horizon"},
    "story": {"workKey": "work_key", "title": "title", "narrative": "narrative",
              "description": "description", "acceptanceCriteria": "acceptance_criteria",
              "defaultProjectId": "default_project_id", "personaId": "persona_id",
              "productComplete": "product_complete", "provisionalStoryPoints": "provisional_points",
              "horizon": "horizon"},
    "task": {"workKey": "work_key", "title": "title", "description": "description",
             "completionCriteria": "completion_criteria"},
}


@dataclass(frozen=True)
class ProductContentCreate:
    workspace_id: str
    product_id: str
    object_type: _ObjectType
    parent_id: str
    fields: Mapping[str, JsonValue]
    persistence_fields: Mapping[str, JsonValue]
    operation_id: str | None


@dataclass(frozen=True)
class ProductContentEdit:
    workspace_id: str
    product_id: str
    object_type: _ObjectType
    object_id: str
    expected_revision: int
    fields: Mapping[str, JsonValue]
    persistence_fields: Mapping[str, JsonValue]
    operation_id: str | None


ProductContentChange: TypeAlias = ProductContentCreate | ProductContentEdit


@dataclass(frozen=True)
class ProductContentResult:
    record: _Record
    changed_fields: Mapping[str, JsonValue]
    created: bool


@dataclass(frozen=True)
class SplitResultInput:
    title: str
    fields: Mapping[str, JsonValue]
    persistence_fields: Mapping[str, JsonValue]


@dataclass(frozen=True)
class SplitResult:
    source_type: Literal["story", "task"]
    source_id: str
    parent_id: str
    replacement_ids: tuple[str, ...]
    task_ids: tuple[str, ...]


def _canonical_id(value: JsonValue, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError(f"Invalid {name}")
    return value


def _revision(value: JsonValue) -> int:
    # The browser represents revisions as safe integers.
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 9007199254740991:
        raise ValueError("Invalid expected revision")
    return value


def _content_fields(
    object_type: _ObjectType, value: JsonValue, *, creating: bool,
    allow_empty: bool = False,
) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
    if not _is_json_object(value) or (not value and not allow_empty):
        raise ValueError("Product content fields are required")
    names = _CONTENT_FIELDS[object_type]
    if set(value) - names.keys() or (not creating and "horizon" in value):
        raise ValueError("Unsupported Product content field")
    for name, item in value.items():
        if name in ("defaultProjectId", "personaId"):
            if item is not None:
                _canonical_id(item, name)
        elif name == "productComplete":
            if not isinstance(item, bool):
                raise ValueError("Invalid productComplete")
        elif name == "provisionalStoryPoints":
            if item is not None:
                if isinstance(item, bool) or not isinstance(item, (int, float)) or item < 0:
                    raise ValueError("Invalid provisionalStoryPoints")
                try:
                    points = float(item)
                except OverflowError as exc:
                    raise ValueError("Invalid provisionalStoryPoints") from exc
                if not math.isfinite(points):
                    raise ValueError("Invalid provisionalStoryPoints")
        elif name == "horizon":
            if item not in ("now", "next", "later", "done"):
                raise ValueError("Invalid horizon")
        elif not isinstance(item, str):
            raise ValueError(f"Invalid {name}")
    mapped = {names[name]: item for name, item in value.items()}
    if value.get("provisionalStoryPoints") is not None:
        mapped["provisional_points"] = points
    return dict(value), mapped


def _content_change(
    *, workspace_id: str, product_id: str, object_type: _ObjectType,
    object_id: str | None, body: dict[str, JsonValue],
) -> ProductContentChange:
    creating = object_id is None
    required = {"parentId", "fields"} if creating else {"expectedRevision", "fields"}
    if not required.issubset(body) or set(body) - (required | {"operationId"}):
        raise ValueError("Invalid Product content request")
    operation_id = _canonical_id(body["operationId"], "operationId") if "operationId" in body else None
    fields, persistence_fields = _content_fields(object_type, body["fields"], creating=creating)
    if object_id is None:
        parent_id = _canonical_id(body["parentId"], "parentId")
        if object_type == "initiative" and parent_id != product_id:
            raise ValueError("Initiative parent must be the selected Product")
        return ProductContentCreate(workspace_id, product_id, object_type, parent_id,
                                    fields, persistence_fields, operation_id)
    return ProductContentEdit(workspace_id, product_id, object_type, object_id,
                              _revision(body["expectedRevision"]), fields,
                              persistence_fields, operation_id)


def _split_request(
    object_type: Literal["story", "task"], body: dict[str, JsonValue]
) -> tuple[int, tuple[SplitResultInput, ...]]:
    if set(body) != {"expectedRevision", "results"}:
        raise ValueError("Invalid split request")
    revision = _revision(body["expectedRevision"])
    raw_results = body["results"]
    if not isinstance(raw_results, list) or not 2 <= len(raw_results) <= 50:
        raise ValueError("A split requires two to 50 replacements")
    results: list[SplitResultInput] = []
    for raw in raw_results:
        if not _is_json_object(raw) or set(raw) != {"title", "fields"}:
            raise ValueError("Invalid split replacement")
        title = raw["title"]
        if not isinstance(title, str) or not title.strip():
            raise ValueError("Every split replacement requires a name")
        fields, persistence_fields = _content_fields(
            object_type, raw["fields"], creating=True, allow_empty=True
        )
        if "title" in fields and fields["title"] != title:
            raise ValueError("Split replacement titles do not match")
        results.append(SplitResultInput(title, fields, persistence_fields))
    return revision, tuple(results)


def _persona_request(
    body: dict[str, JsonValue], *, creating: bool
) -> tuple[dict[str, JsonValue], int | None]:
    required = {"fields"} if creating else {"fields", "expectedRevision"}
    if set(body) != required:
        raise ValueError("Invalid Persona request")
    fields = body["fields"]
    allowed = {"name", "description", "attributes"}
    if not _is_json_object(fields) or not fields or set(fields) - allowed:
        raise ValueError("Invalid Persona fields")
    if creating and set(fields) != allowed:
        raise ValueError("Persona creation requires all fields")
    for name, value in fields.items():
        if name == "attributes":
            if not _is_json_object(value):
                raise ValueError("Persona attributes must be an object")
        elif not isinstance(value, str):
            raise ValueError(f"Invalid Persona {name}")
    return dict(fields), None if creating else _revision(body["expectedRevision"])


def _path_value(request: Request, name: str) -> str:
    value = request.path_params.get(name)
    if not isinstance(value, str) or not value or value != value.strip():
        raise HTTPException(status_code=400, detail=f"Invalid {name}")
    return value


def _object_type(request: Request) -> _ObjectType:
    value = _path_value(request, "object_type")
    if value == "initiative":
        return "initiative"
    if value == "epic":
        return "epic"
    if value == "story":
        return "story"
    if value == "task":
        return "task"
    raise HTTPException(status_code=400, detail="Invalid object type")


def _json_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object member")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def _is_json_value(value: object) -> TypeGuard[JsonValue]:
    if value is None or isinstance(value, (bool, int, str)):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_is_json_value(item) for item in value)
    if isinstance(value, dict):
        return all(
            isinstance(key, str) and _is_json_value(item)
            for key, item in value.items()
        )
    return False


def _is_json_object(value: object) -> TypeGuard[dict[str, JsonValue]]:
    return isinstance(value, dict) and all(
        isinstance(key, str) and _is_json_value(item)
        for key, item in value.items()
    )


async def _read_json_object(request: Request) -> dict[str, JsonValue]:
    try:
        value: object = json.loads(
            (await request.body()).decode("utf-8"),
            object_pairs_hook=_json_pairs,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Invalid JSON object") from exc
    if not _is_json_object(value):
        raise HTTPException(status_code=422, detail="Invalid JSON object")
    return value


def _record_identity(record: _Record) -> tuple[_ObjectType, str]:
    if isinstance(record, InitiativePlanningLaneServerRecord):
        return "initiative", record.product_id
    if isinstance(record, EpicPriorityPlacementServerRecord):
        return "epic", record.initiative_id
    if isinstance(record, StoryPlanningIntentServerRecord):
        return "story", record.epic_id
    return "task", record.story_id


class ProductBacklogController:
    """Product-scoped request and result handling."""

    def __init__(self, persistence: SqlAlchemyPersistenceBoundary, protected_request: FastApiProtectedRequestDependency,
                 authorization: AuthorizationDecisionProducer, product: ProductHierarchyAndOwnershipDataAccessManager,
                 sprint: SprintPlanningAndDeliveryExecutionDataAccessManager,
                 outbox: LiveInvalidationOutboxDataAccessManager,
                 work_activity: WorkMessagesAndActivityDataAccessManager) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._authorization = authorization
        self._product = product
        self._sprint = sprint
        self._outbox = outbox
        self._work_activity = work_activity
        self._participation = ProjectAndTeamParticipationDataAccessManager()

    async def _admit_product(self, request: Request) -> AdmittedRequestContext:
        workspace_id = _path_value(request, "workspace_id")
        _path_value(request, "product_id")
        context = await self._protected_request.protectedRequest(request)
        if context.workspace_id != workspace_id:
            raise HTTPException(status_code=403, detail="Workspace context mismatch")
        return context

    def _decision(self, session: Session, context: AdmittedRequestContext, scope: SecurityResourceScopeServerValue,
                  action: str, kind: str, target: str, *, field: str | None = None,
                  relationship: str | None = None) -> ScopedAccessDecisionServerValue:
        decision = self._authorization.evaluate(scope, action, session=session, principal_id=context.account_id,
            resource_kind=kind, resource_id=target, field=field, relationship=relationship)
        if (decision.principal_id != context.account_id or decision.workspace_id != scope.workspace_id
                or decision.action != action or decision.resource_kind != kind or decision.resource_id != target
                or decision.field != field or decision.relationship != relationship or decision.restrictions):
            raise HTTPException(503, "Product disclosure decision unavailable")
        return decision

    @staticmethod
    def _require(decision: ScopedAccessDecisionServerValue) -> None:
        if decision.decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(403, "Product disclosure denied")
        if decision.decision != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(503, "Product disclosure unavailable")

    def _current_product(self, session: Session, context: AdmittedRequestContext, workspace_id: str, product_id: str) -> OwnedProductPlanningServerRecord:
        if context.workspace_id != workspace_id:
            raise HTTPException(403, "Workspace context mismatch")
        state = self._authorization._current_workspace_session(session, context, workspace_id)
        if state == AccessDecisionServerCategory.DENIED:
            raise HTTPException(403, "Workspace session denied")
        if state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(503, "Workspace session unavailable")
        scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
        for field in (None, "id"):
            self._require(self._decision(session, context, scope, "product_read", "product", product_id, field=field))
        product = self._product.readProduct(session, workspace_id=workspace_id, product_id=product_id)
        if product is None:
            raise HTTPException(404, "Product not found")
        return product

    def _record_disclosed(self, session: Session, context: AdmittedRequestContext, scope: SecurityResourceScopeServerValue,
                          record: _Record) -> bool:
        kind, _parent = _record_identity(record)
        values = [self._decision(session, context, scope, "product_read", kind, record.id, field=field)
                  for field in (None, "id", "revision")]
        if any(value.decision == AccessDecisionServerCategory.UNAVAILABLE for value in values):
            raise HTTPException(503, "Work disclosure unavailable")
        return all(value.decision == AccessDecisionServerCategory.ALLOWED for value in values)

    def _control(self, session: Session, context: AdmittedRequestContext, scope: SecurityResourceScopeServerValue,
                 action: str, kind: str, target: str, revision: int, field: str | None = None) -> dict[str, JsonValue]:
        try:
            result = self._authorization.projectControl(session, scope=scope, principal_id=context.account_id,
                action=action, resource_kind=kind, resource_id=target, resource_revision=revision, field=field)
            return cast(dict[str, JsonValue], result.model_dump(mode="json"))
        except ValueError:
            return {"actorId": context.account_id, "workspaceId": scope.workspace_id, "resourceId": target,
                    "action": action, "field": field, "relationship": None, "decision": "unavailable",
                    "resourceRevision": None, "workflowRevision": None, "permittedWorkflowDestinations": []}

    def _task_total(self, session: Session, context: AdmittedRequestContext, product_id: str,
                    branch_type: Literal["product", "initiative", "epic", "story", "task"],
                    branch_id: str) -> dict[str, JsonValue]:
        workspace = context.workspace_id
        if workspace is None:
            raise HTTPException(403, "Workspace context required")
        scope = SecurityResourceScopeServerValue(workspace, "workspace", workspace)
        aggregate = self._decision(session, context, scope, "product_read", branch_type, branch_id, field="derivedTaskPoints")
        if aggregate.decision != AccessDecisionServerCategory.ALLOWED:
            return {"points": None, "unestimatedTaskCount": 0, "complete": False}
        inputs = self._product.readHierarchyTaskPointInputs(session, workspace_id=workspace, product_id=product_id,
            branch_type=branch_type, branch_id=branch_id)
        estimated: list[float] = []
        unestimated = 0
        complete = True
        for task in inputs:
            choices = [self._decision(session, context, scope, "product_read", "task", task.task_id, field=field)
                       for field in (None, "id", "taskPoints")]
            if any(choice.decision != AccessDecisionServerCategory.ALLOWED for choice in choices):
                complete = False
            elif task.story_points is None:
                unestimated += 1
            elif math.isfinite(task.story_points) and task.story_points >= 0:
                estimated.append(task.story_points)
            else:
                complete = False
        try:
            total = math.fsum(estimated) if complete else None
            if total is not None and not math.isfinite(total):
                total, complete = None, False
        except (ValueError, OverflowError):
            total, complete = None, False
        return {"points": total, "unestimatedTaskCount": unestimated, "complete": complete}

    def _current_proposal(self, session: Session, context: AdmittedRequestContext,
                          story: StoryPlanningIntentServerRecord) -> tuple[bool, JsonValue]:
        workspace = context.workspace_id
        if workspace is None:
            raise HTTPException(403, "Workspace context required")
        scope = SecurityResourceScopeServerValue(workspace, "workspace", workspace)
        if self._decision(session, context, scope, "product_read", "story", story.id, field="proposal").decision != AccessDecisionServerCategory.ALLOWED:
            return False, None
        proposal = self._sprint.readProposal(session, story_id=story.id)
        if proposal is None:
            return True, None
        project_id = self._sprint.readSprintProjectId(session, workspace_id=workspace, sprint_id=proposal.sprint_id)
        if project_id is None:
            return False, None
        facts = self._participation.reads(session, workspace_id=workspace, project_id=project_id)
        if len(facts.projects) != 1 or facts.projects[0].product_id != story.product_id:
            return False, None
        project = facts.projects[0]
        project_scope = SecurityResourceScopeServerValue(workspace, "project", project_id)
        for action, kind, target in (("proposal_project_read", "project", project_id),
                                     ("proposal_sprint_read", "sprint", proposal.sprint_id)):
            if any(self._decision(session, context, project_scope, action, kind, target, field=field).decision
                   != AccessDecisionServerCategory.ALLOWED for field in (None, "id")):
                return False, None
        if (not proposal.proposal_id or proposal.proposal_id != proposal.proposal_id.strip()
                or not proposal.sprint_id or proposal.sprint_id != proposal.sprint_id.strip()
                or type(proposal.revision) is not int or not 0 <= proposal.revision <= (1 << 53) - 1):
            return False, None
        result: dict[str, JsonValue] = {"proposalId": proposal.proposal_id, "storyId": story.id,
            "projectId": project_id, "sprintId": proposal.sprint_id, "revision": proposal.revision, "eligible": None}
        if (type(project.revision) is int and 0 <= project.revision <= (1 << 53) - 1
                and self._decision(session, context, project_scope, "proposal_project_read", "project", project_id, field="revision").decision == AccessDecisionServerCategory.ALLOWED):
            result["projectRevision"] = project.revision
        sprint_revision = self._decision(session, context, project_scope, "sprint_read", "sprint", proposal.sprint_id, field="revision")
        sprint_state = self._decision(session, context, project_scope, "sprint_read", "sprint", proposal.sprint_id, field="state")
        eligibility = self._decision(session, context, project_scope, "proposal_eligibility_read", "story", story.id)
        if sprint_revision.decision == AccessDecisionServerCategory.ALLOWED or sprint_state.decision == AccessDecisionServerCategory.ALLOWED:
            try:
                sprint = self._sprint.readCapacitySprint(session, workspace_id=workspace, project_id=project_id, sprint_id=proposal.sprint_id)
                if sprint.team_id != project.team_id:
                    return False, None
                if sprint_revision.decision == AccessDecisionServerCategory.ALLOWED and type(sprint.revision) is int and 0 <= sprint.revision <= (1 << 53) - 1:
                    result["sprintRevision"] = sprint.revision
                if sprint_state.decision == AccessDecisionServerCategory.ALLOWED and eligibility.decision == AccessDecisionServerCategory.ALLOWED:
                    candidates = self._sprint.readProposedStories(session, workspace_id=workspace, project_id=project_id,
                                                                  sprint_id=proposal.sprint_id, product_id=story.product_id)
                    matching = [candidate for candidate in candidates if candidate.story.id == story.id]
                    if len(matching) == 1:
                        result["eligible"] = (sprint.lifecycle.state in (SprintLifecycleServerCategory.DRAFT,
                            SprintLifecycleServerCategory.PLANNED, SprintLifecycleServerCategory.ACTIVE)
                            and not matching[0].admitted_in_destination
                            and not matching[0].admitted_in_other_open_sprint)
            except (NoResultFound, ValueError):
                return False, None
        return True, result

    def _project_record(self, session: Session, context: AdmittedRequestContext, product_id: str,
                        record: _Record) -> dict[str, JsonValue]:
        workspace = context.workspace_id
        if workspace is None:
            raise HTTPException(403, "Workspace context required")
        scope = SecurityResourceScopeServerValue(workspace, "workspace", workspace)
        kind, parent_id = _record_identity(record)
        if not self._record_disclosed(session, context, scope, record):
            raise HTTPException(403, "Work disclosure denied")
        if type(record.revision) is not int or not 0 <= record.revision <= (1 << 53) - 1:
            raise HTTPException(503, "Work revision unavailable")
        values: dict[str, JsonValue] = {"parentId": parent_id, "title": record.title, "description": record.description}
        if isinstance(record, InitiativePlanningLaneServerRecord):
            values.update({"notes": record.notes, "rank": record.rank})
        elif isinstance(record, EpicPriorityPlacementServerRecord):
            values.update({"workKey": record.work_key, "businessValue": record.business_value,
                "defaultProjectId": record.default_project_id, "horizon": record.horizon.value, "rank": record.rank})
        elif isinstance(record, StoryPlanningIntentServerRecord):
            values.update({"workKey": record.work_key, "narrative": record.narrative,
                "acceptanceCriteria": record.acceptance_criteria, "defaultProjectId": record.default_project_id,
                "personaId": record.persona_id, "productComplete": record.product_complete,
                "provisionalStoryPoints": record.provisional_points, "horizon": record.horizon.value, "rank": record.rank})
        else:
            values.update({"workKey": record.work_key, "completionCriteria": record.completion_criteria,
                "taskPoints": record.story_points, "ownerId": record.owner_id,
                "workflowStatus": record.execution.workflow_status.value,
                "completionPercentage": record.execution.completion_percentage, "completed": record.execution.completed,
                "blocked": record.blocked, "reassignmentPending": record.reassignment_pending})
        item: dict[str, JsonValue] = {"objectType": kind, "id": record.id, "revision": record.revision}
        for field, value in values.items():
            if self._decision(session, context, scope, "product_read", kind, record.id, field=field).decision != AccessDecisionServerCategory.ALLOWED:
                continue
            if field == "parentId":
                if self._decision(session, context, scope, "product_read", kind, record.id,
                                  relationship="parent").decision != AccessDecisionServerCategory.ALLOWED:
                    continue
                parent_kind = {"initiative": "product", "epic": "initiative", "story": "epic", "task": "story"}[kind]
                if self._decision(session, context, scope, "product_read", parent_kind, parent_id, field="id").decision != AccessDecisionServerCategory.ALLOWED:
                    continue
            if field == "personaId" and isinstance(value, str):
                if self._decision(session, context, scope, "persona_read", "persona", value, field="id").decision != AccessDecisionServerCategory.ALLOWED:
                    continue
                if self._decision(session, context, scope, "persona_read", "persona", value,
                                  relationship="product").decision != AccessDecisionServerCategory.ALLOWED:
                    continue
            item[field] = value
        if self._decision(session, context, scope, "product_read", kind, record.id, field="derivedTaskPoints").decision == AccessDecisionServerCategory.ALLOWED:
            item["derivedTaskPoints"] = self._task_total(session, context, product_id, kind, record.id)
        if isinstance(record, StoryPlanningIntentServerRecord):
            disclosed, proposal = self._current_proposal(session, context, record)
            if disclosed:
                item["proposal"] = proposal
            admissions: list[JsonValue] = []
            for project_id, membership in self._sprint.readStoryActiveMembershipScopes(
                    session, workspace_id=workspace, product_id=product_id, story_id=record.id):
                project_scope = SecurityResourceScopeServerValue(workspace, "project", project_id)
                # Product readability alone does not reveal a delivery relationship.
                checks = [self._decision(session, context, project_scope, "delivery_work_read", "story", record.id, field=field)
                          for field in (None, "id")]
                checks.append(self._decision(session, context, project_scope, "delivery_work_read", "story", record.id,
                                             relationship="sprint"))
                if any(value.decision != AccessDecisionServerCategory.ALLOWED for value in checks):
                    continue
                admission: dict[str, JsonValue] = {"storyId": record.id}
                if all(self._decision(session, context, project_scope, "project_read", "project", project_id, field=field).decision
                       == AccessDecisionServerCategory.ALLOWED for field in (None, "id")):
                    admission["projectId"] = project_id
                if all(self._decision(session, context, project_scope, "sprint_read", "sprint", membership.sprint_id, field=field).decision
                       == AccessDecisionServerCategory.ALLOWED for field in (None, "id")):
                    admission["sprintId"] = membership.sprint_id
                admissions.append(admission)
            if admissions:
                item["admissions"] = admissions
        actions: list[str] = ["product_content_update", "product_delete", "activity_product_read", "attachment_product_read"]
        if kind in ("initiative", "epic", "story"):
            actions.append("product_content_create")
        if kind in ("initiative", "epic"):
            actions.append("product_move_destination")
        if kind == "initiative":
            actions.append("initiative_rank")
        if kind in ("epic", "story"):
            actions.append("product_move_source")
        if kind in ("story", "task"):
            actions.append("product_split")
        if kind in ("epic", "story", "task"):
            actions.append("product_handoff")
        if kind in ("epic", "task"):
            actions.extend(("discussion_read", "comment_create"))
        controls: list[JsonValue] = []
        child_kind = {"initiative": "epic", "epic": "story", "story": "task"}.get(kind)
        for action in actions:
            controls.append(self._control(session, context, scope, action, kind, record.id, record.revision))
            if action == "product_content_update":
                fields = PRODUCT_CONTENT_FIELDS[kind] - {"horizon"}
            elif action == "product_content_create" and child_kind is not None:
                fields = PRODUCT_CONTENT_FIELDS[child_kind]
            elif action in ("product_move_source", "initiative_rank"):
                fields = AUTHORIZATION_ACTION_RULES[action].fields
            else:
                fields = frozenset()
            for field in sorted(fields):
                controls.append(self._control(session, context, scope, action, kind, record.id, record.revision, field))
        item["controls"] = controls
        return item

    def _project_persona(self, session: Session, context: AdmittedRequestContext, product_id: str,
                         persona: ProductPersonaSelectionServerRecord) -> dict[str, JsonValue] | None:
        workspace = context.workspace_id
        if workspace is None or persona.product_id != product_id or not persona.id or persona.id != persona.id.strip():
            raise HTTPException(503, "Persona facts do not match Product")
        if type(persona.revision) is not int or not 0 <= persona.revision <= (1 << 53) - 1:
            raise HTTPException(503, "Persona revision unavailable")
        scope = SecurityResourceScopeServerValue(workspace, "workspace", workspace)
        disclosed = [self._decision(session, context, scope, "persona_read", "persona", persona.id, field=field)
                     for field in (None, "id", "revision")]
        disclosed.append(self._decision(session, context, scope, "persona_read", "persona", persona.id, relationship="product"))
        if any(value.decision == AccessDecisionServerCategory.UNAVAILABLE for value in disclosed):
            raise HTTPException(503, "Persona disclosure unavailable")
        if any(value.decision != AccessDecisionServerCategory.ALLOWED for value in disclosed):
            return None
        item: dict[str, JsonValue] = {"id": persona.id, "revision": persona.revision}
        for field in ("name", "description", "attributes"):
            if self._decision(session, context, scope, "persona_read", "persona", persona.id, field=field).decision == AccessDecisionServerCategory.ALLOWED:
                item[field] = cast(JsonValue, getattr(persona, field))
        item["controls"] = [self._control(session, context, scope, "persona_manage", "persona", persona.id,
            persona.revision, field) for field in (None, "name", "description", "attributes")]
        return item

    async def readObject(self, request: Request) -> Response:
        context = await self._admit_product(request)
        if request.method != "GET" or request.query_params:
            raise HTTPException(422, "Invalid Product object read")
        workspace_id, product_id = _path_value(request, "workspace_id"), _path_value(request, "product_id")
        kind, object_id = _object_type(request), _path_value(request, "object_id")
        def read(session: Session) -> dict[str, JsonValue]:
            self._current_product(session, context, workspace_id, product_id)
            record = self._product.readObject(session, workspace_id=workspace_id, object_type=kind,
                object_id=object_id, product_id=product_id, project_id=None, sprint_id=None)
            if record is None:
                raise HTTPException(404, "Product work object not found")
            return self._project_record(session, context, product_id, record)
        return JSONResponse(await run_in_threadpool(self._persistence.runReadOnly, read))

    async def saveObject(self, request: Request) -> Response:
        if request.method != "PATCH":
            raise HTTPException(status_code=405, detail="Method not allowed")
        return await self.saveContent(request)

    async def readHierarchy(self, request: Request) -> Response:
        context = await self._admit_product(request)
        if request.method != "GET":
            raise HTTPException(405, "Method not allowed")
        if any(len(request.query_params.getlist(key)) != 1 for key in request.query_params):
            raise HTTPException(status_code=422, detail="Duplicate hierarchy query parameter")
        workspace_id, product_id = _path_value(request, "workspace_id"), _path_value(request, "product_id")
        try:
            selection, continuation = parse_product_hierarchy_query(request.query_params, product_id=product_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        def read(session: Session) -> dict[str, JsonValue]:
            product = self._current_product(session, context, workspace_id, product_id)
            scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            branch_type = selection["branchType"]
            branch_id = selection["branchId"]
            total_kind: Literal["product", "initiative", "epic", "story", "task"] = "product"
            total_id = product_id
            if branch_id is not None and branch_type != "product":
                possible: tuple[_ObjectType, ...] = ("initiative", "epic", "story", "task")
                kinds = possible if branch_type is None else (cast(_ObjectType, branch_type),)
                matches = [record for kind in kinds if (record := self._product.readObject(session,
                    workspace_id=workspace_id, object_type=kind, object_id=branch_id, product_id=product_id,
                    project_id=None, sprint_id=None)) is not None]
                if not matches:
                    raise HTTPException(404, "Product hierarchy branch not found")
                if len(matches) != 1:
                    raise HTTPException(422, "Product hierarchy branch is ambiguous")
                if not self._record_disclosed(session, context, scope, matches[0]):
                    raise HTTPException(403, "Product hierarchy branch denied")
                total_kind, _ = _record_identity(matches[0])
                total_id = branch_id

            def disclosure(record: _Record) -> bool:
                return self._record_disclosed(session, context, scope, record)

            def filter_disclosure(record: _Record, filters: Mapping[str, str]) -> bool:
                return disclosure(record)

            def filter_field_disclosure(record: _Record, field: str) -> bool:
                kind, _ = _record_identity(record)
                decision = self._decision(session, context, scope, "product_read", kind, record.id, field=field)
                if decision.decision == AccessDecisionServerCategory.UNAVAILABLE:
                    raise HTTPException(503, "Hierarchy filter disclosure unavailable")
                return decision.decision == AccessDecisionServerCategory.ALLOWED

            persona_access = self._decision(session, context, scope, "persona_read", "product", product_id).decision
            try:
                page = self._product.readHierarchyBranch(session, actor_id=context.account_id, session_id=context.session_id,
                    workspace_id=workspace_id, product_id=product_id, branch_type=branch_type, branch_id=branch_id,
                    filters=cast(dict[str, JsonValue], dict(selection["filters"])), continuation=continuation, page_size=selection["pageSize"],
                    filter_disclosure=filter_disclosure, filter_field_disclosure=filter_field_disclosure, record_disclosure=disclosure,
                    include_personas=persona_access == AccessDecisionServerCategory.ALLOWED)
            except LookupError as exc:
                raise HTTPException(404, "Product hierarchy not found") from exc
            except ValueError as exc:
                raise HTTPException(422, "Invalid hierarchy selection or continuation") from exc
            total = self._task_total(session, context, product_id, total_kind, total_id)
            return self.buildHierarchyProjection(session, context, product, cast(dict[str, JsonValue], selection),
                page.records, page.personas if persona_access == AccessDecisionServerCategory.ALLOWED else None,
                total, page.continuation)

        return JSONResponse(await run_in_threadpool(self._persistence.runReadOnly, read))

    async def readPersonas(self, request: Request) -> Response:
        context = await self._admit_product(request)
        if request.method != "GET" or request.query_params:
            raise HTTPException(422, "Invalid Persona collection read")
        workspace_id, product_id = _path_value(request, "workspace_id"), _path_value(request, "product_id")
        def read(session: Session) -> dict[str, JsonValue]:
            self._current_product(session, context, workspace_id, product_id)
            scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            self._require(self._decision(session, context, scope, "persona_read", "product", product_id))
            personas: list[JsonValue] = []
            seen: set[str] = set()
            for persona in self._product.readPersonas(session, product_id=product_id):
                if persona.id in seen:
                    raise HTTPException(503, "Duplicate Persona identity")
                seen.add(persona.id)
                item = self._project_persona(session, context, product_id, persona)
                if item is not None:
                    personas.append(item)
            return {"personas": personas}
        return JSONResponse(await run_in_threadpool(self._persistence.runReadOnly, read))

    async def split(self, request: Request) -> Response:
        context = await self._admit_product(request)
        if request.method != "POST" or request.query_params:
            raise HTTPException(422, "Invalid split request")
        object_type = _object_type(request)
        object_id = _path_value(request, "object_id")
        if object_type not in ("story", "task"):
            raise HTTPException(status_code=400, detail="Only Stories and Tasks can be split")
        body = await _read_json_object(request)
        try:
            _split_request(object_type, body)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        command: dict[str, JsonValue] = {"operation": "split", **body}
        result = await run_in_threadpool(self._persistence.runTransaction,
            lambda session: self.commitSplitOrDelete(session, context, _path_value(request, "workspace_id"),
                _path_value(request, "product_id"), object_type, object_id, command))
        return JSONResponse(result)

    async def delete(self, request: Request) -> Response:
        context = await self._admit_product(request)
        if request.method != "DELETE" or request.query_params:
            raise HTTPException(422, "Invalid deletion request")
        object_type, object_id = _object_type(request), _path_value(request, "object_id")
        body = await _read_json_object(request)
        try:
            if set(body) != {"expectedRevision"}:
                raise ValueError("Invalid Product deletion request")
            _revision(body["expectedRevision"])
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        command: dict[str, JsonValue] = {"operation": "delete", **body}
        result = await run_in_threadpool(self._persistence.runTransaction,
            lambda session: self.commitSplitOrDelete(session, context, _path_value(request, "workspace_id"),
                _path_value(request, "product_id"), object_type, object_id, command))
        return JSONResponse(result)

    async def readPersona(self, request: Request) -> Response:
        context = await self._admit_product(request)
        if request.method != "GET" or request.query_params:
            raise HTTPException(422, "Invalid Persona read")
        workspace_id, product_id = _path_value(request, "workspace_id"), _path_value(request, "product_id")
        persona_id = _path_value(request, "persona_id")
        def read(session: Session) -> dict[str, JsonValue]:
            self._current_product(session, context, workspace_id, product_id)
            scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            self._require(self._decision(session, context, scope, "persona_read", "product", product_id))
            persona = self._product.readPersona(session, product_id=product_id, persona_id=persona_id)
            if persona is None:
                raise HTTPException(404, "Persona not found in Product")
            item = self._project_persona(session, context, product_id, persona)
            if item is None:
                raise HTTPException(403, "Persona disclosure denied")
            return {"personas": [item]}
        return JSONResponse(await run_in_threadpool(self._persistence.runReadOnly, read))

    async def savePersona(self, request: Request) -> Response:
        context = await self._admit_product(request)
        if request.query_params:
            raise HTTPException(422, "Invalid Persona write selection")
        workspace_id, product_id = _path_value(request, "workspace_id"), _path_value(request, "product_id")
        if request.method == "PATCH":
            persona_id: str | None = _path_value(request, "persona_id")
        elif request.method != "POST":
            raise HTTPException(status_code=405, detail="Method not allowed")
        else:
            persona_id = None
        body = await _read_json_object(request)
        try:
            fields, expected_revision = _persona_request(body, creating=persona_id is None)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        def write(session: Session) -> dict[str, JsonValue]:
            self._current_product(session, context, workspace_id, product_id)
            scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            self._require(self._decision(session, context, scope, "persona_manage", "product", product_id))
            if persona_id is not None:
                current = self._product.readPersona(session, product_id=product_id, persona_id=persona_id)
                if current is None:
                    raise HTTPException(404, "Persona not found in Product")
                if expected_revision is None or current.revision != expected_revision:
                    raise HTTPException(409, "Persona revision conflict")
                if current.revision >= (1 << 53) - 1:
                    raise HTTPException(409, "Persona revision cannot advance")
                self._require(self._decision(session, context, scope, "persona_manage", "persona", persona_id))
            target_kind, target_id = ("product", product_id) if persona_id is None else ("persona", persona_id)
            for field in fields:
                self._require(self._decision(session, context, scope, "persona_manage", target_kind, target_id, field=field))
            try:
                saved = self._product.savePersona(session, product_id=product_id, persona_id=persona_id,
                                                   fields=fields, expected_revision=expected_revision)
            except LookupError as exc:
                raise HTTPException(409, "Persona revision conflict") from exc
            cue_kind, cue_scope = product_persona_invalidation(product_id, saved.id)
            self._outbox.recordCue(session, InvalidationCueInput(workspace_id, cue_scope, cue_kind))
            return {"id": saved.id, "productId": product_id, "changedFields": cast(list[JsonValue], sorted(fields)), "revision": saved.revision}
        return JSONResponse(await run_in_threadpool(self._persistence.runTransaction, write))

    async def read(self, request: Request) -> Response:
        if request.method != "GET":
            raise HTTPException(status_code=405, detail="Method not allowed")
        if "object_type" in request.path_params and "object_id" in request.path_params:
            return await self.readObject(request)
        if "object_type" not in request.path_params and "object_id" not in request.path_params:
            return await self.readHierarchy(request)
        raise HTTPException(status_code=400, detail="Invalid Product read path")

    async def saveContent(self, request: Request) -> Response:
        context = await self._admit_product(request)
        if request.query_params:
            raise HTTPException(422, "Invalid Product content selection")
        object_type = _object_type(request)
        object_id: str | None = None
        if request.method == "PATCH":
            object_id = _path_value(request, "object_id")
        elif request.method != "POST" or "object_id" in request.path_params:
            raise HTTPException(status_code=405, detail="Method not allowed")
        body = await _read_json_object(request)
        try:
            change = _content_change(
                workspace_id=_path_value(request, "workspace_id"),
                product_id=_path_value(request, "product_id"),
                object_type=object_type,
                object_id=object_id,
                body=body,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        def write(session: Session) -> dict[str, JsonValue]:
            self._current_product(session, context, change.workspace_id, change.product_id)
            scope = SecurityResourceScopeServerValue(change.workspace_id, "workspace", change.workspace_id)
            previous: _Record | None = None
            target_kind: str
            if isinstance(change, ProductContentCreate):
                parent_kind = cast(Literal["product", "initiative", "epic", "story"], {
                    "initiative": "product", "epic": "initiative", "story": "epic", "task": "story"
                }[change.object_type])
                target_id = change.parent_id
                if parent_kind != "product":
                    parent = self._product.readObject(session, workspace_id=change.workspace_id, object_type=parent_kind,
                        object_id=target_id, product_id=change.product_id, project_id=None, sprint_id=None)
                    if parent is None:
                        raise HTTPException(404, "Product parent not found")
                    if not self._record_disclosed(session, context, scope, parent):
                        raise HTTPException(403, "Product parent disclosure denied")
                elif target_id != change.product_id:
                    raise HTTPException(422, "Initiative parent must be the selected Product")
                action, target_kind = "product_content_create", parent_kind
            else:
                target_id, target_kind = change.object_id, change.object_type
                previous = self._product.readObject(session, workspace_id=change.workspace_id,
                    object_type=change.object_type, object_id=change.object_id, product_id=change.product_id,
                    project_id=None, sprint_id=None)
                if previous is None:
                    raise HTTPException(404, "Product work object not found")
                if not self._record_disclosed(session, context, scope, previous):
                    raise HTTPException(403, "Product work disclosure denied")
                if previous.revision != change.expected_revision or previous.revision >= (1 << 53) - 1:
                    raise HTTPException(409, "Product content revision conflict")
                action = "product_content_update"
            self._require(self._decision(session, context, scope, action, target_kind, target_id))
            for field in change.fields:
                self._require(self._decision(session, context, scope, action, target_kind, target_id, field=field))
                if previous is not None:
                    self._require(self._decision(session, context, scope, "product_read", target_kind, target_id, field=field))

            selected_project = change.fields.get("defaultProjectId")
            if isinstance(selected_project, str):
                facts = self._participation.reads(session, workspace_id=change.workspace_id, project_id=selected_project)
                product_ids = [project.product_id for project in facts.projects] + [project.product_id for project in facts.unassociated_projects]
                if len(product_ids) != 1 or product_ids[0] != change.product_id:
                    raise HTTPException(422, "Default Project does not belong to the Product")
            selected_persona = change.fields.get("personaId")
            if isinstance(selected_persona, str):
                if self._product.readPersona(session, product_id=change.product_id, persona_id=selected_persona) is None:
                    raise HTTPException(422, "Persona does not belong to the Product")

            def changed_values(record: _Record) -> dict[str, JsonValue]:
                result: dict[str, JsonValue] = {}
                for column in change.persistence_fields:
                    value = getattr(record, column)
                    if isinstance(value, Enum):
                        value = value.value
                    if not _is_json_value(value):
                        raise ValueError("Invalid committed content value")
                    result[column] = value
                return result

            try:
                committed = self._product.saveContent(session, change=change)
            except LookupError as exc:
                raise HTTPException(409, "Product content or parent revision conflict") from exc
            except ValueError as exc:
                raise HTTPException(422, "Invalid Product content") from exc
            if type(committed.record.revision) is not int or not 0 <= committed.record.revision <= (1 << 53) - 1:
                raise HTTPException(503, "Committed Product revision unavailable")
            activity = CanonicalWorkActivityServerRecord(
                id=str(uuid4()), object_type=object_type, object_id=committed.record.id,
                actor_id=context.account_id, action="Product content created" if committed.created else "Product content updated",
                before=None if previous is None else changed_values(previous), after=changed_values(committed.record),
                recorded_at_utc=datetime.now(timezone.utc),
            )
            self._work_activity.recordActivity(session, activity)
            _, parent_id = _record_identity(committed.record)
            cue_kind, cue_scope = product_content_invalidation(change.product_id, object_type, committed.record.id, parent_id)
            self._outbox.recordCue(session, InvalidationCueInput(change.workspace_id, cue_scope, cue_kind))
            return self.confirmContentResult(committed.record, dict(committed.changed_fields), activity,
                committed.created, product_id=change.product_id, affected_scopes=(cue_scope,))

        return JSONResponse(await run_in_threadpool(self._persistence.runTransaction, write))

    def confirmContentResult(
        self,
        record: Union[
            InitiativePlanningLaneServerRecord,
            EpicPriorityPlacementServerRecord,
            StoryPlanningIntentServerRecord,
            TaskDeliveryExecutionServerRecord,
        ],
        changed_fields: dict[str, JsonValue],
        activity: CanonicalWorkActivityServerRecord | None,
        created: bool,
        *,
        product_id: str,
        affected_scopes: Sequence[dict[str, JsonValue]],
    ) -> dict[str, JsonValue]:
        object_type, parent_id = _record_identity(record)
        if not isinstance(record, TaskDeliveryExecutionServerRecord) and record.product_id != product_id:
            raise ValueError("Record does not match the Product")
        if activity is not None and (
            activity.object_type != object_type or activity.object_id != record.id
        ):
            raise ValueError("Activity does not match the changed object")
        result: dict[str, JsonValue] = {
            "objectType": object_type,
            "objectId": record.id,
            "productId": product_id,
            "parentId": parent_id,
            "revision": record.revision,
            "changedFields": list(changed_fields),
            "created": created,
            "affectedScopes": list(affected_scopes),
            "activityId": activity.id if activity is not None else None,
        }
        return result

    def buildHierarchyProjection(
        self,
        session: Session,
        context: AdmittedRequestContext,
        product: OwnedProductPlanningServerRecord,
        selection: dict[str, JsonValue],
        records: Sequence[_Record],
        personas: Sequence[ProductPersonaSelectionServerRecord] | None,
        totals: dict[str, JsonValue],
        continuation: str | None,
    ) -> dict[str, JsonValue]:
        workspace = context.workspace_id
        if workspace is None or product.workspace_id != workspace:
            raise HTTPException(503, "Product hierarchy scope mismatch")
        scope = SecurityResourceScopeServerValue(workspace, "workspace", workspace)
        product_fields: dict[str, JsonValue] = {}
        for field in ("name", "goal", "summary"):
            if self._decision(session, context, scope, "product_read", "product", product.id, field=field).decision == AccessDecisionServerCategory.ALLOWED:
                product_fields[field] = cast(JsonValue, getattr(product, field))
        revision_access = self._decision(session, context, scope, "product_read", "product", product.id, field="revision")
        if revision_access.decision == AccessDecisionServerCategory.UNAVAILABLE:
            raise HTTPException(503, "Product revision disclosure unavailable")
        if revision_access.decision == AccessDecisionServerCategory.ALLOWED:
            if type(product.revision) is not int or not 0 <= product.revision <= (1 << 53) - 1:
                raise HTTPException(503, "Product revision unavailable")
            product_fields["revision"] = product.revision
            product_fields["controls"] = [
                *[self._control(session, context, scope, "product_content_create", "product", product.id, product.revision, field)
                  for field in (None, *sorted(PRODUCT_CONTENT_FIELDS["initiative"]))],
                *[self._control(session, context, scope, "persona_manage", "product", product.id, product.revision, field)
                  for field in (None, "name", "description", "attributes")],
            ]
        items: list[JsonValue] = []
        seen: set[tuple[str, str]] = set()
        for record in records:
            kind, _ = _record_identity(record)
            identity = (kind, record.id)
            if identity in seen:
                raise HTTPException(503, "Duplicate Product hierarchy object")
            seen.add(identity)
            current = self._product.readObject(session, workspace_id=workspace, object_type=kind, object_id=record.id,
                product_id=product.id, project_id=None, sprint_id=None)
            if current != record:
                raise HTTPException(503, "Product hierarchy facts do not match the originating scope")
            if self._record_disclosed(session, context, scope, record):
                items.append(self._project_record(session, context, product.id, record))
        result: dict[str, JsonValue] = {"actorId": context.account_id, "workspaceId": workspace,
            "productId": product.id, "selection": selection, "items": items, "derivedTaskPoints": totals,
            "complete": continuation is None, "continuation": continuation}
        if product_fields:
            result["product"] = product_fields
        if personas is not None:
            projected: list[JsonValue] = []
            persona_ids: set[str] = set()
            try:
                for persona in personas:
                    if persona.id in persona_ids:
                        raise HTTPException(503, "Duplicate Persona identity")
                    persona_ids.add(persona.id)
                    item = self._project_persona(session, context, product.id, persona)
                    if item is not None:
                        projected.append(item)
            except HTTPException as exc:
                if exc.status_code != 503:
                    raise
            else:
                result["personas"] = projected
        return result

    def buildSplitResult(
        self,
        source_type: str,
        source_id: str,
        replacement_ids: Sequence[str],
        parent_id: str,
        task_ids: Sequence[str],
    ) -> dict[str, JsonValue]:
        if source_type not in ("story", "task"):
            raise ValueError("Only Stories and Tasks can be split")
        if not 2 <= len(replacement_ids) <= 50:
            raise ValueError("A split requires two to 50 replacements")
        _canonical_id(source_id, "sourceId")
        _canonical_id(parent_id, "parentId")
        for replacement_id in replacement_ids:
            _canonical_id(replacement_id, "replacementId")
        if len(set(replacement_ids)) != len(replacement_ids) or source_id in replacement_ids:
            raise ValueError("Split replacement identities must be distinct")
        for task_id in task_ids:
            _canonical_id(task_id, "taskId")
        if len(set(task_ids)) != len(task_ids) or (source_type == "task" and task_ids):
            raise ValueError("Invalid split Task associations")
        result: dict[str, JsonValue] = {
            "sourceType": source_type,
            "sourceId": source_id,
            "replacementIds": [item for item in replacement_ids],
            "parentType": "epic" if source_type == "story" else "story",
            "parentId": parent_id,
        }
        if source_type == "story":
            result["taskIds"] = [item for item in task_ids]
        return result

    def buildDeleteResult(
        self,
        source_type: str,
        source_id: str,
        parent_id: str,
        product_id: str,
    ) -> dict[str, JsonValue]:
        parent_types = {
            "initiative": "product",
            "epic": "initiative",
            "story": "epic",
            "task": "story",
        }
        if source_type not in parent_types:
            raise ValueError("Invalid deleted object type")
        _canonical_id(source_id, "sourceId")
        _canonical_id(parent_id, "parentId")
        _canonical_id(product_id, "productId")
        if source_type == "initiative" and parent_id != product_id:
            raise ValueError("Initiative parent must be the Product")
        return {
            "sourceType": source_type,
            "sourceId": source_id,
            "parentType": parent_types[source_type],
            "parentId": parent_id,
            "productId": product_id,
        }

    async def persona(self, request: Request) -> Response:
        # 
        if request.method == "GET":
            if "persona_id" in request.path_params:
                return await self.readPersona(request)
            return await self.readPersonas(request)
        if request.method == "POST" and "persona_id" not in request.path_params:
            return await self.savePersona(request)
        if request.method == "PATCH" and "persona_id" in request.path_params:
            return await self.savePersona(request)
        raise HTTPException(status_code=405, detail="Method not allowed")

    async def handleProductContent(self, request: Request) -> Response:
        # 
        if request.method == "GET":
            return await self.read(request)
        if request.method in ("POST", "PATCH"):
            return await self.saveContent(request)
        raise HTTPException(status_code=405, detail="Method not allowed")

    async def handleSplitOrDelete(self, request: Request) -> Response:
        # 
        if request.method == "POST" and request.url.path.endswith("/split"):
            return await self.split(request)
        if request.method == "DELETE":
            return await self.delete(request)
        raise HTTPException(status_code=405, detail="Method not allowed")

    def commitSplitOrDelete(
        self,
        session: Session,
        context: AdmittedRequestContext,
        workspace_id: str,
        product_id: str,
        object_type: str,
        object_id: str,
        command: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        if object_type not in ("initiative", "epic", "story", "task"):
            raise ValueError("Invalid Product object type")
        operation = command.get("operation")
        if operation == "split" and object_type in ("story", "task") and set(command) == {"operation", "expectedRevision", "results"}:
            expected_revision, replacements = _split_request(cast(Literal["story", "task"], object_type), {"expectedRevision": command["expectedRevision"],
                                                                           "results": command["results"]})
        elif operation == "delete" and set(command) == {"operation", "expectedRevision"}:
            expected_revision, replacements = _revision(command["expectedRevision"]), ()
        else:
            raise HTTPException(422, "Invalid Product branch command")
        self._current_product(session, context, workspace_id, product_id)
        scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
        kind = cast(_ObjectType, object_type)
        source = self._product.readObject(session, workspace_id=workspace_id, object_type=kind,
            object_id=object_id, product_id=product_id, project_id=None, sprint_id=None)
        if source is None:
            raise HTTPException(404, "Product branch not found")
        if not self._record_disclosed(session, context, scope, source):
            raise HTTPException(403, "Product branch disclosure denied")
        if source.revision != expected_revision:
            raise HTTPException(409, "Product branch revision conflict")
        self._require(self._decision(session, context, scope, "product_read", kind, object_id, relationship="parent"))
        action = "product_split" if operation == "split" else "product_delete"
        self._require(self._decision(session, context, scope, action, kind, object_id))
        try:
            facts = self._product.readBranchMutationFacts(session, workspace_id=workspace_id, product_id=product_id,
                object_type=kind, object_id=object_id, splitting=operation == "split")
        except LookupError as exc:
            raise HTTPException(409, "Product branch changed") from exc
        if not facts.records or facts.records[0] != source:
            raise HTTPException(503, "Product branch facts are inconsistent")
        for record in facts.records:
            record_kind, _ = _record_identity(record)
            if not self._record_disclosed(session, context, scope, record):
                raise HTTPException(403, "Affected Product work disclosure denied")
            if operation == "delete":
                self._require(self._decision(session, context, scope, "product_delete", record_kind, record.id))
            elif isinstance(record, TaskDeliveryExecutionServerRecord) and kind == "story":
                if record.revision >= (1 << 53) - 1:
                    raise HTTPException(409, "Child Task revision cannot advance")
                self._require(self._decision(session, context, scope, "product_read", "task", record.id, relationship="parent"))
        recorded = self._sprint.readProductBranchRecordedWorkProtection(session, workspace_id=workspace_id,
            product_id=product_id, object_type=kind, object_id=object_id)
        if facts.protected or recorded.protected:
            raise HTTPException(409, "Product branch contains assigned or recorded work")
        _, parent_id = _record_identity(source)
        parent_kind = {"initiative": "product", "epic": "initiative", "story": "epic", "task": "story"}[kind]
        self._require(self._decision(session, context, scope, "product_read", parent_kind, parent_id, field="id"))

        if operation == "split":
            self._require(self._decision(session, context, scope, "product_content_create", parent_kind, parent_id))
            fields = {"title"}
            for replacement in replacements:
                fields.update(replacement.fields)
                selected_project = replacement.fields.get("defaultProjectId")
                if isinstance(selected_project, str):
                    participation = self._participation.reads(session, workspace_id=workspace_id, project_id=selected_project)
                    product_ids = [p.product_id for p in participation.projects] + [p.product_id for p in participation.unassociated_projects]
                    if len(product_ids) != 1 or product_ids[0] != product_id:
                        raise HTTPException(422, "Default Project does not belong to the Product")
                selected_persona = replacement.fields.get("personaId")
                if isinstance(selected_persona, str) and self._product.readPersona(session, product_id=product_id, persona_id=selected_persona) is None:
                    raise HTTPException(422, "Persona does not belong to the Product")
            for field in fields:
                self._require(self._decision(session, context, scope, "product_content_create", parent_kind, parent_id, field=field))
            try:
                split = self._product.replaceSplitSource(session, product_id=product_id,
                    source_type=cast(Literal["story", "task"], kind), source_id=object_id,
                    expected_revision=expected_revision, results=replacements)
            except LookupError as exc:
                raise HTTPException(409, "Product split revision conflict") from exc
            result = self.buildSplitResult(split.source_type, split.source_id, split.replacement_ids, split.parent_id, split.task_ids)
            after: dict[str, JsonValue] | None = {"replacementIds": list(split.replacement_ids)}
        else:
            try:
                deletion = self._product.deleteEligibleBranch(session, product_id=product_id, object_type=kind,
                                                               object_id=object_id, expected_revision=expected_revision)
            except LookupError as exc:
                raise HTTPException(409, "Product deletion revision conflict") from exc
            result = self.buildDeleteResult(deletion.object_type, deletion.object_id, deletion.parent_id, deletion.product_id)
            after = None
        activity = CanonicalWorkActivityServerRecord(id=str(uuid4()), object_type=kind, object_id=object_id,
            actor_id=context.account_id, action="Product work split" if operation == "split" else "Product work deleted",
            before={"parentId": parent_id}, after=after, recorded_at_utc=datetime.now(timezone.utc))
        self._work_activity.recordActivity(session, activity)
        cue_kind, cue_scope = product_branch_invalidation(product_id, kind, parent_id)
        self._outbox.recordCue(session, InvalidationCueInput(workspace_id, cue_scope, cue_kind))
        return result

    async def handlePersona(self, request: Request) -> Response:
        return await self.persona(request)


# 
