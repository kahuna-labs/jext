from __future__ import annotations

import asyncio
import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timezone
from typing import NoReturn, TypeGuard, TypeVar, cast
from uuid import uuid4

from fastapi import HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.exc import NoResultFound
from sqlalchemy.orm import Session

from backend.api.authorized_content_retrieval_controller import AuthorizedContentRetrievalController
from backend.api.transport.recoverable_commands import SprintCommandTransportReceipt
from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.contracts.json_values import JsonValue
from backend.domain.categories import AccessDecisionServerCategory, SprintLifecycleServerCategory
from backend.domain.delivery_evidence import FrozenSprintBaselineServerRecord, FrozenTaskCommitmentServerValue, SprintLifecycleEvidenceServerRecord
from backend.domain.invalidation import sprint_invalidation
from backend.domain.operations import (
    RecoverableCommandEnvelopeServerValue,
    RecoverableOperationOutcomeServerRecord,
)
from backend.domain.security import SecurityResourceScopeServerValue
from backend.domain.sprint import SprintPlanningLifecycleServerRecord
from backend.domain.state_machines import SprintLifecycleServerStateMachine
from backend.persistence.project_and_team_participation_data_access_manager import (
    ProjectAndTeamParticipationDataAccessManager,
)
from backend.persistence.identity_and_workspace_membership_data_access_manager import (
    IdentityAndWorkspaceMembershipDataAccessManager,
)
from backend.persistence.delivery_evidence_and_reporting_data_access_manager import DeliveryEvidenceAndReportingDataAccessManager
from backend.persistence.live_invalidation_outbox_data_access_manager import InvalidationCueInput, LiveInvalidationOutboxDataAccessManager
from backend.persistence.sprint_planning_and_delivery_execution_data_access_manager import (
    SprintPlanningAndDeliveryExecutionDataAccessManager,
)
from backend.persistence.sql_alchemy_persistence_boundary import (
    SqlAlchemyPersistenceBoundary,
)
from backend.services.authorization_decision_producer import AuthorizationDecisionProducer
from backend.services.operation_outcome_service import OperationOutcomeService

__all__ = ["SprintLifecycleController"]

_T = TypeVar("_T")

_WORKSPACE = "/api/workspaces/{workspace_id}"
_PROJECT = _WORKSPACE + "/projects/{project_id}"
_SPRINTS = _PROJECT + "/sprints"
_SPRINT = _SPRINTS + "/{sprint_id}"
_CALENDAR = _WORKSPACE + "/planning/calendar"
_DETAILS = _SPRINT + "/planning-details"
_HISTORY = _SPRINT + "/planning-history"
_TRANSITIONS = _SPRINT + "/transitions"
_POINT_CAPACITY = _SPRINT + "/point-capacity"
_SPRINT_RECEIPT_ADAPTER: TypeAdapter[SprintCommandTransportReceipt] = TypeAdapter(SprintCommandTransportReceipt)


def _unavailable(detail: str) -> NoReturn:
    raise HTTPException(status_code=503, detail=detail)


def _route_path(request: Request) -> str:
    route = request.scope.get("route")
    if not isinstance(route, APIRoute):
        raise HTTPException(status_code=400, detail="Registered route required")
    return route.path


def _path_value(request: Request, name: str) -> str:
    value = request.path_params.get(name)
    if not isinstance(value, str) or not value or value != value.strip():
        raise HTTPException(status_code=400, detail=f"Invalid {name}")
    return value


def _check_path(request: Request, **expected: str) -> None:
    for name, value in expected.items():
        if _path_value(request, name) != value:
            raise HTTPException(status_code=400, detail="Request scope mismatch")


def _check_route(request: Request, path: str, method: str) -> None:
    if request.method != method:
        raise HTTPException(status_code=405, detail="Method not allowed")
    if _route_path(request) != path:
        raise HTTPException(status_code=404, detail="Unknown planning route")


def _operation_id(request: Request) -> str:
    values = request.headers.getlist("Idempotency-Key")
    if len(values) != 1 or not values[0] or values[0] != values[0].strip():
        raise HTTPException(status_code=400, detail="Invalid Idempotency-Key header")
    return values[0]


def _json_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object member")
        result[key] = value
    return result


def _reject_constant(value: str) -> NoReturn:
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


def _date(value: JsonValue) -> date:
    if not isinstance(value, str) or re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is None:
        raise HTTPException(status_code=422, detail="Invalid Sprint date")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid Sprint date") from exc
    if parsed.isoformat() != value:
        raise HTTPException(status_code=422, detail="Invalid Sprint date")
    return parsed


def _expected_revision(
    envelope: RecoverableCommandEnvelopeServerValue, kind: str, resource_id: str
) -> int:
    if len(envelope.expected_revisions) != 1:
        raise HTTPException(status_code=422, detail="One expected revision is required")
    revision = envelope.expected_revisions[0]
    if (revision.resource_type != kind or revision.resource_id != resource_id
            or revision.revision < 0):
        raise HTTPException(status_code=422, detail="Invalid expected revision")
    return revision.revision


def _calendar_query(request: Request) -> tuple[date, date, str | None, str | None]:
    query = request.query_params
    if (set(query.keys()) - {"startDate", "endDate", "projectId", "continuation"}
            or any(len(query.getlist(key)) != 1 for key in query.keys())):
        raise HTTPException(status_code=422, detail="Invalid planning calendar query")
    start = _date(query.get("startDate"))
    end = _date(query.get("endDate"))
    if start > end:
        raise HTTPException(status_code=422, detail="Planning interval is out of order")
    project_id, continuation = query.get("projectId"), query.get("continuation")
    if any(value is not None and (not value or value != value.strip())
           for value in (project_id, continuation)):
        raise HTTPException(status_code=422, detail="Invalid planning calendar scope")
    return start, end, project_id, continuation


def _validate_existing_intent(envelope: RecoverableCommandEnvelopeServerValue) -> None:
    intent = envelope.intent
    if envelope.operation_kind == "sprint.edit":
        if not intent or set(intent) - {"name", "goal", "startDate", "endDate"}:
            raise HTTPException(status_code=422, detail="Invalid Sprint edit intent")
        if any(not isinstance(value, str) for value in intent.values()):
            raise HTTPException(status_code=422, detail="Invalid Sprint edit intent")
        name = intent.get("name")
        if name is not None and (not isinstance(name, str) or not name.strip()):
            raise HTTPException(status_code=422, detail="Invalid Sprint name")
        start = _date(intent["startDate"]) if "startDate" in intent else None
        end = _date(intent["endDate"]) if "endDate" in intent else None
        if start is not None and end is not None and start > end:
            raise HTTPException(status_code=422, detail="Sprint dates are out of order")
    elif envelope.operation_kind == "sprint.transition":
        if set(intent) != {"targetState"} or intent["targetState"] not in (
            "planned", "active", "completed", "cancelled"
        ):
            raise HTTPException(status_code=422, detail="Invalid Sprint transition")
    elif envelope.operation_kind == "sprint.capacity":
        value = intent.get("pointCapacity")
        if (set(intent) != {"pointCapacity"} or isinstance(value, bool)
                or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0):
            raise HTTPException(status_code=422, detail="Invalid Sprint capacity")


async def _read_envelope(request: Request) -> dict[str, JsonValue]:
    try:
        raw: object = json.loads(
            (await request.body()).decode("utf-8"),
            object_pairs_hook=_json_pairs,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Invalid JSON object") from exc
    if not _is_json_object(raw):
        raise HTTPException(status_code=422, detail="Invalid JSON object")
    return raw


class SprintLifecycleController:
    """Serve protected planning reads and revisioned Sprint commands."""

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

    def _participant(self, name: str, expected: type[_T]) -> _T:
        participant = self._persistence.participants[name]
        if not isinstance(participant, expected):
            raise RuntimeError(f"Invalid persistence participant: {name}")
        return participant

    async def _admit(
        self, request: Request, workspace_id: str
    ) -> AdmittedRequestContext:
        _check_path(request, workspace_id=workspace_id)
        access = await self._protected_request.protectedRequest(request)
        if access.workspace_id != workspace_id:
            raise HTTPException(status_code=403, detail="Workspace context mismatch")
        return access

    def _admit_sync(
        self, request: Request, workspace_id: str
    ) -> AdmittedRequestContext:
        # The public transaction methods are synchronous, while admission is async.
        with ThreadPoolExecutor(max_workers=1) as executor:
            return executor.submit(
                lambda: asyncio.run(self._admit(request, workspace_id))
            ).result()

    def _require_creation_decision(
        self,
        session: Session,
        access: AdmittedRequestContext,
        workspace_id: str,
        project_id: str,
        sprint_id: str | None,
    ) -> None:
        scope = SecurityResourceScopeServerValue(
            workspace_id=workspace_id,
            kind="project",
            resource_id=project_id,
        )
        resource_kind = "project" if sprint_id is None else "sprint"
        resource_id = project_id if sprint_id is None else sprint_id
        decision = self._authorization.evaluate(
            scope,
            "sprint_create",
            session=session,
            principal_id=access.account_id,
            resource_kind=resource_kind,
            resource_id=resource_id,
        )
        if (
            decision.principal_id != access.account_id
            or decision.workspace_id != workspace_id
            or decision.resource_kind != resource_kind
            or decision.resource_id != resource_id
            or decision.action != "sprint_create"
            or decision.field is not None
            or decision.relationship is not None
        ):
            _unavailable("Sprint authorization scope is inconsistent")
        if decision.decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(status_code=403, detail="Sprint action denied")
        if decision.decision == AccessDecisionServerCategory.UNAVAILABLE:
            _unavailable("Sprint authorization unavailable")
        if decision.decision != AccessDecisionServerCategory.ALLOWED or decision.restrictions:
            # Security policy restrictions need an action-specific interpretation.
            _unavailable("Sprint authorization restrictions unavailable")

    def _decision(
        self, session: Session, access: AdmittedRequestContext,
        scope: SecurityResourceScopeServerValue, action: str, kind: str, resource_id: str,
        *, field: str | None = None, relationship: str | None = None,
    ) -> AccessDecisionServerCategory:
        result = self._authorization.evaluate(scope, action, session=session,
            principal_id=access.account_id, resource_kind=kind, resource_id=resource_id,
            field=field, relationship=relationship)
        if (result.principal_id != access.account_id or result.workspace_id != scope.workspace_id
                or result.action != action or result.resource_kind != kind or result.resource_id != resource_id
                or result.field != field or result.relationship != relationship or result.restrictions):
            return AccessDecisionServerCategory.UNAVAILABLE
        return result.decision

    def _require_recovery(self, session: Session, access: AdmittedRequestContext,
                          workspace_id: str, operation_kind: str, operation_id: str) -> None:
        decision = self._authorization.authorizeGenericRecovery(
            session, access, workspace_id, operation_kind, operation_id)
        if (decision.principal_id != access.account_id or decision.workspace_id != workspace_id
                or decision.resource_kind != "operation_outcome" or decision.resource_id != operation_id
                or decision.action != f"operation_recovery:{operation_kind}"
                or decision.field is not None or decision.relationship is not None or decision.restrictions):
            _unavailable("Sprint recovery authorization unavailable")
        if decision.decision != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(403 if decision.decision == AccessDecisionServerCategory.DENIED else 503,
                                "Sprint recovery authorization unavailable")

    def _control(self, session: Session, access: AdmittedRequestContext,
                 scope: SecurityResourceScopeServerValue, action: str, kind: str,
                 resource_id: str, revision: int, field: str | None = None) -> JsonValue:
        try:
            control = self._authorization.projectControl(session, scope=scope, principal_id=access.account_id,
                action=action, resource_kind=kind, resource_id=resource_id, resource_revision=revision, field=field)
            return cast(JsonValue, control.model_dump(mode="json"))
        except ValueError:
            return {"actorId": access.account_id, "workspaceId": scope.workspace_id, "resourceId": resource_id,
                    "action": action, "field": field, "relationship": None, "decision": "unavailable",
                    "resourceRevision": None, "workflowRevision": None, "permittedWorkflowDestinations": []}

    def _selected_planning(self, session: Session, access: AdmittedRequestContext,
                           workspace_id: str, project_id: str, sprint_id: str):
        state = self._authorization._current_workspace_session(session, access, workspace_id)
        if state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(403 if state == AccessDecisionServerCategory.DENIED else 503,
                                "Workspace session unavailable")
        scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
        for action, kind, target in (("project_read", "project", project_id),
                                     ("sprint_plan", "project", project_id),
                                     ("sprint_read", "sprint", sprint_id)):
            decision = self._decision(session, access, scope, action, kind, target)
            if decision != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(403 if decision == AccessDecisionServerCategory.DENIED else 503,
                                    "Sprint planning disclosure unavailable")
        manager = self._participant("sprint", SprintPlanningAndDeliveryExecutionDataAccessManager)
        page = manager.readPlanningContext(session, actor_id=access.account_id, session_id=access.session_id,
            workspace_id=workspace_id, project_id=project_id, sprint_id=sprint_id,
            start_date=None, end_date=None)
        if len(page.projects) != 1 or len(page.sprints) != 1:
            raise HTTPException(404, "Planning Sprint not found")
        project, sprint = page.projects[0], page.sprints[0]
        if sprint.team_id != project.team_id or len(page.teams) != 1 or page.teams[0].id != project.team_id:
            raise HTTPException(503, "Sprint Team association unavailable")
        return project, sprint, page.teams[0], scope

    async def readCalendar(self, request: Request, workspace_id: str) -> Response:
        _check_route(request, _CALENDAR, "GET")
        access = await self._admit(request, workspace_id)
        start, end, project_id, continuation = _calendar_query(request)

        def read(session: Session) -> dict[str, JsonValue]:
            state = self._authorization._current_workspace_session(session, access, workspace_id)
            if state != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(403 if state == AccessDecisionServerCategory.DENIED else 503,
                                    "Workspace session unavailable")
            manager = self._participant("sprint", SprintPlanningAndDeliveryExecutionDataAccessManager)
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
                checks = [self._decision(session, access, scope, "project_read", "project", project.id, field=f)
                          for f in (None, "id", "name")]
                checks.extend((self._decision(session, access, scope, "sprint_plan", "project", project.id),
                    self._decision(session, access, scope, "project_read", "project", project.id, relationship="team"),
                    self._decision(session, access, team_scope, "team_read", "team", project.team_id, field="id")))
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
                    if any(self._decision(session, access, scope, "sprint_read", "sprint", sprint.id, field=f)
                           != AccessDecisionServerCategory.ALLOWED for f in fields):
                        continue
                    sprints.append({"id": sprint.id, "projectId": project.id, "name": sprint.name,
                        "startDate": sprint.start_date.isoformat(), "endDate": sprint.end_date.isoformat(),
                        "state": sprint.lifecycle.state.value, "revision": sprint.revision})
                controls: list[JsonValue] = []
                if self._decision(session, access, scope, "project_read", "project", project.id,
                                  field="revision") == AccessDecisionServerCategory.ALLOWED:
                    controls.append(self._control(session, access, scope, "sprint_create", "project", project.id, project.revision))
                    controls.append(self._control(session, access, scope, "sprint_plan", "project", project.id, project.revision))
                lanes.append({"id": project.id, "name": project.name, "controls": controls, "sprints": sprints})
            if project_id is not None and not page.projects:
                raise HTTPException(404, "Planning Project not found")
            return {"projects": lanes, "continuation": page.continuation}

        return JSONResponse(await run_in_threadpool(self._persistence.runReadOnly, read))

    async def readPlanningDetails(
        self, request: Request, workspace_id: str, project_id: str, sprint_id: str
    ) -> Response:
        _check_route(request, _DETAILS, "GET")
        _check_path(
            request,
            workspace_id=workspace_id,
            project_id=project_id,
            sprint_id=sprint_id,
        )
        access = await self._admit(request, workspace_id)
        if request.query_params:
            raise HTTPException(422, "Invalid planning details query")

        def read(session: Session) -> dict[str, JsonValue]:
            project, sprint, team, scope = self._selected_planning(session, access, workspace_id, project_id, sprint_id)
            summary: dict[str, JsonValue] = {"actorId": access.account_id, "workspaceId": workspace_id,
                                            "projectId": project_id, "sprintId": sprint_id}
            for field, key, value in (("name", "name", sprint.name), ("startDate", "startDate", sprint.start_date.isoformat()),
                    ("endDate", "endDate", sprint.end_date.isoformat()), ("state", "state", sprint.lifecycle.state.value),
                    ("revision", "revision", sprint.revision), ("storyPointCapacity", "pointCapacity", sprint.story_point_capacity)):
                if self._decision(session, access, scope, "sprint_read", "sprint", sprint_id, field=field) == AccessDecisionServerCategory.ALLOWED:
                    summary[key] = value
            team_scope = SecurityResourceScopeServerValue(workspace_id, "team", team.id)
            team_known = (self._decision(session, access, scope, "project_read", "project", project_id,
                                         relationship="team") == AccessDecisionServerCategory.ALLOWED
                          and self._decision(session, access, team_scope, "team_read", "team", team.id,
                                             field="id") == AccessDecisionServerCategory.ALLOWED)
            if team_known:
                summary["teamId"] = team.id
            result: dict[str, JsonValue] = {"summary": summary, "controls": []}
            if self._decision(session, access, scope, "project_read", "project", project_id, field="name") == AccessDecisionServerCategory.ALLOWED:
                result["projectName"] = project.name
            if self._decision(session, access, scope, "sprint_read", "sprint", sprint_id, field="goal") == AccessDecisionServerCategory.ALLOWED:
                result["goal"] = sprint.goal
            manager = self._participant("sprint", SprintPlanningAndDeliveryExecutionDataAccessManager)
            page = manager.readAdmittedWork(session, actor_id=access.account_id, session_id=access.session_id,
                workspace_id=workspace_id, project_id=project_id, sprint_id=sprint_id, collection="board_tasks")
            inputs = page.point_inputs
            points_disclosed = all(all(self._decision(session, access, scope, "delivery_work_read", "task", item.task_id, field=f)
                == AccessDecisionServerCategory.ALLOWED for f in (None, "id", "taskPoints")) for item in inputs)
            if points_disclosed:
                known = [item.story_points for item in inputs if item.story_points is not None]
                if any(not math.isfinite(value) or value < 0 for value in known):
                    raise HTTPException(503, "Admitted Task estimates unavailable")
                missing = len(inputs) - len(known)
                total = sum(known, 0.0)
                summary["admittedTaskPoints"] = {"points": total if math.isfinite(total) and (known or not missing) else None,
                                                "unestimatedTaskCount": missing, "complete": missing == 0 and math.isfinite(total)}
            else:
                summary["admittedTaskPoints"] = {"points": None, "unestimatedTaskCount": 0, "complete": False}
            try:
                proposed = self._authorized_content.readProposedCandidates(session, access, workspace_id=workspace_id,
                    project_id=project_id, sprint_id=sprint_id)
                summary["provisionalPoints"] = proposed["provisionalPoints"]
                if proposed["unestimatedStoryCount"] is not None:
                    summary["unestimatedStoryCount"] = proposed["unestimatedStoryCount"]
                summary["provisionalTotalComplete"] = proposed["provisionalTotalComplete"]
            except HTTPException as exc:
                if exc.status_code not in (403, 503):
                    raise
            if team_known and points_disclosed:
                ready = self._start_ready(session, access, sprint)
                if ready is not None:
                    result["startReady"] = ready
            controls: list[JsonValue] = []
            if team_known and "revision" in summary:
                for action, fields in (("sprint_create", (None, "name", "goal", "startDate", "endDate")),
                                       ("sprint_start", (None,)), ("sprint_complete", (None,)),
                                       ("sprint_capacity", (None, "storyPointCapacity"))):
                    controls.extend(self._control(session, access, scope, action, "sprint", sprint_id, sprint.revision, field=f)
                                    for f in fields)
            result["controls"] = controls
            return result

        return JSONResponse(await run_in_threadpool(self._persistence.runReadOnly, read))

    async def readPlanningHistory(
        self, request: Request, workspace_id: str, project_id: str, sprint_id: str
    ) -> Response:
        _check_route(request, _HISTORY, "GET")
        _check_path(
            request,
            workspace_id=workspace_id,
            project_id=project_id,
            sprint_id=sprint_id,
        )
        access = await self._admit(request, workspace_id)
        if request.query_params:
            raise HTTPException(422, "Invalid planning history query")

        def read(session: Session) -> dict[str, JsonValue]:
            _project, _sprint, _team, scope = self._selected_planning(session, access, workspace_id, project_id, sprint_id)
            history = self._decision(session, access, scope, "sprint_history_read", "sprint", sprint_id)
            if history != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(403 if history == AccessDecisionServerCategory.DENIED else 503,
                                    "Sprint history disclosure unavailable")
            evidence = self._participant("evidence", DeliveryEvidenceAndReportingDataAccessManager)
            baseline = evidence.readBaseline(session, sprint_id=sprint_id)
            origin: dict[str, JsonValue] = {"actorId": access.account_id, "workspaceId": workspace_id,
                                           "projectId": project_id, "sprintId": sprint_id}
            if baseline is None:
                return {**origin, "availability": "unavailable", "complete": False, "tasks": []}
            if baseline.sprint_id != sprint_id:
                raise HTTPException(503, "Sprint baseline relationship unavailable")
            result: dict[str, JsonValue] = {**origin, "availability": "available"}
            for field, key, value in (("baselineId", "id", baseline.id),
                    ("capturedAtUtc", "capturedAtUtc", baseline.captured_at_utc.isoformat())):
                if self._decision(session, access, scope, "sprint_history_read", "sprint", sprint_id, field=field) == AccessDecisionServerCategory.ALLOWED:
                    result[key] = value
            tasks: list[JsonValue] = []
            complete = True
            for task in baseline.tasks:
                if (not task.task_id or not task.owner_id or not math.isfinite(task.story_points) or task.story_points < 0):
                    raise HTTPException(503, "Frozen Task commitment unavailable")
                entry: dict[str, JsonValue] = {}
                for task_field, task_key, task_value in (("id", "taskId", task.task_id), ("taskPoints", "storyPoints", task.story_points),
                                                        ("ownerId", "ownerId", task.owner_id)):
                    if all(self._decision(session, access, scope, "delivery_work_read", "task", task.task_id, field=f)
                           == AccessDecisionServerCategory.ALLOWED for f in (None, task_field)):
                        entry[task_key] = task_value
                    else:
                        complete = False
                if entry:
                    tasks.append(entry)
            result["tasks"] = tasks
            result["complete"] = complete
            if complete:
                summary: dict[str, JsonValue] = {}
                if self._decision(session, access, scope, "sprint_history_read", "sprint", sprint_id, field="taskCount") == AccessDecisionServerCategory.ALLOWED:
                    summary["taskCount"] = len(baseline.tasks)
                if self._decision(session, access, scope, "sprint_history_read", "sprint", sprint_id, field="points") == AccessDecisionServerCategory.ALLOWED:
                    points = sum(task.story_points for task in baseline.tasks)
                    summary["points"] = points if math.isfinite(points) else None
                if summary:
                    result["summary"] = summary
            return result

        return JSONResponse(await run_in_threadpool(self._persistence.runReadOnly, read))

    async def readPlanningContext(
        self,
        request: Request,
        workspace_id: str,
        project_id: str | None = None,
        sprint_id: str | None = None,
    ) -> Response:
        if request.method != "GET":
            raise HTTPException(status_code=405, detail="Method not allowed")
        _check_path(request, workspace_id=workspace_id)
        path = _route_path(request)
        if path == _CALENDAR:
            if sprint_id is not None:
                raise HTTPException(status_code=400, detail="Unexpected Sprint scope")
            if project_id is not None and request.query_params.get("projectId") != project_id:
                raise HTTPException(status_code=400, detail="Project scope mismatch")
            return await self.readCalendar(request, workspace_id)
        if path == _DETAILS:
            actual_project = _path_value(request, "project_id")
            actual_sprint = _path_value(request, "sprint_id")
            if project_id is not None and project_id != actual_project:
                raise HTTPException(status_code=400, detail="Project scope mismatch")
            if sprint_id is not None and sprint_id != actual_sprint:
                raise HTTPException(status_code=400, detail="Sprint scope mismatch")
            return await self.readPlanningDetails(
                request, workspace_id, actual_project, actual_sprint
            )
        raise HTTPException(status_code=404, detail="Unknown planning route")

    async def readPlanning(
        self,
        request: Request,
        workspace_id: str,
        project_id: str | None = None,
        sprint_id: str | None = None,
    ) -> Response:
        if request.method != "GET":
            raise HTTPException(status_code=405, detail="Method not allowed")
        _check_path(request, workspace_id=workspace_id)
        path = _route_path(request)
        if path in (_CALENDAR, _DETAILS):
            return await self.readPlanningContext(
                request, workspace_id, project_id, sprint_id
            )
        if path == _HISTORY:
            actual_project = _path_value(request, "project_id")
            actual_sprint = _path_value(request, "sprint_id")
            if project_id is not None and project_id != actual_project:
                raise HTTPException(status_code=400, detail="Project scope mismatch")
            if sprint_id is not None and sprint_id != actual_sprint:
                raise HTTPException(status_code=400, detail="Sprint scope mismatch")
            return await self.readPlanningHistory(
                request, workspace_id, actual_project, actual_sprint
            )
        raise HTTPException(status_code=404, detail="Unknown planning route")

    def _start_ready(self, session: Session, access: AdmittedRequestContext,
                     sprint: SprintPlanningLifecycleServerRecord) -> bool | None:
        manager = self._participant("sprint", SprintPlanningAndDeliveryExecutionDataAccessManager)
        participation = self._participant("participation", ProjectAndTeamParticipationDataAccessManager)
        teams = participation.reads(session, workspace_id=sprint.workspace_id, team_id=sprint.team_id).teams
        if len(teams) != 1:
            return None
        members = set(teams[0].member_account_ids)
        identity = self._participant("identity", IdentityAndWorkspaceMembershipDataAccessManager)
        scope = SecurityResourceScopeServerValue(sprint.workspace_id, "project", sprint.project_id)
        page = manager.readAdmittedWork(session, actor_id=access.account_id, session_id=access.session_id,
            workspace_id=sprint.workspace_id, project_id=sprint.project_id, sprint_id=sprint.id,
            collection="board_tasks")
        points = {item.task_id: item for item in page.point_inputs}
        if len(points) != len(page.point_inputs):
            return None
        if not points:
            return False
        seen: set[str] = set()
        while True:
            for task in page.tasks:
                if task.id in seen or task.id not in points:
                    return None
                seen.add(task.id)
                if any(self._decision(session, access, scope, "delivery_work_read", "task", task.id, field=field)
                       != AccessDecisionServerCategory.ALLOWED for field in (None, "id", "taskPoints", "ownerId")):
                    return None
                item = points[task.id]
                if item.story_id != task.story_id or item.story_points != task.story_points:
                    return None
                if item.story_points is None:
                    return False
                if not math.isfinite(item.story_points) or item.story_points < 0:
                    return None
                owner = task.owner_id
                if owner is None or owner not in members:
                    return False
                accounts, memberships = identity.facts(session, workspace_id=sprint.workspace_id, account_id=owner)
                if len(accounts) != 1 or len(memberships) != 1 or not accounts[0].active or not memberships[0].active:
                    return False
                decision = self._authorization.evaluate(scope, "task_receive_managed_owner", session=session,
                    principal_id=owner, resource_kind="task", resource_id=task.id)
                if (decision.principal_id != owner or decision.workspace_id != sprint.workspace_id
                        or decision.action != "task_receive_managed_owner" or decision.resource_kind != "task"
                        or decision.resource_id != task.id or decision.field is not None
                        or decision.relationship is not None or decision.restrictions
                        or decision.decision == AccessDecisionServerCategory.UNAVAILABLE):
                    return None
                if decision.decision != AccessDecisionServerCategory.ALLOWED:
                    return False
            if page.continuation is None:
                break
            page = manager.readAdmittedWork(session, actor_id=access.account_id, session_id=access.session_id,
                workspace_id=sprint.workspace_id, project_id=sprint.project_id, sprint_id=sprint.id,
                collection="board_tasks", continuation=page.continuation)
        return True if seen == set(points) else None

    def validateStart(self, session: Session, request: Request,
                      sprint: SprintPlanningLifecycleServerRecord) -> bool:
        _check_path(request, workspace_id=sprint.workspace_id, project_id=sprint.project_id, sprint_id=sprint.id)
        access = self._admit_sync(request, sprint.workspace_id)
        manager = self._participant("sprint", SprintPlanningAndDeliveryExecutionDataAccessManager)
        try:
            current = manager.readCapacitySprint(session, workspace_id=sprint.workspace_id,
                project_id=sprint.project_id, sprint_id=sprint.id)
        except NoResultFound as exc:
            raise HTTPException(409, "Sprint changed") from exc
        if current != sprint:
            raise HTTPException(409, "Sprint revision is stale")
        ready = self._start_ready(session, access, sprint)
        if ready is None:
            _unavailable("Sprint Start readiness unavailable")
        return ready

    def _validate_command(
        self,
        session: Session,
        request: Request,
        operation_id: str,
        envelope_json: dict[str, JsonValue],
    ) -> tuple[RecoverableCommandEnvelopeServerValue, RecoverableOperationOutcomeServerRecord | None]:
        outcomes = self._participant("outcomes", OperationOutcomeService)
        try:
            envelope, _digest, existing = outcomes.validateEnvelope(
                session, request, operation_id, envelope_json
            )
        except RuntimeError as exc:
            if str(exc) == "Authenticated request identity is unavailable":
                raise HTTPException(
                    status_code=503, detail="Command validation unavailable"
                ) from exc
            raise
        return envelope, existing

    def commitSprintChange(
        self,
        session: Session,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str | None,
        operation_id: str,
        envelope_json: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        if sprint_id is None:
            _check_route(request, _SPRINTS, "POST")
            _check_path(request, workspace_id=workspace_id, project_id=project_id)
        else:
            _check_route(request, _SPRINT, "PATCH")
            _check_path(
                request,
                workspace_id=workspace_id,
                project_id=project_id,
                sprint_id=sprint_id,
            )
        if _operation_id(request) != operation_id:
            raise HTTPException(status_code=400, detail="Operation identity mismatch")
        access = self._admit_sync(request, workspace_id)
        envelope, existing = self._validate_command(session, request, operation_id, envelope_json)
        expected_kind = "sprint.create" if sprint_id is None else "sprint.edit"
        if envelope.operation_kind != expected_kind:
            raise HTTPException(status_code=422, detail="Command does not match route")
        revision = _expected_revision(
            envelope, "project" if sprint_id is None else "sprint", sprint_id or project_id
        )
        if sprint_id is not None:
            _validate_existing_intent(envelope)
            if revision >= (1 << 53) - 1:
                raise HTTPException(409, "Sprint revision cannot advance")
            if existing is not None:
                self._require_recovery(session, access, workspace_id, expected_kind, operation_id)
                if existing.state == "rejected" and existing.receipt is None:
                    raise HTTPException(409, "Sprint command was rejected")
                raw = existing.receipt
                try:
                    parsed = _SPRINT_RECEIPT_ADAPTER.validate_python(raw, strict=True)
                except ValidationError as exc:
                    raise HTTPException(503, "Sprint command receipt unavailable") from exc
                if (existing.state != "confirmed" or not isinstance(raw, dict) or parsed != raw
                        or raw.get("kind") != "edit" or raw.get("operationId") != operation_id
                        or raw.get("projectId") != project_id or raw.get("sprintId") != sprint_id
                        or raw.get("revision") != revision + 1 or raw.get("state") not in ("draft", "planned")
                        or raw.get("changedFields") != envelope.intent):
                    _unavailable("Sprint command receipt mismatch")
                return raw

            scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
            state = self._authorization._current_workspace_session(session, access, workspace_id)
            if state != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(403 if state == AccessDecisionServerCategory.DENIED else 503,
                                    "Workspace session unavailable")
            for action, kind, target, field in (
                ("project_read", "project", project_id, None),
                *(("sprint_read", "sprint", sprint_id, field)
                  for field in (None, "id", "state", "revision", "startDate", "endDate")),
            ):
                decision = self._decision(session, access, scope, action, kind, target, field=field)
                if decision != AccessDecisionServerCategory.ALLOWED:
                    raise HTTPException(403 if decision == AccessDecisionServerCategory.DENIED else 503,
                                        "Sprint disclosure unavailable")
            manager = self._participant("sprint", SprintPlanningAndDeliveryExecutionDataAccessManager)
            try:
                sprint = manager.readCapacitySprint(session, workspace_id=workspace_id,
                                                   project_id=project_id, sprint_id=sprint_id)
            except NoResultFound as exc:
                raise HTTPException(404, "Sprint not found") from exc
            if sprint.revision != revision:
                raise HTTPException(409, "Sprint revision changed")
            if sprint.lifecycle.state not in (SprintLifecycleServerCategory.DRAFT, SprintLifecycleServerCategory.PLANNED):
                raise HTTPException(409, "Sprint cannot be edited in its current state")
            self._require_creation_decision(session, access, workspace_id, project_id, sprint_id)
            for field in envelope.intent:
                decision = self._decision(session, access, scope, "sprint_create", "sprint", sprint_id, field=field)
                if decision != AccessDecisionServerCategory.ALLOWED:
                    raise HTTPException(403 if decision == AccessDecisionServerCategory.DENIED else 503,
                                        "Sprint field edit denied or unavailable")
            participation = self._participant("participation", ProjectAndTeamParticipationDataAccessManager)
            facts = participation.reads(session, workspace_id=workspace_id, project_id=project_id)
            if (len(facts.projects) != 1 or facts.projects[0].team_id != sprint.team_id
                    or len(facts.teams) != 1 or facts.teams[0].id != sprint.team_id):
                raise HTTPException(409, "Sprint Team association changed")
            intent = envelope.intent
            start = _date(intent["startDate"]) if "startDate" in intent else sprint.start_date
            end = _date(intent["endDate"]) if "endDate" in intent else sprint.end_date
            if start > end:
                raise HTTPException(422, "Sprint dates are out of order")
            updated = replace(sprint, name=cast(str, intent.get("name", sprint.name)),
                              goal=cast(str, intent.get("goal", sprint.goal)), start_date=start, end_date=end)
            try:
                saved = manager.saveSprint(session, sprint=updated, expected_revision=revision)
            except (RuntimeError, ValueError) as exc:
                raise HTTPException(409, "Sprint state or revision changed") from exc
            receipt: dict[str, JsonValue] = {
                "operationId": operation_id, "sprintId": sprint_id, "projectId": project_id,
                "revision": saved.revision, "state": saved.lifecycle.state.value, "kind": "edit",
                "changedFields": dict(intent),
                "previousInterval": {"startDate": sprint.start_date.isoformat(), "endDate": sprint.end_date.isoformat()},
                "currentInterval": {"startDate": saved.start_date.isoformat(), "endDate": saved.end_date.isoformat()},
            }
            cue_kind, cue_scope = sprint_invalidation(project_id, sprint_id)
            self._participant("outbox", LiveInvalidationOutboxDataAccessManager).recordCue(
                session, InvalidationCueInput(workspace_id, cue_scope, cue_kind))
            stored = self._participant("outcomes", OperationOutcomeService).storeReceipt(
                session, request, operation_id, envelope_json, "confirmed", receipt)
            if stored.state != "confirmed" or stored.receipt != receipt:
                raise HTTPException(409, "Sprint outcome changed during submission")
            return receipt

        intent = envelope.intent
        if set(intent) != {"teamId", "name", "goal", "startDate", "endDate"}:
            raise HTTPException(status_code=422, detail="Invalid Sprint creation intent")
        team_id, name, goal = intent["teamId"], intent["name"], intent["goal"]
        if (not isinstance(team_id, str) or not team_id or team_id != team_id.strip()
                or not isinstance(name, str) or not name.strip() or not isinstance(goal, str)):
            raise HTTPException(status_code=422, detail="Invalid Sprint creation intent")
        start_date, end_date = _date(intent["startDate"]), _date(intent["endDate"])
        if start_date > end_date:
            raise HTTPException(status_code=422, detail="Sprint dates are out of order")

        if existing is not None:
            self._require_recovery(session, access, workspace_id, expected_kind, operation_id)
            receipt = existing.receipt
            if existing.state == "rejected" and receipt is None:
                raise HTTPException(status_code=409, detail="Sprint command was rejected")
            receipt_revision = receipt.get("revision") if isinstance(receipt, dict) else None
            receipt_sprint_id = receipt.get("sprintId") if isinstance(receipt, dict) else None
            if (existing.state != "confirmed" or not isinstance(receipt, dict)
                    or set(receipt) != {"operationId", "sprintId", "projectId", "revision", "state", "kind", "teamId", "startDate", "endDate"}
                    or receipt.get("operationId") != operation_id
                    or receipt.get("projectId") != project_id
                    or receipt.get("kind") != "create" or receipt.get("state") != "draft"
                    or not isinstance(receipt_sprint_id, str) or not receipt_sprint_id
                    or receipt_sprint_id != receipt_sprint_id.strip()
                    or isinstance(receipt_revision, bool) or not isinstance(receipt_revision, int)
                    or not 0 <= receipt_revision <= (1 << 53) - 1
                    or receipt.get("teamId") != team_id
                    or receipt.get("startDate") != start_date.isoformat()
                    or receipt.get("endDate") != end_date.isoformat()):
                _unavailable("Sprint command receipt unavailable")
            return receipt

        self._require_creation_decision(session, access, workspace_id, project_id, None)
        participation = self._participant("participation", ProjectAndTeamParticipationDataAccessManager)
        facts = participation.reads(session, workspace_id=workspace_id, project_id=project_id)
        if not facts.projects:
            if facts.unassociated_projects:
                raise HTTPException(status_code=409, detail="Project has no Team")
            raise HTTPException(status_code=404, detail="Project not found")
        if len(facts.projects) != 1:
            _unavailable("Project association is inconsistent")
        project = facts.projects[0]
        if project.revision != revision:
            raise HTTPException(status_code=409, detail="Project revision is stale")
        if project.team_id != team_id:
            raise HTTPException(status_code=409, detail="Project Team changed")
        if len([team for team in facts.teams if team.id == team_id]) != 1:
            _unavailable("Project Team unavailable")
        sprint = SprintPlanningLifecycleServerRecord(
            id=str(uuid4()), workspace_id=workspace_id, project_id=project_id,
            team_id=team_id, name=name, goal=goal, start_date=start_date, end_date=end_date,
            story_point_capacity=30.0,
            lifecycle=SprintLifecycleServerStateMachine(SprintLifecycleServerCategory.DRAFT),
            revision=0,
        )
        manager = self._participant("sprint", SprintPlanningAndDeliveryExecutionDataAccessManager)
        try:
            saved = manager.createSprint(session, sprint=sprint, project=project)
        except RuntimeError as exc:
            if str(exc) == "Project association is missing or stale":
                raise HTTPException(status_code=409, detail="Project association changed") from exc
            raise
        receipt = {
            "operationId": operation_id, "sprintId": saved.id, "projectId": saved.project_id,
            "revision": saved.revision, "state": saved.lifecycle.state.value, "kind": "create",
            "teamId": saved.team_id, "startDate": saved.start_date.isoformat(),
            "endDate": saved.end_date.isoformat(),
        }
        cue_kind, cue_scope = sprint_invalidation(project_id, saved.id)
        self._participant("outbox", LiveInvalidationOutboxDataAccessManager).recordCue(
            session, InvalidationCueInput(workspace_id, cue_scope, cue_kind))
        outcomes = self._participant("outcomes", OperationOutcomeService)
        stored = outcomes.storeReceipt(session, request, operation_id, envelope_json, "confirmed", receipt)
        if stored.state != "confirmed" or stored.receipt != receipt:
            raise HTTPException(status_code=409, detail="Sprint outcome changed during submission")
        return receipt

    def commitLifecycleOrCapacity(
        self,
        session: Session,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        operation_id: str,
        envelope_json: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        path = _route_path(request)
        if path == _TRANSITIONS:
            _check_route(request, _TRANSITIONS, "POST")
        elif path == _POINT_CAPACITY:
            _check_route(request, _POINT_CAPACITY, "PUT")
        else:
            raise HTTPException(status_code=404, detail="Unknown Sprint command route")
        _check_path(
            request,
            workspace_id=workspace_id,
            project_id=project_id,
            sprint_id=sprint_id,
        )
        if _operation_id(request) != operation_id:
            raise HTTPException(status_code=400, detail="Operation identity mismatch")
        access = self._admit_sync(request, workspace_id)
        envelope, existing = self._validate_command(session, request, operation_id, envelope_json)
        expected_kind = "sprint.transition" if path == _TRANSITIONS else "sprint.capacity"
        if envelope.operation_kind != expected_kind:
            raise HTTPException(status_code=422, detail="Command does not match route")
        revision = _expected_revision(envelope, "sprint", sprint_id)
        _validate_existing_intent(envelope)
        if revision >= (1 << 53) - 1:
            raise HTTPException(409, "Sprint revision cannot advance")

        def recovery() -> None:
            decision = self._authorization.authorizeGenericRecovery(session, access, workspace_id,
                envelope.operation_kind, operation_id)
            if (decision.principal_id != access.account_id or decision.workspace_id != workspace_id
                    or decision.resource_kind != "operation_outcome" or decision.resource_id != operation_id
                    or decision.action != f"operation_recovery:{envelope.operation_kind}"
                    or decision.field is not None or decision.relationship is not None or decision.restrictions):
                raise HTTPException(503, "Sprint recovery authorization unavailable")
            if decision.decision != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(403 if decision.decision == AccessDecisionServerCategory.DENIED else 503,
                                    "Sprint recovery authorization unavailable")

        def check_receipt(raw: dict[str, JsonValue]) -> None:
            try:
                parsed = _SPRINT_RECEIPT_ADAPTER.validate_python(raw, strict=True)
            except ValidationError as exc:
                raise HTTPException(503, "Sprint command receipt unavailable") from exc
            if (parsed != raw or raw.get("operationId") != operation_id or raw.get("projectId") != project_id
                    or raw.get("sprintId") != sprint_id or raw.get("revision") != revision + 1):
                raise HTTPException(503, "Sprint command receipt mismatch")
            if expected_kind == "sprint.capacity":
                if raw.get("kind") != "capacity" or raw.get("pointCapacity") != envelope.intent["pointCapacity"]:
                    raise HTTPException(503, "Sprint capacity receipt mismatch")
            else:
                previous, target = raw.get("previousState"), raw.get("state")
                event, baseline = raw.get("lifecycleEvent"), raw.get("baseline")
                try:
                    legal = (SprintLifecycleServerCategory(cast(str, previous)),
                             SprintLifecycleServerCategory(cast(str, target))) in SprintLifecycleServerStateMachine.LEGAL_TRANSITIONS
                except (TypeError, ValueError):
                    legal = False
                if (raw.get("kind") != "transition" or target != envelope.intent["targetState"] or not legal
                        or not isinstance(event, dict) or event.get("actorId") != access.account_id
                        or ((target == "active") != isinstance(baseline, dict))):
                    raise HTTPException(503, "Sprint transition receipt mismatch")
                times = [event.get("recordedAtUtc")]
                if isinstance(baseline, dict):
                    baseline_id = baseline.get("baselineId")
                    if not isinstance(baseline_id, str) or not baseline_id or baseline_id != baseline_id.strip():
                        raise HTTPException(503, "Sprint baseline receipt mismatch")
                    times.append(baseline.get("capturedAtUtc"))
                for timestamp in times:
                    try:
                        if not isinstance(timestamp, str) or datetime.fromisoformat(timestamp).utcoffset() != timezone.utc.utcoffset(None):
                            raise ValueError("Invalid UTC timestamp")
                    except ValueError as exc:
                        raise HTTPException(503, "Sprint receipt timestamp unavailable") from exc

        if existing is not None:
            recovery()
            if existing.state == "rejected" and existing.receipt is None:
                raise HTTPException(409, "Sprint command was rejected")
            if existing.state != "confirmed" or existing.receipt is None:
                raise HTTPException(503, "Sprint command outcome unavailable")
            check_receipt(existing.receipt)
            return existing.receipt

        manager = self._participant("sprint", SprintPlanningAndDeliveryExecutionDataAccessManager)
        try:
            sprint = manager.readCapacitySprint(session, workspace_id=workspace_id, project_id=project_id, sprint_id=sprint_id)
        except NoResultFound as exc:
            raise HTTPException(404, "Sprint not found") from exc
        if sprint.revision != revision:
            raise HTTPException(409, "Sprint revision changed")
        scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
        if self._authorization._current_workspace_session(session, access, workspace_id) != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(403, "Workspace session unavailable")
        for action, resource_kind, resource_id in (("project_read", "project", project_id),
                                                    ("sprint_read", "sprint", sprint_id)):
            decision = self._decision(session, access, scope, action, resource_kind, resource_id)
            if decision != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(403 if decision == AccessDecisionServerCategory.DENIED else 503,
                                    "Sprint disclosure unavailable")
        for field in ("id", "state", "revision"):
            decision = self._decision(session, access, scope, "sprint_read", "sprint", sprint_id, field=field)
            if decision != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(403 if decision == AccessDecisionServerCategory.DENIED else 503,
                                    "Sprint field disclosure unavailable")
        participation = self._participant("participation", ProjectAndTeamParticipationDataAccessManager)
        facts = participation.reads(session, workspace_id=workspace_id, project_id=project_id)
        if len(facts.projects) != 1 or facts.projects[0].team_id != sprint.team_id or len(facts.teams) != 1:
            raise HTTPException(409, "Sprint Team association changed")
        target: SprintLifecycleServerCategory | None = None
        if expected_kind == "sprint.transition":
            target = SprintLifecycleServerCategory(cast(str, envelope.intent["targetState"]))
            if (sprint.lifecycle.state, target) not in SprintLifecycleServerStateMachine.LEGAL_TRANSITIONS:
                raise HTTPException(409, "Illegal Sprint transition")
            action = "sprint_create" if target == SprintLifecycleServerCategory.PLANNED else (
                "sprint_start" if target == SprintLifecycleServerCategory.ACTIVE else "sprint_complete")
            fields: tuple[str | None, ...] = (None,)
        else:
            action = "sprint_capacity"
            fields = (None, "storyPointCapacity")
            decision = self._decision(session, access, scope, "sprint_read", "sprint", sprint_id,
                                      field="storyPointCapacity")
            if decision != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(403 if decision == AccessDecisionServerCategory.DENIED else 503,
                                    "Sprint capacity disclosure unavailable")
        for action_field in fields:
            decision = self._decision(session, access, scope, action, "sprint", sprint_id, field=action_field)
            if decision != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(403 if decision == AccessDecisionServerCategory.DENIED else 503,
                                    "Sprint action denied or unavailable")
        now = datetime.now(timezone.utc)
        baseline: FrozenSprintBaselineServerRecord | None = None
        if target == SprintLifecycleServerCategory.ACTIVE:
            ready = self._start_ready(session, access, sprint)
            if ready is None:
                raise HTTPException(503, "Sprint Start readiness unavailable")
            if not ready:
                raise HTTPException(409, "Sprint is not ready to start")
            page = manager.readAdmittedWork(session, actor_id=access.account_id, session_id=access.session_id,
                workspace_id=workspace_id, project_id=project_id, sprint_id=sprint_id, collection="board_tasks")
            tasks: list[FrozenTaskCommitmentServerValue] = []
            while True:
                for task in page.tasks:
                    if task.story_points is None or task.owner_id is None:
                        raise HTTPException(409, "Sprint commitment changed")
                    tasks.append(FrozenTaskCommitmentServerValue(task.id, task.story_points, task.owner_id))
                if page.continuation is None:
                    break
                page = manager.readAdmittedWork(session, actor_id=access.account_id, session_id=access.session_id,
                    workspace_id=workspace_id, project_id=project_id, sprint_id=sprint_id,
                    collection="board_tasks", continuation=page.continuation)
            baseline = FrozenSprintBaselineServerRecord(str(uuid4()), sprint_id, now, tuple(tasks))
        try:
            if target is None:
                saved = manager.savePointCapacity(session, sprint_id=sprint_id,
                    capacity=float(cast(float, envelope.intent["pointCapacity"])), expected_revision=revision)
            else:
                saved = manager.transition(session, sprint_id=sprint_id, expected_revision=revision,
                    previous_state=sprint.lifecycle.state, new_state=target)
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(409, "Sprint state or revision changed") from exc
        receipt: dict[str, JsonValue] = {"operationId": operation_id, "projectId": project_id,
            "sprintId": sprint_id, "revision": saved.revision, "state": saved.lifecycle.state.value}
        if target is None:
            receipt.update({"kind": "capacity", "pointCapacity": saved.story_point_capacity})
        else:
            evidence = self._participant("evidence", DeliveryEvidenceAndReportingDataAccessManager)
            event, frozen = evidence.recordTransition(session, event=SprintLifecycleEvidenceServerRecord(
                sprint_id=sprint_id, previous_state=sprint.lifecycle.state, new_state=target,
                actor_id=access.account_id, recorded_at_utc=now), baseline=baseline)
            receipt.update({"kind": "transition", "previousState": sprint.lifecycle.state.value,
                "lifecycleEvent": {"actorId": event.actor_id, "recordedAtUtc": event.recorded_at_utc.isoformat()},
                "baseline": None if frozen is None else {"baselineId": frozen.id,
                                                         "capturedAtUtc": frozen.captured_at_utc.isoformat()}})
        cue_kind, cue_scope = sprint_invalidation(project_id, sprint_id)
        outbox = self._participant("outbox", LiveInvalidationOutboxDataAccessManager)
        outbox.recordCue(session, InvalidationCueInput(workspace_id, cue_scope, cue_kind))
        check_receipt(receipt)
        stored = self._participant("outcomes", OperationOutcomeService).storeReceipt(
            session, request, operation_id, envelope_json, "confirmed", receipt)
        if stored.state != "confirmed" or stored.receipt != receipt:
            raise HTTPException(409, "Sprint outcome changed during submission")
        return receipt

    async def _submit_change(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str | None,
    ) -> Response:
        await self._admit(request, workspace_id)
        operation_id = _operation_id(request)
        envelope = await _read_envelope(request)
        result = await run_in_threadpool(
            self._persistence.runTransaction,
            lambda session: self.commitSprintChange(
                session,
                request,
                workspace_id,
                project_id,
                sprint_id,
                operation_id,
                envelope,
            ),
        )
        return JSONResponse(content=result)

    async def _submit_lifecycle_or_capacity(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
    ) -> Response:
        await self._admit(request, workspace_id)
        operation_id = _operation_id(request)
        envelope = await _read_envelope(request)
        result = await run_in_threadpool(
            self._persistence.runTransaction,
            lambda session: self.commitLifecycleOrCapacity(
                session,
                request,
                workspace_id,
                project_id,
                sprint_id,
                operation_id,
                envelope,
            ),
        )
        return JSONResponse(content=result)

    async def createSprint(
        self, request: Request, workspace_id: str, project_id: str
    ) -> Response:
        _check_route(request, _SPRINTS, "POST")
        _check_path(request, workspace_id=workspace_id, project_id=project_id)
        return await self._submit_change(request, workspace_id, project_id, None)

    async def editSprint(
        self, request: Request, workspace_id: str, project_id: str, sprint_id: str
    ) -> Response:
        _check_route(request, _SPRINT, "PATCH")
        _check_path(
            request,
            workspace_id=workspace_id,
            project_id=project_id,
            sprint_id=sprint_id,
        )
        return await self._submit_change(request, workspace_id, project_id, sprint_id)

    async def transition(
        self, request: Request, workspace_id: str, project_id: str, sprint_id: str
    ) -> Response:
        _check_route(request, _TRANSITIONS, "POST")
        _check_path(
            request,
            workspace_id=workspace_id,
            project_id=project_id,
            sprint_id=sprint_id,
        )
        return await self._submit_lifecycle_or_capacity(
            request, workspace_id, project_id, sprint_id
        )

    async def savePointCapacity(
        self, request: Request, workspace_id: str, project_id: str, sprint_id: str
    ) -> Response:
        _check_route(request, _POINT_CAPACITY, "PUT")
        _check_path(
            request,
            workspace_id=workspace_id,
            project_id=project_id,
            sprint_id=sprint_id,
        )
        return await self._submit_lifecycle_or_capacity(
            request, workspace_id, project_id, sprint_id
        )

    async def pointCapacity(
        self, request: Request, workspace_id: str, project_id: str, sprint_id: str
    ) -> Response:
        return await self.savePointCapacity(request, workspace_id, project_id, sprint_id)

    async def changeSprint(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str | None = None,
    ) -> Response:
        path = _route_path(request)
        if path == _SPRINTS and request.method == "POST":
            if sprint_id is not None:
                raise HTTPException(status_code=400, detail="Unexpected Sprint scope")
            return await self.createSprint(request, workspace_id, project_id)
        if path == _SPRINT and request.method == "PATCH":
            actual_sprint = _path_value(request, "sprint_id")
            if sprint_id is not None and sprint_id != actual_sprint:
                raise HTTPException(status_code=400, detail="Sprint scope mismatch")
            return await self.editSprint(
                request, workspace_id, project_id, actual_sprint
            )
        raise HTTPException(status_code=405, detail="Unsupported Sprint change")

    async def changeLifecycleOrCapacity(
        self, request: Request, workspace_id: str, project_id: str, sprint_id: str
    ) -> Response:
        path = _route_path(request)
        if path == _TRANSITIONS and request.method == "POST":
            return await self.transition(request, workspace_id, project_id, sprint_id)
        if path == _POINT_CAPACITY and request.method == "PUT":
            return await self.pointCapacity(request, workspace_id, project_id, sprint_id)
        raise HTTPException(status_code=405, detail="Unsupported Sprint command")


# 
