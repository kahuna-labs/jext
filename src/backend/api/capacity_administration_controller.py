from __future__ import annotations

import json
import uuid
from datetime import date, datetime, timezone
from typing import Annotated, Literal, TypeVar, cast

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.datastructures import QueryParams
from starlette.responses import Response
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.api.authorized_content_retrieval_controller import AuthorizedContentRetrievalController, DateRangeQuery
from backend.contracts.json_values import JsonValue
from backend.domain.capacity import (
    AllocationChange,
    AllocationChangeResult,
    AllocationReadScope,
    AvailabilityChange,
    AvailabilityChangeResult,
    AvailabilityReadScope,
    EffectiveTeamProjectSharesServerAggregate,
    ExpectedTeamProjectShareRevision,
    MemberAvailabilityOverrideServerRecord,
    PersonWorkAllocationServerRecord,
    TeamProjectShareInput,
    TeamProjectSharesReplacement,
    TeamShareReadScope,
)
from backend.domain.identity import WorkspaceWorkingTimeBasisServerRecord
from backend.domain.categories import AccessDecisionServerCategory
from backend.domain.invalidation import capacity_working_week_invalidation, capacity_share_invalidation, capacity_availability_invalidation, capacity_allocation_invalidation
from backend.domain.security import AdministrativeAuditEvidenceServerRecord, SecurityResourceScopeServerValue
from backend.persistence.identity_and_workspace_membership_data_access_manager import IdentityAndWorkspaceMembershipDataAccessManager
from backend.persistence.capacity_and_allocation_state_data_access_manager import CapacityAndAllocationStateDataAccessManager
from backend.persistence.project_and_team_participation_data_access_manager import ProjectAndTeamParticipationDataAccessManager
from backend.persistence.sprint_planning_and_delivery_execution_data_access_manager import SprintPlanningAndDeliveryExecutionDataAccessManager
from backend.persistence.security_configuration_and_audit_data_access_manager import SecurityConfigurationAndAuditDataAccessManager
from backend.persistence.live_invalidation_outbox_data_access_manager import InvalidationCueInput, LiveInvalidationOutboxDataAccessManager
from backend.persistence.sql_alchemy_persistence_boundary import SqlAlchemyPersistenceBoundary
from backend.services.authorization_decision_producer import AuthorizationDecisionProducer

__all__ = ["CapacityAdministrationController"]


def _identifier(value: str) -> str:
    if not value or value != value.strip():
        raise ValueError("A canonical identifier is required")
    return value


def _calendar_date(value: object) -> date:
    if not isinstance(value, str):
        raise ValueError("A calendar date is required")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("Invalid calendar date") from exc
    if parsed.isoformat() != value:
        raise ValueError("Expected a YYYY-MM-DD calendar date")
    return parsed


_Identifier = Annotated[str, AfterValidator(_identifier)]
_CalendarDate = Annotated[date, BeforeValidator(_calendar_date)]
_Revision = Annotated[int, Field(ge=0, le=9007199254740991)]
_Percentage = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False)]
_Nonnegative = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class _CapacityRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class _ShareInput(_CapacityRequest):
    projectId: _Identifier
    percentage: _Percentage


class _ExpectedShareRevision(_CapacityRequest):
    projectId: _Identifier
    validFrom: _CalendarDate
    revision: _Revision


class _ShareRequest(_CapacityRequest):
    validFrom: _CalendarDate
    validTo: _CalendarDate | None
    shares: list[_ShareInput]
    expectedRevisions: list[_ExpectedShareRevision]

    def command(self, team_id: str) -> TeamProjectSharesReplacement:
        return TeamProjectSharesReplacement(
            team_id=team_id,
            valid_from=self.validFrom,
            valid_to=self.validTo,
            shares=tuple(
                TeamProjectShareInput(item.projectId, item.percentage)
                for item in self.shares
            ),
            expected_revisions=tuple(
                ExpectedTeamProjectShareRevision(
                    item.projectId, item.validFrom, item.revision
                )
                for item in self.expectedRevisions
            ),
        )


class _IntervalRequest(_CapacityRequest):
    startDate: _CalendarDate
    endDate: _CalendarDate

    @model_validator(mode="after")
    def ordered_interval(self) -> _IntervalRequest:
        if self.endDate < self.startDate:
            raise ValueError("End date precedes start date")
        return self


class _AvailabilityCreateRequest(_IntervalRequest):
    availabilityPercentage: _Percentage


class _AvailabilityUpdateRequest(_AvailabilityCreateRequest):
    revision: _Revision


class _RevisionRequest(_CapacityRequest):
    revision: _Revision


class _WorkingWeekRequest(_CapacityRequest):
    standardWeekHours: _Nonnegative
    revision: _Revision


class _AllocationCreateRequest(_IntervalRequest):
    accountId: _Identifier
    projectId: _Identifier
    weeklyRateUnit: Literal["hours_per_week", "percentage"]
    weeklyRateValue: _Nonnegative
    workType: Literal["epic", "story", "task"] | None
    workId: _Identifier | None

    @model_validator(mode="after")
    def allocation_fields(self) -> _AllocationCreateRequest:
        if self.startDate.weekday() != 0 or self.endDate.weekday() != 6:
            raise ValueError("Allocation dates must cover whole Monday–Sunday weeks")
        if (self.workType is None) != (self.workId is None):
            raise ValueError("Work type and identity must be supplied together")
        return self


class _AllocationUpdateRequest(_AllocationCreateRequest):
    revision: _Revision


class _AffectedShare(_CapacityRequest):
    teamId: _Identifier
    projectId: _Identifier
    startDate: _CalendarDate
    endDate: _CalendarDate | None

    @model_validator(mode="after")
    def ordered_interval(self) -> _AffectedShare:
        if self.endDate is not None and self.endDate < self.startDate:
            raise ValueError("Invalid affected share interval")
        return self


class _AffectedTeam(_IntervalRequest):
    teamId: _Identifier


class _AffectedSprint(_CapacityRequest):
    projectId: _Identifier
    sprintId: _Identifier


class _AffectedReads(_CapacityRequest):
    shares: list[_AffectedShare]
    teamIntervals: list[_AffectedTeam]
    sprintHours: list[_AffectedSprint]


_RequestModel = TypeVar("_RequestModel", bound=_CapacityRequest)


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def _invalid_json_number(value: str) -> object:
    raise ValueError(f"Invalid JSON number: {value}")


async def _body(request: Request, model: type[_RequestModel]) -> _RequestModel:
    try:
        payload = json.loads(
            await request.body(),
            object_pairs_hook=_unique_json_object,
            parse_constant=_invalid_json_number,
        )
        return model.model_validate(payload)
    except (ValueError, UnicodeDecodeError, ValidationError) as exc:
        raise HTTPException(
            status_code=422, detail="Invalid capacity mutation body"
        ) from exc


def _path_id(request: Request, name: str) -> str:
    value = request.path_params.get(name)
    if not isinstance(value, str) or not value or value != value.strip():
        raise HTTPException(status_code=400, detail="Invalid capacity mutation scope")
    return value


def _receipt_effects(
    affected: dict[str, JsonValue], audit_event_id: str
) -> dict[str, JsonValue]:
    # The transaction owner supplies these scopes and the ID of its audit write.
    # An empty scope list must never be substituted for unknown affected reads.
    _identifier(audit_event_id)
    return cast(
        dict[str, JsonValue],
        _AffectedReads.model_validate(affected).model_dump(mode="json"),
    )


def _check_revision(
    expected: int | None,
    previous_revision: int | None,
    saved_revision: int,
    deleted: bool,
) -> None:
    if expected != previous_revision or (deleted and expected is None):
        raise ValueError("Committed change does not match its revision basis")
    if not deleted and (
        saved_revision != 0 if expected is None else saved_revision <= expected
    ):
        raise ValueError("Committed change has an invalid revision")


class CapacityAdministrationController:
    """Own protected capacity-input mutations and their confirmed results."""

    def __init__(self, protected_request: FastApiProtectedRequestDependency,
                 persistence: SqlAlchemyPersistenceBoundary, authorization: AuthorizationDecisionProducer,
                 authorized_content: AuthorizedContentRetrievalController) -> None:
        self._protected_request = protected_request
        self._persistence = persistence
        self._authorization = authorization
        self._authorized_content = authorized_content

    async def readAvailabilityPeriods(self, workspace_id: str, account_id: str, query: QueryParams,
                                      context: AdmittedRequestContext) -> Response:
        if context.workspace_id != workspace_id:
            raise HTTPException(403, "Workspace context mismatch")
        return await self._authorized_content.readAvailabilityPeriods(workspace_id, account_id, query, context)

    async def readAllocationDetail(self, workspace_id: str, team_id: str, allocation_id: str, query: QueryParams,
                                   context: AdmittedRequestContext) -> Response:
        if context.workspace_id != workspace_id:
            raise HTTPException(403, "Workspace context mismatch")
        interval = DateRangeQuery.from_query(query)
        return await self._authorized_content.readAllocation(workspace_id, team_id, allocation_id, interval=interval, context=context)

    async def readAllocationChoices(self, request: Request) -> Response:
        await self._admit(request)
        return await self._authorized_content.readAllocationChoices(request)

    async def _admit(self, request: Request) -> AdmittedRequestContext:
        # Router-level dependencies do not pass their result to this handler.
        context = await self._protected_request.protectedRequest(request)
        if context.workspace_id != _path_id(request, "workspace_id"):
            raise HTTPException(status_code=400, detail="Invalid workspace context")
        return context

    def _require(self, db: Session, context: AdmittedRequestContext, scope: SecurityResourceScopeServerValue,
                 action: str, kind: str, target: str, fields: tuple[str | None, ...] = (None,),
                 relationship: str | None = None) -> None:
        for field in fields:
            d = self._authorization.evaluate(scope, action, session=db, principal_id=context.account_id,
                resource_kind=kind, resource_id=target, field=field, relationship=relationship)
            if (d.principal_id != context.account_id or d.workspace_id != scope.workspace_id
                or d.resource_kind != kind or d.resource_id != target or d.action != action
                or d.field != field or d.relationship != relationship or d.restrictions):
                raise HTTPException(503, "Capacity authorization unavailable")
            if d.decision != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(403 if d.decision == AccessDecisionServerCategory.DENIED else 503,
                                    "Capacity authorization unavailable")

    def _current(self, db: Session, context: AdmittedRequestContext, workspace_id: str) -> None:
        state = self._authorization._current_workspace_session(db, context, workspace_id)
        if state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(403 if state == AccessDecisionServerCategory.DENIED else 503, "Workspace session unavailable")

    def _affected(self, db: Session, context: AdmittedRequestContext, workspace_id: str,
                  teams: set[str], start: date, end: date | None,
                  shares: frozenset[tuple[str, str]] | set[tuple[str, str]] = frozenset()) -> dict[str, JsonValue]:
        sprint = self._persistence.participants["sprint"]
        if not isinstance(sprint, SprintPlanningAndDeliveryExecutionDataAccessManager):
            raise RuntimeError("Sprint persistence unavailable")
        def allowed(scope: SecurityResourceScopeServerValue, action: str, kind: str, target: str) -> bool:
            try:
                self._require(db, context, scope, action, kind, target, (None, "id"))
                return True
            except HTTPException:
                return False
        visible_teams = {team for team in teams if allowed(SecurityResourceScopeServerValue(workspace_id, "team", team), "team_read", "team", team)}
        sprint_rows: list[JsonValue] = []
        for item in sprint.readSearchCandidates(db, workspace_id=workspace_id).sprints:
            if item.team_id not in teams or item.end_date < start or (end is not None and item.start_date > end):
                continue
            scope = SecurityResourceScopeServerValue(workspace_id, "project", item.project_id)
            if (allowed(scope, "project_read", "project", item.project_id)
                and allowed(scope, "sprint_read", "sprint", item.id)):
                sprint_rows.append({"projectId": item.project_id, "sprintId": item.id})
        return {"shares": [{"teamId": team, "projectId": project, "startDate": start.isoformat(),
                            "endDate": end.isoformat() if end else None} for team, project in sorted(shares)],
                "teamIntervals": [{"teamId": team, "startDate": start.isoformat(),
                                   "endDate": (end or date.max).isoformat()} for team in sorted(visible_teams)],
                "sprintHours": sprint_rows}

    def _audit_cues(self, db: Session, context: AdmittedRequestContext, workspace_id: str,
                    action: str, resource: str, scope: dict[str, JsonValue], changed: dict[str, JsonValue],
                    cues: list[tuple[str, dict[str, JsonValue]]]) -> str:
        audit = self._persistence.participants["security"]
        outbox = self._persistence.participants["outbox"]
        if not isinstance(audit, SecurityConfigurationAndAuditDataAccessManager) or not isinstance(outbox, LiveInvalidationOutboxDataAccessManager):
            raise RuntimeError("Capacity effects unavailable")
        audit_id = str(uuid.uuid4())
        audit.recordAudit(db, evidence=AdministrativeAuditEvidenceServerRecord(id=audit_id, actor_id=context.account_id,
            action=action, resource=resource, scope={"workspaceId": workspace_id, **scope}, result="success",
            changed_values=changed, reason=None, recorded_at_utc=datetime.now(timezone.utc)))
        for kind, cue_scope in cues:
            outbox.addCue(db, InvalidationCueInput(workspace_id=workspace_id, scope=cue_scope, kind=kind))
        return audit_id

    @staticmethod
    def _require_method(request: Request, *methods: str) -> None:
        if request.method not in methods:
            raise HTTPException(status_code=405, detail="Method not allowed")

    async def share(self, request: Request) -> JSONResponse:
        self._require_method(request, "PUT")
        return await self.changeProjectShares(request)

    async def saveProjectShares(self, request: Request) -> JSONResponse:
        self._require_method(request, "PUT")
        return await self.changeProjectShares(request)

    async def saveAvailability(self, request: Request) -> JSONResponse:
        self._require_method(request, "POST", "PATCH")
        return await self.changeAvailability(request)

    async def deleteAvailability(self, request: Request) -> JSONResponse:
        self._require_method(request, "DELETE")
        return await self.changeAvailability(request)

    async def saveWorkingWeek(self, request: Request) -> JSONResponse:
        self._require_method(request, "PUT")
        return await self.changeWorkingWeek(request)

    async def saveAllocation(self, request: Request) -> JSONResponse:
        self._require_method(request, "POST", "PATCH")
        return await self.changeAllocation(request)

    async def deleteAllocation(self, request: Request) -> JSONResponse:
        self._require_method(request, "DELETE")
        return await self.changeAllocation(request)

    async def changeProjectShares(self, request: Request) -> JSONResponse:
        self._require_method(request, "PUT")
        context = await self._admit(request)
        workspace_id, team_id = _path_id(request, "workspace_id"), _path_id(request, "team_id")
        body = await _body(request, _ShareRequest)
        try:
            command = body.command(team_id)
        except ValueError as exc:
            raise HTTPException(422, "Invalid Team share set") from exc
        def commit(db: Session) -> dict[str, JsonValue]:
            self._current(db, context, workspace_id)
            team_scope = SecurityResourceScopeServerValue(workspace_id, "team", team_id)
            self._require(db, context, team_scope, "capacity_share_update", "team", team_id,
                          (None, "percentage", "validFrom", "validTo"))
            capacity = self._persistence.participants["capacity"]
            if not isinstance(capacity, CapacityAndAllocationStateDataAccessManager):
                raise RuntimeError("Capacity persistence unavailable")
            try:
                previous, projects = capacity.readProjectShares(db, TeamShareReadScope(workspace_id, team_id,
                    command.valid_from, command.valid_to))
            except ValueError as exc:
                raise HTTPException(404, "Team not found") from exc
            if {item.project_id for item in command.shares} != {item.id for item in projects}:
                raise HTTPException(422, "Share set must cover the Team's Projects")
            for project in projects:
                project_scope = SecurityResourceScopeServerValue(workspace_id, "project", project.id)
                self._require(db, context, project_scope, "administration_project_read", "project", project.id, (None, "id"))
                self._require(db, context, project_scope, "administration_project_read", "project", project.id, relationship="team")
            project_ids = {item.project_id for item in command.shares} | {item.project_id for item in command.expected_revisions}
            if not project_ids.issubset({item.id for item in projects}):
                raise HTTPException(422, "Share Project outside Team")
            participation = self._persistence.participants["participation"]
            if not isinstance(participation, ProjectAndTeamParticipationDataAccessManager):
                raise RuntimeError("Team persistence unavailable")
            all_teams = participation.reads(db, workspace_id=workspace_id).teams
            selected = next((team for team in all_teams if team.id == team_id), None)
            if selected is None:
                raise HTTPException(404, "Team not found")
            members = set(selected.member_account_ids)
            related_teams = {team.id for team in all_teams if team.id == team_id or members.intersection(team.member_account_ids)}
            affected = self._affected(db, context, workspace_id, related_teams, command.valid_from, command.valid_to,
                                      {(team_id, project_id) for project_id in project_ids})
            try:
                saved = capacity.saveProjectShares(db, command)
            except RuntimeError as exc:
                raise HTTPException(409, "Team share set is stale") from exc
            if any(item.revision > (1 << 53) - 1 for item in saved.shares):
                raise HTTPException(409, "Team share revision unavailable")
            audit_id = self._audit_cues(db, context, workspace_id, "capacity_share_update", "team", {"teamId": team_id},
                {"shares": [{"projectId": item.project_id, "percentage": item.percentage} for item in command.shares]},
                [capacity_share_invalidation(team_id, project_id, command.valid_from, command.valid_to) for project_id in sorted(project_ids)])
            return self.buildShareReceipt(workspace_id, command, saved, affected, audit_id)
        return JSONResponse(await run_in_threadpool(self._persistence.runTransaction, commit))

    async def changeAvailability(self, request: Request) -> JSONResponse:
        self._require_method(request, "POST", "PATCH", "DELETE")
        context = await self._admit(request)
        workspace_id, account_id = _path_id(request, "workspace_id"), _path_id(request, "account_id")
        kind: Literal["create", "update", "delete"] = {"POST": "create", "PATCH": "update", "DELETE": "delete"}[request.method]  # type: ignore[assignment]
        period_id = str(uuid.uuid4()) if kind == "create" else _path_id(request, "period_id")
        body: _AvailabilityCreateRequest | _AvailabilityUpdateRequest | _RevisionRequest
        if kind == "create":
            body = await _body(request, _AvailabilityCreateRequest)
        elif kind == "update":
            body = await _body(request, _AvailabilityUpdateRequest)
        else:
            body = await _body(request, _RevisionRequest)
        expected = body.revision if isinstance(body, (_AvailabilityUpdateRequest, _RevisionRequest)) else None
        def commit(db: Session) -> dict[str, JsonValue]:
            self._current(db, context, workspace_id)
            workspace = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            action = "capacity_availability_" + kind
            target_kind, target = ("account", account_id) if kind == "create" else ("availability_period", period_id)
            fields: tuple[str | None, ...] = (None,) if kind == "delete" else (None, "startDate", "endDate", "availabilityPercentage")
            self._require(db, context, workspace, action, target_kind, target, fields)
            self._require(db, context, workspace, "workspace_account_read", "account", account_id, (None, "id"))
            if kind != "create":
                self._require(db, context, workspace, "capacity_availability_period_read", "availability_period", period_id,
                              (None, "periodId", "startDate", "endDate", "availabilityPercentage", "revision"))
            identity = self._persistence.participants["identity"]
            capacity = self._persistence.participants["capacity"]
            participation = self._persistence.participants["participation"]
            if not (isinstance(identity, IdentityAndWorkspaceMembershipDataAccessManager)
                    and isinstance(capacity, CapacityAndAllocationStateDataAccessManager)
                    and isinstance(participation, ProjectAndTeamParticipationDataAccessManager)):
                raise RuntimeError("Capacity persistence unavailable")
            accounts, memberships = identity.facts(db, workspace_id=workspace_id, account_id=account_id)
            if len(accounts) != 1 or len(memberships) != 1 or not accounts[0].active or not memberships[0].active:
                raise HTTPException(422, "Active member unavailable")
            previous = None if kind == "create" else capacity.readAvailabilityPeriod(db, workspace_id=workspace_id, period_id=period_id)
            if kind != "create" and (previous is None or previous.account_id != account_id or previous.revision != expected
                                    or (expected is not None and expected >= (1 << 53) - 1 and kind != "delete")):
                raise HTTPException(409, "Availability revision conflict")
            record = None
            if isinstance(body, _AvailabilityCreateRequest):
                if any(row.id != period_id for row in capacity.readAvailabilityPeriods(db,
                    AvailabilityReadScope(workspace_id, account_id, body.startDate, body.endDate))):
                    raise HTTPException(409, "Availability periods overlap")
                record = MemberAvailabilityOverrideServerRecord(period_id, workspace_id, account_id,
                    body.startDate, body.endDate, body.availabilityPercentage, 0 if expected is None else expected)
            change = AvailabilityChange(kind, workspace_id, account_id, period_id, expected, record)
            try:
                saved = capacity.changeAvailability(db, change)
            except RuntimeError as exc:
                raise HTTPException(409, "Availability revision conflict") from exc
            facts = participation.reads(db, workspace_id=workspace_id)
            teams = {team.id for team in facts.teams if account_id in team.member_account_ids}
            affected = self._affected(db, context, workspace_id, teams, saved.affected_start, saved.affected_end)
            audit_id = self._audit_cues(db, context, workspace_id, action, "availability_period",
                {"accountId": account_id, "periodId": period_id},
                {"before": self.buildAvailabilityResult(previous, False, previous.start_date, previous.end_date) if previous else None,
                 "after": self.buildAvailabilityResult(saved.record, False, saved.record.start_date, saved.record.end_date) if not saved.deleted else None},
                [capacity_availability_invalidation(account_id, saved.affected_start, saved.affected_end)])
            return self.buildAvailabilityReceipt(saved, expected, affected, audit_id)
        return JSONResponse(await run_in_threadpool(self._persistence.runTransaction, commit))

    async def changeWorkingWeek(self, request: Request) -> JSONResponse:
        self._require_method(request, "PUT")
        context = await self._admit(request)
        workspace_id = _path_id(request, "workspace_id")
        body = await _body(request, _WorkingWeekRequest)

        def commit(db: Session) -> dict[str, JsonValue]:
            state = self._authorization._current_workspace_session(db, context, workspace_id)
            if state != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(403 if state == AccessDecisionServerCategory.DENIED else 503, "Workspace session unavailable")
            scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            for field in (None, "standardWeekHours"):
                decision = self._authorization.evaluate(scope, "capacity_working_week_update", session=db,
                    principal_id=context.account_id, resource_kind="workspace", resource_id=workspace_id, field=field)
                if (decision.principal_id != context.account_id or decision.workspace_id != workspace_id
                    or decision.resource_kind != "workspace" or decision.resource_id != workspace_id
                    or decision.action != "capacity_working_week_update" or decision.field != field
                    or decision.relationship is not None or decision.restrictions):
                    raise HTTPException(503, "Working-week authorization unavailable")
                if decision.decision != AccessDecisionServerCategory.ALLOWED:
                    raise HTTPException(403 if decision.decision == AccessDecisionServerCategory.DENIED else 503,
                                        "Working-week authorization unavailable")
            identity = self._persistence.participants["identity"]
            participation = self._persistence.participants["participation"]
            sprint = self._persistence.participants["sprint"]
            audit = self._persistence.participants["security"]
            outbox = self._persistence.participants["outbox"]
            if not (isinstance(identity, IdentityAndWorkspaceMembershipDataAccessManager)
                and isinstance(participation, ProjectAndTeamParticipationDataAccessManager)
                and isinstance(sprint, SprintPlanningAndDeliveryExecutionDataAccessManager)
                and isinstance(audit, SecurityConfigurationAndAuditDataAccessManager)
                and isinstance(outbox, LiveInvalidationOutboxDataAccessManager)):
                raise RuntimeError("Capacity persistence unavailable")
            previous = identity.readWorkingWeek(db, workspace_id=workspace_id)
            if previous is None or previous.revision != body.revision or body.revision >= (1 << 53) - 1:
                raise HTTPException(409, "Working-week revision conflict")
            facts = participation.reads(db, workspace_id=workspace_id)
            sprint_candidates = sprint.readSearchCandidates(db, workspace_id=workspace_id).sprints
            def disclosed(target_scope: SecurityResourceScopeServerValue, action: str, kind: str, target: str) -> bool:
                checks = [self._authorization.evaluate(target_scope, action, session=db, principal_id=context.account_id,
                    resource_kind=kind, resource_id=target, field=field) for field in (None, "id")]
                return all(d.principal_id == context.account_id and d.workspace_id == workspace_id
                    and d.resource_kind == kind and d.resource_id == target and d.action == action
                    and d.field == field and d.relationship is None and not d.restrictions
                    and d.decision == AccessDecisionServerCategory.ALLOWED
                    for field, d in zip((None, "id"), checks, strict=True))
            affected: dict[str, JsonValue] = {"shares": [],
                "teamIntervals": [{"teamId": team.id, "startDate": "0001-01-01", "endDate": "9999-12-31"}
                    for team in facts.teams if disclosed(SecurityResourceScopeServerValue(workspace_id, "team", team.id), "team_read", "team", team.id)],
                "sprintHours": [{"projectId": item.project_id, "sprintId": item.id} for item in sprint_candidates
                    if disclosed(SecurityResourceScopeServerValue(workspace_id, "project", item.project_id), "project_read", "project", item.project_id)
                    and disclosed(SecurityResourceScopeServerValue(workspace_id, "project", item.project_id), "sprint_read", "sprint", item.id)]}
            basis = identity.saveWorkingWeek(db, workspace_id=workspace_id,
                standard_week_hours=body.standardWeekHours, expected_revision=body.revision)
            audit_id = str(uuid.uuid4())
            audit.recordAudit(db, evidence=AdministrativeAuditEvidenceServerRecord(
                id=audit_id, actor_id=context.account_id, action="capacity_working_week_update", resource="workspace",
                scope={"workspaceId": workspace_id}, result="success",
                changed_values={"standardWeekHours": {"before": previous.standard_week_hours, "after": basis.standard_week_hours}},
                reason=None, recorded_at_utc=datetime.now(timezone.utc)))
            kind, cue_scope = capacity_working_week_invalidation()
            outbox.addCue(db, InvalidationCueInput(workspace_id=workspace_id, scope=cue_scope, kind=kind))
            outbox.addCue(db, InvalidationCueInput(workspace_id=workspace_id, scope={}, kind="administration.audit.changed"))
            return self.buildWorkingWeekReceipt(basis, body.revision, affected, audit_id)
        try:
            result = await run_in_threadpool(self._persistence.runTransaction, commit)
        except LookupError as exc:
            raise HTTPException(409, "Working-week revision conflict") from exc
        return JSONResponse(result)

    async def changeAllocation(self, request: Request) -> JSONResponse:
        self._require_method(request, "POST", "PATCH", "DELETE")
        context = await self._admit(request)
        workspace_id, team_id = _path_id(request, "workspace_id"), _path_id(request, "team_id")
        kind: Literal["create", "update", "delete"] = {"POST": "create", "PATCH": "update", "DELETE": "delete"}[request.method]  # type: ignore[assignment]
        allocation_id = str(uuid.uuid4()) if kind == "create" else _path_id(request, "allocation_id")
        body: _AllocationCreateRequest | _AllocationUpdateRequest | _RevisionRequest
        if kind == "create":
            body = await _body(request, _AllocationCreateRequest)
        elif kind == "update":
            body = await _body(request, _AllocationUpdateRequest)
        else:
            body = await _body(request, _RevisionRequest)
        expected = body.revision if isinstance(body, (_AllocationUpdateRequest, _RevisionRequest)) else None
        def commit(db: Session) -> dict[str, JsonValue]:
            self._current(db, context, workspace_id)
            team_scope = SecurityResourceScopeServerValue(workspace_id, "team", team_id)
            action = "capacity_allocation_" + kind
            target_kind, target = ("team", team_id) if kind == "create" else ("allocation", allocation_id)
            fields: tuple[str | None, ...] = (None,) if kind == "delete" else (None, "projectId", "startDate", "endDate", "weeklyRateUnit", "weeklyRateValue", "workType", "workId")
            if kind == "create":
                fields += ("accountId",)
            self._require(db, context, team_scope, action, target_kind, target, fields)
            capacity = self._persistence.participants["capacity"]
            participation = self._persistence.participants["participation"]
            identity = self._persistence.participants["identity"]
            if not (isinstance(capacity, CapacityAndAllocationStateDataAccessManager)
                    and isinstance(participation, ProjectAndTeamParticipationDataAccessManager)
                    and isinstance(identity, IdentityAndWorkspaceMembershipDataAccessManager)):
                raise RuntimeError("Capacity persistence unavailable")
            previous = None
            if kind != "create":
                self._require(db, context, team_scope, "capacity_allocation_detail_read", "allocation", allocation_id,
                    (None, "id", "accountId", "projectId", "startDate", "endDate", "revision"))
                previous = capacity.readAllocation(db, AllocationReadScope(workspace_id, team_id, allocation_id, date.min, date.max))
                if previous is None or previous.revision != expected or (expected is not None and expected >= (1 << 53) - 1 and kind != "delete"):
                    raise HTTPException(409, "Allocation revision conflict")
            record = None
            if isinstance(body, _AllocationCreateRequest):
                if previous is not None and previous.account_id != body.accountId:
                    raise HTTPException(422, "Allocation member cannot change")
                record = PersonWorkAllocationServerRecord(allocation_id, workspace_id, body.accountId, body.projectId,
                    body.startDate, body.endDate, body.weeklyRateUnit, body.weeklyRateValue,
                    body.workType, body.workId, 0 if expected is None else expected)
            candidate = record if record is not None else previous
            if candidate is None:
                raise HTTPException(409, "Allocation unavailable")
            facts = participation.reads(db, workspace_id=workspace_id)
            team = next((item for item in facts.teams if item.id == team_id), None)
            projects = {item.id for item in facts.projects if item.team_id == team_id}
            accounts, memberships = identity.facts(db, workspace_id=workspace_id, account_id=candidate.account_id)
            if (team is None or candidate.account_id not in team.member_account_ids or candidate.project_id not in projects
                    or len(accounts) != 1 or len(memberships) != 1 or not accounts[0].active or not memberships[0].active):
                raise HTTPException(422, "Allocation member or Project outside Team")
            workspace = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            self._require(db, context, workspace, "workspace_account_read", "account", candidate.account_id, (None, "id"))
            for project_id in {candidate.project_id} | ({previous.project_id} if previous else set()):
                project_scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
                self._require(db, context, project_scope, "administration_project_read", "project", project_id, (None, "id"))
                self._require(db, context, project_scope, "administration_project_read", "project", project_id, relationship="team")
            if record is not None and any(item.id != allocation_id and item.account_id == record.account_id
                    and item.project_id == record.project_id and item.start_date <= record.end_date and record.start_date <= item.end_date
                    for item in capacity.readTeamAllocations(db, workspace_id=workspace_id, team_id=team_id)):
                raise HTTPException(409, "Allocation intervals overlap")
            try:
                saved = capacity.changeAllocation(db, AllocationChange(kind, workspace_id, team_id, allocation_id, expected, record))
            except RuntimeError as exc:
                raise HTTPException(409, "Allocation revision conflict") from exc
            except ValueError as exc:
                raise HTTPException(422, "Invalid allocation relationship") from exc
            intervals = [item for item in (previous, None if saved.deleted else saved.record) if item is not None]
            start = min(item.start_date for item in intervals)
            end = max(item.end_date for item in intervals)
            related_teams = {item.id for item in facts.teams if candidate.account_id in item.member_account_ids}
            affected = self._affected(db, context, workspace_id, related_teams, start, end)
            cues = [capacity_allocation_invalidation(team_id, item.account_id, item.project_id, item.start_date, item.end_date)
                    for item in intervals]
            cues.append(("administration.audit.changed", {}))
            audit_id = self._audit_cues(db, context, workspace_id, action, "allocation", {"teamId": team_id, "allocationId": allocation_id},
                {"before": self.buildAllocationResult(previous, False) if previous else None,
                 "after": self.buildAllocationResult(saved.record, False) if not saved.deleted else None}, cues)
            return self.buildAllocationReceipt(team_id, saved, expected, affected, audit_id)
        return JSONResponse(await run_in_threadpool(self._persistence.runTransaction, commit))

    #
    def buildAvailabilityResult(
        self,
        record: MemberAvailabilityOverrideServerRecord,
        deleted: bool,
        affected_start: date,
        affected_end: date,
    ) -> dict[str, JsonValue]:
        result: dict[str, JsonValue] = {
            "workspaceId": record.workspace_id,
            "periodId": record.id,
            "accountId": record.account_id,
            "deleted": deleted,
            "affectedStartDate": affected_start.isoformat(),
            "affectedEndDate": affected_end.isoformat(),
        }
        if not deleted:
            result.update(
                {
                    "startDate": record.start_date.isoformat(),
                    "endDate": record.end_date.isoformat(),
                    "availabilityPercentage": record.availability_percentage,
                    "revision": record.revision,
                }
            )
        return result

    #
    def buildWorkingWeekResult(
        self,
        basis: WorkspaceWorkingTimeBasisServerRecord,
        workspace_revision: int,
    ) -> dict[str, JsonValue]:
        if workspace_revision != basis.revision:
            raise ValueError("Working-time basis must use the workspace revision")
        return {
            "workspaceId": basis.workspace_id,
            "standardWeekHours": basis.standard_week_hours,
            "workspaceRevision": workspace_revision,
            "basisRevision": basis.revision,
            "affectedCapacityScope": {"workspaceId": basis.workspace_id},
        }

    #
    def buildAllocationResult(
        self, record: PersonWorkAllocationServerRecord, deleted: bool
    ) -> dict[str, JsonValue]:
        result: dict[str, JsonValue] = {
            "workspaceId": record.workspace_id,
            "allocationId": record.id,
            "accountId": record.account_id,
            "projectId": record.project_id,
            "startDate": record.start_date.isoformat(),
            "endDate": record.end_date.isoformat(),
            "deleted": deleted,
        }
        if not deleted:
            result.update(
                {
                    "weeklyRateUnit": record.weekly_rate_unit,
                    "weeklyRateValue": record.weekly_rate_value,
                    "workType": record.work_type,
                    "workId": record.work_id,
                    "revision": record.revision,
                }
            )
        return result

    def buildShareReceipt(
        self,
        workspace_id: str,
        command: TeamProjectSharesReplacement,
        saved: EffectiveTeamProjectSharesServerAggregate,
        affected: dict[str, JsonValue],
        audit_event_id: str,
    ) -> dict[str, JsonValue]:
        """Serialize the share set and evidence returned by a committed transaction."""
        _identifier(workspace_id)
        if saved.team_id != command.team_id:
            raise ValueError("Share result is outside the Team")
        changed = [
            row
            for row in saved.shares
            if row.valid_from == command.valid_from and row.valid_to == command.valid_to
        ]
        if len(changed) != len(command.shares):
            raise ValueError("Committed share set does not match the command")
        shares: list[JsonValue] = []
        for intended in command.shares:
            rows = [row for row in changed if row.project_id == intended.project_id]
            if len(rows) != 1 or rows[0].percentage != intended.percentage:
                raise ValueError("Committed share does not match the command")
            prior = [
                item.revision
                for item in command.expected_revisions
                if item.project_id == intended.project_id
            ]
            expected = max(prior) if prior else None
            if rows[0].revision < 0 or (
                expected is not None and rows[0].revision <= expected
            ):
                raise ValueError("Committed share revision did not advance")
            shares.append(
                {
                    "projectId": intended.project_id,
                    "percentage": intended.percentage,
                    "expectedRevision": expected,
                    "revision": rows[0].revision,
                }
            )
        return {
            "workspaceId": workspace_id,
            "teamId": command.team_id,
            "startDate": command.valid_from.isoformat(),
            "endDate": command.valid_to.isoformat() if command.valid_to else None,
            "shares": shares,
            "expectedRevisions": [
                {
                    "projectId": item.project_id,
                    "validFrom": item.valid_from.isoformat(),
                    "revision": item.revision,
                }
                for item in command.expected_revisions
            ],
            "affected": _receipt_effects(affected, audit_event_id),
            "auditEventId": audit_event_id,
        }

    def buildAvailabilityReceipt(
        self,
        change: AvailabilityChangeResult,
        expected_revision: int | None,
        affected: dict[str, JsonValue],
        audit_event_id: str,
    ) -> dict[str, JsonValue]:
        record, previous = change.record, change.previous
        if previous is not None and (
            previous.id != record.id
            or previous.workspace_id != record.workspace_id
            or previous.account_id != record.account_id
            or (change.deleted and previous != record)
        ):
            raise ValueError("Availability result has an inconsistent prior record")
        _check_revision(
            expected_revision,
            previous.revision if previous else None,
            record.revision,
            change.deleted,
        )
        result = self.buildAvailabilityResult(
            record, change.deleted, change.affected_start, change.affected_end
        )
        intervals: list[JsonValue] = []
        for interval in (change.old_interval, change.new_interval):
            if interval is not None:
                item: JsonValue = {
                    "startDate": interval[0].isoformat(),
                    "endDate": interval[1].isoformat(),
                }
                if item not in intervals:
                    intervals.append(item)
        period: dict[str, JsonValue] | None = (
            None
            if change.deleted
            else {
                "startDate": record.start_date.isoformat(),
                "endDate": record.end_date.isoformat(),
                "availabilityPercentage": record.availability_percentage,
                "revision": record.revision,
            }
        )
        result.update(
            {
                "kind": "delete" if change.deleted else "save",
                "expectedRevision": expected_revision,
                "period": period,
                "affectedIntervals": intervals,
                "affected": _receipt_effects(affected, audit_event_id),
                "auditEventId": audit_event_id,
            }
        )
        return result

    def buildWorkingWeekReceipt(
        self,
        basis: WorkspaceWorkingTimeBasisServerRecord,
        expected_revision: int,
        affected: dict[str, JsonValue],
        audit_event_id: str,
    ) -> dict[str, JsonValue]:
        if expected_revision < 0 or basis.revision <= expected_revision:
            raise ValueError("Committed workspace revision did not advance")
        result = self.buildWorkingWeekResult(basis, basis.revision)
        result.update(
            {
                "expectedWorkspaceRevision": expected_revision,
                "affected": _receipt_effects(affected, audit_event_id),
                "auditEventId": audit_event_id,
            }
        )
        return result

    def buildAllocationReceipt(
        self,
        team_id: str,
        change: AllocationChangeResult,
        expected_revision: int | None,
        affected: dict[str, JsonValue],
        audit_event_id: str,
    ) -> dict[str, JsonValue]:
        _identifier(team_id)
        record, previous = change.record, change.previous
        if previous is not None and (
            previous.id != record.id
            or previous.workspace_id != record.workspace_id
            or previous.account_id != record.account_id
            or (change.deleted and previous != record)
        ):
            raise ValueError("Allocation result has an inconsistent prior record")
        _check_revision(
            expected_revision,
            previous.revision if previous else None,
            record.revision,
            change.deleted,
        )
        result = self.buildAllocationResult(record, change.deleted)
        result.update(
            {
                "kind": "delete" if change.deleted else "save",
                "teamId": team_id,
                "expectedRevision": expected_revision,
                "allocation": None
                if change.deleted
                else {
                    "weeklyRateUnit": record.weekly_rate_unit,
                    "weeklyRateValue": record.weekly_rate_value,
                    "workType": record.work_type,
                    "workId": record.work_id,
                    "revision": record.revision,
                },
                "affected": _receipt_effects(affected, audit_event_id),
                "auditEventId": audit_event_id,
            }
        )
        return result


#
