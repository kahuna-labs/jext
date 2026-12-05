from __future__ import annotations

import re

from fastapi import HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.orm import Session

from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.api.transport.recoverable_commands import (
    OperationOutcomeTransportResponse,
    SecurityConfirmationTransportReceipt,
)
from backend.domain.categories import AccessDecisionServerCategory
from backend.domain.operations import RecoverableOperationOutcomeServerRecord
from backend.persistence.sql_alchemy_persistence_boundary import (
    SqlAlchemyPersistenceBoundary,
)
from backend.services.authorization_decision_producer import AuthorizationDecisionProducer
from backend.services.operation_outcome_service import OperationOutcomeService

__all__ = ["OperationOutcomeController"]

_DIGEST_PATTERN = re.compile(r"sha256=[0-9a-f]{64}\Z")
_OUTCOME_ADAPTER: TypeAdapter[OperationOutcomeTransportResponse] = TypeAdapter(
    OperationOutcomeTransportResponse
)
_SECURITY_RECEIPT_ADAPTER: TypeAdapter[SecurityConfirmationTransportReceipt] = TypeAdapter(
    SecurityConfirmationTransportReceipt
)


def _digest(request: Request) -> str:
    values = request.headers.getlist("X-Operation-Intent-Digest")
    if len(values) != 1 or _DIGEST_PATTERN.fullmatch(values[0]) is None:
        raise HTTPException(status_code=400, detail="Invalid operation digest")
    return values[0]


def _project_outcome(
    outcome: RecoverableOperationOutcomeServerRecord,
) -> OperationOutcomeTransportResponse:
    if outcome.state not in ("confirmed", "rejected") or (
        (outcome.state == "confirmed") != (outcome.receipt is not None)
    ):
        raise HTTPException(status_code=503, detail="Operation outcome is unavailable")
    scope, raw = outcome.recovery_scope, outcome.receipt
    if scope is None:
        raise HTTPException(status_code=503, detail="Operation outcome scope is unavailable")
    if raw is not None:
        kind = outcome.operation_kind
        valid = False
        if kind == "security.review.confirm":
            change = raw.get("change")
            valid = (raw.get("reviewId") == scope.get("reviewId") and isinstance(change, dict)
                     and change.get("kind") == scope.get("changeKind")
                     and change.get("scope") == scope.get("securityScope"))
        elif kind == "task.execution":
            valid = all(raw.get(key) == scope.get(key) for key in ("projectId", "sprintId", "taskId"))
        elif kind.startswith("sprint."):
            valid = raw.get("kind") == kind.removeprefix("sprint.") and raw.get("projectId") == scope.get("projectId")
            if kind == "sprint.create":
                valid = valid and raw.get("teamId") == scope.get("teamId")
            else:
                valid = valid and raw.get("sprintId") == scope.get("sprintId")
            if kind == "sprint.transition":
                valid = valid and raw.get("state") == scope.get("targetState")
        elif kind.startswith("story.membership."):
            valid = raw.get("sprintId") == scope.get("sprintId") and raw.get("storyId") == scope.get("storyId")
        elif kind.startswith("proposal."):
            entries, original = raw.get("stories"), scope.get("stories")
            if isinstance(entries, list) and isinstance(original, list):
                expected = [item.get("storyId") for item in original if isinstance(item, dict)]
                actual = [item.get("storyId") for item in entries if isinstance(item, dict)]
                valid = (len(expected) == len(original) == len(entries) == len(actual)
                         and all(isinstance(value, str) for value in expected + actual)
                         and set(expected) == set(actual) and len(set(actual)) == len(actual)
                         and all(isinstance(item, dict) and item.get("sprintId") == scope.get("destinationSprintId")
                                 for item in entries))
                if valid:
                    former = {item["storyId"]: item.get("formerSprintId") for item in original if isinstance(item, dict)}
                    valid = all(isinstance(item, dict) and item.get("formerSprintId") == former.get(item.get("storyId"))
                                for item in entries)
        if not valid:
            raise HTTPException(status_code=503, detail="Operation outcome scope is unavailable")
    if outcome.operation_kind == "security.review.confirm":
        if outcome.receipt is not None:
            try:
                security_receipt = _SECURITY_RECEIPT_ADAPTER.validate_python(
                    outcome.receipt, strict=True
                )
            except ValidationError as exc:
                raise HTTPException(
                    status_code=503, detail="Operation outcome is unavailable"
                ) from exc
            if security_receipt != outcome.receipt:
                raise HTTPException(status_code=503, detail="Operation outcome is unavailable")
    elif outcome.receipt is not None and "reviewId" in outcome.receipt:
        raise HTTPException(status_code=503, detail="Operation outcome is unavailable")

    try:
        response = _OUTCOME_ADAPTER.validate_python(
            {
                "operationKind": outcome.operation_kind,
                "operationId": outcome.operation_id,
                "intentDigest": outcome.intent_digest,
                "state": outcome.state,
                "receipt": outcome.receipt,
            },
            strict=True,
        )
    except ValidationError as exc:
        raise HTTPException(
            status_code=503, detail="Operation outcome is unavailable"
        ) from exc

    receipt = response["receipt"]
    if receipt is not None and (
        receipt["operationId"] != outcome.operation_id or receipt != outcome.receipt
    ):
        raise HTTPException(status_code=503, detail="Operation outcome is unavailable")
    return response


class OperationOutcomeController:
    """Read matching outcomes without resubmitting the originating command."""

    def __init__(
        self,
        persistence: SqlAlchemyPersistenceBoundary,
        protected_request: FastApiProtectedRequestDependency,
        authorization: AuthorizationDecisionProducer,
        outcomes: OperationOutcomeService,
    ) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._authorization = authorization
        self._outcomes = outcomes

    def _require_recovery_authority(
        self,
        session: Session,
        context: AdmittedRequestContext,
        workspace_id: str,
        operation_kind: str,
        operation_id: str,
    ) -> None:
        decision = self._authorization.authorizeGenericRecovery(
            session, context, workspace_id, operation_kind, operation_id,
        )
        if (decision.principal_id != context.account_id or decision.workspace_id != workspace_id
                or decision.resource_kind != "operation_outcome" or decision.resource_id != operation_id
                or decision.action != f"operation_recovery:{operation_kind}"
                or decision.field is not None or decision.relationship is not None or decision.restrictions):
            raise HTTPException(status_code=503, detail="Recovery authorization is unavailable")
        if decision.decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(status_code=403, detail="Recovery authorization denied")
        if decision.decision != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(status_code=503, detail="Recovery authorization is unavailable")

    async def readOutcome(
        self,
        request: Request,
        workspace_id: str,
        operation_kind: str,
        operation_id: str,
    ) -> Response:
        # Router-level admission does not inject its result into this handler.
        context = await self._protected_request.protectedRequest(request)
        if context.workspace_id != workspace_id:
            raise HTTPException(status_code=403, detail="Workspace context mismatch")
        digest = _digest(request)
        actor_id = context.account_id

        def read(session: Session) -> OperationOutcomeTransportResponse:
            self._require_recovery_authority(
                session, context, workspace_id, operation_kind, operation_id
            )
            # 
            outcome = self._outcomes.matchOutcome(
                session,
                actor_id,
                workspace_id,
                operation_kind,
                operation_id,
                digest,
            )
            if outcome is None:
                raise HTTPException(
                    status_code=503, detail="Operation outcome is unavailable"
                )
            if (outcome.actor_id != actor_id or outcome.workspace_id != workspace_id
                    or outcome.operation_kind != operation_kind or outcome.operation_id != operation_id):
                raise HTTPException(status_code=503, detail="Operation outcome is unavailable")
            return _project_outcome(outcome)

        result = await run_in_threadpool(self._persistence.runReadOnly, read)
        return Response(
            content=_OUTCOME_ADAPTER.dump_json(result),
            media_type="application/json",
        )


# 
