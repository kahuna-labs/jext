from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
from datetime import date
from typing import Literal, NoReturn, cast

import rfc8785
from fastapi import HTTPException, Request
from fastapi.routing import APIRoute
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import text
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
)
from backend.api.transport.recoverable_commands import (
    SecurityConfirmationTransportReceipt,
    TaskExecutionTransportReceipt,
)
from backend.contracts.json_values import JsonValue
from backend.domain.operations import (
    ExpectedResourceRevisionServerValue,
    RecoverableCommandEnvelopeServerValue,
    RecoverableOperationOutcomeServerRecord,
    RecoverableOperationOutcomeState,
)
from backend.domain.security import SecurityResourceScopeServerValue
from backend.persistence.security_configuration_and_audit_data_access_manager import (
    SecurityConfigurationAndAuditDataAccessManager,
)
from backend.persistence.sprint_planning_and_delivery_execution_data_access_manager import (
    SprintPlanningAndDeliveryExecutionDataAccessManager,
)

__all__ = ["OperationOutcomeService"]

_DIGEST_PATTERN = re.compile(r"sha256=[0-9a-f]{64}\Z")
_DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
_MAX_SAFE_INTEGER = (1 << 53) - 1
_WORKSPACE_ROUTE = "/api/workspaces/{workspace_id}"
_PROJECT_ROUTE = _WORKSPACE_ROUTE + "/projects/{project_id}"
_SPRINTS_ROUTE = _PROJECT_ROUTE + "/sprints"
_SPRINT_ROUTE = _SPRINTS_ROUTE + "/{sprint_id}"
_COMMAND_ROUTES: dict[tuple[str, str], frozenset[str]] = {
    ("POST", _WORKSPACE_ROUTE + "/planning/proposal-commands"): frozenset({
        "proposal.story.create", "proposal.story.move", "proposal.story.remove",
        "proposal.epic.handoff",
    }),
    ("POST", _WORKSPACE_ROUTE + "/security/reviews/{review_id}/confirm"): frozenset({
        "security.review.confirm",
    }),
    ("POST", _SPRINTS_ROUTE): frozenset({"sprint.create"}),
    ("PATCH", _SPRINT_ROUTE): frozenset({"sprint.edit"}),
    ("POST", _SPRINT_ROUTE + "/transitions"): frozenset({"sprint.transition"}),
    ("PUT", _SPRINT_ROUTE + "/point-capacity"): frozenset({"sprint.capacity"}),
    ("POST", _SPRINT_ROUTE + "/story-admissions"): frozenset({"story.membership.admit"}),
    ("POST", _SPRINT_ROUTE + "/story-removals"): frozenset({"story.membership.remove"}),
    ("POST", _SPRINT_ROUTE + "/tasks/{task_id}/execution"): frozenset({"task.execution"}),
}
SUPPORTED_RECOVERABLE_OPERATION_KINDS = frozenset().union(*_COMMAND_ROUTES.values())
_TASK_RECEIPT_ADAPTER: TypeAdapter[TaskExecutionTransportReceipt] = TypeAdapter(
    TaskExecutionTransportReceipt
)
_SECURITY_RECEIPT_ADAPTER: TypeAdapter[SecurityConfirmationTransportReceipt] = TypeAdapter(
    SecurityConfirmationTransportReceipt
)

_OUTCOME_SELECT = text(
    """
    SELECT workspace_id, actor_id, operation_kind, operation_id,
           intent_digest, state, receipt, revision,
           task_project_id, task_sprint_id, task_id, recovery_scope
    FROM operation_outcomes
    WHERE workspace_id = :workspace_id
      AND actor_id = :actor_id
      AND operation_kind = :operation_kind
      AND operation_id = :operation_id
    """
)

_OUTCOME_INSERT = text(
    """
    INSERT INTO operation_outcomes
        (workspace_id, actor_id, operation_kind, operation_id,
         intent_digest, state, receipt, revision,
         task_project_id, task_sprint_id, task_id, recovery_scope)
    VALUES
        (:workspace_id, :actor_id, :operation_kind, :operation_id,
         :intent_digest, :state, :receipt, :revision,
         :task_project_id, :task_sprint_id, :task_id, :recovery_scope)
    """
)


def _invalid_envelope() -> NoReturn:
    raise HTTPException(status_code=422, detail="Invalid recoverable command envelope")


def _json_value(value: object) -> JsonValue:
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            _invalid_envelope()
        # Match the browser's interoperable-number rule for integral floats:
        # a non-exponent JSON integer outside the safe range is rejected.
        if value.is_integer() and abs(value) > _MAX_SAFE_INTEGER:
            if b"e" not in rfc8785.dumps(value):
                _invalid_envelope()
        return value
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        result: dict[str, JsonValue] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                _invalid_envelope()
            result[key] = _json_value(item)
        return result
    _invalid_envelope()


def _json_object(value: object) -> dict[str, JsonValue]:
    result = _json_value(value)
    if not isinstance(result, dict):
        _invalid_envelope()
    return result


def _string(value: object) -> str:
    if not isinstance(value, str):
        _invalid_envelope()
    return value


def _revision(value: JsonValue) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _invalid_envelope()
    if isinstance(value, float) and not value.is_integer():
        _invalid_envelope()
    revision = int(value)
    if not 0 <= revision <= _MAX_SAFE_INTEGER:
        _invalid_envelope()
    return revision


def _validate_intent_dates(operation_kind: str, intent: dict[str, JsonValue]) -> None:
    if operation_kind not in ("sprint.create", "sprint.edit"):
        return
    for field in ("startDate", "endDate"):
        if field not in intent:
            if operation_kind == "sprint.create":
                _invalid_envelope()
            continue
        value = intent[field]
        if not isinstance(value, str) or _DATE_PATTERN.fullmatch(value) is None:
            _invalid_envelope()
        try:
            date.fromisoformat(value)
        except ValueError:
            _invalid_envelope()


def _parse_envelope(
    envelope_json: dict[str, JsonValue],
) -> tuple[RecoverableCommandEnvelopeServerValue, str]:
    original = _json_object(envelope_json)
    if set(original) != {
        "version",
        "operationKind",
        "scope",
        "intent",
        "expectedRevisions",
    }:
        _invalid_envelope()

    version = original["version"]
    if (
        isinstance(version, bool)
        or not isinstance(version, (int, float))
        or version != 1
    ):
        _invalid_envelope()

    operation_kind = _string(original["operationKind"])
    scope = _json_object(original["scope"])
    intent = _json_object(original["intent"])
    _validate_intent_dates(operation_kind, intent)
    revisions_value = original["expectedRevisions"]
    if not isinstance(revisions_value, list):
        _invalid_envelope()

    revisions: list[ExpectedResourceRevisionServerValue] = []
    seen: set[tuple[str, str]] = set()
    for item in revisions_value:
        revision_object = _json_object(item)
        if set(revision_object) != {"resourceType", "resourceId", "revision"}:
            _invalid_envelope()
        resource_type = _string(revision_object["resourceType"])
        resource_id = _string(revision_object["resourceId"])
        if not resource_type or not resource_id:
            _invalid_envelope()
        identity = (resource_type, resource_id)
        if identity in seen:
            _invalid_envelope()
        seen.add(identity)
        revisions.append(
            ExpectedResourceRevisionServerValue(
                resource_type=resource_type,
                resource_id=resource_id,
                revision=_revision(revision_object["revision"]),
            )
        )

    try:
        canonical = rfc8785.dumps(envelope_json)
    except ValueError as exc:
        raise HTTPException(
            status_code=422, detail="Envelope cannot be canonicalized"
        ) from exc
    digest = "sha256=" + hashlib.sha256(canonical).hexdigest()

    return (
        RecoverableCommandEnvelopeServerValue(
            version=1,
            operation_kind=operation_kind,
            scope=scope,
            intent=intent,
            expected_revisions=tuple(revisions),
        ),
        digest,
    )


def _authenticated_actor(request: Request) -> str:
    context = getattr(request.state, "admitted_context", None)
    if not isinstance(context, AdmittedRequestContext):
        raise RuntimeError("Authenticated request identity is unavailable")
    if context.workspace_id != _workspace_id(request):
        raise HTTPException(status_code=403, detail="Workspace context mismatch")
    return context.account_id


def _workspace_id(request: Request) -> str:
    return _string(request.path_params["workspace_id"])


def _validate_scope(
    request: Request,
    actor_id: str,
    workspace_id: str,
    scope: dict[str, JsonValue],
) -> None:
    expected = {"actorId": actor_id, "workspaceId": workspace_id}
    for path_key, wire_key in (
        ("project_id", "projectId"),
        ("sprint_id", "sprintId"),
        ("task_id", "taskId"),
        ("review_id", "reviewId"),
    ):
        if path_key in request.path_params:
            path_value = request.path_params[path_key]
            if not isinstance(path_value, str) or not path_value:
                raise HTTPException(status_code=403, detail="Command scope mismatch")
            expected[wire_key] = path_value
    if scope != expected:
        raise HTTPException(status_code=403, detail="Command scope mismatch")


def _validate_command_route(request: Request, operation_kind: str) -> None:
    route = request.scope.get("route")
    if not isinstance(route, APIRoute):
        raise HTTPException(status_code=400, detail="Registered command route required")
    kinds = _COMMAND_ROUTES.get((request.method, route.path))
    if kinds is None or operation_kind not in kinds:
        raise HTTPException(status_code=400, detail="Operation kind does not match route")
    # FastAPI normally supplies these; fail closed if a caller invokes the
    # service with an incomplete route context.
    for path_key in ("workspace_id", "project_id", "sprint_id", "task_id", "review_id"):
        if "{" + path_key + "}" in route.path:
            value = request.path_params.get(path_key)
            if not isinstance(value, str) or not value:
                raise HTTPException(status_code=403, detail="Command scope mismatch")


def _stored_string(value: object) -> str:
    if not isinstance(value, str):
        raise RuntimeError("Invalid stored operation outcome")
    return value


def _stored_revision(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RuntimeError("Invalid stored operation outcome revision")
    return value


def _stored_state(value: object) -> RecoverableOperationOutcomeState:
    if value == "confirmed":
        return "confirmed"
    if value == "rejected":
        return "rejected"
    raise HTTPException(status_code=503, detail="Operation outcome is unavailable")


def _stored_task_scope(row: RowMapping) -> tuple[str | None, str | None, str | None]:
    scope = (row["task_project_id"], row["task_sprint_id"], row["task_id"])
    if scope == (None, None, None):
        return None, None, None
    if not all(isinstance(value, str) and value and value == value.strip() for value in scope):
        raise HTTPException(status_code=503, detail="Task outcome scope is unavailable")
    return _stored_string(scope[0]), _stored_string(scope[1]), _stored_string(scope[2])


def _scope_id(value: object) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("Invalid recovery scope identity")
    return value


def _validate_recovery_scope(
    operation_kind: str, scope: dict[str, JsonValue], workspace_id: str,
) -> dict[str, JsonValue]:
    """Validate the stored, minimal authorization scope without a receipt."""
    if type(scope.get("version")) is not int or scope.get("version") != 1:
        raise ValueError("Invalid recovery scope version")

    def exact(keys: set[str]) -> None:
        if set(scope) != keys | {"version"}:
            raise ValueError("Invalid recovery scope fields")

    if operation_kind == "task.execution":
        exact({"projectId", "sprintId", "taskId"})
        for key in ("projectId", "sprintId", "taskId"):
            _scope_id(scope[key])
    elif operation_kind == "sprint.create":
        exact({"projectId", "teamId"})
        _scope_id(scope["projectId"])
        _scope_id(scope["teamId"])
    elif operation_kind in ("sprint.edit", "sprint.capacity", "sprint.transition"):
        keys = {"projectId", "sprintId"}
        if operation_kind == "sprint.transition":
            keys.add("targetState")
        exact(keys)
        _scope_id(scope["projectId"])
        _scope_id(scope["sprintId"])
        if operation_kind == "sprint.transition" and scope["targetState"] not in (
            "planned", "active", "completed", "cancelled"
        ):
            raise ValueError("Invalid recovery lifecycle target")
    elif operation_kind in ("story.membership.admit", "story.membership.remove"):
        exact({"projectId", "sprintId", "storyId"})
        for key in ("projectId", "sprintId", "storyId"):
            _scope_id(scope[key])
    elif operation_kind in ("proposal.story.create", "proposal.story.move",
                            "proposal.story.remove", "proposal.epic.handoff"):
        exact({"productId", "sourceType", "sourceId", "stories", "destinationProjectId", "destinationSprintId"})
        _scope_id(scope["productId"])
        source_id = _scope_id(scope["sourceId"])
        source_type = "epic" if operation_kind == "proposal.epic.handoff" else "story"
        if scope["sourceType"] != source_type:
            raise ValueError("Invalid proposal recovery source")
        destination_project, destination_sprint = scope["destinationProjectId"], scope["destinationSprintId"]
        if operation_kind == "proposal.story.remove":
            if destination_project is not None or destination_sprint is not None:
                raise ValueError("Invalid proposal recovery destination")
        else:
            _scope_id(destination_project)
            _scope_id(destination_sprint)
        stories = scope["stories"]
        if not isinstance(stories, list) or not stories:
            raise ValueError("Invalid proposal recovery Stories")
        seen: set[str] = set()
        for entry in stories:
            if not isinstance(entry, dict) or set(entry) != {"storyId", "formerProposalId", "formerSprintId", "formerProjectId"}:
                raise ValueError("Invalid proposal recovery Story")
            story_id = _scope_id(entry["storyId"])
            if story_id in seen:
                raise ValueError("Duplicate proposal recovery Story")
            seen.add(story_id)
            proposal_id, sprint_id, project_id = entry["formerProposalId"], entry["formerSprintId"], entry["formerProjectId"]
            if (proposal_id is None) != (sprint_id is None) or (proposal_id is None) != (project_id is None):
                raise ValueError("Invalid former proposal scope")
            if proposal_id is not None:
                _scope_id(proposal_id)
                _scope_id(sprint_id)
                _scope_id(project_id)
            if operation_kind == "proposal.story.create" and proposal_id is not None:
                raise ValueError("Invalid former proposal scope")
            if operation_kind in ("proposal.story.move", "proposal.story.remove") and proposal_id is None:
                raise ValueError("Missing former proposal scope")
        if source_type == "story" and (len(stories) != 1 or source_id not in seen):
            raise ValueError("Invalid proposal recovery source")
    elif operation_kind == "security.review.confirm":
        exact({"reviewId", "changeKind", "securityScope"})
        _scope_id(scope["reviewId"])
        if scope["changeKind"] not in ("role", "binding", "policy"):
            raise ValueError("Invalid security recovery change")
        security_scope = scope["securityScope"]
        if not isinstance(security_scope, dict) or set(security_scope) != {"kind", "resourceId"}:
            raise ValueError("Invalid security recovery scope")
        scope_kind = security_scope["kind"]
        if scope_kind not in ("workspace", "project", "team", "item"):
            raise ValueError("Invalid security recovery scope")
        SecurityResourceScopeServerValue(
            workspace_id, cast(Literal["workspace", "project", "team", "item"], scope_kind),
            _scope_id(security_scope["resourceId"]),
        )
    else:
        raise ValueError("Unsupported recovery operation kind")
    return scope


def _recovery_scope_from_envelope(
    session: Session, envelope: RecoverableCommandEnvelopeServerValue,
    *, actor_id: str, workspace_id: str,
) -> dict[str, JsonValue]:
    kind, request_scope, intent = envelope.operation_kind, envelope.scope, envelope.intent
    scope: dict[str, JsonValue] = {"version": 1}
    if kind == "task.execution":
        scope.update({key: request_scope.get(key) for key in ("projectId", "sprintId", "taskId")})
    elif kind == "sprint.create":
        scope.update({"projectId": request_scope.get("projectId"), "teamId": intent.get("teamId")})
    elif kind in ("sprint.edit", "sprint.capacity", "sprint.transition"):
        scope.update({key: request_scope.get(key) for key in ("projectId", "sprintId")})
        if kind == "sprint.transition":
            scope["targetState"] = intent.get("targetState")
    elif kind in ("story.membership.admit", "story.membership.remove"):
        scope.update({"projectId": request_scope.get("projectId"),
                      "sprintId": request_scope.get("sprintId"), "storyId": intent.get("storyId")})
    elif kind in ("proposal.story.create", "proposal.story.move", "proposal.story.remove", "proposal.epic.handoff"):
        is_epic = kind == "proposal.epic.handoff"
        sprint_store = SprintPlanningAndDeliveryExecutionDataAccessManager()

        def former_project(value: JsonValue) -> str | None:
            if value is None:
                return None
            sprint_id = _scope_id(value)
            project_id = sprint_store.readSprintProjectId(session, workspace_id=workspace_id, sprint_id=sprint_id)
            if project_id is None:
                raise HTTPException(status_code=503, detail="Former Sprint scope is unavailable")
            return _scope_id(project_id)

        if is_epic:
            affected = intent.get("affectedStories")
            if not isinstance(affected, list):
                raise ValueError("Missing proposal recovery Stories")
            stories: list[JsonValue] = []
            for entry in affected:
                if not isinstance(entry, dict) or not {"storyId", "formerProposalId", "formerSprintId"} <= set(entry):
                    raise ValueError("Invalid proposal recovery Story")
                stories.append({"storyId": entry["storyId"], "formerProposalId": entry["formerProposalId"],
                                "formerSprintId": entry["formerSprintId"],
                                "formerProjectId": former_project(entry["formerSprintId"])})
        else:
            former_sprint = None if kind == "proposal.story.create" else intent.get("formerSprintId")
            stories = [{"storyId": intent.get("storyId"),
                        "formerProposalId": None if kind == "proposal.story.create" else intent.get("formerProposalId"),
                        "formerSprintId": former_sprint, "formerProjectId": former_project(former_sprint)}]
        scope.update({"productId": intent.get("productId"), "sourceType": "epic" if is_epic else "story",
                      "sourceId": intent.get("epicId" if is_epic else "storyId"), "stories": stories,
                      "destinationProjectId": intent.get("destinationProjectId"),
                      "destinationSprintId": intent.get("destinationSprintId")})
    elif kind == "security.review.confirm":
        review_id = _scope_id(request_scope.get("reviewId"))
        review = SecurityConfigurationAndAuditDataAccessManager().readReview(
            session, workspace_id=workspace_id, review_id=review_id,
        )
        if (review is None or review.actor_id != actor_id or review.workspace_id != workspace_id
                or rfc8785.dumps(review.intent) != rfc8785.dumps(intent)):
            raise HTTPException(status_code=503, detail="Security review scope is unavailable")
        scope.update({"reviewId": review_id, "changeKind": intent.get("kind"), "securityScope": intent.get("scope")})
    else:
        raise ValueError("Unsupported recovery operation kind")
    return _validate_recovery_scope(kind, scope, workspace_id)


def _stored_recovery_scope(row: RowMapping, operation_kind: str, workspace_id: str) -> dict[str, JsonValue] | None:
    stored = row["recovery_scope"]
    if stored is None:
        return None

    def unique_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate recovery scope field")
            result[key] = value
        return result

    try:
        decoded: object = json.loads(_stored_string(stored), object_pairs_hook=unique_pairs)
        scope = _json_object(decoded)
        return _validate_recovery_scope(operation_kind, scope, workspace_id)
    except (ValueError, TypeError, RuntimeError, HTTPException) as exc:
        raise HTTPException(status_code=503, detail="Operation recovery scope is unavailable") from exc


def _outcome_from_row(row: RowMapping) -> RecoverableOperationOutcomeServerRecord:
    receipt_column: object = row["receipt"]
    receipt: dict[str, JsonValue] | None
    if receipt_column is None:
        receipt = None
    else:
        try:
            decoded: object = json.loads(_stored_string(receipt_column))
            receipt = _json_object(decoded)
        except (ValueError, TypeError, RuntimeError, HTTPException) as exc:
            raise HTTPException(status_code=503, detail="Operation outcome is unavailable") from exc

    state = _stored_state(row["state"])
    if (state == "confirmed") != (receipt is not None):
        raise HTTPException(status_code=503, detail="Operation outcome is unavailable")
    task_project_id, task_sprint_id, task_id = _stored_task_scope(row)
    workspace_id = _stored_string(row["workspace_id"])
    operation_kind = _stored_string(row["operation_kind"])
    recovery_scope = _stored_recovery_scope(row, operation_kind, workspace_id)
    if operation_kind != "task.execution" and any(
        value is not None for value in (task_project_id, task_sprint_id, task_id)
    ):
        raise HTTPException(status_code=503, detail="Operation outcome scope is unavailable")
    if recovery_scope is not None and operation_kind == "task.execution" and (
        recovery_scope["projectId"], recovery_scope["sprintId"], recovery_scope["taskId"]
    ) != (task_project_id, task_sprint_id, task_id):
        raise HTTPException(status_code=503, detail="Task outcome scope is unavailable")
    return RecoverableOperationOutcomeServerRecord(
        workspace_id=workspace_id,
        actor_id=_stored_string(row["actor_id"]),
        operation_kind=operation_kind,
        operation_id=_stored_string(row["operation_id"]),
        intent_digest=_stored_string(row["intent_digest"]),
        state=state,
        receipt=receipt,
        revision=_stored_revision(row["revision"]),
        task_project_id=task_project_id,
        task_sprint_id=task_sprint_id,
        task_id=task_id,
        recovery_scope=recovery_scope,
    )


def _find_outcome(
    session: Session,
    actor_id: str,
    workspace_id: str,
    operation_kind: str,
    operation_id: str,
) -> RecoverableOperationOutcomeServerRecord | None:
    row = session.execute(
        _OUTCOME_SELECT,
        {
            "workspace_id": workspace_id,
            "actor_id": actor_id,
            "operation_kind": operation_kind,
            "operation_id": operation_id,
        },
    ).mappings().one_or_none()
    if row is None:
        return None
    return _outcome_from_row(row)


class OperationOutcomeService:
    """Persist and recover command outcomes in the caller's session."""

    def _validate(
        self,
        session: Session,
        request: Request,
        operation_id: str,
        envelope_json: dict[str, JsonValue],
    ) -> tuple[
        RecoverableCommandEnvelopeServerValue,
        str,
        RecoverableOperationOutcomeServerRecord | None,
        str,
        str,
    ]:
        envelope, digest = _parse_envelope(envelope_json)
        _validate_command_route(request, envelope.operation_kind)
        operation_ids = request.headers.getlist("Idempotency-Key")
        if (
            len(operation_ids) != 1
            or not operation_id
            or operation_id != operation_id.strip()
            or operation_ids[0] != operation_id
        ):
            raise HTTPException(status_code=400, detail="Invalid operation identity")
        workspace_id = _workspace_id(request)
        actor_id = _authenticated_actor(request)
        _validate_scope(request, actor_id, workspace_id, envelope.scope)

        existing = _find_outcome(
            session, actor_id, workspace_id, envelope.operation_kind, operation_id
        )
        if existing is not None and not hmac.compare_digest(
            existing.intent_digest, digest
        ):
            raise HTTPException(
                status_code=409, detail="Operation identity conflicts with prior intent"
            )
        return envelope, digest, existing, actor_id, workspace_id

    # 
    def validateEnvelope(
        self,
        session: Session,
        request: Request,
        operation_id: str,
        envelope_json: dict[str, JsonValue],
    ) -> tuple[
        RecoverableCommandEnvelopeServerValue,
        str,
        RecoverableOperationOutcomeServerRecord | None,
    ]:
        envelope, digest, existing, _, _ = self._validate(
            session, request, operation_id, envelope_json
        )
        return envelope, digest, existing

    # 
    def validateAndStore(
        self,
        session: Session,
        request: Request,
        operation_id: str,
        envelope_json: dict[str, JsonValue],
        state: str,
        receipt: dict[str, JsonValue] | None,
    ) -> RecoverableOperationOutcomeServerRecord:
        if state not in ("confirmed", "rejected") or (
            (state == "confirmed") != (receipt is not None)
        ):
            raise ValueError("Invalid operation outcome state or receipt")
        outcome_state: RecoverableOperationOutcomeState = (
            "confirmed" if state == "confirmed" else "rejected"
        )
        envelope, digest, existing, actor_id, workspace_id = self._validate(
            session, request, operation_id, envelope_json
        )
        if existing is not None:
            # Controllers must authorize and replay the result returned by
            # validateEnvelope before issuing effects. A settlement attempted
            # afterwards must fail so the caller's transaction rolls back.
            raise HTTPException(
                status_code=409, detail="Operation outcome already exists"
            )
        try:
            recovery_scope = _recovery_scope_from_envelope(
                session, envelope, actor_id=actor_id, workspace_id=workspace_id,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Invalid operation recovery scope") from exc
        task_project_id: str | None = None
        task_sprint_id: str | None = None
        task_id: str | None = None
        if "taskId" in envelope.scope:
            task_project_id = _string(envelope.scope.get("projectId"))
            task_sprint_id = _string(envelope.scope.get("sprintId"))
            task_id = _string(envelope.scope["taskId"])
            if not task_project_id or not task_sprint_id or not task_id:
                raise ValueError("Task outcome scope is incomplete")
        if receipt is not None and receipt.get("operationId") != operation_id:
            raise ValueError("Operation receipt identity mismatch")
        if envelope.operation_kind == "task.execution" and receipt is not None:
            try:
                task_receipt = _TASK_RECEIPT_ADAPTER.validate_python(receipt, strict=True)
            except ValidationError as exc:
                raise ValueError("Invalid Task execution receipt") from exc
            if (
                task_receipt != receipt
                or task_receipt["projectId"] != task_project_id
                or task_receipt["sprintId"] != task_sprint_id
                or task_receipt["taskId"] != task_id
            ):
                raise ValueError("Task receipt does not match its command scope")
        if envelope.operation_kind == "security.review.confirm" and receipt is not None:
            try:
                security_receipt = _SECURITY_RECEIPT_ADAPTER.validate_python(
                    receipt, strict=True
                )
            except ValidationError as exc:
                raise ValueError("Invalid security confirmation receipt") from exc
            if (
                security_receipt != receipt
                or security_receipt["reviewId"] != envelope.scope.get("reviewId")
                or security_receipt["change"]["kind"] != recovery_scope["changeKind"]
                or security_receipt["change"]["scope"] != recovery_scope["securityScope"]
                or (
                    security_receipt["change"]["scope"]["kind"] == "workspace"
                    and security_receipt["change"]["scope"]["resourceId"] != workspace_id
                )
            ):
                raise ValueError("Security confirmation receipt does not match its review or workspace")
        stored_receipt: dict[str, JsonValue] | None = None
        receipt_json: str | None = None
        if receipt is not None:
            stored_receipt = _json_object(receipt)
            receipt_json = json.dumps(
                stored_receipt, allow_nan=False, separators=(",", ":")
            )

        revision = 0
        session.execute(
            _OUTCOME_INSERT,
            {
                "workspace_id": workspace_id,
                "actor_id": actor_id,
                "operation_kind": envelope.operation_kind,
                "operation_id": operation_id,
                "intent_digest": digest,
                "state": state,
                "receipt": receipt_json,
                "revision": revision,
                "task_project_id": task_project_id,
                "task_sprint_id": task_sprint_id,
                "task_id": task_id,
                "recovery_scope": json.dumps(recovery_scope, ensure_ascii=False, allow_nan=False, separators=(",", ":")),
            },
        )
        return RecoverableOperationOutcomeServerRecord(
            workspace_id=workspace_id,
            actor_id=actor_id,
            operation_kind=envelope.operation_kind,
            operation_id=operation_id,
            intent_digest=digest,
            state=outcome_state,
            receipt=stored_receipt,
            revision=revision,
            task_project_id=task_project_id,
            task_sprint_id=task_sprint_id,
            task_id=task_id,
            recovery_scope=recovery_scope,
        )

    def record(
        self,
        session: Session,
        request: Request,
        operation_id: str,
        envelope_json: dict[str, JsonValue],
        state: str,
        receipt: dict[str, JsonValue] | None,
    ) -> RecoverableOperationOutcomeServerRecord:
        return self.validateAndStore(
            session, request, operation_id, envelope_json, state, receipt
        )

    def storeReceipt(
        self,
        session: Session,
        request: Request,
        operation_id: str,
        envelope_json: dict[str, JsonValue],
        state: str,
        receipt: dict[str, JsonValue] | None,
    ) -> RecoverableOperationOutcomeServerRecord:
        return self.validateAndStore(
            session, request, operation_id, envelope_json, state, receipt
        )

    # 
    def match(
        self,
        session: Session,
        actor_id: str,
        workspace_id: str,
        operation_kind: str,
        operation_id: str,
        digest: str,
    ) -> RecoverableOperationOutcomeServerRecord | None:
        if _DIGEST_PATTERN.fullmatch(digest) is None:
            raise HTTPException(status_code=400, detail="Invalid operation digest")

        outcome = _find_outcome(
            session, actor_id, workspace_id, operation_kind, operation_id
        )
        if outcome is None:
            return None
        if not hmac.compare_digest(outcome.intent_digest, digest):
            raise HTTPException(status_code=409, detail="Operation digest mismatch")
        return outcome

    def matchOutcome(
        self,
        session: Session,
        actor_id: str,
        workspace_id: str,
        operation_kind: str,
        operation_id: str,
        digest: str,
    ) -> RecoverableOperationOutcomeServerRecord | None:
        return self.match(
            session, actor_id, workspace_id, operation_kind, operation_id, digest
        )

    def readRecoveryScope(
        self, session: Session, *, actor_id: str, workspace_id: str,
        operation_kind: str, operation_id: str,
    ) -> dict[str, JsonValue]:
        """Read internal original scope for current authorization, never from a receipt."""
        outcome = _find_outcome(session, actor_id, workspace_id, operation_kind, operation_id)
        if outcome is None or outcome.recovery_scope is None:
            raise HTTPException(status_code=503, detail="Operation recovery scope is unavailable")
        return outcome.recovery_scope

    # 
    def readMatchingOutcome(
        self,
        session: Session,
        actor_id: str,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        operation_kind: str,
        operation_id: str,
        digest: str,
    ) -> RecoverableOperationOutcomeServerRecord | None:
        if operation_kind != "task.execution":
            raise HTTPException(status_code=400, detail="Invalid Task operation kind")
        outcome = self.match(
            session, actor_id, workspace_id, operation_kind, operation_id, digest
        )
        if outcome is None:
            return None

        stored_scope = (outcome.task_project_id, outcome.task_sprint_id, outcome.task_id)
        if None in stored_scope:
            raise HTTPException(status_code=503, detail="Task outcome scope is unavailable")
        if stored_scope != (project_id, sprint_id, task_id):
            raise HTTPException(status_code=403, detail="Task outcome scope mismatch")
        receipt = outcome.receipt
        if receipt is None:
            if outcome.state == "rejected":
                return outcome
            raise HTTPException(status_code=503, detail="Task outcome receipt is unavailable")
        try:
            task_receipt = _TASK_RECEIPT_ADAPTER.validate_python(receipt, strict=True)
        except ValidationError as exc:
            raise HTTPException(
                status_code=503, detail="Task outcome receipt is unavailable"
            ) from exc

        if (
            task_receipt != receipt
            or task_receipt["operationId"] != operation_id
            or task_receipt["projectId"] != project_id
            or task_receipt["sprintId"] != sprint_id
            or task_receipt["taskId"] != task_id
        ):
            raise HTTPException(status_code=403, detail="Task outcome scope mismatch")
        return outcome


# 
