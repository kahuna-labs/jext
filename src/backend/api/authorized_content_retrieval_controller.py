from __future__ import annotations

from dataclasses import dataclass, field, replace
from collections.abc import Sequence
import json
import hashlib
import math
from decimal import Decimal
from datetime import date, timedelta
from typing import Literal, Protocol, TypeAlias, cast

from fastapi import HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import JsonValue as PydanticJsonValue, TypeAdapter, ValidationError
from sqlalchemy.orm import Session
from sqlalchemy.exc import NoResultFound
from starlette.datastructures import QueryParams
from starlette.responses import Response
from typing_extensions import NotRequired, TypedDict

from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.api.transport.reporting import AdministrationChoicesTransportQuery
from backend.api.transport.work_reads import (
    ActivityTransportResponse,
    AttachmentMetadataTransportResponse,
    InspectionDetailSelection,
    InspectionDetailsTransportResponse,
    ProposedWorkTransportResponse,
)
from backend.contracts.json_values import JsonValue
from backend.config.runtime_contracts import DeliveryCalendarUnavailableError, delivery_calendar_date
from backend.contracts.projections import ScopedControlAccessBrowserProjection
from backend.domain.categories import AccessDecisionServerCategory, ProductHorizonServerCategory, SprintLifecycleServerCategory
from backend.domain.identity import AccountIdentityServerRecord, WorkspaceMembershipServerRecord
from backend.domain.capacity import AllocationChoiceReadScope, AllocationReadScope, AvailabilityReadScope, TeamShareReadScope
from backend.persistence.capacity_and_allocation_state_data_access_manager import CapacityAndAllocationStateDataAccessManager
from backend.domain.participation import DeliveryTeamParticipationServerRecord, ProjectDeliveryAssociationServerRecord
from backend.domain.product import EpicPriorityPlacementServerRecord, InitiativePlanningLaneServerRecord, OwnedProductPlanningServerRecord, ProductPersonaSelectionServerRecord, StoryPlanningIntentServerRecord, TaskDeliveryExecutionServerRecord
from backend.domain.sprint import SprintPlanningLifecycleServerRecord
from backend.domain.work_activity import ActivityReadScope, DiscussionMessageRead, DiscussionReadScope
from backend.persistence.work_messages_and_activity_data_access_manager import WorkMessagesAndActivityDataAccessManager
from backend.persistence.product_hierarchy_and_ownership_data_access_manager import ProductHierarchyAndOwnershipDataAccessManager
from backend.persistence.sprint_planning_and_delivery_execution_data_access_manager import AdmittedTaskPointInput, SprintPlanningAndDeliveryExecutionDataAccessManager
from backend.domain.security import (
    AUTHORIZATION_ACTION_RULES, ReviewedSecurityChangeServerRecord, ScopedAccessDecisionServerValue,
    ScopedRoleBindingServerRecord, ScopedSecurityPolicyServerRecord, SecurityGroupRoleMembershipServerRecord,
    SecurityResourceScopeServerValue, WorkspaceRoleCapabilityServerRecord,
)
from backend.domain.operations import membership_revision_resource_id
from backend.persistence.security_configuration_and_audit_data_access_manager import SecurityConfigurationAndAuditDataAccessManager
from backend.persistence.identity_and_workspace_membership_data_access_manager import (
    IdentityAndWorkspaceMembershipDataAccessManager,
)
from backend.persistence.project_and_team_participation_data_access_manager import (
    ProjectAndTeamParticipationDataAccessManager,
)
from backend.persistence.personal_presentation_state_data_access_manager import (
    PersonalArrangementKey,
    PersonalArrangementServerValue,
    PersonalPresentationStateDataAccessManager,
)
from backend.persistence.sql_alchemy_persistence_boundary import (
    SqlAlchemyPersistenceBoundary,
)
from backend.services.authorization_decision_producer import AuthorizationDecisionProducer

__all__ = ["AuthorizedContentRetrievalController", "DateRangeQuery"]


@dataclass(frozen=True)
class DateRangeQuery:
    """Inclusive interval carried by the startDate and endDate query keys."""

    start_date: date
    end_date: date

    def __post_init__(self) -> None:
        if type(self.start_date) is not date or type(self.end_date) is not date or self.end_date < self.start_date:
            raise ValueError("Invalid inclusive date interval")

    @classmethod
    def from_query(cls, query: QueryParams) -> DateRangeQuery:
        if set(query.keys()) != {"startDate", "endDate"} or any(
            len(query.getlist(key)) != 1 for key in ("startDate", "endDate")
        ):
            raise HTTPException(422, "Expected one startDate and endDate")
        try:
            start = date.fromisoformat(query["startDate"])
            end = date.fromisoformat(query["endDate"])
        except ValueError as exc:
            raise HTTPException(422, "Invalid allocation interval") from exc
        if (
            start.isoformat() != query["startDate"]
            or end.isoformat() != query["endDate"]
            or end < start
        ):
            raise HTTPException(422, "Invalid allocation interval")
        return cls(start, end)


@dataclass(frozen=True)
class AllocationDetailSelection:
    workspace_id: str
    team_id: str
    interval: DateRangeQuery
    allocation_id: str
    kind: Literal["detail"] = field(default="detail", init=False)

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value or value != value.strip() for value in (
            self.workspace_id, self.team_id, self.allocation_id
        )) or not isinstance(self.interval, DateRangeQuery):
            raise ValueError("Invalid allocation detail selection")


@dataclass(frozen=True)
class AllocationChoicesSelection:
    workspace_id: str
    team_id: str
    interval: DateRangeQuery
    allocation_id: str | None = None
    kind: Literal["choices"] = field(default="choices", init=False)

    def __post_init__(self) -> None:
        if (any(not isinstance(value, str) or not value or value != value.strip() for value in (self.workspace_id, self.team_id))
                or not isinstance(self.interval, DateRangeQuery)
                or (self.allocation_id is not None
                    and (not isinstance(self.allocation_id, str) or not self.allocation_id
                         or self.allocation_id != self.allocation_id.strip()))):
            raise ValueError("Invalid allocation choices selection")


AllocationReadSelection: TypeAlias = AllocationDetailSelection | AllocationChoicesSelection


@dataclass(frozen=True)
class _OwnerCandidateFact:
    account: AccountIdentityServerRecord
    membership: WorkspaceMembershipServerRecord
    eligibility: AccessDecisionServerCategory
    disclosures: tuple[ScopedAccessDecisionServerValue, ...]


@dataclass(frozen=True)
class _OwnerCandidateDecisions:
    product_id: str
    product_revision: int
    product: OwnedProductPlanningServerRecord
    product_read: ScopedAccessDecisionServerValue
    candidate_read: ScopedAccessDecisionServerValue


@dataclass(frozen=True)
class _InspectionCandidateSelection:
    mode: Literal["inspect", "simulate"]
    scope: SecurityResourceScopeServerValue
    selection: dict[str, JsonValue]
    origin_selection: dict[str, JsonValue]


@dataclass(frozen=True)
class _InspectionCandidateFact:
    category: Literal["principal", "resource"]
    resource_kind: str
    resource_id: str
    label: str
    revision: int | None
    label_field: str
    revision_proof: ScopedControlAccessBrowserProjection | None
    candidate_disclosure: ScopedAccessDecisionServerValue
    disclosures: tuple[ScopedAccessDecisionServerValue, ...]


@dataclass(frozen=True)
class _InspectionCandidateScopeFact:
    scope: SecurityResourceScopeServerValue
    disclosure: ScopedAccessDecisionServerValue
    requester: ScopedAccessDecisionServerValue
    resource_read: ScopedAccessDecisionServerValue


@dataclass(frozen=True)
class _InspectionCandidateFacts:
    records: tuple[_InspectionCandidateFact, ...]
    actions: tuple[str, ...]
    scopes: tuple[_InspectionCandidateScopeFact, ...]


@dataclass(frozen=True)
class _InspectionCandidateDecisions:
    requester: ScopedAccessDecisionServerValue
    candidates: ScopedAccessDecisionServerValue


class _AssociationTeam(TypedDict):
    id: str
    revision: int
    name: NotRequired[str]


class ProjectAssociationTransportResponse(TypedDict):
    actorId: str
    workspaceId: str
    projectId: str
    # Null is a disclosed absence; denied/unavailable Team reads are HTTP errors.
    team: _AssociationTeam | None


class _HandoffProjectChoice(TypedDict):
    projectId: str
    name: NotRequired[str]
    revision: int
    eligible: bool
    proposalInfo: NotRequired[JsonValue]


class HandoffProjectChoicesTransportResponse(TypedDict):
    actorId: str
    workspaceId: str
    productId: str
    sourceType: Literal["epic", "story", "task"]
    sourceId: str
    projects: list[_HandoffProjectChoice]
    complete: bool


class _TaskRecipientChoice(TypedDict):
    accountId: str
    label: str | None
    accountRevision: int


class TaskRecipientChoicesTransportResponse(TypedDict):
    actorId: str
    workspaceId: str
    projectId: str
    sprintId: str
    taskId: str
    taskRevision: int
    recipients: list[_TaskRecipientChoice]
    managerRouting: NotRequired[dict[str, JsonValue]]


@dataclass(frozen=True)
class InspectionPanels:
    activity: bool = False
    attachments: bool = False


class _ValidatedActivityEntry(TypedDict):
    id: str
    actorId: str
    action: str
    recordedAtUtc: str
    before: NotRequired[dict[str, PydanticJsonValue] | None]
    after: NotRequired[dict[str, PydanticJsonValue] | None]


class _ValidatedAttachment(TypedDict):
    id: str
    metadata: dict[str, PydanticJsonValue]


class _ValidatedActivity(TypedDict):
    outcome: Literal["allowed"]
    selection: InspectionDetailSelection
    activities: list[_ValidatedActivityEntry]


class _ValidatedAttachments(TypedDict):
    outcome: Literal["allowed"]
    selection: InspectionDetailSelection
    attachments: list[_ValidatedAttachment]


class _ValidatedUnavailablePanel(TypedDict):
    outcome: Literal["denied", "unavailable"]
    selection: InspectionDetailSelection


# Pydantic's named recursive JSON alias supports schema generation; the shared
# JsonValue is an implicit recursive type alias and cannot safely be used here.
_ACTIVITY_RESPONSE: TypeAdapter[_ValidatedActivity | _ValidatedUnavailablePanel] = TypeAdapter(_ValidatedActivity | _ValidatedUnavailablePanel)  # type: ignore[arg-type]
_ATTACHMENT_RESPONSE: TypeAdapter[_ValidatedAttachments | _ValidatedUnavailablePanel] = TypeAdapter(_ValidatedAttachments | _ValidatedUnavailablePanel)  # type: ignore[arg-type]
_INSPECTION_SELECTION: TypeAdapter[InspectionDetailSelection] = TypeAdapter(InspectionDetailSelection)  # type: ignore[arg-type]


class AuthorizedAttachmentMetadataIntegration(Protocol):
    """Return independently authorized metadata for the supplied inspection scope."""

    def read(self, session: Session, *, context: AdmittedRequestContext,
             selection: InspectionDetailSelection) -> object: ...


@dataclass(frozen=True)
class HandoffProjectSelection:
    workspace_id: str
    product_id: str
    source_type: Literal["epic", "story", "task"]
    source_id: str


@dataclass(frozen=True)
class PlanningSelection:
    workspace_id: str
    project_id: str | None
    initiative_id: str | None
    epic_id: str | None
    filters: dict[str, JsonValue]
    search: str
    collection: str | None
    page_size: int
    continuation: str | None


@dataclass(frozen=True)
class PlanningCardFact:
    record: InitiativePlanningLaneServerRecord | EpicPriorityPlacementServerRecord | StoryPlanningIntentServerRecord
    fields: frozenset[str]
    controls: tuple[JsonValue, ...]
    proposal_sources: tuple[JsonValue, ...]
    disclose_product: bool
    derived_points: dict[str, JsonValue] | None
    proposal: JsonValue
    disclose_proposal: bool


@dataclass(frozen=True)
class PlanningCardFacts:
    actor_id: str
    session_id: str
    selection: PlanningSelection
    cards: tuple[PlanningCardFact, ...]
    complete: bool
    continuation: str | None


@dataclass(frozen=True)
class PlanningScopeDecisions:
    actor_id: str
    session_id: str
    selection: PlanningSelection


def _path_identifier(request: Request, key: str) -> str:
    value = request.path_params.get(key)
    if not isinstance(value, str) or not value or value != value.strip():
        raise HTTPException(422, f"Invalid {key}")
    return value


def _allocation_choices_selection(request: Request) -> AllocationChoicesSelection:
    query = request.query_params
    allowed = {"startDate", "endDate", "teamId", "allocationId"}
    if any(key not in allowed or len(query.getlist(key)) != 1 for key in query.keys()):
        raise HTTPException(422, "Invalid allocation choices selection")
    interval = DateRangeQuery.from_query(QueryParams([
        (key, value) for key, value in query.multi_items() if key in ("startDate", "endDate")
    ]))
    path_team = request.path_params.get("team_id")
    query_team = query.get("teamId")
    if path_team is not None and (not isinstance(path_team, str) or not path_team or path_team != path_team.strip()):
        raise HTTPException(422, "Invalid team_id")
    if query_team is not None and (not query_team or query_team != query_team.strip()):
        raise HTTPException(422, "Invalid teamId")
    if path_team is not None and query_team is not None and path_team != query_team:
        raise HTTPException(422, "Team selection does not match path")
    team_id = path_team or query_team
    if not isinstance(team_id, str):
        raise HTTPException(422, "Team selection is required")
    allocation_id = query.get("allocationId")
    if allocation_id is not None and (not allocation_id or allocation_id != allocation_id.strip()):
        raise HTTPException(422, "Invalid allocationId")
    return AllocationChoicesSelection(
        workspace_id=_path_identifier(request, "workspace_id"),
        team_id=team_id,
        interval=interval,
        allocation_id=allocation_id,
    )


def _handoff_selection(request: Request) -> HandoffProjectSelection:
    query = request.query_params
    if set(query.keys()) != {"sourceType", "sourceId"} or any(
        len(query.getlist(key)) != 1 for key in ("sourceType", "sourceId")
    ):
        raise HTTPException(422, "Invalid handoff source selection")
    source_type = query["sourceType"]
    source_id = query["sourceId"]
    if source_type not in ("epic", "story", "task") or not source_id or source_id != source_id.strip():
        raise HTTPException(422, "Invalid handoff source selection")
    return HandoffProjectSelection(
        workspace_id=_path_identifier(request, "workspace_id"),
        product_id=_path_identifier(request, "product_id"),
        source_type=cast(Literal["epic", "story", "task"], source_type),
        source_id=source_id,
    )


def _administration_selection(query: QueryParams) -> AdministrationChoicesTransportQuery:
    if any(
        key not in ("resourceType", "resourceId", "productId")
        or len(query.getlist(key)) != 1
        or not query[key]
        or query[key] != query[key].strip()
        for key in query.keys()
    ):
        raise HTTPException(422, "Invalid administration choice selection")
    selection: AdministrationChoicesTransportQuery = {}
    resource_type = query.get("resourceType")
    if resource_type is not None:
        if resource_type not in ("account", "product", "project", "team"):
            raise HTTPException(422, "Invalid administration resource type")
        selection["resourceType"] = cast(Literal["account", "product", "project", "team"], resource_type)
    if "resourceId" in query:
        selection["resourceId"] = query["resourceId"]
    if "productId" in query:
        selection["productId"] = query["productId"]
    if (resource_type == "product" and "resourceId" in query and "productId" in query
            and query["resourceId"] != query["productId"]):
        raise HTTPException(422, "Product selection does not match")
    return selection


def _inspection_selection(
    context: AdmittedRequestContext,
    workspace_id: str,
    object_type: str,
    object_id: str,
    query: QueryParams,
) -> InspectionDetailSelection:
    if not object_id or object_id != object_id.strip() or any(
        len(query.getlist(key)) != 1 for key in query.keys()
    ):
        raise HTTPException(422, "Invalid inspection selection")
    if query.get("context") == "product" and set(query.keys()) == {"context", "productId"}:
        product_id = query["productId"]
        if object_type not in ("initiative", "epic", "story", "task") or not product_id or product_id != product_id.strip():
            raise HTTPException(422, "Invalid Product inspection selection")
        return {
            "actorId": context.account_id, "workspaceId": workspace_id,
            "objectId": object_id, "objectType": cast(Literal["initiative", "epic", "story", "task"], object_type),
            "context": "product", "productId": product_id,
        }
    if query.get("context") == "delivery" and set(query.keys()) == {"context", "projectId", "sprintId"}:
        project_id, sprint_id = query["projectId"], query["sprintId"]
        if (object_type not in ("story", "task") or not project_id or project_id != project_id.strip()
                or not sprint_id or sprint_id != sprint_id.strip()):
            raise HTTPException(422, "Invalid delivery inspection selection")
        return {
            "actorId": context.account_id, "workspaceId": workspace_id,
            "objectId": object_id, "objectType": cast(Literal["story", "task"], object_type),
            "context": "delivery", "projectId": project_id, "sprintId": sprint_id,
        }
    raise HTTPException(422, "Invalid inspection context")


@dataclass(frozen=True)
class TaskRecipientSelection:
    workspace_id: str
    project_id: str
    sprint_id: str
    task_id: str

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value or value != value.strip() for value in (
            self.workspace_id, self.project_id, self.sprint_id, self.task_id
        )):
            raise ValueError("Invalid Task recipient selection")


class AuthorizedContentRetrievalController:
    """Protected, read-only retrieval of scoped content and choices."""

    def __init__(
        self,
        persistence: SqlAlchemyPersistenceBoundary,
        protected_request: FastApiProtectedRequestDependency,
        authorization: AuthorizationDecisionProducer,
        attachment_metadata: AuthorizedAttachmentMetadataIntegration | None = None,
    ) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._authorization = authorization
        self._attachment_metadata = attachment_metadata
        self._identity = IdentityAndWorkspaceMembershipDataAccessManager()
        self._participation = ProjectAndTeamParticipationDataAccessManager()
        self._products = ProductHierarchyAndOwnershipDataAccessManager()
        self._security = SecurityConfigurationAndAuditDataAccessManager()
        self._capacity = CapacityAndAllocationStateDataAccessManager()

    @staticmethod
    def _context(context: AdmittedRequestContext | None) -> AdmittedRequestContext:
        if context is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Protected request context unavailable",
            )
        return context

    @staticmethod
    def _workspace(context: AdmittedRequestContext, workspace_id: str) -> None:
        if context.workspace_id != workspace_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Workspace context does not match",
            )

    async def _admit_request(
        self,
        request: Request,
        context: AdmittedRequestContext | None = None,
    ) -> AdmittedRequestContext:
        admitted = await self._protected_request.protectedRequest(request)
        if context is not None and context != admitted:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Protected request context does not match",
            )
        if admitted.workspace_id is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Workspace context unavailable",
            )
        return admitted

    async def readShares(self, request: Request) -> Response:
        context = await self._admit_request(request)
        return await self.readProjectShares(
            _path_identifier(request, "workspace_id"),
            _path_identifier(request, "team_id"), request.query_params, context,
        )

    async def readProjectTeam(self, request: Request) -> Response:
        context = await self._admit_request(request)
        query = request.query_params
        if set(query.keys()) != {"resourceType", "resourceId"} or any(
            len(query.getlist(key)) != 1 for key in ("resourceType", "resourceId")
        ) or query["resourceType"] != "project":
            raise HTTPException(422, "Invalid Project selection")
        project_id = query["resourceId"]
        if not project_id or project_id != project_id.strip():
            raise HTTPException(422, "Invalid Project selection")
        workspace_id = _path_identifier(request, "workspace_id")
        return await self.readProjectAssociation(context, workspace_id, project_id)

    async def readAvailability(self, request: Request) -> Response:
        context = await self._admit_request(request)
        return await self.readAvailabilityPeriods(
            _path_identifier(request, "workspace_id"),
            _path_identifier(request, "account_id"), request.query_params, context,
        )

    async def readWorkingWeek(self, request: Request) -> Response:
        context = await self._admit_request(request)
        workspace_id = _path_identifier(request, "workspace_id")
        self._workspace(context, workspace_id)
        if request.query_params:
            raise HTTPException(422, "Invalid working-week query")
        def read(session: Session) -> dict[str, JsonValue]:
            state = self._authorization._current_workspace_session(session, context, workspace_id)
            if state == AccessDecisionServerCategory.DENIED:
                raise HTTPException(403, "Workspace session denied")
            if state != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(503, "Workspace session unavailable")
            scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            self._require_decision(self._decision(session, context, scope, "capacity_working_week_read", "workspace", workspace_id))
            basis = self._identity.readWorkingWeek(session, workspace_id=workspace_id)
            if (basis is None or basis.workspace_id != workspace_id or type(basis.revision) is not int
                    or not 0 <= basis.revision <= (1 << 53) - 1
                    or not math.isfinite(basis.standard_week_hours) or basis.standard_week_hours < 0):
                raise HTTPException(503, "Working-week basis unavailable")
            result: dict[str, JsonValue] = {"actorId": context.account_id, "workspaceId": workspace_id, "controls": []}
            hours = self._decision(session, context, scope, "capacity_working_week_read", "workspace", workspace_id, field="standardWeekHours")
            revision = self._decision(session, context, scope, "capacity_working_week_read", "workspace", workspace_id, field="revision")
            if hours.decision == AccessDecisionServerCategory.UNAVAILABLE or revision.decision == AccessDecisionServerCategory.UNAVAILABLE:
                raise HTTPException(503, "Working-week field disclosure unavailable")
            if hours.decision == AccessDecisionServerCategory.ALLOWED:
                result["standardWeekHours"] = basis.standard_week_hours
            if revision.decision == AccessDecisionServerCategory.ALLOWED:
                result["workspaceRevision"] = basis.revision
                result["basisRevision"] = basis.revision
                controls = [self._authorization.projectControl(session, scope=scope, principal_id=context.account_id,
                    action="capacity_working_week_update", resource_kind="workspace", resource_id=workspace_id,
                    resource_revision=basis.revision, field=field).model_dump(mode="json")
                    for field in (None, "standardWeekHours")]
                result["controls"] = cast(list[JsonValue], controls)
            return result
        return JSONResponse(await run_in_threadpool(self._persistence.runReadOnly, read))

    async def readAllocation(
        self,
        workspace_id: str,
        team_id: str,
        allocation_id: str,
        interval: DateRangeQuery | None = None,
        context: AdmittedRequestContext | None = None,
    ) -> Response:
        admitted = self._context(context)
        self._workspace(admitted, workspace_id)
        if interval is None:
            raise HTTPException(422, "Allocation interval is required")
        try:
            AllocationDetailSelection(workspace_id, team_id, interval, allocation_id)
        except ValueError as exc:
            raise HTTPException(422, "Invalid allocation detail selection") from exc
        def read(session: Session) -> dict[str, JsonValue]:
            state = self._authorization._current_workspace_session(session, admitted, workspace_id)
            if state == AccessDecisionServerCategory.DENIED:
                raise HTTPException(403, "Workspace session denied")
            if state != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(503, "Workspace session unavailable")
            team_scope = SecurityResourceScopeServerValue(workspace_id, "team", team_id)
            self._require_decision(self._decision(session, admitted, team_scope, "team_read", "team", team_id, field="id"))
            self._require_decision(self._decision(session, admitted, team_scope, "capacity_allocation_detail_read", "allocation", allocation_id))
            allocation = self._capacity.readAllocation(session, AllocationReadScope(
                workspace_id=workspace_id, team_id=team_id, allocation_id=allocation_id,
                start_date=interval.start_date, end_date=interval.end_date,
            ))
            if allocation is None:
                raise HTTPException(404, "Allocation not found")
            if (type(allocation.revision) is not int or not 0 <= allocation.revision <= (1 << 53) - 1
                    or not math.isfinite(allocation.weekly_rate_value) or allocation.weekly_rate_value < 0
                    or allocation.weekly_rate_unit not in ("hours_per_week", "percentage")
                    or allocation.end_date < allocation.start_date
                    or ((allocation.work_type is None) != (allocation.work_id is None))):
                raise HTTPException(503, "Allocation facts unavailable")
            result: dict[str, JsonValue] = {"actorId": admitted.account_id, "workspaceId": workspace_id,
                "teamId": team_id, "allocationId": allocation_id,
                "interval": {"startDate": interval.start_date.isoformat(), "endDate": interval.end_date.isoformat()},
                "controls": []}
            def allowed(field_name: str) -> bool:
                decision = self._decision(session, admitted, team_scope, "capacity_allocation_detail_read", "allocation",
                                          allocation_id, field=field_name)
                return decision.decision == AccessDecisionServerCategory.ALLOWED
            def any_read(scope: SecurityResourceScopeServerValue, kind: str, target: str, actions: tuple[str, ...]) -> bool:
                return any(self._decision(session, admitted, scope, action, kind, target, field="id").decision
                           == AccessDecisionServerCategory.ALLOWED for action in actions)
            workspace_scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            project_scope = SecurityResourceScopeServerValue(workspace_id, "project", allocation.project_id)
            if allowed("accountId") and any_read(workspace_scope, "account", allocation.account_id, ("workspace_account_read",)):
                result["accountId"] = allocation.account_id
            if allowed("projectId") and any_read(project_scope, "project", allocation.project_id,
                                                  ("project_read", "administration_project_read")):
                result["projectId"] = allocation.project_id
            for field_name, value in (("startDate", allocation.start_date.isoformat()), ("endDate", allocation.end_date.isoformat()),
                                      ("weeklyRateUnit", allocation.weekly_rate_unit), ("weeklyRateValue", allocation.weekly_rate_value)):
                if allowed(field_name):
                    result[field_name] = value
            if allowed("workType") and allowed("workId"):
                disclosed_work = allocation.work_type is None
                if allocation.work_type is not None and allocation.work_id is not None:
                    item = self._products.readSecurityItemRelationships(session, workspace_id=workspace_id, item_id=allocation.work_id)
                    participation = self._participation.reads(session, workspace_id=workspace_id, project_id=allocation.project_id)
                    if len(participation.projects) != 1 or item.kind != allocation.work_type or participation.projects[0].product_id != item.product_id:
                        raise HTTPException(503, "Allocation work relationship unavailable")
                    disclosed_work = any_read(workspace_scope, allocation.work_type, allocation.work_id, ("product_read",))
                    if not disclosed_work and allocation.work_type in ("story", "task"):
                        disclosed_work = any_read(project_scope, allocation.work_type, allocation.work_id,
                                                  ("delivery_work_read", "proposal_work_read"))
                if disclosed_work:
                    result["workType"], result["workId"] = allocation.work_type, allocation.work_id
            if allowed("revision"):
                result["revision"] = allocation.revision
                controls: list[JsonValue] = []
                for action, fields in (("capacity_allocation_update", (None, "projectId", "startDate", "endDate", "weeklyRateUnit", "weeklyRateValue", "workType", "workId")),
                                       ("capacity_allocation_delete", (None,))):
                    for control_field in fields:
                        try:
                            control_value = self._authorization.projectControl(session, scope=team_scope, principal_id=admitted.account_id,
                                action=action, resource_kind="allocation", resource_id=allocation_id,
                                resource_revision=allocation.revision, field=control_field)
                            controls.append(cast(JsonValue, control_value.model_dump(mode="json")))
                        except ValueError:
                            controls.append({"actorId": admitted.account_id, "workspaceId": workspace_id,
                                "resourceId": allocation_id, "action": action, "field": control_field, "relationship": None,
                                "decision": "unavailable", "resourceRevision": None, "workflowRevision": None,
                                "permittedWorkflowDestinations": []})
                result["controls"] = controls
            return result
        return JSONResponse(await run_in_threadpool(self._persistence.runReadOnly, read))

    async def readAllocationChoices(
        self,
        request: Request,
    ) -> Response:
        context = await self._admit_request(request)
        selection = _allocation_choices_selection(request)
        return await self._readAllocationChoices(context, selection)

    async def _readAllocationChoices(
        self, context: AdmittedRequestContext, selection: AllocationChoicesSelection
    ) -> Response:
        self._workspace(context, selection.workspace_id)
        workspace_id, team_id, interval = selection.workspace_id, selection.team_id, selection.interval
        def read(session: Session) -> dict[str, JsonValue]:
            state = self._authorization._current_workspace_session(session, context, workspace_id)
            if state == AccessDecisionServerCategory.DENIED:
                raise HTTPException(403, "Workspace session denied")
            if state != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(503, "Workspace session unavailable")
            team_scope = SecurityResourceScopeServerValue(workspace_id, "team", team_id)
            self._require_decision(self._decision(session, context, team_scope, "team_read", "team", team_id, field="id"))
            self._require_decision(self._decision(session, context, team_scope, "capacity_allocation_choices_read", "team", team_id))
            self._require_decision(self._decision(session, context, team_scope, "team_read", "team", team_id, relationship="members"))
            if selection.allocation_id is not None:
                self._require_decision(self._decision(session, context, team_scope, "capacity_allocation_detail_read",
                                                      "allocation", selection.allocation_id))
                self._require_decision(self._decision(session, context, team_scope, "capacity_allocation_detail_read",
                                                      "allocation", selection.allocation_id, field="accountId"))
            team_facts = self._participation.reads(session, workspace_id=workspace_id, team_id=team_id)
            if len(team_facts.teams) != 1:
                raise HTTPException(503, "Team facts unavailable")
            team = team_facts.teams[0]
            try:
                facts = self._capacity.readAllocationChoices(session, AllocationChoiceReadScope(
                    actor_id=context.account_id, workspace_id=workspace_id, team_id=team_id,
                    start_date=interval.start_date, end_date=interval.end_date, allocation_id=selection.allocation_id,
                ))
            except ValueError as exc:
                raise HTTPException(409, "Allocation choice scope changed") from exc
            workspace_scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            members: list[JsonValue] = []
            for member in facts.members:
                decisions = [self._decision(session, context, workspace_scope, "workspace_account_read", "account", member.account_id, field=field)
                             for field in ("id", "name")]
                if any(value.decision == AccessDecisionServerCategory.UNAVAILABLE for value in decisions):
                    raise HTTPException(503, "Allocation member disclosure unavailable")
                if all(value.decision == AccessDecisionServerCategory.ALLOWED for value in decisions):
                    members.append({"accountId": member.account_id, "name": member.name})
            projects: list[JsonValue] = []
            disclosed_projects: set[str] = set()
            for project in facts.projects:
                project_scope = SecurityResourceScopeServerValue(workspace_id, "project", project.project_id)
                permitted = False
                unavailable = False
                for action in ("project_read", "administration_project_read"):
                    decisions = [self._decision(session, context, project_scope, action, "project", project.project_id, field=field)
                                 for field in ("id", "name")]
                    decisions.append(self._decision(session, context, project_scope, action, "project", project.project_id, relationship="team"))
                    unavailable = unavailable or any(value.decision == AccessDecisionServerCategory.UNAVAILABLE for value in decisions)
                    if all(value.decision == AccessDecisionServerCategory.ALLOWED for value in decisions):
                        permitted = True
                        break
                if not permitted:
                    if unavailable:
                        raise HTTPException(503, "Allocation Project disclosure unavailable")
                    continue
                projects.append({"projectId": project.project_id, "name": project.name})
                disclosed_projects.add(project.project_id)
            work: list[JsonValue] = []
            for item in facts.work:
                eligible_projects = [project_id for project_id in item.project_ids if project_id in disclosed_projects]
                if not eligible_projects:
                    continue
                allowed_projects: list[str] = []
                for project_id in eligible_projects:
                    options: list[tuple[SecurityResourceScopeServerValue, str]] = [(workspace_scope, "product_read")]
                    if item.type in ("story", "task"):
                        project_scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
                        options += [(project_scope, "delivery_work_read"), (project_scope, "proposal_work_read")]
                    unavailable = False
                    for item_scope, action in options:
                        decisions = [self._decision(session, context, item_scope, action, item.type, item.id, field=field)
                                     for field in ("id", "title")]
                        unavailable = unavailable or any(value.decision == AccessDecisionServerCategory.UNAVAILABLE for value in decisions)
                        if all(value.decision == AccessDecisionServerCategory.ALLOWED for value in decisions):
                            allowed_projects.append(project_id)
                            break
                    else:
                        if unavailable:
                            raise HTTPException(503, "Allocation work disclosure unavailable")
                if allowed_projects:
                    work.append({"type": item.type, "id": item.id, "label": item.label, "projectIds": cast(list[JsonValue], allowed_projects)})
            controls: list[JsonValue] = []
            action = "capacity_allocation_update" if facts.selected_allocation is not None else "capacity_allocation_create"
            target_kind = "allocation" if facts.selected_allocation is not None else "team"
            target_id = facts.selected_allocation.id if facts.selected_allocation is not None else team_id
            revision = facts.selected_allocation.revision if facts.selected_allocation is not None else team.revision
            if type(revision) is not int or not 0 <= revision <= (1 << 53) - 1:
                raise HTTPException(503, "Allocation choice revision unavailable")
            revision_action = "capacity_allocation_detail_read" if facts.selected_allocation is not None else "team_read"
            revision_decision = self._decision(session, context, team_scope, revision_action, target_kind, target_id, field="revision")
            if revision_decision.decision != AccessDecisionServerCategory.ALLOWED:
                return {"actorId": context.account_id, "sessionId": context.session_id, "workspaceId": workspace_id,
                    "teamId": team_id, "interval": {"startDate": interval.start_date.isoformat(), "endDate": interval.end_date.isoformat()},
                    "allocationId": selection.allocation_id, "members": members, "projects": projects, "work": work,
                    "controls": [{"actorId": context.account_id, "workspaceId": workspace_id, "resourceId": target_id,
                        "action": action, "field": None, "relationship": None, "decision": "unavailable",
                        "resourceRevision": None, "workflowRevision": None, "permittedWorkflowDestinations": []}]}
            fields: tuple[str | None, ...] = (None, "projectId", "startDate", "endDate", "weeklyRateUnit", "weeklyRateValue", "workType", "workId")
            if facts.selected_allocation is None:
                fields += ("accountId",)
            for field in fields:
                try:
                    value = self._authorization.projectControl(session, scope=team_scope, principal_id=context.account_id,
                        action=action, resource_kind=target_kind, resource_id=target_id, resource_revision=revision, field=field)
                    controls.append(cast(JsonValue, value.model_dump(mode="json")))
                except ValueError:
                    controls.append({"actorId": context.account_id, "workspaceId": workspace_id, "resourceId": target_id,
                        "action": action, "field": field, "relationship": None, "decision": "unavailable",
                        "resourceRevision": None, "workflowRevision": None, "permittedWorkflowDestinations": []})
            return {"actorId": context.account_id, "sessionId": context.session_id, "workspaceId": workspace_id,
                "teamId": team_id, "interval": {"startDate": interval.start_date.isoformat(), "endDate": interval.end_date.isoformat()},
                "allocationId": selection.allocation_id, "members": members, "projects": projects, "work": work, "controls": controls}
        return JSONResponse(await run_in_threadpool(self._persistence.runReadOnly, read))

    async def readActivity(
        self, context: AdmittedRequestContext, selection: InspectionDetailSelection
    ) -> Response:
        try:
            if _INSPECTION_SELECTION.validate_python(selection, strict=True) != selection:
                raise ValueError("Invalid selection")
        except (ValidationError, ValueError) as exc:
            raise HTTPException(422, "Invalid inspection selection") from exc
        workspace = selection["workspaceId"]
        self._workspace(context, workspace)
        if selection["actorId"] != context.account_id:
            raise HTTPException(403, "Inspection actor does not match")

        def read(session: Session) -> dict[str, JsonValue]:
            state = self._authorization._current_workspace_session(session, context, workspace)
            if state == AccessDecisionServerCategory.DENIED:
                raise HTTPException(403, "Workspace session denied")
            if state != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(503, "Workspace session unavailable")
            kind, object_id = selection["objectType"], selection["objectId"]
            if selection["context"] == "product":
                product_id, project_id, sprint_id = selection["productId"], None, None
                scope = SecurityResourceScopeServerValue(workspace, "workspace", workspace)
                object_action, activity_action = "product_read", "activity_product_read"
            else:
                product_id, project_id, sprint_id = None, selection["projectId"], selection["sprintId"]
                scope = SecurityResourceScopeServerValue(workspace, "project", project_id)
                object_action, activity_action = "delivery_work_read", "activity_delivery_read"
            for action, field_name in ((object_action, None), (object_action, "id"), (activity_action, None)):
                self._require_decision(self._decision(session, context, scope, action, kind, object_id, field=field_name))
            fields = {"title": "title", "description": "description", "horizon": "horizon", "rank": "rank",
                      "narrative": "narrative", "acceptance_criteria": "acceptanceCriteria", "owner_id": "ownerId",
                      "story_points": "taskPoints", "provisional_points": "provisionalStoryPoints",
                      "product_complete": "productComplete", "workflow_status": "workflowStatus",
                      "completion_percentage": "completionPercentage", "blocked": "blocked", "notes": "notes",
                      "work_key": "workKey", "business_value": "businessValue", "default_project_id": "defaultProjectId",
                      "persona_id": "personaId", "completion_criteria": "completionCriteria",
                      "reassignment_pending": "reassignmentPending", "completed": "completed"}
            permitted = frozenset(stored for stored, field_name in fields.items() if all(
                self._decision(session, context, scope, action, kind, object_id, field=field_name).decision
                == AccessDecisionServerCategory.ALLOWED for action in (object_action, activity_action)))
            if all(self._decision(session, context, scope, action, kind, object_id, field=field_name).decision
                   == AccessDecisionServerCategory.ALLOWED for action in (object_action, activity_action)
                   for field_name in ("ownerId", "reassignmentPending")):
                permitted = permitted | {"reassignment_original_owner_id"}

            def grouped_value(key: str, value: JsonValue) -> bool:
                if key not in ("affectedObjectIds", "placements") or kind not in ("initiative", "epic", "story"):
                    return False
                if not isinstance(value, list) or not value:
                    return False
                ids: set[str] = set()
                for entry in value:
                    if key == "affectedObjectIds":
                        if not isinstance(entry, str) or not entry:
                            return False
                        target_id, placement = entry, None
                    else:
                        if (not isinstance(entry, dict) or set(entry) != {"objectId", "parentId", "horizon", "rank"}
                                or not isinstance(entry["objectId"], str) or not entry["objectId"]
                                or not isinstance(entry["parentId"], str) or not entry["parentId"]
                                or entry["horizon"] not in (None, "now", "next", "later", "done")
                                or not isinstance(entry["rank"], (str, int, float, type(None)))
                                or isinstance(entry["rank"], bool)):
                            return False
                        target_id, placement = entry["objectId"], entry
                    if target_id in ids:
                        return False
                    ids.add(target_id)
                    target = self._products.readInspectionObject(session, workspace_id=workspace, object_type=kind,
                        object_id=target_id, product_id=product_id, project_id=project_id, sprint_id=sprint_id)
                    if target is None:
                        return False
                    required = (None, "id") if placement is None else (None, "id", "parentId", "rank", "horizon")
                    if any(self._decision(session, context, scope, action, kind, target_id, field=field_name).decision
                           != AccessDecisionServerCategory.ALLOWED for action in (object_action, activity_action)
                           for field_name in required):
                        return False
                    if placement is not None:
                        parent_kind = {"initiative": "product", "epic": "initiative", "story": "epic"}[kind]
                        parent_id = cast(str, placement["parentId"])
                        parent_scope = SecurityResourceScopeServerValue(workspace, "workspace", workspace)
                        parent = self._decision(session, context, parent_scope, "product_read", parent_kind, parent_id, field="id")
                        if parent.decision != AccessDecisionServerCategory.ALLOWED:
                            return False
                return True
            activity_scope = ActivityReadScope(context.account_id, workspace, kind, object_id,
                product_id, project_id, sprint_id, permitted, grouped_value)
            try:
                records = WorkMessagesAndActivityDataAccessManager().readActivity(session, activity_scope)
            except LookupError as exc:
                raise HTTPException(404, "Inspection object does not match its context") from exc
            except ValueError as exc:
                raise HTTPException(503, "Activity evidence unavailable") from exc
            activities: list[JsonValue] = [{"id": row.id, "actorId": row.actor_id, "action": row.action,
                "recordedAtUtc": row.recorded_at_utc.isoformat(), "before": row.before, "after": row.after}
                for row in records]
            return {"outcome": "allowed", "selection": cast(JsonValue, selection), "activities": activities}

        return JSONResponse(await run_in_threadpool(self._persistence.runReadOnly, read))

    async def readAttachments(
        self, context: AdmittedRequestContext, selection: InspectionDetailSelection
    ) -> Response:
        return await self.readAttachmentMetadata(context, selection)

    async def readEligibleRecipients(
        self, context: AdmittedRequestContext, selection: TaskRecipientSelection
    ) -> Response:
        return await self.readTaskRecipients(context, selection)

    def membershipRevisionBasis(
        self, session: Session, context: AdmittedRequestContext, *, workspace_id: str,
        project_id: str, sprint_id: str, story_id: str, action: Literal["story_admit", "story_remove"],
    ) -> list[dict[str, JsonValue]] | None:
        """Disclose the complete revision evidence for one authorized membership command."""
        scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
        checks = (("sprint_plan", "project", project_id, None),
                  (action, "story", story_id, None),
                  ("proposal_plan_source", "story", story_id, None),
                  ("planning_work_read", "story", story_id, None),
                  ("planning_work_read", "story", story_id, "revision"),
                  ("planning_work_read", "story", story_id, "proposal"),
                  ("planning_work_read", "story", story_id, "membershipRevisions"),
                  ("sprint_read", "sprint", sprint_id, "revision"))
        if any(self._decision(session, context, scope, a, kind, target, field=field_name).decision
               != AccessDecisionServerCategory.ALLOWED for a, kind, target, field_name in checks):
            return None
        manager = self._persistence.participants["sprint"]
        if not isinstance(manager, SprintPlanningAndDeliveryExecutionDataAccessManager):
            raise RuntimeError("Invalid Sprint persistence participant")
        try:
            sprint = manager.readCapacitySprint(session, workspace_id=workspace_id, project_id=project_id, sprint_id=sprint_id)
            basis = manager.readStoryMembershipBasis(session, workspace_id=workspace_id, project_id=project_id,
                                                       sprint_id=sprint_id, story_id=story_id)
            if (sprint.start_date > delivery_calendar_date() or sprint.lifecycle.state not in
                    (SprintLifecycleServerCategory.DRAFT, SprintLifecycleServerCategory.PLANNED, SprintLifecycleServerCategory.ACTIVE)):
                return None
        except (NoResultFound, ValueError, DeliveryCalendarUnavailableError):
            return None
        revisions: list[dict[str, JsonValue]] = [
            {"resourceType": "story", "resourceId": story_id, "revision": basis.story.revision},
            {"resourceType": "sprint", "resourceId": sprint_id, "revision": sprint.revision},
        ]
        proposal = manager.readProposal(session, story_id=story_id)
        if proposal is not None:
            former_project = manager.readSprintProjectId(session, workspace_id=workspace_id, sprint_id=proposal.sprint_id)
            if former_project is None:
                return None
            former_scope = SecurityResourceScopeServerValue(workspace_id, "project", former_project)
            former_checks = (("project_read", "project", former_project, "id"),
                             ("sprint_read", "sprint", proposal.sprint_id, "id"),
                             ("planning_work_read", "story", story_id, "proposal"))
            if any(self._decision(session, context, former_scope, a, kind, target, field=field_name).decision
                   != AccessDecisionServerCategory.ALLOWED for a, kind, target, field_name in former_checks):
                return None
            revisions.append({"resourceType": "story_proposal", "resourceId": proposal.proposal_id, "revision": proposal.revision})
        tasks = {task.id: task for task in basis.tasks}
        if len(tasks) != len(basis.tasks) or any(m.task_id not in tasks for m in basis.task_memberships):
            return None
        for task in basis.tasks:
            if any(self._decision(session, context, scope, "planning_work_read", "task", task.id, field=field_name).decision
                   != AccessDecisionServerCategory.ALLOWED for field_name in (None, "id", "revision")):
                return None
            revisions.append({"resourceType": "task", "resourceId": task.id, "revision": task.revision})
        if basis.story_membership is not None:
            revisions.append({"resourceType": "sprint_story_membership",
                "resourceId": membership_revision_resource_id(sprint_id, story_id), "revision": basis.story_membership.revision})
        for membership in basis.task_memberships:
            if action == "story_remove" and membership.removed_at_utc is not None:
                continue
            task = tasks[membership.task_id]
            if action == "story_remove" and task.owner_id is not None:
                if self._decision(session, context, scope, "managed_owner", "task", task.id).decision != AccessDecisionServerCategory.ALLOWED:
                    return None
            revisions.append({"resourceType": "sprint_task_membership",
                "resourceId": membership_revision_resource_id(sprint_id, task.id), "revision": membership.revision})
        if any(type(row["revision"]) is not int or not 0 <= cast(int, row["revision"]) <= (1 << 53) - 1 for row in revisions):
            return None
        return revisions

    def readProposedCandidates(
        self, session: Session, context: AdmittedRequestContext, *, workspace_id: str,
        project_id: str, sprint_id: str, continuation: str | None = None,
    ) -> ProposedWorkTransportResponse:
        """Project one authorized proposal page and totals over its complete scope."""
        self._workspace(context, workspace_id)
        if any(not value or value != value.strip() for value in (project_id, sprint_id)):
            raise HTTPException(422, "Invalid proposed-work scope")
        state = self._authorization._current_workspace_session(session, context, workspace_id)
        if state == AccessDecisionServerCategory.DENIED:
            raise HTTPException(403, "Workspace session denied")
        if state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(503, "Workspace session unavailable")
        scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
        for action in ("project_read", "proposed_work_read"):
            self._require_decision(self._decision(session, context, scope, action, "project", project_id))
        self._require_decision(self._decision(session, context, scope, "sprint_read", "sprint", sprint_id))
        self._require_decision(self._decision(session, context, scope, "sprint_read", "sprint", sprint_id, field="id"))
        participation = self._participation.reads(session, workspace_id=workspace_id, project_id=project_id)
        if len(participation.projects) != 1 or participation.unassociated_projects:
            raise HTTPException(503, "Project association unavailable")
        project = participation.projects[0]
        sprint_manager = self._persistence.participants["sprint"]
        if not isinstance(sprint_manager, SprintPlanningAndDeliveryExecutionDataAccessManager):
            raise RuntimeError("Invalid Sprint persistence participant")
        try:
            sprint = sprint_manager.readCapacitySprint(session, workspace_id=workspace_id, project_id=project_id, sprint_id=sprint_id)
            facts = sprint_manager.readProposedStories(session, workspace_id=workspace_id, project_id=project_id,
                                                       sprint_id=sprint_id, product_id=project.product_id)
        except NoResultFound as exc:
            raise HTTPException(404, "Sprint not found") from exc
        except ValueError as exc:
            raise HTTPException(503, "Proposed-work relationships unavailable") from exc
        if (sprint.workspace_id != workspace_id or sprint.project_id != project_id or sprint.team_id != project.team_id
                or type(sprint.revision) is not int or not 0 <= sprint.revision <= (1 << 53) - 1
                or type(project.revision) is not int or not 0 <= project.revision <= (1 << 53) - 1):
            raise HTTPException(503, "Proposed-work destination unavailable")
        project_revision = self._decision(session, context, scope, "project_read", "project", project_id, field="revision")
        sprint_revision = self._decision(session, context, scope, "sprint_read", "sprint", sprint_id, field="revision")
        sprint_state = self._decision(session, context, scope, "sprint_read", "sprint", sprint_id, field="state")
        items: list[dict[str, JsonValue]] = []
        all_estimates: list[float] = []
        unestimated = 0
        aggregate_complete = True
        collection_complete = True
        for candidate in facts:
            story, proposal = candidate.story, candidate.proposal
            if (not story.id or story.id != story.id.strip() or not proposal.proposal_id
                    or proposal.proposal_id != proposal.proposal_id.strip()
                    or type(story.revision) is not int or not 0 <= story.revision <= (1 << 53) - 1
                    or type(proposal.revision) is not int or not 0 <= proposal.revision <= (1 << 53) - 1):
                aggregate_complete = collection_complete = False
                continue
            disclosure = [self._decision(session, context, scope, "proposal_work_read", "story", story.id, field=field)
                          for field in (None, "id", "revision", "proposal")]
            if any(value.decision != AccessDecisionServerCategory.ALLOWED for value in disclosure):
                aggregate_complete = collection_complete = False
                continue
            estimate_decisions = [self._decision(session, context, scope, "proposal_estimate_read", "story", story.id, field=field)
                                  for field in (None, "provisionalStoryPoints")]
            estimate_allowed = all(value.decision == AccessDecisionServerCategory.ALLOWED for value in estimate_decisions)
            estimate = story.provisional_points
            if estimate_allowed and estimate is not None and (not math.isfinite(estimate) or estimate < 0):
                estimate_allowed = False
            if not estimate_allowed:
                aggregate_complete = False
            elif estimate is None:
                unestimated += 1
            else:
                all_estimates.append(estimate)
            eligibility_decision = self._decision(session, context, scope, "proposal_eligibility_read", "story", story.id)
            eligible: bool | None = None
            if (eligibility_decision.decision == AccessDecisionServerCategory.ALLOWED
                    and sprint_state.decision == AccessDecisionServerCategory.ALLOWED):
                eligible = (sprint.lifecycle.state in (SprintLifecycleServerCategory.DRAFT, SprintLifecycleServerCategory.PLANNED,
                                                       SprintLifecycleServerCategory.ACTIVE)
                            and not candidate.admitted_in_destination
                            and not candidate.admitted_in_other_open_sprint)
            controls: list[JsonValue] = []
            if eligible is True:
                try:
                    control = self._authorization.projectControl(session, scope=scope, principal_id=context.account_id,
                        action="story_admit", resource_kind="story", resource_id=story.id, resource_revision=story.revision)
                    controls.append(cast(JsonValue, control.model_dump(mode="json")))
                except ValueError:
                    controls.append({"actorId": context.account_id, "workspaceId": workspace_id, "resourceId": story.id,
                        "action": "story_admit", "field": None, "relationship": None, "decision": "unavailable",
                        "resourceRevision": None, "workflowRevision": None, "permittedWorkflowDestinations": []})
            try:
                creation_context = (sprint.start_date <= delivery_calendar_date() and sprint.lifecycle.state in
                    (SprintLifecycleServerCategory.DRAFT, SprintLifecycleServerCategory.PLANNED, SprintLifecycleServerCategory.ACTIVE))
            except DeliveryCalendarUnavailableError:
                creation_context = False
            for field_name in (None, "workKey", "title", "description", "completionCriteria"):
                try:
                    create_control = self._authorization.projectControl(session, scope=scope, principal_id=context.account_id,
                        action="delivery_task_create", resource_kind="story", resource_id=story.id,
                        resource_revision=story.revision, field=field_name)
                    if not creation_context and create_control.decision == "allowed":
                        create_control = create_control.model_copy(update={"decision": "unavailable"})
                    controls.append(cast(JsonValue, create_control.model_dump(mode="json")))
                except ValueError:
                    controls.append({"actorId": context.account_id, "workspaceId": workspace_id, "resourceId": story.id,
                        "action": "delivery_task_create", "field": field_name, "relationship": None, "decision": "unavailable",
                        "resourceRevision": None, "workflowRevision": None, "permittedWorkflowDestinations": []})
            projected_story: dict[str, JsonValue] = {"objectType": "story", "id": story.id, "revision": story.revision,
                                                     "controls": controls}
            product_disclosure = (("project_read", "project", project_id, "productId"),
                                  ("planning_work_read", "product", project.product_id, None),
                                  ("planning_work_read", "product", project.product_id, "id"))
            if all(self._decision(session, context, scope, a, kind, target, field=field_name).decision
                   == AccessDecisionServerCategory.ALLOWED for a, kind, target, field_name in product_disclosure):
                projected_story["productId"] = project.product_id
            story_fields: tuple[tuple[str, JsonValue], ...] = (
                ("parentId", story.epic_id), ("workKey", story.work_key), ("title", story.title),
                ("narrative", story.narrative), ("description", story.description),
                ("acceptanceCriteria", story.acceptance_criteria), ("defaultProjectId", story.default_project_id),
                ("personaId", story.persona_id), ("productComplete", story.product_complete),
                ("horizon", story.horizon.value), ("rank", story.rank),
            )
            for field_name, value in story_fields:
                decision = self._decision(session, context, scope, "proposal_work_read", "story", story.id, field=field_name)
                if decision.decision == AccessDecisionServerCategory.ALLOWED:
                    projected_story[field_name] = value
            if estimate_allowed:
                projected_story["provisionalStoryPoints"] = estimate
            proposal_projection: dict[str, JsonValue] = {"proposalId": proposal.proposal_id, "storyId": story.id,
                "projectId": project_id, "sprintId": sprint_id, "revision": proposal.revision, "eligible": eligible}
            if project_revision.decision == AccessDecisionServerCategory.ALLOWED:
                proposal_projection["projectRevision"] = project.revision
            if sprint_revision.decision == AccessDecisionServerCategory.ALLOWED:
                proposal_projection["sprintRevision"] = sprint.revision
            projected_story["proposal"] = proposal_projection
            if eligible is True:
                basis = self.membershipRevisionBasis(session, context, workspace_id=workspace_id,
                    project_id=project_id, sprint_id=sprint_id, story_id=story.id, action="story_admit")
                if basis is not None:
                    projected_story["membershipRevisions"] = cast(JsonValue, basis)
            item: dict[str, JsonValue] = {"proposalId": proposal.proposal_id, "proposalRevision": proposal.revision,
                "storyId": story.id, "storyRevision": story.revision, "projectId": project_id, "sprintId": sprint_id,
                "eligible": eligible, "story": projected_story, "controls": controls}
            # Proposal removal is independently authorized from admission. Its
            # Product and Project planning decisions are not implied by the row.
            if (project_revision.decision == AccessDecisionServerCategory.ALLOWED and
                    "productId" in projected_story):
                try:
                    source_control = self._authorization.projectControl(session, scope=scope, principal_id=context.account_id,
                        action="proposal_plan_source", resource_kind="story", resource_id=story.id, resource_revision=story.revision)
                    project_control = self._authorization.projectControl(session, scope=scope, principal_id=context.account_id,
                        action="sprint_plan", resource_kind="project", resource_id=project_id, resource_revision=project.revision)
                    item["proposalRemoval"] = {"productId": project.product_id,
                        "sourceControl": cast(JsonValue, source_control.model_dump(mode="json")),
                        "projectControl": cast(JsonValue, project_control.model_dump(mode="json"))}
                except ValueError:
                    pass
            if project_revision.decision == AccessDecisionServerCategory.ALLOWED:
                item["projectRevision"] = project.revision
            if sprint_revision.decision == AccessDecisionServerCategory.ALLOWED:
                item["sprintRevision"] = sprint.revision
            if estimate_allowed:
                item["provisionalPoints"] = estimate
            items.append(item)
        try:
            total = math.fsum(all_estimates) if aggregate_complete else None
            if total is not None and not math.isfinite(total):
                total = None
                aggregate_complete = False
        except (OverflowError, ValueError):
            total = None
            aggregate_complete = False
        snapshot = hashlib.sha256(json.dumps({"items": items, "total": total, "unestimated": unestimated if aggregate_complete else None,
            "collectionComplete": collection_complete}, sort_keys=True, ensure_ascii=False, allow_nan=False,
            separators=(",", ":")).encode("utf-8")).hexdigest()
        cursor_scope = ("proposed-work", context.account_id, context.session_id, workspace_id, project_id,
                        sprint_id, str(project.revision), str(sprint.revision), snapshot)
        after: str | None = None
        if continuation is not None:
            try:
                (after,) = sprint_manager._decode_cursor(continuation, cursor_scope, 1)
            except (ValueError, TypeError, UnicodeError) as exc:
                raise HTTPException(409, "Proposed-work continuation is stale or invalid") from exc
            if after not in {item["storyId"] for item in items}:
                raise HTTPException(409, "Proposed-work continuation is stale")
        remaining = [item for item in items if after is None or cast(str, item["storyId"]) > after]
        page = remaining[:50]
        next_cursor = sprint_manager._encode_cursor(cursor_scope, (cast(str, page[-1]["storyId"]),)) if len(remaining) > 50 else None
        return cast(ProposedWorkTransportResponse, {"actorId": context.account_id, "workspaceId": workspace_id,
            "projectId": project_id, "sprintId": sprint_id, "items": page, "provisionalPoints": total,
            "unestimatedStoryCount": unestimated if aggregate_complete else None,
            "provisionalTotalComplete": aggregate_complete, "complete": collection_complete and next_cursor is None,
            "continuation": next_cursor})

    async def readAvailableWork(
        self,
        workspace_id: str,
        query: object | None = None,
        context: AdmittedRequestContext | None = None,
    ) -> Response:
        admitted = self._context(context)
        self._workspace(admitted, workspace_id)
        if not isinstance(query, QueryParams):
            raise HTTPException(422, "Invalid planning selection")
        allowed_keys = {"projectId", "initiativeId", "epicId", "filters", "search", "collection", "pageSize", "continuation"}
        if any(key not in allowed_keys or len(query.getlist(key)) != 1 for key in query.keys()):
            raise HTTPException(422, "Invalid planning selection")
        try:
            raw_filters: object = json.loads(query.get("filters", "{}"))
            checked_filters: object = TypeAdapter(PydanticJsonValue).validate_python(raw_filters)
            if not isinstance(checked_filters, dict):
                raise ValueError("Filters must be an object")
            filters = cast(dict[str, JsonValue], checked_filters)
            raw_size = query.get("pageSize", "50")
            if not raw_size.isdecimal() or str(int(raw_size)) != raw_size or not 0 < int(raw_size) <= (1 << 53) - 1:
                raise ValueError("Invalid page size")
            identifiers = [query.get(key) for key in ("projectId", "initiativeId", "epicId", "continuation")]
            if any(value is not None and (not value or value != value.strip()) for value in identifiers):
                raise ValueError("Invalid planning identifier")
            collection = query.get("collection")
            if collection not in (None, "epics", "stories") or (collection == "stories" and identifiers[2] is None):
                raise ValueError("Invalid planning collection")
            selection = PlanningSelection(workspace_id, identifiers[0], identifiers[1], identifiers[2], filters,
                                          query.get("search", ""), collection, int(raw_size), identifiers[3])
        except (ValueError, ValidationError) as exc:
            raise HTTPException(422, "Invalid planning selection") from exc

        def read(session: Session) -> dict[str, JsonValue]:
            state = self._authorization._current_workspace_session(session, admitted, workspace_id)
            if state == AccessDecisionServerCategory.DENIED:
                raise HTTPException(403, "Workspace session denied")
            if state != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(503, "Workspace session unavailable")
            participation = self._participation.reads(session, workspace_id=workspace_id)
            managed_projects = []
            for project in participation.projects:
                scope = SecurityResourceScopeServerValue(workspace_id, "project", project.id)
                checks = [self._decision(session, admitted, scope, action, "project", project.id)
                          for action in ("project_read", "sprint_plan")]
                if any(check.decision == AccessDecisionServerCategory.UNAVAILABLE for check in checks):
                    if selection.project_id is None or project.id == selection.project_id:
                        raise HTTPException(503, "Planning responsibility unavailable")
                    continue
                if all(check.decision == AccessDecisionServerCategory.ALLOWED for check in checks):
                    managed_projects.append(project)
            projects = [project for project in managed_projects
                        if selection.project_id is None or project.id == selection.project_id]
            if selection.project_id is not None and not projects:
                raise HTTPException(403, "Planning Project denied")
            product_ids = {project.product_id for project in projects}
            workspace_scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            sprint_manager = self._persistence.participants["sprint"]
            if not isinstance(sprint_manager, SprintPlanningAndDeliveryExecutionDataAccessManager):
                raise RuntimeError("Invalid Sprint persistence participant")

            def disclosed(product_id: str, kind: str, target: str, field_name: str | None = None) -> bool:
                decisions = [self._decision(session, admitted,
                    SecurityResourceScopeServerValue(workspace_id, "project", project.id),
                    "planning_work_read", kind, target, field=field_name).decision
                    for project in projects if project.product_id == product_id]
                if AccessDecisionServerCategory.ALLOWED in decisions:
                    return True
                if AccessDecisionServerCategory.UNAVAILABLE in decisions:
                    raise HTTPException(503, "Planning disclosure unavailable")
                return False

            def include(record: object, normalized: object) -> bool:
                if not isinstance(record, (InitiativePlanningLaneServerRecord, EpicPriorityPlacementServerRecord, StoryPlanningIntentServerRecord)):
                    return False
                kind = "initiative" if isinstance(record, InitiativePlanningLaneServerRecord) else "epic" if isinstance(record, EpicPriorityPlacementServerRecord) else "story"
                if record.product_id not in product_ids or not disclosed(record.product_id, "product", record.product_id):
                    return False
                if not all(disclosed(record.product_id, kind, record.id, field_name) for field_name in (None, "id", "revision")):
                    return False
                return True

            def planning_filter_field(record: object, field_name: str) -> bool:
                if isinstance(record, InitiativePlanningLaneServerRecord):
                    kind = "initiative"
                elif isinstance(record, EpicPriorityPlacementServerRecord):
                    kind = "epic"
                elif isinstance(record, StoryPlanningIntentServerRecord):
                    kind = "story"
                else:
                    return False
                return disclosed(record.product_id, kind, record.id, field_name)

            collection_kind: Literal["epics", "stories"] = "stories" if selection.collection == "stories" or (selection.collection is None and selection.epic_id is not None) else "epics"
            try:
                page = self._products.readPlanningHierarchy(session, actor_id=admitted.account_id,
                    session_id=admitted.session_id, workspace_id=workspace_id, project_id=selection.project_id,
                    initiative_id=selection.initiative_id, epic_id=selection.epic_id, collection=collection_kind,
                    requested_collection=selection.collection, filters=selection.filters, search=selection.search,
                    disclosure=include, field_disclosure=planning_filter_field,
                    continuation=selection.continuation, page_size=selection.page_size)
            except ValueError as exc:
                raise HTTPException(422, "Invalid planning query or continuation") from exc
            records: list[InitiativePlanningLaneServerRecord | EpicPriorityPlacementServerRecord | StoryPlanningIntentServerRecord] = []
            seen_initiatives: set[str] = set()
            for record in page.records:
                if isinstance(record, InitiativePlanningLaneServerRecord):
                    if record.id not in seen_initiatives:
                        records.append(record)
                        seen_initiatives.add(record.id)
                    continue
                if isinstance(record, EpicPriorityPlacementServerRecord) and record.initiative_id not in seen_initiatives:
                    initiative = self._products.readObject(session, workspace_id=workspace_id, product_id=record.product_id,
                        object_type="initiative", object_id=record.initiative_id, project_id=None, sprint_id=None)
                    if isinstance(initiative, InitiativePlanningLaneServerRecord) and all(
                        disclosed(initiative.product_id, "initiative", initiative.id, f) for f in (None, "id", "revision")
                    ):
                        records.append(initiative)
                    seen_initiatives.add(record.initiative_id)
                records.append(record)
            cards: list[PlanningCardFact] = []
            for planning_record in records:
                kind: Literal["initiative", "epic", "story"] = "initiative" if isinstance(planning_record, InitiativePlanningLaneServerRecord) else "epic" if isinstance(planning_record, EpicPriorityPlacementServerRecord) else "story"
                names = ("parentId", "workKey", "title", "description", "notes", "businessValue", "narrative",
                         "acceptanceCriteria", "defaultProjectId", "personaId", "productComplete", "horizon", "rank", "provisionalStoryPoints")
                fields = frozenset(name for name in names if disclosed(planning_record.product_id, kind, planning_record.id, name))
                if "parentId" in fields and isinstance(planning_record, (EpicPriorityPlacementServerRecord, StoryPlanningIntentServerRecord)):
                    parent_kind = "initiative" if isinstance(planning_record, EpicPriorityPlacementServerRecord) else "epic"
                    parent_id = planning_record.initiative_id if isinstance(planning_record, EpicPriorityPlacementServerRecord) else planning_record.epic_id
                    if not all(disclosed(planning_record.product_id, parent_kind, parent_id, field) for field in (None, "id")):
                        fields = fields - {"parentId"}
                controls: list[JsonValue] = []
                proposal_sources: list[JsonValue] = []
                if kind in ("epic", "story"):
                    for project in managed_projects:
                        if project.product_id != planning_record.product_id:
                            continue
                        project_scope = SecurityResourceScopeServerValue(workspace_id, "project", project.id)
                        if any(self._decision(session, admitted, project_scope, "project_read", "project", project.id,
                                              field=field).decision != AccessDecisionServerCategory.ALLOWED for field in ("id", "revision")):
                            continue
                        try:
                            source_control = self._authorization.projectControl(session, scope=project_scope,
                                principal_id=admitted.account_id, action="proposal_plan_source", resource_kind=kind,
                                resource_id=planning_record.id, resource_revision=planning_record.revision)
                            project_control = self._authorization.projectControl(session, scope=project_scope,
                                principal_id=admitted.account_id, action="sprint_plan", resource_kind="project",
                                resource_id=project.id, resource_revision=project.revision)
                            proposal_sources.append({"projectId": project.id,
                                "control": cast(JsonValue, source_control.model_dump(mode="json")),
                                "projectControl": cast(JsonValue, project_control.model_dump(mode="json"))})
                        except ValueError:
                            continue
                if kind == "story" and selection.project_id is not None:
                    try:
                        control = self._authorization.projectControl(session,
                            scope=SecurityResourceScopeServerValue(workspace_id, "project", selection.project_id),
                            principal_id=admitted.account_id, action="story_admit", resource_kind="story",
                            resource_id=planning_record.id, resource_revision=planning_record.revision)
                        controls.append(cast(JsonValue, control.model_dump(mode="json")))
                    except ValueError:
                        pass
                derived: dict[str, JsonValue] | None = None
                if disclosed(planning_record.product_id, kind, planning_record.id, "derivedTaskPoints"):
                    inputs = self._products.readHierarchyTaskPointInputs(session, workspace_id=workspace_id,
                        product_id=planning_record.product_id, branch_type=kind, branch_id=planning_record.id)
                    points: list[float] = []
                    unestimated = 0
                    complete = True
                    for task in inputs:
                        if not all(disclosed(planning_record.product_id, "task", task.task_id, f) for f in (None, "id", "taskPoints")):
                            complete = False
                        elif task.story_points is None:
                            unestimated += 1
                        elif math.isfinite(task.story_points) and task.story_points >= 0:
                            points.append(task.story_points)
                        else:
                            complete = False
                    try:
                        total = math.fsum(points) if complete else None
                        if total is not None and not math.isfinite(total):
                            total, complete = None, False
                    except (ValueError, OverflowError):
                        total, complete = None, False
                    derived = {"points": total, "unestimatedTaskCount": unestimated, "complete": complete}
                proposal: JsonValue = None
                show_proposal = kind == "story" and disclosed(planning_record.product_id, kind, planning_record.id, "proposal")
                if show_proposal:
                    current = sprint_manager.readProposal(session, story_id=planning_record.id)
                    if current is not None:
                        destination = sprint_manager.readSprintProjectId(session, workspace_id=workspace_id, sprint_id=current.sprint_id)
                        if destination is None:
                            show_proposal = False
                        else:
                            destination_scope = SecurityResourceScopeServerValue(workspace_id, "project", destination)
                            project_decision = self._decision(session, admitted, destination_scope, "project_read", "project", destination, field="id")
                            sprint_decision = self._decision(session, admitted, destination_scope, "sprint_read", "sprint", current.sprint_id, field="id")
                            if (project_decision.decision == AccessDecisionServerCategory.ALLOWED
                                    and sprint_decision.decision == AccessDecisionServerCategory.ALLOWED
                                    and any(p.id == destination and p.product_id == planning_record.product_id for p in managed_projects)):
                                proposal = {"proposalId": current.proposal_id, "storyId": planning_record.id, "projectId": destination,
                                            "sprintId": current.sprint_id, "revision": current.revision, "eligible": None}
                                project_revision = self._decision(session, admitted, destination_scope,
                                    "project_read", "project", destination, field="revision")
                                destination_projects = [p for p in managed_projects if p.id == destination]
                                if project_revision.decision == AccessDecisionServerCategory.ALLOWED and len(destination_projects) == 1:
                                    proposal["projectRevision"] = destination_projects[0].revision
                                sprint_state = self._decision(session, admitted, destination_scope, "sprint_read",
                                    "sprint", current.sprint_id, field="state")
                                sprint_revision = self._decision(session, admitted, destination_scope, "sprint_read",
                                    "sprint", current.sprint_id, field="revision")
                                eligibility = self._decision(session, admitted, destination_scope, "proposal_eligibility_read",
                                    "story", planning_record.id)
                                if (sprint_state.decision == AccessDecisionServerCategory.ALLOWED
                                        or sprint_revision.decision == AccessDecisionServerCategory.ALLOWED):
                                    try:
                                        target = sprint_manager.readCapacitySprint(session, workspace_id=workspace_id,
                                            project_id=destination, sprint_id=current.sprint_id)
                                        if sprint_revision.decision == AccessDecisionServerCategory.ALLOWED:
                                            proposal["sprintRevision"] = target.revision
                                        if (sprint_state.decision == AccessDecisionServerCategory.ALLOWED
                                                and eligibility.decision == AccessDecisionServerCategory.ALLOWED):
                                            target_facts = sprint_manager.readProposedStories(session, workspace_id=workspace_id,
                                                project_id=destination, sprint_id=current.sprint_id, product_id=planning_record.product_id)
                                            matched = [candidate for candidate in target_facts if candidate.story.id == planning_record.id]
                                            if len(matched) == 1:
                                                proposal["eligible"] = (target.lifecycle.state in (
                                                    SprintLifecycleServerCategory.DRAFT, SprintLifecycleServerCategory.PLANNED,
                                                    SprintLifecycleServerCategory.ACTIVE) and not matched[0].admitted_in_destination
                                                    and not matched[0].admitted_in_other_open_sprint)
                                    except (NoResultFound, ValueError):
                                        pass
                            else:
                                show_proposal = False
                if kind == "story" and show_proposal and isinstance(proposal, dict):
                    destination = cast(str, proposal["projectId"])
                    try:
                        inspection = self._authorization.projectControl(session,
                            scope=SecurityResourceScopeServerValue(workspace_id, "project", destination),
                            principal_id=admitted.account_id, action="proposal_inspection_read", resource_kind="story",
                            resource_id=planning_record.id, resource_revision=planning_record.revision)
                        controls.append(cast(JsonValue, inspection.model_dump(mode="json")))
                    except ValueError:
                        pass
                disclose_product = disclosed(planning_record.product_id, "product", planning_record.product_id, "id")
                cards.append(PlanningCardFact(planning_record, fields, tuple(controls), tuple(proposal_sources),
                                              disclose_product, derived, proposal, show_proposal))
            facts = PlanningCardFacts(admitted.account_id, admitted.session_id, selection, tuple(cards), page.complete, page.continuation)
            return self.buildPlanningProjection(admitted, selection, facts,
                PlanningScopeDecisions(admitted.account_id, admitted.session_id, selection))

        return JSONResponse(await run_in_threadpool(self._persistence.runReadOnly, read))

    async def readProjectAssociation(
        self,
        context: AdmittedRequestContext,
        workspace_id: str,
        project_id: str,
    ) -> Response:
        self._workspace(context, workspace_id)

        def read(session: Session) -> ProjectAssociationTransportResponse:
            scope = SecurityResourceScopeServerValue(
                workspace_id=workspace_id,
                kind="project",
                resource_id=project_id,
            )
            decision = self._authorization.evaluate(
                scope,
                "project_read",
                session=session,
                principal_id=context.account_id,
                resource_kind="project",
                resource_id=project_id,
            )
            if (
                decision.principal_id != context.account_id
                or decision.workspace_id != workspace_id
                or decision.resource_kind != "project"
                or decision.resource_id != project_id
                or decision.action != "project_read"
                or decision.field is not None
                or decision.relationship is not None
            ):
                raise HTTPException(503, "Project disclosure unavailable")
            if decision.decision == AccessDecisionServerCategory.DENIED:
                raise HTTPException(403, "Project disclosure denied")
            if decision.decision != AccessDecisionServerCategory.ALLOWED or decision.restrictions:
                raise HTTPException(503, "Project disclosure unavailable")

            relationship = self._authorization.evaluate(
                scope, "project_read", session=session, principal_id=context.account_id,
                resource_kind="project", resource_id=project_id, relationship="team")
            if (relationship.principal_id != context.account_id or relationship.workspace_id != workspace_id
                    or relationship.resource_kind != "project" or relationship.resource_id != project_id
                    or relationship.action != "project_read" or relationship.field is not None
                    or relationship.relationship != "team" or relationship.restrictions):
                raise HTTPException(503, "Project Team disclosure unavailable")
            if relationship.decision != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(403 if relationship.decision == AccessDecisionServerCategory.DENIED else 503,
                                    "Project Team disclosure unavailable")

            facts = self._participation.reads(
                session, workspace_id=workspace_id, project_id=project_id
            )
            if not facts.projects and not facts.unassociated_projects:
                raise HTTPException(404, "Project not found")
            if len(facts.projects) + len(facts.unassociated_projects) != 1:
                raise HTTPException(503, "Project association is inconsistent")
            result: ProjectAssociationTransportResponse = {
                "actorId": context.account_id,
                "workspaceId": workspace_id,
                "projectId": project_id,
                "team": None,
            }
            if not facts.projects:
                return result

            project = facts.projects[0]
            teams = [team for team in facts.teams if team.id == project.team_id and team.workspace_id == workspace_id]
            if project.id != project_id or project.workspace_id != workspace_id or len(teams) != 1:
                raise HTTPException(503, "Project association is inconsistent")
            team = teams[0]
            team_scope = SecurityResourceScopeServerValue(
                workspace_id=workspace_id, kind="team", resource_id=team.id
            )

            def team_decision(field_name: str | None) -> AccessDecisionServerCategory:
                value = self._authorization.evaluate(
                    team_scope, "team_read", session=session,
                    principal_id=context.account_id, resource_kind="team",
                    resource_id=team.id, field=field_name,
                )
                if (
                    value.principal_id != context.account_id
                    or value.workspace_id != workspace_id
                    or value.resource_kind != "team"
                    or value.resource_id != team.id
                    or value.action != "team_read"
                    or value.field != field_name
                    or value.relationship is not None
                    or value.restrictions
                ):
                    return AccessDecisionServerCategory.UNAVAILABLE
                return value.decision

            disclosure = team_decision(None)
            if disclosure == AccessDecisionServerCategory.DENIED:
                raise HTTPException(403, "Team disclosure denied")
            if disclosure != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(503, "Team disclosure unavailable")
            for field_name in ("id", "revision"):
                disclosure = team_decision(field_name)
                if disclosure != AccessDecisionServerCategory.ALLOWED:
                    raise HTTPException(403 if disclosure == AccessDecisionServerCategory.DENIED else 503,
                                        "Team field disclosure unavailable")
            team_result: _AssociationTeam = {"id": team.id, "revision": team.revision}
            if team_decision("name") == AccessDecisionServerCategory.ALLOWED:
                team_result["name"] = team.name
            result["team"] = team_result
            return result

        result = await run_in_threadpool(self._persistence.runReadOnly, read)
        return JSONResponse(content=result)

    async def readActivityAndAttachments(
        self,
        context: AdmittedRequestContext,
        selection: InspectionDetailSelection,
        requested: InspectionPanels,
    ) -> Response:
        try:
            checked = _INSPECTION_SELECTION.validate_python(selection, strict=True)
        except ValidationError as exc:
            raise HTTPException(422, "Invalid inspection selection") from exc
        if checked != selection:
            raise HTTPException(422, "Invalid inspection selection")
        self._workspace(context, selection["workspaceId"])
        if selection["actorId"] != context.account_id:
            raise HTTPException(403, "Inspection actor does not match")
        details: InspectionDetailsTransportResponse = {}
        if requested.activity:
            try:
                response = await self.readActivity(context, selection)
                if response.status_code != 200:
                    raise HTTPException(response.status_code, "Activity read failed")
                activity = _ACTIVITY_RESPONSE.validate_json(bytes(response.body), strict=True)
                if activity["selection"] != selection:
                    raise HTTPException(503, "Activity scope does not match")
                details["activity"] = cast(ActivityTransportResponse, activity)
            except ValidationError:
                details["activity"] = {"outcome": "unavailable", "selection": selection}
            except HTTPException as exc:
                if exc.status_code not in (403, 503):
                    raise
                details["activity"] = {
                    "outcome": "denied" if exc.status_code == 403 else "unavailable",
                    "selection": selection,
                }
        if requested.attachments:
            try:
                response = await self.readAttachmentMetadata(context, selection)
                if response.status_code != 200:
                    raise HTTPException(response.status_code, "Attachment read failed")
                attachments = _ATTACHMENT_RESPONSE.validate_json(bytes(response.body), strict=True)
                if attachments["selection"] != selection:
                    raise HTTPException(503, "Attachment scope does not match")
                details["attachments"] = cast(AttachmentMetadataTransportResponse, attachments)
            except ValidationError:
                details["attachments"] = {"outcome": "unavailable", "selection": selection}
            except HTTPException as exc:
                if exc.status_code not in (403, 503):
                    raise
                details["attachments"] = {
                    "outcome": "denied" if exc.status_code == 403 else "unavailable",
                    "selection": selection,
                }
        return JSONResponse(content=details)

    async def readPeopleTeamChoices(
        self, context: AdmittedRequestContext, workspace_id: str
    ) -> Response:
        """Return only Teams the current actor may inspect in People."""
        self._workspace(context, workspace_id)

        def read(session: Session) -> dict[str, JsonValue]:
            state = self._authorization._current_workspace_session(session, context, workspace_id)
            if state != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(403 if state == AccessDecisionServerCategory.DENIED else 503,
                                    "Workspace session unavailable")
            workspace = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            self._require_decision(self._decision(session, context, workspace, "workspace_discover", "workspace", workspace_id))
            teams: list[JsonValue] = []
            for team in self._participation.reads(session, workspace_id=workspace_id).teams:
                scope = SecurityResourceScopeServerValue(workspace_id, "team", team.id)
                checks = [self._decision(session, context, scope, "team_read", "team", team.id, field=field).decision
                          for field in (None, "id", "name", "revision")]
                checks.append(self._decision(session, context, scope, "capacity_read", "team", team.id).decision)
                if AccessDecisionServerCategory.UNAVAILABLE in checks:
                    raise HTTPException(503, "Team discovery unavailable")
                if any(value != AccessDecisionServerCategory.ALLOWED for value in checks):
                    continue
                if type(team.revision) is not int or not 0 <= team.revision <= (1 << 53) - 1:
                    raise HTTPException(503, "Team revision unavailable")
                teams.append({"id": team.id, "name": team.name, "revision": team.revision})
            return {"actorId": context.account_id, "sessionId": context.session_id,
                    "workspaceId": workspace_id, "teams": teams}

        return JSONResponse(await run_in_threadpool(self._persistence.runReadOnly, read))

    async def readAdministrationChoices(
        self, context: AdmittedRequestContext, selection: QueryParams
    ) -> Response:
        if context.workspace_id is None:
            raise HTTPException(403, "Workspace context required")
        selected = _administration_selection(selection)
        workspace_id = context.workspace_id
        def read(session: Session) -> dict[str, JsonValue]:
            session_state = self._authorization._current_workspace_session(session, context, workspace_id)
            if session_state == AccessDecisionServerCategory.DENIED:
                raise HTTPException(403, "Workspace session denied")
            if session_state != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(503, "Workspace session unavailable")
            workspace = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            self._require_decision(self._decision(session, context, workspace, "administration_choices_read", "workspace", workspace_id))
            scope: dict[str, JsonValue] = {"actorId": context.account_id, "workspaceId": workspace_id}
            for key, value in selected.items():
                scope[key] = cast(JsonValue, value)
            result: dict[str, JsonValue] = {"scope": scope}
            target_type, target_id = selected.get("resourceType"), selected.get("resourceId")

            def permitted(scope_value: SecurityResourceScopeServerValue, action: str, kind: str, target: str,
                          *, fields: tuple[str, ...] = (), relationship: str | None = None) -> bool:
                checks = [self._decision(session, context, scope_value, action, kind, target)]
                checks += [self._decision(session, context, scope_value, action, kind, target, field=name) for name in fields]
                if relationship is not None:
                    checks.append(self._decision(session, context, scope_value, action, kind, target, relationship=relationship))
                if any(item.decision == AccessDecisionServerCategory.UNAVAILABLE for item in checks):
                    raise HTTPException(503, "Administration disclosure unavailable")
                return all(item.decision == AccessDecisionServerCategory.ALLOWED for item in checks)

            def control(scope_value: SecurityResourceScopeServerValue, action: str, kind: str,
                        target: str, revision: int | None, *, field: str | None = None,
                        relationship: str | None = None) -> dict[str, JsonValue]:
                value = self._authorization.projectControl(session, scope=scope_value, principal_id=context.account_id,
                    action=action, resource_kind=kind, resource_id=target, resource_revision=revision,
                    field=field, relationship=relationship)
                return cast(dict[str, JsonValue], value.model_dump(mode="json"))

            result["invitationDecision"] = control(workspace, "account_invite", "workspace", workspace_id, None)

            accounts, memberships = self._identity.facts(session, workspace_id=workspace_id, account_id=None)
            memberships_by_id = {member.account_id: member for member in memberships}
            account_rows: list[JsonValue] = []
            workspace_members: list[JsonValue] = []
            disclosed_accounts: set[str] = set()
            for account in accounts:
                if target_type == "account" and target_id is not None and account.id != target_id:
                    continue
                member = memberships_by_id.get(account.id)
                if member is None:
                    raise HTTPException(503, "Workspace membership unavailable")
                if not permitted(workspace, "workspace_account_read", "account", account.id,
                                 fields=("id", "name", "revision")):
                    continue
                entry: dict[str, JsonValue] = {"accountId": account.id, "name": account.username, "revision": account.revision}
                entry["deactivationDecision"] = control(workspace, "account_deactivate", "account", account.id, account.revision)
                account_rows.append(entry)
                # The account directory also serves account administration, which
                # must retain inactive accounts. Membership candidates are only
                # active accounts with an active workspace membership.
                if account.active and member.active:
                    workspace_members.append({"accountId": account.id})
                disclosed_accounts.add(account.id)
            result["accounts"], result["workspaceMemberships"] = account_rows, workspace_members

            product_rows: list[JsonValue] = []
            product_controls: list[JsonValue] = [control(workspace, "product_create", "workspace", workspace_id, None)]
            product_controls.extend(control(workspace, "product_create", "workspace", workspace_id, None, field=field_name)
                                    for field_name in ("name", "goal", "summary"))
            available_products = self._products.readWorkspaceProductsForDiscovery(session, workspace_id=workspace_id)
            disclosed_products: set[str] = set()
            for product in available_products:
                if target_type == "product" and target_id is not None and product.id != target_id:
                    continue
                if not permitted(workspace, "administration_product_read", "product", product.id,
                                 fields=("id", "name", "revision")):
                    continue
                entry = {"id": product.id, "name": product.name, "revision": product.revision}
                for field_name in ("goal", "summary", "archived"):
                    value = self._decision(session, context, workspace, "administration_product_read", "product", product.id, field=field_name)
                    if value.decision == AccessDecisionServerCategory.UNAVAILABLE:
                        raise HTTPException(503, "Product field disclosure unavailable")
                    if value.decision == AccessDecisionServerCategory.ALLOWED:
                        entry[field_name] = getattr(product, field_name)
                product_rows.append(cast(JsonValue, entry))
                disclosed_products.add(product.id)
                for action in ("product_edit", "product_archive", "product_owner_add", "product_owner_remove"):
                    product_controls.append(control(workspace, action, "product", product.id, product.revision))
                for field_name in ("name", "goal", "summary"):
                    product_controls.append(control(workspace, "product_edit", "product", product.id, product.revision, field=field_name))
                for action in ("product_owner_add", "product_owner_remove"):
                    product_controls.append(control(workspace, action, "product", product.id, product.revision, relationship="owner"))
            result["products"], result["controls"] = product_rows, product_controls

            facts = self._participation.reads(session, workspace_id=workspace_id)
            if facts.unassociated_projects:
                raise HTTPException(503, "Project association unavailable")
            teams: list[JsonValue] = []
            team_members: list[JsonValue] = []
            memberships_disclosed = True
            disclosed_teams: dict[str, DeliveryTeamParticipationServerRecord] = {}
            team_controls: dict[str, JsonValue] = {"create": control(workspace, "team_create", "workspace", workspace_id, None),
                                                   "createName": control(workspace, "team_create", "workspace", workspace_id, None, field="name"),
                                                   "edit": [], "addMember": [], "removeMember": []}
            for team in facts.teams:
                if target_type == "team" and target_id is not None and team.id != target_id:
                    continue
                team_scope = SecurityResourceScopeServerValue(workspace_id, "team", team.id)
                if not permitted(team_scope, "team_read", "team", team.id, fields=("id", "name", "revision")):
                    continue
                teams.append({"id": team.id, "name": team.name, "revision": team.revision})
                disclosed_teams[team.id] = team
                for action, output in (("team_edit", "edit"), ("team_member_add", "addMember"), ("team_member_remove", "removeMember")):
                    target_list = cast(list[JsonValue], team_controls[output])
                    target_list.append(control(team_scope, action, "team", team.id, team.revision))
                    if action == "team_edit":
                        target_list.append(control(team_scope, action, "team", team.id, team.revision, field="name"))
                    else:
                        target_list.append(control(team_scope, action, "team", team.id, team.revision, relationship="member"))
                if permitted(team_scope, "team_read", "team", team.id, relationship="members"):
                    for account_id in team.member_account_ids:
                        if account_id in disclosed_accounts:
                            team_members.append({"teamId": team.id, "accountId": account_id})
                        else:
                            memberships_disclosed = False
                else:
                    memberships_disclosed = False
            result["teams"], result["teamControls"] = teams, team_controls
            if memberships_disclosed:
                result["teamMemberships"] = team_members

            project_rows: list[JsonValue] = []
            project_controls: dict[str, JsonValue] = {"create": control(workspace, "project_create", "workspace", workspace_id, None),
                "createFields": [control(workspace, "project_create", "workspace", workspace_id, None, field=field_name)
                                 for field_name in ("name", "projectKey", "productId")],
                "createTeam": control(workspace, "project_create", "workspace", workspace_id, None, relationship="team"),
                "edit": [], "replaceTeam": []}
            for project in facts.projects:
                if target_type == "project" and target_id is not None and project.id != target_id:
                    continue
                project_scope = SecurityResourceScopeServerValue(workspace_id, "project", project.id)
                if not permitted(project_scope, "administration_project_read", "project", project.id,
                    fields=("id", "name", "revision", "projectKey", "productId"), relationship="team"):
                    continue
                if project.team_id not in disclosed_teams:
                    continue
                project_rows.append({"id": project.id, "name": project.name, "revision": project.revision,
                                     "projectKey": project.project_key, "productId": project.product_id, "teamId": project.team_id})
                edits = cast(list[JsonValue], project_controls["edit"])
                replacements = cast(list[JsonValue], project_controls["replaceTeam"])
                edits.append(control(project_scope, "project_edit", "project", project.id, project.revision))
                for field_name in ("name", "projectKey", "productId"):
                    edits.append(control(project_scope, "project_edit", "project", project.id, project.revision, field=field_name))
                replacements.append(control(project_scope, "project_team_replace", "project", project.id, project.revision))
                replacements.append(control(project_scope, "project_team_replace", "project", project.id, project.revision, relationship="team"))
                if target_type == "project" and target_id == project.id:
                    selected_team = disclosed_teams[project.team_id]
                    result["team"] = {"id": project.team_id, "name": selected_team.name}
            result["projects"], result["projectControls"] = project_rows, project_controls
            if target_id is not None:
                rows = {"account": account_rows, "product": product_rows, "project": project_rows, "team": teams}.get(target_type or "", [])
                if not any(isinstance(row, dict) and (row.get("id") == target_id or row.get("accountId") == target_id) for row in rows):
                    raise HTTPException(403, "Selected administration resource denied")
            if selected.get("productId") is not None:
                selected_product = selected["productId"]
                if selected_product not in disclosed_products:
                    raise HTTPException(403, "Selected Product denied")
                owner_access = self._decision(session, context, workspace, "administration_product_read", "product",
                                              selected_product, relationship="owner")
                if owner_access.decision == AccessDecisionServerCategory.UNAVAILABLE:
                    raise HTTPException(503, "Owner disclosure unavailable")
                if owner_access.decision == AccessDecisionServerCategory.ALLOWED:
                    owners: list[JsonValue] = []
                    owners_disclosed = True
                    for row in self._products.readOwners(session, workspace_id=workspace_id, product_id=selected_product):
                        if row.account_id in disclosed_accounts:
                            owners.append({"id": row.association_id, "productId": selected_product,
                                           "accountId": row.account_id, "revision": row.association_revision})
                        else:
                            owners_disclosed = False
                    if owners_disclosed:
                        result["ownerships"] = owners
                try:
                    owner_facts, owner_decisions = self._owner_choice_facts(session, context, selected_product)
                    response = self.projectAccountChoices(context, selected_product, owner_facts, owner_decisions)
                    projected: object = json.loads(response.body)
                    if not isinstance(projected, dict):
                        raise HTTPException(503, "Owner candidate projection unavailable")
                    result["productOwnerCandidates"] = cast(JsonValue, projected)
                except HTTPException as exc:
                    # A Product-only query is the owner selector's dedicated
                    # candidate read. Preserve its denial instead of making an
                    # undisclosed candidate list look like an empty result.
                    if exc.status_code != 403 or target_type is None:
                        raise
            return result
        result = await run_in_threadpool(self._persistence.runReadOnly, read)
        return JSONResponse(result)

    def _decision(
        self, session: Session, context: AdmittedRequestContext, scope: SecurityResourceScopeServerValue,
        action: str, kind: str, target: str, *, field: str | None = None, relationship: str | None = None,
    ) -> ScopedAccessDecisionServerValue:
        value = self._authorization.evaluate(scope, action, session=session, principal_id=context.account_id,
            resource_kind=kind, resource_id=target, field=field, relationship=relationship)
        if (value.principal_id != context.account_id or value.workspace_id != scope.workspace_id
                or value.action != action or value.resource_kind != kind or value.resource_id != target
                or value.field != field or value.relationship != relationship or value.restrictions):
            raise HTTPException(503, "Inconsistent disclosure decision")
        return value

    @staticmethod
    def _require_decision(decision: ScopedAccessDecisionServerValue) -> None:
        if decision.decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(403, "Disclosure denied")
        if decision.decision != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(503, "Disclosure unavailable")

    def _planning_manager(self) -> SprintPlanningAndDeliveryExecutionDataAccessManager:
        manager = self._persistence.participants["sprint"]
        if not isinstance(manager, SprintPlanningAndDeliveryExecutionDataAccessManager):
            raise RuntimeError("Invalid Sprint persistence participant")
        return manager

    def _planning_decision(self, session: Session, access: AdmittedRequestContext,
                           scope: SecurityResourceScopeServerValue, action: str, kind: str, target: str,
                           *, field: str | None = None, relationship: str | None = None) -> AccessDecisionServerCategory:
        try:
            return self._decision(session, access, scope, action, kind, target, field=field, relationship=relationship).decision
        except HTTPException as exc:
            if exc.status_code != 503:
                raise
            return AccessDecisionServerCategory.UNAVAILABLE

    def _planning_control(self, session: Session, access: AdmittedRequestContext,
                          scope: SecurityResourceScopeServerValue, action: str, kind: str,
                          target: str, revision: int, field: str | None = None) -> JsonValue:
        try:
            value = self._authorization.projectControl(session, scope=scope, principal_id=access.account_id,
                action=action, resource_kind=kind, resource_id=target, resource_revision=revision, field=field)
            return cast(JsonValue, value.model_dump(mode="json"))
        except ValueError:
            return {"actorId": access.account_id, "workspaceId": scope.workspace_id, "resourceId": target,
                    "action": action, "field": field, "relationship": None, "decision": "unavailable",
                    "resourceRevision": None, "workflowRevision": None, "permittedWorkflowDestinations": []}

    def readSelectedPlanningContextInSession(
        self, session: Session, access: AdmittedRequestContext, *,
        workspace_id: str, project_id: str, sprint_id: str,
    ) -> tuple[ProjectDeliveryAssociationServerRecord, SprintPlanningLifecycleServerRecord,
               DeliveryTeamParticipationServerRecord, SecurityResourceScopeServerValue]:
        state = self._authorization._current_workspace_session(session, access, workspace_id)
        if state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(403 if state == AccessDecisionServerCategory.DENIED else 503,
                                "Workspace session unavailable")
        scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
        for action, kind, target in (("project_read", "project", project_id),
                                     ("sprint_plan", "project", project_id),
                                     ("sprint_read", "sprint", sprint_id)):
            decision = self._planning_decision(session, access, scope, action, kind, target)
            if decision != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(403 if decision == AccessDecisionServerCategory.DENIED else 503,
                                    "Sprint planning disclosure unavailable")
        manager = self._planning_manager()
        page = manager.readPlanningContext(session, actor_id=access.account_id, session_id=access.session_id,
            workspace_id=workspace_id, project_id=project_id, sprint_id=sprint_id,
            start_date=None, end_date=None)
        if len(page.projects) != 1 or len(page.sprints) != 1:
            raise HTTPException(404, "Planning Sprint not found")
        project, sprint = page.projects[0], page.sprints[0]
        if sprint.team_id != project.team_id or len(page.teams) != 1 or page.teams[0].id != project.team_id:
            raise HTTPException(503, "Sprint Team association unavailable")
        return project, sprint, page.teams[0], scope

    def projectPersonaInSession(
        self, session: Session, context: AdmittedRequestContext, *, product_id: str,
        persona: ProductPersonaSelectionServerRecord,
    ) -> dict[str, JsonValue] | None:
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
        item["controls"] = [self._planning_control(session, context, scope, "persona_manage", "persona", persona.id,
            persona.revision, field) for field in (None, "name", "description", "attributes")]
        return item

    def readPersonasInSession(
        self, session: Session, context: AdmittedRequestContext, *, workspace_id: str,
        product_id: str, persona_id: str | None = None,
    ) -> list[JsonValue]:
        self._workspace(context, workspace_id)
        state = self._authorization._current_workspace_session(session, context, workspace_id)
        if state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(403 if state == AccessDecisionServerCategory.DENIED else 503,
                                "Workspace session unavailable")
        scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
        for action, field in (("product_read", None), ("product_read", "id"), ("persona_read", None)):
            self._require_decision(self._decision(session, context, scope, action, "product", product_id, field=field))
        if self._products.readProduct(session, workspace_id=workspace_id, product_id=product_id) is None:
            raise HTTPException(404, "Product not found")
        if persona_id is None:
            records = self._products.readPersonas(session, product_id=product_id)
        else:
            record = self._products.readPersona(session, product_id=product_id, persona_id=persona_id)
            if record is None:
                raise HTTPException(404, "Persona not found in Product")
            records = (record,)
        result: list[JsonValue] = []
        seen: set[str] = set()
        for persona in records:
            if persona.id in seen:
                raise HTTPException(503, "Duplicate Persona identity")
            seen.add(persona.id)
            item = self.projectPersonaInSession(session, context, product_id=product_id, persona=persona)
            if item is not None:
                result.append(item)
            elif persona_id is not None:
                raise HTTPException(403, "Persona disclosure denied")
        return result

    def allowsHandoffSprintInSession(
        self, session: Session, context: AdmittedRequestContext, *, workspace_id: str,
        product_id: str, project_id: str, record: SprintPlanningLifecycleServerRecord,
    ) -> bool:
        self._workspace(context, workspace_id)
        state = self._authorization._current_workspace_session(session, context, workspace_id)
        if state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(403 if state == AccessDecisionServerCategory.DENIED else 503,
                                "Workspace session unavailable")
        facts = self._participation.reads(session, workspace_id=workspace_id, project_id=project_id)
        if (len(facts.projects) != 1 or facts.unassociated_projects or facts.projects[0].product_id != product_id
                or record.workspace_id != workspace_id or record.project_id != project_id
                or record.team_id != facts.projects[0].team_id):
            raise HTTPException(503, "Handoff Sprint context unavailable")
        scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
        checks = [self._planning_decision(session, context, scope, "proposal_project_read", "project", project_id, field=field)
                  for field in (None, "id")]
        checks.extend(self._planning_decision(session, context, scope, "proposal_sprint_read", "sprint", record.id, field=field)
                      for field in (None, "id", "revision", "state"))
        return all(value == AccessDecisionServerCategory.ALLOWED for value in checks)

    def allowsDeliverySprintInSession(
        self, session: Session, access: AdmittedRequestContext, *,
        record: SprintPlanningLifecycleServerRecord,
    ) -> bool:
        self._workspace(access, record.workspace_id)
        state = self._authorization._current_workspace_session(session, access, record.workspace_id)
        if state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(403 if state == AccessDecisionServerCategory.DENIED else 503,
                                "Workspace session unavailable")
        facts = self._participation.reads(session, workspace_id=record.workspace_id, project_id=record.project_id)
        if len(facts.projects) != 1 or facts.projects[0].team_id != record.team_id:
            raise HTTPException(503, "Sprint Team association unavailable")
        scope = SecurityResourceScopeServerValue(record.workspace_id, "project", record.project_id)
        team_scope = SecurityResourceScopeServerValue(record.workspace_id, "team", record.team_id)
        decisions = [self._planning_decision(session, access, scope, "sprint_read", "sprint", record.id, field=field)
                     for field in (None, "id", "name", "state", "startDate", "endDate")]
        decisions.extend((self._planning_decision(session, access, scope, "project_read", "project", record.project_id,
                                                   relationship="team"),
                          self._planning_decision(session, access, scope, "sprint_read", "sprint", record.id,
                                                  relationship="project"),
                          self._planning_decision(session, access, team_scope, "team_read", "team", record.team_id, field="id")))
        if AccessDecisionServerCategory.UNAVAILABLE in decisions:
            raise HTTPException(503, "Sprint disclosure authority unavailable")
        return all(value == AccessDecisionServerCategory.ALLOWED for value in decisions)

    def readPlanningAdmittedPointsInSession(
        self, session: Session, access: AdmittedRequestContext, *, workspace_id: str,
        project_id: str, sprint_id: str,
    ) -> tuple[tuple[AdmittedTaskPointInput, ...], bool]:
        """Return admitted Task estimates only when each Task is readable in this Sprint."""
        self._workspace(access, workspace_id)
        state = self._authorization._current_workspace_session(session, access, workspace_id)
        if state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(403 if state == AccessDecisionServerCategory.DENIED else 503,
                                "Workspace session unavailable")
        scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
        for action, kind, target in (("project_read", "project", project_id), ("sprint_read", "sprint", sprint_id)):
            self._require_decision(self._decision(session, access, scope, action, kind, target))
        page = self._planning_manager().readAdmittedWork(session, actor_id=access.account_id,
            session_id=access.session_id, workspace_id=workspace_id, project_id=project_id,
            sprint_id=sprint_id, collection="board_tasks")
        disclosed = all(all(self._planning_decision(session, access, scope, "delivery_work_read", "task", item.task_id, field=field)
            == AccessDecisionServerCategory.ALLOWED for field in (None, "id", "taskPoints")) for item in page.point_inputs)
        return (page.point_inputs if disclosed else (), disclosed)

    def readPlanningCalendarInSession(
        self, session: Session, access: AdmittedRequestContext, *, workspace_id: str,
        start: date, end: date, project_id: str | None, continuation: str | None,
    ) -> dict[str, JsonValue]:
        state = self._authorization._current_workspace_session(session, access, workspace_id)
        if state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(403 if state == AccessDecisionServerCategory.DENIED else 503,
                                "Workspace session unavailable")
        manager = self._planning_manager()
        try:
            page = manager.readPlanningContext(session, actor_id=access.account_id, session_id=access.session_id,
                workspace_id=workspace_id, project_id=project_id, sprint_id=None,
                start_date=start, end_date=end, continuation=continuation)
        except ValueError as exc:
            raise HTTPException(409, "Planning continuation is invalid or stale") from exc
        lanes: list[JsonValue] = []
        team_ids = {team.id for team in page.teams}
        for project in page.projects:
            scope = SecurityResourceScopeServerValue(workspace_id, "project", project.id)
            team_scope = SecurityResourceScopeServerValue(workspace_id, "team", project.team_id)
            checks = [self._planning_decision(session, access, scope, "project_read", "project", project.id, field=f)
                      for f in (None, "id", "name")]
            checks.extend((self._planning_decision(session, access, scope, "sprint_plan", "project", project.id),
                self._planning_decision(session, access, scope, "project_read", "project", project.id, relationship="team"),
                self._planning_decision(session, access, team_scope, "team_read", "team", project.team_id, field="id")))
            if any(check != AccessDecisionServerCategory.ALLOWED for check in checks) or project.team_id not in team_ids:
                if project_id == project.id:
                    raise HTTPException(503 if AccessDecisionServerCategory.UNAVAILABLE in checks else 403,
                                        "Planning Project disclosure unavailable")
                continue
            sprints: list[JsonValue] = []
            for sprint in page.sprints:
                if sprint.project_id != project.id:
                    continue
                if sprint.team_id != project.team_id:
                    raise HTTPException(503, "Sprint Team association unavailable")
                fields = (None, "id", "name", "startDate", "endDate", "state", "revision")
                if any(self._planning_decision(session, access, scope, "sprint_read", "sprint", sprint.id, field=f)
                       != AccessDecisionServerCategory.ALLOWED for f in fields):
                    continue
                sprints.append({"id": sprint.id, "projectId": project.id, "name": sprint.name,
                    "startDate": sprint.start_date.isoformat(), "endDate": sprint.end_date.isoformat(),
                    "state": sprint.lifecycle.state.value, "revision": sprint.revision})
            controls: list[JsonValue] = []
            if self._planning_decision(session, access, scope, "project_read", "project", project.id,
                              field="revision") == AccessDecisionServerCategory.ALLOWED:
                controls.append(self._planning_control(session, access, scope, "sprint_create", "project", project.id, project.revision))
                controls.append(self._planning_control(session, access, scope, "sprint_plan", "project", project.id, project.revision))
            lanes.append({"id": project.id, "name": project.name, "controls": controls, "sprints": sprints})
        if project_id is not None and not page.projects:
            raise HTTPException(404, "Planning Project not found")
        return {"projects": lanes, "continuation": page.continuation}

    def readObjectInSession(
        self, session: Session, context: AdmittedRequestContext, *, workspace_id: str,
        object_type: Literal["initiative", "epic", "story", "task"], object_id: str,
        product_id: str | None = None, project_id: str | None = None, sprint_id: str | None = None,
        proposed: bool = False,
    ) -> InitiativePlanningLaneServerRecord | EpicPriorityPlacementServerRecord | StoryPlanningIntentServerRecord | TaskDeliveryExecutionServerRecord | None:
        """Resolve and authorize one canonical object in its actual parent context."""
        self._workspace(context, workspace_id)
        state = self._authorization._current_workspace_session(session, context, workspace_id)
        if state == AccessDecisionServerCategory.DENIED:
            raise HTTPException(403, "Workspace session denied")
        if state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(503, "Workspace session unavailable")
        if product_id is not None and project_id is None and sprint_id is None and not proposed:
            scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            for field in (None, "id"):
                self._require_decision(self._decision(session, context, scope, "product_read", "product", product_id, field=field))
            item = self._products.readInspectionObject(session, workspace_id=workspace_id, object_type=object_type,
                object_id=object_id, product_id=product_id, project_id=None, sprint_id=None)
            action = "product_read"
        elif product_id is None and project_id is not None and sprint_id is not None and object_type in ("story", "task"):
            scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
            if proposed:
                if object_type != "story":
                    raise HTTPException(422, "Only Stories can be proposed")
                proposal = SprintPlanningAndDeliveryExecutionDataAccessManager().readProposal(session, story_id=object_id)
                if proposal is None or proposal.sprint_id != sprint_id:
                    return None
                item = self._products.readObject(session, workspace_id=workspace_id, object_type=object_type,
                    object_id=object_id, product_id=None, project_id=project_id, sprint_id=sprint_id)
                action = "proposal_inspection_read"
            else:
                item = self._products.readInspectionObject(session, workspace_id=workspace_id, object_type=object_type,
                    object_id=object_id, product_id=None, project_id=project_id, sprint_id=sprint_id)
                action = "delivery_work_read"
            if item is not None:
                for parent_action, kind, parent in (("project_read", "project", project_id),
                                                    ("sprint_read", "sprint", sprint_id)):
                    for field in (None, "id"):
                        self._require_decision(self._decision(session, context, scope, parent_action, kind, parent, field=field))
        else:
            raise HTTPException(422, "A Product or delivery object context is required")
        if item is None:
            return None
        for field in (None, "id", "revision"):
            self._require_decision(self._decision(session, context, scope, action, object_type, object_id, field=field))
        if project_id is not None and not proposed:
            self._require_decision(self._decision(session, context, scope, action, object_type, object_id, relationship="sprint"))
        return item

    def readPersonalArrangementInSession(
        self, session: Session, context: AdmittedRequestContext, key: PersonalArrangementKey,
    ) -> PersonalArrangementServerValue | None:
        self._workspace(context, key.workspace_id)
        if key.account_id != context.account_id:
            raise HTTPException(403, "Personal arrangement scope denied")
        own = self._authorization.authorizeOwnProfile(session, replace(context, workspace_id=None))
        if (own.principal_id != context.account_id or own.workspace_id is not None or own.resource_kind != "account"
                or own.resource_id != context.account_id or own.action != "own_profile_read"
                or own.field is not None or own.relationship is not None or own.restrictions):
            raise HTTPException(503, "Session authorization unavailable")
        self._require_decision(own)
        scope = SecurityResourceScopeServerValue(key.workspace_id, "workspace", key.workspace_id)
        self._require_decision(self._decision(session, context, scope, "personal_arrangement_read",
                                              "personal_arrangement", key.account_id))
        return PersonalPresentationStateDataAccessManager().readArrangement(session, key)

    def readDeliveryPageInSession(
        self, session: Session, context: AdmittedRequestContext, *, workspace_id: str,
        project_id: str, sprint_id: str, objects: Sequence[tuple[str, str, int | float]],
    ) -> None:
        """Authorize each returned page item in its admitted Sprint and parent context."""
        self._workspace(context, workspace_id)
        state = self._authorization._current_workspace_session(session, context, workspace_id)
        if state == AccessDecisionServerCategory.DENIED:
            raise HTTPException(403, "Workspace session denied")
        if state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(503, "Workspace session unavailable")
        scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
        for action, kind, target in (("project_read", "project", project_id), ("sprint_read", "sprint", sprint_id)):
            for field in (None, "id"):
                self._require_decision(self._decision(session, context, scope, action, kind, target, field=field))
        seen: set[tuple[str, str]] = set()
        for kind, object_id, revision in objects:
            if kind not in ("story", "task") or (kind, object_id) in seen:
                raise HTTPException(503, "Delivery page identity is unavailable")
            seen.add((kind, object_id))
            item = self._products.readInspectionObject(session, workspace_id=workspace_id,
                object_type=cast(Literal["story", "task"], kind), object_id=object_id,
                product_id=None, project_id=project_id, sprint_id=sprint_id)
            if item is None or item.revision != revision:
                raise HTTPException(503, "Delivery page object context is unavailable")
            for field in (None, "id", "revision"):
                self._require_decision(self._decision(session, context, scope, "delivery_work_read", kind, object_id, field=field))
            self._require_decision(self._decision(session, context, scope, "delivery_work_read", kind, object_id, relationship="sprint"))

    def readDiscussionInSession(
        self, session: Session, context: AdmittedRequestContext, *, workspace_id: str,
        object_type: Literal["epic", "task"], object_id: str, product_id: str | None,
        project_id: str | None, sprint_id: str | None,
    ) -> tuple[EpicPriorityPlacementServerRecord | TaskDeliveryExecutionServerRecord, tuple[DiscussionMessageRead, ...]]:
        owner = self.readObjectInSession(session, context, workspace_id=workspace_id, object_type=object_type,
            object_id=object_id, product_id=product_id, project_id=project_id, sprint_id=sprint_id)
        if not isinstance(owner, (EpicPriorityPlacementServerRecord, TaskDeliveryExecutionServerRecord)):
            raise HTTPException(404, "Discussion owner not found")
        if type(owner.revision) is not int or not 0 <= owner.revision <= (1 << 53) - 1:
            raise HTTPException(503, "Discussion owner revision unavailable")
        scope = (SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id) if product_id is not None
                 else SecurityResourceScopeServerValue(workspace_id, "project", cast(str, project_id)))
        for field in (None, "id", "authorId", "body", "flag", "recordedAtUtc"):
            self._require_decision(self._decision(session, context, scope, "discussion_read", object_type, object_id, field=field))

        def author_disclosure(author_id: str) -> AccessDecisionServerCategory:
            workspace = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            try:
                values = [self._decision(session, context, workspace, "workspace_account_read", "account", author_id,
                                         field=field).decision for field in (None, "id", "name")]
            except HTTPException:
                return AccessDecisionServerCategory.UNAVAILABLE
            if AccessDecisionServerCategory.DENIED in values:
                return AccessDecisionServerCategory.DENIED
            if AccessDecisionServerCategory.UNAVAILABLE in values:
                return AccessDecisionServerCategory.UNAVAILABLE
            return AccessDecisionServerCategory.ALLOWED

        selection = DiscussionReadScope(actor_id=context.account_id, workspace_id=workspace_id, owner_type=object_type,
            owner_id=object_id, product_id=product_id, project_id=project_id, sprint_id=sprint_id,
            author_disclosure=author_disclosure)
        try:
            rows = WorkMessagesAndActivityDataAccessManager().readDiscussion(session, selection)
        except LookupError as exc:
            raise HTTPException(404, "Discussion owner changed") from exc
        except ValueError as exc:
            raise HTTPException(503, "Discussion records unavailable") from exc
        return owner, rows

    def readSecurityReviewFactsInSession(
        self, session: Session, context: AdmittedRequestContext, review: ReviewedSecurityChangeServerRecord,
    ) -> tuple[list[WorkspaceRoleCapabilityServerRecord], list[ScopedRoleBindingServerRecord],
               list[SecurityGroupRoleMembershipServerRecord], list[ScopedSecurityPolicyServerRecord],
               list[AccountIdentityServerRecord], list[WorkspaceMembershipServerRecord]]:
        self._workspace(context, review.workspace_id)
        if review.actor_id != context.account_id:
            raise HTTPException(403, "Security review scope denied")
        decision = self._authorization.evaluateSecurityChange(context, review.intent, session=session)
        try:
            target = self._authorization.securityChangeIdentity(review.workspace_id, review.intent)
        except (TypeError, ValueError) as exc:
            raise HTTPException(503, "Security review authority unavailable") from exc
        if (decision.principal_id != context.account_id or decision.workspace_id != review.workspace_id
                or decision.resource_kind != "security_change" or decision.resource_id != target
                or decision.action != f"security_{review.intent.get('kind')}_manage"
                or decision.field is not None or decision.relationship is not None or decision.restrictions):
            raise HTTPException(503, "Security review authority unavailable")
        self._require_decision(decision)
        roles, bindings, groups, policies = self._security.readWorkspaceSecurityFacts(session, workspace_id=review.workspace_id)
        accounts, memberships = self._identity.facts(session, workspace_id=review.workspace_id, account_id=None)
        if {account.id for account in accounts} != {member.account_id for member in memberships}:
            raise HTTPException(503, "Security membership facts unavailable")
        return roles, bindings, groups, policies, accounts, memberships

    def readSecurityReviewInSession(
        self, session: Session, context: AdmittedRequestContext, *, workspace_id: str, review_id: str,
    ) -> ReviewedSecurityChangeServerRecord | None:
        self._workspace(context, workspace_id)
        state = self._authorization._current_workspace_session(session, context, workspace_id)
        if state == AccessDecisionServerCategory.DENIED:
            raise HTTPException(403, "Workspace session denied")
        if state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(503, "Workspace session unavailable")
        review = self._security.readReview(session, workspace_id=workspace_id, review_id=review_id)
        return review if review is not None and review.actor_id == context.account_id else None

    def _owner_choice_facts(
        self, session: Session, context: AdmittedRequestContext, product_id: str,
    ) -> tuple[list[_OwnerCandidateFact], _OwnerCandidateDecisions]:
        workspace_id = context.workspace_id
        if workspace_id is None:
            raise HTTPException(403, "Workspace context required")
        session_decision = self._authorization._current_workspace_session(session, context, workspace_id)
        if session_decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(403, "Workspace session denied")
        if session_decision != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(503, "Workspace session unavailable")
        scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
        product = self._products.readProduct(session, workspace_id=workspace_id, product_id=product_id)
        if product is None:
            raise HTTPException(404, "Product not found")
        product_read = self._decision(session, context, scope, "administration_product_read", "product", product_id, field="id")
        candidate_read = self._decision(session, context, scope, "product_owner_candidate_read", "product", product_id)
        self._require_decision(product_read)
        self._require_decision(candidate_read)
        candidates = self._identity.readAccountChoices(session, workspace_id=workspace_id,
            resource_kind="product", resource_id=product_id, project_id=None, sprint_id=None)
        facts: list[_OwnerCandidateFact] = []
        for account, membership in candidates:
            eligibility = self._authorization.productOwnerEligibility(
                session, workspace_id=workspace_id, product_id=product_id, account_id=account.id)
            if eligibility == AccessDecisionServerCategory.UNAVAILABLE:
                raise HTTPException(503, "Product owner eligibility unavailable")
            if eligibility != AccessDecisionServerCategory.ALLOWED or account.id in product.owner_account_ids:
                continue
            decisions = tuple(self._decision(session, context, scope, "workspace_account_read", "account", account.id,
                                             field=field) for field in ("id", "name", "revision"))
            if any(item.decision == AccessDecisionServerCategory.UNAVAILABLE for item in decisions):
                raise HTTPException(503, "Account disclosure unavailable")
            if any(item.decision != AccessDecisionServerCategory.ALLOWED for item in decisions):
                continue
            facts.append(_OwnerCandidateFact(account, membership, eligibility, decisions))
        return facts, _OwnerCandidateDecisions(product_id, product.revision, product, product_read, candidate_read)

    def projectAccountChoices(
        self, context: AdmittedRequestContext, selection: object, facts: object, decisions: object,
    ) -> Response:
        workspace_id = context.workspace_id
        if (workspace_id is None or not isinstance(selection, str) or not selection or selection != selection.strip()
                or not isinstance(facts, list) or not isinstance(decisions, _OwnerCandidateDecisions)
                or decisions.product_id != selection or decisions.product.id != selection
                or decisions.product.workspace_id != workspace_id
                or decisions.product.revision != decisions.product_revision
                or type(decisions.product_revision) is not int or decisions.product_revision < 0):
            raise HTTPException(503, "Account choice scope unavailable")
        for decision, action, decision_field in ((decisions.product_read, "administration_product_read", "id"),
                                                 (decisions.candidate_read, "product_owner_candidate_read", None)):
            if (decision.principal_id != context.account_id or decision.workspace_id != workspace_id
                    or decision.resource_kind != "product" or decision.resource_id != selection
                    or decision.action != action or decision.field != decision_field
                    or decision.relationship is not None or decision.restrictions):
                raise HTTPException(503, "Account choice decision unavailable")
            self._require_decision(decision)
        candidates: list[dict[str, JsonValue]] = []
        seen: set[str] = set()
        for fact in facts:
            if (not isinstance(fact, _OwnerCandidateFact) or fact.account.id in seen
                    or fact.membership.account_id != fact.account.id or fact.membership.workspace_id != workspace_id
                    or not fact.account.active or not fact.membership.active
                    or fact.account.id in decisions.product.owner_account_ids
                    or fact.eligibility != AccessDecisionServerCategory.ALLOWED or len(fact.disclosures) != 3):
                raise HTTPException(503, "Account choice facts unavailable")
            for expected_field, decision in zip(("id", "name", "revision"), fact.disclosures):
                if (decision.principal_id != context.account_id or decision.workspace_id != workspace_id
                        or decision.resource_kind != "account" or decision.resource_id != fact.account.id
                        or decision.action != "workspace_account_read" or decision.field != expected_field
                        or decision.relationship is not None or decision.restrictions):
                    raise HTTPException(503, "Account choice decision unavailable")
                self._require_decision(decision)
            seen.add(fact.account.id)
            candidates.append({"accountId": fact.account.id, "name": fact.account.username, "revision": fact.account.revision})
        return JSONResponse({"actorId": context.account_id, "workspaceId": workspace_id,
                             "productId": selection, "candidates": candidates})

    async def readAccountChoices(self, context: AdmittedRequestContext, productId: str) -> Response:
        if context.workspace_id is None:
            raise HTTPException(403, "Workspace context required")
        if not productId or productId != productId.strip():
            raise HTTPException(422, "Invalid Product selection")
        def read(session: Session) -> Response:
            facts, decisions = self._owner_choice_facts(session, context, productId)
            return self.projectAccountChoices(context, productId, facts, decisions)
        return await run_in_threadpool(self._persistence.runReadOnly, read)

    async def handleAccountChoices(self, request: Request) -> Response:
        context = await self._admit_request(request)
        task_keys = ("project_id", "sprint_id", "task_id")
        query = request.query_params
        if any(key in query for key in task_keys):
            if set(query.keys()) != set(task_keys) or any(
                len(query.getlist(key)) != 1
                or not query[key]
                or query[key] != query[key].strip()
                for key in task_keys
            ):
                raise HTTPException(422, "Invalid Task recipient selection")
            workspace_id = request.path_params.get("workspace_id")
            if not isinstance(workspace_id, str):
                raise HTTPException(422, "Workspace context required")
            self._workspace(context, workspace_id)
            return await self.readTaskRecipients(
                context,
                TaskRecipientSelection(
                    workspace_id=workspace_id,
                    project_id=query["project_id"],
                    sprint_id=query["sprint_id"],
                    task_id=query["task_id"],
                ),
            )
        if set(query.keys()) == {"productId"} and len(query.getlist("productId")) == 1:
            product_id = query["productId"]
            if not product_id or product_id != product_id.strip():
                raise HTTPException(422, "Invalid Product owner selection")
            self._workspace(context, _path_identifier(request, "workspace_id"))
            return await self.readAccountChoices(context, product_id)
        raise HTTPException(422, "Invalid account choice selection")

    async def readSecurityChoices(
        self,
        workspace_id: str,
        query: object | None = None,
        context: AdmittedRequestContext | None = None,
    ) -> Response:
        admitted = self._context(context)
        self._workspace(admitted, workspace_id)
        if query is None:
            params = QueryParams()
        elif isinstance(query, QueryParams):
            params = query
        else:
            raise HTTPException(422, "Invalid security catalog query")
        if any(key not in {"projectId", "scopeKind", "scopeId"} or len(params.getlist(key)) != 1 for key in params.keys()):
            raise HTTPException(422, "Invalid security catalog query")
        project_id, scope_kind, scope_id = params.get("projectId"), params.get("scopeKind"), params.get("scopeId")
        if (project_id is not None and (scope_kind is not None or scope_id is not None)) or ((scope_kind is None) != (scope_id is None)):
            raise HTTPException(422, "Invalid security catalog scope")
        if project_id is not None:
            scope_kind, scope_id = "project", project_id
        if scope_kind is None:
            scope_kind, scope_id = "workspace", workspace_id
        if (scope_kind not in ("workspace", "project", "team", "item") or not scope_id or scope_id != scope_id.strip()
                or (scope_kind == "workspace" and scope_id != workspace_id)):
            raise HTTPException(422, "Invalid security catalog scope")
        scope = SecurityResourceScopeServerValue(workspace_id, cast(Literal["workspace", "project", "team", "item"], scope_kind), scope_id)
        def read(session: Session) -> dict[str, JsonValue]:
            session_state = self._authorization._current_workspace_session(session, admitted, workspace_id)
            if session_state == AccessDecisionServerCategory.DENIED:
                raise HTTPException(403, "Workspace session denied")
            if session_state != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(503, "Workspace session unavailable")
            self._require_decision(self._decision(session, admitted, scope, "security_catalog_read",
                                                  "security_configuration", scope.resource_id))
            roles, bindings, groups, policies = self._security.readWorkspaceSecurityFacts(session, workspace_id=workspace_id)
            def access(field_name: str, target_scope: SecurityResourceScopeServerValue | None = None) -> bool:
                effective = target_scope or scope
                result = self._decision(session, admitted, effective, "security_catalog_read", "security_configuration",
                                        effective.resource_id, field=field_name)
                if result.decision == AccessDecisionServerCategory.UNAVAILABLE:
                    raise HTTPException(503, "Security catalog disclosure unavailable")
                return result.decision == AccessDecisionServerCategory.ALLOWED
            def in_scope(value: SecurityResourceScopeServerValue) -> bool:
                return scope.kind == "workspace" or value.kind == "workspace" or value == scope
            def scope_json(value: SecurityResourceScopeServerValue) -> dict[str, JsonValue]:
                return {"kind": value.kind, "resourceId": value.resource_id}
            result: dict[str, JsonValue] = {"actorId": admitted.account_id, "sessionId": admitted.session_id,
                "workspaceId": workspace_id, "scope": scope_json(scope)}
            # Capability identities are the registered action IDs. Disclosure
            # does not grant delegation; each proposed change is reauthorized.
            if access("capabilities"):
                result["capabilityChoices"] = sorted(AUTHORIZATION_ACTION_RULES)
            permitted_roles = [role for role in roles if in_scope(role.scope)]
            controls: list[JsonValue] = []
            for action in ("security_role_manage", "security_binding_manage", "security_policy_manage"):
                grant = self._decision(session, admitted, scope, action, "security_configuration", scope.resource_id)
                controls.append({"action": action, "resourceType": "scope", "resourceId": scope.resource_id,
                    "resourceRevision": None, "scope": scope_json(scope), "decision": grant.decision.value})
            if access("roles"):

                role_list: list[JsonValue] = []
                for role in permitted_roles:
                    effective_scope = role.scope if scope.kind == "workspace" else scope
                    if not access("roles", effective_scope):
                        continue
                    expose_capabilities = access("capabilities", effective_scope)
                    record: dict[str, JsonValue] = {"id": role.id, "name": role.name,
                        "businessRoleId": role.business_role_id, "scope": scope_json(role.scope), "revision": role.revision}
                    if expose_capabilities:
                        record["capabilityIds"] = list(role.capability_ids)
                    role_list.append(record)
                    grant = self._decision(session, admitted, role.scope, "security_role_manage", "security_configuration", role.scope.resource_id)
                    controls.append({"action": "security_role_manage", "resourceType": "role", "resourceId": role.id,
                        "resourceRevision": role.revision, "scope": scope_json(role.scope), "decision": grant.decision.value})
                result["roles"] = role_list
            if access("bindings"):
                disclosed: list[JsonValue] = []
                for binding in bindings:
                    if not in_scope(binding.scope):
                        continue
                    effective_scope = binding.scope if scope.kind == "workspace" else scope
                    if not access("bindings", effective_scope):
                        continue
                    if binding.principal_kind == "account":
                        principal = self._decision(session, admitted, SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id),
                            "workspace_account_read", "account", binding.principal_id, field="id")
                        if principal.decision == AccessDecisionServerCategory.UNAVAILABLE:
                            raise HTTPException(503, "Binding principal disclosure unavailable")
                        if principal.decision != AccessDecisionServerCategory.ALLOWED:
                            continue
                    binding_role = next((item for item in roles if item.id == binding.role_id), None)
                    if binding_role is None:
                        raise HTTPException(503, "Binding role unavailable")
                    disclosed.append({"roleId": binding.role_id, "principalKind": binding.principal_kind,
                        "principalId": binding.principal_id, "scope": scope_json(binding.scope)})
                    grant = self._decision(session, admitted, binding.scope, "security_binding_manage",
                                           "security_configuration", binding.scope.resource_id)
                    controls.append({"action": "security_binding_manage", "resourceType": "binding",
                        "resourceId": binding.role_id, "resourceRevision": binding_role.revision,
                        "principalKind": binding.principal_kind, "principalId": binding.principal_id,
                        "scope": scope_json(binding.scope), "decision": grant.decision.value})
                result["bindings"] = disclosed
            if access("groups"):
                result["groups"] = [{"id": group.id} for group in groups]
            if access("policies"):
                policy_list: list[JsonValue] = []
                for policy in policies:
                    if not in_scope(policy.scope):
                        continue
                    effective_scope = policy.scope if scope.kind == "workspace" else scope
                    if not access("policies", effective_scope):
                        continue
                    expose_settings = access("policySettings", effective_scope)
                    record = {"id": policy.id, "scope": scope_json(policy.scope), "revision": policy.revision}
                    if expose_settings:
                        record["settings"] = policy.settings
                    policy_list.append(record)
                    grant = self._decision(session, admitted, policy.scope, "security_policy_manage", "security_configuration", policy.scope.resource_id)
                    controls.append({"action": "security_policy_manage", "resourceType": "policy", "resourceId": policy.id,
                        "resourceRevision": policy.revision, "scope": scope_json(policy.scope), "decision": grant.decision.value})
                result["policies"] = policy_list
            accounts, _memberships = self._identity.facts(session, workspace_id=workspace_id, account_id=None)
            workspace_scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            principals: list[JsonValue] = []
            for account in accounts:
                checks = [self._decision(session, admitted, workspace_scope, "workspace_account_read", "account", account.id, field=field_name)
                          for field_name in ("id", "name", "revision")]
                if any(item.decision == AccessDecisionServerCategory.UNAVAILABLE for item in checks):
                    raise HTTPException(503, "Security principal disclosure unavailable")
                if all(item.decision == AccessDecisionServerCategory.ALLOWED for item in checks):
                    principals.append({"id": account.id, "name": account.username, "revision": account.revision})
            result["principals"], result["controls"] = principals, controls
            return result
        result = await run_in_threadpool(self._persistence.runReadOnly, read)
        return JSONResponse(result)

    def _inspection_principals_and_scopes(
        self, session: Session, context: AdmittedRequestContext, selection: _InspectionCandidateSelection,
    ) -> _InspectionCandidateFacts:
        workspace_id = context.workspace_id
        if workspace_id is None or selection.scope.workspace_id != workspace_id:
            raise HTTPException(403, "Inspection workspace denied")
        workspace = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
        accounts, memberships = self._identity.facts(session, workspace_id=workspace_id, account_id=None)
        if {account.id for account in accounts} != {member.account_id for member in memberships}:
            raise HTTPException(503, "Inspection principal facts unavailable")
        records: list[_InspectionCandidateFact] = []
        for account in accounts:
            hypothetical = dict(selection.selection)
            hypothetical["principalId"] = account.id
            candidate = self._authorization.authorizeInspectionCandidates(
                context, selection.mode, hypothetical, selection.scope, session=session)
            if candidate.decision == AccessDecisionServerCategory.UNAVAILABLE:
                raise HTTPException(503, "Inspection principal authorization unavailable")
            if candidate.decision != AccessDecisionServerCategory.ALLOWED:
                continue
            # Workspace account disclosure and Project team-member disclosure are
            # independent decisions. A Project-bound inspector may only use the
            # latter when both the inspector and candidate are eligible members.
            reads = [(workspace, "workspace_account_read")]
            if selection.scope.kind == "project":
                reads.append((selection.scope, "task_recipient_account_read"))
            chosen = None
            unavailable = False
            for read_scope, action in reads:
                disclosures = tuple(self._decision(session, context, read_scope, action, "account",
                                                   account.id, field=name) for name in ("id", "name", "revision"))
                unavailable |= any(item.decision == AccessDecisionServerCategory.UNAVAILABLE for item in disclosures)
                if all(item.decision == AccessDecisionServerCategory.ALLOWED for item in disclosures):
                    chosen = read_scope, action, disclosures
                    break
            if chosen is None:
                if unavailable:
                    raise HTTPException(503, "Inspection principal disclosure unavailable")
                continue
            read_scope, action, disclosures = chosen
            proof = self._authorization.projectControl(session, scope=read_scope, principal_id=context.account_id,
                action=action, resource_kind="account", resource_id=account.id,
                resource_revision=account.revision, field="revision")
            records.append(_InspectionCandidateFact("principal", "account", account.id, account.username,
                account.revision, "name", proof, candidate, disclosures))
        participation = self._participation.reads(session, workspace_id=workspace_id)
        if participation.unassociated_projects:
            raise HTTPException(503, "Inspection scope facts unavailable")
        scope_values = [workspace] + [SecurityResourceScopeServerValue(workspace_id, "project", project.id)
                                      for project in participation.projects] + [
            SecurityResourceScopeServerValue(workspace_id, "team", team.id) for team in participation.teams]
        hierarchy = self._products.readSearchCandidates(session, workspace_id=workspace_id)
        item_pairs = [(item.id, kind) for kind, group in (("initiative", hierarchy.initiatives), ("epic", hierarchy.epics),
                      ("story", hierarchy.stories), ("task", hierarchy.tasks)) for item in group]
        item_kinds = dict(item_pairs)
        if len(item_kinds) != len(item_pairs):
            raise HTTPException(503, "Ambiguous inspection item scopes")
        scope_values.extend(SecurityResourceScopeServerValue(workspace_id, "item", item_id) for item_id in item_kinds)
        scopes: list[_InspectionCandidateScopeFact] = []
        for value in scope_values:
            disclosure = self._decision(session, context, value, "security_candidates", "security_configuration", value.resource_id)
            requester = self._decision(session, context, value, f"security_{selection.mode}", "security_configuration", value.resource_id)
            if AccessDecisionServerCategory.UNAVAILABLE in (disclosure.decision, requester.decision):
                raise HTTPException(503, "Inspection scope disclosure unavailable")
            if disclosure.decision == requester.decision == AccessDecisionServerCategory.ALLOWED:
                if value.kind == "workspace":
                    reads = [self._decision(session, context, value, "workspace_discover", "workspace", value.resource_id)]
                elif value.kind == "project":
                    reads = [self._decision(session, context, value, action, "project", value.resource_id, field="id")
                             for action in ("administration_project_read", "project_read")]
                elif value.kind == "team":
                    reads = [self._decision(session, context, value, "team_read", "team", value.resource_id, field="id")]
                else:
                    item_kind = item_kinds[value.resource_id]
                    reads = [self._decision(session, context, value, "product_read", item_kind, value.resource_id, field="id")]
                    if item_kind in ("story", "task"):
                        relationships = self._products.readSecurityItemRelationships(
                            session, workspace_id=workspace_id, item_id=value.resource_id,
                        )
                        for project_id in sorted(relationships.project_ids):
                            project_scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
                            reads.extend(self._decision(session, context, project_scope, action, item_kind,
                                                       value.resource_id, field="id")
                                         for action in ("delivery_work_read", "proposal_work_read"))
                if all(item.decision != AccessDecisionServerCategory.ALLOWED for item in reads):
                    if any(item.decision == AccessDecisionServerCategory.UNAVAILABLE for item in reads):
                        raise HTTPException(503, "Inspection scope resource disclosure unavailable")
                    continue
                scopes.append(_InspectionCandidateScopeFact(value, disclosure, requester,
                    next(item for item in reads if item.decision == AccessDecisionServerCategory.ALLOWED)))
        selected_kind = selection.selection.get("resourceKind")
        selected_field = selection.selection.get("field")
        selected_relationship = selection.selection.get("relationship")
        actions = tuple(sorted(action for action, rule in AUTHORIZATION_ACTION_RULES.items()
            if selection.scope.kind in rule.scope_kinds
            and (selected_kind is None or selected_kind in rule.resource_kinds)
            and (selected_field is None or selected_field in rule.fields)
            and (selected_relationship is None or selected_relationship in rule.relationships)))
        return _InspectionCandidateFacts(tuple(records), actions, tuple(scopes))

    def _inspection_resource_facts(
        self, session: Session, context: AdmittedRequestContext, selection: _InspectionCandidateSelection,
    ) -> tuple[_InspectionCandidateFact, ...]:
        workspace_id = context.workspace_id
        if workspace_id is None or selection.scope.workspace_id != workspace_id:
            raise HTTPException(403, "Inspection workspace denied")
        selected_kind = selection.selection.get("resourceKind")
        selected_id = selection.selection.get("resourceId")
        selected_action = selection.selection.get("action")
        selected_field = selection.selection.get("field")
        selected_relationship = selection.selection.get("relationship")
        def compatible(kind: str) -> bool:
            return any(
                (selected_action is None or action == selected_action)
                and kind in rule.resource_kinds and selection.scope.kind in rule.scope_kinds
                and (selected_field is None or selected_field in rule.fields)
                and (selected_relationship is None or selected_relationship in rule.relationships)
                for action, rule in AUTHORIZATION_ACTION_RULES.items()
            )
        workspace = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
        participation = self._participation.reads(session, workspace_id=workspace_id)
        if participation.unassociated_projects:
            raise HTTPException(503, "Inspection resource facts unavailable")
        candidates: list[tuple[str, str, str, int, str, SecurityResourceScopeServerValue, tuple[str, ...]]] = []
        unrevisioned: list[tuple[str, str, SecurityResourceScopeServerValue, str]] = []
        if selection.scope.kind == "workspace":
            choices = self._identity.readWorkspaceDiscoveryCandidates(session, account_id=context.account_id)
            current = [item for item in choices if item[0] == workspace_id and item[3].active]
            if len(current) != 1:
                raise HTTPException(503, "Inspection workspace facts unavailable")
            candidates.append(("workspace", workspace_id, current[0][1], current[0][2], "name", workspace,
                               ("workspace_discover",)))
            unrevisioned.append(("audit", workspace_id, workspace, "audit_read"))
            unrevisioned.append(("personal_arrangement", context.account_id, workspace, "personal_arrangement_read"))
        unrevisioned.append(("security_configuration", selection.scope.resource_id, selection.scope, "security_catalog_read"))
        accounts, _memberships = self._identity.facts(session, workspace_id=workspace_id, account_id=None)
        for account in accounts:
            account_scope = selection.scope if selection.scope.kind == "project" else workspace
            account_actions = ("task_recipient_account_read",) if selection.scope.kind == "project" else ("workspace_account_read",)
            candidates.append(("account", account.id, account.username, account.revision, "name", account_scope,
                               account_actions))
        for project in participation.projects:
            candidates.append(("project", project.id, project.name, project.revision, "name",
                SecurityResourceScopeServerValue(workspace_id, "project", project.id), ("administration_project_read", "project_read")))
        for team in participation.teams:
            candidates.append(("team", team.id, team.name, team.revision, "name",
                SecurityResourceScopeServerValue(workspace_id, "team", team.id), ("team_read",)))
        hierarchy = self._products.readSearchCandidates(session, workspace_id=workspace_id)
        for product in hierarchy.products:
            candidates.append(("product", product.id, product.name, product.revision, "name", workspace,
                               ("administration_product_read", "product_read")))
            if selection.scope.kind == "workspace":
                for persona in self._products.readPersonas(session, product_id=product.id):
                    candidates.append(("persona", persona.id, persona.name, persona.revision, "name", workspace,
                                       ("persona_read",)))
        if selection.scope.kind == "workspace":
            for account in accounts:
                for account_session in self._identity.readSessions(session, account_id=account.id, workspace_id=workspace_id):
                    unrevisioned.append(("account_session", account_session.id, workspace, "session_inspect"))
        for review in self._security.readActorReviews(session, workspace_id=workspace_id, actor_id=context.account_id):
            if review.intent.get("scope") == {"kind": selection.scope.kind, "resourceId": selection.scope.resource_id}:
                unrevisioned.append(("security_review", review.id, selection.scope, "security_recovery"))
        actions: tuple[str, ...]
        for kind, objects in (("initiative", hierarchy.initiatives), ("epic", hierarchy.epics),
                              ("story", hierarchy.stories), ("task", hierarchy.tasks)):
            if selection.scope.kind in ("workspace", "item"):
                read_scope, actions = selection.scope, ("product_read",)
            elif selection.scope.kind == "project" and kind in ("story", "task"):
                read_scope, actions = selection.scope, ("delivery_work_read", "proposal_work_read")
            else:
                continue
            for item in objects:
                candidates.append((kind, item.id, item.title, item.revision, "title", read_scope, actions))
        sprint_manager = self._persistence.participants["sprint"]
        if not isinstance(sprint_manager, SprintPlanningAndDeliveryExecutionDataAccessManager):
            raise RuntimeError("Invalid Sprint persistence participant")
        if selection.scope.kind == "project":
            for sprint in sprint_manager.readSearchCandidates(session, workspace_id=workspace_id).sprints:
                if sprint.project_id == selection.scope.resource_id:
                    candidates.append(("sprint", sprint.id, sprint.name, sprint.revision, "name", selection.scope, ("sprint_read", "proposal_sprint_read")))
        if selection.scope.kind == "workspace":
            for period in self._capacity.readWorkspaceAvailabilityPeriods(session, workspace_id=workspace_id):
                candidates.append(("availability_period", period.id, period.id, period.revision, "id", workspace,
                                   ("capacity_availability_period_read",)))
        if selection.scope.kind == "team":
            for allocation in self._capacity.readTeamAllocations(session, workspace_id=workspace_id, team_id=selection.scope.resource_id):
                candidates.append(("allocation", allocation.id, allocation.id, allocation.revision, "id", selection.scope,
                                   ("capacity_allocation_detail_read",)))
        result: list[_InspectionCandidateFact] = []
        for kind, resource_id, label, revision, label_field, read_scope, actions in candidates:
            if (selected_kind is not None and selected_kind != kind) or (selected_id is not None and selected_id != resource_id):
                continue
            if not compatible(kind):
                continue
            if selection.scope.kind == "project":
                if kind == "project" and resource_id != selection.scope.resource_id:
                    continue
                if kind in ("team", "product", "persona", "workspace", "audit", "account_session", "personal_arrangement"):
                    continue
                if kind in ("initiative", "epic", "story", "task"):
                    relationships = self._products.readSecurityItemRelationships(session, workspace_id=workspace_id, item_id=resource_id)
                    if selection.scope.resource_id not in relationships.project_ids:
                        continue
            elif selection.scope.kind == "team" and not (
                    kind == "allocation" or (kind == "team" and resource_id == selection.scope.resource_id)):
                continue
            elif selection.scope.kind == "item" and (kind not in ("initiative", "epic", "story", "task")
                                                      or resource_id != selection.scope.resource_id):
                continue
            hypothetical = dict(selection.selection)
            hypothetical.update({"resourceKind": kind, "resourceId": resource_id})
            candidate = self._authorization.authorizeInspectionCandidates(context, selection.mode, hypothetical, selection.scope, session=session)
            if candidate.decision == AccessDecisionServerCategory.UNAVAILABLE:
                raise HTTPException(503, "Inspection candidate authorization unavailable")
            if candidate.decision != AccessDecisionServerCategory.ALLOWED:
                continue
            unavailable = False
            chosen: tuple[str, tuple[ScopedAccessDecisionServerValue, ...]] | None = None
            for action in actions:
                fields: tuple[str | None, ...] = ((None, None, None) if action == "workspace_discover"
                                                   else (None, None, "revision") if action in ("capacity_allocation_detail_read", "capacity_availability_period_read")
                                                   else ("id", label_field, "revision"))
                decisions = tuple(self._decision(session, context, read_scope, action, kind, resource_id, field=name)
                                  for name in fields)
                unavailable = unavailable or any(item.decision == AccessDecisionServerCategory.UNAVAILABLE for item in decisions)
                if all(item.decision == AccessDecisionServerCategory.ALLOWED for item in decisions):
                    chosen = action, decisions
                    break
            if chosen is None:
                if unavailable:
                    raise HTTPException(503, "Inspection resource disclosure unavailable")
                continue
            action, decisions = chosen
            proof = self._authorization.projectControl(session, scope=read_scope, principal_id=context.account_id,
                action=action, resource_kind=kind, resource_id=resource_id, resource_revision=revision,
                field=None if action == "workspace_discover" else "revision")
            result.append(_InspectionCandidateFact("resource", kind, resource_id, label, revision, label_field,
                                                   proof, candidate, decisions))
        for kind, resource_id, read_scope, read_action in unrevisioned:
            if (selected_kind is not None and selected_kind != kind) or (selected_id is not None and selected_id != resource_id):
                continue
            if not compatible(kind):
                continue
            hypothetical = dict(selection.selection)
            hypothetical.update({"resourceKind": kind, "resourceId": resource_id})
            candidate = self._authorization.authorizeInspectionCandidates(context, selection.mode, hypothetical, selection.scope, session=session)
            if candidate.decision == AccessDecisionServerCategory.UNAVAILABLE:
                raise HTTPException(503, "Inspection candidate authorization unavailable")
            if candidate.decision != AccessDecisionServerCategory.ALLOWED:
                continue
            disclosure = self._decision(session, context, read_scope, read_action, kind, resource_id)
            if disclosure.decision == AccessDecisionServerCategory.UNAVAILABLE:
                raise HTTPException(503, "Inspection resource disclosure unavailable")
            if disclosure.decision != AccessDecisionServerCategory.ALLOWED:
                continue
            result.append(_InspectionCandidateFact("resource", kind, resource_id, resource_id, None, "id",
                                                   None, candidate, (disclosure, disclosure)))
        return tuple(result)

    async def readInspectionCandidates(
        self,
        workspace_id: str,
        query: object | None = None,
        context: AdmittedRequestContext | None = None,
    ) -> Response:
        admitted = self._context(context)
        self._workspace(admitted, workspace_id)
        if query is None:
            params = QueryParams()
        elif isinstance(query, QueryParams):
            params = query
        else:
            raise HTTPException(422, "Invalid inspection candidate selection")
        allowed = {"mode", "scopeKind", "scopeId", "principalId", "resourceKind", "resourceId", "action", "field", "relationship", "fieldNull", "relationshipNull"}
        if any(key not in allowed or len(params.getlist(key)) != 1 or not params[key]
               or params[key] != params[key].strip() for key in params.keys()):
            raise HTTPException(422, "Invalid inspection candidate selection")
        for nullable in ("field", "relationship"):
            null_key = nullable + "Null"
            if null_key in params and (params[null_key] != "1" or nullable in params):
                raise HTTPException(422, "Invalid nullable inspection selection")
        mode = params.get("mode")
        if mode not in ("inspect", "simulate"):
            raise HTTPException(422, "Invalid inspection mode")
        raw_kind, raw_id = params.get("scopeKind"), params.get("scopeId")
        if (raw_kind is None) != (raw_id is None):
            raise HTTPException(422, "Incomplete inspection scope")
        if raw_kind is None:
            raw_kind, raw_id = "workspace", workspace_id
        if raw_kind not in ("workspace", "project", "team", "item") or raw_id is None:
            raise HTTPException(422, "Invalid inspection scope")
        try:
            scope = SecurityResourceScopeServerValue(workspace_id, cast(Literal["workspace", "project", "team", "item"], raw_kind), raw_id)
        except ValueError as exc:
            raise HTTPException(422, "Invalid inspection scope") from exc
        selected: dict[str, JsonValue] = {key: params[key] for key in
            ("principalId", "resourceKind", "resourceId", "action", "field", "relationship") if key in params}
        for nullable in ("field", "relationship"):
            if nullable + "Null" in params:
                selected[nullable] = None
        origin_selection: dict[str, JsonValue] = dict(selected)
        if "scopeKind" in params:
            origin_selection.update({"scopeKind": scope.kind, "scopeId": scope.resource_id})
        parsed_selection = _InspectionCandidateSelection(cast(Literal["inspect", "simulate"], mode), scope,
                                                         selected, origin_selection)
        return await run_in_threadpool(self._persistence.runReadOnly,
            lambda session: self._inspection_candidates_in_session(session, admitted, parsed_selection))

    def _inspection_candidates_in_session(
        self, session: Session, admitted: AdmittedRequestContext, selection: _InspectionCandidateSelection,
    ) -> Response:
        scope, mode, selected = selection.scope, selection.mode, selection.selection
        workspace_id = admitted.workspace_id
        if workspace_id is None or scope.workspace_id != workspace_id:
            raise HTTPException(403, "Inspection workspace denied")
        requester = self._decision(session, admitted, scope, f"security_{mode}", "security_configuration", scope.resource_id)
        self._require_decision(requester)
        disclosure = self._authorization.authorizeInspectionCandidates(admitted, mode, selected, scope, session=session)
        snapshot = {"mode": mode, "selection": selected, "workspaceId": workspace_id,
                    "scopeKind": scope.kind, "scopeId": scope.resource_id}
        identity = hashlib.sha256(json.dumps(snapshot, ensure_ascii=False, sort_keys=True, allow_nan=False,
                                             separators=(",", ":")).encode("utf-8")).hexdigest()
        if (disclosure.principal_id != admitted.account_id or disclosure.workspace_id != workspace_id
                or disclosure.resource_kind != "security_inspection_candidates" or disclosure.resource_id != identity
                or disclosure.action != "security_candidates" or disclosure.field is not None
                or disclosure.relationship is not None or disclosure.restrictions):
            raise HTTPException(503, "Inspection candidate authorization unavailable")
        self._require_decision(disclosure)
        facts = self._inspection_principals_and_scopes(session, admitted, selection)
        resources = self._inspection_resource_facts(session, admitted, selection)
        return self.projectInspectionCandidates(admitted, selection,
            replace(facts, records=facts.records + resources),
            _InspectionCandidateDecisions(requester, disclosure))

    def requireInspectionSelectionDisclosure(
        self, session: Session, context: AdmittedRequestContext, *, mode: Literal["inspect", "simulate"],
        scope: SecurityResourceScopeServerValue, selected: dict[str, JsonValue],
    ) -> None:
        """Recheck the exact candidate choices in the decision's read transaction."""
        origin = {**selected, "scopeKind": scope.kind, "scopeId": scope.resource_id}
        projection = self._inspection_candidates_in_session(
            session, context, _InspectionCandidateSelection(mode, scope, selected, origin))
        data = json.loads(projection.body)
        if (not any(item["id"] == selected["principalId"] for item in data["principals"])
                or not any(item["resourceKind"] == selected["resourceKind"]
                           and item["id"] == selected["resourceId"] for item in data["resources"])
                or not any(item["kind"] == scope.kind and item["resourceId"] == scope.resource_id
                           for item in data["scopes"])
                or selected["action"] not in data["actions"]):
            raise HTTPException(403, "Inspection selection disclosure denied")

    def projectInspectionCandidates(
        self,
        context: AdmittedRequestContext,
        selection: object,
        facts: object,
        decisions: object,
    ) -> Response:
        if (context.workspace_id is None or not isinstance(selection, _InspectionCandidateSelection)
                or not isinstance(facts, _InspectionCandidateFacts)
                or not isinstance(decisions, _InspectionCandidateDecisions)
                or selection.scope.workspace_id != context.workspace_id):
            raise HTTPException(503, "Inspection candidate scope unavailable")
        scope = selection.scope
        origin = selection.origin_selection
        if (set(origin) - {"scopeKind", "scopeId", "principalId", "resourceKind", "resourceId", "action", "field", "relationship"}
                or {key: value for key, value in origin.items() if key not in ("scopeKind", "scopeId")} != selection.selection
                or (("scopeKind" in origin) != ("scopeId" in origin))
                or ("scopeKind" in origin and (origin["scopeKind"] != scope.kind or origin["scopeId"] != scope.resource_id))):
            raise HTTPException(503, "Inspection candidate selection unavailable")
        requester = decisions.requester
        if (requester.principal_id != context.account_id or requester.workspace_id != context.workspace_id
                or requester.resource_kind != "security_configuration" or requester.resource_id != scope.resource_id
                or requester.action != f"security_{selection.mode}" or requester.field is not None
                or requester.relationship is not None or requester.restrictions):
            raise HTTPException(503, "Inspection authorization unavailable")
        self._require_decision(requester)
        snapshot = {"mode": selection.mode, "selection": selection.selection, "workspaceId": context.workspace_id,
                    "scopeKind": scope.kind, "scopeId": scope.resource_id}
        identity = hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False, allow_nan=False,
                                             separators=(",", ":")).encode("utf-8")).hexdigest()
        candidate_decision = decisions.candidates
        if (candidate_decision.principal_id != context.account_id or candidate_decision.workspace_id != context.workspace_id
                or candidate_decision.resource_kind != "security_inspection_candidates"
                or candidate_decision.resource_id != identity or candidate_decision.action != "security_candidates"
                or candidate_decision.field is not None or candidate_decision.relationship is not None
                or candidate_decision.restrictions):
            raise HTTPException(503, "Inspection candidate authorization unavailable")
        self._require_decision(candidate_decision)
        principals: list[JsonValue] = []
        resources: list[JsonValue] = []
        seen: set[tuple[str, str, str]] = set()
        for fact in facts.records:
            if (not fact.resource_id or fact.resource_id != fact.resource_id.strip()
                    or not fact.resource_kind or not isinstance(fact.label, str)
                    or (fact.revision is not None and (type(fact.revision) is not int or not 0 <= fact.revision <= (1 << 53) - 1))
                    or (fact.category == "principal" and fact.resource_kind != "account")
                    or len(fact.disclosures) != (3 if fact.revision is not None else 2)):
                raise HTTPException(503, "Inspection candidate facts unavailable")
            hypothetical = dict(selection.selection)
            if fact.category == "principal":
                hypothetical["principalId"] = fact.resource_id
            else:
                hypothetical["resourceKind"] = fact.resource_kind
                hypothetical["resourceId"] = fact.resource_id
            candidate_snapshot = {"mode": selection.mode, "selection": hypothetical,
                "workspaceId": context.workspace_id, "scopeKind": scope.kind, "scopeId": scope.resource_id}
            candidate_identity = hashlib.sha256(json.dumps(candidate_snapshot, sort_keys=True, ensure_ascii=False,
                allow_nan=False, separators=(",", ":")).encode("utf-8")).hexdigest()
            eligibility = fact.candidate_disclosure
            if (eligibility.principal_id != context.account_id or eligibility.workspace_id != context.workspace_id
                    or eligibility.resource_kind != "security_inspection_candidates" or eligibility.resource_id != candidate_identity
                    or eligibility.action != "security_candidates" or eligibility.field is not None
                    or eligibility.relationship is not None or eligibility.restrictions):
                raise HTTPException(503, "Inspection candidate selection unavailable")
            self._require_decision(eligibility)
            proof = fact.revision_proof
            if fact.revision is None:
                if proof is not None:
                    raise HTTPException(503, "Unexpected inspection candidate revision")
            elif (proof is None or proof.actorId != context.account_id or proof.workspaceId != context.workspace_id
                    or proof.resourceId != fact.resource_id or proof.resourceRevision != fact.revision
                    or proof.decision != "allowed" or proof.relationship is not None
                    or proof.action != fact.disclosures[2].action or proof.field != fact.disclosures[2].field):
                raise HTTPException(503, "Inspection candidate revision unavailable")
            identity_key = (fact.category, fact.resource_kind, fact.resource_id)
            if identity_key in seen:
                raise HTTPException(503, "Duplicate inspection candidate")
            seen.add(identity_key)
            for field_name, decision in zip(("id", fact.label_field, "revision"), fact.disclosures):
                rule = AUTHORIZATION_ACTION_RULES.get(decision.action)
                if (decision.action not in {"workspace_account_read", "task_recipient_account_read", "administration_product_read",
                        "administration_project_read", "project_read", "team_read", "sprint_read", "proposal_sprint_read",
                        "product_read", "persona_read", "delivery_work_read", "proposal_work_read", "workspace_discover",
                        "audit_read", "session_inspect", "personal_arrangement_read", "security_catalog_read", "security_recovery",
                        "capacity_allocation_detail_read", "capacity_availability_period_read"}
                        or decision.principal_id != context.account_id or decision.workspace_id != context.workspace_id
                        or decision.resource_kind != fact.resource_kind or decision.resource_id != fact.resource_id
                        or decision.relationship is not None or decision.restrictions or rule is None
                        or fact.resource_kind not in rule.resource_kinds
                        or (decision.field != field_name and not (decision.field is None and
                            (not rule.fields or (fact.label == fact.resource_id and fact.label_field == "id"))))):
                    raise HTTPException(503, "Inspection candidate disclosure unavailable")
                self._require_decision(decision)
            record: dict[str, JsonValue] = {"id": fact.resource_id, "name": fact.label, "revision": fact.revision}
            if fact.category == "principal":
                principals.append(record)
            else:
                record["resourceKind"] = fact.resource_kind
                resources.append(record)
        action_names: list[JsonValue] = []
        if len(set(facts.actions)) != len(facts.actions):
            raise HTTPException(503, "Duplicate inspection action")
        for action in facts.actions:
            rule = AUTHORIZATION_ACTION_RULES.get(action)
            selected_kind = selection.selection.get("resourceKind")
            if (rule is None or scope.kind not in rule.scope_kinds
                    or (selected_kind is not None and selected_kind not in rule.resource_kinds)):
                raise HTTPException(503, "Inspection action unavailable")
            action_names.append(action)
        scopes: list[JsonValue] = []
        seen_scopes: set[tuple[str, str]] = set()
        for item in facts.scopes:
            value, decision = item.scope, item.disclosure
            key = (value.kind, value.resource_id)
            if (value.workspace_id != context.workspace_id or key in seen_scopes
                    or decision.principal_id != context.account_id or decision.workspace_id != context.workspace_id
                    or decision.resource_kind != "security_configuration" or decision.resource_id != value.resource_id
                    or decision.action != "security_candidates" or decision.field is not None
                    or decision.relationship is not None or decision.restrictions):
                raise HTTPException(503, "Inspection scope disclosure unavailable")
            self._require_decision(decision)
            scope_requester = item.requester
            if (scope_requester.principal_id != context.account_id or scope_requester.workspace_id != context.workspace_id
                    or scope_requester.resource_kind != "security_configuration" or scope_requester.resource_id != value.resource_id
                    or scope_requester.action != f"security_{selection.mode}" or scope_requester.field is not None
                    or scope_requester.relationship is not None or scope_requester.restrictions):
                raise HTTPException(503, "Inspection scope authorization unavailable")
            self._require_decision(scope_requester)
            resource_read = item.resource_read
            kinds = {"workspace": {"workspace"}, "project": {"project"}, "team": {"team"},
                     "item": {"initiative", "epic", "story", "task"}}
            actions = {"workspace": {"workspace_discover"}, "project": {"project_read", "administration_project_read"},
                       "team": {"team_read"}, "item": {"product_read", "delivery_work_read", "proposal_work_read"}}
            if (resource_read.principal_id != context.account_id or resource_read.workspace_id != context.workspace_id
                    or resource_read.resource_id != value.resource_id or resource_read.resource_kind not in kinds[value.kind]
                    or resource_read.action not in actions[value.kind]
                    or resource_read.field != (None if value.kind == "workspace" else "id")
                    or resource_read.relationship is not None or resource_read.restrictions):
                raise HTTPException(503, "Inspection scope resource disclosure unavailable")
            self._require_decision(resource_read)
            seen_scopes.add(key)
            scopes.append({"kind": value.kind, "resourceId": value.resource_id})
        return JSONResponse({"actorId": context.account_id, "sessionId": context.session_id,
            "workspaceId": context.workspace_id, "mode": selection.mode,
            "scope": {"kind": scope.kind, "resourceId": scope.resource_id},
            "selection": selection.origin_selection, "principals": principals,
            "resources": resources, "actions": action_names, "scopes": scopes})

    async def readProductOwners(
        self,
        workspace_id: str,
        product_id: str,
        context: AdmittedRequestContext | None = None,
    ) -> Response:
        admitted = self._context(context)
        self._workspace(admitted, workspace_id)
        if not product_id or product_id != product_id.strip():
            raise HTTPException(422, "Invalid Product selection")
        def read(session: Session) -> dict[str, JsonValue]:
            facts, decisions = self._owner_choice_facts(session, admitted, product_id)
            scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            owner_read = self._decision(session, admitted, scope, "administration_product_read", "product",
                                        product_id, relationship="owner")
            self._require_decision(owner_read)
            owners: list[JsonValue] = []
            for owner in self._products.readOwners(session, workspace_id=workspace_id, product_id=product_id):
                for field_name in ("id", "name", "revision"):
                    self._require_decision(self._decision(session, admitted, scope, "workspace_account_read",
                                                         "account", owner.account_id, field=field_name))
                owners.append({"associationId": owner.association_id, "associationRevision": owner.association_revision,
                               "accountId": owner.account_id, "name": owner.username,
                               "accountRevision": owner.account_revision})
            projected = self.projectAccountChoices(admitted, product_id, facts, decisions)
            data: object = json.loads(projected.body)
            if not isinstance(data, dict) or not isinstance(data.get("candidates"), list):
                raise HTTPException(503, "Product owner projection unavailable")
            return {"actorId": admitted.account_id, "workspaceId": workspace_id, "productId": product_id,
                    "owners": owners, "candidates": data["candidates"]}
        result = await run_in_threadpool(self._persistence.runReadOnly, read)
        return JSONResponse(result)

    async def handleProductOwners(
        self, request: Request, workspace_id: str, product_id: str
    ) -> Response:
        context = await self._admit_request(request)
        return await self.readProductOwners(workspace_id, product_id, context)

    async def readProjectShares(
        self,
        workspace_id: str,
        team_id: str,
        query: object | None = None,
        context: AdmittedRequestContext | None = None,
    ) -> Response:
        admitted = self._context(context)
        self._workspace(admitted, workspace_id)
        if not team_id or team_id != team_id.strip():
            raise HTTPException(422, "Invalid Team selection")
        if query is None:
            params = QueryParams()
        elif isinstance(query, QueryParams):
            params = query
        else:
            raise HTTPException(422, "Invalid share query")
        if any(key not in ("projectId", "startDate", "endDate") or len(params.getlist(key)) != 1
               or not params[key] or params[key] != params[key].strip() for key in params.keys()):
            raise HTTPException(422, "Invalid share query")
        if "endDate" in params and "startDate" not in params:
            raise HTTPException(422, "Share interval start is required")
        project_id = params.get("projectId")
        try:
            start = date.fromisoformat(params["startDate"]) if "startDate" in params else date.min
            end = date.fromisoformat(params["endDate"]) if "endDate" in params else None
            if (("startDate" in params and start.isoformat() != params["startDate"])
                    or (end is not None and end.isoformat() != params["endDate"])
                    or (end is not None and end < start)):
                raise ValueError("Invalid share interval")
        except ValueError as exc:
            raise HTTPException(422, "Invalid share interval") from exc
        def read(session: Session) -> dict[str, JsonValue]:
            state = self._authorization._current_workspace_session(session, admitted, workspace_id)
            if state == AccessDecisionServerCategory.DENIED:
                raise HTTPException(403, "Workspace session denied")
            if state != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(503, "Workspace session unavailable")
            scope = SecurityResourceScopeServerValue(workspace_id, "team", team_id)
            self._require_decision(self._decision(session, admitted, scope, "team_read", "team", team_id, field="id"))
            self._require_decision(self._decision(session, admitted, scope, "capacity_share_read", "team", team_id))
            team_facts = self._participation.reads(session, workspace_id=workspace_id, team_id=team_id)
            if len(team_facts.teams) != 1:
                raise HTTPException(503, "Team facts unavailable")
            team = team_facts.teams[0]
            if type(team.revision) is not int or not 0 <= team.revision <= (1 << 53) - 1:
                raise HTTPException(503, "Team revision unavailable")
            try:
                aggregate, projects = self._capacity.readProjectShares(session, TeamShareReadScope(
                    workspace_id=workspace_id, team_id=team_id, valid_from=start, valid_to=end, project_id=project_id))
            except ValueError as exc:
                raise HTTPException(404, "Team Project association not found") from exc
            allowed_projects: set[str] = set()
            associations: list[JsonValue] = []
            selected_state = AccessDecisionServerCategory.DENIED
            for project in projects:
                project_scope = SecurityResourceScopeServerValue(workspace_id, "project", project.id)
                choices: list[AccessDecisionServerCategory] = []
                for action in ("project_read", "administration_project_read"):
                    decisions = [self._decision(session, admitted, project_scope, action, "project", project.id, field="id"),
                                 self._decision(session, admitted, project_scope, action, "project", project.id, relationship="team")]
                    choices.append(AccessDecisionServerCategory.ALLOWED if all(item.decision == AccessDecisionServerCategory.ALLOWED for item in decisions)
                                   else AccessDecisionServerCategory.UNAVAILABLE if any(item.decision == AccessDecisionServerCategory.UNAVAILABLE for item in decisions)
                                   else AccessDecisionServerCategory.DENIED)
                category = (AccessDecisionServerCategory.ALLOWED if AccessDecisionServerCategory.ALLOWED in choices
                            else AccessDecisionServerCategory.UNAVAILABLE if AccessDecisionServerCategory.UNAVAILABLE in choices
                            else AccessDecisionServerCategory.DENIED)
                if project.id == project_id:
                    selected_state = category
                if category == AccessDecisionServerCategory.ALLOWED:
                    allowed_projects.add(project.id)
                    associations.append({"teamId": team_id, "projectId": project.id})
            if project_id is not None and selected_state != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(403 if selected_state == AccessDecisionServerCategory.DENIED else 503,
                                    "Selected Project disclosure unavailable")
            fields = [self._decision(session, admitted, scope, "capacity_share_read", "team", team_id, field=name)
                      for name in ("projectId", "percentage", "validFrom", "validTo", "revision")]
            full_fields = all(value.decision == AccessDecisionServerCategory.ALLOWED for value in fields)
            shares: list[JsonValue] = []
            disclosed_rows = []
            # An authorized empty snapshot can establish initial shares even
            # though no complete effective set exists yet.
            snapshot_complete = len(allowed_projects) == len(projects) and full_fields
            complete = bool(aggregate.shares) and snapshot_complete
            for row in aggregate.shares:
                if (row.project_id not in {project.id for project in projects} or not math.isfinite(row.percentage)
                        or not 0 <= row.percentage <= 100 or type(row.revision) is not int
                        or not 0 <= row.revision <= (1 << 53) - 1 or (row.valid_to is not None and row.valid_to < row.valid_from)):
                    snapshot_complete = complete = False
                    continue
                if row.project_id not in allowed_projects or not full_fields:
                    snapshot_complete = complete = False
                    continue
                shares.append({"projectId": row.project_id, "percentage": row.percentage, "validFrom": row.valid_from.isoformat(),
                               "validTo": row.valid_to.isoformat() if row.valid_to else None, "revision": row.revision})
                disclosed_rows.append(row)
            if complete:
                first = start if "startDate" in params else min(row.valid_from for row in disclosed_rows)
                last = end if "startDate" in params else (None if any(row.valid_to is None for row in disclosed_rows)
                                                           else max(cast(date, row.valid_to) for row in disclosed_rows))
                points = {first}
                for row in disclosed_rows:
                    if row.valid_from > first and (last is None or row.valid_from <= last):
                        points.add(row.valid_from)
                    if row.valid_to is not None and row.valid_to < date.max:
                        next_day = row.valid_to + timedelta(days=1)
                        if next_day > first and (last is None or next_day <= last):
                            points.add(next_day)
                for point in sorted(points):
                    active = [row for row in disclosed_rows if row.valid_from <= point and (row.valid_to is None or row.valid_to >= point)]
                    if ({row.project_id for row in active} != {project.id for project in projects}
                            or len({row.project_id for row in active}) != len(active)
                            or sum((Decimal(str(row.percentage)) for row in active), Decimal(0)) != Decimal(100)):
                        complete = False
                        break
                if last is None and not any(row.valid_to is None for row in disclosed_rows):
                    complete = False
            result: dict[str, JsonValue] = {"actorId": admitted.account_id, "workspaceId": workspace_id, "teamId": team_id,
                "associations": associations, "shares": shares, "complete": complete,
                "snapshotComplete": snapshot_complete, "controls": []}
            if project_id is not None:
                result["projectId"] = project_id
            if "startDate" in params:
                result["interval"] = {"startDate": start.isoformat(), "endDate": end.isoformat() if end else None}
            revision_decision = self._decision(session, admitted, scope, "team_read", "team", team_id, field="revision")
            if revision_decision.decision == AccessDecisionServerCategory.ALLOWED:
                result["teamRevision"] = team.revision
                controls: list[JsonValue] = []
                for field in (None, "percentage", "validFrom", "validTo"):
                    try:
                        control = self._authorization.projectControl(session, scope=scope, principal_id=admitted.account_id,
                            action="capacity_share_update", resource_kind="team", resource_id=team_id,
                            resource_revision=team.revision, field=field)
                        controls.append(cast(JsonValue, control.model_dump(mode="json")))
                    except ValueError:
                        controls.append({"actorId": admitted.account_id, "workspaceId": workspace_id, "resourceId": team_id,
                            "action": "capacity_share_update", "field": field, "relationship": None, "decision": "unavailable",
                            "resourceRevision": None, "workflowRevision": None, "permittedWorkflowDestinations": []})
                result["controls"] = controls
            return result
        return JSONResponse(await run_in_threadpool(self._persistence.runReadOnly, read))

    async def readAvailabilityPeriods(
        self,
        workspace_id: str,
        account_id: str,
        query: object | None = None,
        context: AdmittedRequestContext | None = None,
    ) -> Response:
        admitted = self._context(context)
        self._workspace(admitted, workspace_id)
        if not account_id or account_id != account_id.strip():
            raise HTTPException(422, "Invalid member selection")
        if query is None:
            params = QueryParams()
        elif isinstance(query, QueryParams):
            params = query
        else:
            raise HTTPException(422, "Invalid availability query")
        if any(key not in ("startDate", "endDate") or len(params.getlist(key)) != 1 for key in params.keys()):
            raise HTTPException(422, "Invalid availability query")
        if params:
            interval = DateRangeQuery.from_query(params)
            start, end = interval.start_date, interval.end_date
        else:
            interval = None
            start, end = date.min, date.max
        def read(session: Session) -> dict[str, JsonValue]:
            state = self._authorization._current_workspace_session(session, admitted, workspace_id)
            if state == AccessDecisionServerCategory.DENIED:
                raise HTTPException(403, "Workspace session denied")
            if state != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(503, "Workspace session unavailable")
            scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            self._require_decision(self._decision(session, admitted, scope, "workspace_account_read", "account", account_id, field="id"))
            self._require_decision(self._decision(session, admitted, scope, "capacity_availability_read", "account", account_id))
            accounts, memberships = self._identity.facts(session, workspace_id=workspace_id, account_id=account_id)
            if len(accounts) != 1 or len(memberships) != 1:
                raise HTTPException(503, "Availability member unavailable")
            account = accounts[0]
            if type(account.revision) is not int or not 0 <= account.revision <= (1 << 53) - 1:
                raise HTTPException(503, "Availability member revision unavailable")
            rows = self._capacity.readAvailabilityPeriods(session, AvailabilityReadScope(
                workspace_id=workspace_id, account_id=account_id, start_date=start, end_date=end))
            periods: list[JsonValue] = []
            controls: list[JsonValue] = []
            complete = True
            result: dict[str, JsonValue] = {"actorId": admitted.account_id, "workspaceId": workspace_id,
                "accountId": account_id, "periods": periods, "controls": controls}
            if interval is not None:
                result["interval"] = {"startDate": start.isoformat(), "endDate": end.isoformat()}
            account_revision = self._decision(session, admitted, scope, "workspace_account_read", "account", account_id, field="revision")
            if account_revision.decision == AccessDecisionServerCategory.ALLOWED:
                result["accountRevision"] = account.revision
                for field in (None, "startDate", "endDate", "availabilityPercentage"):
                    try:
                        control = self._authorization.projectControl(session, scope=scope, principal_id=admitted.account_id,
                            action="capacity_availability_create", resource_kind="account", resource_id=account_id,
                            resource_revision=account.revision, field=field)
                        controls.append(cast(JsonValue, control.model_dump(mode="json")))
                    except ValueError:
                        controls.append({"actorId": admitted.account_id, "workspaceId": workspace_id, "resourceId": account_id,
                            "action": "capacity_availability_create", "field": field, "relationship": None,
                            "decision": "unavailable", "resourceRevision": None, "workflowRevision": None,
                            "permittedWorkflowDestinations": []})
            for period in rows:
                if (period.workspace_id != workspace_id or period.account_id != account_id or period.end_date < period.start_date
                        or not math.isfinite(period.availability_percentage) or not 0 <= period.availability_percentage <= 100
                        or type(period.revision) is not int or not 0 <= period.revision <= (1 << 53) - 1):
                    complete = False
                    continue
                base = self._decision(session, admitted, scope, "capacity_availability_period_read", "availability_period", period.id)
                identity = self._decision(session, admitted, scope, "capacity_availability_period_read", "availability_period", period.id, field="periodId")
                if base.decision != AccessDecisionServerCategory.ALLOWED or identity.decision != AccessDecisionServerCategory.ALLOWED:
                    complete = False
                    continue
                item: dict[str, JsonValue] = {"id": period.id, "accountId": account_id}
                for name, value in (("startDate", period.start_date.isoformat()), ("endDate", period.end_date.isoformat()),
                                    ("availabilityPercentage", period.availability_percentage), ("revision", period.revision)):
                    decision = self._decision(session, admitted, scope, "capacity_availability_period_read", "availability_period", period.id, field=name)
                    if decision.decision == AccessDecisionServerCategory.ALLOWED:
                        item[name] = value
                    else:
                        complete = False
                periods.append(item)
                if "revision" not in item:
                    continue
                for action, fields in (("capacity_availability_update", (None, "startDate", "endDate", "availabilityPercentage")),
                                       ("capacity_availability_delete", (None,))):
                    for field in fields:
                        try:
                            control = self._authorization.projectControl(session, scope=scope, principal_id=admitted.account_id,
                                action=action, resource_kind="availability_period", resource_id=period.id,
                                resource_revision=period.revision, field=field)
                            controls.append(cast(JsonValue, control.model_dump(mode="json")))
                        except ValueError:
                            controls.append({"actorId": admitted.account_id, "workspaceId": workspace_id, "resourceId": period.id,
                                "action": action, "field": field, "relationship": None, "decision": "unavailable",
                                "resourceRevision": None, "workflowRevision": None, "permittedWorkflowDestinations": []})
            result["complete"] = complete
            return result
        return JSONResponse(await run_in_threadpool(self._persistence.runReadOnly, read))

    async def readHandoffProjects(
        self,
        request: Request,
    ) -> Response:
        context = await self._admit_request(request)
        selection = _handoff_selection(request)
        self._workspace(context, selection.workspace_id)

        def read(session: Session) -> HandoffProjectChoicesTransportResponse:
            workspace = selection.workspace_id
            state = self._authorization._current_workspace_session(session, context, workspace)
            if state == AccessDecisionServerCategory.DENIED:
                raise HTTPException(403, "Workspace session denied")
            if state != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(503, "Workspace session unavailable")
            scope = SecurityResourceScopeServerValue(workspace, "workspace", workspace)
            for action, kind, target, field_name in (
                ("product_read", "product", selection.product_id, None),
                ("product_read", selection.source_type, selection.source_id, None),
                ("product_read", selection.source_type, selection.source_id, "id"),
                ("product_handoff", selection.source_type, selection.source_id, None),
            ):
                self._require_decision(self._decision(session, context, scope, action, kind, target, field=field_name))
            source = self._products.readObject(session, workspace_id=workspace,
                object_type=selection.source_type, object_id=selection.source_id,
                product_id=selection.product_id, project_id=None, sprint_id=None)
            if source is None:
                raise HTTPException(404, "Handoff source not found in Product")
            source_eligible = True
            if isinstance(source, (EpicPriorityPlacementServerRecord, StoryPlanningIntentServerRecord)):
                self._require_decision(self._decision(session, context, scope, "product_read",
                    selection.source_type, selection.source_id, field="horizon"))
                source_eligible = source.horizon == ProductHorizonServerCategory.NOW
            try:
                projects = self._participation.readHandoffProjects(session, workspace_id=workspace,
                    product_id=selection.product_id, source_type=selection.source_type, source_id=selection.source_id)
            except LookupError as exc:
                raise HTTPException(404, "Handoff source not found in Product") from exc
            participation = self._participation.reads(session, workspace_id=workspace)
            complete = not any(p.product_id == selection.product_id for p in participation.unassociated_projects)
            choices: list[_HandoffProjectChoice] = []
            for project in projects:
                project_scope = SecurityResourceScopeServerValue(workspace, "project", project.id)
                if (project.workspace_id != workspace or project.product_id != selection.product_id
                        or type(project.revision) is not int or not 0 <= project.revision <= (1 << 53) - 1):
                    complete = False
                    continue
                disclosure = [self._decision(session, context, project_scope, "proposal_project_read", "project", project.id, field=field_name)
                              for field_name in (None, "id", "revision")]
                if any(value.decision != AccessDecisionServerCategory.ALLOWED for value in disclosure):
                    complete = False
                    continue
                team = [value for value in participation.teams if value.id == project.team_id and value.workspace_id == workspace]
                if len(team) != 1:
                    complete = False
                    continue
                choice: _HandoffProjectChoice = {"projectId": project.id, "revision": project.revision,
                                                   "eligible": source_eligible}
                if self._decision(session, context, project_scope, "proposal_project_read", "project", project.id,
                                  field="name").decision == AccessDecisionServerCategory.ALLOWED:
                    choice["name"] = project.name
                choices.append(choice)
            return {"actorId": context.account_id, "workspaceId": workspace, "productId": selection.product_id,
                    "sourceType": selection.source_type, "sourceId": selection.source_id,
                    "projects": choices, "complete": complete}

        return JSONResponse(await run_in_threadpool(self._persistence.runReadOnly, read))

    def buildPlanningProjection(
        self,
        context: AdmittedRequestContext,
        selection: PlanningSelection,
        facts: PlanningCardFacts,
        decisions: PlanningScopeDecisions,
    ) -> dict[str, JsonValue]:
        if (context.workspace_id != selection.workspace_id or facts.selection != selection or decisions.selection != selection
                or facts.actor_id != context.account_id or decisions.actor_id != context.account_id
                or facts.session_id != context.session_id or decisions.session_id != context.session_id):
            raise HTTPException(503, "Planning projection scope mismatch")
        entries: list[JsonValue] = []
        for card in facts.cards:
            record = card.record
            kind = "initiative" if isinstance(record, InitiativePlanningLaneServerRecord) else "epic" if isinstance(record, EpicPriorityPlacementServerRecord) else "story"
            if type(record.revision) is not int or not 0 <= record.revision <= (1 << 53) - 1:
                raise HTTPException(503, "Planning record revision unavailable")
            item: dict[str, JsonValue] = {"objectType": kind, "id": record.id, "revision": record.revision,
                                          "controls": list(card.controls)}
            if card.disclose_product:
                item["productId"] = record.product_id
            values: dict[str, JsonValue] = {"title": record.title, "description": record.description, "rank": record.rank}
            if isinstance(record, InitiativePlanningLaneServerRecord):
                values["notes"] = record.notes
            if isinstance(record, (EpicPriorityPlacementServerRecord, StoryPlanningIntentServerRecord)):
                values.update({"parentId": record.initiative_id if isinstance(record, EpicPriorityPlacementServerRecord) else record.epic_id,
                               "workKey": record.work_key, "defaultProjectId": record.default_project_id,
                               "horizon": record.horizon.value})
            if isinstance(record, EpicPriorityPlacementServerRecord):
                values["businessValue"] = record.business_value
            if isinstance(record, StoryPlanningIntentServerRecord):
                values.update({"narrative": record.narrative, "acceptanceCriteria": record.acceptance_criteria,
                               "personaId": record.persona_id, "productComplete": record.product_complete,
                               "provisionalStoryPoints": record.provisional_points})
            for name, value in values.items():
                if name in card.fields:
                    item[name] = value
            if card.derived_points is not None:
                item["derivedTaskPoints"] = card.derived_points
            if card.disclose_proposal:
                item["proposal"] = card.proposal
            entry: dict[str, JsonValue] = {"item": item}
            if kind in ("epic", "story"):
                entry["proposalSources"] = list(card.proposal_sources)
            if "rank" in card.fields:
                entry["rank"] = record.rank
            if card.disclose_proposal:
                entry["proposal"] = card.proposal
            entries.append(entry)
        return {"actorId": context.account_id, "workspaceId": selection.workspace_id,
                "selection": {"projectId": selection.project_id, "initiativeId": selection.initiative_id,
                              "epicId": selection.epic_id, "filters": selection.filters, "search": selection.search,
                              "collection": selection.collection, "pageSize": selection.page_size},
                "entries": entries, "complete": facts.complete, "continuation": facts.continuation}

    async def readInspectionDetail(
        self,
        request: Request,
        workspace_id: str,
        object_type: str,
        object_id: str,
        query: QueryParams | None = None,
        context: AdmittedRequestContext | None = None,
    ) -> Response:
        admitted = await self._admit_request(request, context)
        self._workspace(admitted, workspace_id)
        if any(_path_identifier(request, key) != value for key, value in (
            ("workspace_id", workspace_id), ("object_type", object_type), ("object_id", object_id)
        )) or (query is not None and query != request.query_params):
            raise HTTPException(422, "Inspection scope does not match request")
        selection = _inspection_selection(admitted, workspace_id, object_type, object_id, request.query_params)
        route = request.scope.get("route")
        if not isinstance(route, APIRoute):
            raise HTTPException(404, "Unknown inspection route")
        root = "/api/workspaces/{workspace_id}/work/{object_type}/{object_id}"
        if route.path == root + "/activity":
            return await self.readActivity(admitted, selection)
        if route.path == root + "/attachments":
            return await self.readAttachmentMetadata(admitted, selection)
        raise HTTPException(404, "Unknown inspection route")

    async def readAttachmentMetadata(
        self, context: AdmittedRequestContext, selection: InspectionDetailSelection
    ) -> Response:
        try:
            if _INSPECTION_SELECTION.validate_python(selection, strict=True) != selection:
                raise ValueError("Invalid selection")
        except (ValidationError, ValueError) as exc:
            raise HTTPException(422, "Invalid inspection selection") from exc
        workspace = selection["workspaceId"]
        self._workspace(context, workspace)
        if selection["actorId"] != context.account_id:
            raise HTTPException(403, "Inspection actor does not match")

        def read(session: Session) -> AttachmentMetadataTransportResponse:
            state = self._authorization._current_workspace_session(session, context, workspace)
            if state == AccessDecisionServerCategory.DENIED:
                raise HTTPException(403, "Workspace session denied")
            if state != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(503, "Workspace session unavailable")
            kind, object_id = selection["objectType"], selection["objectId"]
            if selection["context"] == "product":
                product_id, project_id, sprint_id = selection["productId"], None, None
                scope = SecurityResourceScopeServerValue(workspace, "workspace", workspace)
                object_action, attachment_action = "product_read", "attachment_product_read"
            else:
                product_id, project_id, sprint_id = None, selection["projectId"], selection["sprintId"]
                scope = SecurityResourceScopeServerValue(workspace, "project", project_id)
                object_action, attachment_action = "delivery_work_read", "attachment_delivery_read"
            for action, field_name in ((object_action, None), (object_action, "id"), (attachment_action, None)):
                self._require_decision(self._decision(session, context, scope, action, kind, object_id, field=field_name))
            item = self._products.readInspectionObject(session, workspace_id=workspace, object_type=kind,
                object_id=object_id, product_id=product_id, project_id=project_id, sprint_id=sprint_id)
            if item is None:
                raise HTTPException(404, "Inspection object does not match its context")
            if self._attachment_metadata is None:
                raise HTTPException(503, "Attachment metadata source unavailable")
            try:
                raw = self._attachment_metadata.read(session, context=context, selection=selection)
                result = _ATTACHMENT_RESPONSE.validate_python(raw, strict=True)
                if result["selection"] != selection:
                    raise ValueError("Attachment metadata scope mismatch")
                if result["outcome"] == "allowed":
                    ids = [entry["id"] for entry in result["attachments"]]
                    if any(not value or value != value.strip() for value in ids) or len(ids) != len(set(ids)):
                        raise ValueError("Invalid attachment identities")
                    json.dumps(result, allow_nan=False)
            except HTTPException:
                raise
            except Exception as exc:
                raise HTTPException(503, "Attachment metadata source unavailable") from exc
            return cast(AttachmentMetadataTransportResponse, result)

        return JSONResponse(await run_in_threadpool(self._persistence.runReadOnly, read))

    async def readAllocationDetailOrChoices(
        self, context: AdmittedRequestContext, selection: AllocationReadSelection
    ) -> Response:
        self._workspace(context, selection.workspace_id)
        if isinstance(selection, AllocationDetailSelection):
            return await self.readAllocation(
                selection.workspace_id, selection.team_id, selection.allocation_id,
                selection.interval, context,
            )
        if isinstance(selection, AllocationChoicesSelection):
            return await self._readAllocationChoices(context, selection)
        raise HTTPException(422, "Invalid allocation selection")

    async def readTaskRecipients(
        self, context: AdmittedRequestContext, selection: TaskRecipientSelection
    ) -> Response:
        result = await run_in_threadpool(self._persistence.runReadOnly,
            lambda session: self.readTaskRecipientsInTransaction(session, context, selection))
        return JSONResponse(result)

    def readTaskRecipientsInTransaction(
        self, session: Session, context: AdmittedRequestContext, selection: TaskRecipientSelection,
        *, required_action: Literal["handoff", "managed_owner"] | None = None,
        selected_recipient_id: str | None = None,
    ) -> TaskRecipientChoicesTransportResponse:
        """Recheck exact Task and recipient authority in the caller's transaction."""
        if selected_recipient_id is not None and (required_action is None or not selected_recipient_id
                                                   or selected_recipient_id != selected_recipient_id.strip()):
            raise HTTPException(422, "Invalid selected recipient")
        workspace, project_id = selection.workspace_id, selection.project_id
        self._workspace(context, workspace)
        state = self._authorization._current_workspace_session(session, context, workspace)
        if state == AccessDecisionServerCategory.DENIED:
            raise HTTPException(403, "Workspace session denied")
        if state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(503, "Workspace session unavailable")
        scope = SecurityResourceScopeServerValue(workspace, "project", project_id)
        if selected_recipient_id is None:
            for action, kind, target, field_name in (
                ("project_read", "project", project_id, None),
                ("sprint_read", "sprint", selection.sprint_id, None),
                ("sprint_read", "sprint", selection.sprint_id, "id"),
                ("delivery_work_read", "task", selection.task_id, None),
                ("delivery_work_read", "task", selection.task_id, "id"),
                ("delivery_work_read", "task", selection.task_id, "revision"),
                ("task_recipients_read", "task", selection.task_id, None),
            ):
                self._require_decision(self._decision(session, context, scope, action, kind, target, field=field_name))
        task = self._products.readInspectionObject(session, workspace_id=workspace, object_type="task",
            object_id=selection.task_id, product_id=None, project_id=project_id, sprint_id=selection.sprint_id)
        if not isinstance(task, TaskDeliveryExecutionServerRecord):
            raise HTTPException(404, "Task is not admitted in the selected Sprint")
        if type(task.revision) is not int or not 0 <= task.revision <= (1 << 53) - 1:
            raise HTTPException(503, "Task revision unavailable")
        participation = self._participation.reads(session, workspace_id=workspace, project_id=project_id)
        if len(participation.projects) != 1 or participation.unassociated_projects or len(participation.teams) != 1:
            raise HTTPException(503, "Project Team association unavailable")
        project, team = participation.projects[0], participation.teams[0]
        if project.id != project_id or project.team_id != team.id or team.workspace_id != workspace:
            raise HTTPException(503, "Project Team association is inconsistent")
        sprint_manager = self._persistence.participants["sprint"]
        if not isinstance(sprint_manager, SprintPlanningAndDeliveryExecutionDataAccessManager):
            raise RuntimeError("Invalid Sprint persistence participant")
        try:
            sprint = sprint_manager.readCapacitySprint(session, workspace_id=workspace, project_id=project_id,
                                                        sprint_id=selection.sprint_id)
        except NoResultFound as exc:
            raise HTTPException(404, "Sprint not found") from exc
        if sprint.team_id != team.id or sprint.workspace_id != workspace or sprint.project_id != project_id:
            raise HTTPException(503, "Sprint Team association is inconsistent")
        if sprint.lifecycle.state not in (SprintLifecycleServerCategory.DRAFT, SprintLifecycleServerCategory.PLANNED,
                                          SprintLifecycleServerCategory.ACTIVE):
            raise HTTPException(409, "Sprint is not open for ownership changes")
        actions: tuple[Literal["handoff", "managed_owner"], ...] = (
            (required_action,) if required_action is not None else ("handoff", "managed_owner")
        )
        action_states = {action: self._decision(session, context, scope, action, "task", task.id).decision
                         for action in actions}
        allowed = {action for action, decision in action_states.items() if decision == AccessDecisionServerCategory.ALLOWED}
        if not allowed:
            if AccessDecisionServerCategory.UNAVAILABLE in action_states.values():
                raise HTTPException(503, "Task ownership decision unavailable")
            raise HTTPException(403, "Task ownership action denied")

        route_allowed = (selected_recipient_id is None and "handoff" in allowed and self._decision(session, context, scope, "task_route_to_manager",
            "task", task.id).decision == AccessDecisionServerCategory.ALLOWED)
        rows = self._identity.readAccountChoices(session, workspace_id=workspace, resource_kind="task",
            resource_id=task.id, project_id=project_id, sprint_id=selection.sprint_id)
        recipients: list[_TaskRecipientChoice] = []
        managers: list[JsonValue] = []
        seen: set[str] = set()

        def candidate_decision(account_id: str, action: str) -> AccessDecisionServerCategory:
            value = self._authorization.evaluate(scope, action, session=session, principal_id=account_id,
                resource_kind="task", resource_id=task.id)
            if (value.principal_id != account_id or value.workspace_id != workspace or value.action != action
                    or value.resource_kind != "task" or value.resource_id != task.id or value.field is not None
                    or value.relationship is not None or value.restrictions):
                return AccessDecisionServerCategory.UNAVAILABLE
            return value.decision

        for account, membership in rows:
            if (account.id in seen or account.id != membership.account_id or membership.workspace_id != workspace):
                raise HTTPException(503, "Recipient identity facts are inconsistent")
            seen.add(account.id)
            if selected_recipient_id is not None and account.id != selected_recipient_id:
                continue
            if not account.active or not membership.active or account.id not in team.member_account_ids:
                continue
            candidate_actions = [("handoff", "task_receive_handoff"), ("managed_owner", "task_receive_managed_owner")]
            eligibility = [candidate_decision(account.id, name) for actor_action, name in candidate_actions if actor_action in allowed]
            if AccessDecisionServerCategory.ALLOWED not in eligibility:
                if AccessDecisionServerCategory.UNAVAILABLE in eligibility:
                    raise HTTPException(503, "Recipient eligibility unavailable")
                continue
            if selected_recipient_id is None:
                disclosure = [self._decision(session, context, scope, "task_recipient_account_read", "account", account.id,
                                             field=field_name).decision for field_name in (None, "id", "revision")]
                if AccessDecisionServerCategory.UNAVAILABLE in disclosure:
                    raise HTTPException(503, "Recipient disclosure unavailable")
                if any(value != AccessDecisionServerCategory.ALLOWED for value in disclosure):
                    continue
            if type(account.revision) is not int or not 0 <= account.revision <= (1 << 53) - 1:
                raise HTTPException(503, "Recipient revision unavailable")
            label = None
            if selected_recipient_id is None:
                label_decision = self._decision(session, context, scope, "task_recipient_account_read", "account", account.id, field="name")
                if label_decision.decision == AccessDecisionServerCategory.ALLOWED:
                    label = account.username
            choice: _TaskRecipientChoice = {"accountId": account.id, "label": label, "accountRevision": account.revision}
            recipients.append(choice)
            if route_allowed and candidate_decision(account.id, "task_receive_manager_route") == AccessDecisionServerCategory.ALLOWED:
                managers.append(cast(JsonValue, dict(choice)))
        result: TaskRecipientChoicesTransportResponse = {"actorId": context.account_id, "workspaceId": workspace,
            "projectId": project_id, "sprintId": selection.sprint_id, "taskId": task.id,
            "taskRevision": task.revision, "recipients": recipients}
        if managers:
            result["managerRouting"] = {"recipients": managers}
        return result

    async def readEligibleTaskRecipients(
        self, context: AdmittedRequestContext, selection: TaskRecipientSelection
    ) -> Response:
        return await self.readTaskRecipients(context, selection)

    @staticmethod
    def _account_decision(
        decision: ScopedAccessDecisionServerValue, context: AdmittedRequestContext,
        workspace_id: str | None, action: str, resource_kind: str, resource_id: str,
    ) -> AccessDecisionServerCategory:
        if (
            context.workspace_id != workspace_id
            or decision.principal_id != context.account_id
            or decision.workspace_id != workspace_id
            or decision.action != action
            or decision.resource_kind != resource_kind
            or decision.resource_id != resource_id
            or decision.field is not None
            or decision.relationship is not None
            or decision.restrictions
        ):
            return AccessDecisionServerCategory.UNAVAILABLE
        return decision.decision

    @staticmethod
    def _require_account_read(decision: AccessDecisionServerCategory) -> None:
        if decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(403, "Account disclosure denied")
        if decision != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(503, "Account disclosure unavailable")

    async def readOwnProfile(self, context: AdmittedRequestContext) -> Response:
        def read(session: Session) -> dict[str, object]:
            account_id = context.account_id
            profile = self._account_decision(
                self._authorization.authorizeOwnProfile(session, context), context,
                None, "own_profile_read", "account", account_id,
            )
            self._require_account_read(profile)
            account = self._identity.readAccount(session, account_id=account_id)
            if account is None or not account.active:
                raise HTTPException(503, "Account disclosure unavailable")
            username = self._account_decision(
                self._authorization.authorizeOwnUsernameChange(session, context), context,
                None, "own_username_change", "account", account_id,
            )
            password = self._account_decision(
                self._authorization.authorizeOwnPasswordChange(session, context), context,
                None, "own_password_change", "account", account_id,
            )
            return {
                "accountId": account.id, "username": account.username,
                "email": account.email, "revision": account.revision,
                "controls": {"username": username.value, "passwordChange": password.value},
            }

        result = await run_in_threadpool(self._persistence.runReadOnly, read)
        return JSONResponse(content=result)

    async def readSessions(
        self,
        context: AdmittedRequestContext,
        account_id: str,
        workspace_id: str | None,
    ) -> Response:
        def read(session: Session) -> list[dict[str, object]]:
            inspection = self._account_decision(
                self._authorization.authorizeSessionInspection(
                    session, context, workspace_id, account_id
                ), context, workspace_id, "session_inspect", "account", account_id,
            )
            self._require_account_read(inspection)
            records = self._identity.readSessions(
                session, account_id=account_id, workspace_id=workspace_id
            )
            rows: list[dict[str, object]] = []
            for record in records:
                revocation = self._account_decision(
                    self._authorization.authorizeSessionRevocation(
                        session, context, workspace_id, account_id, record.id
                    ), context, workspace_id, "session_revoke", "account_session", record.id,
                )
                rows.append({
                    "sessionId": record.id, "revoked": record.revoked,
                    "expiresAtUtc": record.expires_at_utc.isoformat(),
                    "revocationDecision": revocation.value,
                })
            return rows

        result = await run_in_threadpool(self._persistence.runReadOnly, read)
        return JSONResponse(content=result)

    def readWorkspaceDiscoveryInSession(
        self, session: Session, context: AdmittedRequestContext,
        workspace_id: str | None, project_id: str | None,
    ) -> dict[str, JsonValue]:
        base: dict[str, JsonValue] = {"actorId": context.account_id, "sessionId": context.session_id,
            "requestedWorkspaceId": workspace_id, "requestedProjectId": project_id}
        def stopped(reason: str) -> dict[str, JsonValue]:
            return {**base, "outcome": reason}
        identity = self._persistence.participants["identity"]
        participation = self._persistence.participants["participation"]
        product = self._persistence.participants["product"]
        if (not isinstance(identity, IdentityAndWorkspaceMembershipDataAccessManager)
                or not isinstance(participation, ProjectAndTeamParticipationDataAccessManager)
                or not isinstance(product, ProductHierarchyAndOwnershipDataAccessManager)):
            raise RuntimeError("Invalid discovery persistence participants")
        own = self._authorization.authorizeOwnProfile(session, replace(context, workspace_id=None))
        if (own.principal_id != context.account_id or own.workspace_id is not None
                or own.resource_kind != "account" or own.resource_id != context.account_id
                or own.action != "own_profile_read" or own.field is not None
                or own.relationship is not None or own.restrictions):
            return stopped("unavailable")
        if own.decision != AccessDecisionServerCategory.ALLOWED:
            return stopped(own.decision.value)

        def decision(scope: SecurityResourceScopeServerValue, action: str, kind: str, target: str,
                     *, field: str | None = None, relationship: str | None = None) -> AccessDecisionServerCategory:
            value = self._authorization.evaluate(scope, action, session=session, principal_id=context.account_id,
                resource_kind=kind, resource_id=target, field=field, relationship=relationship)
            if (value.principal_id != context.account_id or value.workspace_id != scope.workspace_id
                    or value.resource_kind != kind or value.resource_id != target or value.action != action
                    or value.field != field or value.relationship != relationship or value.restrictions):
                return AccessDecisionServerCategory.UNAVAILABLE
            return value.decision

        candidates = identity.readWorkspaceDiscoveryCandidates(session, account_id=context.account_id)
        workspaces: list[JsonValue] = []
        selected_state: AccessDecisionServerCategory = AccessDecisionServerCategory.DENIED
        for candidate_id, name, revision, membership in candidates:
            if not membership.active:
                continue
            candidate_scope = SecurityResourceScopeServerValue(candidate_id, "workspace", candidate_id)
            result = decision(candidate_scope, "workspace_discover", "workspace", candidate_id)
            if candidate_id == workspace_id:
                selected_state = result
            if result == AccessDecisionServerCategory.UNAVAILABLE:
                return stopped("unavailable")
            if result == AccessDecisionServerCategory.ALLOWED:
                workspaces.append({"id": candidate_id, "name": name, "revision": revision})
        if workspace_id is not None and selected_state != AccessDecisionServerCategory.ALLOWED:
            return stopped(selected_state.value)
        if workspace_id is None:
            return {**base, "outcome": "allowed", "workspaces": workspaces, "projects": [], "productDirectory": None, "perspectives": []}

        facts = participation.reads(session, workspace_id=workspace_id)
        if facts.unassociated_projects:
            return stopped("unavailable")
        teams = {team.id: team for team in facts.teams}
        projects: list[JsonValue] = []
        project_states: dict[str, AccessDecisionServerCategory] = {}
        for project in facts.projects:
            project_scope = SecurityResourceScopeServerValue(workspace_id, "project", project.id)
            checks = [decision(project_scope, "project_read", "project", project.id)]
            checks.extend(decision(project_scope, "project_read", "project", project.id, field=field)
                          for field in ("id", "name", "revision"))
            state = (AccessDecisionServerCategory.UNAVAILABLE if AccessDecisionServerCategory.UNAVAILABLE in checks
                     else AccessDecisionServerCategory.DENIED if AccessDecisionServerCategory.DENIED in checks
                     else AccessDecisionServerCategory.ALLOWED)
            project_states[project.id] = state
            if state == AccessDecisionServerCategory.UNAVAILABLE:
                return stopped("unavailable")
            if state != AccessDecisionServerCategory.ALLOWED:
                continue
            team = teams.get(project.team_id)
            if team is None:
                return stopped("unavailable")
            associated: JsonValue = None
            relation = decision(project_scope, "project_read", "project", project.id, relationship="team")
            team_scope = SecurityResourceScopeServerValue(workspace_id, "team", team.id)
            team_checks = [decision(team_scope, "team_read", "team", team.id)]
            team_checks.extend(decision(team_scope, "team_read", "team", team.id, field=field)
                               for field in ("id", "name", "revision"))
            if relation == AccessDecisionServerCategory.ALLOWED and all(
                    item == AccessDecisionServerCategory.ALLOWED for item in team_checks):
                member_access = decision(team_scope, "team_read", "team", team.id, field="memberAccountIds")
                associated = {"id": team.id, "name": team.name, "revision": team.revision,
                              "actorIsMember": context.account_id in team.member_account_ids
                              if member_access == AccessDecisionServerCategory.ALLOWED else None}
            projects.append({"id": project.id, "name": project.name, "revision": project.revision,
                             "associatedTeam": associated})
        if project_id is not None:
            selected_project_state = project_states.get(project_id, AccessDecisionServerCategory.DENIED)
            if selected_project_state != AccessDecisionServerCategory.ALLOWED:
                return stopped(selected_project_state.value)

        selected_projects = [item for item in facts.projects if project_id is None or item.id == project_id]
        product_facts = product.readWorkspaceProductsForDiscovery(session, workspace_id=workspace_id)
        workspace_scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
        product_rows: list[JsonValue] = []
        product_unavailable = False
        for candidate in product_facts:
            if candidate.archived:
                continue
            checks = [decision(workspace_scope, "product_read", "product", candidate.id, field=field)
                      for field in (None, "id")]
            if AccessDecisionServerCategory.UNAVAILABLE in checks:
                product_unavailable = True
                continue
            if any(value != AccessDecisionServerCategory.ALLOWED for value in checks):
                continue
            row: dict[str, JsonValue] = {"id": candidate.id}
            for field in ("name", "goal", "summary"):
                field_state = decision(workspace_scope, "product_read", "product", candidate.id, field=field)
                if field_state == AccessDecisionServerCategory.ALLOWED:
                    row[field] = getattr(candidate, field)
            product_rows.append(row)
        directory: dict[str, JsonValue] = ({"decision": "unavailable", "products": None} if product_unavailable
            else {"decision": "allowed", "products": product_rows})
        def project_decisions(action: str) -> list[AccessDecisionServerCategory]:
            return [decision(SecurityResourceScopeServerValue(workspace_id, "project", item.id),
                             action, "project", item.id) for item in selected_projects]
        def summarize(values: list[AccessDecisionServerCategory]) -> AccessDecisionServerCategory:
            if AccessDecisionServerCategory.ALLOWED in values:
                return AccessDecisionServerCategory.ALLOWED
            if AccessDecisionServerCategory.UNAVAILABLE in values:
                return AccessDecisionServerCategory.UNAVAILABLE
            return AccessDecisionServerCategory.DENIED
        def all_required(values: list[AccessDecisionServerCategory]) -> AccessDecisionServerCategory:
            if AccessDecisionServerCategory.DENIED in values:
                return AccessDecisionServerCategory.DENIED
            if AccessDecisionServerCategory.UNAVAILABLE in values:
                return AccessDecisionServerCategory.UNAVAILABLE
            return AccessDecisionServerCategory.ALLOWED
        def perspective(name: str, states: list[AccessDecisionServerCategory], *, read_only: bool = False) -> dict[str, JsonValue]:
            value = summarize(states)
            return {"perspective": name, "decision": value.value,
                    "posture": ("READ_ONLY" if read_only else "FULL_ACCESS")
                    if value == AccessDecisionServerCategory.ALLOWED else None}
        perspectives: list[JsonValue] = [
            perspective("For You", project_decisions("project_read"), read_only=True),
            perspective("Product Backlog", [decision(workspace_scope, "product_read", "product", item.id)
                                              for item in product_facts if not item.archived], read_only=True),
            perspective("People", [decision(SecurityResourceScopeServerValue(workspace_id, "team", team.id),
                                              "capacity_read", "team", team.id) for team in facts.teams], read_only=True),
            perspective("Timeline", [decision(workspace_scope, "timeline_calendar_read", "workspace", workspace_id)],
                        read_only=True),
            perspective("Pulse", [all_required([project_states[item.id],
                decision(SecurityResourceScopeServerValue(workspace_id, "project", item.id),
                         "report_read", "project", item.id)]) for item in selected_projects], read_only=True),
            perspective("Plan", project_decisions("sprint_plan")),
            perspective("Outline", project_decisions("project_read"), read_only=True),
            perspective("Board", project_decisions("project_read"), read_only=True),
            perspective("Administration", [decision(workspace_scope, "administration_choices_read", "workspace", workspace_id),
                decision(workspace_scope, "product_create", "workspace", workspace_id),
                decision(workspace_scope, "security_catalog_read", "security_configuration", workspace_id),
                decision(workspace_scope, "security_candidates", "security_configuration", workspace_id),
                decision(workspace_scope, "audit_read", "audit", workspace_id),
                decision(workspace_scope, "audit_export", "audit", workspace_id)] +
                [decision(SecurityResourceScopeServerValue(workspace_id, "project", item.id), action,
                          "security_configuration", item.id) for item in selected_projects
                          for action in ("security_catalog_read", "security_candidates")]),
            perspective("Account", [own.decision]),
        ]
        return {**base, "outcome": "allowed", "workspaces": workspaces,
                "projects": projects, "productDirectory": directory, "perspectives": perspectives}

    async def readDiscovery(
        self, context: AdmittedRequestContext, selection: object
    ) -> Response:
        if not isinstance(selection, dict) or set(selection) != {"workspaceId", "projectId"}:
            raise HTTPException(422, "Invalid workspace discovery selection")
        workspace_id, project_id = selection["workspaceId"], selection["projectId"]
        if workspace_id is not None and (not isinstance(workspace_id, str) or context.workspace_id != workspace_id):
            raise HTTPException(403, "Workspace context mismatch")
        if project_id is not None and (not isinstance(project_id, str) or not project_id or project_id != project_id.strip() or workspace_id is None):
            raise HTTPException(422, "Invalid discovery Project")
        result = await run_in_threadpool(self._persistence.runReadOnly,
            lambda session: self.readWorkspaceDiscoveryInSession(session, context, workspace_id, project_id))
        return JSONResponse(result)

    async def readWorkspaceChoices(
        self, context: AdmittedRequestContext, selection: object
    ) -> Response:
        return await self.readDiscovery(context, selection)

    async def readObject(
        self, context: AdmittedRequestContext, selection: object
    ) -> Response:
        # Canonical object selection and field/action disclosure mapping are undefined.
        raise HTTPException(503, "Object read unavailable")


# 
