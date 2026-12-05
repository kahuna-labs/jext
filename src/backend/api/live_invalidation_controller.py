from __future__ import annotations

import asyncio
import json
from contextvars import ContextVar
from dataclasses import dataclass

from fastapi import HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy.exc import SQLAlchemyError

from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.api.transport.search_and_live import (
    LiveInvalidationTransportPayload,
    validate_live_invalidation_payload,
)
from backend.contracts.json_values import BrowserJsonValue, JsonValue
from backend.domain.categories import AccessDecisionServerCategory
from backend.domain.invalidation import CommittedInvalidationCueServerRecord, validated_cue_scope
from backend.domain.security import (
    ScopedAccessDecisionServerValue,
)
from backend.persistence.live_invalidation_outbox_data_access_manager import (
    LiveInvalidationOutboxDataAccessManager,
)
from backend.persistence.sql_alchemy_persistence_boundary import (
    SqlAlchemyPersistenceBoundary,
)
from backend.services.authorization_decision_producer import AuthorizationDecisionProducer

__all__ = ["LiveInvalidationController"]


@dataclass(slots=True)
class _StreamState:
    request: Request
    context: AdmittedRequestContext
    workspace_id: str
    last_sequence: int | None


def _browser_value(value: JsonValue) -> BrowserJsonValue:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, list):
        return [_browser_value(item) for item in value]
    return {key: _browser_value(item) for key, item in value.items()}


def _require_decision(
    decision: ScopedAccessDecisionServerValue,
    context: AdmittedRequestContext,
    workspace_id: str,
) -> bool:
    if (
        decision.principal_id != context.account_id
        or context.workspace_id != workspace_id
        or decision.workspace_id != workspace_id
    ):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Live authorization context unavailable",
        )
    if decision.decision == AccessDecisionServerCategory.DENIED:
        return False
    if decision.decision != AccessDecisionServerCategory.ALLOWED:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Live authorization unavailable",
        )
    return True


class LiveInvalidationController:
    """Deliver committed invalidation hints within an admitted stream context."""

    def __init__(
        self,
        persistence: SqlAlchemyPersistenceBoundary,
        protected_request: FastApiProtectedRequestDependency,
        authorization: AuthorizationDecisionProducer,
        outbox: LiveInvalidationOutboxDataAccessManager,
    ) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._authorization = authorization
        self._outbox = outbox
        self._stream: ContextVar[_StreamState | None] = ContextVar(
            "live_invalidation_stream", default=None
        )

    async def _read_committed(
        self, workspace_id: str
    ) -> tuple[CommittedInvalidationCueServerRecord, ...]:
        return await run_in_threadpool(
            self._persistence.runReadOnly,
            lambda session: self._outbox.readCommitted(session, workspace_id),
        )

    def _subscription_decision(
        self, context: AdmittedRequestContext, workspace_id: str
    ) -> ScopedAccessDecisionServerValue:
        return self._persistence.runReadOnly(
            lambda session: self._authorization.evaluateLiveSubscription(
                session=session, principal_id=context.account_id, workspace_id=workspace_id,
            )
        )

    def _recipient_decision(
        self,
        context: AdmittedRequestContext,
        cue: CommittedInvalidationCueServerRecord,
    ) -> ScopedAccessDecisionServerValue:
        if context.workspace_id != cue.workspace_id:
            raise HTTPException(status_code=403, detail="Live workspace context denied")
        return self._persistence.runReadOnly(
            lambda session: self._authorization.evaluateLiveDisclosure(
                session=session, principal_id=context.account_id, cue=cue,
            )
        )

    def _require_cue_scope(
        self,
        cue: CommittedInvalidationCueServerRecord,
        decision: ScopedAccessDecisionServerValue,
    ) -> None:
        if not self._authorization.matchesLiveDisclosure(
            principal_id=decision.principal_id, cue=cue, decision=decision
        ):
            raise ValueError("Live disclosure decision does not match the cue")

    async def _require_subscription(
        self, context: AdmittedRequestContext, workspace_id: str
    ) -> None:
        try:
            decision = await run_in_threadpool(
                self._subscription_decision, context, workspace_id
            )
        except (SQLAlchemyError, ValueError, TypeError, RuntimeError) as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Live subscription authorization unavailable",
            ) from exc
        if (
            decision.resource_kind != "workspace"
            or decision.resource_id != workspace_id
            or decision.action != "live_subscribe"
            or decision.field is not None
            or decision.relationship is not None
        ):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Live subscription authorization scope unavailable",
            )
        if not _require_decision(decision, context, workspace_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Live subscription denied",
            )
        if decision.restrictions:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Live subscription authorization restrictions unavailable",
            )

    async def _admit_request(self, request: Request) -> AdmittedRequestContext:
        try:
            return await self._protected_request.protectedRequest(request)
        except (SQLAlchemyError, ValueError, TypeError, RuntimeError) as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Live session admission unavailable",
            ) from exc

    async def _current_context(self, stream: _StreamState) -> AdmittedRequestContext:
        context = await self._admit_request(stream.request)
        if context != stream.context or context.workspace_id != stream.workspace_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Live session context changed",
            )
        return context

    async def subscribe(self, request: Request, workspace_id: str) -> StreamingResponse:
        context = await self._admit_request(request)
        if context.workspace_id != workspace_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Live workspace context denied",
            )

        await self._require_subscription(context, workspace_id)
        try:
            initial = await self._read_committed(workspace_id)
        except (SQLAlchemyError, ValueError, TypeError, RuntimeError) as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Live delivery unavailable",
            ) from exc

        # The cursor is local to this connection; older cues are not replayed.
        last_sequence = initial[-1].sequence if initial else None
        stream = _StreamState(
            request=request,
            context=context,
            workspace_id=workspace_id,
            last_sequence=last_sequence,
        )

        async def events():
            token = self._stream.set(stream)
            try:
                # Flush response headers through intermediaries even when there
                # are no new cues. An SSE comment is not a message or a grant.
                yield b": connected\n\n"
                while not await request.is_disconnected():
                    current = await self._current_context(stream)
                    await self._require_subscription(current, workspace_id)
                    message = await self.emitNext(
                        session_id=context.session_id,
                        workspace_id=workspace_id,
                    )
                    if message is not None:
                        yield message
                    else:
                        await asyncio.sleep(1)
            except (HTTPException, SQLAlchemyError, ValueError, TypeError, RuntimeError):
                # A denied or unhealthy stream closes without asserting access loss.
                return
            finally:
                self._stream.reset(token)

        return StreamingResponse(events(), media_type="text/event-stream")

    async def deliverCue(
        self,
        *,
        session_id: str,
        workspace_id: str,
        cue: CommittedInvalidationCueServerRecord,
        request: Request | None = None,
    ) -> bytes | None:
        if cue.workspace_id != workspace_id:
            return None

        stream = self._stream.get()
        if stream is not None:
            if (
                stream.context.session_id != session_id
                or stream.workspace_id != workspace_id
                or (request is not None and request is not stream.request)
            ):
                return None
            context = await self._current_context(stream)
        else:
            if request is None:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Live session context unavailable",
                )
            context = await self._admit_request(request)
            if context.session_id != session_id or context.workspace_id != workspace_id:
                return None

        committed = await self._read_committed(workspace_id)
        matching = next(
            (record for record in committed if record.sequence == cue.sequence),
            None,
        )
        if matching is None or matching != cue:
            return None
        try:
            validated_cue_scope(matching)
        except ValueError:
            # Unsupported or malformed scopes cannot be disclosed.
            return None

        decision = await run_in_threadpool(self._recipient_decision, context, matching)
        if not _require_decision(decision, context, workspace_id):
            return None
        return await run_in_threadpool(
            self.emitPermittedCue, cue=matching, decision=decision, recipient=context
        )

    async def emitNext(
        self, *, session_id: str, workspace_id: str
    ) -> bytes | None:
        stream = self._stream.get()
        if stream is None or (
            stream.context.session_id != session_id
            or stream.workspace_id != workspace_id
        ):
            return None

        cues = await self._read_committed(workspace_id)
        for cue in cues:
            if (
                stream.last_sequence is not None
                and cue.sequence <= stream.last_sequence
            ):
                continue
            stream.last_sequence = cue.sequence
            message = await self.deliverCue(
                session_id=session_id,
                workspace_id=workspace_id,
                cue=cue,
            )
            if message is not None:
                return message
        return None

    def emitPermittedCue(
        self,
        *,
        cue: CommittedInvalidationCueServerRecord,
        decision: ScopedAccessDecisionServerValue,
        recipient: AdmittedRequestContext,
    ) -> bytes:
        if (
            decision.decision != AccessDecisionServerCategory.ALLOWED
            or decision.workspace_id != cue.workspace_id
            or decision.principal_id != recipient.account_id
            or recipient.workspace_id != cue.workspace_id
        ):
            raise ValueError("Cue disclosure decision does not permit emission")

        stream = self._stream.get()
        if stream is not None and (
            stream.workspace_id != cue.workspace_id
            or stream.context != recipient
        ):
            raise ValueError("Cue disclosure decision does not match the recipient")

        scope = validated_cue_scope(cue)
        self._require_cue_scope(cue, decision)
        # Decisions do not carry their security scope. Re-evaluate in that scope
        # before emitting so an otherwise identical decision from another scope
        # cannot authorize this cue.
        current = self._recipient_decision(recipient, cue)
        if current != decision:
            raise ValueError("Live disclosure decision is no longer current")
        payload: LiveInvalidationTransportPayload = {
            "workspaceId": cue.workspace_id,
            "scope": {
                key: _browser_value(value) for key, value in scope.items()
            },
            "kind": cue.kind,
        }
        validate_live_invalidation_payload(payload)
        serialized = json.dumps(
            payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        )
        return f"data: {serialized}\n\n".encode("utf-8")


# 
# 
# 
# 
# 
# 
