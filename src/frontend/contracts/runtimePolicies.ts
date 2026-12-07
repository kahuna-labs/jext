export interface ErrorHandlingContract {
  readonly responseBoundary: {
    readonly owners: "SharedApiClient; ApiResponseOutcomeInterpreter";
    readonly policy: "Distinguish received HTTP outcomes from transport rejection; validate matching domain results before reporting success. A Sprint edit HTTP 409 is a conflict.";
  };
  readonly formsAndViews: {
    readonly owners: "SignInForm; InvitationAndRecoveryForms; AccountPage; WorkspaceNavigation; AdministrationAccountsView; AdministrationProductsView; AdministrationProjectsView; AdministrationTeamsView; AdministrationRolesAndPoliciesView; AdministrationAuditView; GlobalSearchOverlay; ProductBacklogView; SharedObjectPopup; PlanView; OutlineView; BoardView; PeopleView; TimelineView; PulseView; ForYouView";
    readonly policy: "Validate external input, retain supported drafts and context, show scoped pending and failure feedback, and reject obsolete responses. Distinguish denial, unavailability, invalid input, conflict and uncertainty.";
  };
  readonly protectedReads: {
    readonly owners: "AccessContextCoordinator; ScopedCollectionQuery; ProtectedReadQuery; LiveRefreshQuery; DeliveryReportQuery; QueryClient";
    readonly policy: "Keep failed refreshes scoped and visibly stale. Remove protected data only after confirmed read-access loss; temporary unavailability is not revocation. Retry only through the affected documented read or continuation.";
  };
  readonly mutationSettlement: {
    readonly owners: "AccountSignInMutation; AccountRequestMutation; AccountSessionActionMutation; AccountAdministrationChangeMutation; SecurityChangeMutation; CapacityChangeMutation; ObjectSaveMutation; ProductMoveMutation; ProposalMutation; SprintChangeMutation; TaskExecutionMutation; PersonalArrangementMutation; CommentMutation; CollaborationMutation; DeliveryReportExportMutation";
    readonly policy: "Apply only matching confirmed results; preserve newer drafts. Reconcile rejection and conflicts. Retain original identity and block conflicting work for supported uncertain recoverable commands; do not infer rollback or automatically create a new intent.";
  };
  readonly integrations: {
    readonly owners: "AccountSessionInterface; WorkspaceContextInterface; AdministrationDiscoveryInterface; AccountAdministrationInterface; SecurityAdministrationInterface; SecurityInspectionInterface; ProductBacklogInterface; PlanProposalInterface; SprintLifecycleInterface; DeliveryScopeInterface; TaskExecutionInterface; CollaborationInterface; CapacityInterface; TimelineCalendarInterface; DeliveryReportingInterface; GlobalSearchInterface; ArtifactDownloadAdapter";
    readonly policy: "Return scoped denial, unavailability or transport failure to the originating caller. Present exports only after matching confirmed responses with the required content type and filename.";
  };
  readonly liveDelivery: {
    readonly owners: "LiveInvalidationStream; LiveInvalidationController; LiveInvalidationOutboxDataAccessManager";
    readonly policy: "Close revoked or unhealthy delivery, ignore replaced browser sources, and perform protected rereads after supported reconnection. A cue or reconnect confirms neither a mutation nor access loss; replay is not guaranteed.";
  };
  readonly serverBoundaries: {
    readonly owners: "FastApiProtectedRequestDependency; FastApiOriginPolicyDependency; AuthenticationIdentityProducer; AuthorizationDecisionProducer; registered controllers";
    readonly policy: "Reject invalid external request, identity, origin, CSRF, authorization, relationship or revision evidence; fail closed when required facts are unavailable. Return only permitted error and disclosure information.";
  };
  readonly persistence: {
    readonly owners: "SqlAlchemyPersistenceBoundary; data-access managers; OperationOutcomeService";
    readonly policy: "Roll back a transaction when a required domain, evidence, audit, cue or receipt effect fails. An absent outcome is not proof of failure. Database verification failure prevents startup.";
  };
  readonly diagnostics: {
    readonly policy: "Propagate actionable scoped failures without logging passwords, raw session tokens, CSRF evidence or deployment credentials. Audit reads do not create audit events.";
  };
}

export interface ConcurrencyContract {
  readonly persistence: {
    readonly owners: "SqlAlchemyPersistenceBoundary; SQLAlchemy-backed data-access managers";
    readonly rule: "Use one application instance and one Uvicorn worker. Validate current revisions and commit each authorized multi-record operation in one SQLite transaction; rollback all required effects together.";
  };
  readonly authorizationAndRevisions: {
    readonly owners: "AuthorizationDecisionProducer; mutation controllers";
    readonly rule: "Recheck current authority, relationships, state and expected revisions within the mutation transaction. Read-only authorization facts may be reused only within the same read-only transaction.";
  };
  readonly recoverableCommands: {
    readonly owners: "OperationOutcomeService; PlanProposalController; SprintLifecycleController; DeliveryScopeController; TaskExecutionController";
    readonly rule: "Bind outcome to workspace, actor, operation kind and ID. Preserve the original version-1 envelope, array order and omitted-versus-null values; match its RFC 8785, UTF-8, SHA-256 digest. Reject duplicate revision resources and same-ID/different-intent reuse.";
  };
  readonly atomicEffects: {
    readonly rule: "Commit Sprint Start with its lifecycle event and frozen baseline; Story admission or removal with memberships, applicable proposal effects, evidence, cue and receipt; Task execution with its event, cue and receipt; blocker and handoff state with their required messages and activity; reviewed security and capacity changes with required audit and cues.";
  };
  readonly proposalQueue: {
    readonly owner: "ProposalMutation";
    readonly rule: "Guard every affected Story across Product, Plan and Outline while pending or unresolved; an Epic handoff revalidates the complete nonempty eligible set.";
  };
  readonly sprintAndMembershipGuards: {
    readonly owners: "SprintChangeMutation; OutlineView";
    readonly rule: "Share the per-Sprint edit guard between dialog and date handles; share the Story/Sprint guard between admission and removal. Retain original recovery identity while unresolved.";
  };
  readonly taskGuards: {
    readonly owners: "TaskExecutionMutation; CollaborationMutation; BoardView; SharedObjectPopup";
    readonly rule: "Share execution guards across Board and popup. Share blocker Set/Resolve and handoff Accept/Refuse guards within their respective families; keep the families independent.";
  };
  readonly presentationQueues: {
    readonly owners: "ProductMoveMutation; PersonalArrangementMutation; UseWorkspaceUiStore";
    readonly rule: "Serialize Product moves and advance with confirmed revisions. Allow one personal-arrangement save per context, coalesce later toggles and stop automatic saves on rejection, conflict or uncertainty.";
  };
  readonly asynchronousReads: {
    readonly owners: "AccessContextCoordinator; ScopedCollectionQuery; ProtectedReadQuery; LiveRefreshQuery; DeliveryReportQuery";
    readonly rule: "Apply results only to matching actor, session, workspace and applicable resource, selection and continuation. Reject obsolete responses and preserve supported drafts, filters, selection and scroll.";
  };
  readonly liveCues: {
    readonly owners: "LiveInvalidationController; LiveInvalidationStream; LiveRefreshQuery";
    readonly rule: "Persist required cues with the originating transaction; independently authorize delivery. Cues trigger protected rereads and do not settle uncertain operations.";
  };
}

export interface AccessControlContract {
  readonly canonicalFacts: {
    readonly owners: "SecurityConfigurationAndAuditDataAccessManager; IdentityAndWorkspaceMembershipDataAccessManager; ProductHierarchyAndOwnershipDataAccessManager; ProjectAndTeamParticipationDataAccessManager";
    readonly rule: "Use persisted role definitions and bindings, active membership, Product ownership, Team participation and policies as separate facts. Recognized responsibilities use stable server role identities, not display names.";
    readonly recognizedResponsibilities: readonly [
      "Workspace administrator",
      "Project administrator",
      "Product owner",
      "Delivery manager",
      "Contributor",
      "Team lead",
      "Viewer"
    ];
    readonly roleInvariant: "At most one effective workspace role; conflicting effective roles produce an unavailable decision.";
  };
  readonly authentication: {
    readonly owners: "AccountSessionController; AuthenticationIdentityProducer; FastApiOriginPolicyDependency; FastApiProtectedRequestDependency";
    readonly rule: "Verify email/password with Argon2id, durable rate limits and applicable policy-required TOTP. Require HTTPS and trusted Origin for sign-in. Use a Secure, HttpOnly, SameSite session cookie and session-bound CSRF evidence for protected mutations.";
  };
  readonly authorization: {
    readonly owner: "AuthorizationDecisionProducer";
    readonly rule: "Combine scoped capabilities, required relationships, recognized responsibilities, resource state, field and relationship restrictions, and explicit policy denials. Return allowed, denied or unavailable; unavailable fails closed.";
  };
  readonly enforcement: {
    readonly owners: "Registered protected controllers; FastApiProtectedRequestDependency";
    readonly rule: "Admit the current stored session, active account and applicable workspace membership, then independently enforce each read, field, action, destination and revision at the server boundary. Browser controls and known identifiers are not grants.";
  };
  readonly productAndDelivery: {
    readonly rule: "Product Backlog requires the recognized Product owner and ownership of the active Product. Delivery requires Project participation through its associated Team and applicable capabilities. Authorized Sprint readers share admitted work; assignment restricts actions, not that audience.";
  };
  readonly taskAndPlanning: {
    readonly rule: "Apply independent Task content, estimate, execution, ownership, blocker and comment decisions. Contributors execute only eligible assigned open-Sprint Tasks; Delivery managers operate eligible managed Tasks; Product owners have no execution-progression controls. Stories have no comments. Planning, Sprint creation, start and completion retain separate capabilities.";
  };
  readonly administration: {
    readonly rule: "Recognized Workspace administrator authority is required for workspace-wide Product–Project and Team–Project associations, shared allocation percentages, member availability and working-week configuration. Administration alone grants no delivery reading or execution.";
  };
  readonly disclosureAndExport: {
    readonly owners: "GlobalSearchController; AuthorizedContentRetrievalController; DeliveryReportingController; AdministrationDiscoveryController; LiveInvalidationController";
    readonly rule: "Apply current disclosure to search, choices, activity, attachments, reports, exports and live recipients. Report export and audit export require their independent capabilities; attachment metadata does not enable uploads.";
  };
  readonly browserPresentation: {
    readonly owners: "WorkspaceNavigation; GlobalSearchOverlay; SharedObjectPopup; PlanView; OutlineView; BoardView; other workspace views";
    readonly rule: "Use matching server-produced postures and individual control projections for visibility and actionability. Stale or unavailable projections do not enable actions; destination reads and writes remain independently protected.";
  };
  readonly ownState: {
    readonly owners: "AccountSessionController; WorkspaceContextController; PersonalPresentationStateDataAccessManager";
    readonly rule: "Bind own-account, session and personal-arrangement operations to the authenticated account and applicable context; inspection or revocation of another account requires separate authority.";
  };
}
