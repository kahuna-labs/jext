/**
 * These definitions describe existing hosts and their bindings. Inputs are
 * scoped server projections and local drafts; callbacks do not grant authority.
 * React renders user-provided text as text rather than untrusted HTML.
 */
export const templatesDefinitions = [
  {
    hostIdentifiers: ["SignInForm"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Email, password, applicable TOTP, validation and pending state; submit binding.",
    outputAndMounting:
      "Authentication entry; emits the existing sign-in submission and feedback.",
  },
  {
    hostIdentifiers: ["InvitationAndRecoveryForms"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Recovery email or challenge and password drafts; request and redemption bindings.",
    outputAndMounting:
      "Authentication entry; renders separate recovery forms and nondisclosing feedback.",
  },
  {
    hostIdentifiers: ["WorkspaceNavigation"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Confirmed context, discovery postures, visible groups, responsive drawer state; search and logout bindings.",
    outputAndMounting:
      "Workspace shell containing the selected perspective and GlobalSearchOverlay; navigation changes presentation context only.",
  },
  {
    hostIdentifiers: ["AccountPage"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Own-profile projection, username/password drafts, permitted sessions and controls.",
    outputAndMounting:
      "Account perspective; renders profile and session operations.",
  },
  {
    hostIdentifiers: ["AdministrationAccountsView"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Authorized account choices, session controls, working-week basis and member availability drafts.",
    outputAndMounting:
      "Administration area; renders account selection, confirmations and availability editor.",
  },
  {
    hostIdentifiers: ["AdministrationProductsView"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Scoped Products, ownership summaries, action projections and local drafts; includes AdministrationProductsView.ProductOwnerSelector.",
    outputAndMounting:
      "Administration area; selector emits local candidate selection and delegates authorized saves separately.",
  },
  {
    hostIdentifiers: ["AdministrationProjectsView"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Project, Product and Team choices, revisions and replacement-Team draft.",
    outputAndMounting:
      "Administration area; renders Project form and Change team interaction.",
  },
  {
    hostIdentifiers: ["AdministrationTeamsView"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Team, membership, Project association and effective-share projections and drafts.",
    outputAndMounting:
      "Administration area; renders membership and share controls.",
  },
  {
    hostIdentifiers: ["AdministrationRolesAndPoliciesView"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Role and capability catalog, policy and binding drafts, review and inspection projections.",
    outputAndMounting:
      "Administration area; renders reviewed configuration, inspection and simulation controls.",
  },
  {
    hostIdentifiers: ["AdministrationAuditView"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Authorized filtered audit pages, selection, continuation and export state.",
    outputAndMounting:
      "Administration area; renders chronological rows, selected detail and audit-export control.",
  },
  {
    hostIdentifiers: ["GlobalSearchOverlay"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Retained workspace context, query, grouped authorized results, highlight and focus state.",
    outputAndMounting:
      "Overlay mounted above the current perspective; emits destination selection or dismissal.",
  },
  {
    hostIdentifiers: ["ProductBacklogView"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Product hierarchy pages, Personas, horizons, controls, filters, selection and drag state; opens SharedObjectPopup.",
    outputAndMounting:
      "Product Backlog perspective; renders Overview, Prioritization, Storyboard and Personas subviews.",
  },
  {
    hostIdentifiers: ["SharedObjectPopup"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Canonical object and context, revision, independent field/action projections, drafts and permitted collaboration data.",
    outputAndMounting:
      "Overlay opened by supported Product, planning, delivery, search and report entry points; renders the shared object form and applicable dialogs.",
  },
  {
    hostIdentifiers: ["PlanView"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Local Project scope, authorized Now work, calendar pages, Sprint details, proposals, capacity and lifecycle projections.",
    outputAndMounting:
      "Plan perspective; renders available-work rail, calendar, selected-Sprint details and existing dialogs.",
  },
  {
    hostIdentifiers: ["OutlineView"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Confirmed Project/Sprint, admitted work, separately authorized proposals, totals and action projections; opens SharedObjectPopup.",
    outputAndMounting:
      "Outline perspective; renders Sprint selector, proposed-work rail and admitted Story/Task matrix.",
  },
  {
    hostIdentifiers: ["BoardView"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Confirmed Project/Sprint, admitted Tasks, workflow rules and revisions, permitted actions and personal arrangement; opens SharedObjectPopup.",
    outputAndMounting:
      "Board perspective; renders workflow columns, cards, menus and completion confirmation.",
  },
  {
    hostIdentifiers: ["PeopleView"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Authorized Team/interval capacity, allocation projections, choices and origin-bound drafts.",
    outputAndMounting:
      "People perspective; renders member lanes, People/Work presentation and permitted allocation forms.",
  },
  {
    hostIdentifiers: ["TimelineView"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Authorized interval-scoped calendar pages and selected-Sprint detail pages.",
    outputAndMounting:
      "Timeline perspective; renders read-only Sprint bars, details and delivery entry controls.",
  },
  {
    hostIdentifiers: ["PulseView"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Confirmed report selection, authorized metrics, contributors, chart-local ranges and export decision.",
    outputAndMounting:
      "Pulse perspective; renders charts, tables, comparison and inspection panels; uses Recharts and the existing download adapter.",
  },
  {
    hostIdentifiers: ["ForYouView"],
    type: "reactive_component",
    inputsAndNestedBindings:
      "Authorized assigned Tasks, bounded Messages projection and compact burndown samples; opens SharedObjectPopup.",
    outputAndMounting:
      "For You perspective; renders Task groups, Messages and delivery-context entry controls.",
  },
  {
    hostIdentifiers: ["DeliveryReportingController", "ArtifactDownloadAdapter"],
    type: "generated_artifact",
    inputsAndNestedBindings:
      "Independently authorized confirmed report selection and recomputed dataset.",
    outputAndMounting:
      "JSON serialization produces the browser download delivery-report.json; no persistence target is implied.",
  },
  {
    hostIdentifiers: [
      "AdministrationDiscoveryController",
      "ArtifactDownloadAdapter",
    ],
    type: "generated_artifact",
    inputsAndNestedBindings:
      "Independently authorized audit filters and full permitted filtered event set.",
    outputAndMounting:
      "Python CSV serialization produces the browser download audit-events.csv.",
  },
  {
    hostIdentifiers: ["AccountSessionController"],
    type: "generated_text",
    inputsAndNestedBindings:
      "Committed recovery challenge and validated signing, origin and SMTP configuration.",
    outputAndMounting:
      "Generates a signed recovery link for the configured SMTP relay; challenge persistence does not establish delivery.",
  },
] as const;
