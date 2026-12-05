from typing import Literal, TypeAlias

from typing_extensions import ReadOnly, TypedDict

from backend.contracts.json_values import JsonValue


AdministrationInvalidationOperation: TypeAlias = Literal[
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
    "account_deactivate",
]

AdministrationInvalidationCueKind: TypeAlias = Literal[
    "administration.product.changed",
    "administration.project.changed",
    "administration.team.changed",
    "administration.account.changed",
    "administration.workspace.changed",
    "administration.audit.changed",
]


class AdministrationInvalidationCueInput(TypedDict):
    """Keyword arguments for the outbox's InvalidationCueInput."""

    workspace_id: str
    scope: dict[str, JsonValue]
    kind: AdministrationInvalidationCueKind


_ADMINISTRATION_INVALIDATION_TARGETS: dict[
    AdministrationInvalidationOperation, tuple[AdministrationInvalidationCueKind, str]
] = {
    "product_create": ("administration.product.changed", "productId"),
    "product_edit": ("administration.product.changed", "productId"),
    "product_archive": ("administration.product.changed", "productId"),
    "product_owner_add": ("administration.product.changed", "productId"),
    "product_owner_remove": ("administration.product.changed", "productId"),
    "project_create": ("administration.project.changed", "projectId"),
    "project_edit": ("administration.project.changed", "projectId"),
    "project_team_replace": ("administration.project.changed", "projectId"),
    "team_create": ("administration.team.changed", "teamId"),
    "team_edit": ("administration.team.changed", "teamId"),
    "team_member_add": ("administration.team.changed", "teamId"),
    "team_member_remove": ("administration.team.changed", "teamId"),
    "account_deactivate": ("administration.account.changed", "accountId"),
}


def administration_invalidation_cues(
    workspace_id: str,
    operation: AdministrationInvalidationOperation,
    resource_id: str,
    *,
    include_audit: bool = True,
) -> tuple[AdministrationInvalidationCueInput, ...]:
    """Describe required outbox inputs for a staged administration change.

    Use the canonical staged resource ID, including the generated ID for a
    create. Each input is written in the domain/audit transaction as
    InvalidationCueInput(**input). The workspace hint contains no target ID and
    allows protected rereads after a relationship change has removed access to
    the target. Every cue is independently authorized before delivery.

    Account deactivation changes a global account. Call once per affected
    workspace; include the audit hint only where its audit event was recorded.
    Other operations must include their originating workspace's audit hint.
    """
    if not isinstance(workspace_id, str) or not workspace_id.strip():
        raise ValueError("An invalidation workspace ID is required")
    if not isinstance(resource_id, str) or not resource_id.strip():
        raise ValueError("An invalidation resource ID is required")
    try:
        kind, scope_key = _ADMINISTRATION_INVALIDATION_TARGETS[operation]
    except KeyError as exc:
        raise ValueError("Unknown administration operation") from exc
    if not include_audit and operation != "account_deactivate":
        raise ValueError("Administration changes require an audit cue")

    cues: list[AdministrationInvalidationCueInput] = [
        {"workspace_id": workspace_id, "scope": {scope_key: resource_id}, "kind": kind},
        {
            "workspace_id": workspace_id,
            "scope": {},
            "kind": "administration.workspace.changed",
        },
    ]
    if include_audit:
        cues.append(
            {
                "workspace_id": workspace_id,
                "scope": {},
                "kind": "administration.audit.changed",
            }
        )
    return tuple(cues)


class _ErrorResponseBoundary(TypedDict):
    owners: ReadOnly[Literal["SharedApiClient; ApiResponseOutcomeInterpreter"]]
    policy: ReadOnly[
        Literal[
            "Distinguish received HTTP outcomes from transport rejection; validate matching "
            "domain results before reporting success. A Sprint edit HTTP 409 is a conflict."
        ]
    ]


class _ErrorFormsAndViews(TypedDict):
    owners: ReadOnly[
        Literal[
            "SignInForm; InvitationAndRecoveryForms; AccountPage; WorkspaceNavigation; "
            "AdministrationAccountsView; AdministrationProductsView; AdministrationProjectsView; "
            "AdministrationTeamsView; AdministrationRolesAndPoliciesView; AdministrationAuditView; "
            "GlobalSearchOverlay; ProductBacklogView; SharedObjectPopup; PlanView; OutlineView; "
            "BoardView; PeopleView; TimelineView; PulseView; ForYouView"
        ]
    ]
    policy: ReadOnly[
        Literal[
            "Validate external input, retain supported drafts and context, show scoped pending "
            "and failure feedback, and reject obsolete responses. Distinguish denial, "
            "unavailability, invalid input, conflict and uncertainty."
        ]
    ]


class _ErrorProtectedReads(TypedDict):
    owners: ReadOnly[
        Literal[
            "AccessContextCoordinator; ScopedCollectionQuery; ProtectedReadQuery; "
            "LiveRefreshQuery; DeliveryReportQuery; QueryClient"
        ]
    ]
    policy: ReadOnly[
        Literal[
            "Keep failed refreshes scoped and visibly stale. Remove protected data only after "
            "confirmed read-access loss; temporary unavailability is not revocation. Retry only "
            "through the affected documented read or continuation."
        ]
    ]


class _ErrorMutationSettlement(TypedDict):
    owners: ReadOnly[
        Literal[
            "AccountSignInMutation; AccountRequestMutation; AccountSessionActionMutation; "
            "AccountAdministrationChangeMutation; SecurityChangeMutation; CapacityChangeMutation; "
            "ObjectSaveMutation; ProductMoveMutation; ProposalMutation; SprintChangeMutation; "
            "TaskExecutionMutation; PersonalArrangementMutation; CommentMutation; "
            "CollaborationMutation; DeliveryReportExportMutation"
        ]
    ]
    policy: ReadOnly[
        Literal[
            "Apply only matching confirmed results; preserve newer drafts. Reconcile rejection "
            "and conflicts. Retain original identity and block conflicting work for supported "
            "uncertain recoverable commands; do not infer rollback or automatically create a "
            "new intent."
        ]
    ]


class _ErrorIntegrations(TypedDict):
    owners: ReadOnly[
        Literal[
            "AccountSessionInterface; WorkspaceContextInterface; AdministrationDiscoveryInterface; "
            "AccountAdministrationInterface; SecurityAdministrationInterface; "
            "SecurityInspectionInterface; ProductBacklogInterface; PlanProposalInterface; "
            "SprintLifecycleInterface; DeliveryScopeInterface; TaskExecutionInterface; "
            "CollaborationInterface; CapacityInterface; TimelineCalendarInterface; "
            "DeliveryReportingInterface; GlobalSearchInterface; ArtifactDownloadAdapter"
        ]
    ]
    policy: ReadOnly[
        Literal[
            "Return scoped denial, unavailability or transport failure to the originating caller. "
            "Present exports only after matching confirmed responses with the required content "
            "type and filename."
        ]
    ]


class _ErrorLiveDelivery(TypedDict):
    owners: ReadOnly[
        Literal[
            "LiveInvalidationStream; LiveInvalidationController; "
            "LiveInvalidationOutboxDataAccessManager"
        ]
    ]
    policy: ReadOnly[
        Literal[
            "Close revoked or unhealthy delivery, ignore replaced browser sources, and perform "
            "protected rereads after supported reconnection. A cue or reconnect confirms neither "
            "a mutation nor access loss; replay is not guaranteed."
        ]
    ]


class _ErrorServerBoundaries(TypedDict):
    owners: ReadOnly[
        Literal[
            "FastApiProtectedRequestDependency; FastApiOriginPolicyDependency; "
            "AuthenticationIdentityProducer; AuthorizationDecisionProducer; registered controllers"
        ]
    ]
    policy: ReadOnly[
        Literal[
            "Reject invalid external request, identity, origin, CSRF, authorization, relationship "
            "or revision evidence; fail closed when required facts are unavailable. Return only "
            "permitted error and disclosure information."
        ]
    ]


class _ErrorPersistence(TypedDict):
    owners: ReadOnly[
        Literal[
            "SqlAlchemyPersistenceBoundary; data-access managers; OperationOutcomeService"
        ]
    ]
    policy: ReadOnly[
        Literal[
            "Roll back a transaction when a required domain, evidence, audit, cue or receipt "
            "effect fails. An absent outcome is not proof of failure. Database verification failure "
            "prevents startup."
        ]
    ]


class _ErrorDiagnostics(TypedDict):
    policy: ReadOnly[
        Literal[
            "Propagate actionable scoped failures without logging passwords, raw session tokens, "
            "CSRF evidence or deployment credentials. Audit reads do not create audit events."
        ]
    ]


class ErrorHandlingContract(TypedDict):
    responseBoundary: ReadOnly[_ErrorResponseBoundary]
    formsAndViews: ReadOnly[_ErrorFormsAndViews]
    protectedReads: ReadOnly[_ErrorProtectedReads]
    mutationSettlement: ReadOnly[_ErrorMutationSettlement]
    integrations: ReadOnly[_ErrorIntegrations]
    liveDelivery: ReadOnly[_ErrorLiveDelivery]
    serverBoundaries: ReadOnly[_ErrorServerBoundaries]
    persistence: ReadOnly[_ErrorPersistence]
    diagnostics: ReadOnly[_ErrorDiagnostics]


class _AccessCanonicalFacts(TypedDict):
    owners: ReadOnly[
        Literal[
            "SecurityConfigurationAndAuditDataAccessManager; "
            "IdentityAndWorkspaceMembershipDataAccessManager; "
            "ProductHierarchyAndOwnershipDataAccessManager; "
            "ProjectAndTeamParticipationDataAccessManager"
        ]
    ]
    rule: ReadOnly[
        Literal[
            "Use persisted role definitions and bindings, active membership, Product ownership, "
            "Team participation and policies as separate facts. Recognized responsibilities use "
            "stable server role identities, not display names."
        ]
    ]
    recognizedResponsibilities: ReadOnly[
        tuple[
            Literal["Workspace administrator"],
            Literal["Project administrator"],
            Literal["Product owner"],
            Literal["Delivery manager"],
            Literal["Contributor"],
            Literal["Team lead"],
            Literal["Viewer"],
        ]
    ]
    roleInvariant: ReadOnly[
        Literal[
            "At most one effective workspace role; conflicting effective roles produce an "
            "unavailable decision."
        ]
    ]


class _AccessAuthentication(TypedDict):
    owners: ReadOnly[
        Literal[
            "AccountSessionController; AuthenticationIdentityProducer; "
            "FastApiOriginPolicyDependency; FastApiProtectedRequestDependency"
        ]
    ]
    rule: ReadOnly[
        Literal[
            "Verify email/password with Argon2id, durable rate limits and applicable "
            "policy-required TOTP. Require HTTPS and trusted Origin for sign-in. Use a Secure, "
            "HttpOnly, SameSite session cookie and session-bound CSRF evidence for protected "
            "mutations."
        ]
    ]


class _AccessAuthorization(TypedDict):
    owner: ReadOnly[Literal["AuthorizationDecisionProducer"]]
    rule: ReadOnly[
        Literal[
            "Combine scoped capabilities, required relationships, recognized responsibilities, "
            "resource state, field and relationship restrictions, and explicit policy denials. "
            "Return allowed, denied or unavailable; unavailable fails closed."
        ]
    ]


class _AccessEnforcement(TypedDict):
    owners: ReadOnly[
        Literal["Registered protected controllers; FastApiProtectedRequestDependency"]
    ]
    rule: ReadOnly[
        Literal[
            "Admit the current stored session, active account and applicable workspace "
            "membership, then independently enforce each read, field, action, destination and "
            "revision at the server boundary. Browser controls and known identifiers are not grants."
        ]
    ]


class _AccessProductAndDelivery(TypedDict):
    rule: ReadOnly[
        Literal[
            "Product Backlog requires the recognized Product owner and ownership of the active "
            "Product. Delivery requires Project participation through its associated Team and "
            "applicable capabilities. Authorized Sprint readers share admitted work; assignment "
            "restricts actions, not that audience."
        ]
    ]


class _AccessTaskAndPlanning(TypedDict):
    rule: ReadOnly[
        Literal[
            "Apply independent Task content, estimate, execution, ownership, blocker and comment "
            "decisions. Contributors execute only eligible assigned open-Sprint Tasks; Delivery "
            "managers operate eligible managed Tasks; Product owners have no execution-progression "
            "controls. Stories have no comments. Planning, Sprint creation, start and completion "
            "retain separate capabilities."
        ]
    ]


class _AccessAdministration(TypedDict):
    rule: ReadOnly[
        Literal[
            "Recognized Workspace administrator authority is required for workspace-wide "
            "Product–Project and Team–Project associations, shared allocation percentages, member "
            "availability and working-week configuration. Administration alone grants no delivery "
            "reading or execution."
        ]
    ]


class _AccessDisclosureAndExport(TypedDict):
    owners: ReadOnly[
        Literal[
            "GlobalSearchController; AuthorizedContentRetrievalController; "
            "DeliveryReportingController; AdministrationDiscoveryController; "
            "LiveInvalidationController"
        ]
    ]
    rule: ReadOnly[
        Literal[
            "Apply current disclosure to search, choices, activity, attachments, reports, exports "
            "and live recipients. Report export and audit export require their independent "
            "capabilities; attachment metadata does not enable uploads."
        ]
    ]


class _AccessBrowserPresentation(TypedDict):
    owners: ReadOnly[
        Literal[
            "WorkspaceNavigation; GlobalSearchOverlay; SharedObjectPopup; PlanView; OutlineView; "
            "BoardView; other workspace views"
        ]
    ]
    rule: ReadOnly[
        Literal[
            "Use matching server-produced postures and individual control projections for "
            "visibility and actionability. Stale or unavailable projections do not enable actions; "
            "destination reads and writes remain independently protected."
        ]
    ]


class _AccessOwnState(TypedDict):
    owners: ReadOnly[
        Literal[
            "AccountSessionController; WorkspaceContextController; "
            "PersonalPresentationStateDataAccessManager"
        ]
    ]
    rule: ReadOnly[
        Literal[
            "Bind own-account, session and personal-arrangement operations to the authenticated "
            "account and applicable context; inspection or revocation of another account requires "
            "separate authority."
        ]
    ]


class AccessControlContract(TypedDict):
    canonicalFacts: ReadOnly[_AccessCanonicalFacts]
    authentication: ReadOnly[_AccessAuthentication]
    authorization: ReadOnly[_AccessAuthorization]
    enforcement: ReadOnly[_AccessEnforcement]
    productAndDelivery: ReadOnly[_AccessProductAndDelivery]
    taskAndPlanning: ReadOnly[_AccessTaskAndPlanning]
    administration: ReadOnly[_AccessAdministration]
    disclosureAndExport: ReadOnly[_AccessDisclosureAndExport]
    browserPresentation: ReadOnly[_AccessBrowserPresentation]
    ownState: ReadOnly[_AccessOwnState]


class _ConcurrencyPersistence(TypedDict):
    owners: ReadOnly[
        Literal["SqlAlchemyPersistenceBoundary; SQLAlchemy-backed data-access managers"]
    ]
    rule: ReadOnly[
        Literal[
            "Use one application instance and one Uvicorn worker. Validate current revisions and "
            "commit each authorized multi-record operation in one SQLite transaction; rollback all "
            "required effects together."
        ]
    ]


class _ConcurrencyAuthorizationAndRevisions(TypedDict):
    owners: ReadOnly[Literal["AuthorizationDecisionProducer; mutation controllers"]]
    rule: ReadOnly[
        Literal[
            "Recheck current authority, relationships, state and expected revisions within the "
            "mutation transaction. Read-only authorization facts may be reused only within the "
            "same read-only transaction."
        ]
    ]


class _ConcurrencyRecoverableCommands(TypedDict):
    owners: ReadOnly[
        Literal[
            "OperationOutcomeService; PlanProposalController; SprintLifecycleController; "
            "DeliveryScopeController; TaskExecutionController"
        ]
    ]
    rule: ReadOnly[
        Literal[
            "Bind outcome to workspace, actor, operation kind and ID. Preserve the original "
            "version-1 envelope, array order and omitted-versus-null values; match its RFC 8785, "
            "UTF-8, SHA-256 digest. Reject duplicate revision resources and same-ID/different-intent "
            "reuse."
        ]
    ]


class _ConcurrencyAtomicEffects(TypedDict):
    rule: ReadOnly[
        Literal[
            "Commit Sprint Start with its lifecycle event and frozen baseline; Story admission or "
            "removal with memberships, applicable proposal effects, evidence, cue and receipt; "
            "Task execution with its event, cue and receipt; blocker and handoff state with their "
            "required messages and activity; reviewed security and capacity changes with required "
            "audit and cues."
        ]
    ]


class _ConcurrencyProposalQueue(TypedDict):
    owner: ReadOnly[Literal["ProposalMutation"]]
    rule: ReadOnly[
        Literal[
            "Guard every affected Story across Product, Plan and Outline while pending or "
            "unresolved; an Epic handoff revalidates the complete nonempty eligible set."
        ]
    ]


class _ConcurrencySprintAndMembershipGuards(TypedDict):
    owners: ReadOnly[Literal["SprintChangeMutation; OutlineView"]]
    rule: ReadOnly[
        Literal[
            "Share the per-Sprint edit guard between dialog and date handles; share the "
            "Story/Sprint guard between admission and removal. Retain original recovery identity "
            "while unresolved."
        ]
    ]


class _ConcurrencyTaskGuards(TypedDict):
    owners: ReadOnly[
        Literal["TaskExecutionMutation; CollaborationMutation; BoardView; SharedObjectPopup"]
    ]
    rule: ReadOnly[
        Literal[
            "Share execution guards across Board and popup. Share blocker Set/Resolve and handoff "
            "Accept/Refuse guards within their respective families; keep the families independent."
        ]
    ]


class _ConcurrencyPresentationQueues(TypedDict):
    owners: ReadOnly[
        Literal["ProductMoveMutation; PersonalArrangementMutation; UseWorkspaceUiStore"]
    ]
    rule: ReadOnly[
        Literal[
            "Serialize Product moves and advance with confirmed revisions. Allow one "
            "personal-arrangement save per context, coalesce later toggles and stop automatic "
            "saves on rejection, conflict or uncertainty."
        ]
    ]


class _ConcurrencyAsynchronousReads(TypedDict):
    owners: ReadOnly[
        Literal[
            "AccessContextCoordinator; ScopedCollectionQuery; ProtectedReadQuery; "
            "LiveRefreshQuery; DeliveryReportQuery"
        ]
    ]
    rule: ReadOnly[
        Literal[
            "Apply results only to matching actor, session, workspace and applicable resource, "
            "selection and continuation. Reject obsolete responses and preserve supported drafts, "
            "filters, selection and scroll."
        ]
    ]


class _ConcurrencyLiveCues(TypedDict):
    owners: ReadOnly[
        Literal["LiveInvalidationController; LiveInvalidationStream; LiveRefreshQuery"]
    ]
    rule: ReadOnly[
        Literal[
            "Persist required cues with the originating transaction; independently authorize "
            "delivery. Cues trigger protected rereads and do not settle uncertain operations."
        ]
    ]


class ConcurrencyContract(TypedDict):
    persistence: ReadOnly[_ConcurrencyPersistence]
    authorizationAndRevisions: ReadOnly[_ConcurrencyAuthorizationAndRevisions]
    recoverableCommands: ReadOnly[_ConcurrencyRecoverableCommands]
    atomicEffects: ReadOnly[_ConcurrencyAtomicEffects]
    proposalQueue: ReadOnly[_ConcurrencyProposalQueue]
    sprintAndMembershipGuards: ReadOnly[_ConcurrencySprintAndMembershipGuards]
    taskGuards: ReadOnly[_ConcurrencyTaskGuards]
    presentationQueues: ReadOnly[_ConcurrencyPresentationQueues]
    asynchronousReads: ReadOnly[_ConcurrencyAsynchronousReads]
    liveCues: ReadOnly[_ConcurrencyLiveCues]


__all__ = (
    "ErrorHandlingContract",
    "AccessControlContract",
    "ConcurrencyContract",
    "AdministrationInvalidationOperation",
    "AdministrationInvalidationCueKind",
    "AdministrationInvalidationCueInput",
    "administration_invalidation_cues",
)
