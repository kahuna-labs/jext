from __future__ import annotations

import base64
import binascii
import json
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Literal, cast

import rfc8785
from sqlalchemy import text
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

from backend.contracts.json_values import JsonValue
from backend.domain.security import (
    AUDIT_WORKSPACE_SCOPE_KEY,
    BusinessRoleServerId,
    AdministrativeAuditEvidenceServerRecord,
    ReviewedSecurityChangeServerRecord,
    ScopedRoleBindingServerRecord,
    ScopedSecurityPolicyServerRecord,
    SecurityGroupRoleMembershipServerRecord,
    SecurityChangeScope,
    SecurityRoleCreate,
    SecurityRoleUpdate,
    SecurityRoleDelete,
    SecurityPolicyCreate,
    SecurityPolicyUpdate,
    SecurityPolicyDelete,
    SecurityReviewedChange,
    SecurityReviewedChangeResult,
    SecurityResourceScopeServerValue,
    WorkspaceRoleCapabilityServerRecord,
    audit_scope_workspace_id,
    policy_denies,
)

__all__ = ["InvalidAuditCursor", "SecurityReviewStale", "validateSecurityReviewedChange", "SecurityConfigurationAndAuditDataAccessManager"]


class InvalidAuditCursor(ValueError):
    """The supplied audit continuation is invalid for this selection."""


class SecurityReviewStale(LookupError):
    """The stored review or its security basis no longer matches."""


def _string(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("Expected a stored string")
    return value


def _optional_string(value: object) -> str | None:
    if value is None:
        return None
    return _string(value)


def _integer(value: object) -> int:
    if type(value) is not int:
        raise ValueError("Expected a stored integer")
    return value


def _json_value(value: object) -> JsonValue:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {_string(key): _json_value(item) for key, item in value.items()}
    raise ValueError("Expected a JSON value")


def _json_object(value: object) -> dict[str, JsonValue]:
    decoded: object = json.loads(_string(value))
    result = _json_value(decoded)
    if not isinstance(result, dict):
        raise ValueError("Expected a stored JSON object")
    return result


def _json_string_tuple(value: object) -> tuple[str, ...]:
    decoded: object = json.loads(_string(value))
    if not isinstance(decoded, list):
        raise ValueError("Expected a stored JSON array")
    return tuple(_string(item) for item in decoded)


def validateSecurityReviewedChange(change: dict[str, JsonValue]) -> SecurityReviewedChange:
    """Validate tagged input without coercing or discarding JSON fields."""
    kind, operation, scope = change.get("kind"), change.get("operation"), change.get("scope")
    if not isinstance(scope, dict) or set(scope) != {"kind", "resourceId"}:
        raise ValueError("Invalid security change scope")
    if scope["kind"] not in ("workspace", "project", "team", "item") or not isinstance(scope["resourceId"], str):
        raise ValueError("Invalid security change scope")
    keys = {"kind", "operation", "scope"}
    if kind == "role" and operation in ("create", "update", "delete"):
        if operation != "create":
            keys |= {"roleId", "revision"}
        if operation != "delete":
            keys |= {"name", "businessRoleId", "capabilityIds"}
            capabilities, name, business_role = change.get("capabilityIds"), change.get("name"), change.get("businessRoleId")
            if (not isinstance(name, str) or not isinstance(capabilities, list)
                    or any(not isinstance(value, str) for value in capabilities)
                    or (business_role is not None and not isinstance(business_role, str))):
                raise ValueError("Invalid role content")
    elif kind == "binding" and operation in ("assign", "remove"):
        keys |= {"roleId", "principalKind", "principalId"}
        if change.get("principalKind") not in ("account", "security_group"):
            raise ValueError("Invalid binding principal")
    elif kind == "policy" and operation in ("create", "update", "delete"):
        if operation != "create":
            keys |= {"policyId", "revision"}
        if operation != "delete":
            keys.add("settings")
            settings = _json_value(change.get("settings"))
            if not isinstance(settings, dict):
                raise ValueError("Invalid policy settings")
    else:
        raise ValueError("Invalid security change tag")
    if set(change) != keys:
        raise ValueError("Invalid security change fields")
    for key in ("roleId", "policyId", "principalId"):
        if key in change and not isinstance(change[key], str):
            raise ValueError("Invalid security change identity")
    if "revision" in change and (type(change["revision"]) is not int or cast(int, change["revision"]) < 0):
        raise ValueError("Invalid security change revision")
    if "revision" in change and cast(int, change["revision"]) > (1 << 53) - 1:
        raise ValueError("Invalid security change revision")
    if (operation == "update" and "revision" in change
            and cast(int, change["revision"]) == (1 << 53) - 1):
        raise ValueError("Security revision cannot be incremented")
    for key in ("roleId", "policyId", "principalId"):
        if key in change:
            value = cast(str, change[key])
            if not value or value != value.strip():
                raise ValueError("Invalid security change identity")
    if kind == "role" and operation != "delete":
        name = cast(str, change["name"])
        validated_capabilities = cast(list[str], change["capabilityIds"])
        if (not name.strip() or not validated_capabilities or len(set(validated_capabilities)) != len(validated_capabilities)
                or any(not value or value != value.strip() for value in validated_capabilities)):
            raise ValueError("Invalid role content")
        business_role = change["businessRoleId"]
        if business_role is not None:
            try:
                BusinessRoleServerId(cast(str, business_role))
            except ValueError as exc:
                raise ValueError("Unknown business responsibility") from exc
    if kind == "policy" and operation != "delete":
        policy_denies(cast(dict[str, JsonValue], change["settings"]), action="", field=None, relationship=None)
    return cast(SecurityReviewedChange, change)


def _encode_object(value: dict[str, JsonValue]) -> str:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _utc_text(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("An offset-aware UTC timestamp is required")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _utc_datetime(value: object) -> datetime:
    result = datetime.fromisoformat(_string(value))
    if result.utcoffset() is None:
        raise ValueError("A stored UTC timestamp must be offset-aware")
    return result.astimezone(timezone.utc)


def _scope(
    workspace_id: str, kind_value: object, resource_id_value: object
) -> SecurityResourceScopeServerValue:
    kind = _string(kind_value)
    if kind not in ("workspace", "project", "team", "item"):
        raise ValueError("Invalid stored security scope kind")
    return SecurityResourceScopeServerValue(
        workspace_id=workspace_id,
        kind=cast(Literal["workspace", "project", "team", "item"], kind),
        resource_id=_string(resource_id_value),
    )


def _principal_kind(value: object) -> Literal["account", "security_group"]:
    kind = _string(value)
    if kind == "account":
        return "account"
    if kind == "security_group":
        return "security_group"
    raise ValueError("Invalid stored role-binding principal kind")


def _role_from_row(row: RowMapping) -> WorkspaceRoleCapabilityServerRecord:
    workspace_id = _string(row["workspace_id"])
    return WorkspaceRoleCapabilityServerRecord(
        id=_string(row["id"]),
        workspace_id=workspace_id,
        name=_string(row["name"]),
        business_role_id=_optional_string(row["business_role"]),
        scope=_scope(workspace_id, row["scope_kind"], row["scope_id"]),
        capability_ids=_json_string_tuple(row["capability_ids"]),
        revision=_integer(row["revision"]),
    )


def _binding_from_row(row: RowMapping) -> ScopedRoleBindingServerRecord:
    return ScopedRoleBindingServerRecord(
        role_id=_string(row["role_id"]),
        principal_kind=_principal_kind(row["principal_kind"]),
        principal_id=_string(row["principal_id"]),
        scope=_scope(_string(row["workspace_id"]), row["scope_kind"], row["scope_id"]),
    )


def _policy_from_row(row: RowMapping) -> ScopedSecurityPolicyServerRecord:
    return ScopedSecurityPolicyServerRecord(
        id=_string(row["id"]),
        scope=_scope(_string(row["workspace_id"]), row["scope_kind"], row["scope_id"]),
        settings=_json_object(row["settings"]),
        revision=_integer(row["revision"]),
    )


def _review_from_row(row: RowMapping) -> ReviewedSecurityChangeServerRecord:
    return ReviewedSecurityChangeServerRecord(
        id=_string(row["id"]),
        actor_id=_string(row["actor_id"]),
        workspace_id=_string(row["workspace_id"]),
        intent=_json_object(row["intent"]),
        basis=_json_object(row["basis"]),
        projection=_json_object(row["projection"]),
        valid_until_utc=_utc_datetime(row["valid_until_utc"]),
    )


def _audit_from_row(row: RowMapping) -> AdministrativeAuditEvidenceServerRecord:
    return AdministrativeAuditEvidenceServerRecord(
        id=_string(row["id"]),
        actor_id=_string(row["actor_id"]),
        action=_string(row["action"]),
        resource=_string(row["resource"]),
        scope=_json_object(row["scope"]),
        result=_string(row["result"]),
        changed_values=_json_object(row["changed_values"]),
        reason=_optional_string(row["reason"]),
        recorded_at_utc=_utc_datetime(row["recorded_at_utc"]),
    )


def _audit_workspace_clause() -> str:
    # Malformed or legacy unscoped rows are not disclosed.
    return (
        f"json_type(scope, '$.{AUDIT_WORKSPACE_SCOPE_KEY}') = 'text' AND "
        f"json_extract(scope, '$.{AUDIT_WORKSPACE_SCOPE_KEY}') = :workspace_id"
    )


def _audit_filter_clauses(filters: dict[str, JsonValue]) -> list[str]:
    columns = {"actorId": "actor_id", "action": "action", "resource": "resource"}
    if any(key not in columns or not isinstance(value, str) for key, value in filters.items()):
        raise ValueError("Invalid audit filter")
    return [f"{columns[key]} = :filter_{key} COLLATE BINARY" for key in columns if key in filters]


def _decode_audit_cursor(
    cursor: str, workspace_id: str, filters: dict[str, JsonValue]
) -> str:
    try:
        encoded = cursor.encode("ascii")
        raw = base64.b64decode(encoded + b"=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
        if base64.urlsafe_b64encode(raw).rstrip(b"=") != encoded:
            raise ValueError("Invalid audit cursor")
        payload = json.loads(raw)
        if (
            not isinstance(payload, dict)
            or set(payload) != {"version", "workspaceId", "filters", "eventId"}
            or type(payload["version"]) is not int
            or payload["version"] != 1
            or payload["workspaceId"] != workspace_id
            or payload["filters"] != filters
            or not isinstance(payload["eventId"], str)
        ):
            raise ValueError("Invalid audit cursor")
        return payload["eventId"]
    except (UnicodeError, binascii.Error, json.JSONDecodeError, TypeError, ValueError) as exc:
        raise InvalidAuditCursor("Invalid audit cursor") from exc


def _encode_audit_cursor(
    event: AdministrativeAuditEvidenceServerRecord,
    workspace_id: str,
    filters: dict[str, JsonValue],
) -> str:
    payload = {
        "version": 1,
        "workspaceId": workspace_id,
        "filters": filters,
        "eventId": event.id,
    }
    raw = json.dumps(payload, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


class SecurityConfigurationAndAuditDataAccessManager:
    """Persist security records using the caller's SQLAlchemy session."""

    def policies(
        self,
        session: Session,
        *,
        workspace_id: str,
        principal_id: str,
        scope: SecurityResourceScopeServerValue,
        scope_applies: Callable[[SecurityResourceScopeServerValue, SecurityResourceScopeServerValue], bool],
    ) -> tuple[
        list[WorkspaceRoleCapabilityServerRecord],
        list[ScopedRoleBindingServerRecord],
        list[SecurityGroupRoleMembershipServerRecord],
        list[ScopedSecurityPolicyServerRecord],
    ]:
        if scope.workspace_id != workspace_id:
            raise ValueError("Security scope does not match the workspace")

        parameters = {"workspace_id": workspace_id, "principal_id": principal_id}
        role_rows = session.execute(
            text(
                """
                SELECT id, workspace_id, name, business_role, scope_kind,
                       scope_id, capability_ids, revision
                FROM roles
                WHERE workspace_id = :workspace_id
                ORDER BY id
                """
            ),
            parameters,
        ).mappings()
        roles = [_role_from_row(row) for row in role_rows]

        binding_rows = session.execute(
            text(
                """
                SELECT b.workspace_id, b.role_id, b.principal_kind,
                       b.principal_id, b.scope_kind, b.scope_id
                FROM role_bindings AS b
                WHERE b.workspace_id = :workspace_id
                  AND (
                    (b.principal_kind = 'account' AND b.principal_id = :principal_id)
                    OR
                    (b.principal_kind = 'security_group' AND EXISTS (
                        SELECT 1 FROM security_group_memberships AS m
                        WHERE m.workspace_id = b.workspace_id
                          AND m.group_id = b.principal_id
                          AND m.account_id = :principal_id
                    ))
                  )
                ORDER BY b.role_id, b.principal_kind, b.principal_id,
                         b.scope_kind, b.scope_id
                """
            ),
            parameters,
        ).mappings()
        bindings = [_binding_from_row(row) for row in binding_rows]

        group_rows = session.execute(
            text(
                """
                SELECT g.id, g.workspace_id, m.account_id
                FROM security_groups AS g
                JOIN security_group_memberships AS m
                  ON m.workspace_id = g.workspace_id AND m.group_id = g.id
                WHERE g.workspace_id = :workspace_id
                  AND EXISTS (
                    SELECT 1 FROM security_group_memberships AS own
                    WHERE own.workspace_id = g.workspace_id
                      AND own.group_id = g.id
                      AND own.account_id = :principal_id
                  )
                ORDER BY g.id, m.account_id
                """
            ),
            parameters,
        ).mappings()
        members_by_group: dict[str, list[str]] = {}
        for row in group_rows:
            group_id = _string(row["id"])
            members_by_group.setdefault(group_id, []).append(
                _string(row["account_id"])
            )
        groups = [
            SecurityGroupRoleMembershipServerRecord(
                id=group_id,
                workspace_id=workspace_id,
                member_account_ids=tuple(members),
            )
            for group_id, members in members_by_group.items()
        ]

        policy_rows = session.execute(
            text(
                """
                SELECT id, workspace_id, scope_kind, scope_id, settings, revision
                FROM security_policies
                WHERE workspace_id = :workspace_id
                ORDER BY id
                """
            ),
            parameters,
        ).mappings()
        policies: list[ScopedSecurityPolicyServerRecord] = []
        for row in policy_rows:
            policy_scope = _scope(
                _string(row["workspace_id"]), row["scope_kind"], row["scope_id"]
            )
            if scope_applies(policy_scope, scope):
                policies.append(_policy_from_row(row))
        return roles, bindings, groups, policies

    def readWorkspaceSecurityFacts(
        self, session: Session, *, workspace_id: str
    ) -> tuple[
        list[WorkspaceRoleCapabilityServerRecord],
        list[ScopedRoleBindingServerRecord],
        list[SecurityGroupRoleMembershipServerRecord],
        list[ScopedSecurityPolicyServerRecord],
    ]:
        """Read the complete security configuration for review in this session.

        Bindings and group memberships have no revision columns. Review bases
        must therefore compare their complete identities and memberships, not
        treat role or policy revisions as revisions of those collections.
        """
        parameters = {"workspace_id": workspace_id}
        roles = [
            _role_from_row(row)
            for row in session.execute(
                text("""SELECT id, workspace_id, name, business_role, scope_kind,
                               scope_id, capability_ids, revision
                        FROM roles WHERE workspace_id = :workspace_id ORDER BY id"""),
                parameters,
            ).mappings()
        ]
        bindings = [
            _binding_from_row(row)
            for row in session.execute(
                text("""SELECT workspace_id, role_id, principal_kind, principal_id,
                               scope_kind, scope_id
                        FROM role_bindings WHERE workspace_id = :workspace_id
                        ORDER BY role_id, principal_kind, principal_id, scope_kind, scope_id"""),
                parameters,
            ).mappings()
        ]
        group_rows = session.execute(
            text("""SELECT g.id, m.account_id FROM security_groups AS g
                    LEFT JOIN security_group_memberships AS m
                      ON m.workspace_id = g.workspace_id AND m.group_id = g.id
                    WHERE g.workspace_id = :workspace_id ORDER BY g.id, m.account_id"""),
            parameters,
        ).mappings()
        members_by_group: dict[str, list[str]] = {}
        for row in group_rows:
            members = members_by_group.setdefault(_string(row["id"]), [])
            if row["account_id"] is not None:
                members.append(_string(row["account_id"]))
        groups = [
            SecurityGroupRoleMembershipServerRecord(
                id=group_id, workspace_id=workspace_id, member_account_ids=tuple(members)
            )
            for group_id, members in members_by_group.items()
        ]
        policies = [
            _policy_from_row(row)
            for row in session.execute(
                text("""SELECT id, workspace_id, scope_kind, scope_id, settings, revision
                        FROM security_policies WHERE workspace_id = :workspace_id ORDER BY id"""),
                parameters,
            ).mappings()
        ]
        return roles, bindings, groups, policies

    def reviewSecurityBasis(
        self, session: Session, *, workspace_id: str,
    ) -> dict[str, JsonValue]:
        """Capture revisioned records and the complete unrevisioned relationships."""
        roles, bindings, groups, policies = self.readWorkspaceSecurityFacts(
            session, workspace_id=workspace_id,
        )

        def scope_value(scope: SecurityResourceScopeServerValue) -> dict[str, JsonValue]:
            return {"kind": scope.kind, "resourceId": scope.resource_id}

        role_basis: list[JsonValue] = [
            {"id": role.id, "revision": role.revision, "scope": scope_value(role.scope)}
            for role in roles
        ]
        policy_basis: list[JsonValue] = [
            {"id": policy.id, "revision": policy.revision, "scope": scope_value(policy.scope)}
            for policy in policies
        ]
        binding_basis: list[JsonValue] = [
            {"roleId": binding.role_id, "principalKind": binding.principal_kind,
             "principalId": binding.principal_id, "scope": scope_value(binding.scope)}
            for binding in bindings
        ]
        group_basis: list[JsonValue] = [
            {"id": group.id, "memberAccountIds": list(group.member_account_ids)}
            for group in groups
        ]
        return {"roles": role_basis, "policies": policy_basis,
                "bindings": binding_basis, "groups": group_basis}

    def createReview(
        self,
        session: Session,
        *,
        review: ReviewedSecurityChangeServerRecord,
    ) -> ReviewedSecurityChangeServerRecord:
        # 
        session.execute(
            text(
                """
                INSERT INTO security_impact_reviews
                    (id, actor_id, workspace_id, intent, basis, projection,
                     valid_until_utc)
                VALUES
                    (:id, :actor_id, :workspace_id, :intent, :basis, :projection,
                     :valid_until_utc)
                """
            ),
            {
                "id": review.id,
                "actor_id": review.actor_id,
                "workspace_id": review.workspace_id,
                "intent": _encode_object(review.intent),
                "basis": _encode_object(review.basis),
                "projection": _encode_object(review.projection),
                "valid_until_utc": _utc_text(review.valid_until_utc),
            },
        )
        return review

    def readReview(
        self,
        session: Session,
        *,
        workspace_id: str,
        review_id: str,
    ) -> ReviewedSecurityChangeServerRecord | None:
        # 
        row = session.execute(
            text(
                """
                SELECT id, actor_id, workspace_id, intent, basis, projection,
                       valid_until_utc
                FROM security_impact_reviews
                WHERE workspace_id = :workspace_id AND id = :review_id
                """
            ),
            {"workspace_id": workspace_id, "review_id": review_id},
        ).mappings().one_or_none()
        if row is None:
            return None
        return _review_from_row(row)

    def readActorReviews(
        self, session: Session, *, workspace_id: str, actor_id: str,
    ) -> tuple[ReviewedSecurityChangeServerRecord, ...]:
        """Return only the actor's workspace reviews for separately authorized inspection."""
        rows = session.execute(text("""
            SELECT id, actor_id, workspace_id, intent, basis, projection, valid_until_utc
            FROM security_impact_reviews
            WHERE workspace_id=:workspace_id AND actor_id=:actor_id ORDER BY id
        """), {"workspace_id": workspace_id, "actor_id": actor_id}).mappings()
        return tuple(_review_from_row(row) for row in rows)

    def applyReviewedChange(
        self,
        session: Session,
        *,
        review: ReviewedSecurityChangeServerRecord,
        change: dict[str, JsonValue],
    ) -> SecurityReviewedChangeResult:
        """Apply a reviewed security change in the caller's transaction.

        The controller owns authorization, prospective administrator invariants,
        audit and invalidation; this method never commits independently.
        """
        intent = validateSecurityReviewedChange(change)
        if rfc8785.dumps(review.intent) != rfc8785.dumps(change):
            raise SecurityReviewStale("Security change differs from the review")

        stored = self.readReview(session, workspace_id=review.workspace_id, review_id=review.id)
        if (
            stored is None or stored.actor_id != review.actor_id or stored.workspace_id != review.workspace_id
            or stored.valid_until_utc != review.valid_until_utc
            or rfc8785.dumps(stored.intent) != rfc8785.dumps(review.intent)
            or rfc8785.dumps(stored.basis) != rfc8785.dumps(review.basis)
            or rfc8785.dumps(stored.projection) != rfc8785.dumps(review.projection)
        ):
            raise SecurityReviewStale("Security review changed or is unavailable")
        if review.valid_until_utc.utcoffset() is None or review.valid_until_utc <= datetime.now(timezone.utc):
            raise SecurityReviewStale("Security review expired")
        basis = review.basis.get("security")
        if not isinstance(basis, dict) or rfc8785.dumps(basis) != rfc8785.dumps(
            self.reviewSecurityBasis(session, workspace_id=review.workspace_id)
        ):
            raise SecurityReviewStale("Security review basis changed or is unavailable")

        raw_scope = intent["scope"]
        target_scope = _scope(review.workspace_id, raw_scope["kind"], raw_scope["resourceId"])
        scope: SecurityChangeScope = {"kind": target_scope.kind, "resourceId": target_scope.resource_id}
        parameters: dict[str, object] = {"workspace_id": review.workspace_id,
                                         "scope_kind": target_scope.kind, "scope_id": target_scope.resource_id}

        def identifier(value: str) -> str:
            if not value or value != value.strip():
                raise ValueError("Invalid security change identity")
            return value

        def revision(value: int, *, increment: bool = False) -> int:
            if type(value) is not int or not 0 <= value <= (1 << 53) - 1:
                raise ValueError("Invalid security change revision")
            if increment and value == (1 << 53) - 1:
                raise ValueError("Security revision cannot be incremented")
            return value

        if intent["kind"] == "role":
            operation = intent["operation"]
            role_id = (str(uuid.uuid4()) if operation == "create" else
                       identifier(cast(SecurityRoleUpdate | SecurityRoleDelete, intent)["roleId"]))
            if operation != "delete":
                role_change = cast(SecurityRoleCreate | SecurityRoleUpdate, intent)
                name, business_role, capabilities = role_change["name"], role_change["businessRoleId"], role_change["capabilityIds"]
                if not name.strip() or not capabilities or len(set(capabilities)) != len(capabilities):
                    raise ValueError("Invalid role content")
                for capability in capabilities:
                    identifier(capability)
                if business_role is not None:
                    try:
                        BusinessRoleServerId(business_role)
                    except ValueError as exc:
                        raise ValueError("Unknown business responsibility") from exc
                parameters.update({"id": role_id, "name": name, "business_role": business_role,
                                   "capability_ids": json.dumps(capabilities, ensure_ascii=False, separators=(",", ":"))})
                if operation == "create":
                    saved_revision = session.execute(text("""
                        INSERT INTO roles (id, workspace_id, name, business_role, scope_kind, scope_id, capability_ids, revision)
                        VALUES (:id, :workspace_id, :name, :business_role, :scope_kind, :scope_id, :capability_ids, 0)
                        RETURNING revision
                    """), parameters).scalar_one()
                else:
                    parameters["revision"] = revision(cast(SecurityRoleUpdate, intent)["revision"], increment=True)
                    saved_revision = session.execute(text("""
                        UPDATE roles SET name=:name, business_role=:business_role,
                            capability_ids=:capability_ids, revision=revision+1
                        WHERE workspace_id=:workspace_id AND id=:id AND scope_kind=:scope_kind
                          AND scope_id=:scope_id AND revision=:revision RETURNING revision
                    """), parameters).scalar_one_or_none()
            else:
                parameters.update({"id": role_id, "revision": revision(cast(SecurityRoleDelete, intent)["revision"])})
                if session.execute(text("""
                    SELECT 1 FROM role_bindings WHERE workspace_id=:workspace_id AND role_id=:id LIMIT 1
                """), parameters).scalar_one_or_none() is not None:
                    raise ValueError("A bound role cannot be deleted")
                saved_revision = session.execute(text("""
                    DELETE FROM roles WHERE workspace_id=:workspace_id AND id=:id
                      AND scope_kind=:scope_kind AND scope_id=:scope_id AND revision=:revision
                    RETURNING revision
                """), parameters).scalar_one_or_none()
            if type(saved_revision) is not int:
                raise SecurityReviewStale("Role revision or scope changed")
            return {"kind": "role", "roleId": role_id, "scope": scope, "revision": saved_revision}

        if intent["kind"] == "binding":
            role_id, principal_id = identifier(intent["roleId"]), identifier(intent["principalId"])
            parameters.update({"role_id": role_id, "principal_kind": intent["principalKind"],
                               "principal_id": principal_id})
            if intent["operation"] == "assign":
                changed = session.execute(text("""
                    INSERT INTO role_bindings (workspace_id, role_id, principal_kind, principal_id, scope_kind, scope_id)
                    VALUES (:workspace_id, :role_id, :principal_kind, :principal_id, :scope_kind, :scope_id)
                    ON CONFLICT (workspace_id, role_id, principal_kind, principal_id, scope_kind, scope_id) DO NOTHING
                    RETURNING role_id
                """), parameters).scalar_one_or_none()
            else:
                changed = session.execute(text("""
                    DELETE FROM role_bindings WHERE workspace_id=:workspace_id AND role_id=:role_id
                      AND principal_kind=:principal_kind AND principal_id=:principal_id
                      AND scope_kind=:scope_kind AND scope_id=:scope_id RETURNING role_id
                """), parameters).scalar_one_or_none()
            if changed != role_id:
                raise SecurityReviewStale("Role binding changed")
            return {"kind": "binding", "roleId": role_id, "principalKind": intent["principalKind"],
                    "principalId": principal_id, "scope": scope}

        operation = intent["operation"]
        policy_id = (str(uuid.uuid4()) if operation == "create" else
                     identifier(cast(SecurityPolicyUpdate | SecurityPolicyDelete, intent)["policyId"]))
        parameters["id"] = policy_id
        if operation != "delete":
            settings = cast(SecurityPolicyCreate | SecurityPolicyUpdate, intent)["settings"]
            policy_denies(settings, action="", field=None, relationship=None)
            parameters["settings"] = _encode_object(settings)
            if operation == "create":
                saved_revision = session.execute(text("""
                    INSERT INTO security_policies (id, workspace_id, scope_kind, scope_id, settings, revision)
                    VALUES (:id, :workspace_id, :scope_kind, :scope_id, :settings, 0) RETURNING revision
                """), parameters).scalar_one()
            else:
                parameters["revision"] = revision(cast(SecurityPolicyUpdate, intent)["revision"], increment=True)
                saved_revision = session.execute(text("""
                    UPDATE security_policies SET settings=:settings, revision=revision+1
                    WHERE workspace_id=:workspace_id AND id=:id AND scope_kind=:scope_kind
                      AND scope_id=:scope_id AND revision=:revision RETURNING revision
                """), parameters).scalar_one_or_none()
        else:
            parameters["revision"] = revision(cast(SecurityPolicyDelete, intent)["revision"])
            saved_revision = session.execute(text("""
                DELETE FROM security_policies WHERE workspace_id=:workspace_id AND id=:id
                  AND scope_kind=:scope_kind AND scope_id=:scope_id AND revision=:revision RETURNING revision
            """), parameters).scalar_one_or_none()
        if type(saved_revision) is not int:
            raise SecurityReviewStale("Policy revision or scope changed")
        return {"kind": "policy", "policyId": policy_id, "scope": scope, "revision": saved_revision}

    def recordAudit(
        self,
        session: Session,
        *,
        evidence: AdministrativeAuditEvidenceServerRecord,
    ) -> str:
        # 
        # The supplied canonical evidence is validated and excludes credentials.
        # The contained dict remains mutable despite the frozen record.
        audit_scope_workspace_id(evidence.scope)
        session.execute(
            text(
                """
                INSERT INTO security_audit_events
                    (id, actor_id, action, resource, scope, result,
                     changed_values, reason, recorded_at_utc)
                VALUES
                    (:id, :actor_id, :action, :resource, :scope, :result,
                     :changed_values, :reason, :recorded_at_utc)
                """
            ),
            {
                "id": evidence.id,
                "actor_id": evidence.actor_id,
                "action": evidence.action,
                "resource": evidence.resource,
                "scope": _encode_object(evidence.scope),
                "result": evidence.result,
                "changed_values": _encode_object(evidence.changed_values),
                "reason": evidence.reason,
                "recorded_at_utc": _utc_text(evidence.recorded_at_utc),
            },
        )
        return evidence.id

    def recordDeactivation(
        self,
        session: Session,
        *,
        evidence: AdministrativeAuditEvidenceServerRecord,
    ) -> str:
        workspace_id = audit_scope_workspace_id(evidence.scope)
        account_id = evidence.scope.get("accountId")
        revision = evidence.changed_values.get("revision")
        if (
            evidence.action != "account_deactivate"
            or evidence.resource != "account"
            or evidence.result != "success"
            or evidence.reason is not None
            or not isinstance(evidence.id, str)
            or not evidence.id
            or evidence.id != evidence.id.strip()
            or not isinstance(evidence.actor_id, str)
            or not evidence.actor_id
            or evidence.actor_id != evidence.actor_id.strip()
            or set(evidence.scope) != {"workspaceId", "accountId"}
            or not isinstance(account_id, str)
            or not account_id
            or account_id != account_id.strip()
            or set(evidence.changed_values) != {"active", "revision"}
            or evidence.changed_values.get("active") is not False
            or type(revision) is not int
            or revision < 1
            or not workspace_id
        ):
            raise ValueError("Invalid deactivation audit evidence")
        return self.recordAudit(session, evidence=evidence)

    def readAuditPage(
        self,
        session: Session,
        *,
        workspace_id: str,
        filters: dict[str, JsonValue],
        cursor: str | None,
        limit: int = 50,
    ) -> tuple[list[AdministrativeAuditEvidenceServerRecord], str | None]:
        return self.readFilteredAudit(
            session,
            workspace_id=workspace_id,
            filters=filters,
            cursor=cursor,
            limit=limit,
        )

    def readFilteredAudit(
        self,
        session: Session,
        *,
        workspace_id: str,
        filters: dict[str, JsonValue],
        cursor: str | None = None,
        limit: int | None = None,
    ) -> tuple[list[AdministrativeAuditEvidenceServerRecord], str | None]:
        if limit is not None and limit <= 0:
            raise ValueError("Audit page limit must be positive")

        filter_clauses = _audit_filter_clauses(filters)
        parameters: dict[str, object] = {"workspace_id": workspace_id}
        parameters.update({f"filter_{key}": value for key, value in filters.items()})
        clauses = [_audit_workspace_clause(), *filter_clauses]
        if cursor is not None:
            cursor_id = _decode_audit_cursor(cursor, workspace_id, filters)
            parameters["cursor_id"] = cursor_id
            cursor_time = session.execute(
                text(
                    "SELECT recorded_at_utc FROM security_audit_events WHERE "
                    + " AND ".join(clauses)
                    + " AND id = :cursor_id"
                ),
                parameters,
            ).scalar_one_or_none()
            if cursor_time is None:
                raise InvalidAuditCursor("Invalid audit cursor")
            clauses.append(
                "(recorded_at_utc < :cursor_time OR "
                "(recorded_at_utc = :cursor_time AND id < :cursor_id))"
            )
            parameters["cursor_time"] = _string(cursor_time)

        statement = (
            "SELECT id, actor_id, action, resource, scope, result, "
            "changed_values, reason, recorded_at_utc "
            "FROM security_audit_events WHERE "
            + " AND ".join(clauses)
            + " ORDER BY recorded_at_utc DESC, id DESC"
        )
        if limit is not None:
            statement += " LIMIT :fetch_limit"
            parameters["fetch_limit"] = limit + 1

        rows = session.execute(text(statement), parameters).mappings().all()
        if limit is not None and len(rows) > limit:
            events = [_audit_from_row(row) for row in rows[:limit]]
            continuation = _encode_audit_cursor(events[-1], workspace_id, filters)
            return events, continuation
        return [_audit_from_row(row) for row in rows], None


# 
