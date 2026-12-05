from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Annotated, Literal, TypeAlias, cast

from fastapi import Depends, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.concurrency import run_in_threadpool
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.contracts.operational_policies import administration_invalidation_cues
from backend.domain.categories import AccessDecisionServerCategory
from backend.domain.identity import AccountIdentityServerRecord, RecoveryChallengeServerRecord
from backend.api.account_session_controller import AccountSessionController
from backend.domain.participation import (
    DeliveryTeamParticipationServerRecord,
    ProjectDeliveryAssociationServerRecord,
)
from backend.domain.product import OwnedProductPlanningServerRecord
from backend.contracts.json_values import JsonValue
from backend.domain.security import (
    AdministrativeAuditEvidenceServerRecord,
    SecurityResourceScopeServerValue,
)
from backend.persistence.identity_and_workspace_membership_data_access_manager import (
    IdentityAndWorkspaceMembershipDataAccessManager,
)
from backend.persistence.live_invalidation_outbox_data_access_manager import (
    InvalidationCueInput,
    LiveInvalidationOutboxDataAccessManager,
)
from backend.persistence.product_hierarchy_and_ownership_data_access_manager import ProductHierarchyAndOwnershipDataAccessManager
from backend.persistence.project_and_team_participation_data_access_manager import ProjectAndTeamParticipationDataAccessManager
from backend.persistence.security_configuration_and_audit_data_access_manager import (
    SecurityConfigurationAndAuditDataAccessManager,
)
from backend.persistence.sql_alchemy_persistence_boundary import (
    SqlAlchemyPersistenceBoundary,
)
from backend.services.authorization_decision_producer import AuthorizationDecisionProducer

__all__ = ["AccountAdministrationController"]


def _nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("Value must not be blank")
    return value


_NonBlank = Annotated[str, AfterValidator(_nonblank)]
_Revision = Annotated[int, Field(ge=0)]


class _TransportModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class InvitationTransportRequest(_TransportModel):
    email: _NonBlank

    @field_validator("email")
    @classmethod
    def valid_email(cls, value: str) -> str:
        from email.headerregistry import Address
        from email.errors import MessageError
        try:
            address = Address(addr_spec=value)
        except (ValueError, MessageError) as exc:
            raise ValueError("Invalid email address") from exc
        if value != value.strip() or not address.username or not address.domain or address.addr_spec != value:
            raise ValueError("Invalid email address")
        return value


class ProductCreateAdministrationChange(_TransportModel):
    operation: Literal["product_create"]
    name: _NonBlank
    goal: str
    summary: str


class ProductEditFields(_TransportModel):
    name: _NonBlank | None = None
    goal: str | None = None
    summary: str | None = None

    @field_validator("name", "goal", "summary", mode="before")
    @classmethod
    def reject_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("A supplied field must not be null")
        return value

    @model_validator(mode="after")
    def require_fields(self) -> ProductEditFields:
        if not self.model_fields_set:
            raise ValueError("At least one Product field is required")
        return self


class ProductEditAdministrationChange(_TransportModel):
    operation: Literal["product_edit"]
    productId: _NonBlank
    revision: _Revision
    fields: ProductEditFields


class ProductArchiveAdministrationChange(_TransportModel):
    operation: Literal["product_archive"]
    productId: _NonBlank
    revision: _Revision


class ProductOwnerAddAdministrationChange(_TransportModel):
    operation: Literal["product_owner_add"]
    productId: _NonBlank
    accountId: _NonBlank
    revision: _Revision
    candidateRevision: _Revision


class ProductOwnerRemoveAdministrationChange(_TransportModel):
    operation: Literal["product_owner_remove"]
    productId: _NonBlank
    accountId: _NonBlank
    revision: _Revision
    associationId: _NonBlank
    associationRevision: _Revision


class ProjectCreateAdministrationChange(_TransportModel):
    operation: Literal["project_create"]
    name: _NonBlank
    projectKey: _NonBlank
    productId: _NonBlank
    teamId: _NonBlank


class ProjectEditFields(_TransportModel):
    name: _NonBlank | None = None
    projectKey: _NonBlank | None = None
    productId: _NonBlank | None = None

    @field_validator("name", "projectKey", "productId", mode="before")
    @classmethod
    def reject_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("A supplied field must not be null")
        return value

    @model_validator(mode="after")
    def require_fields(self) -> ProjectEditFields:
        if not self.model_fields_set:
            raise ValueError("At least one Project field is required")
        return self


class ProjectEditAdministrationChange(_TransportModel):
    operation: Literal["project_edit"]
    projectId: _NonBlank
    revision: _Revision
    fields: ProjectEditFields


class ProjectTeamReplaceAdministrationChange(_TransportModel):
    operation: Literal["project_team_replace"]
    projectId: _NonBlank
    teamId: _NonBlank
    revision: _Revision
    teamRevision: _Revision


class TeamCreateAdministrationChange(_TransportModel):
    operation: Literal["team_create"]
    name: _NonBlank


class TeamEditAdministrationChange(_TransportModel):
    operation: Literal["team_edit"]
    teamId: _NonBlank
    revision: _Revision
    name: _NonBlank


class TeamMemberAddAdministrationChange(_TransportModel):
    operation: Literal["team_member_add"]
    teamId: _NonBlank
    accountId: _NonBlank
    revision: _Revision
    candidateRevision: _Revision


class TeamMemberRemoveAdministrationChange(_TransportModel):
    operation: Literal["team_member_remove"]
    teamId: _NonBlank
    accountId: _NonBlank
    revision: _Revision


AdministrationChangeTransportRequest: TypeAlias = Annotated[
    ProductCreateAdministrationChange
    | ProductEditAdministrationChange
    | ProductArchiveAdministrationChange
    | ProductOwnerAddAdministrationChange
    | ProductOwnerRemoveAdministrationChange
    | ProjectCreateAdministrationChange
    | ProjectEditAdministrationChange
    | ProjectTeamReplaceAdministrationChange
    | TeamCreateAdministrationChange
    | TeamEditAdministrationChange
    | TeamMemberAddAdministrationChange
    | TeamMemberRemoveAdministrationChange,
    Field(discriminator="operation"),
]

_AdministrationOperation: TypeAlias = Literal[
    "product_create",
    "product_edit",
    "product_archive",
    "product_owner_add",
    "product_owner_remove",
    "project_create",
    "project_edit",
    "project_team_replace",
    "team_create",
    "team_edit",
    "team_member_add",
    "team_member_remove",
]


class AdministrationChangeTransportResponse(_TransportModel):
    operation: _AdministrationOperation
    workspaceId: str
    productId: str | None
    productRevision: int | None
    projectId: str | None
    projectRevision: int | None
    teamId: str | None
    teamRevision: int | None
    accountId: str | None
    accountRevision: int | None
    ownerAssociationId: str | None
    ownerAssociationRevision: int | None
    previousProductId: str | None
    previousTeamId: str | None
    replacementTeamId: str | None
    changedFields: dict[str, str | bool]
    confirmedFields: dict[str, str | bool]
    auditEventId: str


class DeactivationTransportRequest(_TransportModel):
    revision: _Revision


class DeactivationTransportResponse(_TransportModel):
    accountId: str
    active: bool
    revision: int


@dataclass(frozen=True)
class CommittedAdministrationChange:
    operation: _AdministrationOperation
    workspace_id: str
    product: OwnedProductPlanningServerRecord | None
    project: ProjectDeliveryAssociationServerRecord | None
    team: DeliveryTeamParticipationServerRecord | None
    account: AccountIdentityServerRecord | None
    previous_team_id: str | None
    changed_fields: dict[str, str | bool]
    audit_event_id: str
    owner_association_id: str | None = None
    owner_association_revision: int | None = None
    previous_product_id: str | None = None


@dataclass(frozen=True)
class ProductRecordChange:
    operation: Literal["product_create", "product_edit", "product_archive"]
    product: OwnedProductPlanningServerRecord
    expected_revision: int | None
    changed_fields: dict[str, str | bool]


@dataclass(frozen=True)
class ProductOwnerChange:
    operation: Literal["product_owner_add", "product_owner_remove"]
    workspace_id: str
    product_id: str
    account_id: str
    expected_revision: int
    candidate_revision: int | None
    association_id: str | None = None
    association_revision: int | None = None


ProductAdministrationChange: TypeAlias = ProductRecordChange | ProductOwnerChange


@dataclass(frozen=True)
class ProductAdministrationResult:
    operation: Literal[
        "product_create", "product_edit", "product_archive", "product_owner_add", "product_owner_remove"
    ]
    product: OwnedProductPlanningServerRecord
    account_id: str | None
    association_id: str | None
    association_revision: int | None
    changed_fields: dict[str, str | bool]


@dataclass(frozen=True)
class ParticipationProjectChange:
    operation: Literal["project_create", "project_edit", "project_team_replace"]
    project: ProjectDeliveryAssociationServerRecord
    expected_revision: int | None
    replacement_team_revision: int | None = None


@dataclass(frozen=True)
class ParticipationTeamChange:
    operation: Literal["team_create", "team_edit"]
    team: DeliveryTeamParticipationServerRecord
    expected_revision: int | None


@dataclass(frozen=True)
class ParticipationMembershipChange:
    operation: Literal["team_member_add", "team_member_remove"]
    workspace_id: str
    team_id: str
    account_id: str
    expected_revision: int
    candidate_revision: int | None = None


ParticipationChange: TypeAlias = (
    ParticipationProjectChange | ParticipationTeamChange | ParticipationMembershipChange
)


@dataclass(frozen=True)
class ParticipationProjectResult:
    operation: Literal["project_create", "project_edit", "project_team_replace"]
    project: ProjectDeliveryAssociationServerRecord
    previous_team_id: str | None
    changed_fields: dict[str, str | bool]
    previous_product_id: str | None = None


@dataclass(frozen=True)
class ParticipationTeamResult:
    operation: Literal["team_create", "team_edit", "team_member_add", "team_member_remove"]
    team: DeliveryTeamParticipationServerRecord
    account_id: str | None
    changed_fields: dict[str, str | bool]


ParticipationChangeResult: TypeAlias = ParticipationProjectResult | ParticipationTeamResult


# Pydantic supports Annotated discriminated unions; its type signature accepts
# only class objects, which does not describe this runtime-supported input.
_AdministrationChangeAdapter: TypeAdapter[AdministrationChangeTransportRequest] = TypeAdapter(
    AdministrationChangeTransportRequest  # type: ignore[arg-type]
)


async def _protected_context(request: Request) -> AdmittedRequestContext:
    # The registry binds these handlers as methods of the controller instance.
    endpoint = request.scope["endpoint"]
    controller = getattr(endpoint, "__self__", None)
    if not isinstance(controller, AccountAdministrationController):
        raise RuntimeError("Administration handler is not bound to its controller")
    return await controller._protected_request.protectedRequest(request)


def _require_workspace(
    context: AdmittedRequestContext, workspace_id: str
) -> None:
    if context.workspace_id != workspace_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Conflicting workspace context",
        )


class AccountAdministrationController:
    def __init__(
        self,
        persistence: SqlAlchemyPersistenceBoundary,
        protected_request: FastApiProtectedRequestDependency,
        account_session: AccountSessionController,
    ) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._account_session = account_session
        self._identity = IdentityAndWorkspaceMembershipDataAccessManager()
        self._authorization = AuthorizationDecisionProducer()
        self._audit = SecurityConfigurationAndAuditDataAccessManager()
        self._outbox = LiveInvalidationOutboxDataAccessManager()

    def _recheck_actor(
        self,
        db: Session,
        workspace_id: str,
        context: AdmittedRequestContext,
    ) -> None:
        sessions = self._identity.readSessions(
            db, account_id=context.account_id, workspace_id=workspace_id
        )
        current_session = next(
            (item for item in sessions if item.id == context.session_id), None
        )
        if (
            current_session is None
            or current_session.account_id != context.account_id
            or current_session.originating_attempt_id != context.originating_attempt_id
            or current_session.revoked
            or current_session.expires_at_utc <= datetime.now(timezone.utc)
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required",
            )

        accounts, memberships = self._identity.facts(
            db, workspace_id=workspace_id, account_id=context.account_id
        )
        if (len(accounts) != 1 or len(memberships) != 1
                or accounts[0].id != context.account_id or memberships[0].account_id != context.account_id
                or memberships[0].workspace_id != workspace_id):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Workspace membership required",
            )
        if not accounts[0].active or not memberships[0].active:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Workspace membership required",
            )

    async def change(
        self,
        workspace_id: str,
        intent: AdministrationChangeTransportRequest,
        context: AdmittedRequestContext = Depends(_protected_context),
    ) -> AdministrationChangeTransportResponse:
        return await self.applyChange(context, workspace_id, intent)

    async def applyChange(
        self,
        context: AdmittedRequestContext,
        workspace_id: str,
        intent: AdministrationChangeTransportRequest,
    ) -> AdministrationChangeTransportResponse:
        _require_workspace(context, workspace_id)

        def operation(db: Session) -> CommittedAdministrationChange:
            self._recheck_actor(db, workspace_id, context)
            return self._apply_administration_change(db, context, workspace_id, intent)

        try:
            committed = await run_in_threadpool(self._persistence.runTransaction, operation)
        except (LookupError, IntegrityError) as exc:
            raise HTTPException(status_code=409, detail="Administration change conflict") from exc
        return self.confirmChange(committed, intent)

    def _apply_administration_change(
        self, db: Session, context: AdmittedRequestContext, workspace_id: str,
        intent: AdministrationChangeTransportRequest,
    ) -> CommittedAdministrationChange:
        product_manager = self._persistence.participants["product"]
        participation = self._persistence.participants["participation"]
        if (not isinstance(product_manager, ProductHierarchyAndOwnershipDataAccessManager)
                or not isinstance(participation, ProjectAndTeamParticipationDataAccessManager)):
            raise RuntimeError("Invalid administration persistence participant")
        op = intent.operation
        for field in ("productId", "projectId", "teamId", "accountId", "associationId"):
            value = getattr(intent, field, None)
            if value is not None and (not value or value != value.strip()):
                raise HTTPException(status_code=422, detail="Invalid administration identity")
        for field in ("revision", "candidateRevision", "associationRevision", "teamRevision"):
            value = getattr(intent, field, None)
            if value is not None and value > (1 << 53) - 1:
                raise HTTPException(status_code=422, detail="Invalid administration revision")
        if hasattr(intent, "revision") and getattr(intent, "revision") >= (1 << 53) - 1:
            raise HTTPException(status_code=422, detail="Administration revision cannot be incremented")
        workspace_scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)

        def require(scope: SecurityResourceScopeServerValue, action: str, kind: str, target: str,
                    field: str | None = None, relationship: str | None = None) -> None:
            result = self._authorization.evaluate(scope, action, session=db, principal_id=context.account_id,
                resource_kind=kind, resource_id=target, field=field, relationship=relationship)
            if (result.principal_id != context.account_id or result.workspace_id != workspace_id
                    or result.resource_kind != kind or result.resource_id != target or result.action != action
                    or result.field != field or result.relationship != relationship or result.restrictions):
                raise HTTPException(status_code=503, detail="Administration authorization unavailable")
            if result.decision == AccessDecisionServerCategory.DENIED:
                raise HTTPException(status_code=403, detail="Administration change denied")
            if result.decision != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(status_code=503, detail="Administration authorization unavailable")

        def product_record(product_id: str) -> OwnedProductPlanningServerRecord:
            current = product_manager.readAdministrationProduct(db, workspace_id=workspace_id, product_id=product_id)
            if current is None:
                raise LookupError("Product not found")
            return current

        def project_record(project_id: str) -> ProjectDeliveryAssociationServerRecord:
            facts = participation.reads(db, workspace_id=workspace_id, project_id=project_id)
            if len(facts.projects) != 1 or facts.unassociated_projects:
                raise LookupError("Project not found or association unavailable")
            return facts.projects[0]

        def team_record(team_id: str) -> DeliveryTeamParticipationServerRecord:
            facts = participation.reads(db, workspace_id=workspace_id, team_id=team_id)
            if len(facts.teams) != 1:
                raise LookupError("Team not found")
            return facts.teams[0]

        def account_record(account_id: str) -> AccountIdentityServerRecord:
            accounts, memberships = self._identity.facts(db, workspace_id=workspace_id, account_id=account_id)
            if len(accounts) != 1 or len(memberships) != 1:
                raise LookupError("Workspace account not found")
            return accounts[0]

        def owner_candidate(product_id: str, account_id: str, expected_revision: int) -> AccountIdentityServerRecord:
            accounts, memberships = self._identity.facts(db, workspace_id=workspace_id, account_id=account_id)
            if (len(accounts) != 1 or len(memberships) != 1 or not accounts[0].active
                    or not memberships[0].active or accounts[0].revision != expected_revision):
                raise LookupError("Product owner candidate changed")
            eligibility = self._authorization.productOwnerEligibility(
                db, workspace_id=workspace_id, product_id=product_id, account_id=account_id,
            )
            if eligibility == AccessDecisionServerCategory.UNAVAILABLE:
                raise HTTPException(status_code=503, detail="Product owner eligibility unavailable")
            if eligibility != AccessDecisionServerCategory.ALLOWED:
                raise LookupError("Product owner candidate is not eligible")
            return accounts[0]

        product_result: ProductAdministrationResult | None = None
        participation_result: ParticipationChangeResult | None = None
        account: AccountIdentityServerRecord | None = None
        if isinstance(intent, ProductCreateAdministrationChange):
            require(workspace_scope, op, "workspace", workspace_id)
            for field in ("name", "goal", "summary"):
                require(workspace_scope, op, "workspace", workspace_id, field=field)
            fields: dict[str, str | bool] = {"name": intent.name, "goal": intent.goal, "summary": intent.summary}
            record = OwnedProductPlanningServerRecord(str(uuid.uuid4()), workspace_id, intent.name, intent.goal,
                                                       intent.summary, False, (), 0)
            product_result = product_manager.applyAdministrationChange(db, change=ProductRecordChange(intent.operation, record, None, fields))
        elif isinstance(intent, (ProductEditAdministrationChange, ProductArchiveAdministrationChange,
                                 ProductOwnerAddAdministrationChange, ProductOwnerRemoveAdministrationChange)):
            require(workspace_scope, op, "product", intent.productId)
            current_product = product_record(intent.productId)
            if isinstance(intent, ProductEditAdministrationChange):
                edit_fields = cast(dict[str, str], intent.fields.model_dump(exclude_unset=True))
                for field in edit_fields:
                    require(workspace_scope, op, "product", intent.productId, field=field)
                change: ProductAdministrationChange = ProductRecordChange(intent.operation, replace(
                    current_product, name=edit_fields.get("name", current_product.name),
                    goal=edit_fields.get("goal", current_product.goal), summary=edit_fields.get("summary", current_product.summary),
                ), intent.revision, dict(edit_fields))
            elif isinstance(intent, ProductArchiveAdministrationChange):
                if current_product.archived:
                    raise LookupError("Product is already archived")
                change = ProductRecordChange(intent.operation, replace(current_product, archived=True), intent.revision, {"archived": True})
            else:
                require(workspace_scope, op, "product", intent.productId, relationship="owner")
                if isinstance(intent, ProductOwnerAddAdministrationChange):
                    account = owner_candidate(intent.productId, intent.accountId, intent.candidateRevision)
                    change = ProductOwnerChange(intent.operation, workspace_id, intent.productId, intent.accountId,
                                                intent.revision, intent.candidateRevision)
                else:
                    account = account_record(intent.accountId)
                    change = ProductOwnerChange(intent.operation, workspace_id, intent.productId, intent.accountId,
                                                intent.revision, None, intent.associationId, intent.associationRevision)
            product_result = product_manager.applyAdministrationChange(db, change=change)
        elif isinstance(intent, ProjectCreateAdministrationChange):
            require(workspace_scope, op, "workspace", workspace_id)
            for field in ("name", "projectKey", "productId"):
                require(workspace_scope, op, "workspace", workspace_id, field=field)
            require(workspace_scope, op, "workspace", workspace_id, relationship="team")
            require(workspace_scope, "administration_product_read", "product", intent.productId, field="id")
            require(SecurityResourceScopeServerValue(workspace_id, "team", intent.teamId), "team_read", "team", intent.teamId)
            product_record(intent.productId)
            team_record(intent.teamId)
            project = ProjectDeliveryAssociationServerRecord(str(uuid.uuid4()), workspace_id, intent.productId,
                intent.teamId, intent.projectKey, intent.name, 0)
            participation_result = participation.applyAdministrationChange(db, change=ParticipationProjectChange(intent.operation, project, None))
        elif isinstance(intent, (ProjectEditAdministrationChange, ProjectTeamReplaceAdministrationChange)):
            project_scope = SecurityResourceScopeServerValue(workspace_id, "project", intent.projectId)
            require(project_scope, op, "project", intent.projectId)
            current_project = project_record(intent.projectId)
            if isinstance(intent, ProjectEditAdministrationChange):
                raw_fields = intent.fields.model_dump(exclude_unset=True)
                for field in raw_fields:
                    require(project_scope, op, "project", intent.projectId, field=field)
                if "productId" in raw_fields:
                    if raw_fields["productId"] != raw_fields["productId"].strip():
                        raise HTTPException(status_code=422, detail="Invalid Product identity")
                    require(workspace_scope, "administration_product_read", "product", raw_fields["productId"], field="id")
                    product_record(raw_fields["productId"])
                renamed = { {"projectKey": "project_key", "productId": "product_id"}.get(k, k): v
                            for k, v in raw_fields.items() }
                change_project = ParticipationProjectChange(intent.operation, replace(current_project, **renamed), intent.revision)
            else:
                require(project_scope, op, "project", intent.projectId, relationship="team")
                require(SecurityResourceScopeServerValue(workspace_id, "team", intent.teamId), "team_read", "team", intent.teamId)
                team_record(intent.teamId)
                change_project = ParticipationProjectChange(intent.operation, replace(current_project, team_id=intent.teamId),
                                                            intent.revision, intent.teamRevision)
            participation_result = participation.applyAdministrationChange(db, change=change_project)
        elif isinstance(intent, TeamCreateAdministrationChange):
            require(workspace_scope, op, "workspace", workspace_id)
            require(workspace_scope, op, "workspace", workspace_id, field="name")
            team = DeliveryTeamParticipationServerRecord(str(uuid.uuid4()), workspace_id, intent.name, (), 0)
            participation_result = participation.applyAdministrationChange(db, change=ParticipationTeamChange(intent.operation, team, None))
        elif isinstance(intent, TeamEditAdministrationChange):
            team_scope = SecurityResourceScopeServerValue(workspace_id, "team", intent.teamId)
            require(team_scope, op, "team", intent.teamId)
            require(team_scope, op, "team", intent.teamId, field="name")
            current_team = team_record(intent.teamId)
            participation_result = participation.applyAdministrationChange(db, change=ParticipationTeamChange(
                intent.operation, replace(current_team, name=intent.name), intent.revision))
        else:
            team_scope = SecurityResourceScopeServerValue(workspace_id, "team", intent.teamId)
            require(team_scope, op, "team", intent.teamId)
            require(team_scope, op, "team", intent.teamId, relationship="member")
            account = account_record(intent.accountId)
            # A previously disclosed candidate is not lasting authority to
            # change its membership; recheck the same account scope in this
            # transaction as well as the Team management decision.
            require(workspace_scope, "workspace_account_read", "account", intent.accountId)
            for field in ("id", "name", "revision"):
                require(workspace_scope, "workspace_account_read", "account", intent.accountId, field=field)
            candidate_revision = intent.candidateRevision if isinstance(intent, TeamMemberAddAdministrationChange) else None
            participation_result = participation.applyAdministrationChange(db, change=ParticipationMembershipChange(
                intent.operation, workspace_id, intent.teamId, intent.accountId, intent.revision, candidate_revision))

        saved_product = product_result.product if product_result is not None else None
        saved_project = participation_result.project if isinstance(participation_result, ParticipationProjectResult) else None
        saved_team = participation_result.team if isinstance(participation_result, ParticipationTeamResult) else None
        if saved_project is not None and op == "project_team_replace":
            saved_team = team_record(saved_project.team_id)
        changed_fields = product_result.changed_fields if product_result is not None else (
            participation_result.changed_fields if participation_result is not None else {})
        resource_id = (product_result.product.id if product_result is not None else saved_project.id if saved_project is not None
                       else saved_team.id if saved_team is not None else None)
        if resource_id is None:
            raise RuntimeError("Administration result unavailable")
        audit_id = str(uuid.uuid4())
        scope: dict[str, JsonValue] = {"workspaceId": workspace_id, "resourceId": resource_id}
        if account is not None:
            scope["accountId"] = account.id
        audit = AdministrativeAuditEvidenceServerRecord(id=audit_id, actor_id=context.account_id, action=op,
            resource=op.split("_")[0], scope=scope, result="success",
            changed_values=dict(changed_fields), reason=None, recorded_at_utc=datetime.now(timezone.utc))
        if self._audit.recordAudit(db, evidence=audit) != audit_id:
            raise RuntimeError("Administration audit unavailable")
        cues = [InvalidationCueInput(**cue) for cue in administration_invalidation_cues(workspace_id, op, resource_id)]
        if isinstance(participation_result, ParticipationProjectResult):
            if participation_result.previous_team_id is not None:
                for team_id in sorted({participation_result.previous_team_id, participation_result.project.team_id}):
                    cues.append(InvalidationCueInput(workspace_id, {"teamId": team_id}, "administration.team.changed"))
            if participation_result.previous_product_id is not None:
                for product_id in sorted({participation_result.previous_product_id, participation_result.project.product_id}):
                    cues.append(InvalidationCueInput(workspace_id, {"productId": product_id}, "administration.product.changed"))
        if len(self._outbox.writeRequiredCues(db, tuple(cues))) != len(cues):
            raise RuntimeError("Administration invalidation unavailable")
        return CommittedAdministrationChange(
            operation=op, workspace_id=workspace_id, product=saved_product, project=saved_project, team=saved_team,
            account=account, previous_team_id=participation_result.previous_team_id
                if isinstance(participation_result, ParticipationProjectResult) else None,
            changed_fields=dict(changed_fields), audit_event_id=audit_id,
            owner_association_id=product_result.association_id if product_result else None,
            owner_association_revision=product_result.association_revision if product_result else None,
            previous_product_id=participation_result.previous_product_id
                if isinstance(participation_result, ParticipationProjectResult) else None,
        )

    def confirmChange(
        self, committed: CommittedAdministrationChange,
        intent: AdministrationChangeTransportRequest,
    ) -> AdministrationChangeTransportResponse:
        product = committed.product
        project = committed.project
        team = committed.team
        account = committed.account

        if committed.operation != intent.operation:
            raise ValueError("Committed operation does not match the submitted intent")
        if committed.previous_product_id is not None and (
            not isinstance(intent, ProjectEditAdministrationChange)
            or "productId" not in intent.fields.model_fields_set
            or project is None or project.product_id == committed.previous_product_id
        ):
            raise ValueError("Unexpected previous Product")
        if isinstance(intent, ProjectEditAdministrationChange) and (
            ("productId" in committed.changed_fields) != (committed.previous_product_id is not None)
        ):
            raise ValueError("Changed Product requires the previous Product identity")
        confirmed_fields: dict[str, str | bool] = {}
        if isinstance(intent, ProductEditAdministrationChange):
            if product is None or product.id != intent.productId:
                raise ValueError("Committed Product does not match")
            for field, value in intent.fields.model_dump(exclude_unset=True).items():
                if getattr(product, field) != value:
                    raise ValueError("Committed Product field does not match")
                confirmed_fields[field] = value
        elif isinstance(intent, ProjectEditAdministrationChange):
            if project is None or project.id != intent.projectId:
                raise ValueError("Committed Project does not match")
            names = {"name": "name", "projectKey": "project_key", "productId": "product_id"}
            for field, value in intent.fields.model_dump(exclude_unset=True).items():
                if getattr(project, names[field]) != value:
                    raise ValueError("Committed Project field does not match")
                confirmed_fields[field] = value
        elif isinstance(intent, TeamEditAdministrationChange):
            if team is None or team.id != intent.teamId or team.name != intent.name:
                raise ValueError("Committed Team does not match")
            confirmed_fields["name"] = intent.name
        elif isinstance(intent, ProjectTeamReplaceAdministrationChange):
            if (project is None or project.id != intent.projectId or team is None
                or team.id != intent.teamId or project.team_id != intent.teamId
                or team.revision != intent.teamRevision):
                raise ValueError("Committed replacement Team does not match")
            confirmed_fields["teamId"] = intent.teamId
        elif isinstance(intent, ProductOwnerRemoveAdministrationChange):
            if (committed.owner_association_id != intent.associationId
                or committed.owner_association_revision != intent.associationRevision):
                raise ValueError("Committed owner association does not match")
        elif isinstance(intent, TeamMemberAddAdministrationChange):
            if account is None or account.revision != intent.candidateRevision:
                raise ValueError("Committed member candidate does not match")

        if committed.operation.startswith("product_") and product is None:
            raise ValueError("Committed Product is required")
        if committed.operation.startswith("project_") and project is None:
            raise ValueError("Committed Project is required")
        if committed.operation.startswith("team_") and team is None:
            raise ValueError("Committed Team is required")
        if committed.operation in {
            "product_owner_add",
            "product_owner_remove",
            "team_member_add",
            "team_member_remove",
        } and account is None:
            raise ValueError("Committed association account is required")
        if committed.operation in {"product_owner_add", "product_owner_remove"}:
            if (
                not committed.owner_association_id
                or committed.owner_association_revision is None
                or committed.owner_association_revision < 0
            ):
                raise ValueError("Committed owner association identity and revision are required")
            if product is None or account is None or (
                (account.id in product.owner_account_ids)
                != (committed.operation == "product_owner_add")
            ):
                raise ValueError("Committed Product owner membership does not match")
        elif committed.owner_association_id is not None or committed.owner_association_revision is not None:
            raise ValueError("Unexpected Product owner association")
        if committed.operation in {"team_member_add", "team_member_remove"}:
            if team is None or account is None or (
                (account.id in team.member_account_ids)
                != (committed.operation == "team_member_add")
            ):
                raise ValueError("Committed Team membership does not match")
        if (
            committed.operation == "project_team_replace"
            and committed.previous_team_id is None
        ):
            raise ValueError("Previous Team is required")

        if product is not None and product.workspace_id != committed.workspace_id:
            raise ValueError("Committed Product workspace does not match")
        if project is not None and project.workspace_id != committed.workspace_id:
            raise ValueError("Committed Project workspace does not match")
        if team is not None and team.workspace_id != committed.workspace_id:
            raise ValueError("Committed Team workspace does not match")
        if product is not None and project is not None:
            if project.product_id != product.id:
                raise ValueError("Committed Project Product does not match")
        if team is not None and project is not None:
            if project.team_id != team.id:
                raise ValueError("Committed Project Team does not match")

        product_id = product.id if product is not None else None
        if project is not None:
            product_id = project.product_id

        team_id = team.id if team is not None else None
        if project is not None:
            team_id = project.team_id

        replacement_team_id: str | None = None
        if committed.operation == "project_team_replace":
            if project is None:
                raise ValueError("Committed Project is required")
            replacement_team_id = project.team_id

        return AdministrationChangeTransportResponse(
            operation=committed.operation,
            workspaceId=committed.workspace_id,
            productId=product_id,
            productRevision=product.revision if product is not None else None,
            projectId=project.id if project is not None else None,
            projectRevision=project.revision if project is not None else None,
            teamId=team_id,
            teamRevision=team.revision if team is not None else None,
            accountId=account.id if account is not None else None,
            accountRevision=account.revision if account is not None else None,
            ownerAssociationId=committed.owner_association_id,
            ownerAssociationRevision=committed.owner_association_revision,
            previousProductId=committed.previous_product_id,
            previousTeamId=committed.previous_team_id,
            replacementTeamId=replacement_team_id,
            changedFields=dict(committed.changed_fields),
            confirmedFields=confirmed_fields,
            auditEventId=committed.audit_event_id,
        )

    async def inviteAccount(
        self,
        workspace_id: str,
        body: InvitationTransportRequest,
        context: AdmittedRequestContext = Depends(_protected_context),
    ) -> dict[str, str]:
        _require_workspace(context, workspace_id)

        def issue(db: Session) -> tuple[RecoveryChallengeServerRecord, str] | None:
            self._recheck_actor(db, workspace_id, context)
            decision = self._authorization.evaluate(
                SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id),
                "account_invite", session=db, principal_id=context.account_id,
                resource_kind="workspace", resource_id=workspace_id,
            )
            if (decision.principal_id != context.account_id or decision.workspace_id != workspace_id
                    or decision.resource_kind != "workspace" or decision.resource_id != workspace_id
                    or decision.action != "account_invite" or decision.field is not None
                    or decision.relationship is not None or decision.restrictions):
                raise HTTPException(status_code=503, detail="Inconsistent invitation authorization")
            if decision.decision == AccessDecisionServerCategory.DENIED:
                raise HTTPException(status_code=403, detail="Invitation denied")
            if decision.decision != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(status_code=503, detail="Invitation authorization unavailable")

            account = self._identity.readRecoveryAccount(db, email=body.email)
            if account is None or not account.active:
                return None
            accounts, memberships = self._identity.facts(db, workspace_id=workspace_id, account_id=account.id)
            if len(accounts) != 1 or len(memberships) != 1 or not memberships[0].active:
                return None
            now = datetime.now(timezone.utc)
            challenge = RecoveryChallengeServerRecord(
                id=str(uuid.uuid4()), account_id=account.id,
                expires_at_utc=self._account_session._challenge_expiry(now), consumed=False,
            )
            stored = self._identity.createChallenge(db, record=challenge)
            if stored != challenge:
                raise RuntimeError("Persisted challenge does not match the invitation")
            return stored, account.email

        issued = await run_in_threadpool(self._persistence.runTransaction, issue)
        if issued is not None:
            await self._account_session.deliverRecoveryLink(*issued, purpose="account-invitation")
        # Do not disclose eligibility or claim that the relay delivered the email.
        return {"outcome": "confirmed"}

    async def deactivateAccount(
        self,
        workspace_id: str,
        account_id: str,
        body: DeactivationTransportRequest,
        context: AdmittedRequestContext = Depends(_protected_context),
    ) -> DeactivationTransportResponse:
        _require_workspace(context, workspace_id)
        if not account_id or account_id != account_id.strip():
            raise HTTPException(status_code=400, detail="Invalid account context")

        def operation(db: Session) -> DeactivationTransportResponse:
            self._recheck_actor(db, workspace_id, context)
            decision = self._authorization.evaluate(
                SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id),
                "account_deactivate",
                session=db,
                principal_id=context.account_id,
                resource_kind="account",
                resource_id=account_id,
            )
            if (
                decision.principal_id != context.account_id
                or decision.workspace_id != workspace_id
                or decision.resource_kind != "account"
                or decision.resource_id != account_id
                or decision.action != "account_deactivate"
                or decision.field is not None
                or decision.relationship is not None
            ):
                raise HTTPException(status_code=503, detail="Inconsistent authorization")
            if decision.decision == AccessDecisionServerCategory.DENIED:
                raise HTTPException(status_code=403, detail="Account deactivation denied")
            if decision.decision != AccessDecisionServerCategory.ALLOWED or decision.restrictions:
                raise HTTPException(status_code=503, detail="Account authorization unavailable")

            accounts, memberships = self._identity.facts(
                db, workspace_id=workspace_id, account_id=account_id
            )
            if len(accounts) != 1 or len(memberships) != 1:
                raise HTTPException(status_code=404, detail="Account not found")
            account = accounts[0]
            if not account.active or account.revision != body.revision:
                raise HTTPException(status_code=409, detail="Account revision or state conflict")
            affected_workspaces = self._identity.readAccountWorkspaceIds(db, account_id=account_id)
            try:
                updated = self._identity.deactivateAccount(
                    db, account_id=account_id, expected_revision=body.revision
                )
            except LookupError as exc:
                raise HTTPException(status_code=409, detail="Account revision conflict") from exc
            evidence = AdministrativeAuditEvidenceServerRecord(
                id=str(uuid.uuid4()),
                actor_id=context.account_id,
                action="account_deactivate",
                resource="account",
                scope={"workspaceId": workspace_id, "accountId": account_id},
                result="success",
                changed_values={"active": False, "revision": updated.revision},
                reason=None,
                recorded_at_utc=datetime.now(timezone.utc),
            )
            self._audit.recordDeactivation(db, evidence=evidence)
            cues = tuple(
                InvalidationCueInput(**cue)
                for affected_workspace in affected_workspaces
                for cue in administration_invalidation_cues(
                    affected_workspace,
                    "account_deactivate",
                    account_id,
                    include_audit=affected_workspace == workspace_id,
                )
            )
            self._outbox.writeRequiredCues(db, cues)
            return DeactivationTransportResponse(
                accountId=updated.id, active=updated.active, revision=updated.revision
            )

        return self._persistence.runTransaction(operation)

    async def handleAdministrationChange(
        self,
        request: Request,
        workspace_id: str,
        context: AdmittedRequestContext = Depends(_protected_context),
    ) -> AdministrationChangeTransportResponse | DeactivationTransportResponse:
        _require_workspace(context, workspace_id)
        try:
            payload: object = await request.json()
        except json.JSONDecodeError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Invalid JSON body",
            ) from exc

        try:
            if "account_id" in request.path_params:
                account_id = request.path_params["account_id"]
                if not isinstance(account_id, str) or not account_id.strip():
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Invalid account context",
                    )
                body = DeactivationTransportRequest.model_validate(payload)
                return await self.deactivateAccount(
                    workspace_id, account_id, body, context
                )

            intent = _AdministrationChangeAdapter.validate_python(payload)
        except ValidationError as exc:
            raise RequestValidationError(exc.errors(), body=payload) from exc

        return await self.change(workspace_id, intent, context)


# 
