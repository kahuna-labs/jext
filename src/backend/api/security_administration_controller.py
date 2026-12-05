from __future__ import annotations

import json
import math
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import uuid
from typing import Literal, cast

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.api.transport.recoverable_commands import SecurityConfirmationTransportReceipt

from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.contracts.json_values import JsonValue
from backend.domain.categories import AccessDecisionServerCategory
from backend.domain.identity import AccountIdentityServerRecord, WorkspaceMembershipServerRecord
from backend.domain.security import (
    AdministrativeAuditEvidenceServerRecord,
    BusinessRoleServerId,
    ReviewedSecurityChangeServerRecord,
    ScopedRoleBindingServerRecord,
    SecurityGroupRoleMembershipServerRecord,
    SecurityResourceScopeServerValue,
    WorkspaceRoleCapabilityServerRecord,
)
from backend.persistence.identity_and_workspace_membership_data_access_manager import IdentityAndWorkspaceMembershipDataAccessManager
from backend.persistence.security_configuration_and_audit_data_access_manager import (
    SecurityConfigurationAndAuditDataAccessManager,
    SecurityReviewStale,
    validateSecurityReviewedChange,
)
from backend.persistence.live_invalidation_outbox_data_access_manager import InvalidationCueInput, LiveInvalidationOutboxDataAccessManager
from backend.persistence.sql_alchemy_persistence_boundary import (
    SqlAlchemyPersistenceBoundary,
)
from backend.services.authorization_decision_producer import (
    AuthorizationDecisionProducer,
)
from backend.services.operation_outcome_service import OperationOutcomeService

__all__ = ["SecurityAdministrationController"]


def _json_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object member")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def _json_value(value: object) -> JsonValue:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("JSON numbers must be finite")
        return value
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        result: dict[str, JsonValue] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("JSON object keys must be strings")
            result[key] = _json_value(item)
        return result
    raise ValueError("Invalid JSON value")


async def _request_object(request: Request) -> dict[str, JsonValue]:
    try:
        parsed: object = json.loads(
            (await request.body()).decode("utf-8"),
            object_pairs_hook=_json_pairs,
            parse_constant=_reject_constant,
        )
        value = _json_value(parsed)
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Invalid JSON object") from exc
    if not isinstance(value, dict):
        raise HTTPException(status_code=422, detail="Invalid JSON object")
    return value


def _workspace(context: AdmittedRequestContext) -> str:
    workspace_id = context.workspace_id
    if workspace_id is None:
        raise HTTPException(status_code=400, detail="Workspace context is required")
    return workspace_id


def _creation_intent(body: dict[str, JsonValue], workspace_id: str) -> dict[str, JsonValue]:
    """Validate the tagged review request without replacing its original intent."""
    try:
        change = validateSecurityReviewedChange(body)
        scope = change["scope"]
        SecurityResourceScopeServerValue(
            workspace_id, cast(Literal["workspace", "project", "team", "item"], scope["kind"]),
            scope["resourceId"],
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid security review intent") from exc
    return body


def _confirmation_intent(body: dict[str, JsonValue]) -> dict[str, JsonValue]:
    # The security confirmation envelope carries the original reviewed intent.
    # The outcome service validates the whole envelope and its request scope.
    intent = body.get("intent")
    if not isinstance(intent, dict):
        raise HTTPException(status_code=422, detail="Invalid security confirmation intent")
    return intent


def _operation_id(request: Request) -> str:
    values = request.headers.getlist("Idempotency-Key")
    if len(values) != 1 or not values[0] or values[0] != values[0].strip():
        raise HTTPException(status_code=400, detail="Invalid Idempotency-Key header")
    return values[0]


def _same_json(left: JsonValue, right: JsonValue) -> bool:
    if left is None or right is None:
        return left is None and right is None
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    if isinstance(left, str) and isinstance(right, str):
        return left == right
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _same_json(a, b) for a, b in zip(left, right)
        )
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            _same_json(value, right[key]) for key, value in left.items()
        )
    return False


def _review_disclosure(
    projection: dict[str, JsonValue],
    basis: dict[str, JsonValue],
) -> tuple[JsonValue, JsonValue]:
    impact = projection.get("impact")
    revisions = projection.get("basisRevisions")
    if (set(projection) != {"impact", "basisRevisions"}
            or not isinstance(impact, dict) or not isinstance(revisions, list)
            or not _same_json(revisions, basis.get("revisions"))):
        raise HTTPException(status_code=503, detail="Security review disclosure unavailable")
    for entry in revisions:
        if (not isinstance(entry, dict)
                or set(entry) != {"resourceType", "resourceId", "revision"}
                or entry.get("resourceType") not in ("role", "policy")
                or not isinstance(entry.get("resourceId"), str)
                or type(entry.get("revision")) is not int):
            raise HTTPException(status_code=503, detail="Security review disclosure unavailable")
    return impact, revisions


class SecurityAdministrationController:
    """Own the protected review and reviewed-change boundaries."""

    def __init__(
        self,
        persistence: SqlAlchemyPersistenceBoundary,
        protected_request: FastApiProtectedRequestDependency,
    ) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._authorization = AuthorizationDecisionProducer()
        self._outcomes = OperationOutcomeService()

    def _security_manager(self) -> SecurityConfigurationAndAuditDataAccessManager:
        participant = self._persistence.participants["security"]
        if not isinstance(participant, SecurityConfigurationAndAuditDataAccessManager):
            raise RuntimeError("Invalid security persistence participant")
        return participant

    def _check_authority(
        self,
        session: Session,
        context: AdmittedRequestContext,
        workspace_id: str,
        intent: dict[str, JsonValue],
    ) -> None:
        decision = self._authorization.evaluateSecurityChange(context, intent, session=session)

        scope = intent.get("scope")
        try:
            identity = self._authorization.securityChangeIdentity(workspace_id, intent)
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=503, detail="Security authorization unavailable") from exc
        if (decision.principal_id != context.account_id or decision.workspace_id != workspace_id
                or not isinstance(scope, dict) or decision.resource_kind != "security_change"
                or decision.resource_id != identity
                or decision.action != f"security_{intent.get('kind')}_manage"
                or decision.field is not None or decision.relationship is not None or decision.restrictions):
            raise HTTPException(status_code=503, detail="Security authorization unavailable")
        if decision.decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(status_code=403, detail="Security change denied")
        if decision.decision != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(status_code=503, detail="Security authorization unavailable")

    def _review_snapshot(
        self, session: Session, review: ReviewedSecurityChangeServerRecord,
    ) -> tuple[dict[str, JsonValue], dict[str, JsonValue]]:
        manager = self._security_manager()
        roles, bindings, groups, policies = manager.readWorkspaceSecurityFacts(session, workspace_id=review.workspace_id)
        identity = self._persistence.participants["identity"]
        if not isinstance(identity, IdentityAndWorkspaceMembershipDataAccessManager):
            raise RuntimeError("Invalid identity persistence participant")
        accounts, memberships = identity.facts(session, workspace_id=review.workspace_id, account_id=None)
        if {a.id for a in accounts} != {m.account_id for m in memberships}:
            raise HTTPException(status_code=503, detail="Security membership facts unavailable")
        intent = validateSecurityReviewedChange(review.intent)
        if intent["kind"] in ("role", "binding"):
            self.validateRoleChange(review, roles, bindings, groups, memberships, accounts)
        revisions: list[JsonValue] = []
        if intent["kind"] in ("role", "binding") and intent["operation"] != "create":
            role_id = intent["roleId"]
            role = next((item for item in roles if item.id == role_id), None)
            if role is None:
                raise HTTPException(status_code=409, detail="Security role changed")
            if intent["kind"] == "role":
                if (role.revision != intent["revision"] or role.scope.kind != intent["scope"]["kind"]
                        or role.scope.resource_id != intent["scope"]["resourceId"]):
                    raise HTTPException(status_code=409, detail="Security role changed")
            revisions.append({"resourceType": "role", "resourceId": role.id, "revision": role.revision})
        elif intent["kind"] == "policy" and intent["operation"] != "create":
            policy = next((item for item in policies if item.id == intent["policyId"]), None)
            if (policy is None or policy.revision != intent["revision"]
                    or policy.scope.kind != intent["scope"]["kind"]
                    or policy.scope.resource_id != intent["scope"]["resourceId"]):
                raise HTTPException(status_code=409, detail="Security policy changed")
            revisions.append({"resourceType": "policy", "resourceId": policy.id, "revision": policy.revision})
        members: list[JsonValue] = [
            {"accountId": account.id, "accountRevision": account.revision, "accountActive": account.active,
             "membershipActive": next(m.active for m in memberships if m.account_id == account.id)}
            for account in sorted(accounts, key=lambda a: a.id)
        ]
        basis: dict[str, JsonValue] = {
            "security": manager.reviewSecurityBasis(session, workspace_id=review.workspace_id),
            "members": members, "revisions": revisions,
        }
        # The permitted impact contains only fields supplied by the authorized actor.
        projection: dict[str, JsonValue] = {"impact": {"change": dict(review.intent),
            "currentRevision": revisions[0]["revision"] if revisions and isinstance(revisions[0], dict) else None},
            "basisRevisions": revisions}
        return basis, projection

    # 
    async def createReview(self, request: Request) -> Response:
        context = await self._protected_request.protectedRequest(request)
        workspace_id = _workspace(context)
        body = await _request_object(request)
        intent = _creation_intent(body, workspace_id)

        def prepare(session: Session) -> ReviewedSecurityChangeServerRecord:
            self._check_authority(session, context, workspace_id, intent)
            draft = ReviewedSecurityChangeServerRecord(
                id=str(uuid.uuid4()), actor_id=context.account_id, workspace_id=workspace_id,
                intent=intent, basis={}, projection={},
                valid_until_utc=datetime.now(timezone.utc) + timedelta(minutes=10),
            )
            basis, projection = self._review_snapshot(session, draft)
            review = replace(draft, basis=basis, projection=projection)
            _review_disclosure(review.projection, review.basis)
            return self._security_manager().createReview(session, review=review)

        review = await run_in_threadpool(self._persistence.runTransaction, prepare)
        return JSONResponse(self.confirmReviewCreation(review))

    # 
    async def confirmReview(self, request: Request) -> Response:
        context = await self._protected_request.protectedRequest(request)
        workspace_id = _workspace(context)
        review_id = request.path_params["review_id"]
        if not isinstance(review_id, str) or not review_id:
            raise HTTPException(status_code=400, detail="Invalid review identity")
        body = await _request_object(request)
        operation_id = _operation_id(request)

        def confirm(session: Session) -> dict[str, JsonValue]:
            envelope, _digest, existing = self._outcomes.validateEnvelope(session, request, operation_id, body)
            if envelope.operation_kind != "security.review.confirm":
                raise HTTPException(status_code=422, detail="Invalid security confirmation")
            submitted_intent = _creation_intent(_confirmation_intent(body), workspace_id)
            review = self._security_manager().readReview(session, workspace_id=workspace_id, review_id=review_id)
            if review is None or review.actor_id != context.account_id or review.workspace_id != workspace_id:
                raise HTTPException(status_code=404, detail="Security review not found")
            if not _same_json(review.intent, submitted_intent) or not _same_json(envelope.intent, submitted_intent):
                raise HTTPException(status_code=409, detail="Security review is stale")
            submitted_revisions: list[JsonValue] = [
                {"resourceType": item.resource_type, "resourceId": item.resource_id, "revision": item.revision}
                for item in envelope.expected_revisions
            ]
            _impact, revisions = _review_disclosure(review.projection, review.basis)
            if not _same_json(submitted_revisions, revisions):
                raise HTTPException(status_code=409, detail="Security review is stale")

            if existing is not None:
                decision = self._authorization.authorizeGenericRecovery(
                    session, context, workspace_id, envelope.operation_kind, operation_id,
                )
                if (decision.principal_id != context.account_id or decision.workspace_id != workspace_id
                        or decision.resource_kind != "operation_outcome" or decision.resource_id != operation_id
                        or decision.action != "operation_recovery:security.review.confirm"
                        or decision.field is not None or decision.relationship is not None or decision.restrictions):
                    raise HTTPException(status_code=503, detail="Security confirmation recovery unavailable")
                if decision.decision == AccessDecisionServerCategory.DENIED:
                    raise HTTPException(status_code=403, detail="Security confirmation recovery denied")
                if decision.decision != AccessDecisionServerCategory.ALLOWED:
                    raise HTTPException(status_code=503, detail="Security confirmation recovery unavailable")
                if existing.state == "rejected":
                    raise HTTPException(status_code=409, detail="Security confirmation rejected")
                if existing.receipt is None:
                    raise HTTPException(status_code=503, detail="Security confirmation recovery unavailable")
                try:
                    receipt = TypeAdapter(SecurityConfirmationTransportReceipt).validate_python(existing.receipt, strict=True)
                except ValidationError as exc:
                    raise HTTPException(status_code=503, detail="Security confirmation recovery unavailable") from exc
                change = receipt["change"]
                if (receipt != existing.receipt or receipt["operationId"] != operation_id
                        or receipt["reviewId"] != review_id or not receipt["auditEventId"]
                        or receipt["auditEventId"] != receipt["auditEventId"].strip()
                        or change["kind"] != submitted_intent["kind"]
                        or not _same_json(_json_value(change["scope"]), submitted_intent["scope"])):
                    raise HTTPException(status_code=503, detail="Security confirmation recovery unavailable")
                if change["kind"] == "binding" and (change["roleId"] != submitted_intent["roleId"]
                        or change["principalKind"] != submitted_intent["principalKind"]
                        or change["principalId"] != submitted_intent["principalId"]):
                    raise HTTPException(status_code=503, detail="Security confirmation recovery unavailable")
                if change["kind"] in ("role", "policy"):
                    key = "roleId" if change["kind"] == "role" else "policyId"
                    target_id = change["roleId"] if change["kind"] == "role" else change["policyId"]
                    if not target_id or target_id != target_id.strip():
                        raise HTTPException(status_code=503, detail="Security confirmation recovery unavailable")
                    if submitted_intent["operation"] != "create" and target_id != submitted_intent[key]:
                        raise HTTPException(status_code=503, detail="Security confirmation recovery unavailable")
                    expected_revision = 0 if submitted_intent["operation"] == "create" else cast(int, submitted_intent["revision"]) + (1 if submitted_intent["operation"] == "update" else 0)
                    if change["revision"] != expected_revision:
                        raise HTTPException(status_code=503, detail="Security confirmation recovery unavailable")
                return cast(dict[str, JsonValue], _json_value(receipt))

            self._check_authority(session, context, workspace_id, review.intent)
            if review.valid_until_utc.utcoffset() is None:
                raise HTTPException(status_code=503, detail="Security review validity unavailable")
            if review.valid_until_utc <= datetime.now(timezone.utc):
                raise HTTPException(status_code=409, detail="Security review is stale")
            basis, projection = self._review_snapshot(session, review)
            if not _same_json(review.basis, basis) or not _same_json(review.projection, projection):
                raise HTTPException(status_code=409, detail="Security review is stale")
            try:
                change_result = self._security_manager().applyReviewedChange(session, review=review, change=review.intent)
            except SecurityReviewStale as exc:
                raise HTTPException(status_code=409, detail="Security review is stale") from exc
            change_json = _json_value(change_result)
            audit_id = str(uuid.uuid4())
            evidence = AdministrativeAuditEvidenceServerRecord(
                id=audit_id, actor_id=context.account_id,
                action=f"security.{submitted_intent['kind']}.{submitted_intent['operation']}",
                resource=str(submitted_intent["kind"]),
                scope={"workspaceId": workspace_id, "reviewId": review_id, "securityScope": submitted_intent["scope"]},
                result="success", changed_values={"intent": submitted_intent, "change": change_json},
                reason=None, recorded_at_utc=datetime.now(timezone.utc),
            )
            if self._security_manager().recordAudit(session, evidence=evidence) != audit_id:
                raise RuntimeError("Security audit evidence unavailable")
            outbox = self._persistence.participants["outbox"]
            if not isinstance(outbox, LiveInvalidationOutboxDataAccessManager):
                raise RuntimeError("Invalid invalidation participant")
            cues = outbox.writeRequiredCues(session, (
                InvalidationCueInput(workspace_id, {}, "administration.workspace.changed"),
                InvalidationCueInput(workspace_id, {}, "administration.audit.changed"),
            ))
            if len(cues) != 2:
                raise RuntimeError("Security invalidation unavailable")
            result: dict[str, JsonValue] = {"operationId": operation_id, "reviewId": review_id,
                                           "change": change_json, "auditEventId": audit_id}
            outcome = self._outcomes.storeReceipt(session, request, operation_id, body, "confirmed", result)
            if outcome.state != "confirmed" or not _same_json(outcome.receipt, result):
                raise RuntimeError("Security confirmation outcome unavailable")
            return result

        try:
            result = await run_in_threadpool(self._persistence.runTransaction, confirm)
        except IntegrityError as exc:
            raise HTTPException(status_code=409, detail="Security configuration changed") from exc
        return JSONResponse(result)

    def confirmReviewCreation(
        self, review: ReviewedSecurityChangeServerRecord
    ) -> dict[str, JsonValue]:
        impact, revisions = _review_disclosure(review.projection, review.basis)
        validity = review.valid_until_utc
        if validity.utcoffset() is None:
            raise RuntimeError("Review validity is not timezone-aware")
        return {
            "reviewId": review.id,
            "actorId": review.actor_id,
            "workspaceId": review.workspace_id,
            "intent": review.intent,
            "impact": impact,
            "basisRevisions": revisions,
            "validUntilUtc": validity.astimezone(timezone.utc).isoformat(),
        }

    # 
    def validateRoleChange(
        self,
        review: ReviewedSecurityChangeServerRecord,
        roles: Sequence[WorkspaceRoleCapabilityServerRecord],
        bindings: Sequence[ScopedRoleBindingServerRecord],
        groups: Sequence[SecurityGroupRoleMembershipServerRecord],
        memberships: Sequence[WorkspaceMembershipServerRecord],
        accounts: Sequence[AccountIdentityServerRecord],
    ) -> None:
        workspace_id = review.workspace_id
        role_ids = {role.id for role in roles if role.workspace_id == workspace_id}
        workspace_members = {
            membership.account_id
            for membership in memberships
            if membership.workspace_id == workspace_id
        }
        workspace_groups = {
            group.id: group for group in groups if group.workspace_id == workspace_id
        }
        effective_roles: dict[str, set[str]] = {}

        for binding in bindings:
            if binding.scope.workspace_id != workspace_id:
                continue
            if binding.role_id not in role_ids:
                raise HTTPException(status_code=503, detail="Security role facts unavailable")
            principals: tuple[str, ...]
            if binding.principal_kind == "account":
                principals = (binding.principal_id,)
            elif binding.principal_kind == "security_group":
                group = workspace_groups.get(binding.principal_id)
                if group is None:
                    raise HTTPException(
                        status_code=503, detail="Security group facts unavailable"
                    )
                principals = group.member_account_ids
            else:
                raise HTTPException(status_code=503, detail="Security principal facts unavailable")

            for principal_id in principals:
                if principal_id not in workspace_members:
                    raise HTTPException(
                        status_code=503, detail="Security membership facts unavailable"
                    )
                # The persisted invariant covers every membership, including
                # inactive ones. Activity is separately relevant to preserving
                # an active administrator, not to conflicting bindings.
                effective_roles.setdefault(principal_id, set()).add(binding.role_id)

        if any(len(assigned) > 1 for assigned in effective_roles.values()):
            raise HTTPException(status_code=503, detail="Conflicting effective roles")

        intent = validateSecurityReviewedChange(review.intent)
        prospective_roles = {role.id: role for role in roles if role.workspace_id == workspace_id}
        prospective_bindings = [binding for binding in bindings if binding.scope.workspace_id == workspace_id]
        if intent["kind"] == "role" and intent["operation"] != "create":
            role = prospective_roles.get(intent["roleId"])
            if role is None:
                raise HTTPException(status_code=409, detail="Security role changed")
            if intent["operation"] == "delete":
                if any(binding.role_id == role.id for binding in prospective_bindings):
                    raise HTTPException(status_code=409, detail="A bound role cannot be deleted")
                del prospective_roles[role.id]
            else:
                prospective_roles[role.id] = replace(
                    role, name=intent["name"], business_role_id=intent["businessRoleId"],
                    capability_ids=tuple(intent["capabilityIds"]),
                )
        elif intent["kind"] == "binding":
            scope = intent["scope"]
            binding = ScopedRoleBindingServerRecord(
                role_id=intent["roleId"], principal_kind=intent["principalKind"],
                principal_id=intent["principalId"],
                scope=SecurityResourceScopeServerValue(workspace_id, scope["kind"], scope["resourceId"]),
            )
            if binding.role_id not in prospective_roles:
                raise HTTPException(status_code=409, detail="Security role changed")
            if intent["operation"] == "assign":
                if binding in prospective_bindings:
                    raise HTTPException(status_code=409, detail="Role binding already exists")
                prospective_bindings.append(binding)
            else:
                if binding not in prospective_bindings:
                    raise HTTPException(status_code=409, detail="Role binding changed")
                prospective_bindings.remove(binding)

        effective_after: dict[str, set[str]] = {}
        for binding in prospective_bindings:
            if binding.principal_kind == "account":
                principals = (binding.principal_id,)
            else:
                group = workspace_groups.get(binding.principal_id)
                if group is None:
                    raise HTTPException(status_code=409, detail="Security group changed")
                principals = group.member_account_ids
            for principal_id in principals:
                if principal_id not in workspace_members:
                    raise HTTPException(status_code=409, detail="Security membership changed")
                effective_after.setdefault(principal_id, set()).add(binding.role_id)
        if any(len(assigned) > 1 for assigned in effective_after.values()):
            raise HTTPException(status_code=409, detail="Conflicting effective roles")
        active_accounts = {account.id for account in accounts if account.active}
        active_members = {membership.account_id for membership in memberships
                          if membership.workspace_id == workspace_id and membership.active}
        def has_active_administrator(current_roles: dict[str, WorkspaceRoleCapabilityServerRecord],
                                     current_bindings: Sequence[ScopedRoleBindingServerRecord]) -> bool:
            return any(
                binding.principal_kind == "account" and binding.principal_id in active_accounts
                and binding.principal_id in active_members and binding.scope.kind == "workspace"
                and binding.role_id in current_roles and current_roles[binding.role_id].scope.kind == "workspace"
                and current_roles[binding.role_id].recognized_business_role() == BusinessRoleServerId.WORKSPACE_ADMINISTRATOR
                for binding in current_bindings
            )
        current_roles = {role.id: role for role in roles if role.workspace_id == workspace_id}
        if (has_active_administrator(current_roles, bindings)
                and not has_active_administrator(prospective_roles, prospective_bindings)):
            raise HTTPException(status_code=409, detail="An active workspace administrator is required")

    # 
    async def handleReview(self, request: Request) -> Response:
        if "review_id" in request.path_params:
            return await self.confirmReview(request)
        return await self.createReview(request)


# 
