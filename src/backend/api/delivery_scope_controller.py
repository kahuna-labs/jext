from __future__ import annotations

import asyncio
import hmac
import math
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Literal, NoReturn, TypeVar, cast
from uuid import uuid4

from fastapi import HTTPException, Request
from fastapi.routing import APIRoute
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.exc import NoResultFound
from sqlalchemy.orm import Session

from backend.api.authorized_content_retrieval_controller import AuthorizedContentRetrievalController
from backend.api.task_execution_controller import TaskExecutionController
from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.api.transport.delivery_discovery import (
    DeliverySprintChoicesTransportPage,
    DeliverySprintChoicesTransportQuery,
    DeliverySprintContextTransportResponse,
)
from backend.api.transport.recoverable_commands import StoryMembershipTransportReceipt
from backend.api.transport.work_reads import (
    DeliveryWorkTransportPage,
    ProposedWorkTransportResponse,
    TaskCreateTransportResponse,
    WorkItemTransportProjection,
    TaskContentTransportRequest,
    TaskCreateTransportRequest,
    task_content_persistence_fields,
    task_create_persistence_fields,
)
from backend.config.runtime_contracts import (
    DeliveryCalendarUnavailableError,
    delivery_calendar_date,
)
from backend.contracts.json_values import JsonValue
from backend.contracts.projections import (
    DerivedTaskPointTotalBrowserValue,
    ForYouDeliveryAttentionBrowserProjection,
    ScopedControlAccessBrowserProjection,
)
from backend.domain.categories import (
    AccessDecisionServerCategory,
    SprintLifecycleBrowserCategory,
    SprintLifecycleServerCategory,
)
from backend.domain.committed_aggregates import CommittedStoryMembershipChangeServerAggregate
from backend.domain.delivery_evidence import TaskExecutionEvidenceServerRecord, SprintScopeChangeEvidenceServerRecord
from backend.domain.invalidation import product_content_invalidation, sprint_invalidation, sprint_membership_invalidation, proposal_invalidations
from backend.domain.operations import RecoverableCommandEnvelopeServerValue, membership_revision_resource_id
from backend.domain.product import StoryPlanningIntentServerRecord, TaskDeliveryExecutionServerRecord
from backend.domain.security import (
    ScopedAccessDecisionServerValue,
    SecurityResourceScopeServerValue,
)
from backend.domain.sprint import (
    CurrentStoryProposalServerRecord,
    SprintPlanningLifecycleServerRecord,
    SprintStoryMembershipServerRecord,
    SprintTaskMembershipServerRecord,
)
from backend.domain.work_activity import (
    CanonicalWorkActivityServerRecord,
    EpicOrTaskDiscussionServerRecord,
)
from backend.persistence.project_and_team_participation_data_access_manager import (
    ProjectAndTeamParticipationDataAccessManager,
    WorkflowRulesSnapshot,
)
from backend.persistence.product_hierarchy_and_ownership_data_access_manager import ProductHierarchyAndOwnershipDataAccessManager
from backend.persistence.delivery_evidence_and_reporting_data_access_manager import DeliveryEvidenceAndReportingDataAccessManager, ForYouEvidenceCandidates
from backend.persistence.live_invalidation_outbox_data_access_manager import InvalidationCueInput, LiveInvalidationOutboxDataAccessManager
from backend.persistence.work_messages_and_activity_data_access_manager import ForYouTaskReadScope, WorkMessagesAndActivityDataAccessManager
from backend.persistence.sprint_planning_and_delivery_execution_data_access_manager import (
    AdmittedTaskPointInput,
    AdmissionProposalEffect,
    ForYouAssignedTaskFact,
    StoryMembershipChange,
    SprintPlanningAndDeliveryExecutionDataAccessManager,
)
from backend.persistence.sql_alchemy_persistence_boundary import (
    SqlAlchemyPersistenceBoundary,
)
from backend.services.authorization_decision_producer import AuthorizationDecisionProducer
from backend.services.operation_outcome_service import OperationOutcomeService

__all__ = ["DeliveryScopeController"]

_T = TypeVar("_T")
_DIGEST = re.compile(r"sha256=[0-9a-f]{64}\Z")
_MEMBERSHIP_RECEIPT_ADAPTER: TypeAdapter[StoryMembershipTransportReceipt] = TypeAdapter(StoryMembershipTransportReceipt)
_WORKSPACE = "/api/workspaces/{workspace_id}"
_PROJECT = _WORKSPACE + "/projects/{project_id}"
_SPRINT = _PROJECT + "/sprints/{sprint_id}"
_DISCOVERY = _PROJECT + "/delivery-sprints"
_DISCOVERY_CONTEXT = _DISCOVERY + "/{sprint_id}/context"
_WORK = _SPRINT + "/work"
_OBJECT = _SPRINT + "/objects/{object_type}/{object_id}"
_PROPOSED = _SPRINT + "/proposed-work"
_FOR_YOU = _WORKSPACE + "/for-you"
_TASK_CONTENT = _SPRINT + "/tasks/{task_id}/content"
_TASK_CREATE = _SPRINT + "/stories/{story_id}/tasks"
_TASK_ESTIMATE = _SPRINT + "/tasks/{task_id}/estimate"
_ADMISSION = _SPRINT + "/story-admissions"
_REMOVAL = _SPRINT + "/story-removals"

_BROWSER_STATE: dict[SprintLifecycleServerCategory, SprintLifecycleBrowserCategory] = {
    SprintLifecycleServerCategory.DRAFT: "draft",
    SprintLifecycleServerCategory.PLANNED: "planned",
    SprintLifecycleServerCategory.ACTIVE: "active",
    SprintLifecycleServerCategory.COMPLETED: "completed",
    SprintLifecycleServerCategory.CANCELLED: "cancelled",
}


@dataclass(frozen=True)
class TaskWriteIntent:
    action: Literal["create", "content", "estimate"]
    workspace_id: str
    project_id: str
    sprint_id: str
    target_id: str
    body: dict[str, JsonValue]


@dataclass(frozen=True)
class ForYouProjectionInput:
    project_id: str | None
    sprint_id: str | None
    assigned_tasks: tuple[dict[str, JsonValue], ...]
    entries: tuple[dict[str, JsonValue], ...]
    messages_available: bool
    charts: tuple[dict[str, JsonValue], ...]
    charts_available: bool


def _unavailable(detail: str) -> NoReturn:
    raise HTTPException(status_code=503, detail=detail)


def _route_path(request: Request) -> str:
    route = request.scope.get("route")
    if not isinstance(route, APIRoute):
        raise HTTPException(status_code=400, detail="Registered route required")
    return route.path


def _path_value(request: Request, name: str) -> str:
    value = request.path_params.get(name)
    if not isinstance(value, str) or not value:
        raise HTTPException(status_code=400, detail=f"Invalid {name}")
    return value


def _check_path(request: Request, **expected: str) -> None:
    for name, value in expected.items():
        if _path_value(request, name) != value:
            raise HTTPException(status_code=400, detail="Request scope mismatch")


def _single_header(request: Request, name: str) -> str:
    values = request.headers.getlist(name)
    if len(values) != 1 or not values[0] or values[0] != values[0].strip():
        raise HTTPException(status_code=400, detail=f"Invalid {name} header")
    return values[0]


def _for_you_filters(request: Request) -> tuple[str | None, str | None]:
    query = request.query_params
    if any(key not in ("projectId", "sprintId") or len(query.getlist(key)) != 1 for key in query.keys()):
        raise HTTPException(status_code=422, detail="Invalid For You filters")
    project_id, sprint_id = query.get("projectId"), query.get("sprintId")
    if any(value is not None and (not value or value != value.strip()) for value in (project_id, sprint_id)):
        raise HTTPException(status_code=422, detail="Invalid For You filters")
    if sprint_id is not None and project_id is None:
        raise HTTPException(status_code=422, detail="A Sprint filter requires a Project")
    return project_id, sprint_id


def _valid_revision(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and value >= 0
        and value <= (1 << 53) - 1
        and (not isinstance(value, float) or math.isfinite(value))
        and value == int(value)
    )


def _validate_task_write_body(path: str, body: dict[str, JsonValue]) -> None:
    if path == _TASK_ESTIMATE:
        points = body.get("points")
        if (
            set(body) != {"points", "expectedRevision"}
            or not _valid_revision(body.get("expectedRevision"))
            or (points is not None and (
                isinstance(points, bool) or not isinstance(points, (int, float))
                or (isinstance(points, float) and not math.isfinite(points))
                or points < 0 or points > sys.float_info.max
            ))
        ):
            raise HTTPException(status_code=422, detail="Invalid Task estimate")
        return

    revision_key = "expectedStoryRevision" if path == _TASK_CREATE else "expectedRevision"
    fields = body.get("fields")
    if (
        set(body) != {"fields", revision_key}
        or not _valid_revision(body.get(revision_key))
        or not isinstance(fields, dict)
    ):
        raise HTTPException(status_code=422, detail="Invalid Task content")
    allowed = {"title", "description", "completionCriteria"}
    if path == _TASK_CREATE:
        allowed.add("workKey")
        valid_fields = set(fields) == allowed and bool(fields.get("workKey"))
    else:
        valid_fields = bool(fields) and set(fields) <= allowed
    if (not valid_fields or any(not isinstance(value, str) for value in fields.values())
            or (path == _TASK_CREATE and any(not fields[name].strip() for name in ("workKey", "title")))):
        raise HTTPException(status_code=422, detail="Invalid Task content")


def _wire_envelope(
    envelope: RecoverableCommandEnvelopeServerValue,
) -> dict[str, JsonValue]:
    revisions: list[JsonValue] = [
        {
            "resourceType": revision.resource_type,
            "resourceId": revision.resource_id,
            "revision": revision.revision,
        }
        for revision in envelope.expected_revisions
    ]
    return {
        "version": envelope.version,
        "operationKind": envelope.operation_kind,
        "scope": envelope.scope,
        "intent": envelope.intent,
        "expectedRevisions": revisions,
    }


def _point_total(
    inputs: Sequence[AdmittedTaskPointInput],
) -> tuple[float | None, int, bool]:
    known = [item.story_points for item in inputs if item.story_points is not None]
    unestimated = len(inputs) - len(known)
    if not known and unestimated:
        return None, unestimated, False
    total = sum(known, 0.0)
    return (total if math.isfinite(total) else None), unestimated, unestimated == 0 and math.isfinite(total)


class DeliveryScopeController:
    """Serve delivery operations using admitted context and current decisions."""

    def __init__(
        self,
        persistence: SqlAlchemyPersistenceBoundary,
        protected_request: FastApiProtectedRequestDependency,
        authorized_content: AuthorizedContentRetrievalController,
        task_execution: TaskExecutionController,
    ) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._authorized_content = authorized_content
        self._task_execution = task_execution
        self._authorization = AuthorizationDecisionProducer()

    def _participant(self, name: str, expected: type[_T]) -> _T:
        participant = self._persistence.participants[name]
        if not isinstance(participant, expected):
            raise RuntimeError(f"Invalid persistence participant: {name}")
        return participant

    @staticmethod
    def _workspace(access: AdmittedRequestContext, workspace_id: str) -> None:
        if access.workspace_id != workspace_id:
            raise HTTPException(status_code=403, detail="Workspace context mismatch")

    def _admit(
        self, request: Request, workspace_id: str
    ) -> AdmittedRequestContext:
        _check_path(request, workspace_id=workspace_id)
        access = asyncio.run(self._protected_request.protectedRequest(request))
        self._workspace(access, workspace_id)
        return access

    def _project_decision(
        self,
        session: Session,
        access: AdmittedRequestContext,
        workspace_id: str,
        project_id: str,
        action: str,
    ) -> None:
        scope = SecurityResourceScopeServerValue(
            workspace_id=workspace_id, kind="project", resource_id=project_id
        )
        decision: ScopedAccessDecisionServerValue = self._authorization.evaluate(
            scope,
            action,
            session=session,
            principal_id=access.account_id,
            resource_kind="project",
            resource_id=project_id,
        )
        if (
            decision.principal_id != access.account_id
            or decision.workspace_id != workspace_id
            or decision.resource_kind != "project"
            or decision.resource_id != project_id
            or decision.action != action
            or decision.field is not None
            or decision.relationship is not None
        ):
            _unavailable("Project authorization scope is inconsistent")
        if decision.decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(status_code=403, detail="Project access denied")
        if decision.decision == AccessDecisionServerCategory.UNAVAILABLE:
            _unavailable("Project authorization unavailable")
        if decision.decision != AccessDecisionServerCategory.ALLOWED or decision.restrictions:
            # Until the producer defines their action-specific meaning, a
            # restricted or unknown decision cannot establish full access.
            _unavailable("Project authorization restrictions unavailable")

    def _authorize_project(
        self,
        session: Session,
        access: AdmittedRequestContext,
        workspace_id: str,
        project_id: str,
    ) -> None:
        self._workspace(access, workspace_id)
        session_decision = self._authorization._current_workspace_session(session, access, workspace_id)
        if session_decision != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(403 if session_decision == AccessDecisionServerCategory.DENIED else 503,
                                detail="Workspace session unavailable")
        self._project_decision(session, access, workspace_id, project_id, "project_read")
        participation = self._participant(
            "participation", ProjectAndTeamParticipationDataAccessManager
        )
        facts = participation.reads(
            session, workspace_id=workspace_id, project_id=project_id
        )
        if not facts.projects:
            if facts.unassociated_projects:
                _unavailable("Project Team association unavailable")
            raise HTTPException(status_code=404, detail="Project not found")
        if len(facts.projects) != 1:
            _unavailable("Project association is inconsistent")
        project = facts.projects[0]
        teams = [team for team in facts.teams if team.id == project.team_id]
        if len(teams) != 1:
            _unavailable("Project Team unavailable")
        if access.account_id not in teams[0].member_account_ids:
            raise HTTPException(status_code=403, detail="Project participation denied")

    @staticmethod
    def _delivery_date() -> date:
        try:
            return delivery_calendar_date()
        except DeliveryCalendarUnavailableError:
            _unavailable("Delivery calendar-date basis unavailable")

    def _read_decision(self, session: Session, access: AdmittedRequestContext,
                       scope: SecurityResourceScopeServerValue, action: str,
                       kind: str, target: str, *, field: str | None = None,
                       relationship: str | None = None) -> AccessDecisionServerCategory:
        value = self._authorization.evaluate(scope, action, session=session, principal_id=access.account_id,
            resource_kind=kind, resource_id=target, field=field, relationship=relationship)
        if (value.principal_id != access.account_id or value.workspace_id != scope.workspace_id
                or value.action != action or value.resource_kind != kind or value.resource_id != target
                or value.field != field or value.relationship != relationship or value.restrictions):
            return AccessDecisionServerCategory.UNAVAILABLE
        return value.decision

    def _require_sprint_disclosure(self, session: Session, access: AdmittedRequestContext,
                                   record: SprintPlanningLifecycleServerRecord) -> bool:
        return self._authorized_content.allowsDeliverySprintInSession(session, access, record=record)

    def _require_estimate_disclosure(self, session: Session, access: AdmittedRequestContext,
                                     workspace_id: str, project_id: str,
                                     inputs: Sequence[AdmittedTaskPointInput]) -> bool:
        scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
        return all(
            all(self._read_decision(session, access, scope, "delivery_work_read", kind, target, field=field)
                == AccessDecisionServerCategory.ALLOWED for field in fields)
            and self._read_decision(session, access, scope, "delivery_work_read", kind, target,
                                    relationship="sprint") == AccessDecisionServerCategory.ALLOWED
            for item in inputs
            for kind, target, fields in (("story", item.story_id, (None, "id")),
                                         ("task", item.task_id, (None, "id", "taskPoints")))
        )

    def calculateAdmittedTaskTotals(
        self,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        access: AdmittedRequestContext,
    ) -> tuple[float | None, int, bool]:
        return self._persistence.runReadOnly(
            lambda session: self.calculateAdmittedTaskTotalsInSession(
                session, workspace_id, project_id, sprint_id, access
            )
        )

    def calculateAdmittedTaskTotalsInSession(
        self,
        session: Session,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        access: AdmittedRequestContext,
    ) -> tuple[float | None, int, bool]:
        """Calculate from full-scope inputs in the caller's read transaction."""
        self._authorize_project(session, access, workspace_id, project_id)
        sprint = self._participant(
            "sprint", SprintPlanningAndDeliveryExecutionDataAccessManager
        )
        page = sprint.readAdmittedWork(
            session,
            actor_id=access.account_id,
            session_id=access.session_id,
            workspace_id=workspace_id,
            project_id=project_id,
            sprint_id=sprint_id,
            collection="board_tasks",
        )
        if not self._require_estimate_disclosure(session, access, workspace_id, project_id, page.point_inputs):
            return None, 0, False
        if any(value.story_points is not None and (not math.isfinite(value.story_points) or value.story_points < 0)
               for value in page.point_inputs):
            _unavailable("Admitted estimate values unavailable")
        return _point_total(page.point_inputs)

    def _enrich_sprint_choice(self, session: Session, access: AdmittedRequestContext,
                              record: SprintPlanningLifecycleServerRecord,
                              result: DeliverySprintContextTransportResponse) -> None:
        scope = SecurityResourceScopeServerValue(record.workspace_id, "project", record.project_id)
        facts = self._participant("participation", ProjectAndTeamParticipationDataAccessManager).reads(
            session, workspace_id=record.workspace_id, project_id=record.project_id)
        if len(facts.projects) != 1:
            _unavailable("Project association unavailable")
        if self._read_decision(session, access, scope, "project_read", "project", record.project_id,
                               field="name") == AccessDecisionServerCategory.ALLOWED:
            result["projectName"] = facts.projects[0].name
        if self._read_decision(session, access, scope, "sprint_read", "sprint", record.id,
                               field="goal") == AccessDecisionServerCategory.ALLOWED:
            result["goal"] = record.goal
        points, unestimated, complete = self.calculateAdmittedTaskTotalsInSession(
            session, record.workspace_id, record.project_id, record.id, access)
        result["admittedTaskPoints"] = {"points": points, "unestimatedTaskCount": unestimated, "complete": complete}

    def discoverSprints(
        self,
        workspace_id: str,
        project_id: str,
        access: AdmittedRequestContext,
        search: str | None = None,
        continuation: str | None = None,
    ) -> DeliverySprintChoicesTransportPage:
        def read(session: Session) -> DeliverySprintChoicesTransportPage:
            self._authorize_project(session, access, workspace_id, project_id)
            delivery_date = self._delivery_date()
            sprint = self._participant(
                "sprint", SprintPlanningAndDeliveryExecutionDataAccessManager
            )
            try:
                records, next_continuation = sprint.readDeliverySprints(
                    session, actor_id=access.account_id, session_id=access.session_id,
                    workspace_id=workspace_id, project_id=project_id, calendar_date=delivery_date,
                    search=search, continuation=continuation)
            except (ValueError, UnicodeError) as exc:
                raise HTTPException(409, detail="Delivery continuation is invalid or stale") from exc
            permitted = tuple(record for record in records if self._require_sprint_disclosure(session, access, record))
            page = self.buildSprintChoices(
                permitted,
                workspace_id,
                project_id,
                access,
                delivery_date,
                next_continuation,
            )
            by_id = {record.id: record for record in permitted}
            for choice in page["sprints"]:
                self._enrich_sprint_choice(session, access, by_id[choice["sprintId"]], choice)
            return page

        return self._persistence.runReadOnly(read)

    #  Transform a bounded set that is already authorized.
    def buildSprintChoices(
        self,
        records: Sequence[SprintPlanningLifecycleServerRecord],
        workspace_id: str,
        project_id: str,
        access: AdmittedRequestContext,
        delivery_date: date,
        continuation: str | None,
    ) -> DeliverySprintChoicesTransportPage:
        self._workspace(access, workspace_id)
        for record in records:
            if record.workspace_id != workspace_id or record.project_id != project_id:
                raise ValueError("Sprint choice does not match its originating scope")

        started = [record for record in records if record.start_date <= delivery_date]
        started.sort(
            key=lambda record: (
                0 if record.start_date <= delivery_date <= record.end_date else 1,
                -record.start_date.toordinal(),
                -record.end_date.toordinal(),
                record.id,
            )
        )
        choices: list[DeliverySprintContextTransportResponse] = [
            {
                "projectId": record.project_id,
                "sprintId": record.id,
                "teamId": record.team_id,
                "name": record.name,
                "state": _BROWSER_STATE[record.lifecycle.state],
                "startDate": record.start_date.isoformat(),
                "endDate": record.end_date.isoformat(),
            }
            for record in started
        ]
        return {"sprints": choices, "continuation": continuation}

    def readDeliverySprints(
        self,
        workspace_id: str,
        project_id: str,
        query: DeliverySprintChoicesTransportQuery,
        access: AdmittedRequestContext,
    ) -> DeliverySprintChoicesTransportPage:
        return self.discoverSprints(
            workspace_id,
            project_id,
            access,
            search=query.get("search"),
            continuation=query.get("continuation"),
        )

    def resolveSprint(
        self,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        access: AdmittedRequestContext,
    ) -> DeliverySprintContextTransportResponse:
        def read(session: Session) -> DeliverySprintContextTransportResponse:
            self._authorize_project(session, access, workspace_id, project_id)
            delivery_date = self._delivery_date()
            sprint = self._participant(
                "sprint", SprintPlanningAndDeliveryExecutionDataAccessManager
            )
            try:
                details = sprint.readAdmittedSprintDetails(
                    session, actor_id=access.account_id, session_id=access.session_id,
                    workspace_id=workspace_id, project_id=project_id, sprint_id=sprint_id)
            except NoResultFound as exc:
                raise HTTPException(404, detail="Sprint not found") from exc
            if not self._require_sprint_disclosure(session, access, details.sprint):
                raise HTTPException(403, detail="Sprint disclosure denied")
            choices = self.buildSprintChoices(
                (details.sprint,),
                workspace_id,
                project_id,
                access,
                delivery_date,
                None,
            )
            if not choices["sprints"]:
                raise HTTPException(status_code=403, detail="Sprint has not started")
            choice = choices["sprints"][0]
            self._enrich_sprint_choice(session, access, details.sprint, choice)
            return choice

        return self._persistence.runReadOnly(read)

    #  Dispatch retains the admitted request and route scope.
    def handleSprintDiscovery(
        self,
        workspace_id: str,
        project_id: str,
        request: Request,
        access: AdmittedRequestContext,
        search: str | None = None,
        continuation: str | None = None,
    ) -> DeliverySprintChoicesTransportPage | DeliverySprintContextTransportResponse:
        if request.method != "GET":
            raise HTTPException(status_code=405, detail="Method not allowed")
        _check_path(request, workspace_id=workspace_id, project_id=project_id)
        self._workspace(access, workspace_id)
        path = _route_path(request)
        if path == _DISCOVERY:
            return self.discoverSprints(
                workspace_id, project_id, access, search, continuation
            )
        if path == _DISCOVERY_CONTEXT:
            return self.resolveSprint(
                workspace_id, project_id, _path_value(request, "sprint_id"), access
            )
        raise HTTPException(status_code=404, detail="Unknown delivery discovery route")

    def readObject(
        self,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        object_type: Literal["story", "task"],
        object_id: str,
        access: AdmittedRequestContext,
    ) -> WorkItemTransportProjection:
        if object_type not in ("story", "task"):
            raise HTTPException(status_code=422, detail="Invalid delivery object type")

        def read(session: Session) -> WorkItemTransportProjection:
            self._authorize_project(session, access, workspace_id, project_id)
            manager = self._participant("sprint", SprintPlanningAndDeliveryExecutionDataAccessManager)
            try:
                sprint = manager.readCapacitySprint(session, workspace_id=workspace_id, project_id=project_id, sprint_id=sprint_id)
            except NoResultFound as exc:
                raise HTTPException(404, detail="Sprint not found") from exc
            if not self._require_sprint_disclosure(session, access, sprint):
                raise HTTPException(403, detail="Delivery Sprint is unavailable")
            future = sprint.start_date > self._delivery_date()
            # Future planning may inspect a separately authorized admitted or
            # proposed Story without opening future delivery Task execution.
            item = None if future and object_type != "story" else self._authorized_content.readObjectInSession(
                session, access, workspace_id=workspace_id, object_type=object_type, object_id=object_id,
                project_id=project_id, sprint_id=sprint_id)
            proposed = None
            if item is None and object_type == "story":
                proposed = manager.readProposal(session, story_id=object_id)
                if proposed is not None and proposed.sprint_id == sprint_id:
                    item = self._authorized_content.readObjectInSession(session, access, workspace_id=workspace_id,
                        object_type="story", object_id=object_id, project_id=project_id, sprint_id=sprint_id, proposed=True)
            if future and object_type != "story":
                raise HTTPException(403, detail="Delivery Sprint is unavailable")
            if not isinstance(item, (StoryPlanningIntentServerRecord, TaskDeliveryExecutionServerRecord)):
                raise HTTPException(404, detail="Delivery work not found")
            membership = (manager.readCurrentTaskMembership(session, workspace_id=workspace_id,
                project_id=project_id, sprint_id=sprint_id, task_id=item.id)
                if isinstance(item, TaskDeliveryExecutionServerRecord) else None)
            rules = self._participant("participation", ProjectAndTeamParticipationDataAccessManager).readWorkflowRules(
                session, workspace_id=workspace_id, project_id=project_id)
            result = self._project_admitted_item(session, access, sprint, item, membership, rules,
                                                  proposed=proposed)
            if result is None:
                raise HTTPException(403, detail="Work disclosure denied")
            return result

        return self._persistence.runReadOnly(read)

    def readWork(
        self,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        access: AdmittedRequestContext,
        collection: Literal["board_tasks", "outline_stories"],
        continuation: str | None = None,
    ) -> DeliveryWorkTransportPage:
        self._workspace(access, workspace_id)
        if collection not in ("board_tasks", "outline_stories"):
            raise HTTPException(status_code=422, detail="Invalid delivery work collection")

        def read(session: Session) -> DeliveryWorkTransportPage:
            self._authorize_project(session, access, workspace_id, project_id)
            manager = self._participant("sprint", SprintPlanningAndDeliveryExecutionDataAccessManager)
            try:
                sprint = manager.readCapacitySprint(session, workspace_id=workspace_id, project_id=project_id, sprint_id=sprint_id)
                page = manager.readAdmittedWork(session, actor_id=access.account_id, session_id=access.session_id,
                    workspace_id=workspace_id, project_id=project_id, sprint_id=sprint_id,
                    collection=collection, continuation=continuation)
            except NoResultFound as exc:
                raise HTTPException(404, detail="Sprint not found") from exc
            except (ValueError, UnicodeError) as exc:
                raise HTTPException(409, detail="Delivery continuation is invalid or stale") from exc
            if sprint.start_date > self._delivery_date() or not self._require_sprint_disclosure(session, access, sprint):
                raise HTTPException(403, detail="Delivery Sprint is unavailable")
            rules = self._participant("participation", ProjectAndTeamParticipationDataAccessManager).readWorkflowRules(
                session, workspace_id=workspace_id, project_id=project_id)
            memberships = {membership.task_id: membership for membership in page.task_memberships}
            items: list[WorkItemTransportProjection] = []
            if collection == "outline_stories":
                story_memberships = {entry.story_id: entry for entry in page.story_memberships}
                for story in page.stories:
                    membership = story_memberships.get(story.id)
                    if membership is None or membership.sprint_id != sprint_id or membership.removed_at_utc is not None:
                        _unavailable("Story membership unavailable")
                    projected = self._project_admitted_item(session, access, sprint, story, None, rules)
                    if projected is not None:
                        items.append(projected)
            for task in page.tasks:
                if task.id not in memberships:
                    _unavailable("Task membership unavailable")
                projected = self._project_admitted_item(session, access, sprint, task, memberships.get(task.id), rules)
                if projected is not None:
                    items.append(projected)
            self._authorized_content.readDeliveryPageInSession(session, access, workspace_id=workspace_id,
                project_id=project_id, sprint_id=sprint_id,
                objects=tuple((item["objectType"], item["id"], item["revision"]) for item in items))
            if not self._require_estimate_disclosure(session, access, workspace_id, project_id, page.point_inputs):
                points, unestimated, complete = None, 0, False
            else:
                if any(item.story_points is not None and (not math.isfinite(item.story_points) or item.story_points < 0)
                       for item in page.point_inputs):
                    _unavailable("Admitted estimates unavailable")
                points, unestimated, complete = _point_total(page.point_inputs)
            return {"items": items, "continuation": page.continuation,
                    "derivedTaskPoints": DerivedTaskPointTotalBrowserValue(points=points,
                        unestimatedTaskCount=unestimated, complete=complete)}
        return self._persistence.runReadOnly(read)

    def readProposedWork(
        self,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        access: AdmittedRequestContext,
        continuation: str | None = None,
    ) -> ProposedWorkTransportResponse:
        self._workspace(access, workspace_id)
        def read(session: Session) -> ProposedWorkTransportResponse:
            self._authorize_project(session, access, workspace_id, project_id)
            manager = self._participant("sprint", SprintPlanningAndDeliveryExecutionDataAccessManager)
            try:
                sprint = manager.readCapacitySprint(session, workspace_id=workspace_id,
                                                    project_id=project_id, sprint_id=sprint_id)
            except NoResultFound as exc:
                raise HTTPException(404, detail="Sprint not found") from exc
            if not self._require_sprint_disclosure(session, access, sprint):
                raise HTTPException(403, detail="Sprint disclosure denied")
            return self._authorized_content.readProposedCandidates(
                session, access, workspace_id=workspace_id, project_id=project_id,
                sprint_id=sprint_id, continuation=continuation,
            )
        return self._persistence.runReadOnly(read)

    def read(
        self,
        workspace_id: str,
        request: Request,
        access: AdmittedRequestContext,
        continuation: str | None = None,
    ) -> DeliveryWorkTransportPage | WorkItemTransportProjection | ProposedWorkTransportResponse | ForYouDeliveryAttentionBrowserProjection:
        if request.method != "GET":
            raise HTTPException(status_code=405, detail="Method not allowed")
        _check_path(request, workspace_id=workspace_id)
        self._workspace(access, workspace_id)
        path = _route_path(request)
        if path == _FOR_YOU:
            project_id, sprint_id = _for_you_filters(request)
            return self._read_for_you(workspace_id, access, project_id, sprint_id)
        if path in (_WORK, _OBJECT, _PROPOSED):
            return self.readDeliveryWork(
                workspace_id,
                _path_value(request, "project_id"),
                _path_value(request, "sprint_id"),
                request,
                access,
                continuation,
            )
        raise HTTPException(status_code=404, detail="Unknown delivery read route")

    #  Dispatch work, inspection and proposal reads separately.
    def readDeliveryWork(
        self,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        request: Request,
        access: AdmittedRequestContext,
        continuation: str | None = None,
    ) -> DeliveryWorkTransportPage | WorkItemTransportProjection | ProposedWorkTransportResponse:
        if request.method != "GET":
            raise HTTPException(status_code=405, detail="Method not allowed")
        _check_path(
            request,
            workspace_id=workspace_id,
            project_id=project_id,
            sprint_id=sprint_id,
        )
        self._workspace(access, workspace_id)
        path = _route_path(request)
        continuations = request.query_params.getlist("continuation")
        if len(continuations) > 1 or (
            continuations and continuations[0] != continuation
        ):
            raise HTTPException(status_code=422, detail="Invalid delivery continuation")
        if path == _WORK:
            collections = request.query_params.getlist("collection")
            if len(collections) != 1 or collections[0] not in ("board_tasks", "outline_stories"):
                raise HTTPException(status_code=422, detail="Invalid delivery work collection")
            collection: Literal["board_tasks", "outline_stories"] = (
                "board_tasks" if collections[0] == "board_tasks" else "outline_stories"
            )
            return self.readWork(
                workspace_id, project_id, sprint_id, access, collection, continuation
            )
        if path == _OBJECT:
            object_type = _path_value(request, "object_type")
            if object_type not in ("story", "task"):
                raise HTTPException(status_code=422, detail="Invalid delivery object type")
            delivery_object_type: Literal["story", "task"] = (
                "story" if object_type == "story" else "task"
            )
            return self.readObject(
                workspace_id,
                project_id,
                sprint_id,
                delivery_object_type,
                _path_value(request, "object_id"),
                access,
            )
        if path == _PROPOSED:
            return self.readProposedWork(workspace_id, project_id, sprint_id, access, continuation)
        raise HTTPException(status_code=404, detail="Unknown delivery work route")

    def _project_admitted_item(
        self, session: Session, access: AdmittedRequestContext, sprint: SprintPlanningLifecycleServerRecord,
        item: StoryPlanningIntentServerRecord | TaskDeliveryExecutionServerRecord,
        membership: SprintTaskMembershipServerRecord | None, rules: WorkflowRulesSnapshot | None,
        *, proposed: CurrentStoryProposalServerRecord | None = None,
    ) -> WorkItemTransportProjection | None:
        workspace_id, project_id, sprint_id = sprint.workspace_id, sprint.project_id, sprint.id
        scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
        kind: Literal["story", "task"] = "story" if isinstance(item, StoryPlanningIntentServerRecord) else "task"
        read_action = "proposal_inspection_read" if proposed is not None else "delivery_work_read"
        required = [self._read_decision(session, access, scope, read_action, kind, item.id, field=field)
                    for field in (None, "id", "revision")]
        if proposed is None:
            required.append(self._read_decision(session, access, scope, read_action, kind, item.id,
                                                relationship="sprint"))
        if AccessDecisionServerCategory.UNAVAILABLE in required:
            _unavailable("Work disclosure unavailable")
        if any(value != AccessDecisionServerCategory.ALLOWED for value in required):
            return None
        if type(item.revision) is not int or not 0 <= item.revision <= (1 << 53) - 1:
            _unavailable("Work revision unavailable")
        result: dict[str, object] = {"objectType": kind, "id": item.id, "revision": item.revision}
        # Product identity is separately disclosed before Product-scoped actions are offered.
        participation = self._participant("participation", ProjectAndTeamParticipationDataAccessManager)
        project_facts = participation.reads(session, workspace_id=workspace_id, project_id=project_id)
        product_action_disclosure: AccessDecisionServerCategory = AccessDecisionServerCategory.UNAVAILABLE
        workspace_scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
        if len(project_facts.projects) == 1:
            product_id = project_facts.projects[0].product_id
            checks = [self._read_decision(session, access, scope, "project_read", "project", project_id),
                self._read_decision(session, access, scope, "project_read", "project", project_id, field="productId"),
                self._read_decision(session, access, workspace_scope, "product_read", "product", product_id),
                self._read_decision(session, access, workspace_scope, "product_read", "product", product_id, field="id")]
            if all(value == AccessDecisionServerCategory.ALLOWED for value in checks): result["productId"] = product_id
            elif all(self._read_decision(session, access, scope, action, kind, target, field=field)
                     == AccessDecisionServerCategory.ALLOWED for action, kind, target, field in (
                         ("project_read", "project", project_id, "productId"),
                         ("planning_work_read", "product", product_id, None),
                         ("planning_work_read", "product", product_id, "id"))):
                result["productId"] = product_id
            product_checks = checks + [self._read_decision(session, access, workspace_scope, "product_read", kind, item.id, field=field)
                                       for field in (None, "id", "revision")]
            if AccessDecisionServerCategory.DENIED in product_checks:
                product_action_disclosure = AccessDecisionServerCategory.DENIED
            elif all(value == AccessDecisionServerCategory.ALLOWED for value in product_checks):
                product_manager = self._participant("product", ProductHierarchyAndOwnershipDataAccessManager)
                product_item = product_manager.readObject(session, workspace_id=workspace_id, object_type=kind,
                    object_id=item.id, product_id=product_id, project_id=None, sprint_id=None)
                if product_item is not None and product_item.revision == item.revision:
                    product_action_disclosure = AccessDecisionServerCategory.ALLOWED

        if isinstance(item, StoryPlanningIntentServerRecord):
            fields: tuple[tuple[str, JsonValue], ...] = (
                ("parentId", item.epic_id), ("workKey", item.work_key), ("title", item.title),
                ("narrative", item.narrative), ("description", item.description),
                ("acceptanceCriteria", item.acceptance_criteria), ("defaultProjectId", item.default_project_id),
                ("personaId", item.persona_id), ("productComplete", item.product_complete),
                ("horizon", item.horizon.value), ("rank", item.rank), ("provisionalStoryPoints", item.provisional_points))
        else:
            fields = (("parentId", item.story_id), ("workKey", item.work_key), ("title", item.title),
                ("description", item.description), ("completionCriteria", item.completion_criteria),
                ("ownerId", item.owner_id), ("workflowStatus", item.execution.workflow_status.value),
                ("completionPercentage", item.execution.completion_percentage), ("completed", item.execution.completed),
                ("blocked", item.blocked), ("reassignmentPending", item.reassignment_pending), ("taskPoints", item.story_points))
        for field, value in fields:
            if self._read_decision(session, access, scope, read_action, kind, item.id,
                                   field=field) == AccessDecisionServerCategory.ALLOWED:
                result[field] = value
        controls: list[ScopedControlAccessBrowserProjection] = []
        is_open = (sprint.start_date <= self._delivery_date() and sprint.lifecycle.state in
                   (SprintLifecycleServerCategory.DRAFT, SprintLifecycleServerCategory.PLANNED, SprintLifecycleServerCategory.ACTIVE))

        def control(action: str, field: str | None = None, *, requires_open_sprint: bool = True) -> ScopedControlAccessBrowserProjection:
            try:
                projected = self._authorization.projectControl(session, scope=scope, principal_id=access.account_id,
                    action=action, resource_kind=kind, resource_id=item.id, resource_revision=item.revision, field=field)
                if requires_open_sprint and not is_open and projected.decision == "allowed":
                    return projected.model_copy(update={"decision": "unavailable", "permittedWorkflowDestinations": []})
                return projected
            except ValueError:
                return ScopedControlAccessBrowserProjection(actorId=access.account_id, workspaceId=workspace_id,
                    resourceId=item.id, action=action, field=field, relationship=None, decision="unavailable",
                    resourceRevision=None, workflowRevision=None, permittedWorkflowDestinations=[])

        controls.extend(control(action, requires_open_sprint=False)
                        for action in ("activity_delivery_read", "attachment_delivery_read"))
        if "productId" in result:
            for action in ("product_split", "product_delete", "product_handoff"):
                try:
                    product_control = self._authorization.projectControl(session, scope=workspace_scope,
                        principal_id=access.account_id, action=action, resource_kind=kind,
                        resource_id=item.id, resource_revision=item.revision)
                    if product_action_disclosure != AccessDecisionServerCategory.ALLOWED:
                        product_control = product_control.model_copy(update={"decision": product_action_disclosure.value})
                except ValueError:
                    product_control = ScopedControlAccessBrowserProjection(actorId=access.account_id, workspaceId=workspace_id,
                        resourceId=item.id, action=action, field=None, relationship=None, decision="unavailable",
                        resourceRevision=None, workflowRevision=None, permittedWorkflowDestinations=[])
                controls.append(product_control)
        if isinstance(item, StoryPlanningIntentServerRecord):
            if proposed is not None:
                if (proposed.story_id != item.id or proposed.sprint_id != sprint_id):
                    _unavailable("Proposed Story relationship unavailable")
                relationship = self._read_decision(session, access, scope, read_action, "story", item.id,
                                                   relationship="sprint")
                if relationship != AccessDecisionServerCategory.ALLOWED:
                    if relationship == AccessDecisionServerCategory.DENIED:
                        return None
                    _unavailable("Proposed Story relationship disclosure unavailable")
                eligibility = self._read_decision(session, access, scope, "proposal_eligibility_read", "story", item.id)
                eligible = is_open if eligibility == AccessDecisionServerCategory.ALLOWED else None
                if self._read_decision(session, access, scope, read_action, "story", item.id,
                                       field="proposal") == AccessDecisionServerCategory.ALLOWED:
                    result["proposal"] = {"proposalId": proposed.proposal_id, "storyId": item.id,
                        "projectId": project_id, "sprintId": sprint_id, "revision": proposed.revision,
                        "eligible": eligible}
                admission = control("story_admit")
                if eligible is not True and admission.decision == "allowed":
                    admission = admission.model_copy(update={"decision": "unavailable"})
                controls.append(admission)
                for action_field in (None, "workKey", "title", "description", "completionCriteria"):
                    controls.append(control("delivery_task_create", action_field))
                result["controls"] = controls
                return cast(WorkItemTransportProjection, result)
            if self._read_decision(session, access, scope, "delivery_work_read", "story", item.id,
                                   relationship="sprint") == AccessDecisionServerCategory.ALLOWED:
                result["admissions"] = [{"storyId": item.id, "projectId": project_id, "sprintId": sprint_id}]
            manager = self._participant("sprint", SprintPlanningAndDeliveryExecutionDataAccessManager)
            existing_proposal = manager.readProposal(session, story_id=item.id)
            if (existing_proposal is not None and existing_proposal.sprint_id == sprint_id
                    and all(self._read_decision(session, access, scope, "proposal_work_read", "story", item.id,
                                                field=field) == AccessDecisionServerCategory.ALLOWED
                            for field in (None, "proposal"))):
                result["proposal"] = {"proposalId": existing_proposal.proposal_id, "storyId": item.id,
                    "projectId": project_id, "sprintId": sprint_id, "revision": existing_proposal.revision,
                    "eligible": False}
            controls.append(control("story_remove"))
            if is_open:
                revision_basis = self._authorized_content.membershipRevisionBasis(session, access,
                    workspace_id=workspace_id, project_id=project_id, sprint_id=sprint_id,
                    story_id=item.id, action="story_remove")
                if revision_basis is not None:
                    result["membershipRevisions"] = revision_basis
            for action_field in (None, "workKey", "title", "description", "completionCriteria"):
                controls.append(control("delivery_task_create", action_field))
            if self._read_decision(session, access, scope, "delivery_work_read", "story", item.id,
                                   field="derivedTaskPoints") == AccessDecisionServerCategory.ALLOWED:
                page = manager.readAdmittedWork(session, actor_id=access.account_id, session_id=access.session_id,
                    workspace_id=workspace_id, project_id=project_id, sprint_id=sprint_id, collection="board_tasks")
                inputs = [entry for entry in page.point_inputs if entry.story_id == item.id]
                points, count, complete = (_point_total(inputs) if self._require_estimate_disclosure(
                    session, access, workspace_id, project_id, inputs) else (None, 0, False))
                result["derivedTaskPoints"] = DerivedTaskPointTotalBrowserValue(points=points, unestimatedTaskCount=count, complete=complete)
        else:
            movement = self._project_task_eligibility(session, workspace_id, project_id, sprint_id,
                                                       item, membership, rules, access)
            if "workflowStatus" not in result and movement.decision == "allowed":
                movement = movement.model_copy(update={"decision": "unavailable", "permittedWorkflowDestinations": []})
            controls.append(movement)
            for field in ("workflowStatus", "completionPercentage"):
                projected = control("task_execution", field)
                if movement.decision != "allowed" and projected.decision == "allowed":
                    projected = projected.model_copy(update={"decision": "unavailable", "permittedWorkflowDestinations": []})
                controls.append(projected)
            for action, action_fields in (("task_estimate", (None, "taskPoints")), ("set_blocker", (None,)),
                    ("delivery_task_content", (None, "title", "description", "completionCriteria")),
                    ("resolve_blocker", (None,)), ("handoff", (None,)), ("managed_owner", (None,)),
                    ("accept_handoff", (None,)), ("refuse_handoff", (None,)), ("comment_create", (None,))):
                controls.extend(control(action, field) for field in action_fields)
        result["controls"] = controls
        return cast(WorkItemTransportProjection, result)

    def projectTaskEligibility(
        self,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task: TaskDeliveryExecutionServerRecord,
        membership: SprintTaskMembershipServerRecord | None,
        rules: object | None,
        access: AdmittedRequestContext,
    ) -> ScopedControlAccessBrowserProjection:
        self._workspace(access, workspace_id)
        return self._persistence.runReadOnly(lambda session: self._project_task_eligibility(
            session, workspace_id, project_id, sprint_id, task, membership, rules, access))

    def _project_task_eligibility(
        self, session: Session, workspace_id: str, project_id: str, sprint_id: str,
        task: TaskDeliveryExecutionServerRecord, membership: SprintTaskMembershipServerRecord | None,
        rules: object | None, access: AdmittedRequestContext,
    ) -> ScopedControlAccessBrowserProjection:
        unavailable = ScopedControlAccessBrowserProjection(actorId=access.account_id, workspaceId=workspace_id,
            resourceId=task.id, action="task_execution", field=None, relationship=None, decision="unavailable",
            resourceRevision=None, workflowRevision=None, permittedWorkflowDestinations=[])
        self._authorize_project(session, access, workspace_id, project_id)
        manager = self._participant("sprint", SprintPlanningAndDeliveryExecutionDataAccessManager)
        product = self._participant("product", ProductHierarchyAndOwnershipDataAccessManager)
        participation = self._participant("participation", ProjectAndTeamParticipationDataAccessManager)
        try:
            selected_sprint = manager.readCapacitySprint(session, workspace_id=workspace_id,
                project_id=project_id, sprint_id=sprint_id)
        except NoResultFound:
            return unavailable
        if (selected_sprint.start_date > self._delivery_date() or selected_sprint.lifecycle.state not in
                (SprintLifecycleServerCategory.DRAFT, SprintLifecycleServerCategory.PLANNED, SprintLifecycleServerCategory.ACTIVE)):
            return unavailable
        if not self._require_sprint_disclosure(session, access, selected_sprint):
            return unavailable
        if (membership is None or membership.sprint_id != sprint_id or membership.task_id != task.id
                or membership.story_id != task.story_id or membership.removed_at_utc is not None
                or manager.readCurrentTaskMembership(session, workspace_id=workspace_id, project_id=project_id,
                                                     sprint_id=sprint_id, task_id=task.id) != membership):
            return unavailable
        current = product.readInspectionObject(session, workspace_id=workspace_id, object_type="task",
            object_id=task.id, product_id=None, project_id=project_id, sprint_id=sprint_id)
        current_rules = participation.readWorkflowRules(session, workspace_id=workspace_id, project_id=project_id)
        if current != task or not isinstance(rules, WorkflowRulesSnapshot) or rules != current_rules:
            return unavailable
        scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
        for action, field in (("delivery_work_read", "revision"), ("delivery_work_read", "workflowStatus"),
                              ("task_execution", "workflowStatus")):
            if self._read_decision(session, access, scope, action, "task", task.id, field=field) != AccessDecisionServerCategory.ALLOWED:
                return unavailable
        try:
            return self._authorization.projectControl(session, scope=scope, principal_id=access.account_id,
                action="task_execution", resource_kind="task", resource_id=task.id, resource_revision=task.revision)
        except ValueError:
            return unavailable

    def saveContent(
        self,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        body: object,
        access: AdmittedRequestContext,
    ) -> object:
        self._workspace(access, workspace_id)
        if not isinstance(body, dict):
            raise HTTPException(422, "Invalid Task content")
        _validate_task_write_body(_TASK_CONTENT, body)
        return self.commitTaskWrite(TaskWriteIntent("content", workspace_id, project_id, sprint_id, task_id, body), access)

    def createTask(
        self,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        story_id: str,
        body: object,
        access: AdmittedRequestContext,
    ) -> object:
        self._workspace(access, workspace_id)
        if not isinstance(body, dict):
            raise HTTPException(422, "Invalid Task creation")
        _validate_task_write_body(_TASK_CREATE, body)
        return self.commitTaskWrite(TaskWriteIntent("create", workspace_id, project_id, sprint_id, story_id, body), access)

    def buildCreatedTaskResult(
        self,
        project_id: str,
        sprint_id: str,
        story_id: str,
        task: TaskDeliveryExecutionServerRecord,
        membership: SprintTaskMembershipServerRecord | None,
    ) -> TaskCreateTransportResponse:
        if task.story_id != story_id:
            raise ValueError("Created Task does not retain its Story parent")
        if membership is not None and (
            membership.sprint_id != sprint_id
            or membership.story_id != story_id
            or membership.task_id != task.id
        ):
            raise ValueError("Created Task membership does not match its scope")
        if not task.id or task.revision < 0 or (membership is not None and membership.revision < 0):
            raise ValueError("Created Task or membership revision is invalid")
        result: TaskCreateTransportResponse = {
            "taskId": task.id,
            "storyId": story_id,
            "projectId": project_id,
            "sprintId": sprint_id,
            "revision": task.revision,
            "membership": None,
        }
        if membership is not None:
            result["membership"] = {
                "taskId": membership.task_id,
                "storyId": membership.story_id,
                "sprintId": membership.sprint_id,
                "revision": membership.revision,
            }
        return result

    def saveTaskEstimate(
        self,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        body: object,
        access: AdmittedRequestContext,
    ) -> object:
        self._workspace(access, workspace_id)
        if not isinstance(body, dict):
            raise HTTPException(422, "Invalid Task estimate")
        _validate_task_write_body(_TASK_ESTIMATE, body)
        return self.commitTaskWrite(TaskWriteIntent("estimate", workspace_id, project_id, sprint_id, task_id, body), access)

    #  Each registered Task-write route has its own operation.
    def handleTaskWrite(
        self,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        request: Request,
        body: dict[str, JsonValue],
        access: AdmittedRequestContext,
    ) -> object:
        _check_path(
            request,
            workspace_id=workspace_id,
            project_id=project_id,
            sprint_id=sprint_id,
        )
        self._workspace(access, workspace_id)
        path = _route_path(request)
        if path == _TASK_CONTENT and request.method == "PATCH":
            _validate_task_write_body(path, body)
            return self.saveContent(
                workspace_id, project_id, sprint_id, _path_value(request, "task_id"), body, access
            )
        if path == _TASK_CREATE and request.method == "POST":
            _validate_task_write_body(path, body)
            return self.createTask(
                workspace_id, project_id, sprint_id, _path_value(request, "story_id"), body, access
            )
        if path == _TASK_ESTIMATE and request.method == "PUT":
            _validate_task_write_body(path, body)
            return self.saveTaskEstimate(
                workspace_id, project_id, sprint_id, _path_value(request, "task_id"), body, access
            )
        raise HTTPException(status_code=405, detail="Unsupported Task write")

    def commitTaskWrite(self, intent: object, access: AdmittedRequestContext) -> object:
        if not isinstance(intent, TaskWriteIntent):
            raise HTTPException(422, "Invalid Task write intent")
        workspace_id, project_id, sprint_id = intent.workspace_id, intent.project_id, intent.sprint_id
        if any(not value or value != value.strip() for value in (workspace_id, project_id, sprint_id, intent.target_id)):
            raise HTTPException(422, "Invalid Task write scope")
        path = {"create": _TASK_CREATE, "content": _TASK_CONTENT, "estimate": _TASK_ESTIMATE}.get(intent.action)
        if path is None:
            raise HTTPException(422, "Invalid Task write action")
        _validate_task_write_body(path, intent.body)

        def write(session: Session) -> dict[str, JsonValue]:
            self._authorize_project(session, access, workspace_id, project_id)
            manager = self._participant("sprint", SprintPlanningAndDeliveryExecutionDataAccessManager)
            product = self._participant("product", ProductHierarchyAndOwnershipDataAccessManager)
            activity = self._participant("work_activity", WorkMessagesAndActivityDataAccessManager)
            outbox = self._participant("outbox", LiveInvalidationOutboxDataAccessManager)
            try:
                sprint = manager.readCapacitySprint(session, workspace_id=workspace_id, project_id=project_id, sprint_id=sprint_id)
            except NoResultFound as exc:
                raise HTTPException(404, "Sprint not found") from exc
            if sprint.start_date > self._delivery_date() or sprint.lifecycle.state not in (
                    SprintLifecycleServerCategory.DRAFT, SprintLifecycleServerCategory.PLANNED, SprintLifecycleServerCategory.ACTIVE):
                raise HTTPException(409, "Sprint is not open for Task changes")
            if not self._require_sprint_disclosure(session, access, sprint):
                raise HTTPException(403, "Sprint disclosure denied")
            scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
            kind: Literal["story", "task"] = "story" if intent.action == "create" else "task"
            target = product.readObject(session, workspace_id=workspace_id, object_type=kind, object_id=intent.target_id,
                product_id=None, project_id=project_id, sprint_id=sprint_id)
            if not isinstance(target, (StoryPlanningIntentServerRecord, TaskDeliveryExecutionServerRecord)):
                raise HTTPException(404, "Task or Story not found")
            story_id = target.id if isinstance(target, StoryPlanningIntentServerRecord) else target.story_id
            story = product.readObject(session, workspace_id=workspace_id, object_type="story", object_id=story_id,
                product_id=None, project_id=project_id, sprint_id=sprint_id)
            if not isinstance(story, StoryPlanningIntentServerRecord):
                raise HTTPException(503, "Task parent unavailable")
            admitted_story = product.readInspectionObject(session, workspace_id=workspace_id, object_type="story",
                object_id=story.id, product_id=None, project_id=project_id, sprint_id=sprint_id)
            proposal = manager.readProposal(session, story_id=story.id)
            proposed_here = proposal is not None and proposal.sprint_id == sprint_id
            if admitted_story is None and not proposed_here:
                raise HTTPException(403, "Story is not admitted or proposed in this Sprint")
            if isinstance(target, TaskDeliveryExecutionServerRecord):
                task_membership = manager.readCurrentTaskMembership(session, workspace_id=workspace_id,
                    project_id=project_id, sprint_id=sprint_id, task_id=target.id)
                if task_membership is None and not proposed_here:
                    raise HTTPException(403, "Task is not in this Sprint")
            else:
                task_membership = None
            read_action = ("delivery_work_read" if (admitted_story is not None and
                (isinstance(target, StoryPlanningIntentServerRecord) or task_membership is not None))
                else ("proposal_inspection_read" if kind == "story" else "proposal_work_read"))
            for field in (None, "id", "revision"):
                decision = self._read_decision(session, access, scope, read_action, kind, target.id, field=field)
                if decision != AccessDecisionServerCategory.ALLOWED:
                    raise HTTPException(403 if decision == AccessDecisionServerCategory.DENIED else 503,
                                        "Task source disclosure unavailable")
            action = {"create": "delivery_task_create", "content": "delivery_task_content", "estimate": "task_estimate"}[intent.action]
            fields: list[str | None] = [None]
            if intent.action == "estimate":
                fields.append("taskPoints")
            else:
                fields.extend(cast(dict[str, str], intent.body["fields"]).keys())
            for field in fields:
                decision = self._read_decision(session, access, scope, action, kind, target.id, field=field)
                if decision != AccessDecisionServerCategory.ALLOWED:
                    raise HTTPException(403 if decision == AccessDecisionServerCategory.DENIED else 503,
                                        "Task action denied or unavailable")
                if intent.action == "content" and field is not None:
                    disclosure = self._read_decision(session, access, scope, read_action, kind, target.id, field=field)
                    if disclosure != AccessDecisionServerCategory.ALLOWED:
                        raise HTTPException(403 if disclosure == AccessDecisionServerCategory.DENIED else 503,
                                            "Task field disclosure denied or unavailable")
            expected_key = "expectedStoryRevision" if intent.action == "create" else "expectedRevision"
            expected = int(cast(int, intent.body[expected_key]))
            if target.revision != expected or expected >= (1 << 53) - 1:
                raise HTTPException(409, "Task or Story revision changed")
            now = datetime.now(timezone.utc)
            record_activity: CanonicalWorkActivityServerRecord
            affected_scopes: set[tuple[str, str]] = {(project_id, sprint_id)}
            try:
                if intent.action == "create":
                    request_body = cast(TaskCreateTransportRequest, intent.body)
                    task = product.createTask(session, story_id=story.id,
                        fields=task_create_persistence_fields(request_body), expected_story_revision=expected)
                    new_membership = None
                    if admitted_story is not None:
                        new_membership = manager.saveTaskMembership(session, membership=SprintTaskMembershipServerRecord(
                            sprint_id=sprint_id, task_id=task.id, story_id=story.id, admitted_at_utc=now,
                            removed_at_utc=None, revision=0))
                        evidence = self._participant("evidence", DeliveryEvidenceAndReportingDataAccessManager)
                        evidence.recordScopeEvent(session, event=SprintScopeChangeEvidenceServerRecord(
                            sprint_id=sprint_id, event_kind="task_admitted", story_id=story.id, task_id=task.id,
                            previous_points=None, new_points=None, actor_id=access.account_id, recorded_at_utc=now))
                    created = self.buildCreatedTaskResult(project_id, sprint_id, story.id, task, new_membership)
                    result: dict[str, JsonValue] = cast(dict[str, JsonValue], dict(created))
                    record_activity = CanonicalWorkActivityServerRecord(str(uuid4()), "task", task.id, access.account_id,
                        "Task created", None, {"title": task.title, "description": task.description,
                            "completion_criteria": task.completion_criteria}, now)
                elif intent.action == "content":
                    assert isinstance(target, TaskDeliveryExecutionServerRecord)
                    fields_body = cast(TaskContentTransportRequest, intent.body)["fields"]
                    persistence_fields = task_content_persistence_fields(fields_body)
                    before = {key: cast(JsonValue, getattr(target, key)) for key in persistence_fields}
                    task = product.saveTaskContent(session, workspace_id=workspace_id, project_id=project_id,
                        sprint_id=sprint_id, task_id=target.id, fields=persistence_fields, expected_revision=expected)
                    record_activity = CanonicalWorkActivityServerRecord(str(uuid4()), "task", task.id, access.account_id,
                        "Task content updated", before, dict(persistence_fields), now)
                    result = {"taskId": task.id, "projectId": project_id, "sprintId": sprint_id,
                              "changedFields": cast(JsonValue, dict(fields_body)), "revision": task.revision,
                              "activityId": record_activity.id}
                    affected_scopes.update((pid, membership.sprint_id) for pid, membership in
                        manager.readTaskActiveMembershipScopes(session, workspace_id=workspace_id, task_id=task.id))
                else:
                    assert isinstance(target, TaskDeliveryExecutionServerRecord)
                    active = manager.readTaskActiveMembershipScopes(session, workspace_id=workspace_id, task_id=target.id)
                    for affected_project, membership in active:
                        self._authorize_project(session, access, workspace_id, affected_project)
                        affected_scope = SecurityResourceScopeServerValue(workspace_id, "project", affected_project)
                        for field in (None, "taskPoints"):
                            decision = self._read_decision(session, access, affected_scope, "task_estimate", "task", target.id, field=field)
                            if decision != AccessDecisionServerCategory.ALLOWED:
                                raise HTTPException(403 if decision == AccessDecisionServerCategory.DENIED else 503,
                                                    "Affected Task estimate authority unavailable")
                    value = intent.body["points"]
                    new_points = float(cast(float, value)) if value is not None else None
                    task, previous = product.saveTaskPoints(session, task_id=target.id, points=new_points, expected_revision=expected)
                    for affected_project, membership in active:
                        self._task_execution.recordEstimateScopeEvidence(session, SprintScopeChangeEvidenceServerRecord(
                            sprint_id=membership.sprint_id, event_kind="task_estimate_changed", story_id=story.id,
                            task_id=task.id, previous_points=previous, new_points=new_points,
                            actor_id=access.account_id, recorded_at_utc=now))
                        affected_scopes.add((affected_project, membership.sprint_id))
                    record_activity = CanonicalWorkActivityServerRecord(str(uuid4()), "task", task.id, access.account_id,
                        "Task estimate updated", {"story_points": previous}, {"story_points": new_points}, now)
                    result = {"taskId": task.id, "projectId": project_id, "sprintId": sprint_id,
                              "points": task.story_points, "revision": task.revision}
            except (LookupError, RuntimeError) as exc:
                raise HTTPException(409, "Task or Story changed during the write") from exc
            activity.recordActivity(session, record_activity)
            cue_kind, cue_scope = product_content_invalidation(story.product_id, "task", task.id, story.id)
            outbox.recordCue(session, InvalidationCueInput(workspace_id, cue_scope, cue_kind))
            for affected_project, affected_sprint in sorted(affected_scopes):
                cue_kind, cue_scope = sprint_invalidation(affected_project, affected_sprint)
                outbox.recordCue(session, InvalidationCueInput(workspace_id, cue_scope, cue_kind))
            return result

        return self._persistence.runTransaction(write)

    def _commit_membership(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        wire: dict[str, JsonValue],
        operation_id: str,
        access: AdmittedRequestContext,
        expected_envelope: RecoverableCommandEnvelopeServerValue | None = None,
        expected_digest: str | None = None,
    ) -> CommittedStoryMembershipChangeServerAggregate | StoryMembershipTransportReceipt:
        outcomes = self._participant("outcomes", OperationOutcomeService)

        def transaction(session: Session) -> CommittedStoryMembershipChangeServerAggregate | StoryMembershipTransportReceipt:
            envelope, digest, existing = outcomes.validateEnvelope(
                session, request, operation_id, wire
            )
            if expected_envelope is not None and envelope != expected_envelope:
                raise HTTPException(status_code=409, detail="Operation envelope mismatch")
            if expected_digest is not None and not hmac.compare_digest(
                digest, expected_digest
            ):
                raise HTTPException(status_code=409, detail="Operation intent mismatch")
            expected_kind = (
                "story.membership.admit"
                if _route_path(request) == _ADMISSION
                else "story.membership.remove"
            )
            story_id = envelope.intent.get("storyId")
            if (
                envelope.operation_kind != expected_kind
                or set(envelope.intent) != {"storyId"}
                or not isinstance(story_id, str)
                or not story_id
                or story_id != story_id.strip()
            ):
                raise HTTPException(status_code=422, detail="Invalid Story membership intent")
            revision_types = {
                "story", "sprint", "task", "story_proposal",
                "sprint_story_membership", "sprint_task_membership",
            }
            if any(
                revision.resource_type not in revision_types
                or not revision.resource_id
                or revision.resource_id != revision.resource_id.strip()
                or revision.revision < 0
                for revision in envelope.expected_revisions
            ):
                raise HTTPException(status_code=422, detail="Invalid membership revisions")
            if expected_kind == "story.membership.admit":
                revision_keys = {
                    (revision.resource_type, revision.resource_id)
                    for revision in envelope.expected_revisions
                }
                if not {("story", story_id), ("sprint", sprint_id)} <= revision_keys:
                    raise HTTPException(status_code=422, detail="Admission revisions required")
            self._authorize_project(session, access, workspace_id, project_id)
            if existing is not None:
                replay_decision = self._authorization.authorizeGenericRecovery(session, access, workspace_id,
                    expected_kind, operation_id)
                if (replay_decision.principal_id != access.account_id or replay_decision.workspace_id != workspace_id
                        or replay_decision.action != f"operation_recovery:{expected_kind}"
                        or replay_decision.resource_kind != "operation_outcome" or replay_decision.resource_id != operation_id
                        or replay_decision.field is not None or replay_decision.relationship is not None or replay_decision.restrictions):
                    _unavailable("Membership recovery authorization unavailable")
                if replay_decision.decision != AccessDecisionServerCategory.ALLOWED:
                    raise HTTPException(403 if replay_decision.decision == AccessDecisionServerCategory.DENIED else 503,
                                        detail="Membership recovery denied or unavailable")
                if existing.state == "rejected" and existing.receipt is None:
                    raise HTTPException(409, detail="Membership command was rejected")
                if existing.state != "confirmed" or existing.receipt is None:
                    _unavailable("Membership outcome unavailable")
                try:
                    receipt = _MEMBERSHIP_RECEIPT_ADAPTER.validate_python(existing.receipt, strict=True)
                except ValidationError as exc:
                    raise HTTPException(503, detail="Membership receipt unavailable") from exc
                ids = receipt["taskIds"]
                memberships = receipt["taskMemberships"]
                if (receipt != existing.receipt or receipt["operationId"] != operation_id
                        or receipt["sprintId"] != sprint_id or receipt["storyId"] != story_id
                        or len(set(ids)) != len(ids) or any(not value or value != value.strip() for value in ids)
                        or len(memberships) != len(ids)
                        or {entry["taskId"] for entry in memberships} != set(ids)
                        or receipt["storyMembershipRevision"] < 0
                        or any(entry["revision"] < 0 for entry in memberships)):
                    _unavailable("Membership receipt does not match its original command")
                return receipt
            self._project_decision(session, access, workspace_id, project_id, "sprint_plan")
            manager = self._participant("sprint", SprintPlanningAndDeliveryExecutionDataAccessManager)
            try:
                sprint = manager.readCapacitySprint(session, workspace_id=workspace_id, project_id=project_id, sprint_id=sprint_id)
                basis = manager.readStoryMembershipBasis(session, workspace_id=workspace_id, project_id=project_id,
                                                        sprint_id=sprint_id, story_id=story_id)
            except NoResultFound as exc:
                raise HTTPException(404, detail="Sprint or Story not found") from exc
            if (sprint.start_date > self._delivery_date() or sprint.lifecycle.state not in
                    (SprintLifecycleServerCategory.DRAFT, SprintLifecycleServerCategory.PLANNED, SprintLifecycleServerCategory.ACTIVE)):
                raise HTTPException(409, detail="Sprint is not open")
            if not self._require_sprint_disclosure(session, access, sprint):
                raise HTTPException(403, detail="Sprint disclosure denied")
            scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
            action = "story_admit" if expected_kind == "story.membership.admit" else "story_remove"
            for required_action in (action, "proposal_plan_source"):
                decision = self._read_decision(session, access, scope, required_action, "story", story_id)
                if decision != AccessDecisionServerCategory.ALLOWED:
                    raise HTTPException(403 if decision == AccessDecisionServerCategory.DENIED else 503,
                                        detail="Story membership authority unavailable")
            revisions = {(v.resource_type, v.resource_id): v.revision for v in envelope.expected_revisions}
            if revisions.get(("story", story_id)) != basis.story.revision or revisions.get(("sprint", sprint_id)) != sprint.revision:
                raise HTTPException(409, detail="Story or Sprint revision changed")
            if basis.story.revision >= (1 << 53) - 1:
                raise HTTPException(409, detail="Story revision unavailable")
            proposal = manager.readProposal(session, story_id=story_id)
            if expected_kind == "story.membership.admit" and (proposal is None or proposal.sprint_id != sprint_id):
                raise HTTPException(409, detail="Story is no longer proposed to this Sprint")
            proposal_id = proposal.proposal_id if proposal else None
            proposal_revision = proposal.revision if proposal else None
            if proposal is not None and revisions.get(("story_proposal", proposal.proposal_id)) != proposal.revision:
                raise HTTPException(409, detail="Proposal revision changed")
            if proposal is None and any(kind == "story_proposal" for kind, _ in revisions):
                raise HTTPException(409, detail="Proposal changed")
            task_by_id = {task.id: task for task in basis.tasks}
            previous_tasks = {membership.task_id: membership for membership in basis.task_memberships}
            if len(task_by_id) != len(basis.tasks) or any(task_id not in task_by_id for task_id in previous_tasks):
                _unavailable("Story Task membership basis unavailable")
            supported: dict[tuple[str, str], int] = {
                ("story", story_id): basis.story.revision, ("sprint", sprint_id): sprint.revision,
            }
            supported.update({("task", task.id): task.revision for task in basis.tasks})
            if proposal is not None:
                supported[("story_proposal", proposal.proposal_id)] = proposal.revision
            if basis.story_membership is not None:
                supported[("sprint_story_membership", membership_revision_resource_id(sprint_id, story_id))] = basis.story_membership.revision
            for membership in basis.task_memberships:
                supported[("sprint_task_membership", membership_revision_resource_id(sprint_id, membership.task_id))] = membership.revision
            if any(key not in supported or supported[key] != value for key, value in revisions.items()):
                raise HTTPException(409, detail="Membership revision scope changed")
            if any(revisions.get(("task", task.id)) != task.revision for task in basis.tasks):
                raise HTTPException(409, detail="Story Task revision basis changed")
            now = datetime.now(timezone.utc)
            admitting = expected_kind == "story.membership.admit"
            if admitting:
                if basis.other_open_sprint_ids or (basis.story_membership is not None and basis.story_membership.removed_at_utc is None):
                    raise HTTPException(409, detail="Story already belongs to an open Sprint")
                if any(m.removed_at_utc is None for m in basis.task_memberships):
                    raise HTTPException(409, detail="Task membership is already active")
                story_membership = SprintStoryMembershipServerRecord(sprint_id, story_id, now, None,
                    0 if basis.story_membership is None else basis.story_membership.revision + 1)
                task_memberships = tuple(SprintTaskMembershipServerRecord(sprint_id, task.id, story_id, now, None,
                    0 if task.id not in previous_tasks else previous_tasks[task.id].revision + 1) for task in basis.tasks)
                effect_action: Literal["delete", "retain"] = "delete" if proposal is not None and proposal.sprint_id == sprint_id else "retain"
                effect = AdmissionProposalEffect(effect_action, proposal_id, proposal_revision, None)
            else:
                if basis.story_membership is None or basis.story_membership.removed_at_utc is not None:
                    raise HTTPException(409, detail="Story membership is no longer active")
                story_membership = basis.story_membership
                task_memberships = tuple(m for m in basis.task_memberships if m.removed_at_utc is None)
                for membership in task_memberships:
                    task = task_by_id[membership.task_id]
                    if task.owner_id is not None:
                        decision = self._read_decision(session, access, scope, "managed_owner", "task", task.id)
                        if decision != AccessDecisionServerCategory.ALLOWED:
                            raise HTTPException(403 if decision == AccessDecisionServerCategory.DENIED else 503,
                                                detail="Task assignment clearing authority unavailable")
                replacement = (CurrentStoryProposalServerRecord(str(uuid4()), story_id, sprint_id,
                    access.account_id, now, 0) if proposal is None else None)
                effect = AdmissionProposalEffect("replace" if replacement else "retain", proposal_id, proposal_revision, replacement)
            try:
                changed = manager.saveMembership(session, change=StoryMembershipChange(
                    "admit" if admitting else "remove", story_membership, task_memberships,
                    envelope.expected_revisions, effect, access.account_id, now))
            except (RuntimeError, ValueError) as exc:
                raise HTTPException(409, detail="Membership or related revision changed") from exc
            evidence = self._participant("evidence", DeliveryEvidenceAndReportingDataAccessManager)
            events = [evidence.recordScopeEvent(session, event=SprintScopeChangeEvidenceServerRecord(
                sprint_id=sprint_id, event_kind="story_admitted" if admitting else "story_removed", story_id=story_id,
                task_id=None, previous_points=None, new_points=None, actor_id=access.account_id, recorded_at_utc=now))]
            for membership in changed.task_memberships:
                task = task_by_id[membership.task_id]
                events.append(evidence.recordScopeEvent(session, event=SprintScopeChangeEvidenceServerRecord(
                    sprint_id=sprint_id, event_kind="task_admitted" if admitting else "task_removed", story_id=story_id,
                    task_id=task.id, previous_points=None if admitting else task.story_points,
                    new_points=task.story_points if admitting else None, actor_id=access.account_id, recorded_at_utc=now)))
            outbox = self._participant("outbox", LiveInvalidationOutboxDataAccessManager)
            cue_kind, cue_scope = sprint_membership_invalidation(project_id, sprint_id)
            cue = outbox.recordCue(session, InvalidationCueInput(workspace_id, cue_scope, cue_kind))
            if changed.proposal_effect is not None:
                former = (project_id, sprint_id) if proposal is not None and proposal.sprint_id == sprint_id else None
                new = (project_id, sprint_id) if changed.current_proposal is not None and changed.current_proposal.sprint_id == sprint_id else None
                for kind, mapping in proposal_invalidations(basis.story.product_id, story_id, former, new):
                    outbox.recordCue(session, InvalidationCueInput(workspace_id, mapping, kind))
            effect_result = changed.proposal_effect
            new_receipt: dict[str, JsonValue] = {"operationId": operation_id, "sprintId": sprint_id, "storyId": story_id,
                "taskIds": [membership.task_id for membership in changed.task_memberships],
                "storyMembershipRevision": changed.story_membership.revision,
                "taskMemberships": [{"taskId": m.task_id, "revision": m.revision} for m in changed.task_memberships],
                "proposalEffect": None if effect_result is None else {"proposalId": effect_result.proposal_id,
                    "formerSprintId": effect_result.former_sprint_id, "sprintId": effect_result.sprint_id,
                    "revision": effect_result.revision},
                "clearedAssignments": [{"taskId": c.task_id, "previousOwnerId": c.previous_owner_id,
                    "taskRevision": c.task_revision} for c in changed.cleared_assignments],
                "scopeEventIds": [event.id for event in events]}
            stored = outcomes.storeReceipt(session, request, operation_id, wire, "confirmed", new_receipt)
            if stored.state != "confirmed" or stored.receipt != new_receipt:
                raise HTTPException(409, detail="Membership outcome changed")
            recovery = self._authorization.authorizeGenericRecovery(session, access, workspace_id, expected_kind, operation_id)
            if (recovery.principal_id != access.account_id or recovery.workspace_id != workspace_id
                    or recovery.resource_kind != "operation_outcome" or recovery.resource_id != operation_id
                    or recovery.action != f"operation_recovery:{expected_kind}" or recovery.field is not None
                    or recovery.relationship is not None or recovery.restrictions
                    or recovery.decision != AccessDecisionServerCategory.ALLOWED):
                raise HTTPException(403 if recovery.decision == AccessDecisionServerCategory.DENIED else 503,
                                    detail="Membership recovery authority unavailable")
            aggregate = CommittedStoryMembershipChangeServerAggregate(changed.story_membership, changed.task_memberships,
                changed.affected_proposal, changed.proposal_effect, changed.cleared_assignments, tuple(events), cue, stored)
            self.buildAdmissionResult(aggregate)
            return aggregate

        return self._persistence.runTransaction(transaction)

    def _membership_request(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        body: dict[str, JsonValue],
        expected_path: str,
    ) -> StoryMembershipTransportReceipt:
        if request.method != "POST":
            raise HTTPException(status_code=405, detail="Method not allowed")
        if _route_path(request) != expected_path:
            raise HTTPException(status_code=400, detail="Membership route mismatch")
        _check_path(
            request,
            workspace_id=workspace_id,
            project_id=project_id,
            sprint_id=sprint_id,
        )
        access = self._admit(request, workspace_id)
        operation_id = _single_header(request, "Idempotency-Key")
        change = self._commit_membership(
            request, workspace_id, project_id, sprint_id, body, operation_id, access
        )
        return change if isinstance(change, dict) else self.buildAdmissionResult(change)

    def admitStory(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        body: dict[str, JsonValue],
    ) -> StoryMembershipTransportReceipt:
        return self._membership_request(
            request, workspace_id, project_id, sprint_id, body, _ADMISSION
        )

    #  The declared receipt is derived from committed identities.
    @staticmethod
    def buildAdmissionResult(
        change: CommittedStoryMembershipChangeServerAggregate,
    ) -> StoryMembershipTransportReceipt:
        story = change.story_membership
        if story.revision < 0:
            raise ValueError("Invalid Story membership revision")
        seen: set[str] = set()
        task_ids: list[str] = []
        for membership in change.task_memberships:
            if (
                membership.sprint_id != story.sprint_id
                or membership.story_id != story.story_id
                or membership.task_id in seen
                or membership.revision < 0
            ):
                raise ValueError("Membership aggregate contains inconsistent Tasks")
            seen.add(membership.task_id)
            task_ids.append(membership.task_id)
        event_ids: list[str] = []
        for event in change.scope_events:
            if (
                event.id is None or not event.id or event.id in event_ids
                or event.sprint_id != story.sprint_id
                or (event.story_id is not None and event.story_id != story.story_id)
                or (event.task_id is not None and event.task_id not in seen)
            ):
                raise ValueError("Membership aggregate contains inconsistent scope events")
            event_ids.append(event.id)

        cleared_tasks: set[str] = set()
        for assignment in change.cleared_assignments:
            if (
                assignment.task_id not in seen or assignment.task_id in cleared_tasks
                or not assignment.previous_owner_id or assignment.task_revision < 0
            ):
                raise ValueError("Membership aggregate contains inconsistent assignments")
            cleared_tasks.add(assignment.task_id)

        effect = change.proposal_effect
        proposal = change.affected_proposal
        if effect is None:
            if proposal is not None:
                raise ValueError("Membership proposal effect is missing")
        elif (
            not effect.proposal_id or effect.revision < 0
            or (effect.sprint_id is None) != (proposal is None)
            or (proposal is not None and (
                proposal.story_id != story.story_id
                or proposal.proposal_id != effect.proposal_id
                or proposal.sprint_id != effect.sprint_id
                or proposal.revision != effect.revision
            ))
        ):
            raise ValueError("Membership aggregate contains an inconsistent proposal")

        receipt: StoryMembershipTransportReceipt = {
            "operationId": change.outcome.operation_id,
            "sprintId": story.sprint_id,
            "storyId": story.story_id,
            "taskIds": task_ids,
            "storyMembershipRevision": story.revision,
            "taskMemberships": [
                {"taskId": membership.task_id, "revision": membership.revision}
                for membership in change.task_memberships
            ],
            "proposalEffect": None if effect is None else {
                "proposalId": effect.proposal_id,
                "formerSprintId": effect.former_sprint_id,
                "sprintId": effect.sprint_id,
                "revision": effect.revision,
            },
            "clearedAssignments": [
                {
                    "taskId": assignment.task_id,
                    "previousOwnerId": assignment.previous_owner_id,
                    "taskRevision": assignment.task_revision,
                }
                for assignment in change.cleared_assignments
            ],
            "scopeEventIds": event_ids,
        }
        if receipt != change.outcome.receipt:
            raise ValueError("Membership outcome and receipt do not match")
        return receipt

    def removeStory(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        body: dict[str, JsonValue],
    ) -> StoryMembershipTransportReceipt:
        return self.removeFromSprint(request, workspace_id, project_id, sprint_id, body)

    def removeFromSprint(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        body: dict[str, JsonValue],
    ) -> StoryMembershipTransportReceipt:
        return self._membership_request(
            request, workspace_id, project_id, sprint_id, body, _REMOVAL
        )

    #  Admission and removal share the original command envelope.
    def handleStoryMembership(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        body: dict[str, JsonValue],
    ) -> StoryMembershipTransportReceipt:
        path = _route_path(request)
        if path == _ADMISSION:
            return self.admitStory(request, workspace_id, project_id, sprint_id, body)
        if path == _REMOVAL:
            return self.removeFromSprint(
                request, workspace_id, project_id, sprint_id, body
            )
        raise HTTPException(status_code=404, detail="Unknown membership route")

    def commitStoryMembership(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        envelope: RecoverableCommandEnvelopeServerValue,
        operation_id: str,
        intent_digest: str,
    ) -> CommittedStoryMembershipChangeServerAggregate | StoryMembershipTransportReceipt:
        if request.method != "POST":
            raise HTTPException(status_code=405, detail="Method not allowed")
        if _route_path(request) not in (_ADMISSION, _REMOVAL):
            raise HTTPException(status_code=400, detail="Membership route mismatch")
        _check_path(
            request,
            workspace_id=workspace_id,
            project_id=project_id,
            sprint_id=sprint_id,
        )
        access = self._admit(request, workspace_id)
        if _single_header(request, "Idempotency-Key") != operation_id:
            raise HTTPException(status_code=400, detail="Operation identity mismatch")
        if _DIGEST.fullmatch(intent_digest) is None:
            raise HTTPException(status_code=400, detail="Invalid operation digest")
        return self._commit_membership(
            request,
            workspace_id,
            project_id,
            sprint_id,
            _wire_envelope(envelope),
            operation_id,
            access,
            expected_envelope=envelope,
            expected_digest=intent_digest,
        )

    def _read_for_you(
        self, workspace_id: str, access: AdmittedRequestContext,
        project_id: str | None, sprint_id: str | None,
    ) -> ForYouDeliveryAttentionBrowserProjection:
        self._workspace(access, workspace_id)

        def read(session: Session) -> ForYouDeliveryAttentionBrowserProjection:
            manager = self._participant("sprint", SprintPlanningAndDeliveryExecutionDataAccessManager)
            if sprint_id is not None:
                if project_id is None:
                    raise HTTPException(422, detail="A Sprint filter requires a Project")
                self._authorize_project(session, access, workspace_id, project_id)
                try:
                    selected = manager.readCapacitySprint(session, workspace_id=workspace_id,
                                                          project_id=project_id, sprint_id=sprint_id)
                except NoResultFound as exc:
                    raise HTTPException(404, detail="Sprint not found") from exc
                selection_scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
                checks = [self._read_decision(session, access, selection_scope, "sprint_read", "sprint", selected.id,
                                              field=field) for field in (None, "id", "state")]
                if any(value != AccessDecisionServerCategory.ALLOWED for value in checks):
                    raise HTTPException(503 if AccessDecisionServerCategory.UNAVAILABLE in checks else 403,
                                        detail="Selected Sprint disclosure unavailable")
                participation = self._participant("participation", ProjectAndTeamParticipationDataAccessManager).reads(
                    session, workspace_id=workspace_id, project_id=project_id)
                if len(participation.projects) != 1 or participation.projects[0].team_id != selected.team_id:
                    _unavailable("Selected Sprint Team association unavailable")
            facts = self._authorized_for_you_facts(session, access, workspace_id, project_id, sprint_id)
            assigned: list[dict[str, JsonValue]] = []
            entries: list[dict[str, JsonValue]] = []
            scopes: list[ForYouTaskReadScope] = []
            rights: dict[tuple[str, str], dict[str, bool]] = {}
            messages_available = True
            charts: dict[tuple[str, str], dict[str, JsonValue]] = {}

            def record_rights(task_id: str, kind: str, permitted: dict[str, bool]) -> None:
                key = (task_id, kind)
                known = rights.setdefault(key, {})
                for name, allowed in permitted.items():
                    known[name] = known.get(name, False) or allowed

            for fact in facts:
                task, sprint = fact.task, fact.sprint
                if type(task.revision) is not int or not 0 <= task.revision <= (1 << 53) - 1:
                    _unavailable("Assigned Task revision unavailable")
                scope = SecurityResourceScopeServerValue(workspace_id, "project", sprint.project_id)
                task_fields = {field: self._read_decision(session, access, scope, "delivery_work_read", "task", task.id,
                                                          field=field) == AccessDecisionServerCategory.ALLOWED
                               for field in ("workKey", "title", "workflowStatus", "completionPercentage", "blocked", "reassignmentPending")}
                sprint_name = self._read_decision(session, access, scope, "sprint_read", "sprint", sprint.id,
                                                  field="name") == AccessDecisionServerCategory.ALLOWED
                assigned.append({"id": task.id, "projectId": sprint.project_id, "sprintId": sprint.id,
                    "sprintName": sprint.name if sprint_name else None, "revision": task.revision,
                    "workKey": task.work_key if task_fields["workKey"] else None,
                    "title": task.title if task_fields["title"] else None,
                    "workflowStatus": task.execution.workflow_status.value if task_fields["workflowStatus"] else None,
                    "completionPercentage": task.execution.completion_percentage if task_fields["completionPercentage"] else None,
                    "blocked": task.blocked if task_fields["blocked"] else None,
                    "reassignmentPending": task.reassignment_pending if task_fields["reassignmentPending"] else None})
                for flag, enabled in (("blocker", task_fields["blocked"] and task.blocked),
                    ("reassignment", task_fields["reassignmentPending"] and task.reassignment_pending),
                    ("review", task_fields["workflowStatus"] and task.execution.workflow_status.value == "review")):
                    if enabled:
                        entries.append({"type": "task", "taskId": task.id, "sourceId": task.id,
                                        "recordedAtUtc": None, "flag": flag, "body": None})
                message_decision = self._read_decision(session, access, scope, "discussion_read", "task", task.id)
                activity_decision = self._read_decision(session, access, scope, "activity_delivery_read", "task", task.id)
                message_fields = {field: self._read_decision(session, access, scope, "discussion_read", "task", task.id, field=field)
                                  for field in ("id", "recordedAtUtc", "flag", "body")}
                activity_fields = {field: self._read_decision(session, access, scope, "activity_delivery_read", "task", task.id, field=field)
                                   for field in ("id", "recordedAtUtc", "action")}
                for base, fields in ((message_decision, message_fields), (activity_decision, activity_fields)):
                    if base == AccessDecisionServerCategory.UNAVAILABLE or (base == AccessDecisionServerCategory.ALLOWED
                            and fields["id"] == AccessDecisionServerCategory.UNAVAILABLE):
                        messages_available = False
                message_allowed = (message_decision == AccessDecisionServerCategory.ALLOWED
                                   and message_fields["id"] == AccessDecisionServerCategory.ALLOWED)
                activity_allowed = (activity_decision == AccessDecisionServerCategory.ALLOWED
                                    and activity_fields["id"] == AccessDecisionServerCategory.ALLOWED)
                if message_allowed and not task_fields["workflowStatus"]:
                    messages_available = False
                message_rights = {field: message_allowed and decision == AccessDecisionServerCategory.ALLOWED
                                  for field, decision in message_fields.items()}
                activity_rights = {field: activity_allowed and decision == AccessDecisionServerCategory.ALLOWED
                                   for field, decision in activity_fields.items()}
                record_rights(task.id, "message", message_rights)
                record_rights(task.id, "activity", activity_rights)
                scopes.append(ForYouTaskReadScope(project_id=sprint.project_id, sprint_id=sprint.id, task_id=task.id,
                    message_read=AccessDecisionServerCategory.ALLOWED if message_allowed else AccessDecisionServerCategory.DENIED,
                    activity_read=AccessDecisionServerCategory.ALLOWED if activity_allowed else AccessDecisionServerCategory.DENIED,
                    message_time_disclosed=message_rights["recordedAtUtc"],
                    activity_time_disclosed=activity_rights["recordedAtUtc"],
                    review_status_disclosed=task_fields["workflowStatus"]))
                chart_key = (sprint.project_id, sprint.id)
                if chart_key not in charts:
                    charts[chart_key] = self._for_you_chart(session, access, sprint)
            source = self._participant("work_activity", WorkMessagesAndActivityDataAccessManager)
            try:
                messages, activities = source.readForYouEntries(session, workspace_id=workspace_id,
                    actor_id=access.account_id, task_scopes=scopes)
            except (LookupError, RuntimeError, ValueError):
                messages_available = False
                messages, activities = (), ()
            for message in messages:
                allowed = rights.get((message.owner_id, "message"), {})
                if not allowed.get("id", False):
                    continue
                entries.append({"type": "message", "taskId": message.owner_id, "sourceId": message.id,
                    "recordedAtUtc": message.created_at_utc.isoformat() if allowed.get("recordedAtUtc", False) else None,
                    "flag": message.flag.value if allowed.get("flag", False) and message.flag is not None else None,
                    "body": message.body if allowed.get("body", False) else None})
            for activity in activities:
                allowed = rights.get((activity.object_id, "activity"), {})
                if not allowed.get("id", False):
                    continue
                entries.append({"type": "activity", "taskId": activity.object_id, "sourceId": activity.id,
                    "recordedAtUtc": activity.recorded_at_utc.isoformat() if allowed.get("recordedAtUtc", False) else None,
                    "flag": None, "body": activity.action if allowed.get("action", False) else None})
            inputs = ForYouProjectionInput(project_id, sprint_id, tuple(assigned), tuple(entries),
                                           messages_available, tuple(charts.values()), True)
            return self.buildForYouProjection(access.account_id, workspace_id, inputs)

        return self._persistence.runReadOnly(read)

    def _authorized_for_you_facts(
        self, session: Session, access: AdmittedRequestContext, workspace_id: str,
        project_id: str | None, sprint_id: str | None,
    ) -> tuple[ForYouAssignedTaskFact, ...]:
        self._workspace(access, workspace_id)
        state = self._authorization._current_workspace_session(session, access, workspace_id)
        if state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(403 if state == AccessDecisionServerCategory.DENIED else 503,
                                detail="Workspace session unavailable")
        if project_id is not None:
            self._authorize_project(session, access, workspace_id, project_id)
        manager = self._participant("sprint", SprintPlanningAndDeliveryExecutionDataAccessManager)
        facts = manager.readForYouAssignedTasks(session, workspace_id=workspace_id, actor_id=access.account_id,
                                                project_id=project_id, sprint_id=sprint_id)
        permitted: list[ForYouAssignedTaskFact] = []
        for fact in facts:
            try:
                self._authorize_project(session, access, workspace_id, fact.sprint.project_id)
            except HTTPException as exc:
                if project_id is None and exc.status_code == 403:
                    continue
                raise
            participation = self._participant("participation", ProjectAndTeamParticipationDataAccessManager).reads(
                session, workspace_id=workspace_id, project_id=fact.sprint.project_id)
            if len(participation.projects) != 1 or participation.projects[0].team_id != fact.sprint.team_id:
                _unavailable("Assigned Sprint Team association unavailable")
            scope = SecurityResourceScopeServerValue(workspace_id, "project", fact.sprint.project_id)
            sprint_checks = [self._read_decision(session, access, scope, "sprint_read", "sprint", fact.sprint.id,
                                                 field=field) for field in (None, "id", "state")]
            if AccessDecisionServerCategory.UNAVAILABLE in sprint_checks:
                _unavailable("Assigned Sprint disclosure unavailable")
            if any(decision != AccessDecisionServerCategory.ALLOWED for decision in sprint_checks):
                continue
            decisions = [self._read_decision(session, access, scope, "delivery_work_read", "task", fact.task.id, field=field)
                         for field in (None, "id", "revision", "ownerId")]
            if AccessDecisionServerCategory.UNAVAILABLE in decisions:
                _unavailable("Assigned Task disclosure unavailable")
            if all(decision == AccessDecisionServerCategory.ALLOWED for decision in decisions):
                permitted.append(fact)
        return tuple(permitted)

    def _for_you_chart(
        self, session: Session, access: AdmittedRequestContext, sprint: SprintPlanningLifecycleServerRecord,
    ) -> dict[str, JsonValue]:
        scope = SecurityResourceScopeServerValue(sprint.workspace_id, "project", sprint.project_id)
        name_allowed = self._read_decision(session, access, scope, "sprint_read", "sprint", sprint.id,
                                           field="name") == AccessDecisionServerCategory.ALLOWED
        chart: dict[str, JsonValue] = {"projectId": sprint.project_id, "sprintId": sprint.id,
                                      "sprintName": sprint.name if name_allowed else None,
                                      "available": False, "samples": []}
        history_checks = [self._read_decision(session, access, scope, "sprint_history_read", "sprint", sprint.id, field=field)
                          for field in (None, "capturedAtUtc", "lifecycleEvents", "scopeEvents", "executionEvents")]
        if any(value != AccessDecisionServerCategory.ALLOWED for value in history_checks):
            return chart
        evidence = self._participant("evidence", DeliveryEvidenceAndReportingDataAccessManager)
        try:
            candidates = evidence.readForYouEvidenceCandidates(session, workspace_id=sprint.workspace_id,
                                                               project_id=sprint.project_id, sprint_id=sprint.id)
        except (LookupError, ValueError):
            return chart
        baseline = candidates.baseline
        if baseline is None or baseline.sprint_id != sprint.id:
            return chart
        starts = [event for event in candidates.lifecycle_events
                  if event.previous_state == SprintLifecycleServerCategory.PLANNED
                  and event.new_state == SprintLifecycleServerCategory.ACTIVE]
        if len(starts) != 1 or starts[0].recorded_at_utc > baseline.captured_at_utc:
            return chart
        relevant = {task.task_id for task in baseline.tasks}
        for event in candidates.scope_events:
            if (event.recorded_at_utc >= baseline.captured_at_utc
                    and event.event_kind in ("task_admitted", "task_removed") and event.task_id is not None):
                relevant.add(event.task_id)
        relevant.update(event.task_id for event in candidates.execution_events
                        if event.recorded_at_utc >= baseline.captured_at_utc)
        for task_id in relevant:
            checks = [self._read_decision(session, access, scope, "delivery_work_read", "task", task_id, field=field)
                      for field in (None, "id", "completed")]
            if any(value != AccessDecisionServerCategory.ALLOWED for value in checks):
                return chart
        samples = self._reconstruct_for_you_chart(candidates)
        if samples is None:
            return chart
        chart["available"] = True
        chart["samples"] = samples
        return chart

    @staticmethod
    def _reconstruct_for_you_chart(candidates: ForYouEvidenceCandidates) -> list[JsonValue] | None:
        """Use recorded membership and completion events; unknown states stay null."""
        baseline = candidates.baseline
        if baseline is None or baseline.captured_at_utc.utcoffset() is None:
            return None
        members: dict[str, bool | None] = {task.task_id: None for task in baseline.tasks}
        if len(members) != len(baseline.tasks) or any(not task_id for task_id in members):
            return None
        relevant_events: list[SprintScopeChangeEvidenceServerRecord | TaskExecutionEvidenceServerRecord] = []
        for scope_event in candidates.scope_events:
            if scope_event.event_kind in ("task_admitted", "task_removed") and scope_event.recorded_at_utc >= baseline.captured_at_utc:
                relevant_events.append(scope_event)
        relevant_events.extend(event for event in candidates.execution_events
                               if event.recorded_at_utc >= baseline.captured_at_utc)
        if any(event.id is None or not event.id or event.recorded_at_utc.utcoffset() is None for event in relevant_events):
            return None
        if len({event.id for event in relevant_events}) != len(relevant_events):
            return None

        def count() -> int | None:
            return None if any(value is None for value in members.values()) else sum(value is False for value in members.values())

        at_baseline = any(event.recorded_at_utc == baseline.captured_at_utc for event in relevant_events)
        samples: list[JsonValue] = [{"recordedAtUtc": baseline.captured_at_utc.astimezone(timezone.utc).isoformat(),
                                    "remainingTasks": None if at_baseline else count()}]
        grouped: dict[datetime, list[SprintScopeChangeEvidenceServerRecord | TaskExecutionEvidenceServerRecord]] = {}
        for recorded_event in relevant_events:
            grouped.setdefault(recorded_event.recorded_at_utc.astimezone(timezone.utc), []).append(recorded_event)
        uncertain_membership = at_baseline
        for recorded, group in sorted(grouped.items()):
            ambiguous = len({event.task_id for event in group}) != len(group)
            inconsistent = ambiguous
            if ambiguous:
                # Equal-time effects on one Task have no established order.
                uncertain_membership = True
            else:
                for group_event in group:
                    task_id = group_event.task_id
                    if task_id is None:
                        return None
                    if isinstance(group_event, SprintScopeChangeEvidenceServerRecord):
                        if group_event.event_kind == "task_admitted":
                            if task_id in members:
                                uncertain_membership = True
                            members[task_id] = None
                        elif group_event.event_kind == "task_removed":
                            if task_id not in members:
                                uncertain_membership = True
                            members.pop(task_id, None)
                    elif task_id in members:
                        previous = members[task_id]
                        if previous is not None and group_event.previous_completed is not None and previous != group_event.previous_completed:
                            inconsistent = True
                        members[task_id] = group_event.new_completed
                    else:
                        uncertain_membership = True
                        inconsistent = True
            samples.append({"recordedAtUtc": recorded.isoformat(),
                            "remainingTasks": None if uncertain_membership or inconsistent else count()})
        return samples

    def readForYou(
        self, request: Request, workspace_id: str
    ) -> ForYouDeliveryAttentionBrowserProjection:
        if request.method != "GET":
            raise HTTPException(status_code=405, detail="Method not allowed")
        access = self._admit(request, workspace_id)
        project_id, sprint_id = _for_you_filters(request)
        return self._read_for_you(workspace_id, access, project_id, sprint_id)

    @staticmethod
    def buildForYouProjection(
        actor_id: str, workspace_id: str, inputs: ForYouProjectionInput,
    ) -> ForYouDeliveryAttentionBrowserProjection:
        if (not actor_id or actor_id != actor_id.strip() or not workspace_id or workspace_id != workspace_id.strip()
                or (inputs.sprint_id is not None and inputs.project_id is None)):
            raise ValueError("Invalid For You projection origin")
        assigned_ids: set[str] = set()
        seen_contexts: set[tuple[str, str, str]] = set()
        for task in inputs.assigned_tasks:
            task_id, project, sprint = task.get("id"), task.get("projectId"), task.get("sprintId")
            if (not isinstance(task_id, str) or not task_id or not isinstance(project, str) or not project
                    or not isinstance(sprint, str) or not sprint
                    or (inputs.project_id is not None and project != inputs.project_id)
                    or (inputs.sprint_id is not None and sprint != inputs.sprint_id)
                    or (task_id, project, sprint) in seen_contexts):
                raise ValueError("Assigned Task does not match its For You scope")
            assigned_ids.add(task_id)
            seen_contexts.add((task_id, project, sprint))
        unique: dict[tuple[str, str, str, str | None], dict[str, JsonValue]] = {}
        for entry in inputs.entries:
            kind, task_id, source_id, flag = entry.get("type"), entry.get("taskId"), entry.get("sourceId"), entry.get("flag")
            if (kind not in ("task", "message", "activity") or not isinstance(task_id, str)
                    or task_id not in assigned_ids or not isinstance(source_id, str) or not source_id
                    or flag not in (None, "blocker", "reassignment", "review")):
                raise ValueError("For You entry does not match its assigned Task")
            key = (cast(str, kind), task_id, source_id, cast(str | None, flag))
            previous = unique.get(key)
            if previous is None or (previous.get("recordedAtUtc") is None and entry.get("recordedAtUtc") is not None):
                unique[key] = entry
        entries = list(unique.values())
        entries.sort(key=lambda entry: (cast(str, entry["type"]), cast(str, entry["sourceId"]),
                                        cast(str, entry.get("flag") or "")))

        def time_key(entry: dict[str, JsonValue]) -> tuple[bool, datetime]:
            value = entry.get("recordedAtUtc")
            if value is None:
                return False, datetime.min.replace(tzinfo=timezone.utc)
            if not isinstance(value, str):
                raise ValueError("Invalid For You entry time")
            timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if timestamp.utcoffset() is None:
                raise ValueError("For You entry time must be timezone-aware")
            return True, timestamp.astimezone(timezone.utc)

        entries.sort(key=time_key, reverse=True)
        chart_contexts: set[tuple[str, str]] = set()
        permitted_contexts = {(project, sprint) for _task, project, sprint in seen_contexts}
        for chart in inputs.charts:
            project, sprint = chart.get("projectId"), chart.get("sprintId")
            if (not isinstance(project, str) or not isinstance(sprint, str)
                    or (project, sprint) not in permitted_contexts or (project, sprint) in chart_contexts):
                raise ValueError("For You chart does not match its assigned Sprint")
            chart_contexts.add((project, sprint))
        result = {"actorId": actor_id, "workspaceId": workspace_id, "projectId": inputs.project_id,
            "sprintId": inputs.sprint_id, "assignedTaskIds": sorted(assigned_ids),
            "assignedTasks": list(inputs.assigned_tasks), "messages": entries[:50],
            "messagesAvailable": inputs.messages_available, "burndownCharts": list(inputs.charts),
            "burndownChartsAvailable": inputs.charts_available}
        return ForYouDeliveryAttentionBrowserProjection.model_validate(result)


# 
