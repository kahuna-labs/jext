from __future__ import annotations

import math
from dataclasses import replace
from typing import Literal

from fastapi import HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.orm import Session

from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.api.transport.personal_arrangement import (
    PersonalArrangementTransportRequest,
    PersonalArrangementTransportResponse,
)
from backend.contracts.json_values import JsonValue
from backend.domain.security import SecurityResourceScopeServerValue
from backend.domain.categories import (
    AccessDecisionServerCategory,
    TaskWorkflowBrowserCategory,
    TaskWorkflowServerCategory,
)
from backend.domain.personal_arrangement import PERSONAL_ARRANGEMENT_ABSENT_REVISION
from backend.persistence.identity_and_workspace_membership_data_access_manager import IdentityAndWorkspaceMembershipDataAccessManager
from backend.persistence.project_and_team_participation_data_access_manager import ProjectAndTeamParticipationDataAccessManager
from backend.persistence.product_hierarchy_and_ownership_data_access_manager import ProductHierarchyAndOwnershipDataAccessManager
from backend.persistence.personal_presentation_state_data_access_manager import (
    PersonalArrangementConflictError,
    PersonalArrangementKey,
    PersonalArrangementServerValue,
    PersonalPresentationStateDataAccessManager,
)
from backend.persistence.sql_alchemy_persistence_boundary import (
    SqlAlchemyPersistenceBoundary,
)
from backend.services.authorization_decision_producer import (
    AuthorizationDecisionProducer,
)

__all__ = ["WorkspaceContextController"]

_ARRANGEMENT_REQUEST = TypeAdapter(PersonalArrangementTransportRequest)
_BROWSER_COLUMNS: dict[TaskWorkflowServerCategory, TaskWorkflowBrowserCategory] = {
    TaskWorkflowServerCategory.BACKLOG: "backlog",
    TaskWorkflowServerCategory.IN_PROGRESS: "in_progress",
    TaskWorkflowServerCategory.REVIEW: "review",
    TaskWorkflowServerCategory.DONE: "done",
}

_DISCOVERY_ROUTES = frozenset(
    {
        "/api/workspaces/discovery",
        "/api/workspaces/{workspace_id}/discovery",
    }
)
_ARRANGEMENT_ROUTE = (
    "/api/workspaces/{workspace_id}/personal-arrangements/{personal_context}"
)


def _arrangement_response(
    arrangement: PersonalArrangementServerValue,
) -> PersonalArrangementTransportResponse:
    return {
        "workspaceId": arrangement.key.workspace_id,
        "accountId": arrangement.key.account_id,
        "personalContext": arrangement.key.personal_context,
        "collapsedColumns": [
            _BROWSER_COLUMNS[column] for column in arrangement.collapsed_columns
        ],
        "revision": arrangement.revision,
    }


def _expected_revision(value: int | float) -> int:
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid arrangement revision",
            )
        revision = int(value)
    else:
        revision = value
    if revision < PERSONAL_ARRANGEMENT_ABSENT_REVISION or revision >= (1 << 53) - 1:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Invalid arrangement revision",
        )
    return revision


class WorkspaceContextController:
    """Serve protected discovery and personal-arrangement requests."""

    def __init__(
        self,
        persistence: SqlAlchemyPersistenceBoundary,
        protected_request: FastApiProtectedRequestDependency,
        authorization: AuthorizationDecisionProducer,
        personal: PersonalPresentationStateDataAccessManager,
    ) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._authorization = authorization
        self._personal = personal

    async def _arrangement_scope(
        self, request: Request
    ) -> tuple[AdmittedRequestContext, PersonalArrangementKey]:
        context = await self._protected_request.protectedRequest(request)
        workspace = request.path_params.get("workspace_id")
        personal_context = request.path_params.get("personal_context")
        if (
            not isinstance(workspace, str)
            or not workspace
            or not isinstance(personal_context, str)
            or not personal_context
            or personal_context != personal_context.strip()
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid personal arrangement context",
            )
        if context.workspace_id != workspace:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Personal arrangement scope denied",
            )
        return context, PersonalArrangementKey(
            workspace_id=workspace,
            account_id=context.account_id,
            personal_context=personal_context,
        )

    def _require_arrangement_authority(
        self,
        session: Session,
        context: AdmittedRequestContext,
        key: PersonalArrangementKey,
        operation: Literal["read", "update"],
    ) -> None:
        if context.workspace_id != key.workspace_id or context.account_id != key.account_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Personal arrangement scope denied",
            )
        own = self._authorization.authorizeOwnProfile(session, replace(context, workspace_id=None))
        if (own.principal_id != context.account_id or own.workspace_id is not None
                or own.resource_kind != "account" or own.resource_id != context.account_id
                or own.action != "own_profile_read" or own.field is not None
                or own.relationship is not None or own.restrictions):
            raise HTTPException(status_code=503, detail="Session authorization unavailable")
        if own.decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(status_code=403, detail="Session authorization denied")
        if own.decision != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(status_code=503, detail="Session authorization unavailable")
        action = f"personal_arrangement_{operation}"
        decision = self._authorization.evaluate(
            SecurityResourceScopeServerValue(key.workspace_id, "workspace", key.workspace_id),
            action, session=session, principal_id=context.account_id,
            resource_kind="personal_arrangement", resource_id=key.account_id,
        )
        if (decision.principal_id != key.account_id or decision.workspace_id != key.workspace_id
                or decision.resource_kind != "personal_arrangement" or decision.resource_id != key.account_id
                or decision.action != action or decision.field is not None
                or decision.relationship is not None or decision.restrictions):
            raise HTTPException(status_code=503, detail="Personal arrangement authorization unavailable")
        if decision.decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(status_code=403, detail="Personal arrangement authorization denied")
        if decision.decision != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(status_code=503, detail="Personal arrangement authorization unavailable")

    # 
    async def discover(self, request: Request) -> Response:
        if request.method != "GET":
            raise HTTPException(status_code=status.HTTP_405_METHOD_NOT_ALLOWED)
        return await self.readDiscovery(request)

    async def readDiscovery(self, request: Request) -> Response:
        if request.method != "GET":
            raise HTTPException(status_code=status.HTTP_405_METHOD_NOT_ALLOWED)
        context = await self._protected_request.protectedRequest(request)
        workspace_id = request.path_params.get("workspace_id")
        if workspace_id is not None and (not isinstance(workspace_id, str) or context.workspace_id != workspace_id):
            raise HTTPException(status_code=403, detail="Workspace context mismatch")
        keys = list(request.query_params.multi_items())
        if any(key != "projectId" for key, _ in keys) or len(keys) > 1:
            raise HTTPException(status_code=422, detail="Invalid discovery query")
        project_id = keys[0][1] if keys else None
        if project_id is not None and (workspace_id is None or not project_id or project_id != project_id.strip()):
            raise HTTPException(status_code=422, detail="Invalid discovery Project")

        def read(session: Session) -> dict[str, JsonValue]:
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

        result = await run_in_threadpool(self._persistence.runReadOnly, read)
        return JSONResponse(result)

    # 
    async def savePersonalArrangement(self, request: Request) -> Response:
        if request.method != "PUT":
            raise HTTPException(status_code=status.HTTP_405_METHOD_NOT_ALLOWED)
        context, key = await self._arrangement_scope(request)

        try:
            body = _ARRANGEMENT_REQUEST.validate_json(await request.body(), strict=True)
        except ValidationError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid personal arrangement",
            ) from exc

        revision = _expected_revision(body["revision"])
        columns = tuple(
            TaskWorkflowServerCategory(column) for column in body["collapsedColumns"]
        )

        def save(session: Session) -> PersonalArrangementTransportResponse:
            self._require_arrangement_authority(session, context, key, "update")
            saved = self._personal.saveArrangement(session, key, columns, revision)
            return _arrangement_response(saved)

        try:
            result = await run_in_threadpool(self._persistence.runTransaction, save)
        except PersonalArrangementConflictError as exc:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Personal arrangement revision conflict",
            ) from exc
        return JSONResponse(content=result)

    async def personalArrangement(self, request: Request) -> Response:
        if request.method == "PUT":
            return await self.savePersonalArrangement(request)
        if request.method != "GET":
            raise HTTPException(status_code=status.HTTP_405_METHOD_NOT_ALLOWED)

        context, key = await self._arrangement_scope(request)

        def read(session: Session) -> PersonalArrangementTransportResponse:
            self._require_arrangement_authority(session, context, key, "read")
            arrangement = self._personal.readArrangement(session, key)
            if arrangement is None:
                # A virtual empty arrangement confirms absence without writing.
                return {
                    "workspaceId": key.workspace_id,
                    "accountId": key.account_id,
                    "personalContext": key.personal_context,
                    "collapsedColumns": [],
                    "revision": PERSONAL_ARRANGEMENT_ABSENT_REVISION,
                }
            return _arrangement_response(arrangement)

        result = await run_in_threadpool(self._persistence.runReadOnly, read)
        return JSONResponse(content=result)

    async def handleWorkspaceContext(self, request: Request) -> Response:
        route = request.scope.get("route")
        if not isinstance(route, APIRoute):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        if route.path_format in _DISCOVERY_ROUTES:
            return await self.discover(request)
        if route.path_format == _ARRANGEMENT_ROUTE:
            return await self.personalArrangement(request)
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)


# 
