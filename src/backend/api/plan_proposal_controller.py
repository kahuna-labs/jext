from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal, NoReturn, Sequence, cast
from uuid import uuid4

from typing_extensions import NotRequired, TypedDict

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.exc import NoResultFound
from sqlalchemy.orm import Session

from backend.api.authorized_content_retrieval_controller import AuthorizedContentRetrievalController
from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.api.transport.recoverable_commands import (
    ProposalCommandTransportReceipt,
)
from backend.contracts.json_values import JsonValue
from backend.domain.categories import AccessDecisionServerCategory, ProductHorizonServerCategory, SprintLifecycleServerCategory
from backend.domain.product import EpicPriorityPlacementServerRecord, StoryPlanningIntentServerRecord
from backend.domain.operations import RecoverableCommandEnvelopeServerValue
from backend.domain.invalidation import proposal_invalidations
from backend.domain.security import SecurityResourceScopeServerValue
from backend.domain.sprint import CurrentStoryProposalServerRecord
from backend.domain.work_activity import CanonicalWorkActivityServerRecord
from backend.persistence.live_invalidation_outbox_data_access_manager import InvalidationCueInput, LiveInvalidationOutboxDataAccessManager
from backend.persistence.work_messages_and_activity_data_access_manager import WorkMessagesAndActivityDataAccessManager
from backend.persistence.product_hierarchy_and_ownership_data_access_manager import ProductHierarchyAndOwnershipDataAccessManager
from backend.persistence.project_and_team_participation_data_access_manager import ProjectAndTeamParticipationDataAccessManager
from backend.persistence.sprint_planning_and_delivery_execution_data_access_manager import SprintPlanningAndDeliveryExecutionDataAccessManager
from backend.persistence.sql_alchemy_persistence_boundary import (
    SqlAlchemyPersistenceBoundary,
)
from backend.services.operation_outcome_service import OperationOutcomeService
from backend.services.authorization_decision_producer import AuthorizationDecisionProducer

__all__ = [
    "PlanProposalController",
    "HandoffChoiceQuery",
    "HandoffSprintTransportQuery",
    "HandoffSprintChoices",
    "HandoffSprintHttpTransportContract",
]


class HandoffSprintTransportQuery(TypedDict):
    productId: str
    sourceType: Literal["epic", "story", "task"]
    sourceId: str
    kind: Literal["sprints", "affectedStories"]
    sprintId: NotRequired[str]
    continuation: NotRequired[str]


class _HandoffPageOrigin(TypedDict):
    actorId: str
    workspaceId: str
    productId: str
    sourceId: str
    sourceRevision: int
    projectId: str
    requestContinuation: str | None
    complete: bool
    continuation: str | None


class _HandoffSprintChoice(TypedDict):
    id: str
    name: NotRequired[str]
    revision: int
    eligible: bool


class _HandoffSprintPage(_HandoffPageOrigin):
    kind: Literal["sprints"]
    sourceType: Literal["epic", "story", "task"]
    sprintId: str | None
    sprints: Sequence[_HandoffSprintChoice]


class _HandoffProposal(TypedDict):
    proposalId: str
    projectId: str
    sprintId: str
    revision: int


class _HandoffStory(TypedDict):
    storyId: str
    revision: int
    eligible: bool | None
    # Omission is undisclosed; null is a disclosed absence.
    proposal: NotRequired[_HandoffProposal | None]


class _ProvisionalTotal(TypedDict):
    points: int | float | None
    unestimatedStoryCount: int | None
    complete: bool


class _HandoffAffectedStoriesPage(_HandoffPageOrigin):
    kind: Literal["affectedStories"]
    sourceType: Literal["epic"]
    sprintId: str
    sprintRevision: int
    stories: Sequence[_HandoffStory]
    provisionalTotal: NotRequired[_ProvisionalTotal]


HandoffSprintChoices = _HandoffSprintPage | _HandoffAffectedStoriesPage


class _HandoffPathParams(TypedDict):
    workspace_id: str
    project_id: str


class HandoffSprintHttpTransportContract(TypedDict):
    method: Literal["GET"]
    path: Literal["/api/workspaces/{workspace_id}/projects/{project_id}/handoff-sprints"]
    pathParams: _HandoffPathParams
    queryParams: HandoffSprintTransportQuery
    requestBody: None
    responseBody: HandoffSprintChoices


@dataclass(frozen=True)
class HandoffChoiceQuery:
    """Authenticated scope for the two bounded repository handoff reads.

    Sprint choices exclude terminal Sprints and are ordered by dates and ID.
    Affected Stories are ordered by ID; their page includes source and
    destination revisions, current proposals and active memberships. Cursors
    bind actor, session, scope and those revisions. Eligibility and disclosure
    remain controller decisions. A complete Epic command uses page_size=None.
    """

    actor_id: str
    session_id: str
    workspace_id: str
    product_id: str
    source_type: Literal["epic", "story", "task"]
    source_id: str
    project_id: str
    kind: Literal["sprints", "affectedStories"]
    selected_sprint_id: str | None
    continuation: str | None
    page_size: int = 50

_RECEIPT_ADAPTER: TypeAdapter[ProposalCommandTransportReceipt] = TypeAdapter(
    ProposalCommandTransportReceipt
)


def _json_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object member")
        result[key] = value
    return result


def _reject_constant(value: str) -> NoReturn:
    raise ValueError(f"Invalid JSON constant: {value}")


def _json_value(value: object) -> JsonValue:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("JSON numbers must be finite")
        return value
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        result: dict[str, JsonValue] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("JSON object keys must be strings")
            result[key] = _json_value(item)
        return result
    raise ValueError("Invalid JSON value")


async def _envelope_from_request(request: Request) -> dict[str, JsonValue]:
    try:
        raw: object = json.loads(
            (await request.body()).decode("utf-8"),
            object_pairs_hook=_json_pairs,
            parse_constant=_reject_constant,
        )
        parsed = _json_value(raw)
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Invalid JSON envelope") from exc
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=422, detail="Invalid JSON envelope")
    return parsed


def _operation_id(request: Request) -> str:
    values = request.headers.getlist("Idempotency-Key")
    if len(values) != 1 or not values[0] or values[0] != values[0].strip():
        raise HTTPException(status_code=400, detail="Invalid Idempotency-Key")
    return values[0]


def _check_workspace_path(request: Request, workspace_id: str) -> None:
    if request.path_params.get("workspace_id") != workspace_id:
        raise HTTPException(status_code=400, detail="Workspace context mismatch")


def _handoff_query(
    request: Request, context: AdmittedRequestContext, workspace_id: str, project_id: str
) -> HandoffChoiceQuery:
    if (
        request.path_params.get("project_id") != project_id
        or not project_id
        or project_id != project_id.strip()
    ):
        raise HTTPException(status_code=400, detail="Project context mismatch")
    allowed = {"productId", "sourceType", "sourceId", "kind", "sprintId", "continuation"}
    values: dict[str, str] = {}
    for key, value in request.query_params.multi_items():
        if key not in allowed or key in values or not value or value != value.strip():
            raise HTTPException(status_code=422, detail="Invalid handoff query")
        values[key] = value
    product_id = values.get("productId")
    source_type = values.get("sourceType")
    source_id = values.get("sourceId")
    kind = values.get("kind")
    selected_sprint = values.get("sprintId")
    if (
        not product_id
        or not source_id
        or source_type not in ("epic", "story", "task")
        or kind not in ("sprints", "affectedStories")
        or (kind == "affectedStories" and (source_type != "epic" or not selected_sprint))
    ):
        raise HTTPException(status_code=422, detail="Invalid handoff query")
    return HandoffChoiceQuery(
        actor_id=context.account_id,
        session_id=context.session_id,
        workspace_id=workspace_id,
        product_id=product_id,
        source_type=cast(Literal["epic", "story", "task"], source_type),
        source_id=source_id,
        project_id=project_id,
        kind=cast(Literal["sprints", "affectedStories"], kind),
        selected_sprint_id=selected_sprint,
        continuation=values.get("continuation"),
    )


def _validate_proposal_envelope(envelope: RecoverableCommandEnvelopeServerValue) -> None:
    """Validate the declared proposal variants and their revision evidence."""
    kind = envelope.operation_kind
    fields_by_kind = {
        "proposal.story.create": {"productId", "storyId", "destinationProjectId", "destinationSprintId"},
        "proposal.story.move": {"productId", "storyId", "destinationProjectId", "destinationSprintId", "formerProposalId", "formerSprintId"},
        "proposal.story.remove": {"productId", "storyId", "formerProposalId", "formerSprintId"},
        "proposal.epic.handoff": {"productId", "epicId", "destinationProjectId", "destinationSprintId", "affectedStories"},
    }
    intent = envelope.intent
    if kind not in fields_by_kind or set(intent) != fields_by_kind[kind]:
        raise HTTPException(status_code=422, detail="Invalid proposal intent")

    def identifier(value: JsonValue) -> str:
        if not isinstance(value, str) or not value or value != value.strip():
            raise HTTPException(status_code=422, detail="Invalid proposal identity")
        return value

    for key, value in intent.items():
        if key != "affectedStories":
            identifier(value)

    revisions: dict[tuple[str, str], int] = {}
    for revision in envelope.expected_revisions:
        if (
            revision.resource_type not in ("story", "epic", "story_proposal", "sprint")
            or not revision.resource_id
            or revision.resource_id != revision.resource_id.strip()
            or revision.revision < 0
        ):
            raise HTTPException(status_code=422, detail="Invalid proposal revision")
        revisions[(revision.resource_type, revision.resource_id)] = revision.revision

    required: set[tuple[str, str]] = set()

    def required_revision(resource_type: str, resource_id: str) -> int:
        required.add((resource_type, resource_id))
        revision = revisions.get((resource_type, resource_id))
        if revision is None:
            raise HTTPException(status_code=422, detail="Missing proposal revision")
        return revision

    if kind != "proposal.story.remove":
        required_revision("sprint", identifier(intent["destinationSprintId"]))
    if kind != "proposal.epic.handoff":
        required_revision("story", identifier(intent["storyId"]))
        if kind != "proposal.story.create":
            required_revision("story_proposal", identifier(intent["formerProposalId"]))
        if set(revisions) != required:
            raise HTTPException(status_code=422, detail="Unexpected proposal revision")
        return

    required_revision("epic", identifier(intent["epicId"]))
    stories = intent["affectedStories"]
    if not isinstance(stories, list) or not stories:
        raise HTTPException(status_code=422, detail="Epic proposal requires affected Stories")
    seen: set[str] = set()
    for story in stories:
        if not isinstance(story, dict) or set(story) != {
            "storyId", "storyRevision", "formerProposalId", "formerProposalRevision", "formerSprintId"
        }:
            raise HTTPException(status_code=422, detail="Invalid Epic Story snapshot")
        story_id = identifier(story["storyId"])
        if story_id in seen:
            raise HTTPException(status_code=422, detail="Duplicate Epic Story")
        seen.add(story_id)
        story_revision = story["storyRevision"]
        if (
            isinstance(story_revision, bool)
            or not isinstance(story_revision, (int, float))
            or story_revision != required_revision("story", story_id)
        ):
            raise HTTPException(status_code=422, detail="Epic Story revision mismatch")
        proposal_id = story["formerProposalId"]
        proposal_revision = story["formerProposalRevision"]
        former_sprint = story["formerSprintId"]
        if proposal_id is None:
            if proposal_revision is not None or former_sprint is not None:
                raise HTTPException(status_code=422, detail="Invalid former proposal snapshot")
        else:
            proposal_key = identifier(proposal_id)
            identifier(former_sprint)
            if (
                isinstance(proposal_revision, bool)
                or not isinstance(proposal_revision, (int, float))
                or proposal_revision != required_revision("story_proposal", proposal_key)
            ):
                raise HTTPException(status_code=422, detail="Former proposal revision mismatch")
    if set(revisions) != required:
        raise HTTPException(status_code=422, detail="Unexpected proposal revision")


def _receipt(
    value: dict[str, JsonValue], operation_id: str, envelope: dict[str, JsonValue]
) -> ProposalCommandTransportReceipt:
    if set(value) != {"operationId", "stories"}:
        raise RuntimeError("Invalid proposal receipt")
    stories = value["stories"]
    if not isinstance(stories, list):
        raise RuntimeError("Invalid proposal receipt")
    for story in stories:
        if not isinstance(story, dict) or set(story) != {
            "storyId",
            "proposalId",
            "sprintId",
            "formerSprintId",
            "revision",
        }:
            raise RuntimeError("Invalid proposal receipt")
    try:
        receipt = _RECEIPT_ADAPTER.validate_python(value, strict=True)
    except ValidationError as exc:
        raise RuntimeError("Invalid proposal receipt") from exc
    if receipt["operationId"] != operation_id:
        raise RuntimeError("Proposal receipt operation identity mismatch")
    seen_story_ids: set[str] = set()
    for receipt_story in receipt["stories"]:
        if not receipt_story["storyId"] or receipt_story["storyId"] in seen_story_ids:
            raise RuntimeError("Invalid proposal receipt Story")
        seen_story_ids.add(receipt_story["storyId"])
        if (receipt_story["proposalId"] is None) != (receipt_story["sprintId"] is None):
            raise RuntimeError("Invalid proposal receipt destination")
        if receipt_story["proposalId"] is None and receipt_story["formerSprintId"] is None:
            raise RuntimeError("Removed proposal receipt has no former destination")
        if receipt_story["revision"] < 0:
            raise RuntimeError("Invalid proposal receipt revision")
    if not seen_story_ids:
        raise RuntimeError("Proposal receipt contains no Stories")

    kind = envelope.get("operationKind")
    intent = envelope.get("intent")
    expected = envelope.get("expectedRevisions")
    if not isinstance(kind, str) or not isinstance(intent, dict) or not isinstance(expected, list):
        raise RuntimeError("Invalid proposal receipt intent")
    revisions: dict[tuple[str, str], int | float] = {}
    for item in expected:
        if not isinstance(item, dict):
            raise RuntimeError("Invalid proposal receipt revisions")
        resource_type, resource_id, revision = (
            item.get("resourceType"), item.get("resourceId"), item.get("revision")
        )
        if (not isinstance(resource_type, str) or not isinstance(resource_id, str)
                or isinstance(revision, bool) or not isinstance(revision, (int, float))):
            raise RuntimeError("Invalid proposal receipt revisions")
        revisions[(resource_type, resource_id)] = revision
    origins: list[dict[str, JsonValue]] = []
    if kind == "proposal.epic.handoff":
        affected = intent.get("affectedStories")
        if not isinstance(affected, list):
            raise RuntimeError("Invalid proposal receipt intent")
        for item in affected:
            if not isinstance(item, dict):
                raise RuntimeError("Invalid proposal receipt intent")
            origins.append(item)
    elif kind in ("proposal.story.create", "proposal.story.move", "proposal.story.remove"):
        origins = [{
            "storyId": intent.get("storyId"),
            "formerProposalId": None if kind == "proposal.story.create" else intent.get("formerProposalId"),
            "formerSprintId": None if kind == "proposal.story.create" else intent.get("formerSprintId"),
        }]
    else:
        raise RuntimeError("Invalid proposal receipt intent")

    by_story = {story["storyId"]: story for story in receipt["stories"]}
    if len(origins) != len(by_story):
        raise RuntimeError("Proposal receipt does not match affected Stories")
    origin_ids: set[str] = set()
    for origin in origins:
        if not isinstance(origin, dict) or not isinstance(origin.get("storyId"), str):
            raise RuntimeError("Invalid proposal receipt intent")
        story_id = origin.get("storyId")
        if not isinstance(story_id, str):
            raise RuntimeError("Invalid proposal receipt intent")
        if story_id in origin_ids:
            raise RuntimeError("Duplicate proposal receipt origin")
        origin_ids.add(story_id)
        matched_story = by_story.get(story_id)
        former_id = origin.get("formerProposalId")
        former_sprint = origin.get("formerSprintId")
        if former_id is not None and not isinstance(former_id, str):
            raise RuntimeError("Invalid proposal receipt intent")
        if matched_story is None or matched_story["formerSprintId"] != former_sprint:
            raise RuntimeError("Proposal receipt does not match its origin")
        former_revision = revisions.get(("story_proposal", former_id)) if former_id is not None else None
        if kind == "proposal.story.remove":
            if matched_story["proposalId"] is not None or matched_story["sprintId"] is not None or (
                former_revision is None or matched_story["revision"] != former_revision
            ):
                raise RuntimeError("Proposal removal receipt does not match its intent")
        elif (
            matched_story["proposalId"] is None
            or matched_story["sprintId"] != intent.get("destinationSprintId")
            or (former_id is not None and (
                matched_story["proposalId"] != former_id
                or former_revision is None
                or matched_story["revision"] != former_revision + 1
            ))
        ):
            raise RuntimeError("Proposal receipt does not match its intent")
    return receipt


class PlanProposalController:
    """Handle protected proposal commands and handoff-Sprint choices."""

    def __init__(
        self,
        persistence: SqlAlchemyPersistenceBoundary,
        protected_request: FastApiProtectedRequestDependency,
        authorized_content: AuthorizedContentRetrievalController,
    ) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._authorization = AuthorizationDecisionProducer()
        self._authorized_content = authorized_content
        self._product = ProductHierarchyAndOwnershipDataAccessManager()
        self._participation = ProjectAndTeamParticipationDataAccessManager()

    def _handoff_disclosure(
        self, session: Session, context: AdmittedRequestContext, scope: SecurityResourceScopeServerValue,
        action: str, kind: str, target: str, *, field: str | None = None,
    ) -> AccessDecisionServerCategory:
        decision = self._authorization.evaluate(scope, action, session=session, principal_id=context.account_id,
            resource_kind=kind, resource_id=target, field=field)
        if (decision.principal_id != context.account_id or decision.workspace_id != scope.workspace_id
                or decision.action != action or decision.resource_kind != kind or decision.resource_id != target
                or decision.field != field or decision.relationship is not None or decision.restrictions):
            return AccessDecisionServerCategory.UNAVAILABLE
        return decision.decision

    @staticmethod
    def _require_handoff(decision: AccessDecisionServerCategory) -> None:
        if decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(403, "Handoff disclosure denied")
        if decision != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(503, "Handoff disclosure unavailable")

    def _require_project_decision(
        self, session: Session, context: AdmittedRequestContext,
        workspace_id: str, project_id: str, action: str,
    ) -> None:
        scope = SecurityResourceScopeServerValue(
            workspace_id=workspace_id, kind="project", resource_id=project_id
        )
        decision = self._authorization.evaluate(
            scope, action, session=session, principal_id=context.account_id,
            resource_kind="project", resource_id=project_id,
        )
        if (
            decision.principal_id != context.account_id
            or decision.workspace_id != workspace_id
            or decision.resource_kind != "project"
            or decision.resource_id != project_id
            or decision.action != action
            or decision.field is not None
            or decision.relationship is not None
            or decision.restrictions
        ):
            raise HTTPException(status_code=503, detail="Project authorization unavailable")
        if decision.decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(status_code=403, detail="Project action denied")
        if decision.decision != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(status_code=503, detail="Project authorization unavailable")

    def _outcome_service(self) -> OperationOutcomeService:
        participant = self._persistence.participants["outcomes"]
        if not isinstance(participant, OperationOutcomeService):
            raise RuntimeError("Invalid registered operation outcome service")
        return participant

    def _require_proposal_recovery(
        self, session: Session, context: AdmittedRequestContext,
        workspace_id: str, operation_kind: str, operation_id: str,
    ) -> None:
        decision = self._authorization.authorizeGenericRecovery(
            session, context, workspace_id, operation_kind, operation_id)
        if (decision.principal_id != context.account_id or decision.workspace_id != workspace_id
                or decision.resource_kind != "operation_outcome" or decision.resource_id != operation_id
                or decision.action != f"operation_recovery:{operation_kind}"
                or decision.field is not None or decision.relationship is not None or decision.restrictions):
            raise HTTPException(503, "Proposal recovery authorization unavailable")
        self._require_handoff(decision.decision)

    async def readHandoffSprints(
        self, request: Request, workspace_id: str, project_id: str
    ) -> Response:
        context = await self._protected_request.protectedRequest(request)
        _check_workspace_path(request, workspace_id)
        if context.workspace_id != workspace_id:
            raise HTTPException(status_code=400, detail="Workspace context mismatch")

        query = _handoff_query(request, context, workspace_id, project_id)

        def read(session: Session) -> HandoffSprintChoices:
            session_state = self._authorization._current_workspace_session(session, context, workspace_id)
            self._require_handoff(session_state)
            workspace_scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            for action, kind, target, field in (
                ("product_read", "product", query.product_id, None),
                ("product_read", "product", query.product_id, "id"),
                ("product_read", query.source_type, query.source_id, None),
                ("product_read", query.source_type, query.source_id, "id"),
                ("product_read", query.source_type, query.source_id, "revision"),
                ("product_handoff", query.source_type, query.source_id, None),
            ):
                self._require_handoff(self._handoff_disclosure(session, context, workspace_scope,
                    action, kind, target, field=field))
            source = self._authorized_content.readObjectInSession(session, context, workspace_id=workspace_id,
                object_type=query.source_type, object_id=query.source_id, product_id=query.product_id)
            if source is None:
                raise HTTPException(404, "Handoff source not found in Product")
            self._require_project_decision(session, context, workspace_id, query.project_id, "proposal_project_read")
            project_scope = SecurityResourceScopeServerValue(workspace_id, "project", query.project_id)
            self._require_handoff(self._handoff_disclosure(session, context, project_scope,
                "proposal_project_read", "project", query.project_id, field="id"))
            participation = self._participation.reads(session, workspace_id=workspace_id, project_id=query.project_id)
            if len(participation.projects) != 1 or participation.unassociated_projects:
                raise HTTPException(503, "Handoff Project association unavailable")
            project = participation.projects[0]
            if project.product_id != query.product_id:
                raise HTTPException(404, "Handoff Project does not belong to Product")
            manager = self._persistence.participants["sprint"]
            if not isinstance(manager, SprintPlanningAndDeliveryExecutionDataAccessManager):
                raise RuntimeError("Invalid Sprint persistence participant")
            cursor_scope = ("handoff-projection", context.account_id, context.session_id, workspace_id,
                query.product_id, query.source_type, query.source_id, str(source.revision), query.project_id,
                query.kind, query.selected_sprint_id, str(query.page_size))
            inner_cursor: str | None = None
            previous_incomplete = False
            if query.continuation is not None:
                try:
                    inner_cursor, completeness_flag = manager._decode_cursor(query.continuation, cursor_scope, 2)
                    if not inner_cursor or completeness_flag not in ("complete", "incomplete"):
                        raise ValueError("Invalid handoff completeness")
                    previous_incomplete = completeness_flag == "incomplete"
                except (ValueError, TypeError, UnicodeError) as exc:
                    raise HTTPException(409, "Handoff continuation is invalid or stale") from exc

            def next_page(inner: str | None, incomplete: bool) -> str | None:
                return None if inner is None else manager._encode_cursor(cursor_scope,
                    (inner, "incomplete" if incomplete else "complete"))

            if query.kind == "sprints":
                source_eligible = True
                if isinstance(source, (EpicPriorityPlacementServerRecord, StoryPlanningIntentServerRecord)):
                    self._require_handoff(self._handoff_disclosure(session, context, workspace_scope, "product_read",
                        query.source_type, query.source_id, field="horizon"))
                    source_eligible = source.horizon == ProductHorizonServerCategory.NOW
                try:
                    page = manager.readHandoffSprintChoicePage(session, actor_id=context.account_id,
                        session_id=context.session_id, workspace_id=workspace_id, product_id=query.product_id,
                        source_type=query.source_type, source_id=query.source_id, project_id=query.project_id,
                        selected_sprint_id=query.selected_sprint_id, continuation=inner_cursor, page_size=query.page_size)
                except NoResultFound as exc:
                    raise HTTPException(404, "Selected Sprint not found") from exc
                except LookupError as exc:
                    raise HTTPException(404, "Handoff source or Project not found") from exc
                except ValueError as exc:
                    raise HTTPException(409, "Handoff continuation is invalid or stale") from exc
                if page.source_revision != source.revision or type(source.revision) is not int or not 0 <= source.revision <= (1 << 53) - 1:
                    raise HTTPException(503, "Handoff source revision unavailable")
                choices: list[_HandoffSprintChoice] = []
                incomplete = previous_incomplete
                for sprint in page.sprints:
                    if sprint.team_id != project.team_id:
                        incomplete = True
                        continue
                    if not self._authorized_content.allowsHandoffSprintInSession(session, context,
                            workspace_id=workspace_id, product_id=query.product_id, project_id=query.project_id, record=sprint):
                        incomplete = True
                        continue
                    if type(sprint.revision) is not int or not 0 <= sprint.revision <= (1 << 53) - 1:
                        incomplete = True
                        continue
                    choice: _HandoffSprintChoice = {"id": sprint.id, "revision": sprint.revision,
                                                     "eligible": source_eligible}
                    if self._handoff_disclosure(session, context, project_scope, "proposal_sprint_read",
                                                "sprint", sprint.id, field="name") == AccessDecisionServerCategory.ALLOWED:
                        choice["name"] = sprint.name
                    choices.append(choice)
                continuation = next_page(page.continuation, incomplete)
                return {"kind": "sprints", "actorId": context.account_id, "workspaceId": workspace_id,
                    "productId": query.product_id, "sourceType": query.source_type, "sourceId": query.source_id,
                    "sourceRevision": source.revision, "projectId": query.project_id, "sprintId": query.selected_sprint_id,
                    "requestContinuation": query.continuation, "sprints": choices, "complete": continuation is None and not incomplete,
                    "continuation": continuation}
            if query.kind != "affectedStories" or query.source_type != "epic" or query.selected_sprint_id is None or not isinstance(source, EpicPriorityPlacementServerRecord):
                raise HTTPException(422, "Epic and destination Sprint are required")
            self._require_handoff(self._handoff_disclosure(session, context, workspace_scope,
                "product_read", "epic", source.id, field="horizon"))
            for field in (None, "id", "revision", "state"):
                self._require_handoff(self._handoff_disclosure(session, context, project_scope,
                    "proposal_sprint_read", "sprint", query.selected_sprint_id, field=field))
            try:
                story_page = manager.readHandoffAffectedStories(session, actor_id=context.account_id,
                    session_id=context.session_id, workspace_id=workspace_id, product_id=query.product_id,
                    epic_id=source.id, project_id=query.project_id, sprint_id=query.selected_sprint_id,
                    continuation=inner_cursor, page_size=query.page_size)
            except NoResultFound as exc:
                raise HTTPException(404, "Handoff destination not found") from exc
            except ValueError as exc:
                raise HTTPException(409, "Handoff continuation is invalid or stale") from exc
            sprint = story_page.destination
            if (story_page.epic_revision != source.revision or sprint.team_id != project.team_id
                    or type(source.revision) is not int or not 0 <= source.revision <= (1 << 53) - 1
                    or type(sprint.revision) is not int or not 0 <= sprint.revision <= (1 << 53) - 1):
                raise HTTPException(503, "Handoff destination or source revision unavailable")
            if not self._authorized_content.allowsHandoffSprintInSession(session, context,
                    workspace_id=workspace_id, product_id=query.product_id, project_id=query.project_id, record=sprint):
                raise HTTPException(403, "Handoff destination disclosure denied")
            destination_open = sprint.lifecycle.state in (SprintLifecycleServerCategory.DRAFT,
                SprintLifecycleServerCategory.PLANNED, SprintLifecycleServerCategory.ACTIVE)
            stories: list[_HandoffStory] = []
            incomplete = previous_incomplete
            for fact in story_page.stories:
                story = fact.story
                if story.product_id != query.product_id or story.epic_id != source.id:
                    raise HTTPException(503, "Affected Story relationship unavailable")
                disclosure = [self._handoff_disclosure(session, context, workspace_scope, "product_read",
                    "story", story.id, field=field) for field in (None, "id", "revision")]
                if any(value != AccessDecisionServerCategory.ALLOWED for value in disclosure):
                    incomplete = True
                    continue
                try:
                    scoped_story = self._authorized_content.readObjectInSession(session, context, workspace_id=workspace_id,
                        object_type="story", object_id=story.id, product_id=query.product_id)
                except HTTPException as exc:
                    if exc.status_code not in (403, 503):
                        raise
                    incomplete = True
                    continue
                if scoped_story is None or scoped_story.revision != story.revision:
                    raise HTTPException(503, "Affected Story context unavailable")
                if type(story.revision) is not int or not 0 <= story.revision <= (1 << 53) - 1:
                    incomplete = True
                    continue
                action = self._handoff_disclosure(session, context, workspace_scope, "product_handoff", "story", story.id)
                horizon = self._handoff_disclosure(session, context, workspace_scope, "product_read", "story", story.id, field="horizon")
                proposal_disclosure = self._handoff_disclosure(session, context, workspace_scope, "product_read", "story", story.id, field="proposal")
                proposal_known = proposal_disclosure == AccessDecisionServerCategory.ALLOWED
                proposal: _HandoffProposal | None = None
                if proposal_known and fact.proposal is not None:
                    current = fact.proposal
                    former_project_id = manager.readSprintProjectId(session, workspace_id=workspace_id, sprint_id=current.sprint_id)
                    if former_project_id is None or current.story_id != story.id or not current.proposal_id or current.proposal_id != current.proposal_id.strip() or type(current.revision) is not int or not 0 <= current.revision <= (1 << 53) - 1:
                        proposal_known = False
                    else:
                        former = self._participation.reads(session, workspace_id=workspace_id, project_id=former_project_id)
                        former_scope = SecurityResourceScopeServerValue(workspace_id, "project", former_project_id)
                        former_decisions = [self._handoff_disclosure(session, context, former_scope, action_name, kind, target, field=field)
                            for action_name, kind, target in (("proposal_project_read", "project", former_project_id),
                                ("proposal_sprint_read", "sprint", current.sprint_id)) for field in (None, "id")]
                        if (len(former.projects) != 1 or former.projects[0].product_id != query.product_id
                                or any(value != AccessDecisionServerCategory.ALLOWED for value in former_decisions)):
                            proposal_known = False
                        else:
                            proposal = {"proposalId": current.proposal_id, "projectId": former_project_id,
                                        "sprintId": current.sprint_id, "revision": current.revision}
                eligible: bool | None = None
                if action == AccessDecisionServerCategory.DENIED:
                    eligible = False
                elif action == AccessDecisionServerCategory.ALLOWED and horizon == AccessDecisionServerCategory.ALLOWED and proposal_known:
                    eligible = (source.horizon == ProductHorizonServerCategory.NOW
                                and story.horizon == ProductHorizonServerCategory.NOW and destination_open)
                entry: _HandoffStory = {"storyId": story.id, "revision": story.revision, "eligible": eligible}
                if proposal_known:
                    entry["proposal"] = proposal
                stories.append(entry)
            provisional: _ProvisionalTotal = {"points": None, "unestimatedStoryCount": None, "complete": False}
            try:
                totals = self._authorized_content.readProposedCandidates(session, context, workspace_id=workspace_id,
                    project_id=query.project_id, sprint_id=query.selected_sprint_id)
                provisional = {"points": totals["provisionalPoints"], "unestimatedStoryCount": totals["unestimatedStoryCount"],
                               "complete": totals["provisionalTotalComplete"]}
            except HTTPException as exc:
                if exc.status_code not in (403, 503):
                    raise
            continuation = next_page(story_page.continuation, incomplete)
            return {"kind": "affectedStories", "actorId": context.account_id, "workspaceId": workspace_id,
                "productId": query.product_id, "sourceType": "epic", "sourceId": source.id,
                "sourceRevision": source.revision, "projectId": query.project_id, "sprintId": query.selected_sprint_id,
                "sprintRevision": sprint.revision, "requestContinuation": query.continuation,
                "stories": stories, "complete": continuation is None and not incomplete, "continuation": continuation,
                "provisionalTotal": provisional}

        result = await run_in_threadpool(self._persistence.runReadOnly, read)
        return JSONResponse(content=result)

    # 
    async def submitProposal(self, request: Request, workspace_id: str) -> Response:
        context = await self._protected_request.protectedRequest(request)
        _check_workspace_path(request, workspace_id)
        if context.workspace_id != workspace_id:
            raise HTTPException(status_code=400, detail="Workspace context mismatch")

        operation_id = _operation_id(request)
        envelope_json = await _envelope_from_request(request)

        def transact(session: Session) -> ProposalCommandTransportReceipt:
            result = self.applyProposal(
                session, request, workspace_id, operation_id, envelope_json
            )
            return _receipt(result, operation_id, envelope_json)

        receipt = await run_in_threadpool(self._persistence.runTransaction, transact)
        return JSONResponse(content=receipt)

    async def propose(self, request: Request, workspace_id: str) -> Response:
        return await self.submitProposal(request, workspace_id)

    def applyProposal(
        self,
        session: Session,
        request: Request,
        workspace_id: str,
        operation_id: str,
        envelope_json: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        return self.commitProposal(session, request, workspace_id, operation_id, envelope_json)

    def removeProposal(
        self,
        session: Session,
        request: Request,
        workspace_id: str,
        operation_id: str,
        envelope_json: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        _check_workspace_path(request, workspace_id)
        envelope, _digest, _existing = self._outcome_service().validateEnvelope(
            session, request, operation_id, envelope_json
        )
        _validate_proposal_envelope(envelope)
        if envelope.operation_kind != "proposal.story.remove":
            raise HTTPException(status_code=422, detail="Proposal removal intent required")
        return self.applyProposal(session, request, workspace_id, operation_id, envelope_json)

    def commitProposal(
        self,
        session: Session,
        request: Request,
        workspace_id: str,
        operation_id: str,
        envelope_json: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        _check_workspace_path(request, workspace_id)
        outcomes = self._outcome_service()
        envelope, _digest, existing = outcomes.validateEnvelope(session, request, operation_id, envelope_json)
        _validate_proposal_envelope(envelope)
        context = getattr(request.state, "admitted_context", None)
        if not isinstance(context, AdmittedRequestContext) or context.workspace_id != workspace_id:
            raise HTTPException(403, "Workspace context mismatch")
        self._require_handoff(self._authorization._current_workspace_session(session, context, workspace_id))
        if existing is not None:
            self._require_proposal_recovery(session, context, workspace_id, envelope.operation_kind, operation_id)
            if existing.state == "rejected" and existing.receipt is None:
                raise HTTPException(409, "Proposal command was rejected")
            if existing.state != "confirmed" or existing.receipt is None:
                raise HTTPException(503, "Proposal outcome unavailable")
            _receipt(existing.receipt, operation_id, envelope_json)
            return existing.receipt

        manager = self._persistence.participants["sprint"]
        outbox = self._persistence.participants["outbox"]
        activity_store = self._persistence.participants["work_activity"]
        if (not isinstance(manager, SprintPlanningAndDeliveryExecutionDataAccessManager)
                or not isinstance(outbox, LiveInvalidationOutboxDataAccessManager)
                or not isinstance(activity_store, WorkMessagesAndActivityDataAccessManager)):
            raise RuntimeError("Invalid proposal persistence participants")
        intent, kind = envelope.intent, envelope.operation_kind
        product_id = cast(str, intent["productId"])
        is_epic, removing = kind == "proposal.epic.handoff", kind == "proposal.story.remove"
        source_kind: Literal["epic", "story"] = "epic" if is_epic else "story"
        source_id = cast(str, intent["epicId" if is_epic else "storyId"])
        revisions = {(v.resource_type, v.resource_id): v.revision for v in envelope.expected_revisions}
        source = self._product.readObject(session, workspace_id=workspace_id, object_type=source_kind,
            object_id=source_id, product_id=product_id, project_id=None, sprint_id=None)
        if not isinstance(source, (EpicPriorityPlacementServerRecord, StoryPlanningIntentServerRecord)):
            raise HTTPException(404, "Proposal source not found")
        if source.revision != revisions[(source_kind, source_id)]:
            raise HTTPException(409, "Proposal source revision changed")
        if not removing and source.horizon != ProductHorizonServerCategory.NOW:
            raise HTTPException(409, "Proposal source is not in Now")

        # Product handoff and Delivery-manager planning are separate authorities.
        # A Product owner cannot also hold the Delivery-manager role, so a
        # handoff must use its own write decision and independently verify each
        # destination; discovery decisions alone never grant the write.
        workspace_scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
        handoff_decision = self._handoff_disclosure(session, context, workspace_scope,
            "product_handoff", source_kind, source_id)
        if handoff_decision == AccessDecisionServerCategory.UNAVAILABLE:
            raise HTTPException(503, "Proposal source authorization unavailable")
        product_handoff = handoff_decision == AccessDecisionServerCategory.ALLOWED

        def destination(project_id: str, sprint_id: str, *, new: bool) -> None:
            project_scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
            if product_handoff:
                self._require_project_decision(session, context, workspace_id, project_id, "proposal_project_read")
                sprint_action = "proposal_sprint_read"
            else:
                self._require_project_decision(session, context, workspace_id, project_id, "sprint_plan")
                self._require_project_decision(session, context, workspace_id, project_id, "project_read")
                sprint_action = "sprint_read"
            self._require_handoff(self._handoff_disclosure(session, context, project_scope,
                sprint_action, "sprint", sprint_id))
            facts = self._participation.reads(session, workspace_id=workspace_id, project_id=project_id)
            if len(facts.projects) != 1 or facts.unassociated_projects:
                raise HTTPException(409, "Proposal Project association changed")
            project = facts.projects[0]
            if project.product_id != product_id:
                raise HTTPException(403, "Proposal destination belongs to another Product")
            try:
                sprint = manager.readCapacitySprint(session, workspace_id=workspace_id,
                    project_id=project_id, sprint_id=sprint_id)
            except NoResultFound as exc:
                raise HTTPException(404, "Proposal Sprint not found") from exc
            if sprint.team_id != project.team_id:
                raise HTTPException(409, "Proposal Sprint Team changed")
            if new:
                if sprint.revision != revisions[("sprint", sprint_id)]:
                    raise HTTPException(409, "Proposal Sprint revision changed")
                if sprint.lifecycle.state not in (SprintLifecycleServerCategory.DRAFT,
                        SprintLifecycleServerCategory.PLANNED, SprintLifecycleServerCategory.ACTIVE):
                    raise HTTPException(409, "Proposal Sprint is not open")

        target_project = cast(str, intent["destinationProjectId"]) if not removing else None
        target_sprint = cast(str, intent["destinationSprintId"]) if not removing else None
        if target_project is not None and target_sprint is not None:
            destination(target_project, target_sprint, new=True)

        def authorize_source(project_id: str, object_kind: str, object_id: str) -> None:
            scope = workspace_scope if product_handoff else SecurityResourceScopeServerValue(workspace_id, "project", project_id)
            self._require_handoff(self._handoff_disclosure(session, context, scope,
                "product_handoff" if product_handoff else "proposal_plan_source", object_kind, object_id))

        if is_epic:
            assert target_project is not None and target_sprint is not None
            authorize_source(target_project, "epic", source_id)
            try:
                page = manager.readHandoffAffectedStories(session, actor_id=context.account_id,
                    session_id=context.session_id, workspace_id=workspace_id, product_id=product_id,
                    epic_id=source_id, project_id=target_project, sprint_id=target_sprint, page_size=None)
            except (NoResultFound, ValueError) as exc:
                raise HTTPException(409, "Epic handoff context changed") from exc
            candidates: list[dict[str, JsonValue]] = []
            for fact in page.stories:
                candidate_story, proposal = fact.story, fact.proposal
                scope = workspace_scope if product_handoff else SecurityResourceScopeServerValue(workspace_id, "project", target_project)
                access = self._handoff_disclosure(session, context, scope,
                    "product_handoff" if product_handoff else "proposal_plan_source", "story", candidate_story.id)
                if access == AccessDecisionServerCategory.UNAVAILABLE:
                    raise HTTPException(503, "Epic Story eligibility unavailable")
                if access != AccessDecisionServerCategory.ALLOWED or candidate_story.horizon != ProductHorizonServerCategory.NOW:
                    continue
                candidates.append({"storyId": candidate_story.id, "storyRevision": candidate_story.revision,
                    "formerProposalId": proposal.proposal_id if proposal else None,
                    "formerProposalRevision": proposal.revision if proposal else None,
                    "formerSprintId": proposal.sprint_id if proposal else None})
            if not candidates or candidates != intent["affectedStories"]:
                raise HTTPException(409, "Epic eligible Story set changed")
            entries = candidates
        else:
            entries = [{"storyId": source_id,
                "formerProposalId": None if kind == "proposal.story.create" else intent["formerProposalId"],
                "formerSprintId": None if kind == "proposal.story.create" else intent["formerSprintId"]}]

        changes: list[tuple[StoryPlanningIntentServerRecord, CurrentStoryProposalServerRecord | None, str | None]] = []
        for entry in entries:
            story_id = cast(str, entry["storyId"])
            story = self._product.readObject(session, workspace_id=workspace_id, object_type="story",
                object_id=story_id, product_id=product_id, project_id=None, sprint_id=None)
            if not isinstance(story, StoryPlanningIntentServerRecord):
                raise HTTPException(409, "Proposal Story no longer exists")
            if story.revision != revisions[("story", story_id)] or (is_epic and story.epic_id != source_id):
                raise HTTPException(409, "Proposal Story revision or parent changed")
            if not removing and story.horizon != ProductHorizonServerCategory.NOW:
                raise HTTPException(409, "Proposal Story is not in Now")
            proposal = manager.readProposal(session, story_id=story_id)
            former_id, former_sprint = entry["formerProposalId"], entry["formerSprintId"]
            if ((proposal is None) != (former_id is None) or (proposal is not None and
                    (proposal.proposal_id != former_id or proposal.sprint_id != former_sprint
                     or proposal.revision != revisions.get(("story_proposal", proposal.proposal_id))))):
                raise HTTPException(409, "Current proposal changed")
            former_project = None
            if proposal is not None:
                former_project = manager.readSprintProjectId(session, workspace_id=workspace_id, sprint_id=proposal.sprint_id)
                if former_project is None:
                    raise HTTPException(503, "Former proposal destination unavailable")
                destination(former_project, proposal.sprint_id, new=False)
                authorize_source(former_project, "story", story_id)
                if proposal.revision >= (1 << 53) - 1 and not removing:
                    raise HTTPException(409, "Proposal revision cannot advance")
            if target_project is not None:
                authorize_source(target_project, "story", story_id)
            changes.append((story, proposal, former_project))

        now = datetime.now(timezone.utc)
        receipt_stories: list[JsonValue] = []
        for story, previous, former_project in changes:
            if removing:
                assert previous is not None
                manager.deleteProposal(session, story_id=story.id, proposal_id=previous.proposal_id,
                    expected_revision=previous.revision)
                saved = None
                revision = previous.revision
            else:
                assert target_sprint is not None
                saved = manager.saveProposal(session, proposal=CurrentStoryProposalServerRecord(
                    proposal_id=previous.proposal_id if previous else str(uuid4()), story_id=story.id,
                    sprint_id=target_sprint, proposed_by=context.account_id, proposed_at_utc=now,
                    revision=previous.revision + 1 if previous else 0),
                    expected_revision=previous.revision if previous else None)
                revision = saved.revision
            receipt_stories.append({"storyId": story.id, "proposalId": saved.proposal_id if saved else None,
                "sprintId": saved.sprint_id if saved else None,
                "formerSprintId": previous.sprint_id if previous else None, "revision": revision})
            activity_store.recordActivity(session, CanonicalWorkActivityServerRecord(
                id=str(uuid4()), object_type="story", object_id=story.id, actor_id=context.account_id,
                action="Proposal removed" if removing else "Proposal moved" if previous else "Proposal created",
                before=None, after=None, recorded_at_utc=now))
            former = (former_project, previous.sprint_id) if former_project is not None and previous is not None else None
            new_destination = (target_project, target_sprint) if target_project is not None and target_sprint is not None else None
            for cue_kind, cue_scope in proposal_invalidations(product_id, story.id, former, new_destination):
                outbox.recordCue(session, InvalidationCueInput(workspace_id, cue_scope, cue_kind))
        receipt: dict[str, JsonValue] = {"operationId": operation_id, "stories": receipt_stories}
        _receipt(receipt, operation_id, envelope_json)
        stored = outcomes.storeReceipt(session, request, operation_id, envelope_json, "confirmed", receipt)
        if stored.state != "confirmed" or stored.receipt != receipt:
            raise HTTPException(409, "Proposal outcome changed during submission")
        self._require_proposal_recovery(session, context, workspace_id, kind, operation_id)
        return receipt


# 
