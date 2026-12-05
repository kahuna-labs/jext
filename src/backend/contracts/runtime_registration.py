from __future__ import annotations

"""Runtime registration metadata consumed by the registration hosts.

Bootstrap integration is coordinated by
:func:`backend.config.backend_configuration.configure_backend`.
"""

from dataclasses import dataclass
from typing import Literal

__all__ = ["RuntimeRegistrationDependency", "RUNTIME_REGISTRATION_DEPENDENCIES"]


@dataclass(frozen=True)
class RuntimeRegistrationDependency:
    runtime: Literal["Server_Python_Process", "Browser_JavaScript_Runtime"]
    component_canonical_root: str
    expected_dependency: tuple[str, ...]
    registration_mechanism: str
    verification_handling: str


RUNTIME_REGISTRATION_DEPENDENCIES: tuple[RuntimeRegistrationDependency, ...] = (
    RuntimeRegistrationDependency(
        runtime="Server_Python_Process",
        component_canonical_root="BackendApiRouterRegistry",
        expected_dependency=(
            "AccountSessionController",
            "WorkspaceContextController",
            "AdministrationDiscoveryController",
            "AuthorizedContentRetrievalController",
            "AccountAdministrationController",
            "SecurityAdministrationController",
            "SecurityInspectionController",
            "ProductBacklogController",
            "ProductOrganizationController",
            "PlanProposalController",
            "OperationOutcomeController",
            "SprintLifecycleController",
            "DeliveryScopeController",
            "TaskExecutionController",
            "CollaborationController",
            "CapacityCalculationController",
            "CapacityAdministrationController",
            "TimelineCalendarController",
            "DeliveryReportingController",
            "GlobalSearchController",
            "LiveInvalidationController",
            "FastApiProtectedRequestDependency",
            "FastApiOriginPolicyDependency",
        ),
        registration_mechanism=(
            "Bootstrap calls register_runtime_routes with all required concrete "
            "participants after database verification; bind the canonical /api "
            "routes and dependencies, then freeze registration."
        ),
        verification_handling=(
            "Missing, invalid, duplicate, None or late participants raise a "
            "runtime error before serving. Protected routes and the SSE route "
            "retain their registered admission dependencies."
        ),
    ),
    RuntimeRegistrationDependency(
        runtime="Server_Python_Process",
        component_canonical_root="SqlAlchemyPersistenceBoundary",
        expected_dependency=(
            "IdentityAndWorkspaceMembershipDataAccessManager",
            "SecurityConfigurationAndAuditDataAccessManager",
            "ProductHierarchyAndOwnershipDataAccessManager",
            "ProjectAndTeamParticipationDataAccessManager",
            "SprintPlanningAndDeliveryExecutionDataAccessManager",
            "DeliveryEvidenceAndReportingDataAccessManager",
            "WorkMessagesAndActivityDataAccessManager",
            "CapacityAndAllocationStateDataAccessManager",
            "PersonalPresentationStateDataAccessManager",
            "LiveInvalidationOutboxDataAccessManager",
            "OperationOutcomeService",
        ),
        registration_mechanism=(
            "Bootstrap calls register_persistence_participants with the required "
            "instances and freezes participation before serving."
        ),
        verification_handling=(
            "Missing, invalid, duplicate, None or late participants raise a "
            "runtime error. Failed SQLite, schema or migration verification "
            "prevents startup."
        ),
    ),
    RuntimeRegistrationDependency(
        runtime="Browser_JavaScript_Runtime",
        component_canonical_root="React workspace shell and WorkspaceNavigation",
        expected_dependency=(
            "ForYouView",
            "ProductBacklogView",
            "PlanView",
            "OutlineView",
            "BoardView",
            "PeopleView",
            "TimelineView",
            "PulseView",
            "administration views",
            "AccountPage",
        ),
        registration_mechanism=(
            "Existing perspective selection mounts the corresponding view under "
            "the workspace shell; visibility follows matching server discovery "
            "postures."
        ),
        verification_handling=(
            "Verify each permitted perspective opens its intended view. Hidden "
            "or unavailable posture must not be treated as a missing registration "
            "or as permission."
        ),
    ),
    RuntimeRegistrationDependency(
        runtime="Browser_JavaScript_Runtime",
        component_canonical_root="Authentication entry and administration area",
        expected_dependency=(
            "SignInForm",
            "InvitationAndRecoveryForms",
            "AdministrationAccountsView",
            "AdministrationProductsView",
            "AdministrationProjectsView",
            "AdministrationTeamsView",
            "AdministrationRolesAndPoliciesView",
            "AdministrationAuditView",
        ),
        registration_mechanism=(
            "Existing authentication and administration navigation mounts the "
            "applicable form or view."
        ),
        verification_handling=(
            "Verify permitted entry points render their intended controls and "
            "delegate to the documented boundaries."
        ),
    ),
    RuntimeRegistrationDependency(
        runtime="Browser_JavaScript_Runtime",
        component_canonical_root="Workspace and work-item interaction bindings",
        expected_dependency=(
            "GlobalSearchOverlay",
            "SharedObjectPopup",
            "AdministrationProductsView.ProductOwnerSelector",
        ),
        registration_mechanism=(
            "Navigation, shortcut, object inspection and selector callbacks "
            "mount or invoke the existing interaction owners."
        ),
        verification_handling=(
            "Verify the documented entry points reach the matching overlay or "
            "selector; dismissal must not submit a mutation."
        ),
    ),
    RuntimeRegistrationDependency(
        runtime="Browser_JavaScript_Runtime",
        component_canonical_root="Protected-context React effect",
        expected_dependency=(
            "LiveInvalidationStream",
            "LiveRefreshQuery",
            "AccessContextCoordinator",
        ),
        registration_mechanism=(
            "The effect creates the context-bound EventSource, binds message, "
            "error and reconnection callbacks, and closes the source on cleanup."
        ),
        verification_handling=(
            "Verify active-source cues reach scoped invalidation, replaced-source "
            "callbacks are ignored, and stream failure uses the documented "
            "recovery path."
        ),
    ),
)
