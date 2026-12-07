from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import TYPE_CHECKING, Literal, cast

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import NoResultFound
from starlette.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.contracts.json_values import JsonValue
from backend.domain.capacity import (
    CapacityInputReadScope,
    CapacityInputs,
    EffectiveTeamProjectSharesServerAggregate,
    MemberAvailabilityOverrideServerRecord,
    PersonWorkAllocationServerRecord,
    select_effective_project_allocation,
    weekly_available_hours,
)
from backend.domain.categories import AccessDecisionServerCategory
from backend.domain.identity import (
    WorkspaceMembershipServerRecord,
    WorkspaceWorkingTimeBasisServerRecord,
)
from backend.domain.participation import (
    DeliveryTeamParticipationServerRecord,
    ProjectDeliveryAssociationServerRecord,
)
from backend.domain.security import (
    ScopedAccessDecisionServerValue,
    SecurityResourceScopeServerValue,
)
from backend.persistence.capacity_and_allocation_state_data_access_manager import (
    CapacityAndAllocationStateDataAccessManager,
)
from backend.persistence.identity_and_workspace_membership_data_access_manager import (
    IdentityAndWorkspaceMembershipDataAccessManager,
)
from backend.persistence.project_and_team_participation_data_access_manager import (
    ProjectAndTeamParticipationDataAccessManager,
)
from backend.persistence.sprint_planning_and_delivery_execution_data_access_manager import (
    SprintPlanningAndDeliveryExecutionDataAccessManager,
)

if TYPE_CHECKING:
    from backend.persistence.sql_alchemy_persistence_boundary import (
        SqlAlchemyPersistenceBoundary,
    )
    from backend.services.authorization_decision_producer import (
        AuthorizationDecisionProducer,
    )

__all__ = ["CapacityCalculationController"]


@dataclass(frozen=True)
class _CapacityProjectionFacts:
    selected_team: DeliveryTeamParticipationServerRecord
    teams: tuple[DeliveryTeamParticipationServerRecord, ...]
    projects: tuple[ProjectDeliveryAssociationServerRecord, ...]
    members: tuple[WorkspaceMembershipServerRecord, ...] | None
    inputs: CapacityInputs


def _add_unresolved(reasons: list[str], reason: str) -> None:
    if reason not in reasons:
        reasons.append(reason)


def _overlaps(start: date, end: date, other_start: date, other_end: date) -> bool:
    return start <= other_end and other_start <= end


def _share_set_resolved(
    team: DeliveryTeamParticipationServerRecord,
    associations: Sequence[ProjectDeliveryAssociationServerRecord],
    aggregates: Sequence[EffectiveTeamProjectSharesServerAggregate],
    start_date: date,
    end_date: date,
) -> bool:
    project_ids = {
        association.id
        for association in associations
        if association.workspace_id == team.workspace_id
        and association.team_id == team.id
    }
    matching = [aggregate for aggregate in aggregates if aggregate.team_id == team.id]
    if not project_ids or len(matching) != 1:
        return False

    applicable = []
    boundaries = {start_date}
    for share in matching[0].shares:
        valid_to = share.valid_to
        if valid_to is not None and valid_to < share.valid_from:
            return False
        if share.valid_from > end_date or (
            valid_to is not None and valid_to < start_date
        ):
            continue
        if share.project_id not in project_ids:
            return False
        percentage = Decimal(str(share.percentage))
        if not percentage.is_finite() or not Decimal(0) <= percentage <= Decimal(100):
            return False
        applicable.append(share)
        if start_date < share.valid_from <= end_date:
            boundaries.add(share.valid_from)
        if valid_to is not None and start_date <= valid_to < end_date:
            boundaries.add(valid_to + timedelta(days=1))

    for boundary in sorted(boundaries):
        effective = [
            share
            for share in applicable
            if share.valid_from <= boundary
            and (share.valid_to is None or boundary <= share.valid_to)
        ]
        effective_ids = [share.project_id for share in effective]
        if len(effective_ids) != len(set(effective_ids)):
            return False
        if set(effective_ids) != project_ids:
            return False
        if sum(
            (Decimal(str(share.percentage)) for share in effective),
            Decimal(0),
        ) != Decimal(100):
            return False
    return True


def _allocation_attribution_resolved(
    allocation: PersonWorkAllocationServerRecord,
    start_date: date,
    end_date: date,
    memberships: Sequence[WorkspaceMembershipServerRecord] | None,
    teams: Sequence[DeliveryTeamParticipationServerRecord] | None,
    associations: Sequence[ProjectDeliveryAssociationServerRecord] | None,
    shares: Sequence[EffectiveTeamProjectSharesServerAggregate] | None,
) -> bool:
    if memberships is None or teams is None or associations is None or shares is None:
        return False
    matching_members = [
        member
        for member in memberships
        if member.workspace_id == allocation.workspace_id
        and member.account_id == allocation.account_id
        and member.active
    ]
    member_teams = [
        team
        for team in teams
        if team.workspace_id == allocation.workspace_id
        and allocation.account_id in team.member_account_ids
    ]
    if len(matching_members) != 1 or len(member_teams) != 1:
        return False
    team = member_teams[0]
    if not any(
        association.workspace_id == allocation.workspace_id
        and association.id == allocation.project_id
        and association.team_id == team.id
        for association in associations
    ):
        return False
    start = max(start_date, allocation.start_date)
    end = min(end_date, allocation.end_date)
    if not _share_set_resolved(team, associations, shares, start, end):
        return False
    aggregate = next(item for item in shares if item.team_id == team.id)
    applicable = [
        share
        for share in aggregate.shares
        if share.project_id == allocation.project_id
        and share.valid_from <= end
        and (share.valid_to is None or share.valid_to >= start)
    ]
    return bool(applicable) and all(
        select_effective_project_allocation(
            effective_date=max(start, share.valid_from),
            team_claim_count=len(member_teams),
            default=share,
            override=allocation,
        )
        is allocation
        for share in applicable
    )


class CapacityCalculationController:
    """Calculate capacity from confirmed inputs without owning input mutations."""

    def __init__(
        self,
        persistence: SqlAlchemyPersistenceBoundary,
        protected_request: FastApiProtectedRequestDependency,
        authorization: AuthorizationDecisionProducer,
    ) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._authorization = authorization

    def readSprintCapacity(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
    ) -> dict[str, JsonValue]:
        for name, expected in (
            ("workspace_id", workspace_id),
            ("project_id", project_id),
            ("sprint_id", sprint_id),
        ):
            if self._path_value(request, name) != expected:
                raise HTTPException(status_code=400, detail="Request scope mismatch")
        # Admission is asynchronous while this delegated entry point is synchronous.
        with ThreadPoolExecutor(max_workers=1) as executor:
            admitted = executor.submit(
                lambda: asyncio.run(self._protected_request.protectedRequest(request))
            ).result()
        return self._read_sprint_capacity(admitted, workspace_id, project_id, sprint_id)

    @staticmethod
    def _path_value(request: Request, name: str) -> str:
        value = request.path_params.get(name)
        if not isinstance(value, str) or not value or value != value.strip():
            raise HTTPException(status_code=400, detail=f"Invalid {name}")
        return value

    @staticmethod
    def _interval(request: Request) -> tuple[date, date]:
        dates: list[date] = []
        for key in ("startDate", "endDate"):
            values = request.query_params.getlist(key)
            if len(values) != 1:
                raise HTTPException(
                    status_code=422, detail=f"Exactly one {key} is required"
                )
            try:
                parsed = date.fromisoformat(values[0])
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=f"Invalid {key}") from exc
            if parsed.isoformat() != values[0]:
                raise HTTPException(status_code=422, detail=f"Invalid {key}")
            dates.append(parsed)
        if dates[0] > dates[1]:
            raise HTTPException(status_code=422, detail="Invalid capacity interval")
        return dates[0], dates[1]

    async def readScheduledCapacity(self, request: Request) -> JSONResponse:
        admitted = await self._protected_request.protectedRequest(request)
        workspace_id = self._path_value(request, "workspace_id")
        if admitted.workspace_id != workspace_id:
            raise HTTPException(status_code=403, detail="Workspace context denied")

        if "team_id" in request.path_params:
            team_id = self._path_value(request, "team_id")
            start_date, end_date = self._interval(request)
            projection = await run_in_threadpool(
                self._persistence.runReadOnly,
                lambda session: self._read_team_capacity_in_session(
                    session, admitted, workspace_id, team_id, start_date, end_date
                ),
            )
        else:
            project_id = self._path_value(request, "project_id")
            sprint_id = self._path_value(request, "sprint_id")
            projection = await run_in_threadpool(
                self._read_sprint_capacity,
                admitted,
                workspace_id,
                project_id,
                sprint_id,
            )
        return JSONResponse(content=projection)

    async def readTeamCapacity(self, request: Request) -> JSONResponse:
        return await self.readScheduledCapacity(request)

    def _require_decision(
        self,
        session: Session,
        admitted: AdmittedRequestContext,
        *,
        workspace_id: str,
        scope_kind: Literal["team", "project"],
        scope_id: str,
        resource_kind: str,
        resource_id: str,
        action: str,
    ) -> ScopedAccessDecisionServerValue:
        if scope_kind not in ("team", "project"):
            raise ValueError("Invalid capacity authorization scope")
        scope = SecurityResourceScopeServerValue(
            workspace_id=workspace_id, kind=scope_kind, resource_id=scope_id
        )
        decision = self._authorization.evaluate(
            scope,
            action,
            session=session,
            principal_id=admitted.account_id,
            resource_kind=resource_kind,
            resource_id=resource_id,
        )
        if (
            decision.principal_id != admitted.account_id
            or decision.workspace_id != workspace_id
            or decision.resource_kind != resource_kind
            or decision.resource_id != resource_id
            or decision.action != action
            or decision.field is not None
            or decision.relationship is not None
        ):
            raise HTTPException(
                status_code=503, detail="Capacity authorization scope unavailable"
            )
        if decision.decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(status_code=403, detail="Capacity disclosure denied")
        if (
            decision.restrictions
            or decision.decision != AccessDecisionServerCategory.ALLOWED
        ):
            raise HTTPException(
                status_code=503, detail="Capacity authorization unavailable"
            )
        return decision

    def _capacity_decisions(
        self, session: Session, admitted: AdmittedRequestContext, workspace_id: str,
        facts: _CapacityProjectionFacts | None, *, project_id: str | None = None, sprint_id: str | None = None,
    ) -> tuple[ScopedAccessDecisionServerValue, ...]:
        decisions: list[ScopedAccessDecisionServerValue] = []

        def add(scope: SecurityResourceScopeServerValue, action: str, kind: str, target: str,
                fields: Sequence[str | None] = (None,), *, relationship: str | None = None) -> None:
            for field in fields:
                decision = self._authorization.evaluate(scope, action, session=session,
                    principal_id=admitted.account_id, resource_kind=kind, resource_id=target,
                    field=field, relationship=relationship)
                if (decision.principal_id != admitted.account_id or decision.workspace_id != workspace_id
                        or decision.action != action or decision.resource_kind != kind or decision.resource_id != target
                        or decision.field != field or decision.relationship != relationship or decision.restrictions):
                    decision = ScopedAccessDecisionServerValue(admitted.account_id, workspace_id, kind, target,
                        action, AccessDecisionServerCategory.UNAVAILABLE, field, relationship, ())
                decisions.append(decision)

        workspace = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
        if project_id is not None and sprint_id is not None:
            project_scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
            add(project_scope, "sprint_read", "sprint", sprint_id, (None, "id", "startDate", "endDate"))
            add(project_scope, "capacity_read", "sprint", sprint_id, ("scheduledHours", "percentage"))
        if facts is None:
            return tuple(decisions)
        selected_scope = SecurityResourceScopeServerValue(workspace_id, "team", facts.selected_team.id)
        add(workspace, "capacity_working_week_read", "workspace", workspace_id, (None, "standardWeekHours", "revision"))
        add(selected_scope, "capacity_read", "team", facts.selected_team.id,
            ("scheduledHours", "percentage", "members", "allocations"))
        add(selected_scope, "capacity_allocation_read", "team", facts.selected_team.id,
            (None, "startDate", "endDate"))
        for team in facts.teams:
            team_scope = SecurityResourceScopeServerValue(workspace_id, "team", team.id)
            add(team_scope, "team_read", "team", team.id, (None, "id", "revision", "memberAccountIds"))
            add(team_scope, "team_read", "team", team.id, relationship="members")
            add(team_scope, "capacity_share_read", "team", team.id,
                (None, "startDate", "endDate", "projectId", "percentage", "validFrom", "validTo", "revision"))
        for project in facts.projects:
            project_scope = SecurityResourceScopeServerValue(workspace_id, "project", project.id)
            add(project_scope, "project_read", "project", project.id, (None, "id", "name"))
            add(project_scope, "project_read", "project", project.id, relationship="team")
            add(project_scope, "administration_project_read", "project", project.id, (None, "id"))
            add(project_scope, "administration_project_read", "project", project.id, relationship="team")
        for member in facts.members or ():
            add(workspace, "workspace_account_read", "account", member.account_id, (None, "id", "name"))
            add(workspace, "capacity_availability_read", "account", member.account_id,
                (None, "startDate", "endDate", "defaultWeeklyHours", "scheduledHours"))
        for period in facts.inputs.overrides:
            add(workspace, "capacity_availability_period_read", "availability_period", period.id,
                (None, "periodId", "startDate", "endDate", "availabilityPercentage", "revision"))
        project_teams = {project.id: project.team_id for project in facts.projects}
        for allocation in facts.inputs.allocations:
            team_id = project_teams.get(allocation.project_id)
            if team_id is None:
                decisions.append(ScopedAccessDecisionServerValue(admitted.account_id, workspace_id, "allocation",
                    allocation.id, "capacity_allocation_detail_read", AccessDecisionServerCategory.UNAVAILABLE,
                    None, None, ()))
                continue
            team_scope = SecurityResourceScopeServerValue(workspace_id, "team", team_id)
            add(team_scope, "capacity_allocation_detail_read", "allocation", allocation.id,
                (None, "id", "accountId", "projectId", "startDate", "endDate", "weeklyRateUnit", "weeklyRateValue", "revision"))
        return tuple(decisions)

    def _permitted_account_names(
        self, session: Session, admitted: AdmittedRequestContext, workspace_id: str,
        facts: _CapacityProjectionFacts | None,
    ) -> dict[str, str]:
        if facts is None:
            return {}
        identity = self._persistence.participants["identity"]
        if not isinstance(identity, IdentityAndWorkspaceMembershipDataAccessManager):
            raise RuntimeError("Invalid identity persistence participant")
        scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
        names: dict[str, str] = {}
        for member in facts.members or ():
            checks = [self._authorization.evaluate(scope, "workspace_account_read", session=session,
                principal_id=admitted.account_id, resource_kind="account", resource_id=member.account_id, field=field)
                for field in (None, "id", "name")]
            if all(value.principal_id == admitted.account_id and value.workspace_id == workspace_id
                   and value.action == "workspace_account_read" and value.resource_kind == "account"
                   and value.resource_id == member.account_id and value.field == field
                   and value.relationship is None and not value.restrictions
                   and value.decision == AccessDecisionServerCategory.ALLOWED
                   for field, value in zip((None, "id", "name"), checks, strict=True)):
                account = identity.readAccount(session, account_id=member.account_id)
                if account is not None:
                    names[member.account_id] = account.username
        return names

    def _capacity_controls(
        self, session: Session, admitted: AdmittedRequestContext, workspace_id: str,
        facts: _CapacityProjectionFacts | None, decisions: Sequence[ScopedAccessDecisionServerValue],
    ) -> list[JsonValue]:
        if facts is None:
            return []
        team = facts.selected_team
        revision_allowed = any(d.principal_id == admitted.account_id and d.workspace_id == workspace_id
            and d.resource_kind == "team" and d.resource_id == team.id and d.action == "team_read"
            and d.field == "revision" and d.relationship is None and not d.restrictions
            and d.decision == AccessDecisionServerCategory.ALLOWED for d in decisions)
        if not revision_allowed or type(team.revision) is not int or not 0 <= team.revision <= (1 << 53) - 1:
            return []
        scope = SecurityResourceScopeServerValue(workspace_id, "team", team.id)
        controls: list[JsonValue] = []
        for field in (None, "accountId", "projectId", "startDate", "endDate", "weeklyRateUnit", "weeklyRateValue", "workType", "workId"):
            try:
                value = self._authorization.projectControl(session, scope=scope, principal_id=admitted.account_id,
                    action="capacity_allocation_create", resource_kind="team", resource_id=team.id,
                    resource_revision=team.revision, field=field)
                controls.append(cast(JsonValue, value.model_dump(mode="json")))
            except ValueError:
                controls.append({"actorId": admitted.account_id, "workspaceId": workspace_id, "resourceId": team.id,
                    "action": "capacity_allocation_create", "field": field, "relationship": None,
                    "decision": "unavailable", "resourceRevision": None, "workflowRevision": None,
                    "permittedWorkflowDestinations": []})
        return controls

    def _read_team_capacity_in_session(
        self,
        session: Session,
        admitted: AdmittedRequestContext,
        workspace_id: str,
        team_id: str,
        start_date: date,
        end_date: date,
    ) -> dict[str, JsonValue]:
        if admitted.workspace_id != workspace_id:
            raise HTTPException(status_code=403, detail="Workspace context denied")
        session_state = self._authorization._current_workspace_session(session, admitted, workspace_id)
        if session_state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(status_code=403 if session_state == AccessDecisionServerCategory.DENIED else 503,
                                detail="Workspace session unavailable")
        decision = self._require_decision(
            session,
            admitted,
            workspace_id=workspace_id,
            scope_kind="team",
            scope_id=team_id,
            resource_kind="team",
            resource_id=team_id,
            action="capacity_read",
        )
        calculation, facts = self._calculate_team_in_session(
            session,
            workspace_id=workspace_id,
            team_id=team_id,
            start_date=start_date,
            end_date=end_date,
        )
        projection_decisions = [decision, *self._capacity_decisions(session, admitted, workspace_id, facts)]
        controls = self._capacity_controls(session, admitted, workspace_id, facts, projection_decisions)
        return self.buildCapacityProjection(
            {
                "actorId": admitted.account_id,
                "workspaceId": workspace_id,
                "teamId": team_id,
                "interval": {
                    "startDate": start_date.isoformat(),
                    "endDate": end_date.isoformat(),
                },
            },
            calculation,
            projection_decisions,
            facts=facts,
            account_names=self._permitted_account_names(session, admitted, workspace_id, facts),
            controls=controls,
        )

    def _read_sprint_capacity(
        self,
        admitted: AdmittedRequestContext,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
    ) -> dict[str, JsonValue]:
        return self._persistence.runReadOnly(
            lambda session: self.readSprintCapacityInSession(
                session, admitted, workspace_id, project_id, sprint_id
            )
        )

    def readSprintCapacityInSession(
        self,
        session: Session,
        admitted: AdmittedRequestContext,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
    ) -> dict[str, JsonValue]:
        if admitted.workspace_id != workspace_id:
            raise HTTPException(status_code=403, detail="Workspace context denied")
        session_state = self._authorization._current_workspace_session(session, admitted, workspace_id)
        if session_state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(status_code=403 if session_state == AccessDecisionServerCategory.DENIED else 503,
                                detail="Workspace session unavailable")
        if any(
            not value or value != value.strip()
            for value in (workspace_id, project_id, sprint_id)
        ):
            raise HTTPException(status_code=400, detail="Invalid Sprint capacity scope")
        capacity_decision = self._require_decision(
            session,
            admitted,
            workspace_id=workspace_id,
            scope_kind="project",
            scope_id=project_id,
            resource_kind="sprint",
            resource_id=sprint_id,
            action="capacity_read",
        )
        project_decision = self._require_decision(
            session,
            admitted,
            workspace_id=workspace_id,
            scope_kind="project",
            scope_id=project_id,
            resource_kind="project",
            resource_id=project_id,
            action="project_read",
        )
        sprint_store = self._persistence.participants["sprint"]
        if not isinstance(
            sprint_store, SprintPlanningAndDeliveryExecutionDataAccessManager
        ):
            raise RuntimeError("Invalid Sprint persistence participant")
        try:
            sprint = sprint_store.readCapacitySprint(
                session,
                workspace_id=workspace_id,
                project_id=project_id,
                sprint_id=sprint_id,
            )
        except NoResultFound as exc:
            raise HTTPException(status_code=404, detail="Sprint not found") from exc
        team_decision = self._require_decision(
            session,
            admitted,
            workspace_id=workspace_id,
            scope_kind="team",
            scope_id=sprint.team_id,
            resource_kind="team",
            resource_id=sprint.team_id,
            action="team_read",
        )
        team_capacity_decision = self._require_decision(
            session,
            admitted,
            workspace_id=workspace_id,
            scope_kind="team",
            scope_id=sprint.team_id,
            resource_kind="team",
            resource_id=sprint.team_id,
            action="capacity_read",
        )
        calculation, facts = self._calculate_team_in_session(
            session,
            workspace_id=workspace_id,
            team_id=sprint.team_id,
            project_id=project_id,
            start_date=sprint.start_date,
            end_date=sprint.end_date,
        )
        return self.buildCapacityProjection(
            {
                "actorId": admitted.account_id,
                "workspaceId": workspace_id,
                "teamId": sprint.team_id,
                "projectId": project_id,
                "sprintId": sprint_id,
                "interval": {
                    "startDate": sprint.start_date.isoformat(),
                    "endDate": sprint.end_date.isoformat(),
                },
            },
            calculation,
            [
                capacity_decision,
                project_decision,
                team_decision,
                team_capacity_decision,
                *self._capacity_decisions(session, admitted, workspace_id, facts, project_id=project_id, sprint_id=sprint_id),
            ],
            facts=facts,
            account_names=self._permitted_account_names(session, admitted, workspace_id, facts),
        )

    def _calculate_team_in_session(
        self,
        session: Session,
        *,
        workspace_id: str,
        team_id: str,
        start_date: date,
        end_date: date,
        project_id: str | None = None,
    ) -> tuple[dict[str, JsonValue], _CapacityProjectionFacts | None]:
        """Read complete calculation inputs inside the caller's authorized scope."""
        identity = self._persistence.participants["identity"]
        participation = self._persistence.participants["participation"]
        capacity = self._persistence.participants["capacity"]
        if not (
            isinstance(identity, IdentityAndWorkspaceMembershipDataAccessManager)
            and isinstance(participation, ProjectAndTeamParticipationDataAccessManager)
            and isinstance(capacity, CapacityAndAllocationStateDataAccessManager)
        ):
            raise RuntimeError("Invalid capacity persistence participants")

        facts = participation.reads(session, workspace_id=workspace_id)
        selected = next((team for team in facts.teams if team.id == team_id), None)

        def unresolved_association(reason: str) -> dict[str, JsonValue]:
            return {
                "startDate": start_date.isoformat(),
                "endDate": end_date.isoformat(),
                "workingWeek": None,
                "members": None,
                "teamShareValidation": None,
                "allocations": None,
                "projectHours": None,
                "scheduledHours": None,
                "unresolvedInputs": [reason],
            }

        if selected is None:
            if project_id is not None:
                return unresolved_association("teamAssociation"), None
            raise HTTPException(status_code=404, detail="Team not found")
        if project_id is not None and not any(
            project.id == project_id and project.team_id == team_id
            for project in facts.projects
        ):
            return unresolved_association("projectAssociation"), None

        member_ids = set(selected.member_account_ids)
        related_teams = tuple(
            team
            for team in facts.teams
            if team.id == team_id or member_ids.intersection(team.member_account_ids)
        )
        related_ids = {team.id for team in related_teams}
        related_projects = tuple(
            project for project in facts.projects if project.team_id in related_ids
        )
        _, workspace_memberships = identity.facts(
            session, workspace_id=workspace_id, account_id=None
        )
        members = tuple(
            member
            for member in workspace_memberships
            if member.account_id in member_ids
        )
        # A missing membership is not a confirmed empty or zero-capacity member.
        scoped_members = (
            members if {member.account_id for member in members} == member_ids else None
        )
        inputs = capacity.inputs(
            session,
            CapacityInputReadScope(
                workspace_id=workspace_id,
                team_id=team_id,
                project_id=project_id,
                start_date=start_date,
                end_date=end_date,
            ),
        )
        calculation = self.calculateScheduledCapacity(
            start_date=start_date,
            end_date=end_date,
            basis=identity.readWorkingWeek(session, workspace_id=workspace_id),
            memberships=scoped_members,
            teams=related_teams,
            associations=related_projects,
            overrides=inputs.overrides,
            shares=inputs.shares,
            allocations=inputs.allocations,
        )
        return calculation, _CapacityProjectionFacts(selected, related_teams, related_projects, scoped_members, inputs)

    def calculateScheduledCapacity(
        self,
        *,
        start_date: date,
        end_date: date,
        basis: WorkspaceWorkingTimeBasisServerRecord | None,
        memberships: Sequence[WorkspaceMembershipServerRecord] | None,
        teams: Sequence[DeliveryTeamParticipationServerRecord] | None,
        associations: Sequence[ProjectDeliveryAssociationServerRecord] | None,
        overrides: Sequence[MemberAvailabilityOverrideServerRecord] | None,
        shares: Sequence[EffectiveTeamProjectSharesServerAggregate] | None,
        allocations: Sequence[PersonWorkAllocationServerRecord] | None,
    ) -> dict[str, JsonValue]:
        """Calculate using the selected Team's members and their complete claims.

        Teams and associations must include every Team containing a selected
        member and those Teams' Projects. Overrides, all Project allocations
        and complete share sets must cover the inclusive interval. None means a
        read was unavailable; an empty collection is a confirmed empty read.
        """
        if start_date > end_date:
            raise ValueError("Capacity interval start is after its end")

        unresolved: list[str] = []
        for name, value in (
            ("workingWeek", basis),
            ("memberships", memberships),
            ("teams", teams),
            ("associations", associations),
            ("availabilityOverrides", overrides),
            ("projectShares", shares),
            ("allocations", allocations),
        ):
            if value is None:
                _add_unresolved(unresolved, name)

        def number(value: float | None) -> Decimal | None:
            if value is None:
                return None
            try:
                result = Decimal(str(value))
            except (InvalidOperation, ValueError):
                return None
            return result if result.is_finite() and result >= 0 else None

        week_hours = number(basis.standard_week_hours) if basis is not None else None
        if basis is not None and (
            week_hours is None
            or any(team.workspace_id != basis.workspace_id for team in teams or ())
            or any(
                member.workspace_id != basis.workspace_id
                for member in memberships or ()
            )
        ):
            week_hours = None
            _add_unresolved(unresolved, "workingWeek")
        weights = basis.daily_hour_weights if basis is not None else None
        if weights is None:
            _add_unresolved(unresolved, "dailyDistribution")
        working_week: JsonValue = (
            {
                "workspaceId": basis.workspace_id,
                "standardWeekHours": float(week_hours),
                "revision": basis.revision,
            }
            if basis is not None and week_hours is not None
            else None
        )

        share_status: dict[str, bool] = {}
        share_validation: JsonValue = None
        if teams is not None and associations is not None and shares is not None:
            share_rows: list[JsonValue] = []
            for team in teams:
                valid = _share_set_resolved(
                    team, associations, shares, start_date, end_date
                )
                share_status[team.id] = valid
                if not valid:
                    _add_unresolved(unresolved, "projectShares")
                share_rows.append(
                    {"teamId": team.id, "status": "resolved" if valid else "unresolved"}
                )
            share_validation = share_rows

        members_json: JsonValue = None
        project_totals: dict[str, Fraction] = {
            project.id: Fraction(0) for project in associations or ()
        }
        total_hours = Fraction(0)
        all_members_resolved = True
        if memberships is not None and teams is not None:
            members: list[JsonValue] = []
            seen_members: set[tuple[str, str]] = set()
            for membership in memberships:
                if not membership.active:
                    continue
                member_key = (membership.workspace_id, membership.account_id)
                if member_key in seen_members:
                    _add_unresolved(unresolved, "memberships")
                    all_members_resolved = False
                    continue
                seen_members.add(member_key)
                member_teams = [
                    team
                    for team in teams
                    if team.workspace_id == membership.workspace_id
                    and membership.account_id in team.member_account_ids
                ]
                if not member_teams:
                    _add_unresolved(unresolved, "teams")
                    all_members_resolved = False
                    continue
                if len(member_teams) != 1:
                    _add_unresolved(unresolved, "overlappingTeamAttribution")

                default_hours = number(membership.weekly_available_hours)
                if default_hours is None:
                    _add_unresolved(unresolved, "memberDefaultAvailability")
                applicable = sorted(
                    (
                        item
                        for item in overrides or ()
                        if item.workspace_id == membership.workspace_id
                        and item.account_id == membership.account_id
                        and _overlaps(
                            start_date, end_date, item.start_date, item.end_date
                        )
                    ),
                    key=lambda item: (item.start_date, item.end_date, item.id),
                )
                overrides_valid = overrides is not None and not (
                    any(
                        item.start_date > item.end_date
                        or number(item.availability_percentage) is None
                        or item.availability_percentage > 100
                        for item in applicable
                    )
                    or any(
                        a.end_date >= b.start_date
                        for a, b in zip(applicable, applicable[1:])
                    )
                )
                if overrides is not None and not overrides_valid:
                    _add_unresolved(unresolved, "availabilityOverrides")
                member_overrides: JsonValue = None
                if overrides_valid:
                    member_overrides = [
                        {
                            "id": item.id,
                            "startDate": max(start_date, item.start_date).isoformat(),
                            "endDate": min(end_date, item.end_date).isoformat(),
                            "percentage": item.availability_percentage,
                            "weeklyAvailableHours": weekly_available_hours(
                                membership.weekly_available_hours,
                                item.availability_percentage,
                            ),
                            "revision": item.revision,
                        }
                        for item in applicable
                    ]
                    if applicable and default_hours is None:
                        _add_unresolved(unresolved, "availabilityPercentageBasis")

                member_allocations = [
                    item
                    for item in allocations or ()
                    if item.workspace_id == membership.workspace_id
                    and item.account_id == membership.account_id
                    and _overlaps(start_date, end_date, item.start_date, item.end_date)
                ]
                allocations_valid = allocations is not None
                for allocation in member_allocations:
                    if not _allocation_attribution_resolved(
                        allocation,
                        start_date,
                        end_date,
                        memberships,
                        teams,
                        associations,
                        shares,
                    ):
                        allocations_valid = False
                for index, allocation in enumerate(member_allocations):
                    if any(
                        other.project_id == allocation.project_id
                        and _overlaps(
                            allocation.start_date,
                            allocation.end_date,
                            other.start_date,
                            other.end_date,
                        )
                        for other in member_allocations[index + 1 :]
                    ):
                        allocations_valid = False
                if allocations is not None and not allocations_valid:
                    _add_unresolved(unresolved, "allocationAttribution")

                can_calculate = (
                    basis is not None
                    and week_hours is not None
                    and weights is not None
                    and default_hours is not None
                    and overrides_valid
                    and allocations_valid
                    and len(member_teams) == 1
                    and share_status.get(member_teams[0].id, False)
                    and associations is not None
                    and shares is not None
                )
                # Availability is one pool per person, independent of how much
                # of it is scheduled to Projects. Missing shares need not hide it.
                available_hours: Fraction | None = None
                if week_hours is not None and weights is not None and default_hours is not None and overrides_valid:
                    available_hours = Fraction(0)
                    for ordinal in range(start_date.toordinal(), end_date.toordinal() + 1):
                        day = date.fromordinal(ordinal)
                        override = next((item for item in applicable if item.start_date <= day <= item.end_date), None)
                        pool = Fraction(default_hours) * (
                            Fraction(str(override.availability_percentage)) / 100 if override is not None else 1
                        )
                        available_hours += pool * Fraction(weights[day.weekday()], sum(weights))
                member_hours = Fraction(0)
                member_projects: dict[str, Fraction] = {}
                if can_calculate:
                    team = member_teams[0]
                    assert (
                        associations is not None
                        and shares is not None
                        and weights is not None
                    )
                    assert default_hours is not None and week_hours is not None
                    aggregate = next(item for item in shares if item.team_id == team.id)
                    project_ids = [
                        item.id
                        for item in associations
                        if item.workspace_id == team.workspace_id
                        and item.team_id == team.id
                    ]
                    weight_total = sum(weights)
                    for ordinal in range(
                        start_date.toordinal(), end_date.toordinal() + 1
                    ):
                        day = date.fromordinal(ordinal)
                        if weights[day.weekday()] == 0:
                            continue
                        active_override = next(
                            (
                                item
                                for item in applicable
                                if item.start_date <= day <= item.end_date
                            ),
                            None,
                        )
                        pool = Fraction(default_hours) * (
                            Fraction(str(active_override.availability_percentage)) / 100
                            if active_override is not None
                            else 1
                        )
                        rates: dict[str, Fraction] = {}
                        for project_id in project_ids:
                            share = next(
                                item
                                for item in aggregate.shares
                                if item.project_id == project_id
                                and item.valid_from <= day
                                and (item.valid_to is None or day <= item.valid_to)
                            )
                            active_allocation = next(
                                (
                                    item
                                    for item in member_allocations
                                    if item.project_id == project_id
                                    and item.start_date <= day <= item.end_date
                                ),
                                None,
                            )
                            selected = select_effective_project_allocation(
                                effective_date=day,
                                team_claim_count=1,
                                default=share,
                                override=active_allocation,
                            )
                            if isinstance(selected, PersonWorkAllocationServerRecord):
                                rate = Fraction(str(selected.weekly_rate_value))
                                rates[project_id] = (
                                    rate
                                    if selected.weekly_rate_unit == "hours_per_week"
                                    else Fraction(week_hours) * rate / 100
                                )
                            else:
                                rates[project_id] = (
                                    pool * Fraction(str(share.percentage)) / 100
                                )
                        if sum(rates.values(), Fraction(0)) > pool:
                            _add_unresolved(unresolved, "allocationAttribution")
                            can_calculate = False
                            break
                        day_weight = Fraction(weights[day.weekday()], weight_total)
                        for project_id, rate in rates.items():
                            hours = rate * day_weight
                            member_projects[project_id] = (
                                member_projects.get(project_id, Fraction(0)) + hours
                            )
                            member_hours += hours
                if can_calculate:
                    total_hours += member_hours
                    for project_id, hours in member_projects.items():
                        project_totals[project_id] = (
                            project_totals.get(project_id, Fraction(0)) + hours
                        )
                else:
                    all_members_resolved = False
                members.append(
                    {
                        "workspaceId": membership.workspace_id,
                        "accountId": membership.account_id,
                        "teamIds": list[JsonValue]([team.id for team in member_teams]),
                        "defaultWeeklyHours": float(default_hours)
                        if default_hours is not None
                        else None,
                        "availabilityOverrides": member_overrides,
                        "availableHours": float(available_hours) if available_hours is not None else None,
                        "scheduledHours": float(member_hours)
                        if can_calculate
                        else None,
                        "projectHours": [
                            {"projectId": project_id, "scheduledHours": float(hours)}
                            for project_id, hours in sorted(member_projects.items())
                        ] if can_calculate else None,
                    }
                )
            members_json = members
        else:
            all_members_resolved = False

        allocations_json: JsonValue = None
        if allocations is not None:
            allocations_json = [
                {
                    "id": item.id,
                    "workspaceId": item.workspace_id,
                    "accountId": item.account_id,
                    "projectId": item.project_id,
                    "startDate": item.start_date.isoformat(),
                    "endDate": item.end_date.isoformat(),
                    "weeklyRateUnit": item.weekly_rate_unit,
                    "weeklyRateValue": float(serialized_rate),
                    "workType": item.work_type,
                    "workId": item.work_id,
                    "revision": item.revision,
                }
                for item in allocations
                if _overlaps(start_date, end_date, item.start_date, item.end_date)
                and (serialized_rate := number(item.weekly_rate_value)) is not None
            ]
        complete = all_members_resolved and not unresolved
        return {
            "startDate": start_date.isoformat(),
            "endDate": end_date.isoformat(),
            "workingWeek": working_week,
            "members": members_json,
            "teamShareValidation": share_validation,
            "allocations": allocations_json,
            "projectHours": [
                {"projectId": project_id, "scheduledHours": float(hours)}
                for project_id, hours in sorted(project_totals.items())
            ]
            if complete
            else None,
            "scheduledHours": float(total_hours) if complete else None,
            "unresolvedInputs": list[JsonValue](unresolved),
        }

    def buildCapacityProjection(
        self,
        scope: Mapping[str, JsonValue],
        calculation: Mapping[str, JsonValue],
        decisions: Sequence[ScopedAccessDecisionServerValue],
        *,
        facts: _CapacityProjectionFacts | None = None,
        account_names: Mapping[str, str] | None = None,
        controls: Sequence[JsonValue] = (),
    ) -> dict[str, JsonValue]:
        """Disclose only capacity inputs and derived values authorized in this read."""
        actor, workspace, team = scope.get("actorId"), scope.get("workspaceId"), scope.get("teamId")
        interval = scope.get("interval")
        if not all(isinstance(value, str) and value for value in (actor, workspace, team)) or not isinstance(interval, dict):
            raise HTTPException(503, "Capacity scope unavailable")
        actor, workspace, team = cast(str, actor), cast(str, workspace), cast(str, team)
        if interval.get("startDate") != calculation.get("startDate") or interval.get("endDate") != calculation.get("endDate"):
            raise HTTPException(503, "Capacity interval unavailable")

        def allowed(action: str, kind: str, target: str, fields: Sequence[str | None] = (None,), relationship: str | None = None) -> bool:
            for field in fields:
                matching = [d for d in decisions if d.principal_id == actor and d.workspace_id == workspace
                            and d.action == action and d.resource_kind == kind and d.resource_id == target
                            and d.field == field and d.relationship == relationship]
                if not matching or any(d.decision != AccessDecisionServerCategory.ALLOWED or d.restrictions for d in matching):
                    return False
            return True

        if not allowed("capacity_read", "team", team):
            raise HTTPException(503, "Team capacity authorization unavailable")
        project, sprint = scope.get("projectId"), scope.get("sprintId")
        if (project is None) != (sprint is None):
            raise HTTPException(503, "Sprint capacity scope unavailable")
        if project is not None and sprint is not None:
            if not isinstance(project, str) or not isinstance(sprint, str) or not (
                allowed("project_read", "project", project) and allowed("team_read", "team", team)
                and allowed("capacity_read", "sprint", sprint)
                and allowed("sprint_read", "sprint", sprint, (None, "id", "startDate", "endDate"))
            ):
                raise HTTPException(503, "Sprint capacity authorization unavailable")
        if facts is None:
            missing_result = dict(scope)
            missing_result["unresolvedInputs"] = calculation.get("unresolvedInputs", ["capacityInputs"])
            if sprint is None:
                missing_result.update({"scheduledHours": None, "members": [], "membersComplete": False})
            else:
                missing_result.update({"teamScheduledHours": None, "projectScheduledHours": None, "percentage": None})
            return missing_result

        def team_inputs_visible(item: DeliveryTeamParticipationServerRecord) -> bool:
            return (allowed("team_read", "team", item.id, (None, "id", "memberAccountIds"))
                    and allowed("team_read", "team", item.id, relationship="members")
                    and allowed("capacity_share_read", "team", item.id,
                                (None, "startDate", "endDate", "projectId", "percentage", "validFrom", "validTo", "revision")))

        def project_visible(item: ProjectDeliveryAssociationServerRecord) -> bool:
            return (allowed("project_read", "project", item.id, (None, "id"))
                    and allowed("project_read", "project", item.id, relationship="team"))

        def allocation_project_visible(item: ProjectDeliveryAssociationServerRecord) -> bool:
            return project_visible(item) or (
                allowed("administration_project_read", "project", item.id, (None, "id"))
                and allowed("administration_project_read", "project", item.id, relationship="team"))

        def member_visible(account_id: str) -> bool:
            return (allowed("workspace_account_read", "account", account_id, (None, "id"))
                    and allowed("capacity_availability_read", "account", account_id,
                                (None, "startDate", "endDate", "defaultWeeklyHours", "scheduledHours")))

        def period_visible(period_id: str) -> bool:
            return allowed("capacity_availability_period_read", "availability_period", period_id,
                           (None, "periodId", "startDate", "endDate", "availabilityPercentage", "revision"))

        def allocation_visible(allocation_id: str) -> bool:
            return allowed("capacity_allocation_detail_read", "allocation", allocation_id,
                           (None, "id", "accountId", "projectId", "startDate", "endDate", "weeklyRateUnit", "weeklyRateValue", "revision"))

        collection_visible = (allowed("team_read", "team", team, (None, "id", "memberAccountIds"))
                              and allowed("team_read", "team", team, relationship="members")
                              and allowed("capacity_read", "team", team, ("members",)))
        allocation_collection_visible = (allowed("capacity_allocation_read", "team", team, (None, "startDate", "endDate"))
                                         and allowed("capacity_read", "team", team, ("allocations",)))
        inputs_visible = (collection_visible and allocation_collection_visible
            and allowed("capacity_working_week_read", "workspace", workspace, (None, "standardWeekHours", "revision"))
            and all(team_inputs_visible(item) for item in facts.teams)
            and all(project_visible(item) for item in facts.projects)
            and all(member_visible(item.account_id) for item in facts.members or ())
            and all(period_visible(item.id) for item in facts.inputs.overrides)
            and all(allocation_visible(item.id) for item in facts.inputs.allocations))
        hours_visible = inputs_visible and allowed("capacity_read", "team", team, ("scheduledHours",))
        derived_visible = hours_visible and (not isinstance(sprint, str)
            or allowed("capacity_read", "sprint", sprint, ("scheduledHours",)))
        unresolved: JsonValue = calculation.get("unresolvedInputs", []) if derived_visible else ["capacityDisclosure"]
        result: dict[str, JsonValue] = dict(scope)
        result["unresolvedInputs"] = unresolved
        if isinstance(sprint, str) and isinstance(project, str):
            team_hours = calculation.get("scheduledHours") if hours_visible else None
            project_hours: JsonValue = None
            if hours_visible and allowed("capacity_read", "sprint", sprint, ("scheduledHours",)):
                entries = calculation.get("projectHours")
                if isinstance(entries, list):
                    project_hours = next((row.get("scheduledHours") for row in entries
                                          if isinstance(row, dict) and row.get("projectId") == project), 0)
            percentage: JsonValue = None
            if (isinstance(team_hours, (int, float)) and not isinstance(team_hours, bool) and team_hours > 0
                    and isinstance(project_hours, (int, float)) and not isinstance(project_hours, bool)
                    and allowed("capacity_read", "team", team, ("percentage",))
                    and allowed("capacity_read", "sprint", sprint, ("percentage",))):
                percentage = project_hours / team_hours * 100
            result.update({"teamScheduledHours": team_hours, "projectScheduledHours": project_hours, "percentage": percentage})
            return result
        result["scheduledHours"] = calculation.get("scheduledHours") if hours_visible else None
        members: list[JsonValue] = []
        result["membersComplete"] = bool(collection_visible and facts.members is not None and all(
            allowed("workspace_account_read", "account", item.account_id, (None, "id"))
            for item in facts.members if item.active
        ))
        raw_members, raw_allocations = calculation.get("members"), calculation.get("allocations")
        if collection_visible and isinstance(raw_members, list):
            for item in raw_members:
                if not isinstance(item, dict) or not isinstance(item.get("accountId"), str):
                    continue
                account_id = cast(str, item["accountId"])
                if not allowed("workspace_account_read", "account", account_id, (None, "id")):
                    continue
                availability_visible = member_visible(account_id)
                raw_periods = item.get("availabilityOverrides")
                periods: JsonValue = None
                if availability_visible and isinstance(raw_periods, list) and all(
                    isinstance(row, dict) and isinstance(row.get("id"), str) and period_visible(cast(str, row["id"])) for row in raw_periods):
                    periods = [{key: value for key, value in row.items() if key != "id"} for row in raw_periods if isinstance(row, dict)]
                allocations: JsonValue = None
                allocations_complete = False
                if allocation_collection_visible and isinstance(raw_allocations, list):
                    own = [row for row in raw_allocations if isinstance(row, dict) and row.get("accountId") == account_id]
                    visible_projects = {entry.id for entry in facts.projects if allocation_project_visible(entry)}
                    visible = [row for row in own if isinstance(row.get("id"), str)
                               and allocation_visible(cast(str, row["id"])) and row.get("projectId") in visible_projects]
                    allocations_complete = len(visible) == len(own)
                    keys = ("id", "projectId", "startDate", "endDate", "weeklyRateUnit", "weeklyRateValue")
                    allocations = [{key: row[key] for key in keys} for row in visible]
                available_visible = (availability_visible and periods is not None
                    and allowed("capacity_working_week_read", "workspace", workspace, (None, "standardWeekHours", "revision")))
                project_hours: JsonValue = None
                if hours_visible and availability_visible and isinstance(item.get("projectHours"), list):
                    project_hours = []
                    for row in cast(list[JsonValue], item["projectHours"]):
                        if not isinstance(row, dict) or not isinstance(row.get("projectId"), str):
                            continue
                        project_id = cast(str, row["projectId"])
                        entry: dict[str, JsonValue] = {"projectId": project_id, "scheduledHours": row.get("scheduledHours")}
                        fact = next((p for p in facts.projects if p.id == project_id), None)
                        if fact is not None and allowed("project_read", "project", project_id, (None, "id", "name")):
                            entry["name"] = fact.name
                        project_hours.append(entry)
                member: dict[str, JsonValue] = {"accountId": account_id,
                    "scheduledHours": item.get("scheduledHours") if hours_visible and availability_visible else None,
                    "availableHours": item.get("availableHours") if available_visible else None,
                    "projectHours": project_hours,
                    "defaultWeeklyHours": item.get("defaultWeeklyHours") if availability_visible else None,
                    "availabilityOverrides": periods, "allocations": allocations,
                    "allocationsComplete": allocations_complete}
                if account_names and account_id in account_names:
                    member["name"] = account_names[account_id]
                members.append(member)
        result["members"] = members
        result["controls"] = list(controls)
        if controls and allowed("team_read", "team", team, ("revision",)):
            result["teamRevision"] = facts.selected_team.revision
        return result


#
