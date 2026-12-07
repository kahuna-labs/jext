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

from backend.api.authorized_content_retrieval_controller import AuthorizedContentRetrievalController
from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.api.transport.personal_arrangement import (
    PersonalArrangementTransportRequest,
    PersonalArrangementTransportResponse,
)
from backend.domain.security import SecurityResourceScopeServerValue
from backend.domain.categories import (
    AccessDecisionServerCategory,
    TaskWorkflowBrowserCategory,
    TaskWorkflowServerCategory,
)
from backend.domain.personal_arrangement import PERSONAL_ARRANGEMENT_ABSENT_REVISION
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
        authorized_content: AuthorizedContentRetrievalController,
    ) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._authorization = authorization
        self._personal = personal
        self._authorized_content = authorized_content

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

        return await self._authorized_content.readDiscovery(
            context, {"workspaceId": workspace_id, "projectId": project_id})

    async def discoverPeopleTeams(self, request: Request) -> Response:
        if request.method != "GET":
            raise HTTPException(status_code=405, detail="Method not allowed")
        if request.query_params:
            raise HTTPException(status_code=422, detail="Invalid Team discovery query")
        context = await self._protected_request.protectedRequest(request)
        workspace_id = request.path_params.get("workspace_id")
        if not isinstance(workspace_id, str) or not workspace_id or context.workspace_id != workspace_id:
            raise HTTPException(status_code=403, detail="Workspace context mismatch")
        return await self._authorized_content.readPeopleTeamChoices(context, workspace_id)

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
            arrangement = self._authorized_content.readPersonalArrangementInSession(session, context, key)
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
