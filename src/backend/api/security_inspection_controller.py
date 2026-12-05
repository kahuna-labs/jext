from __future__ import annotations

from typing import Literal

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator
from starlette.responses import Response

from backend.api.authorized_content_retrieval_controller import AuthorizedContentRetrievalController
from backend.api.dependencies.fast_api_protected_request_dependency import (
    FastApiProtectedRequestDependency,
)
from backend.contracts.json_values import JsonValue
from backend.domain.categories import AccessDecisionServerCategory
from backend.domain.security import SecurityResourceScopeServerValue
from backend.persistence.sql_alchemy_persistence_boundary import SqlAlchemyPersistenceBoundary
from backend.services.authorization_decision_producer import AuthorizationDecisionProducer

__all__ = ["SecurityInspectionController", "SecurityInspectionTransportRequest"]


class InspectionSelection(BaseModel):
    """The selected target is correlation data, never authorization evidence."""

    model_config = ConfigDict(extra="forbid", strict=True)

    scopeKind: Literal["workspace", "project", "team", "item"]
    scopeId: str
    principalId: str
    resourceKind: str
    resourceId: str
    action: str
    field: str | None
    relationship: str | None

    @field_validator("scopeId", "principalId", "resourceKind", "resourceId", "action", "field", "relationship")
    @classmethod
    def canonical_string(cls, value: str | None) -> str | None:
        if value is not None and (not value or value != value.strip()):
            raise ValueError("Expected a canonical nonblank string")
        return value


class SecurityInspectionTransportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    mode: Literal["inspect", "simulate"]
    selection: InspectionSelection


class SecurityInspectionController:
    def __init__(
        self, persistence: SqlAlchemyPersistenceBoundary,
        protected_request: FastApiProtectedRequestDependency,
        authorization: AuthorizationDecisionProducer,
        authorized_content: AuthorizedContentRetrievalController,
    ) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._authorization = authorization
        self._authorized_content = authorized_content

    async def inspect(self, request: Request) -> Response:
        # The registered POST handles both modes.
        return await self._handle_request(request)

    async def simulate(self, request: Request) -> Response:
        return await self._handle_request(request, required_mode="simulate")

    async def _handle_request(
        self, request: Request, *, required_mode: Literal["simulate"] | None = None
    ) -> Response:
        context = await self._protected_request.protectedRequest(request)
        workspace_id = request.path_params.get("workspace_id")
        if context.workspace_id is None or context.workspace_id != workspace_id:
            raise HTTPException(status_code=400, detail="Invalid workspace context")

        try:
            payload = SecurityInspectionTransportRequest.model_validate_json(
                await request.body(), strict=True
            )
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail="Invalid inspection request") from exc
        if required_mode is not None and payload.mode != required_mode:
            raise HTTPException(status_code=422, detail="Invalid inspection mode")

        selection = payload.selection
        try:
            scope = SecurityResourceScopeServerValue(context.workspace_id, selection.scopeKind, selection.scopeId)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid inspection scope") from exc
        selected: dict[str, JsonValue] = {"principalId": selection.principalId, "resourceKind": selection.resourceKind,
                    "resourceId": selection.resourceId, "action": selection.action,
                    "field": selection.field, "relationship": selection.relationship}

        def read(session: Session) -> dict[str, object]:
            requester = self._authorization.authorizeInspection(
                context, payload.mode, selection.principalId, scope, selection.action,
                session=session, resource_kind=selection.resourceKind, resource_id=selection.resourceId,
                field=selection.field, relationship=selection.relationship,
            )
            identity = self._authorization.inspectionSelectionIdentity(
                mode=payload.mode, principal_id=selection.principalId, resource=scope,
                action=selection.action, resource_kind=selection.resourceKind, resource_id=selection.resourceId,
                field=selection.field, relationship=selection.relationship,
            )
            if (requester.principal_id != context.account_id or requester.workspace_id != context.workspace_id
                    or requester.resource_kind != "security_inspection" or requester.resource_id != identity
                    or requester.action != f"security_{payload.mode}" or requester.field is not None
                    or requester.relationship is not None or requester.restrictions):
                raise HTTPException(status_code=503, detail="Security inspection unavailable")
            if requester.decision == AccessDecisionServerCategory.DENIED:
                raise HTTPException(status_code=403, detail="Security inspection denied")
            if requester.decision != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(status_code=503, detail="Security inspection unavailable")

            self._authorized_content.requireInspectionSelectionDisclosure(
                session, context, mode=payload.mode, scope=scope, selected=selected)

            decision = self._authorization.evaluate(
                scope, selection.action, session=session, principal_id=selection.principalId,
                resource_kind=selection.resourceKind, resource_id=selection.resourceId,
                field=selection.field, relationship=selection.relationship,
            )
            if (decision.principal_id != selection.principalId or decision.workspace_id != context.workspace_id
                    or decision.resource_kind != selection.resourceKind or decision.resource_id != selection.resourceId
                    or decision.action != selection.action or decision.field != selection.field
                    or decision.relationship != selection.relationship or decision.restrictions):
                raise HTTPException(status_code=503, detail="Security decision unavailable")
            return {"origin": {"actorId": context.account_id, "sessionId": context.session_id,
                    "workspaceId": context.workspace_id, "mode": payload.mode,
                    "selection": selection.model_dump()},
                    "decision": decision.decision.value, "origins": [], "restrictions": []}

        result = await run_in_threadpool(self._persistence.runReadOnly, read)
        return JSONResponse(result)
