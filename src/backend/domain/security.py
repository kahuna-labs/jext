from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import Literal, TypeAlias

from typing_extensions import TypedDict

from backend.contracts.json_values import JsonValue
from backend.domain.categories import AccessDecisionServerCategory


# Audit scopes carry the workspace alongside any affected resource IDs.
AUDIT_WORKSPACE_SCOPE_KEY = "workspaceId"


def audit_scope_workspace_id(scope: dict[str, JsonValue]) -> str:
    workspace_id = scope.get(AUDIT_WORKSPACE_SCOPE_KEY)
    if (
        not isinstance(workspace_id, str)
        or not workspace_id
        or workspace_id != workspace_id.strip()
    ):
        raise ValueError("Audit scope requires a canonical workspaceId")
    return workspace_id


class BusinessRoleServerId(str, Enum):
    """Stable responsibility IDs; neither a label nor an ID grants access."""

    WORKSPACE_ADMINISTRATOR = "workspace_administrator"
    PROJECT_ADMINISTRATOR = "project_administrator"
    PRODUCT_OWNER = "product_owner"
    DELIVERY_MANAGER = "delivery_manager"
    CONTRIBUTOR = "contributor"
    TEAM_LEAD = "team_lead"
    VIEWER = "viewer"


class SecurityChangeScope(TypedDict):
    kind: Literal["workspace", "project", "team", "item"]
    resourceId: str


class _ScopedSecurityChange(TypedDict):
    scope: SecurityChangeScope


class SecurityRoleCreate(_ScopedSecurityChange):
    kind: Literal["role"]
    operation: Literal["create"]
    name: str
    businessRoleId: str | None
    capabilityIds: list[str]


class SecurityRoleUpdate(_ScopedSecurityChange):
    kind: Literal["role"]
    operation: Literal["update"]
    roleId: str
    revision: int
    name: str
    businessRoleId: str | None
    capabilityIds: list[str]


class SecurityRoleDelete(_ScopedSecurityChange):
    kind: Literal["role"]
    operation: Literal["delete"]
    roleId: str
    revision: int


class SecurityBindingChange(_ScopedSecurityChange):
    kind: Literal["binding"]
    operation: Literal["assign", "remove"]
    roleId: str
    principalKind: Literal["account", "security_group"]
    principalId: str


class SecurityPolicyCreate(_ScopedSecurityChange):
    kind: Literal["policy"]
    operation: Literal["create"]
    settings: dict[str, JsonValue]


class SecurityPolicyUpdate(_ScopedSecurityChange):
    kind: Literal["policy"]
    operation: Literal["update"]
    policyId: str
    revision: int
    settings: dict[str, JsonValue]


class SecurityPolicyDelete(_ScopedSecurityChange):
    kind: Literal["policy"]
    operation: Literal["delete"]
    policyId: str
    revision: int


SecurityReviewedChange: TypeAlias = (
    SecurityRoleCreate | SecurityRoleUpdate | SecurityRoleDelete | SecurityBindingChange
    | SecurityPolicyCreate | SecurityPolicyUpdate | SecurityPolicyDelete
)


class SecurityRoleChangeResult(TypedDict):
    kind: Literal["role"]
    roleId: str
    scope: SecurityChangeScope
    revision: int


class SecurityBindingChangeResult(TypedDict):
    kind: Literal["binding"]
    roleId: str
    principalKind: Literal["account", "security_group"]
    principalId: str
    scope: SecurityChangeScope


class SecurityPolicyChangeResult(TypedDict):
    kind: Literal["policy"]
    policyId: str
    scope: SecurityChangeScope
    revision: int


SecurityReviewedChangeResult: TypeAlias = (
    SecurityRoleChangeResult | SecurityBindingChangeResult | SecurityPolicyChangeResult
)


@dataclass(frozen=True)
class AuthorizationActionRule:
    """A named capability and the scope and responsibility it can authorize."""

    resource_kinds: frozenset[str]
    scope_kinds: frozenset[str]
    responsibility: Literal["member", "administrator", "team", "delivery", "planning", "execution", "task_response", "discussion", "product", "product_project", "security"]
    fields: frozenset[str] = frozenset()
    relationships: frozenset[str] = frozenset()


_AUDIT_FIELDS = frozenset({"id", "actorId", "action", "resource", "scope", "result", "changedValues", "reason", "recordedAtUtc"})
_WORK_FIELDS = frozenset({"id", "revision", "parentId", "name", "goal", "summary", "workKey", "title", "description", "notes", "businessValue", "narrative", "acceptanceCriteria", "completionCriteria", "personaId", "defaultProjectId", "productComplete", "horizon", "rank", "provisionalStoryPoints", "derivedTaskPoints", "epic", "proposal", "ownerId", "workflowStatus", "completionPercentage", "completed", "blocked", "reassignmentPending", "reassignmentOriginalOwnerId", "taskPoints"})
PRODUCT_CONTENT_FIELDS: dict[str, frozenset[str]] = {
    "initiative": frozenset({"title", "description", "notes"}),
    "epic": frozenset({"workKey", "title", "description", "businessValue", "defaultProjectId", "horizon"}),
    "story": frozenset({"workKey", "title", "narrative", "description", "acceptanceCriteria", "defaultProjectId", "personaId", "productComplete", "provisionalStoryPoints", "horizon"}),
    "task": frozenset({"workKey", "title", "description", "completionCriteria"}),
}
_PRODUCT_RESOURCES = frozenset({"product", "initiative", "epic", "story", "task", "persona"})
_PRODUCT_SCOPES = frozenset({"workspace", "item"})

# Capability IDs are stable action IDs, not role names or display labels.
AUTHORIZATION_ACTION_RULES: dict[str, AuthorizationActionRule] = {
    "timeline_calendar_read": AuthorizationActionRule(frozenset({"workspace"}), frozenset({"workspace"}), "member"),
    "workspace_discover": AuthorizationActionRule(frozenset({"workspace"}), frozenset({"workspace"}), "member"),
    "administration_choices_read": AuthorizationActionRule(frozenset({"workspace"}), frozenset({"workspace"}), "administrator"),
    "live_subscribe": AuthorizationActionRule(frozenset({"workspace"}), frozenset({"workspace"}), "member"),
    "personal_arrangement_read": AuthorizationActionRule(frozenset({"account", "personal_arrangement"}), frozenset({"workspace"}), "member"),
    "personal_arrangement_update": AuthorizationActionRule(frozenset({"account", "personal_arrangement"}), frozenset({"workspace"}), "member"),
    "audit_read": AuthorizationActionRule(frozenset({"audit"}), frozenset({"workspace"}), "member", _AUDIT_FIELDS),
    "audit_export": AuthorizationActionRule(frozenset({"audit"}), frozenset({"workspace"}), "member", _AUDIT_FIELDS),
    "workspace_account_read": AuthorizationActionRule(frozenset({"account"}), frozenset({"workspace"}), "member", frozenset({"id", "name", "revision"})),
    "administration_product_read": AuthorizationActionRule(frozenset({"product"}), frozenset({"workspace"}), "administrator", frozenset({"id", "name", "revision", "goal", "summary", "archived"}), frozenset({"owner"})),
    "product_owner_candidate_read": AuthorizationActionRule(frozenset({"product"}), frozenset({"workspace"}), "administrator"),
    "administration_project_read": AuthorizationActionRule(frozenset({"project"}), frozenset({"project"}), "administrator", frozenset({"id", "name", "revision", "projectKey", "productId"}), frozenset({"team"})),
    "session_inspect": AuthorizationActionRule(frozenset({"account", "account_session"}), frozenset({"workspace"}), "administrator"),
    "session_revoke": AuthorizationActionRule(frozenset({"account_session"}), frozenset({"workspace"}), "administrator"),
    "account_invite": AuthorizationActionRule(frozenset({"workspace"}), frozenset({"workspace"}), "administrator"),
    "account_deactivate": AuthorizationActionRule(frozenset({"account"}), frozenset({"workspace"}), "administrator"),
    "product_create": AuthorizationActionRule(frozenset({"workspace"}), frozenset({"workspace"}), "administrator", frozenset({"name", "goal", "summary"})),
    "product_edit": AuthorizationActionRule(frozenset({"product"}), frozenset({"workspace"}), "administrator", frozenset({"name", "goal", "summary"})),
    "product_archive": AuthorizationActionRule(frozenset({"product"}), frozenset({"workspace"}), "administrator"),
    "product_owner_add": AuthorizationActionRule(frozenset({"product"}), frozenset({"workspace"}), "administrator", relationships=frozenset({"owner"})),
    "product_owner_remove": AuthorizationActionRule(frozenset({"product"}), frozenset({"workspace"}), "administrator", relationships=frozenset({"owner"})),
    "project_create": AuthorizationActionRule(frozenset({"workspace"}), frozenset({"workspace"}), "administrator", frozenset({"name", "projectKey", "productId"}), frozenset({"team"})),
    "project_edit": AuthorizationActionRule(frozenset({"project"}), frozenset({"workspace", "project"}), "administrator", frozenset({"name", "projectKey", "productId"})),
    "project_team_replace": AuthorizationActionRule(frozenset({"project"}), frozenset({"workspace", "project"}), "administrator", relationships=frozenset({"team"})),
    "team_create": AuthorizationActionRule(frozenset({"workspace"}), frozenset({"workspace"}), "administrator", frozenset({"name"})),
    "team_edit": AuthorizationActionRule(frozenset({"team"}), frozenset({"workspace", "team"}), "administrator", frozenset({"name"})),
    "team_member_add": AuthorizationActionRule(frozenset({"team"}), frozenset({"workspace", "team"}), "administrator", relationships=frozenset({"member"})),
    "team_member_remove": AuthorizationActionRule(frozenset({"team"}), frozenset({"workspace", "team"}), "administrator", relationships=frozenset({"member"})),
    "project_read": AuthorizationActionRule(frozenset({"project"}), frozenset({"project"}), "delivery", frozenset({"id", "name", "projectKey", "productId", "revision"}), frozenset({"team"})),
    "team_read": AuthorizationActionRule(frozenset({"team"}), frozenset({"team"}), "team", frozenset({"id", "name", "revision", "memberAccountIds"}), frozenset({"members"})),
    "capacity_read": AuthorizationActionRule(frozenset({"team", "sprint"}), frozenset({"team", "project"}), "delivery", frozenset({"scheduledHours", "percentage", "members", "allocations"})),
    "capacity_share_read": AuthorizationActionRule(frozenset({"team"}), frozenset({"team"}), "team", frozenset({"startDate", "endDate", "projectId", "percentage", "validFrom", "validTo", "revision"})),
    "capacity_share_update": AuthorizationActionRule(frozenset({"team"}), frozenset({"team"}), "administrator", frozenset({"percentage", "validFrom", "validTo"})),
    "capacity_allocation_read": AuthorizationActionRule(frozenset({"team"}), frozenset({"team"}), "team", frozenset({"startDate", "endDate"})),
    "capacity_allocation_detail_read": AuthorizationActionRule(frozenset({"allocation"}), frozenset({"team"}), "team", frozenset({"id", "accountId", "projectId", "startDate", "endDate", "weeklyRateUnit", "weeklyRateValue", "workType", "workId", "revision"})),
    "capacity_allocation_choices_read": AuthorizationActionRule(frozenset({"team"}), frozenset({"team"}), "team"),
    "capacity_allocation_create": AuthorizationActionRule(frozenset({"team"}), frozenset({"team"}), "administrator", frozenset({"accountId", "projectId", "startDate", "endDate", "weeklyRateUnit", "weeklyRateValue", "workType", "workId"})),
    "capacity_allocation_update": AuthorizationActionRule(frozenset({"allocation"}), frozenset({"team"}), "administrator", frozenset({"projectId", "startDate", "endDate", "weeklyRateUnit", "weeklyRateValue", "workType", "workId"})),
    "capacity_allocation_delete": AuthorizationActionRule(frozenset({"allocation"}), frozenset({"team"}), "administrator"),
    "capacity_availability_read": AuthorizationActionRule(frozenset({"account"}), frozenset({"workspace"}), "member", frozenset({"startDate", "endDate", "defaultWeeklyHours", "scheduledHours"})),
    "capacity_availability_period_read": AuthorizationActionRule(frozenset({"availability_period"}), frozenset({"workspace"}), "member", frozenset({"periodId", "startDate", "endDate", "availabilityPercentage", "revision"})),
    "capacity_availability_create": AuthorizationActionRule(frozenset({"account"}), frozenset({"workspace"}), "administrator", frozenset({"startDate", "endDate", "availabilityPercentage"})),
    "capacity_availability_update": AuthorizationActionRule(frozenset({"availability_period"}), frozenset({"workspace"}), "administrator", frozenset({"startDate", "endDate", "availabilityPercentage"})),
    "capacity_availability_delete": AuthorizationActionRule(frozenset({"availability_period"}), frozenset({"workspace"}), "administrator"),
    "capacity_working_week_read": AuthorizationActionRule(frozenset({"workspace"}), frozenset({"workspace"}), "member", frozenset({"standardWeekHours", "revision"})),
    "capacity_working_week_update": AuthorizationActionRule(frozenset({"workspace"}), frozenset({"workspace"}), "administrator", frozenset({"standardWeekHours"})),
    "sprint_read": AuthorizationActionRule(frozenset({"sprint"}), frozenset({"project"}), "delivery", frozenset({"id", "name", "goal", "startDate", "endDate", "state", "revision", "storyPointCapacity"}), frozenset({"project"})),
    "sprint_history_read": AuthorizationActionRule(frozenset({"sprint"}), frozenset({"project"}), "delivery", frozenset({"baselineId", "capturedAtUtc", "taskCount", "points", "lifecycleEvents", "scopeEvents", "executionEvents"})),
    "delivery_work_read": AuthorizationActionRule(frozenset({"story", "task"}), frozenset({"project"}), "delivery", _WORK_FIELDS, frozenset({"sprint"})),
    "proposal_work_read": AuthorizationActionRule(frozenset({"story", "task"}), frozenset({"project"}), "delivery", _WORK_FIELDS),
    "proposal_inspection_read": AuthorizationActionRule(frozenset({"story"}), frozenset({"project"}), "delivery", _WORK_FIELDS, frozenset({"sprint"})),
    "proposed_work_read": AuthorizationActionRule(frozenset({"project"}), frozenset({"project"}), "delivery"),
    "proposal_estimate_read": AuthorizationActionRule(frozenset({"story"}), frozenset({"project"}), "delivery", frozenset({"provisionalStoryPoints"})),
    "proposal_eligibility_read": AuthorizationActionRule(frozenset({"story"}), frozenset({"project"}), "delivery"),
    "activity_product_read": AuthorizationActionRule(frozenset({"initiative", "epic", "story", "task"}), _PRODUCT_SCOPES, "product", _WORK_FIELDS),
    "activity_delivery_read": AuthorizationActionRule(frozenset({"story", "task"}), frozenset({"project"}), "delivery", _WORK_FIELDS | frozenset({"recordedAtUtc", "action"})),
    "attachment_product_read": AuthorizationActionRule(frozenset({"initiative", "epic", "story", "task"}), _PRODUCT_SCOPES, "product"),
    "attachment_delivery_read": AuthorizationActionRule(frozenset({"story", "task"}), frozenset({"project"}), "delivery"),
    "task_recipients_read": AuthorizationActionRule(frozenset({"task"}), frozenset({"project"}), "delivery"),
    "task_recipient_account_read": AuthorizationActionRule(frozenset({"account"}), frozenset({"project"}), "delivery", frozenset({"id", "name", "revision"})),
    "task_receive_handoff": AuthorizationActionRule(frozenset({"task"}), frozenset({"project"}), "delivery"),
    "task_receive_managed_owner": AuthorizationActionRule(frozenset({"task"}), frozenset({"project"}), "delivery"),
    "task_route_to_manager": AuthorizationActionRule(frozenset({"task"}), frozenset({"project"}), "execution"),
    "task_receive_manager_route": AuthorizationActionRule(frozenset({"task"}), frozenset({"project"}), "delivery"),
    "sprint_plan": AuthorizationActionRule(frozenset({"project"}), frozenset({"project"}), "planning"),
    "sprint_create": AuthorizationActionRule(frozenset({"project", "sprint"}), frozenset({"project"}), "planning", frozenset({"name", "goal", "startDate", "endDate"})),
    "sprint_start": AuthorizationActionRule(frozenset({"sprint"}), frozenset({"project"}), "planning"),
    "sprint_complete": AuthorizationActionRule(frozenset({"sprint"}), frozenset({"project"}), "planning"),
    "sprint_capacity": AuthorizationActionRule(frozenset({"sprint"}), frozenset({"project"}), "planning", frozenset({"storyPointCapacity"})),
    "sprint_recovery": AuthorizationActionRule(frozenset({"project", "sprint"}), frozenset({"project"}), "planning"),
    "membership_recovery": AuthorizationActionRule(frozenset({"story"}), frozenset({"project"}), "planning"),
    "proposal_recovery": AuthorizationActionRule(frozenset({"epic", "story"}), _PRODUCT_SCOPES, "product"),
    "proposal_managed_recovery": AuthorizationActionRule(frozenset({"epic", "story"}), frozenset({"project"}), "planning"),
    "proposal_plan_source": AuthorizationActionRule(frozenset({"epic", "story"}), frozenset({"project"}), "planning"),
    "planning_work_read": AuthorizationActionRule(frozenset({"product", "initiative", "epic", "story", "task"}), frozenset({"project"}), "planning", _WORK_FIELDS | frozenset({"membershipRevisions"})),
    "proposal_project_read": AuthorizationActionRule(frozenset({"project"}), frozenset({"project"}), "product_project", frozenset({"id", "name", "revision"})),
    "proposal_sprint_read": AuthorizationActionRule(frozenset({"sprint"}), frozenset({"project"}), "product_project", frozenset({"id", "name", "revision", "state"}), frozenset({"project"})),
    "security_recovery": AuthorizationActionRule(frozenset({"security_review"}), frozenset({"workspace", "project", "team", "item"}), "security"),
    "security_role_manage": AuthorizationActionRule(frozenset({"security_configuration"}), frozenset({"workspace", "project", "team", "item"}), "security"),
    "security_binding_manage": AuthorizationActionRule(frozenset({"security_configuration"}), frozenset({"workspace", "project", "team", "item"}), "security"),
    "security_policy_manage": AuthorizationActionRule(frozenset({"security_configuration"}), frozenset({"workspace", "project", "team", "item"}), "security"),
    "security_candidates": AuthorizationActionRule(frozenset({"security_configuration"}), frozenset({"workspace", "project", "team", "item"}), "security"),
    "security_catalog_read": AuthorizationActionRule(frozenset({"security_configuration"}), frozenset({"workspace", "project", "team", "item"}), "security", frozenset({"roles", "bindings", "groups", "policies", "policySettings", "capabilities"})),
    "security_inspect": AuthorizationActionRule(frozenset({"security_configuration"}), frozenset({"workspace", "project", "team", "item"}), "security"),
    "security_simulate": AuthorizationActionRule(frozenset({"security_configuration"}), frozenset({"workspace", "project", "team", "item"}), "security"),
    "task_estimate": AuthorizationActionRule(frozenset({"task"}), frozenset({"project"}), "planning", frozenset({"taskPoints"})),
    "delivery_task_create": AuthorizationActionRule(frozenset({"story"}), frozenset({"project"}), "planning", frozenset({"workKey", "title", "description", "completionCriteria"})),
    "delivery_task_content": AuthorizationActionRule(frozenset({"task"}), frozenset({"project"}), "planning", frozenset({"title", "description", "completionCriteria"})),
    "story_admit": AuthorizationActionRule(frozenset({"story"}), frozenset({"project"}), "planning"),
    "story_remove": AuthorizationActionRule(frozenset({"story"}), frozenset({"project"}), "planning"),
    "discussion_read": AuthorizationActionRule(frozenset({"epic", "task"}), frozenset({"workspace", "item", "project"}), "discussion", frozenset({"id", "authorId", "recordedAtUtc", "flag", "body"})),
    "comment_create": AuthorizationActionRule(frozenset({"epic", "task"}), frozenset({"workspace", "item", "project"}), "discussion", frozenset({"body", "flag"})),
    "task_execution": AuthorizationActionRule(frozenset({"task"}), frozenset({"project"}), "execution", frozenset({"workflowStatus", "completionPercentage"})),
    "task_execution_recovery": AuthorizationActionRule(frozenset({"task"}), frozenset({"project"}), "execution"),
    "set_blocker": AuthorizationActionRule(frozenset({"task"}), frozenset({"project"}), "execution"),
    "resolve_blocker": AuthorizationActionRule(frozenset({"task"}), frozenset({"project"}), "execution"),
    "handoff": AuthorizationActionRule(frozenset({"task"}), frozenset({"project"}), "execution"),
    "managed_owner": AuthorizationActionRule(frozenset({"task"}), frozenset({"project"}), "execution"),
    "accept_handoff": AuthorizationActionRule(frozenset({"task"}), frozenset({"project"}), "task_response"),
    "refuse_handoff": AuthorizationActionRule(frozenset({"task"}), frozenset({"project"}), "task_response"),
    "report_read": AuthorizationActionRule(frozenset({"project"}), frozenset({"project"}), "delivery"),
    "report_export": AuthorizationActionRule(frozenset({"project"}), frozenset({"project"}), "delivery"),
    "product_read": AuthorizationActionRule(_PRODUCT_RESOURCES, _PRODUCT_SCOPES, "product", _WORK_FIELDS, frozenset({"product", "parent"})),
    "product_content_create": AuthorizationActionRule(frozenset({"product", "initiative", "epic", "story"}), _PRODUCT_SCOPES, "product", _WORK_FIELDS),
    "product_content_update": AuthorizationActionRule(frozenset(PRODUCT_CONTENT_FIELDS), _PRODUCT_SCOPES, "product", _WORK_FIELDS),
    "product_move_source": AuthorizationActionRule(frozenset({"epic", "story"}), _PRODUCT_SCOPES, "product", frozenset({"rank", "horizon", "initiativeId", "epicId", "defaultProjectId"})),
    "product_move_destination": AuthorizationActionRule(frozenset({"initiative", "epic"}), _PRODUCT_SCOPES, "product"),
    "initiative_rank": AuthorizationActionRule(frozenset({"initiative"}), _PRODUCT_SCOPES, "product", frozenset({"rank"})),
    "product_split": AuthorizationActionRule(frozenset({"story", "task"}), _PRODUCT_SCOPES, "product"),
    "product_delete": AuthorizationActionRule(frozenset(PRODUCT_CONTENT_FIELDS), _PRODUCT_SCOPES, "product"),
    "product_handoff": AuthorizationActionRule(frozenset({"epic", "story", "task"}), _PRODUCT_SCOPES, "product"),
    "persona_read": AuthorizationActionRule(frozenset({"product", "persona"}), frozenset({"workspace"}), "product", frozenset({"id", "name", "revision", "description", "attributes"}), frozenset({"product"})),
    "persona_manage": AuthorizationActionRule(frozenset({"product", "persona"}), frozenset({"workspace"}), "product", frozenset({"name", "description", "attributes"})),
}


def policy_denies(
    settings: dict[str, JsonValue], *, action: str,
    field: str | None, relationship: str | None,
) -> bool:
    """Validate and apply action, field and relationship denial entries."""
    if set(settings) - {"deniedCapabilities", "deniedFields", "deniedRelationships"}:
        raise ValueError("Unknown security policy setting")
    capabilities = settings.get("deniedCapabilities", [])
    if not isinstance(capabilities, list) or any(
        not isinstance(value, str) or not value or value != value.strip() for value in capabilities
    ):
        raise ValueError("Invalid capability denials")

    def entries(key: str, value_key: str) -> list[tuple[str, str]]:
        value = settings.get(key, [])
        if not isinstance(value, list):
            raise ValueError("Invalid security policy denials")
        result: list[tuple[str, str]] = []
        for entry in value:
            if not isinstance(entry, dict) or set(entry) != {"action", value_key}:
                raise ValueError("Invalid security policy denial")
            entry_action, target = entry["action"], entry[value_key]
            if any(not isinstance(v, str) or not v or v != v.strip() for v in (entry_action, target)):
                raise ValueError("Invalid security policy denial")
            assert isinstance(entry_action, str) and isinstance(target, str)
            result.append((entry_action, target))
        return result

    fields = entries("deniedFields", "field")
    relationships = entries("deniedRelationships", "relationship")
    return (action in capabilities or (field is not None and (action, field) in fields)
            or (relationship is not None and (action, relationship) in relationships))


@dataclass(frozen=True)
class ScopedAccessDecisionServerValue:
    principal_id: str
    # None identifies an own-account decision outside a workspace.
    workspace_id: str | None
    resource_kind: str
    resource_id: str
    action: str
    decision: AccessDecisionServerCategory
    field: str | None
    relationship: str | None
    restrictions: tuple[str, ...]


@dataclass(frozen=True)
class SecurityResourceScopeServerValue:
    workspace_id: str
    kind: Literal["workspace", "project", "team", "item"]
    resource_id: str

    def __post_init__(self) -> None:
        if (
            not isinstance(self.workspace_id, str)
            or not self.workspace_id
            or self.workspace_id != self.workspace_id.strip()
            or not isinstance(self.resource_id, str)
            or not self.resource_id
            or self.resource_id != self.resource_id.strip()
            or self.kind not in ("workspace", "project", "team", "item")
            or (self.kind == "workspace" and self.resource_id != self.workspace_id)
        ):
            raise ValueError("Invalid security resource scope")


@dataclass(frozen=True)
class WorkspaceRoleCapabilityServerRecord:
    id: str
    workspace_id: str
    name: str
    business_role_id: str | None
    scope: SecurityResourceScopeServerValue
    capability_ids: tuple[str, ...]
    revision: int
    # A display name does not establish a recognized business responsibility.

    def recognized_business_role(self) -> BusinessRoleServerId | None:
        if self.business_role_id is None:
            return None
        try:
            return BusinessRoleServerId(self.business_role_id)
        except ValueError:
            return None


@dataclass(frozen=True)
class ScopedRoleBindingServerRecord:
    role_id: str
    principal_kind: Literal["account", "security_group"]
    principal_id: str
    scope: SecurityResourceScopeServerValue
    # Direct and group bindings must resolve to at most one effective
    # workspace role; repeated bindings of that same role are permitted.


@dataclass(frozen=True)
class SecurityGroupRoleMembershipServerRecord:
    id: str
    workspace_id: str
    member_account_ids: tuple[str, ...]
    # This group is not a delivery Team.


@dataclass(frozen=True)
class ScopedSecurityPolicyServerRecord:
    id: str
    scope: SecurityResourceScopeServerValue
    settings: dict[str, JsonValue]
    revision: int
    # Applicable capability, field and relationship denials constrain grants.


@dataclass(frozen=True)
class ReviewedSecurityChangeServerRecord:
    id: str
    actor_id: str
    workspace_id: str
    intent: dict[str, JsonValue]
    basis: dict[str, JsonValue]
    projection: dict[str, JsonValue]
    valid_until_utc: datetime
    # A review is not a grant; confirmation rechecks its authority and basis.


@dataclass(frozen=True)
class AdministrativeAuditEvidenceServerRecord:
    id: str
    actor_id: str
    action: str
    resource: str
    scope: dict[str, JsonValue]
    result: str
    changed_values: dict[str, JsonValue]
    reason: str | None
    recorded_at_utc: datetime
    # Passwords, raw session tokens and deployment credentials are excluded.

    def __post_init__(self) -> None:
        audit_scope_workspace_id(self.scope)
