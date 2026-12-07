"""ASGI application factory. Database creation and upgrades are separate commands."""

from __future__ import annotations

import os
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from collections.abc import Mapping

from fastapi import Depends, FastAPI
from sqlalchemy import create_engine
from sqlalchemy.engine import URL

from backend.api.account_administration_controller import AccountAdministrationController
from backend.api.account_session_controller import AccountSessionController
from backend.api.administration_discovery_controller import AdministrationDiscoveryController
from backend.api.authorized_content_retrieval_controller import AuthorizedAttachmentMetadataIntegration, AuthorizedContentRetrievalController
from backend.api.capacity_administration_controller import CapacityAdministrationController
from backend.api.capacity_calculation_controller import CapacityCalculationController
from backend.api.collaboration_controller import CollaborationController
from backend.api.delivery_reporting_controller import DeliveryReportingController
from backend.api.delivery_scope_controller import DeliveryScopeController
from backend.api.dependencies.fast_api_origin_policy_dependency import FastApiOriginPolicyDependency, _origin_key
from backend.api.dependencies.fast_api_protected_request_dependency import FastApiProtectedRequestDependency
from backend.api.global_search_controller import GlobalSearchController
from backend.api.live_invalidation_controller import LiveInvalidationController
from backend.api.operation_outcome_controller import OperationOutcomeController
from backend.api.plan_proposal_controller import PlanProposalController
from backend.api.product_backlog_controller import ProductBacklogController
from backend.api.product_organization_controller import ProductOrganizationController
from backend.api.security_administration_controller import SecurityAdministrationController
from backend.api.security_inspection_controller import SecurityInspectionController
from backend.api.sprint_lifecycle_controller import SprintLifecycleController
from backend.api.task_execution_controller import TaskExecutionController
from backend.api.timeline_calendar_controller import TimelineCalendarController
from backend.api.workspace_context_controller import WorkspaceContextController
from backend.backend_api_router_registry import BackendApiRouterRegistry
from backend.config.backend_configuration import configure_backend
from backend.config.backend_runtime_config import BackendRuntimeConfig
from backend.persistence.capacity_and_allocation_state_data_access_manager import CapacityAndAllocationStateDataAccessManager
from backend.persistence.delivery_evidence_and_reporting_data_access_manager import DeliveryEvidenceAndReportingDataAccessManager
from backend.persistence.identity_and_workspace_membership_data_access_manager import IdentityAndWorkspaceMembershipDataAccessManager
from backend.persistence.live_invalidation_outbox_data_access_manager import LiveInvalidationOutboxDataAccessManager
from backend.persistence.personal_presentation_state_data_access_manager import PersonalPresentationStateDataAccessManager
from backend.persistence.product_hierarchy_and_ownership_data_access_manager import ProductHierarchyAndOwnershipDataAccessManager
from backend.persistence.project_and_team_participation_data_access_manager import ProjectAndTeamParticipationDataAccessManager
from backend.persistence.security_configuration_and_audit_data_access_manager import SecurityConfigurationAndAuditDataAccessManager
from backend.persistence.sprint_planning_and_delivery_execution_data_access_manager import SprintPlanningAndDeliveryExecutionDataAccessManager
from backend.persistence.sql_alchemy_persistence_boundary import SqlAlchemyPersistenceBoundary
from backend.persistence.work_messages_and_activity_data_access_manager import WorkMessagesAndActivityDataAccessManager
from backend.services.authentication_identity_producer import AuthenticationIdentityProducer
from backend.services.authorization_decision_producer import AuthorizationDecisionProducer
from backend.services.operation_outcome_service import OperationOutcomeService


@dataclass(frozen=True, slots=True)
class RuntimeSettings:
    database_path: Path
    trusted_origins: tuple[str, ...]
    session_cookie_name: str
    session_csrf_secret: bytes = field(repr=False)
    session_lifetime: timedelta
    recovery_lifetime: timedelta
    allocation_choices_path: str

    @classmethod
    def from_environment(cls, environment: Mapping[str, str]) -> RuntimeSettings:
        runtime_config = BackendRuntimeConfig(environment)

        def required(name: str) -> str:
            value = environment.get(name, "")
            if not value or value != value.strip():
                raise RuntimeError(f"Missing or invalid configuration: {name}")
            return value

        path = Path(required("JEXT_DATABASE_PATH"))
        if not path.is_absolute():
            raise RuntimeError("JEXT_DATABASE_PATH must be absolute")
        origins = runtime_config.get_trusted_origins()
        if origins is None:
            raise RuntimeError("Missing or invalid configuration: JEXT_TRUSTED_ORIGINS")
        origin_keys = tuple(_origin_key(origin) for origin in origins)
        if any(key is None or key[0] != "https" for key in origin_keys):
            raise RuntimeError("JEXT_TRUSTED_ORIGINS must contain HTTPS origins")
        cookie_name = required("JEXT_SESSION_COOKIE_NAME")
        if re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", cookie_name) is None:
            raise RuntimeError("Invalid session cookie name")
        secret = runtime_config.get_session_csrf_secret()

        def scoped_path(name: str) -> str:
            value = required(name)
            if not value.startswith("/api/workspaces/{workspace_id}/") or any(c in value for c in "?#"):
                raise RuntimeError(f"Invalid workspace route: {name}")
            return value

        allocation = scoped_path("JEXT_ALLOCATION_CHOICES_PATH")
        return cls(path, origins, cookie_name, secret, runtime_config.get_session_lifetime(),
                   runtime_config.get_recovery_lifetime(), allocation)


def create_app(*, attachment_metadata: AuthorizedAttachmentMetadataIntegration | None = None) -> FastAPI:
    settings = RuntimeSettings.from_environment(os.environ)
    engine = create_engine(URL.create("sqlite", database=str(settings.database_path)))
    try:
        persistence = SqlAlchemyPersistenceBoundary(engine)
        identity = IdentityAndWorkspaceMembershipDataAccessManager()
        security = SecurityConfigurationAndAuditDataAccessManager()
        product = ProductHierarchyAndOwnershipDataAccessManager()
        participation = ProjectAndTeamParticipationDataAccessManager()
        sprint = SprintPlanningAndDeliveryExecutionDataAccessManager()
        evidence = DeliveryEvidenceAndReportingDataAccessManager()
        work_activity = WorkMessagesAndActivityDataAccessManager()
        capacity = CapacityAndAllocationStateDataAccessManager()
        personal = PersonalPresentationStateDataAccessManager()
        outbox = LiveInvalidationOutboxDataAccessManager()
        outcomes = OperationOutcomeService()
        runtime_config = BackendRuntimeConfig()
        authentication = AuthenticationIdentityProducer(persistence, identity, runtime_config)
        authorization = AuthorizationDecisionProducer()
        protected = FastApiProtectedRequestDependency(
            authentication, session_cookie_name=settings.session_cookie_name,
            session_csrf_secret=settings.session_csrf_secret,
        )
        origin = FastApiOriginPolicyDependency(settings.trusted_origins)
        content = AuthorizedContentRetrievalController(persistence, protected, authorization, attachment_metadata)
        task_execution = TaskExecutionController(persistence, protected)
        account = AccountSessionController(
            persistence, protected, origin, authentication, authorization, identity, content,
            runtime_config, session_csrf_secret=settings.session_csrf_secret,
            session_lifetime=settings.session_lifetime, recovery_lifetime=settings.recovery_lifetime,
        )
        live = LiveInvalidationController(persistence, protected, authorization, outbox)
        capacity_admin = CapacityAdministrationController(protected, persistence, authorization, content)

        @asynccontextmanager
        async def lifespan(_app: FastAPI):
            try:
                yield
            finally:
                engine.dispose()

        app = FastAPI(lifespan=lifespan)
        # The registry owns the canonical Team route. A distinct configured
        # workspace alias may still supply Team identity in the query.
        canonical_choices = "/api/workspaces/{workspace_id}/teams/{team_id}/allocation-choices"
        if settings.allocation_choices_path != canonical_choices:
            app.add_api_route(settings.allocation_choices_path, capacity_admin.readAllocationChoices,
                              methods=["GET"], dependencies=[Depends(protected.protectedRequest)],
                              response_model=None)

        configure_backend(
            verify_storage=persistence.verify_storage,
            persistence=persistence,
            persistence_participants=dict(identity=identity, security=security, product=product,
                participation=participation, sprint=sprint, evidence=evidence, work_activity=work_activity,
                capacity=capacity, personal=personal, outbox=outbox, outcomes=outcomes),
            router_registry=BackendApiRouterRegistry(app),
            route_participants=dict(
                account_session=account, workspace_context=WorkspaceContextController(persistence, protected, authorization, personal, content),
                administration_discovery=AdministrationDiscoveryController(
                    persistence, protected, authorization, content
                ),
                authorized_content=content, account_administration=AccountAdministrationController(persistence, protected, account),
                security_administration=SecurityAdministrationController(persistence, protected, content),
                security_inspection=SecurityInspectionController(persistence, protected, authorization, content), product_backlog=ProductBacklogController(persistence, protected, authorization, product, sprint, outbox, work_activity, content),
                product_organization=ProductOrganizationController(persistence, protected, authorization, product, work_activity, outbox, content),
                plan_proposal=PlanProposalController(persistence, protected, content),
                operation_outcome=OperationOutcomeController(persistence, protected, authorization, outcomes),
                sprint_lifecycle=SprintLifecycleController(persistence, protected, content),
                delivery_scope=DeliveryScopeController(persistence, protected, content, task_execution),
                task_execution=task_execution,
                collaboration=CollaborationController(persistence, protected, authorization, content),
                capacity_calculation=CapacityCalculationController(persistence, protected, authorization),
                capacity_administration=capacity_admin,
                timeline_calendar=TimelineCalendarController(persistence, protected, authorization),
                delivery_reporting=DeliveryReportingController(persistence, protected, authorization, sprint, evidence),
                global_search=GlobalSearchController(persistence, protected, authorization), live_invalidation=live,
                protected_request=protected, origin_policy=origin),
        )
        # Do this only after the existing database has passed startup checks.
        persistence.prepare_concurrent_access()
        return app
    except BaseException:
        engine.dispose()
        raise
