from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timezone
from typing import TYPE_CHECKING, Callable, Literal, TypeVar, cast

from fastapi import HTTPException
from sqlalchemy.orm import Session
from sqlalchemy.exc import NoResultFound

from backend.contracts.json_values import JsonValue
from backend.domain.categories import AccessDecisionServerCategory, TaskWorkflowBrowserCategory, TaskWorkflowServerCategory
from backend.contracts.projections import ScopedControlAccessBrowserProjection
from backend.domain.invalidation import (
    CommittedInvalidationCueServerRecord, cue_disclosure_targets, validated_cue_scope,
)
from backend.domain.security import (
    AUTHORIZATION_ACTION_RULES,
    BusinessRoleServerId,
    PRODUCT_CONTENT_FIELDS,
    ScopedAccessDecisionServerValue,
    SecurityResourceScopeServerValue,
    policy_denies,
)
from backend.domain.product import TaskDeliveryExecutionServerRecord
from backend.domain.capacity import AllocationReadScope
from backend.persistence.capacity_and_allocation_state_data_access_manager import CapacityAndAllocationStateDataAccessManager
from backend.persistence.identity_and_workspace_membership_data_access_manager import (
    IdentityAndWorkspaceMembershipDataAccessManager,
)
from backend.persistence.product_hierarchy_and_ownership_data_access_manager import (
    ProductHierarchyAndOwnershipDataAccessManager,
)
from backend.persistence.project_and_team_participation_data_access_manager import (
    ProjectAndTeamParticipationDataAccessManager,
)
from backend.persistence.security_configuration_and_audit_data_access_manager import (
    SecurityConfigurationAndAuditDataAccessManager,
)
from backend.persistence.sprint_planning_and_delivery_execution_data_access_manager import (
    SprintPlanningAndDeliveryExecutionDataAccessManager,
)

if TYPE_CHECKING:
    from backend.api.dependencies.fast_api_protected_request_dependency import (
        AdmittedRequestContext,
    )

__all__ = ["AuthorizationDecisionProducer"]

_T = TypeVar("_T")


def _live_disclosure_identity(cue: CommittedInvalidationCueServerRecord) -> str:
    scope = validated_cue_scope(cue)
    if type(cue.sequence) is not int or cue.sequence < 0:
        raise ValueError("Invalid committed cue sequence")
    value = {"workspaceId": cue.workspace_id, "kind": cue.kind,
             "scope": scope, "sequence": cue.sequence}
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                         separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class AuthorizationDecisionProducer:
    """Produce decisions from current facts in the caller's transaction."""

    def __init__(self) -> None:
        self._identity = IdentityAndWorkspaceMembershipDataAccessManager()
        self._security = SecurityConfigurationAndAuditDataAccessManager()
        self._product = ProductHierarchyAndOwnershipDataAccessManager()
        self._participation = ProjectAndTeamParticipationDataAccessManager()
        self._sprints = SprintPlanningAndDeliveryExecutionDataAccessManager()
        self._capacity = CapacityAndAllocationStateDataAccessManager()

    def _read_snapshot_fact(self, session: Session, key: tuple[object, ...], read: Callable[[], _T]) -> _T:
        cache = session.info.get("jext_read_only_authorization_facts")
        if not isinstance(cache, dict):
            return read()
        scoped_key = (self, *key)
        if scoped_key not in cache:
            cache[scoped_key] = read()
        return cast(_T, cache[scoped_key])

    def _project_team(self, session: Session, workspace_id: str, project_id: str) -> str | None:
        facts = self._participation.reads(session, workspace_id=workspace_id, project_id=project_id)
        if len(facts.projects) + len(facts.unassociated_projects) != 1:
            raise ValueError("Security Project relationship is unavailable")
        if facts.unassociated_projects:
            return None
        project = facts.projects[0]
        if len(facts.teams) != 1 or facts.teams[0].id != project.team_id:
            raise ValueError("Security Project relationship is unavailable")
        return project.team_id

    def _require_team(self, session: Session, workspace_id: str, team_id: str) -> None:
        facts = self._participation.reads(session, workspace_id=workspace_id, team_id=team_id)
        if len(facts.teams) != 1 or facts.teams[0].id != team_id:
            raise ValueError("Security Team relationship is unavailable")

    def _team_member(self, session: Session, workspace_id: str, team_id: str, principal_id: str) -> bool:
        facts = self._participation.reads(session, workspace_id=workspace_id, team_id=team_id)
        if len(facts.teams) != 1 or facts.teams[0].id != team_id:
            raise ValueError("Security Team relationship is unavailable")
        return principal_id in facts.teams[0].member_account_ids

    def _project_member(self, session: Session, workspace_id: str, project_id: str, principal_id: str) -> bool:
        team_id = self._project_team(session, workspace_id, project_id)
        if team_id is None:
            raise ValueError("Project participation is unavailable")
        return self._team_member(session, workspace_id, team_id, principal_id)

    def _project_product(self, session: Session, workspace_id: str, project_id: str) -> str:
        facts = self._participation.reads(session, workspace_id=workspace_id, project_id=project_id)
        if len(facts.projects) + len(facts.unassociated_projects) != 1:
            raise ValueError("Project Product relationship is unavailable")
        return (facts.projects[0].product_id if facts.projects else facts.unassociated_projects[0].product_id)

    def _grant_scope_applies(
        self, session: Session, granted: SecurityResourceScopeServerValue,
        requested: SecurityResourceScopeServerValue,
    ) -> bool:
        # Restriction inheritance is not itself a grant. A scoped binding can
        # cover its own scope, the workspace, or an item in its Project.
        if granted.workspace_id != requested.workspace_id:
            return False
        if granted.kind == "workspace" or granted == requested:
            return True
        if granted.kind == "project" and requested.kind == "item":
            item = self._product.readSecurityItemRelationships(
                session, workspace_id=requested.workspace_id, item_id=requested.resource_id,
            )
            return granted.resource_id in item.project_ids
        return False

    def policy_scope_applies(
        self, session: Session, *, policy_scope: SecurityResourceScopeServerValue,
        requested_scope: SecurityResourceScopeServerValue,
    ) -> bool:
        """Resolve restrictions from current scope relationships in this session."""
        if policy_scope.workspace_id != requested_scope.workspace_id:
            return False
        if policy_scope.kind == "workspace" or policy_scope == requested_scope:
            return True
        if requested_scope.kind == "workspace":
            return False
        if policy_scope.kind == requested_scope.kind and policy_scope.kind in ("project", "team"):
            return False

        workspace_id = policy_scope.workspace_id
        if {policy_scope.kind, requested_scope.kind} == {"project", "team"}:
            project = policy_scope if policy_scope.kind == "project" else requested_scope
            team = policy_scope if policy_scope.kind == "team" else requested_scope
            self._require_team(session, workspace_id, team.resource_id)
            return self._project_team(session, workspace_id, project.resource_id) == team.resource_id

        # Item-scoped policies constrain that item and its descendants, not an
        # entire Project or Team merely because it contains the item.
        if requested_scope.kind != "item":
            return False
        item = self._product.readSecurityItemRelationships(
            session, workspace_id=workspace_id, item_id=requested_scope.resource_id,
        )
        if policy_scope.kind == "item":
            self._product.readSecurityItemRelationships(
                session, workspace_id=workspace_id, item_id=policy_scope.resource_id,
            )
            return policy_scope.resource_id in item.ancestors
        if policy_scope.kind == "project":
            # Confirm the scoped Project exists even when it is not linked.
            self._project_team(session, workspace_id, policy_scope.resource_id)
            return policy_scope.resource_id in item.project_ids
        if policy_scope.kind == "team":
            self._require_team(session, workspace_id, policy_scope.resource_id)
            if policy_scope.resource_id in item.sprint_team_ids:
                return True
            return any(
                self._project_team(session, workspace_id, project_id) == policy_scope.resource_id
                for project_id in item.project_ids
            )
        raise ValueError("Security scope relationship is unavailable")

    def evaluate(
        self,
        scope: SecurityResourceScopeServerValue,
        action: str,
        *,
        session: Session,
        principal_id: str,
        resource_kind: str,
        resource_id: str,
        field: str | None = None,
        relationship: str | None = None,
    ) -> ScopedAccessDecisionServerValue:
        def result(
            decision: AccessDecisionServerCategory,
        ) -> ScopedAccessDecisionServerValue:
            return ScopedAccessDecisionServerValue(
                principal_id=principal_id,
                workspace_id=scope.workspace_id,
                resource_kind=resource_kind,
                resource_id=resource_id,
                action=action,
                decision=decision,
                field=field,
                relationship=relationship,
                restrictions=(),
            )

        rule = AUTHORIZATION_ACTION_RULES.get(action)
        if (
            rule is None or scope.kind not in rule.scope_kinds
            or resource_kind not in rule.resource_kinds
            or any(not isinstance(value, str) or not value or value != value.strip()
                   for value in (principal_id, resource_id, action))
            or (field is not None and field not in rule.fields)
            or (relationship is not None and relationship not in rule.relationships)
        ):
            return result(AccessDecisionServerCategory.UNAVAILABLE)
        if (
            (resource_kind in ("workspace", "audit") and resource_id != scope.workspace_id)
            or (resource_kind in ("project", "team") and scope.kind == resource_kind
                and resource_id != scope.resource_id)
            or (action.startswith("personal_arrangement_") and resource_id != principal_id)
        ):
            return result(AccessDecisionServerCategory.DENIED)
        if action == "capacity_read" and (scope.kind, resource_kind) not in (
            ("team", "team"), ("project", "sprint")
        ):
            return result(AccessDecisionServerCategory.UNAVAILABLE)
        if action in ("product_content_create", "product_content_update") and field is not None:
            if action == "product_content_create":
                child_kind = {"product": "initiative", "initiative": "epic",
                              "epic": "story", "story": "task"}.get(resource_kind)
                permitted = PRODUCT_CONTENT_FIELDS.get(child_kind or "")
            else:
                permitted = PRODUCT_CONTENT_FIELDS.get(resource_kind)
            if permitted is None or field not in permitted:
                return result(AccessDecisionServerCategory.DENIED)

        accounts, memberships = self._read_snapshot_fact(
            session, ("identity", scope.workspace_id, principal_id),
            lambda: self._identity.facts(session, workspace_id=scope.workspace_id, account_id=principal_id),
        )

        # Workspace authorization requires one coherent active account and membership.
        if not accounts and not memberships:
            return result(AccessDecisionServerCategory.DENIED)
        if (
            len(accounts) != 1 or len(memberships) != 1
            or accounts[0].id != principal_id
            or memberships[0].account_id != principal_id
            or memberships[0].workspace_id != scope.workspace_id
        ):
            return result(AccessDecisionServerCategory.UNAVAILABLE)
        if not accounts[0].active or not memberships[0].active:
            return result(AccessDecisionServerCategory.DENIED)

        try:
            def policies_for(requested_scope: SecurityResourceScopeServerValue):
                return self._read_snapshot_fact(
                    session, ("policies", principal_id, requested_scope),
                    lambda: self._security.policies(
                        session, workspace_id=requested_scope.workspace_id, principal_id=principal_id,
                        scope=requested_scope,
                        scope_applies=lambda parent, target: self.policy_scope_applies(
                            session, policy_scope=parent, requested_scope=target
                        ),
                    ),
                )

            roles, bindings, _groups, policies = policies_for(scope)
            if scope.kind == "workspace" and resource_kind in ("project", "team"):
                if resource_kind == "project":
                    self._project_team(session, scope.workspace_id, resource_id)
                else:
                    self._require_team(session, scope.workspace_id, resource_id)
                resource_scope = SecurityResourceScopeServerValue(
                    scope.workspace_id, cast(Literal["project", "team"], resource_kind), resource_id,
                )
                _, _, _, resource_policies = policies_for(resource_scope)
                policies = list({policy.id: policy for policy in (*policies, *resource_policies)}.values())
            item = None
            if resource_kind in ("initiative", "epic", "story", "task"):
                item = self._read_snapshot_fact(
                    session, ("item", scope.workspace_id, resource_id),
                    lambda: self._product.readSecurityItemRelationships(
                        session, workspace_id=scope.workspace_id, item_id=resource_id,
                    ),
                )
                if item.kind != resource_kind:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
                if scope.kind == "item" and scope.resource_id != resource_id:
                    return result(AccessDecisionServerCategory.DENIED)
                if scope.kind != "item":
                    # The outer Project/workspace scope must not hide a policy
                    # on the selected canonical item or its ancestors.
                    item_scope = SecurityResourceScopeServerValue(scope.workspace_id, "item", resource_id)
                    _, _, _, item_policies = policies_for(item_scope)
                    policies = list({policy.id: policy for policy in (*policies, *item_policies)}.values())
                if scope.kind == "project":
                    if action in ("proposal_managed_recovery", "proposal_plan_source", "planning_work_read", "membership_recovery"):
                        product_id = self._read_snapshot_fact(
                            session, ("project-product", scope.workspace_id, scope.resource_id),
                            lambda: self._project_product(session, scope.workspace_id, scope.resource_id),
                        )
                        if product_id != item.product_id:
                            return result(AccessDecisionServerCategory.DENIED)
                    elif scope.resource_id not in item.project_ids:
                        return result(AccessDecisionServerCategory.DENIED)
            elif scope.kind == "item" and resource_kind not in ("security_review", "security_configuration"):
                return result(AccessDecisionServerCategory.UNAVAILABLE)
        except ValueError:
            # Malformed stored role, binding or policy facts cannot establish
            # authority, including an invalid persisted security scope.
            return result(AccessDecisionServerCategory.UNAVAILABLE)

        # Repeated bindings of one role are permitted; distinct roles conflict.
        bound_role_ids = {binding.role_id for binding in bindings}
        if len(bound_role_ids) > 1:
            return result(AccessDecisionServerCategory.UNAVAILABLE)
        if not bound_role_ids.issubset({role.id for role in roles}):
            return result(AccessDecisionServerCategory.UNAVAILABLE)
        if not bound_role_ids:
            # Membership and relationships alone do not provide capabilities.
            return result(AccessDecisionServerCategory.DENIED)

        role = next(role for role in roles if role.id in bound_role_ids)
        if action not in role.capability_ids:
            return result(AccessDecisionServerCategory.DENIED)

        try:
            target_scope = (SecurityResourceScopeServerValue(scope.workspace_id, "item", resource_id)
                            if item is not None and action not in ("proposal_managed_recovery", "proposal_plan_source", "planning_work_read", "membership_recovery")
                            else scope)
            if not self._grant_scope_applies(session, role.scope, target_scope) or not any(
                self._grant_scope_applies(session, binding.scope, target_scope)
                for binding in bindings if binding.role_id == role.id
            ):
                return result(AccessDecisionServerCategory.DENIED)
            denials = [policy_denies(policy.settings, action=action, field=field, relationship=relationship)
                       for policy in policies]
            if any(denials):
                return result(AccessDecisionServerCategory.DENIED)

            responsibility = role.recognized_business_role()
            if action == "planning_work_read" and resource_kind == "product":
                product_id = self._read_snapshot_fact(
                    session, ("project-product", scope.workspace_id, scope.resource_id),
                    lambda: self._project_product(session, scope.workspace_id, scope.resource_id),
                )
                if product_id != resource_id:
                    return result(AccessDecisionServerCategory.DENIED)
                product = self._product.readProduct(session, workspace_id=scope.workspace_id, product_id=resource_id)
                if product is None:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
                if product.archived:
                    return result(AccessDecisionServerCategory.DENIED)
            if rule.responsibility == "administrator" and responsibility != BusinessRoleServerId.WORKSPACE_ADMINISTRATOR:
                return result(AccessDecisionServerCategory.DENIED)
            if rule.responsibility == "administrator" and resource_kind == "product":
                if self._product.readProduct(session, workspace_id=scope.workspace_id, product_id=resource_id) is None:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            if action == "administration_project_read":
                self._project_team(session, scope.workspace_id, resource_id)
            if action in ("workspace_account_read", "task_recipient_account_read", "capacity_availability_read", "capacity_availability_create"):
                target_accounts, target_memberships = self._identity.facts(
                    session, workspace_id=scope.workspace_id, account_id=resource_id,
                )
                if len(target_accounts) != 1 or len(target_memberships) != 1:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
                if action == "task_recipient_account_read" and (
                    not target_accounts[0].active or not target_memberships[0].active
                    or not self._project_member(session, scope.workspace_id, scope.resource_id, resource_id)
                ):
                    return result(AccessDecisionServerCategory.DENIED)
                if action == "capacity_availability_create" and (not target_accounts[0].active or not target_memberships[0].active):
                    return result(AccessDecisionServerCategory.DENIED)
                if action == "capacity_availability_read" and (
                    responsibility != BusinessRoleServerId.WORKSPACE_ADMINISTRATOR and resource_id != principal_id
                ):
                    facts = self._participation.reads(session, workspace_id=scope.workspace_id)
                    if not any(principal_id in team.member_account_ids and resource_id in team.member_account_ids
                               for team in facts.teams):
                        return result(AccessDecisionServerCategory.DENIED)
            if resource_kind == "availability_period":
                period = self._capacity.readAvailabilityPeriod(session, workspace_id=scope.workspace_id, period_id=resource_id)
                if period is None:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
                accounts, memberships = self._identity.facts(session, workspace_id=scope.workspace_id, account_id=period.account_id)
                if len(accounts) != 1 or len(memberships) != 1:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
                if (action == "capacity_availability_period_read" and period.account_id != principal_id
                        and responsibility != BusinessRoleServerId.WORKSPACE_ADMINISTRATOR):
                    facts = self._participation.reads(session, workspace_id=scope.workspace_id)
                    if not any(principal_id in team.member_account_ids and period.account_id in team.member_account_ids
                               for team in facts.teams):
                        return result(AccessDecisionServerCategory.DENIED)
            if resource_kind == "allocation":
                allocation = self._capacity.readAllocation(session, AllocationReadScope(
                    workspace_id=scope.workspace_id, team_id=scope.resource_id, allocation_id=resource_id,
                    start_date=date.min, end_date=date.max,
                ))
                if allocation is None:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            if action == "session_inspect" and resource_kind == "account_session":
                session_record = self._identity.readSessionById(
                    session, workspace_id=scope.workspace_id, session_id=resource_id,
                )
                if session_record is None:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            if action == "account_deactivate":
                targets, target_memberships = self._identity.facts(
                    session, workspace_id=scope.workspace_id, account_id=resource_id,
                )
                if len(targets) != 1 or len(target_memberships) != 1:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
                if not targets[0].active or not target_memberships[0].active:
                    return result(AccessDecisionServerCategory.DENIED)
            if rule.responsibility in ("delivery", "planning", "execution", "task_response"):
                if scope.kind == "project":
                    if not self._project_member(session, scope.workspace_id, scope.resource_id, principal_id):
                        return result(AccessDecisionServerCategory.DENIED)
                elif scope.kind == "team":
                    if (responsibility != BusinessRoleServerId.WORKSPACE_ADMINISTRATOR
                            and not self._team_member(session, scope.workspace_id, scope.resource_id, principal_id)):
                        return result(AccessDecisionServerCategory.DENIED)
                else:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            if rule.responsibility == "team":
                self._require_team(session, scope.workspace_id, scope.resource_id)
                if (responsibility != BusinessRoleServerId.WORKSPACE_ADMINISTRATOR
                        and not self._team_member(session, scope.workspace_id, scope.resource_id, principal_id)):
                    return result(AccessDecisionServerCategory.DENIED)
            if rule.responsibility == "planning" and responsibility != BusinessRoleServerId.DELIVERY_MANAGER:
                return result(AccessDecisionServerCategory.DENIED)
            if rule.responsibility == "product_project":
                if responsibility != BusinessRoleServerId.PRODUCT_OWNER or scope.kind != "project":
                    return result(AccessDecisionServerCategory.DENIED)
                project_product_id = self._project_product(session, scope.workspace_id, scope.resource_id)
                product = self._product.readProduct(session, workspace_id=scope.workspace_id, product_id=project_product_id)
                if product is None:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
                if product.archived or principal_id not in product.owner_account_ids:
                    return result(AccessDecisionServerCategory.DENIED)
            if rule.responsibility == "security":
                if responsibility not in (BusinessRoleServerId.WORKSPACE_ADMINISTRATOR, BusinessRoleServerId.PROJECT_ADMINISTRATOR):
                    return result(AccessDecisionServerCategory.DENIED)
                if responsibility == BusinessRoleServerId.PROJECT_ADMINISTRATOR and scope.kind == "workspace":
                    return result(AccessDecisionServerCategory.DENIED)
                if scope.kind == "project":
                    self._project_team(session, scope.workspace_id, scope.resource_id)
                elif scope.kind == "team":
                    self._require_team(session, scope.workspace_id, scope.resource_id)
                elif scope.kind == "item":
                    self._product.readSecurityItemRelationships(
                        session, workspace_id=scope.workspace_id, item_id=scope.resource_id,
                    )
                if resource_kind == "security_review":
                    review = self._security.readReview(session, workspace_id=scope.workspace_id, review_id=resource_id)
                    if review is None or review.actor_id != principal_id or review.workspace_id != scope.workspace_id:
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                    if review.intent.get("scope") != {"kind": scope.kind, "resourceId": scope.resource_id}:
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                elif resource_id != scope.resource_id:
                    return result(AccessDecisionServerCategory.DENIED)
            if action in ("delivery_work_read", "activity_delivery_read", "attachment_delivery_read") and (item is None or scope.resource_id not in item.admitted_project_ids):
                return result(AccessDecisionServerCategory.DENIED)
            if action in ("task_recipients_read", "task_receive_handoff", "task_receive_managed_owner", "task_receive_manager_route"):
                if item is None or scope.resource_id not in item.open_admitted_project_ids:
                    return result(AccessDecisionServerCategory.DENIED)
                if action in ("task_receive_handoff", "task_receive_managed_owner") and responsibility not in (
                    BusinessRoleServerId.CONTRIBUTOR, BusinessRoleServerId.DELIVERY_MANAGER
                ):
                    return result(AccessDecisionServerCategory.DENIED)
                if action == "task_receive_manager_route" and responsibility != BusinessRoleServerId.DELIVERY_MANAGER:
                    return result(AccessDecisionServerCategory.DENIED)
            if action in ("proposal_work_read", "proposal_inspection_read", "proposal_estimate_read", "proposal_eligibility_read") and (item is None or scope.resource_id not in item.proposal_project_ids):
                return result(AccessDecisionServerCategory.DENIED)
            if rule.responsibility == "discussion":
                if item is None:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
                if scope.kind == "project":
                    if (resource_kind != "task" or scope.resource_id not in item.admitted_project_ids
                            or not self._project_member(session, scope.workspace_id, scope.resource_id, principal_id)):
                        return result(AccessDecisionServerCategory.DENIED)
                else:
                    product = self._product.readProduct(
                        session, workspace_id=scope.workspace_id, product_id=item.product_id,
                    )
                    if product is None:
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                    if (responsibility != BusinessRoleServerId.PRODUCT_OWNER or product.archived
                            or principal_id not in product.owner_account_ids):
                        return result(AccessDecisionServerCategory.DENIED)
                if action == "comment_create" and resource_kind == "task":
                    task = self._product.readObject(
                        session, workspace_id=scope.workspace_id, object_type="task", object_id=resource_id,
                        product_id=None, project_id=None, sprint_id=None,
                    )
                    if not isinstance(task, TaskDeliveryExecutionServerRecord):
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                    if responsibility == BusinessRoleServerId.DELIVERY_MANAGER:
                        if scope.kind != "project":
                            return result(AccessDecisionServerCategory.DENIED)
                    elif responsibility in (BusinessRoleServerId.CONTRIBUTOR, BusinessRoleServerId.PRODUCT_OWNER):
                        if task.owner_id != principal_id and task.execution.workflow_status != TaskWorkflowServerCategory.REVIEW:
                            return result(AccessDecisionServerCategory.DENIED)
                    else:
                        return result(AccessDecisionServerCategory.DENIED)

            if resource_kind == "sprint":
                try:
                    sprint = self._sprints.readCapacitySprint(
                        session, workspace_id=scope.workspace_id,
                        project_id=scope.resource_id, sprint_id=resource_id,
                    )
                except NoResultFound:
                    return result(AccessDecisionServerCategory.DENIED)
                states = {"sprint_create": ("draft", "planned"), "sprint_start": ("planned",),
                          "sprint_complete": ("draft", "planned", "active")}
                if action in states and sprint.lifecycle.state.value not in states[action]:
                    return result(AccessDecisionServerCategory.DENIED)

            if rule.responsibility in ("execution", "task_response"):
                task = self._product.readObject(
                    session, workspace_id=scope.workspace_id, object_type="task", object_id=resource_id,
                    product_id=None, project_id=scope.resource_id, sprint_id=None,
                )
                if not isinstance(task, TaskDeliveryExecutionServerRecord) or item is None:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
                if rule.responsibility == "execution":
                    if responsibility not in (BusinessRoleServerId.CONTRIBUTOR, BusinessRoleServerId.DELIVERY_MANAGER):
                        return result(AccessDecisionServerCategory.DENIED)
                    if responsibility == BusinessRoleServerId.CONTRIBUTOR and task.owner_id != principal_id:
                        return result(AccessDecisionServerCategory.DENIED)
                    if action in ("handoff", "task_route_to_manager") and (responsibility != BusinessRoleServerId.CONTRIBUTOR or task.reassignment_pending):
                        return result(AccessDecisionServerCategory.DENIED)
                    if action == "managed_owner" and responsibility != BusinessRoleServerId.DELIVERY_MANAGER:
                        return result(AccessDecisionServerCategory.DENIED)
                    if ((action == "set_blocker" and task.blocked)
                            or (action == "resolve_blocker" and not task.blocked)):
                        return result(AccessDecisionServerCategory.DENIED)
                elif not task.reassignment_pending or task.owner_id != principal_id:
                    return result(AccessDecisionServerCategory.DENIED)
                if action != "task_execution_recovery" and scope.resource_id not in item.open_admitted_project_ids:
                    return result(AccessDecisionServerCategory.DENIED)

            if rule.responsibility == "product":
                if responsibility != BusinessRoleServerId.PRODUCT_OWNER:
                    return result(AccessDecisionServerCategory.DENIED)
                product_id: str | None
                if resource_kind == "product":
                    product_id = resource_id
                elif resource_kind == "persona":
                    product_id = self._product.readPersonaProductId(
                        session, workspace_id=scope.workspace_id, persona_id=resource_id,
                    )
                else:
                    product_id = item.product_id if item is not None else None
                if product_id is None:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
                product = self._product.readProduct(session, workspace_id=scope.workspace_id, product_id=product_id)
                if product is None:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
                if product.archived or principal_id not in product.owner_account_ids:
                    return result(AccessDecisionServerCategory.DENIED)
        except ValueError:
            return result(AccessDecisionServerCategory.UNAVAILABLE)
        return result(AccessDecisionServerCategory.ALLOWED)

    def projectControl(
        self, session: Session, *, scope: SecurityResourceScopeServerValue,
        principal_id: str, action: str, resource_kind: str, resource_id: str,
        resource_revision: int | None, field: str | None = None,
        relationship: str | None = None,
    ) -> ScopedControlAccessBrowserProjection:
        """Bind a current decision to the revision read for the same resource."""
        decision = self.evaluate(
            scope, action, session=session, principal_id=principal_id,
            resource_kind=resource_kind, resource_id=resource_id,
            field=field, relationship=relationship,
        )
        revision: int | None = None
        item = None
        if resource_kind in ("initiative", "epic", "story", "task"):
            item = self._product.readObject(
                session, workspace_id=scope.workspace_id,
                object_type=cast("Literal['initiative', 'epic', 'story', 'task']", resource_kind),
                object_id=resource_id, product_id=None, project_id=None, sprint_id=None,
            )
            if item is None:
                raise ValueError("Control resource is unavailable")
            revision = item.revision
        elif resource_kind == "product":
            product = self._product.readProduct(session, workspace_id=scope.workspace_id, product_id=resource_id)
            if product is None:
                raise ValueError("Control resource is unavailable")
            revision = product.revision
        elif resource_kind == "persona":
            product_id = self._product.readPersonaProductId(session, workspace_id=scope.workspace_id, persona_id=resource_id)
            persona = self._product.readPersona(session, product_id=product_id, persona_id=resource_id) if product_id else None
            if persona is None:
                raise ValueError("Control resource is unavailable")
            revision = persona.revision
        elif resource_kind == "project":
            facts = self._participation.reads(session, workspace_id=scope.workspace_id, project_id=resource_id)
            if len(facts.projects) + len(facts.unassociated_projects) != 1:
                raise ValueError("Control resource is unavailable")
            revision = (facts.projects[0].revision if facts.projects
                        else facts.unassociated_projects[0].revision)
        elif resource_kind == "team":
            facts = self._participation.reads(session, workspace_id=scope.workspace_id, team_id=resource_id)
            if len(facts.teams) != 1:
                raise ValueError("Control resource is unavailable")
            revision = facts.teams[0].revision
        elif resource_kind == "sprint":
            if scope.kind != "project":
                raise ValueError("Control Sprint scope is unavailable")
            try:
                sprint = self._sprints.readCapacitySprint(
                    session, workspace_id=scope.workspace_id,
                    project_id=scope.resource_id, sprint_id=resource_id,
                )
            except NoResultFound as exc:
                raise ValueError("Control resource is unavailable") from exc
            revision = sprint.revision
        elif resource_kind == "availability_period":
            period = self._capacity.readAvailabilityPeriod(session, workspace_id=scope.workspace_id, period_id=resource_id)
            if period is None:
                raise ValueError("Availability control is unavailable")
            revision = period.revision
        elif resource_kind == "allocation":
            if scope.kind != "team":
                raise ValueError("Allocation control scope is unavailable")
            allocation = self._capacity.readAllocation(session, AllocationReadScope(
                workspace_id=scope.workspace_id, team_id=scope.resource_id, allocation_id=resource_id,
                start_date=date.min, end_date=date.max,
            ))
            if allocation is None:
                raise ValueError("Allocation control is unavailable")
            revision = allocation.revision
        elif resource_kind == "workspace" and action == "capacity_working_week_update":
            basis = self._identity.readWorkingWeek(session, workspace_id=scope.workspace_id)
            if basis is None or resource_id != scope.workspace_id:
                raise ValueError("Working-week control is unavailable")
            revision = basis.revision
        elif resource_kind == "workspace" and action == "workspace_discover":
            matches = [item for item in self._identity.readWorkspaceDiscoveryCandidates(session, account_id=principal_id)
                       if item[0] == resource_id and item[3].active]
            if len(matches) != 1:
                raise ValueError("Control workspace is unavailable")
            revision = matches[0][2]
        elif resource_kind == "account":
            account = self._identity.readAccount(session, account_id=resource_id)
            if account is None:
                raise ValueError("Control resource is unavailable")
            revision = account.revision
        elif resource_kind not in ("workspace", "audit", "account_session"):
            raise ValueError("Unknown control resource")
        if resource_revision != revision or (revision is not None and (type(revision) is not int or revision < 0)):
            raise ValueError("Control revision is stale or unavailable")

        workflow_revision: int | None = None
        destinations: list[TaskWorkflowBrowserCategory] = []
        if action == "task_execution" and decision.decision == AccessDecisionServerCategory.ALLOWED:
            if not isinstance(item, TaskDeliveryExecutionServerRecord) or scope.kind != "project":
                raise ValueError("Task workflow control is unavailable")
            rules = self._participation.readWorkflowRules(
                session, workspace_id=scope.workspace_id, project_id=scope.resource_id,
            )
            if rules is None or item.execution.workflow_status not in rules.statuses:
                raise ValueError("Task workflow control is unavailable")
            workflow_revision = rules.revision
            destinations = [cast(TaskWorkflowBrowserCategory, target.value)
                            for source, target in rules.transitions
                            if source == item.execution.workflow_status]

        return ScopedControlAccessBrowserProjection(
            actorId=principal_id, workspaceId=scope.workspace_id, resourceId=resource_id,
            action=action, field=field, relationship=relationship,
            decision=cast("Literal['allowed', 'denied', 'unavailable']", decision.decision.value),
            resourceRevision=revision, workflowRevision=workflow_revision,
            permittedWorkflowDestinations=destinations,
        )

    decide = evaluate

    def evaluateLiveSubscription(
        self, *, session: Session, principal_id: str, workspace_id: str,
    ) -> ScopedAccessDecisionServerValue:
        return self.evaluate(
            SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id),
            "live_subscribe", session=session, principal_id=principal_id,
            resource_kind="workspace", resource_id=workspace_id,
        )

    def evaluateLiveDisclosure(
        self, *, session: Session, principal_id: str,
        cue: CommittedInvalidationCueServerRecord,
    ) -> ScopedAccessDecisionServerValue:
        def result(state: AccessDecisionServerCategory, identity: str) -> ScopedAccessDecisionServerValue:
            return ScopedAccessDecisionServerValue(
                principal_id, cue.workspace_id, "live_cue", identity, "live_disclosure",
                state, None, None, (),
            )

        try:
            scope = validated_cue_scope(cue)
            identity = _live_disclosure_identity(cue)
            workspace = SecurityResourceScopeServerValue(cue.workspace_id, "workspace", cue.workspace_id)
            statuses: list[AccessDecisionServerCategory] = []
            checked: set[tuple[str, str]] = set()

            def value(key: str) -> str:
                item = scope[key]
                if not isinstance(item, str):
                    raise ValueError("Invalid live disclosure identity")
                return item

            def check(
                target_scope: SecurityResourceScopeServerValue, actions: tuple[str, ...],
                kind: str, target: str, fields: tuple[str, ...] = (),
                relationship: str | None = None,
            ) -> None:
                checked.add((kind, target))
                for field in (None, *fields):
                    choices: list[AccessDecisionServerCategory] = []
                    for action in actions:
                        decision = self.evaluate(
                            target_scope, action, session=session, principal_id=principal_id,
                            resource_kind=kind, resource_id=target, field=field, relationship=relationship,
                        )
                        if (decision.principal_id != principal_id or decision.workspace_id != cue.workspace_id
                                or decision.resource_kind != kind or decision.resource_id != target
                                or decision.action != action or decision.field != field
                                or decision.relationship != relationship or decision.restrictions):
                            choices.append(AccessDecisionServerCategory.UNAVAILABLE)
                        else:
                            choices.append(decision.decision)
                    if AccessDecisionServerCategory.ALLOWED in choices:
                        statuses.append(AccessDecisionServerCategory.ALLOWED)
                    elif AccessDecisionServerCategory.UNAVAILABLE in choices:
                        statuses.append(AccessDecisionServerCategory.UNAVAILABLE)
                    else:
                        statuses.append(AccessDecisionServerCategory.DENIED)

            def product(target: str, *, administration: bool = False) -> None:
                actions = (("administration_product_read", "product_read")
                           if administration else ("product_read",))
                check(workspace, actions, "product", target, ("id",))

            def work(kind: str, target: str, product_id: str) -> None:
                item = self._product.readSecurityItemRelationships(
                    session, workspace_id=cue.workspace_id, item_id=target,
                )
                if item.kind != kind or item.product_id != product_id:
                    statuses.append(AccessDecisionServerCategory.DENIED)
                check(workspace, ("product_read",), kind, target, ("id",))
                check(workspace, ("product_read",), kind, target, relationship="product")

            def project(target: str) -> SecurityResourceScopeServerValue:
                project_scope = SecurityResourceScopeServerValue(cue.workspace_id, "project", target)
                check(project_scope, ("project_read", "administration_project_read"),
                      "project", target, ("id",))
                return project_scope

            def team(target: str) -> SecurityResourceScopeServerValue:
                team_scope = SecurityResourceScopeServerValue(cue.workspace_id, "team", target)
                check(team_scope, ("team_read",), "team", target, ("id",))
                return team_scope

            def account(target: str) -> None:
                check(workspace, ("workspace_account_read",), "account", target, ("id",))

            if cue.kind.startswith("product.") or cue.kind == "proposal.product.changed":
                product_id = value("productId")
                product(product_id)
                if cue.kind in ("product.content.changed", "product.branch.changed"):
                    branch_kind, branch_id = value("branchType"), value("branchId")
                    if branch_kind != "product":
                        work(branch_kind, branch_id, product_id)
                    if cue.kind == "product.content.changed":
                        object_kind, object_id = value("objectType"), value("objectId")
                        item = self._product.readSecurityItemRelationships(
                            session, workspace_id=cue.workspace_id, item_id=object_id,
                        )
                        if item.parent_kind != branch_kind or item.parent_id != branch_id:
                            statuses.append(AccessDecisionServerCategory.DENIED)
                        work(object_kind, object_id, product_id)
                        check(workspace, ("product_read",), object_kind, object_id, relationship="parent")
                elif cue.kind == "product.persona.changed":
                    persona_id = value("personaId")
                    if self._product.readPersonaProductId(
                        session, workspace_id=cue.workspace_id, persona_id=persona_id,
                    ) != product_id:
                        statuses.append(AccessDecisionServerCategory.DENIED)
                    check(workspace, ("persona_read",), "persona", persona_id, ("id",))
                    check(workspace, ("persona_read",), "persona", persona_id, relationship="product")
                elif cue.kind == "proposal.product.changed":
                    work("story", value("storyId"), product_id)
            elif cue.kind in ("proposal.sprint.changed", "sprint.changed", "sprint.membership.changed",
                              "task.execution.changed", "task.handoff.changed", "task.collaboration.changed"):
                project_id, sprint_id = value("projectId"), value("sprintId")
                project_scope = project(project_id)
                check(project_scope, ("sprint_read",), "sprint", sprint_id, ("id",))
                check(project_scope, ("sprint_read",), "sprint", sprint_id, relationship="project")
                if cue.kind in ("task.execution.changed", "task.handoff.changed", "task.collaboration.changed"):
                    task_id = value("taskId")
                    if not self._sprints.hasAdmittedTask(
                        session, workspace_id=cue.workspace_id, project_id=project_id,
                        sprint_id=sprint_id, task_id=task_id,
                    ):
                        statuses.append(AccessDecisionServerCategory.DENIED)
                    check(project_scope, ("delivery_work_read",), "task", task_id, ("id",))
                    check(project_scope, ("delivery_work_read",), "task", task_id, relationship="sprint")
            elif cue.kind in ("capacity.share.changed", "capacity.allocation.changed"):
                team_id, project_id = value("teamId"), value("projectId")
                project_scope = project(project_id)
                team_scope = team(team_id)
                check(project_scope, ("project_read", "administration_project_read"),
                      "project", project_id, relationship="team")
                if self._project_team(session, cue.workspace_id, project_id) != team_id:
                    statuses.append(AccessDecisionServerCategory.DENIED)
                action = "capacity_share_read" if cue.kind == "capacity.share.changed" else "capacity_allocation_read"
                check(team_scope, (action,), "team", team_id, ("startDate", "endDate"))
                if cue.kind == "capacity.allocation.changed":
                    account_id = value("accountId")
                    account(account_id)
                    check(team_scope, ("team_read",), "team", team_id, relationship="members")
                    if not self._team_member(session, cue.workspace_id, team_id, account_id):
                        statuses.append(AccessDecisionServerCategory.DENIED)
            elif cue.kind == "capacity.availability.changed":
                account_id = value("accountId")
                account(account_id)
                check(workspace, ("capacity_availability_read",), "account", account_id,
                      ("startDate", "endDate"))
            elif cue.kind == "capacity.working_week.changed":
                check(workspace, ("capacity_working_week_read",), "workspace", cue.workspace_id)
            elif cue.kind == "administration.product.changed":
                product(value("productId"), administration=True)
            elif cue.kind == "administration.project.changed":
                project(value("projectId"))
            elif cue.kind == "administration.team.changed":
                team(value("teamId"))
            elif cue.kind == "administration.account.changed":
                account(value("accountId"))
            elif cue.kind == "administration.workspace.changed":
                check(workspace, ("live_subscribe",), "workspace", cue.workspace_id)
            elif cue.kind == "administration.audit.changed":
                check(workspace, ("audit_read",), "audit", cue.workspace_id)
            else:
                return result(AccessDecisionServerCategory.UNAVAILABLE, identity)

            if not set(cue_disclosure_targets(cue)).issubset(checked):
                return result(AccessDecisionServerCategory.UNAVAILABLE, identity)
            if AccessDecisionServerCategory.DENIED in statuses:
                return result(AccessDecisionServerCategory.DENIED, identity)
            if not statuses or AccessDecisionServerCategory.UNAVAILABLE in statuses:
                return result(AccessDecisionServerCategory.UNAVAILABLE, identity)
            return result(AccessDecisionServerCategory.ALLOWED, identity)
        except (ValueError, TypeError, KeyError):
            return result(AccessDecisionServerCategory.UNAVAILABLE, "invalid")

    def matchesLiveDisclosure(
        self, *, principal_id: str, cue: CommittedInvalidationCueServerRecord,
        decision: ScopedAccessDecisionServerValue,
    ) -> bool:
        try:
            resource_id = _live_disclosure_identity(cue)
        except (ValueError, TypeError):
            return False
        return (
            decision.principal_id == principal_id
            and decision.workspace_id == cue.workspace_id
            and decision.action == "live_disclosure" and decision.resource_kind == "live_cue"
            and decision.resource_id == resource_id
            and decision.decision == AccessDecisionServerCategory.ALLOWED
            and decision.field is None and decision.relationship is None
            and not decision.restrictions
        )

    def authorizeGenericRecovery(
        self, session: Session, context: AdmittedRequestContext,
        workspace_id: str, operation_kind: str, operation_id: str,
    ) -> ScopedAccessDecisionServerValue:
        """Authorize the original actor-bound scope, without replaying a command."""
        from backend.services.operation_outcome_service import (
            OperationOutcomeService, SUPPORTED_RECOVERABLE_OPERATION_KINDS,
        )

        action_name = f"operation_recovery:{operation_kind}"

        def result(category: AccessDecisionServerCategory) -> ScopedAccessDecisionServerValue:
            return ScopedAccessDecisionServerValue(
                context.account_id, workspace_id, "operation_outcome", operation_id,
                action_name, category, None, None, (),
            )

        if (context.workspace_id != workspace_id or not workspace_id or workspace_id != workspace_id.strip()
                or not operation_id or operation_id != operation_id.strip()):
            return result(AccessDecisionServerCategory.DENIED)
        if operation_kind not in SUPPORTED_RECOVERABLE_OPERATION_KINDS:
            return result(AccessDecisionServerCategory.UNAVAILABLE)
        session_status = self._current_workspace_session(session, context, workspace_id)
        if session_status != AccessDecisionServerCategory.ALLOWED:
            return result(session_status)
        try:
            original = OperationOutcomeService().readRecoveryScope(
                session, actor_id=context.account_id, workspace_id=workspace_id,
                operation_kind=operation_kind, operation_id=operation_id,
            )

            def identifier(value: JsonValue) -> str:
                if not isinstance(value, str) or not value or value != value.strip():
                    raise ValueError("Invalid original recovery identity")
                return value

            def decision(
                scope: SecurityResourceScopeServerValue, action: str, kind: str, target: str,
            ) -> AccessDecisionServerCategory:
                value = self.evaluate(scope, action, session=session, principal_id=context.account_id,
                                      resource_kind=kind, resource_id=target)
                if (value.principal_id != context.account_id or value.workspace_id != workspace_id
                        or value.resource_kind != kind or value.resource_id != target or value.action != action
                        or value.field is not None or value.relationship is not None or value.restrictions):
                    return AccessDecisionServerCategory.UNAVAILABLE
                return value.decision

            def combine(values: list[AccessDecisionServerCategory]) -> AccessDecisionServerCategory:
                if AccessDecisionServerCategory.DENIED in values:
                    return AccessDecisionServerCategory.DENIED
                if not values or AccessDecisionServerCategory.UNAVAILABLE in values:
                    return AccessDecisionServerCategory.UNAVAILABLE
                return AccessDecisionServerCategory.ALLOWED

            workspace = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            if operation_kind == "security.review.confirm":
                review_id = identifier(original["reviewId"])
                target = original["securityScope"]
                if not isinstance(target, dict):
                    raise ValueError("Invalid original security scope")
                scope_kind = target.get("kind")
                if scope_kind not in ("workspace", "project", "team", "item"):
                    raise ValueError("Invalid original security scope")
                target_scope = SecurityResourceScopeServerValue(
                    workspace_id, cast(Literal["workspace", "project", "team", "item"], scope_kind),
                    identifier(target.get("resourceId")),
                )
                review = self._security.readReview(session, workspace_id=workspace_id, review_id=review_id)
                if review is None or review.intent.get("kind") != original["changeKind"]:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
                return result(decision(target_scope, "security_recovery", "security_review", review_id))

            if operation_kind.startswith("proposal."):
                product_id, source_id = identifier(original["productId"]), identifier(original["sourceId"])
                source_type = identifier(original["sourceType"])
                stories = original["stories"]
                if not isinstance(stories, list):
                    raise ValueError("Invalid original proposal scope")
                work: list[tuple[str, str]] = [(source_type, source_id)]
                destinations: set[tuple[str, str]] = set()
                for story in stories:
                    if not isinstance(story, dict):
                        raise ValueError("Invalid original proposal Story")
                    story_id = identifier(story.get("storyId"))
                    if ("story", story_id) not in work:
                        work.append(("story", story_id))
                    if story.get("formerSprintId") is not None:
                        destinations.add((identifier(story.get("formerProjectId")), identifier(story.get("formerSprintId"))))
                if original["destinationSprintId"] is not None:
                    destinations.add((identifier(original["destinationProjectId"]), identifier(original["destinationSprintId"])))
                if not destinations:
                    raise ValueError("Missing original proposal destinations")
                for kind, work_id in work:
                    item = self._product.readSecurityItemRelationships(session, workspace_id=workspace_id, item_id=work_id)
                    if item.kind != kind or item.product_id != product_id:
                        return result(AccessDecisionServerCategory.DENIED)

                owner_checks = [decision(workspace, "product_read", "product", product_id)]
                for kind, work_id in work:
                    owner_checks.extend((decision(workspace, "product_read", kind, work_id),
                                         decision(workspace, "proposal_recovery", kind, work_id)))
                manager_checks: list[AccessDecisionServerCategory] = []
                for project_id, sprint_id in sorted(destinations):
                    if self._project_product(session, workspace_id, project_id) != product_id:
                        return result(AccessDecisionServerCategory.DENIED)
                    project_scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
                    owner_checks.extend((decision(project_scope, "proposal_project_read", "project", project_id),
                                         decision(project_scope, "proposal_sprint_read", "sprint", sprint_id)))
                    manager_checks.extend((decision(project_scope, "project_read", "project", project_id),
                                           decision(project_scope, "sprint_read", "sprint", sprint_id)))
                    manager_checks.extend(decision(project_scope, "proposal_managed_recovery", kind, work_id)
                                          for kind, work_id in work)
                alternatives = (combine(owner_checks), combine(manager_checks))
                if AccessDecisionServerCategory.ALLOWED in alternatives:
                    return result(AccessDecisionServerCategory.ALLOWED)
                if AccessDecisionServerCategory.UNAVAILABLE in alternatives:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
                return result(AccessDecisionServerCategory.DENIED)

            project_id = identifier(original["projectId"])
            project_scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
            checks = [decision(project_scope, "project_read", "project", project_id)]
            if operation_kind == "sprint.create":
                team_id = identifier(original["teamId"])
                team_scope = SecurityResourceScopeServerValue(workspace_id, "team", team_id)
                checks.append(decision(project_scope, "sprint_recovery", "project", project_id))
                checks.append(decision(team_scope, "team_read", "team", team_id))
                if self._project_team(session, workspace_id, project_id) != team_id:
                    checks.append(AccessDecisionServerCategory.DENIED)
            else:
                sprint_id = identifier(original["sprintId"])
                checks.append(decision(project_scope, "sprint_read", "sprint", sprint_id))
                if operation_kind == "task.execution":
                    task_id = identifier(original["taskId"])
                    checks.append(decision(project_scope, "task_execution_recovery", "task", task_id))
                    if not self._sprints.hasAdmittedTask(session, workspace_id=workspace_id,
                            project_id=project_id, sprint_id=sprint_id, task_id=task_id):
                        checks.append(AccessDecisionServerCategory.DENIED)
                elif operation_kind in ("story.membership.admit", "story.membership.remove"):
                    checks.append(decision(project_scope, "membership_recovery", "story", identifier(original["storyId"])))
                elif operation_kind in ("sprint.edit", "sprint.transition", "sprint.capacity"):
                    checks.append(decision(project_scope, "sprint_recovery", "sprint", sprint_id))
                else:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            return result(combine(checks))
        except (HTTPException, KeyError, ValueError, TypeError):
            return result(AccessDecisionServerCategory.UNAVAILABLE)

    def _own_account_decision(
        self,
        session: Session,
        context: AdmittedRequestContext,
        *,
        action: str,
        resource_kind: str,
        resource_id: str,
        account_id: str,
    ) -> ScopedAccessDecisionServerValue:
        """Authorize a workspace-free action against the admitted account."""
        def result(category: AccessDecisionServerCategory) -> ScopedAccessDecisionServerValue:
            return ScopedAccessDecisionServerValue(
                principal_id=context.account_id, workspace_id=None,
                resource_kind=resource_kind, resource_id=resource_id, action=action,
                decision=category, field=None, relationship=None, restrictions=(),
            )

        if context.workspace_id is not None or account_id != context.account_id:
            return result(AccessDecisionServerCategory.DENIED)
        account = self._identity.readAccount(session, account_id=context.account_id)
        if account is None or not account.active:
            return result(AccessDecisionServerCategory.DENIED)
        sessions = self._identity.readSessions(
            session, account_id=context.account_id, workspace_id=None
        )
        current = next((row for row in sessions if row.id == context.session_id), None)
        if (
            current is None or current.account_id != context.account_id
            or current.originating_attempt_id != context.originating_attempt_id
            or current.revoked or current.expires_at_utc <= datetime.now(timezone.utc)
        ):
            return result(AccessDecisionServerCategory.DENIED)
        if resource_kind == "account_session" and not any(
            row.id == resource_id and row.account_id == account_id for row in sessions
        ):
            return result(AccessDecisionServerCategory.DENIED)
        return result(AccessDecisionServerCategory.ALLOWED)

    def _current_workspace_session(
        self, session: Session, context: AdmittedRequestContext, workspace_id: str,
    ) -> AccessDecisionServerCategory:
        if context.workspace_id != workspace_id:
            return AccessDecisionServerCategory.DENIED
        accounts, memberships = self._identity.facts(
            session, workspace_id=workspace_id, account_id=context.account_id
        )
        if not accounts and not memberships:
            return AccessDecisionServerCategory.DENIED
        if (
            len(accounts) != 1 or len(memberships) != 1
            or accounts[0].id != context.account_id
            or memberships[0].workspace_id != workspace_id
            or memberships[0].account_id != context.account_id
        ):
            return AccessDecisionServerCategory.UNAVAILABLE
        if not accounts[0].active or not memberships[0].active:
            return AccessDecisionServerCategory.DENIED
        sessions = self._identity.readSessions(
            session, account_id=context.account_id, workspace_id=workspace_id
        )
        current = any(
            row.id == context.session_id and row.account_id == context.account_id
            and row.originating_attempt_id == context.originating_attempt_id
            and not row.revoked and row.expires_at_utc > datetime.now(timezone.utc)
            for row in sessions
        )
        return (AccessDecisionServerCategory.ALLOWED if current
                else AccessDecisionServerCategory.DENIED)

    def authorizeOwnProfile(
        self, session: Session, context: AdmittedRequestContext
    ) -> ScopedAccessDecisionServerValue:
        return self._own_account_decision(
            session, context, action="own_profile_read", resource_kind="account",
            resource_id=context.account_id, account_id=context.account_id,
        )

    def authorizeOwnUsernameChange(
        self, session: Session, context: AdmittedRequestContext
    ) -> ScopedAccessDecisionServerValue:
        return self._own_account_decision(
            session, context, action="own_username_change", resource_kind="account",
            resource_id=context.account_id, account_id=context.account_id,
        )

    def authorizeOwnPasswordChange(
        self, session: Session, context: AdmittedRequestContext
    ) -> ScopedAccessDecisionServerValue:
        return self._own_account_decision(
            session, context, action="own_password_change", resource_kind="account",
            resource_id=context.account_id, account_id=context.account_id,
        )

    def authorizeSessionInspection(
        self, session: Session, context: AdmittedRequestContext,
        workspace_id: str | None, account_id: str,
    ) -> ScopedAccessDecisionServerValue:
        if workspace_id is None:
            return self._own_account_decision(
                session, context, action="session_inspect", resource_kind="account",
                resource_id=account_id, account_id=account_id,
            )
        status = self._current_workspace_session(session, context, workspace_id)
        if status != AccessDecisionServerCategory.ALLOWED:
            return ScopedAccessDecisionServerValue(
                context.account_id, workspace_id, "account", account_id, "session_inspect",
                status, None, None, (),
            )
        # A workspace-scoped inspection must target an account in that workspace.
        # An out-of-scope account is a denial, not an authorized empty list.
        accounts, memberships = self._identity.facts(
            session, workspace_id=workspace_id, account_id=account_id
        )
        if not accounts and not memberships:
            return ScopedAccessDecisionServerValue(
                context.account_id, workspace_id, "account", account_id, "session_inspect",
                AccessDecisionServerCategory.DENIED, None, None, (),
            )
        if (
            len(accounts) != 1 or len(memberships) != 1
            or accounts[0].id != account_id
            or memberships[0].account_id != account_id
            or memberships[0].workspace_id != workspace_id
        ):
            return ScopedAccessDecisionServerValue(
                context.account_id, workspace_id, "account", account_id, "session_inspect",
                AccessDecisionServerCategory.UNAVAILABLE, None, None, (),
            )
        return self.evaluate(
            SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id),
            "session_inspect", session=session, principal_id=context.account_id,
            resource_kind="account", resource_id=account_id,
        )

    def authorizeSessionRevocation(
        self, session: Session, context: AdmittedRequestContext,
        workspace_id: str | None, account_id: str, session_id: str,
    ) -> ScopedAccessDecisionServerValue:
        if workspace_id is None:
            return self._own_account_decision(
                session, context, action="session_revoke", resource_kind="account_session",
                resource_id=session_id, account_id=account_id,
            )
        status = self._current_workspace_session(session, context, workspace_id)
        if status != AccessDecisionServerCategory.ALLOWED:
            return ScopedAccessDecisionServerValue(
                context.account_id, workspace_id, "account_session", session_id,
                "session_revoke", status, None, None, (),
            )
        sessions = self._identity.readSessions(
            session, account_id=account_id, workspace_id=workspace_id
        )
        if not any(row.id == session_id and row.account_id == account_id for row in sessions):
            return ScopedAccessDecisionServerValue(
                context.account_id, workspace_id, "account_session", session_id,
                "session_revoke", AccessDecisionServerCategory.DENIED, None, None, (),
            )
        return self.evaluate(
            SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id),
            "session_revoke", session=session, principal_id=context.account_id,
            resource_kind="account_session", resource_id=session_id,
        )

    @staticmethod
    def securityChangeIdentity(workspace_id: str | None, intent: dict[str, JsonValue]) -> str:
        payload = {"workspaceId": workspace_id, "intent": intent}
        encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False,
                             separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def evaluateSecurityChange(
        self,
        context: AdmittedRequestContext,
        intent: dict[str, JsonValue],
        *, session: Session | None = None,
    ) -> ScopedAccessDecisionServerValue:
        kind = intent.get("kind")
        raw_scope = intent.get("scope")
        resource_id = raw_scope.get("resourceId") if isinstance(raw_scope, dict) else None
        action = f"security_{kind}_manage"
        try:
            identity = self.securityChangeIdentity(context.workspace_id, intent)
        except (TypeError, ValueError):
            identity = "unavailable"

        def result(category: AccessDecisionServerCategory) -> ScopedAccessDecisionServerValue:
            return ScopedAccessDecisionServerValue(
                context.account_id, context.workspace_id, "security_change",
                identity, action, category, None, None, (),
            )

        if (session is None or context.workspace_id is None or identity == "unavailable"
                or kind not in ("role", "binding", "policy")):
            return result(AccessDecisionServerCategory.UNAVAILABLE)
        try:
            if not isinstance(raw_scope, dict) or set(raw_scope) != {"kind", "resourceId"}:
                raise ValueError("Invalid security change scope")
            scope_kind = raw_scope["kind"]
            if scope_kind not in ("workspace", "project", "team", "item") or not isinstance(resource_id, str):
                raise ValueError("Invalid security change scope")
            scope = SecurityResourceScopeServerValue(
                context.workspace_id, cast(Literal["workspace", "project", "team", "item"], scope_kind), resource_id,
            )
            status = self._current_workspace_session(session, context, context.workspace_id)
            if status != AccessDecisionServerCategory.ALLOWED:
                return result(status)
            base = self.evaluate(scope, action, session=session, principal_id=context.account_id,
                                 resource_kind="security_configuration", resource_id=resource_id)
            if (base.principal_id != context.account_id or base.workspace_id != context.workspace_id
                    or base.resource_kind != "security_configuration" or base.resource_id != resource_id
                    or base.action != action or base.field is not None or base.relationship is not None or base.restrictions):
                return result(AccessDecisionServerCategory.UNAVAILABLE)
            if base.decision != AccessDecisionServerCategory.ALLOWED:
                return result(base.decision)

            operation = intent.get("operation")
            allowed_operations = {"role": {"create", "update", "delete"},
                                  "binding": {"assign", "remove"}, "policy": {"create", "update", "delete"}}
            if not isinstance(operation, str) or operation not in allowed_operations[cast(str, kind)]:
                raise ValueError("Invalid security change operation")

            roles, bindings, _groups, policies = self._security.policies(
                session, workspace_id=context.workspace_id, principal_id=context.account_id, scope=scope,
                scope_applies=lambda parent, target: self.policy_scope_applies(session, policy_scope=parent, requested_scope=target),
            )
            role_ids = {binding.role_id for binding in bindings}
            actor_roles = [role for role in roles if role.id in role_ids]
            if len(role_ids) != 1 or len(actor_roles) != 1:
                return result(AccessDecisionServerCategory.UNAVAILABLE)
            actor_role = actor_roles[0]
            all_roles, all_bindings, all_groups, all_policies = self._security.readWorkspaceSecurityFacts(
                session, workspace_id=context.workspace_id,
            )

            def canonical_id(value: JsonValue) -> str:
                if not isinstance(value, str) or not value or value != value.strip():
                    raise ValueError("Invalid security change identity")
                return value

            def delegated(capabilities: tuple[str, ...], business_role: str | None) -> AccessDecisionServerCategory:
                if business_role is not None:
                    try:
                        recognized = BusinessRoleServerId(business_role)
                    except ValueError:
                        return AccessDecisionServerCategory.UNAVAILABLE
                    if (recognized == BusinessRoleServerId.WORKSPACE_ADMINISTRATOR
                            and actor_role.recognized_business_role() != BusinessRoleServerId.WORKSPACE_ADMINISTRATOR):
                        return AccessDecisionServerCategory.DENIED
                if any(capability not in AUTHORIZATION_ACTION_RULES for capability in capabilities):
                    return AccessDecisionServerCategory.UNAVAILABLE
                if not set(capabilities).issubset(actor_role.capability_ids):
                    return AccessDecisionServerCategory.DENIED
                for policy in policies:
                    for capability in capabilities:
                        if policy_denies(policy.settings, action=capability, field=None, relationship=None):
                            return AccessDecisionServerCategory.DENIED
                        for key in ("deniedFields", "deniedRelationships"):
                            entries = policy.settings.get(key, [])
                            if isinstance(entries, list) and any(isinstance(entry, dict) and entry.get("action") == capability for entry in entries):
                                return AccessDecisionServerCategory.DENIED
                return AccessDecisionServerCategory.ALLOWED

            if kind == "role":
                keys = {"kind", "operation", "scope"}
                if operation != "create":
                    keys |= {"roleId", "revision"}
                    if type(intent.get("revision")) is not int or cast(int, intent["revision"]) < 0:
                        raise ValueError("Invalid role revision")
                    target_id = canonical_id(intent.get("roleId"))
                    existing = [role for role in all_roles if role.id == target_id]
                    if len(existing) != 1 or existing[0].scope != scope:
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                if operation != "delete":
                    keys |= {"name", "businessRoleId", "capabilityIds"}
                    name, business_role, values = intent.get("name"), intent.get("businessRoleId"), intent.get("capabilityIds")
                    if (not isinstance(name, str) or not name.strip() or not isinstance(values, list)
                            or not values or (business_role is not None and not isinstance(business_role, str))):
                        raise ValueError("Invalid role change")
                    capabilities = tuple(canonical_id(value) for value in values)
                    if len(set(capabilities)) != len(capabilities):
                        raise ValueError("Duplicate role capability")
                    grant = delegated(capabilities, business_role)
                    if grant != AccessDecisionServerCategory.ALLOWED:
                        return result(grant)
                if set(intent) != keys:
                    raise ValueError("Invalid role change fields")
            elif kind == "binding":
                if set(intent) != {"kind", "operation", "scope", "roleId", "principalKind", "principalId"}:
                    raise ValueError("Invalid binding change fields")
                role_id, principal_id = canonical_id(intent["roleId"]), canonical_id(intent["principalId"])
                principal_kind = intent["principalKind"]
                if principal_kind not in ("account", "security_group"):
                    raise ValueError("Invalid binding principal")
                selected = [role for role in all_roles if role.id == role_id]
                if len(selected) != 1 or not self._grant_scope_applies(session, selected[0].scope, scope):
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
                if principal_kind == "account":
                    accounts, memberships = self._identity.facts(session, workspace_id=context.workspace_id, account_id=principal_id)
                    if len(accounts) != 1 or len(memberships) != 1:
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                    if operation == "assign" and (not accounts[0].active or not memberships[0].active):
                        return result(AccessDecisionServerCategory.DENIED)
                elif not any(group.id == principal_id for group in all_groups):
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
                if operation == "assign":
                    grant = delegated(selected[0].capability_ids, selected[0].business_role_id)
                    if grant != AccessDecisionServerCategory.ALLOWED:
                        return result(grant)
                elif not any(b.role_id == role_id and b.principal_kind == principal_kind
                             and b.principal_id == principal_id and b.scope == scope for b in all_bindings):
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            else:
                keys = {"kind", "operation", "scope"}
                old_settings: dict[str, JsonValue] = {}
                if operation != "create":
                    keys |= {"policyId", "revision"}
                    if type(intent.get("revision")) is not int or cast(int, intent["revision"]) < 0:
                        raise ValueError("Invalid policy revision")
                    policy_id = canonical_id(intent.get("policyId"))
                    existing_policies = [policy for policy in all_policies if policy.id == policy_id]
                    if len(existing_policies) != 1 or existing_policies[0].scope != scope:
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                    old_settings = existing_policies[0].settings
                new_settings: dict[str, JsonValue] = {}
                if operation != "delete":
                    keys.add("settings")
                    candidate = intent.get("settings")
                    if not isinstance(candidate, dict):
                        raise ValueError("Invalid policy settings")
                    new_settings = candidate
                if set(intent) != keys:
                    raise ValueError("Invalid policy change fields")

                def entries(settings: dict[str, JsonValue]) -> set[tuple[str, str, str]]:
                    policy_denies(settings, action="", field=None, relationship=None)
                    found: set[tuple[str, str, str]] = set()
                    for capability in cast(list[str], settings.get("deniedCapabilities", [])):
                        found.add(("capability", capability, ""))
                    for key, target in (("deniedFields", "field"), ("deniedRelationships", "relationship")):
                        for entry in cast(list[dict[str, str]], settings.get(key, [])):
                            found.add((key, entry["action"], entry[target]))
                    return found

                released = entries(old_settings) - entries(new_settings)
                if any(action_id not in actor_role.capability_ids for _, action_id, _ in released):
                    return result(AccessDecisionServerCategory.DENIED)
            return result(AccessDecisionServerCategory.ALLOWED)
        except (ValueError, TypeError, KeyError):
            return result(AccessDecisionServerCategory.UNAVAILABLE)

    def productOwnerEligibility(
        self, session: Session, *, workspace_id: str, product_id: str, account_id: str,
    ) -> AccessDecisionServerCategory:
        """Assess candidate facts without granting ownership or disclosure."""
        try:
            scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            if self._product.readProduct(session, workspace_id=workspace_id, product_id=product_id) is None:
                return AccessDecisionServerCategory.UNAVAILABLE
            accounts, memberships = self._identity.facts(session, workspace_id=workspace_id, account_id=account_id)
            if not accounts and not memberships:
                return AccessDecisionServerCategory.DENIED
            if (len(accounts) != 1 or len(memberships) != 1 or accounts[0].id != account_id
                    or memberships[0].account_id != account_id or memberships[0].workspace_id != workspace_id):
                return AccessDecisionServerCategory.UNAVAILABLE
            if not accounts[0].active or not memberships[0].active:
                return AccessDecisionServerCategory.DENIED
            roles, bindings, _groups, policies = self._security.policies(
                session, workspace_id=workspace_id, principal_id=account_id, scope=scope,
                scope_applies=lambda parent, target: self.policy_scope_applies(
                    session, policy_scope=parent, requested_scope=target),
            )
            role_ids = {binding.role_id for binding in bindings}
            if len(role_ids) > 1 or not role_ids.issubset({role.id for role in roles}):
                return AccessDecisionServerCategory.UNAVAILABLE
            if not role_ids:
                return AccessDecisionServerCategory.DENIED
            role = next(role for role in roles if role.id in role_ids)
            if (role.recognized_business_role() != BusinessRoleServerId.PRODUCT_OWNER
                    or not self._grant_scope_applies(session, role.scope, scope)
                    or not any(self._grant_scope_applies(session, binding.scope, scope)
                               for binding in bindings if binding.role_id == role.id)
                    or any(policy_denies(policy.settings, action="product_read", field=None, relationship=None)
                           for policy in policies)):
                return AccessDecisionServerCategory.DENIED
            return AccessDecisionServerCategory.ALLOWED
        except (ValueError, TypeError):
            return AccessDecisionServerCategory.UNAVAILABLE

    def authorizeInspection(
        self,
        context: AdmittedRequestContext,
        mode: str,
        principal_id: str | None,
        resource: SecurityResourceScopeServerValue | None,
        action: str | None,
        *, session: Session | None = None,
        resource_kind: str | None = None, resource_id: str | None = None,
        field: str | None = None, relationship: str | None = None,
    ) -> ScopedAccessDecisionServerValue:
        if session is None:
            return ScopedAccessDecisionServerValue(
                context.account_id, context.workspace_id, "security_inspection", "unavailable",
                f"security_{mode}", AccessDecisionServerCategory.UNAVAILABLE, None, None, (),
            )
        if resource is not None and resource_kind is None and mode != "candidates":
            if resource.kind == "item":
                try:
                    resource_kind = self._product.readSecurityItemRelationships(
                        session, workspace_id=resource.workspace_id, item_id=resource.resource_id,
                    ).kind
                except ValueError:
                    resource_kind = None
            else:
                resource_kind = resource.kind
            resource_id = resource.resource_id if resource_id is None else resource_id
        return self.authorizeInspectionInSession(
            context, mode, principal_id, resource, action, session=session,
            resource_kind=resource_kind, resource_id=resource_id, field=field, relationship=relationship,
        )

    @staticmethod
    def inspectionSelectionIdentity(
        *, mode: str, principal_id: str | None, resource: SecurityResourceScopeServerValue,
        action: str | None, resource_kind: str | None, resource_id: str | None,
        field: str | None, relationship: str | None,
    ) -> str:
        selection = {"mode": mode, "principalId": principal_id, "workspaceId": resource.workspace_id,
                     "scopeKind": resource.kind, "scopeId": resource.resource_id, "action": action,
                     "resourceKind": resource_kind, "resourceId": resource_id,
                     "field": field, "relationship": relationship}
        return hashlib.sha256(json.dumps(selection, ensure_ascii=False, sort_keys=True,
                                         separators=(",", ":")).encode("utf-8")).hexdigest()

    def authorizeInspectionCandidates(
        self, context: AdmittedRequestContext, mode: str,
        selection: dict[str, JsonValue], resource: SecurityResourceScopeServerValue | None,
        *, session: Session,
    ) -> ScopedAccessDecisionServerValue:
        """Authorize candidate disclosure for the exact partial selection."""
        if resource is None and context.workspace_id is not None:
            resource = SecurityResourceScopeServerValue(context.workspace_id, "workspace", context.workspace_id)
        snapshot = {"mode": mode, "selection": selection,
                    "workspaceId": context.workspace_id,
                    "scopeKind": resource.kind if resource else None,
                    "scopeId": resource.resource_id if resource else None}
        try:
            identity = hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False, allow_nan=False,
                                                 separators=(",", ":")).encode("utf-8")).hexdigest()
        except (TypeError, ValueError):
            identity = "unavailable"

        def result(category: AccessDecisionServerCategory) -> ScopedAccessDecisionServerValue:
            return ScopedAccessDecisionServerValue(context.account_id, context.workspace_id,
                "security_inspection_candidates", identity, "security_candidates", category, None, None, ())

        if (resource is None or context.workspace_id is None or resource.workspace_id != context.workspace_id
                or mode not in ("inspect", "simulate") or identity == "unavailable"
                or set(selection) - {"principalId", "resourceKind", "resourceId", "action", "field", "relationship"}):
            return result(AccessDecisionServerCategory.UNAVAILABLE)
        for key, value in selection.items():
            if value is None and key in ("field", "relationship"):
                continue
            if not isinstance(value, str) or not value or value != value.strip():
                return result(AccessDecisionServerCategory.UNAVAILABLE)
        try:
            status = self._current_workspace_session(session, context, context.workspace_id)
            if status != AccessDecisionServerCategory.ALLOWED:
                return result(status)
            access = self.evaluate(resource, "security_candidates", session=session, principal_id=context.account_id,
                                   resource_kind="security_configuration", resource_id=resource.resource_id)
            if (access.principal_id != context.account_id or access.workspace_id != context.workspace_id
                    or access.resource_kind != "security_configuration" or access.resource_id != resource.resource_id
                    or access.action != "security_candidates" or access.field is not None
                    or access.relationship is not None or access.restrictions):
                return result(AccessDecisionServerCategory.UNAVAILABLE)
            if access.decision != AccessDecisionServerCategory.ALLOWED:
                return result(access.decision)
            selected_action = selection.get("action")
            selected_kind = selection.get("resourceKind")
            selected_id = selection.get("resourceId")
            if selected_action is not None:
                rule = AUTHORIZATION_ACTION_RULES.get(cast(str, selected_action))
                if (rule is None or resource.kind not in rule.scope_kinds
                        or (selected_kind is not None and selected_kind not in rule.resource_kinds)
                        or (selection.get("field") is not None and selection["field"] not in rule.fields)
                        or (selection.get("relationship") is not None and selection["relationship"] not in rule.relationships)):
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            selected_principal = selection.get("principalId")
            if selected_principal is not None:
                accounts, memberships = self._identity.facts(session, workspace_id=context.workspace_id,
                                                              account_id=cast(str, selected_principal))
                if len(accounts) != 1 or len(memberships) != 1:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            if selected_kind is not None and selected_id is not None:
                if selected_kind in ("project", "team"):
                    if resource.kind not in ("workspace", selected_kind) or (
                        resource.kind == selected_kind and selected_id != resource.resource_id
                    ):
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                    if selected_kind == "project":
                        self._project_team(session, context.workspace_id, cast(str, selected_id))
                    else:
                        self._require_team(session, context.workspace_id, cast(str, selected_id))
                elif selected_kind in ("initiative", "epic", "story", "task"):
                    item = self._product.readSecurityItemRelationships(session, workspace_id=context.workspace_id,
                                                                        item_id=cast(str, selected_id))
                    if (item.kind != selected_kind or (resource.kind == "item" and resource.resource_id != selected_id)
                            or (resource.kind == "project" and resource.resource_id not in item.project_ids)):
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                elif selected_kind == "sprint":
                    if resource.kind != "project":
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                    try:
                        self._sprints.readCapacitySprint(session, workspace_id=context.workspace_id,
                                                         project_id=resource.resource_id, sprint_id=cast(str, selected_id))
                    except NoResultFound:
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                elif selected_kind == "product":
                    if resource.kind != "workspace" or self._product.readProduct(session, workspace_id=context.workspace_id, product_id=cast(str, selected_id)) is None:
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                elif selected_kind == "persona":
                    if resource.kind != "workspace" or self._product.readPersonaProductId(session, workspace_id=context.workspace_id, persona_id=cast(str, selected_id)) is None:
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                elif selected_kind in ("workspace", "audit"):
                    if resource.kind != "workspace" or selected_id != context.workspace_id:
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                elif selected_kind in ("account", "personal_arrangement"):
                    accounts, memberships = self._identity.facts(session, workspace_id=context.workspace_id,
                                                                  account_id=cast(str, selected_id))
                    if len(accounts) != 1 or len(memberships) != 1:
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                elif selected_kind == "account_session":
                    if self._identity.readSessionById(session, workspace_id=context.workspace_id,
                                                       session_id=cast(str, selected_id)) is None:
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                elif selected_kind == "availability_period":
                    if resource.kind != "workspace" or self._capacity.readAvailabilityPeriod(
                        session, workspace_id=context.workspace_id, period_id=cast(str, selected_id),
                    ) is None:
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                elif selected_kind == "allocation":
                    if resource.kind != "team" or self._capacity.readAllocation(session, AllocationReadScope(
                        workspace_id=context.workspace_id, team_id=resource.resource_id,
                        allocation_id=cast(str, selected_id), start_date=date.min, end_date=date.max,
                    )) is None:
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                elif selected_kind == "security_review":
                    review = self._security.readReview(session, workspace_id=context.workspace_id, review_id=cast(str, selected_id))
                    if review is None or review.intent.get("scope") != {"kind": resource.kind, "resourceId": resource.resource_id}:
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                elif selected_kind == "security_configuration":
                    if selected_id != resource.resource_id:
                        return result(AccessDecisionServerCategory.UNAVAILABLE)
                else:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            return result(AccessDecisionServerCategory.ALLOWED)
        except (ValueError, TypeError):
            return result(AccessDecisionServerCategory.UNAVAILABLE)

    def authorizeInspectionInSession(
        self, context: AdmittedRequestContext, mode: str, principal_id: str | None,
        resource: SecurityResourceScopeServerValue | None, action: str | None,
        *, session: Session, resource_kind: str | None, resource_id: str | None,
        field: str | None = None, relationship: str | None = None,
    ) -> ScopedAccessDecisionServerValue:
        """Authorize the requester for exactly this selection, not the selected principal."""
        decision_action = {"candidates": "security_candidates", "inspect": "security_inspect",
                           "simulate": "security_simulate"}.get(mode, "security_unavailable")
        scope = resource
        if scope is None and context.workspace_id is not None and mode == "candidates":
            scope = SecurityResourceScopeServerValue(context.workspace_id, "workspace", context.workspace_id)
        identity = (self.inspectionSelectionIdentity(
            mode=mode, principal_id=principal_id, resource=scope, action=action,
            resource_kind=resource_kind, resource_id=resource_id, field=field, relationship=relationship,
        ) if scope is not None else "unavailable")

        def result(category: AccessDecisionServerCategory) -> ScopedAccessDecisionServerValue:
            return ScopedAccessDecisionServerValue(
                context.account_id, context.workspace_id, "security_inspection", identity,
                decision_action, category, None, None, (),
            )

        if (scope is None or context.workspace_id is None or scope.workspace_id != context.workspace_id
                or mode not in ("candidates", "inspect", "simulate")):
            return result(AccessDecisionServerCategory.UNAVAILABLE)
        try:
            current = self._current_workspace_session(session, context, context.workspace_id)
            if current != AccessDecisionServerCategory.ALLOWED:
                return result(current)
            requester = self.evaluate(scope, decision_action, session=session, principal_id=context.account_id,
                                      resource_kind="security_configuration", resource_id=scope.resource_id)
            if (requester.principal_id != context.account_id or requester.workspace_id != context.workspace_id
                    or requester.resource_kind != "security_configuration" or requester.resource_id != scope.resource_id
                    or requester.action != decision_action or requester.field is not None
                    or requester.relationship is not None or requester.restrictions):
                return result(AccessDecisionServerCategory.UNAVAILABLE)
            if requester.decision != AccessDecisionServerCategory.ALLOWED:
                return result(requester.decision)
            if mode == "candidates":
                if any(value is not None for value in (principal_id, action, resource_kind, resource_id, field, relationship)):
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
                return result(AccessDecisionServerCategory.ALLOWED)
            if any(not isinstance(value, str) or not value or value != value.strip()
                   for value in (principal_id, action, resource_kind, resource_id)):
                return result(AccessDecisionServerCategory.UNAVAILABLE)
            assert isinstance(action, str) and isinstance(resource_kind, str) and isinstance(resource_id, str)
            rule = AUTHORIZATION_ACTION_RULES.get(action)
            if (rule is None or scope.kind not in rule.scope_kinds or resource_kind not in rule.resource_kinds
                    or (field is not None and field not in rule.fields)
                    or (relationship is not None and relationship not in rule.relationships)):
                return result(AccessDecisionServerCategory.UNAVAILABLE)
            if resource_kind in ("workspace", "audit"):
                if scope.kind != "workspace" or resource_id != context.workspace_id:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            elif resource_kind in ("project", "team"):
                if scope.kind not in ("workspace", resource_kind) or (
                    scope.kind == resource_kind and resource_id != scope.resource_id
                ):
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
                if resource_kind == "project":
                    self._project_team(session, context.workspace_id, resource_id)
                else:
                    self._require_team(session, context.workspace_id, resource_id)
            elif resource_kind == "sprint":
                if scope.kind != "project":
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
                try:
                    self._sprints.readCapacitySprint(session, workspace_id=context.workspace_id,
                                                     project_id=scope.resource_id, sprint_id=resource_id)
                except NoResultFound:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            elif resource_kind in ("initiative", "epic", "story", "task"):
                item = self._product.readSecurityItemRelationships(session, workspace_id=context.workspace_id, item_id=resource_id)
                if (item.kind != resource_kind or (scope.kind == "item" and scope.resource_id != resource_id)
                        or (scope.kind == "project" and scope.resource_id not in item.project_ids)):
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            elif resource_kind == "product":
                if scope.kind != "workspace" or self._product.readProduct(session, workspace_id=context.workspace_id, product_id=resource_id) is None:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            elif resource_kind == "persona":
                if scope.kind != "workspace" or self._product.readPersonaProductId(session, workspace_id=context.workspace_id, persona_id=resource_id) is None:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            elif resource_kind == "security_configuration":
                if resource_id != scope.resource_id:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            elif resource_kind in ("account", "personal_arrangement"):
                accounts, memberships = self._identity.facts(session, workspace_id=context.workspace_id, account_id=resource_id)
                if len(accounts) != 1 or len(memberships) != 1:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            elif resource_kind == "account_session":
                if self._identity.readSessionById(session, workspace_id=context.workspace_id, session_id=resource_id) is None:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            elif resource_kind == "availability_period":
                if scope.kind != "workspace" or self._capacity.readAvailabilityPeriod(
                    session, workspace_id=context.workspace_id, period_id=resource_id,
                ) is None:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            elif resource_kind == "allocation":
                if scope.kind != "team" or self._capacity.readAllocation(session, AllocationReadScope(
                    workspace_id=context.workspace_id, team_id=scope.resource_id, allocation_id=resource_id,
                    start_date=date.min, end_date=date.max,
                )) is None:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            elif resource_kind == "security_review":
                review = self._security.readReview(session, workspace_id=context.workspace_id, review_id=resource_id)
                if review is None or review.intent.get("scope") != {"kind": scope.kind, "resourceId": scope.resource_id}:
                    return result(AccessDecisionServerCategory.UNAVAILABLE)
            else:
                return result(AccessDecisionServerCategory.UNAVAILABLE)
            return result(AccessDecisionServerCategory.ALLOWED)
        except (ValueError, TypeError):
            return result(AccessDecisionServerCategory.UNAVAILABLE)


# 
