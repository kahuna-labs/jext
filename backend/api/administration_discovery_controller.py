from __future__ import annotations

import csv
import io
import json
from collections.abc import Collection, Sequence
from datetime import datetime, timezone
from typing import TYPE_CHECKING, cast

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from starlette.responses import Response

from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.api.transport.reporting import (
    AuditEventTransportProjection,
    AuditFilterTransportQuery,
    AuditListTransportPage,
)
from backend.contracts.json_values import JsonValue
from backend.domain.categories import AccessDecisionServerCategory
from backend.domain.security import (
    AdministrativeAuditEvidenceServerRecord,
    SecurityResourceScopeServerValue,
)
from backend.persistence.security_configuration_and_audit_data_access_manager import (
    InvalidAuditCursor,
    SecurityConfigurationAndAuditDataAccessManager,
)

if TYPE_CHECKING:
    from backend.api.authorized_content_retrieval_controller import (
        AuthorizedContentRetrievalController,
    )
    from backend.persistence.sql_alchemy_persistence_boundary import (
        SqlAlchemyPersistenceBoundary,
    )
    from backend.services.authorization_decision_producer import (
        AuthorizationDecisionProducer,
    )

__all__ = ["AdministrationDiscoveryController"]

_AUDIT_FIELDS = (
    "id",
    "actor_id",
    "action",
    "resource",
    "scope",
    "result",
    "changed_values",
    "reason",
    "recorded_at_utc",
)
_AUDIT_WIRE_FIELDS = {
    "id": "id",
    "actor_id": "actorId",
    "action": "action",
    "resource": "resource",
    "scope": "scope",
    "result": "result",
    "changed_values": "changedValues",
    "reason": "reason",
    "recorded_at_utc": "recordedAtUtc",
}


def _audit_query(
    request: Request, *, allow_continuation: bool
) -> tuple[AuditFilterTransportQuery, str | None]:
    query = request.query_params
    supported = {"actorId", "action", "resource"}
    if allow_continuation:
        supported.add("continuation")
    if any(key not in supported for key in query.keys()):
        raise HTTPException(status_code=422, detail="Invalid audit filter")

    filters: AuditFilterTransportQuery = {}
    for name in ("actorId", "action", "resource"):
        values = query.getlist(name)
        if len(values) > 1:
            raise HTTPException(status_code=422, detail="Duplicate audit filter")
        if not values:
            continue
        if name == "actorId":
            filters["actorId"] = values[0]
        elif name == "action":
            filters["action"] = values[0]
        else:
            filters["resource"] = values[0]
    continuations = query.getlist("continuation")
    if len(continuations) > 1 or (continuations and not continuations[0]):
        raise HTTPException(status_code=422, detail="Invalid audit continuation")
    return filters, continuations[0] if continuations else None


def _export_filters(request: Request) -> AuditFilterTransportQuery:
    return _audit_query(request, allow_continuation=False)[0]


def _utc_timestamp(event: AdministrativeAuditEvidenceServerRecord) -> datetime:
    timestamp = event.recorded_at_utc
    if timestamp.utcoffset() is None:
        raise ValueError("Audit timestamps must be offset-aware")
    return timestamp.astimezone(timezone.utc)


def _audit_csv_cell(
    event: AdministrativeAuditEvidenceServerRecord, field: str
) -> str:
    if field == "id":
        return event.id
    if field == "actor_id":
        return event.actor_id
    if field == "action":
        return event.action
    if field == "resource":
        return event.resource
    if field == "scope":
        return json.dumps(
            event.scope, ensure_ascii=False, allow_nan=False,
            sort_keys=True, separators=(",", ":")
        )
    if field == "result":
        return event.result
    if field == "changed_values":
        return json.dumps(
            event.changed_values, ensure_ascii=False, allow_nan=False,
            sort_keys=True, separators=(",", ":")
        )
    if field == "reason":
        return "" if event.reason is None else event.reason
    if field == "recorded_at_utc":
        return _utc_timestamp(event).isoformat()
    raise ValueError("Unsupported audit field")


def _audit_projection(
    event: AdministrativeAuditEvidenceServerRecord, permitted_fields: Collection[str]
) -> AuditEventTransportProjection:
    result: AuditEventTransportProjection = {"id": event.id}
    if "actor_id" in permitted_fields:
        result["actorId"] = event.actor_id
    if "action" in permitted_fields:
        result["action"] = event.action
    if "resource" in permitted_fields:
        result["resource"] = event.resource
    if "scope" in permitted_fields:
        result["scope"] = event.scope
    if "result" in permitted_fields:
        result["result"] = event.result
    if "changed_values" in permitted_fields:
        result["changedValues"] = event.changed_values
    if "reason" in permitted_fields:
        result["reason"] = event.reason
    if "recorded_at_utc" in permitted_fields:
        result["recordedAtUtc"] = _utc_timestamp(event).isoformat()
    return result


class AdministrationDiscoveryController:
    """Handle protected administrative discovery and audit reads."""

    def __init__(
        self,
        persistence: SqlAlchemyPersistenceBoundary,
        protected_request: FastApiProtectedRequestDependency,
        authorization: AuthorizationDecisionProducer,
        authorized_content: AuthorizedContentRetrievalController,
    ) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._authorization = authorization
        self._authorized_content = authorized_content
        self._security = SecurityConfigurationAndAuditDataAccessManager()

    async def _admit(self, request: Request) -> AdmittedRequestContext:
        context = await self._protected_request.protectedRequest(request)
        if context.workspace_id != request.path_params["workspace_id"]:
            raise HTTPException(status_code=403, detail="Workspace context does not match")
        return context

    async def choices(self, request: Request) -> Response:
        #  The retrieval owner receives the original query unchanged.
        context = await self._admit(request)
        return await self._authorized_content.readAdministrationChoices(
            context, request.query_params
        )

    async def readChoices(self, request: Request) -> Response:
        return await self.choices(request)

    async def auditEvents(self, request: Request) -> Response:
        return await self.readAudit(request)

    def _audit_fields(
        self,
        session: Session,
        context: AdmittedRequestContext,
        action: str,
        filters: AuditFilterTransportQuery,
    ) -> set[str]:
        workspace_id = context.workspace_id
        if workspace_id is None:
            raise HTTPException(status_code=403, detail="Workspace context required")
        scope = SecurityResourceScopeServerValue(
            workspace_id=workspace_id, kind="workspace", resource_id=workspace_id
        )

        def decision(field: str | None) -> AccessDecisionServerCategory:
            value = self._authorization.evaluate(
                scope, action, session=session, principal_id=context.account_id,
                resource_kind="audit", resource_id=workspace_id, field=field,
            )
            if (
                value.principal_id != context.account_id
                or value.workspace_id != workspace_id
                or value.resource_kind != "audit"
                or value.resource_id != workspace_id
                or value.action != action
                or value.field != field
                or value.relationship is not None
                or value.restrictions
            ):
                return AccessDecisionServerCategory.UNAVAILABLE
            return value.decision

        access = decision(None)
        if access == AccessDecisionServerCategory.DENIED:
            raise HTTPException(status_code=403, detail="Audit access denied")
        if access != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(status_code=503, detail="Audit access unavailable")

        permitted = {"id"}
        for stored_field, wire_field in _AUDIT_WIRE_FIELDS.items():
            if stored_field == "id":
                continue
            disclosure = decision(wire_field)
            if disclosure == AccessDecisionServerCategory.UNAVAILABLE:
                raise HTTPException(status_code=503, detail="Audit disclosure unavailable")
            if disclosure == AccessDecisionServerCategory.ALLOWED:
                permitted.add(stored_field)
            elif disclosure == AccessDecisionServerCategory.DENIED:
                if wire_field in filters:
                    raise HTTPException(status_code=403, detail="Audit filter denied")
            else:
                raise HTTPException(status_code=503, detail="Audit disclosure unavailable")
        return permitted

    async def readAudit(self, request: Request) -> Response:
        context = await self._admit(request)
        filters, continuation = _audit_query(request, allow_continuation=True)
        workspace_id = context.workspace_id
        if workspace_id is None:
            raise HTTPException(status_code=403, detail="Workspace context required")

        def read(session: Session) -> AuditListTransportPage:
            fields = self._audit_fields(session, context, "audit_read", filters)
            try:
                events, next_cursor = self._security.readAuditPage(
                    session, workspace_id=workspace_id,
                    filters=cast(dict[str, JsonValue], dict(filters)),
                    cursor=continuation,
                )
            except InvalidAuditCursor as exc:
                raise HTTPException(status_code=422, detail="Invalid audit continuation") from exc
            page: AuditListTransportPage = {
                "origin": {"actorId": context.account_id, "workspaceId": workspace_id},
                "filters": filters,
                "events": [_audit_projection(event, fields) for event in events],
                "continuation": next_cursor,
            }
            if continuation is not None:
                page["requestedContinuation"] = continuation
            return page

        page = await run_in_threadpool(self._persistence.runReadOnly, read)
        return JSONResponse(content=page, headers={"Cache-Control": "no-store"})

    async def exportAuditCsv(self, request: Request) -> Response:
        context = await self._admit(request)
        filters = _export_filters(request)
        workspace_id = context.workspace_id
        if workspace_id is None:
            raise HTTPException(status_code=403, detail="Workspace context required")

        def export(session: Session) -> bytes:
            fields = self._audit_fields(session, context, "audit_export", filters)
            events, _ = self._security.readFilteredAudit(
                session, workspace_id=workspace_id,
                filters=cast(dict[str, JsonValue], dict(filters)),
            )
            return self.serializeAuditCsv(events, fields)

        body = await run_in_threadpool(self._persistence.runReadOnly, export)
        return Response(
            content=body,
            media_type="text/csv",
            headers={
                "Content-Disposition": 'attachment; filename="audit-events.csv"',
                "Cache-Control": "no-store",
            },
        )

    def serializeAuditCsv(
        self,
        events: Sequence[AdministrativeAuditEvidenceServerRecord],
        permitted_fields: Collection[str],
    ) -> bytes:
        #  Canonical audit evidence excludes credentials.
        requested = set(permitted_fields)
        if requested.difference(_AUDIT_FIELDS):
            raise ValueError("Unsupported audit field")

        fields = tuple(field for field in _AUDIT_FIELDS if field in requested)
        ordered = sorted(
            events, key=lambda event: (_utc_timestamp(event), event.id), reverse=True
        )
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(fields)
        for event in ordered:
            writer.writerow([_audit_csv_cell(event, field) for field in fields])
        return output.getvalue().encode("utf-8")

    async def handleAuditRead(self, request: Request) -> Response:
        #  Each dispatched handler performs protected admission.
        path = request.url.path
        if path.endswith("/administration/audit-events/export"):
            return await self.exportAuditCsv(request)
        if path.endswith("/administration/audit-events"):
            return await self.readAudit(request)
        raise HTTPException(status_code=404, detail="Audit route not found")


# 
