/**
 * Templates Definitions
 *
 * All listed hosts are existing React/MUI components or interaction owners. They
 * use the existing client application and component wiring; React renders
 * user-provided text as text rather than untrusted HTML. Inputs are scoped server
 * projections and local drafts; callbacks do not themselves confer authorization.
 *
 * | Host identifier and type | Inputs and nested bindings | Output and mounting |
 * | --- | --- | --- |
 * | `SignInForm` — `reactive_component` | Email, password, applicable TOTP, validation and pending state; submit binding. | Authentication entry; emits the existing sign-in submission and feedback. |
 * | `InvitationAndRecoveryForms` — `reactive_component` | Recovery email or challenge and password drafts; request and redemption bindings. | Authentication entry; renders separate recovery forms and nondisclosing feedback. |
 * | `WorkspaceNavigation` — `reactive_component` | Confirmed context, discovery postures, visible groups, responsive drawer state; search and logout bindings. | Workspace shell containing the selected perspective and `GlobalSearchOverlay`; navigation changes presentation context only. |
 * | `AccountPage` — `reactive_component` | Own-profile projection, username/password drafts, permitted sessions and controls. | Account perspective; renders profile and session operations. |
 * | `AdministrationAccountsView` — `reactive_component` | Authorized account choices, session controls, working-week basis and member availability drafts. | Administration area; renders account selection, confirmations and availability editor. |
 * | `AdministrationProductsView` — `reactive_component` | Scoped Products, ownership summaries, action projections and local drafts; includes `AdministrationProductsView.ProductOwnerSelector`. | Administration area; selector emits local candidate selection and delegates authorized saves separately. |
 * | `AdministrationProjectsView` — `reactive_component` | Project, Product and Team choices, revisions and replacement-Team draft. | Administration area; renders Project form and Change team interaction. |
 * | `AdministrationTeamsView` — `reactive_component` | Team, membership, Project association and effective-share projections and drafts. | Administration area; renders membership and share controls. |
 * | `AdministrationRolesAndPoliciesView` — `reactive_component` | Role and capability catalog, policy and binding drafts, review and inspection projections. | Administration area; renders reviewed configuration, inspection and simulation controls. |
 * | `AdministrationAuditView` — `reactive_component` | Authorized filtered audit pages, selection, continuation and export state. | Administration area; renders chronological rows, selected detail and audit-export control. |
 * | `GlobalSearchOverlay` — `reactive_component` | Retained workspace context, query, grouped authorized results, highlight and focus state. | Overlay mounted above the current perspective; emits destination selection or dismissal. |
 * | `ProductBacklogView` — `reactive_component` | Product hierarchy pages, Personas, horizons, controls, filters, selection and drag state; opens `SharedObjectPopup`. | Product Backlog perspective; renders Overview, Prioritization, Storyboard and Personas subviews. |
 * | `SharedObjectPopup` — `reactive_component` | Canonical object and context, revision, independent field/action projections, drafts and permitted collaboration data. | Overlay opened by supported Product, planning, delivery, search and report entry points; renders the shared object form and applicable dialogs. |
 * | `PlanView` — `reactive_component` | Local Project scope, authorized Now work, calendar pages, Sprint details, proposals, capacity and lifecycle projections. | Plan perspective; renders available-work rail, calendar, selected-Sprint details and existing dialogs. |
 * | `OutlineView` — `reactive_component` | Confirmed Project/Sprint, admitted work, separately authorized proposals, totals and action projections; opens `SharedObjectPopup`. | Outline perspective; renders Sprint selector, proposed-work rail and admitted Story/Task matrix. |
 * | `BoardView` — `reactive_component` | Confirmed Project/Sprint, admitted Tasks, workflow rules and revisions, permitted actions and personal arrangement; opens `SharedObjectPopup`. | Board perspective; renders workflow columns, cards, menus and completion confirmation. |
 * | `PeopleView` — `reactive_component` | Authorized Team/interval capacity, allocation projections, choices and origin-bound drafts. | People perspective; renders member lanes, People/Work presentation and permitted allocation forms. |
 * | `TimelineView` — `reactive_component` | Authorized interval-scoped calendar pages and selected-Sprint detail pages. | Timeline perspective; renders read-only Sprint bars, details and delivery entry controls. |
 * | `PulseView` — `reactive_component` | Confirmed report selection, authorized metrics, contributors, chart-local ranges and export decision. | Pulse perspective; renders charts, tables, comparison and inspection panels; uses Recharts and the existing download adapter. |
 * | `ForYouView` — `reactive_component` | Authorized assigned Tasks, bounded Messages projection and compact burndown samples; opens `SharedObjectPopup`. | For You perspective; renders Task groups, Messages and delivery-context entry controls. |
 * | `DeliveryReportingController` and `ArtifactDownloadAdapter` — `generated_artifact` | Independently authorized confirmed report selection and recomputed dataset. | JSON serialization produces the browser download `delivery-report.json`; no persistence target is implied. |
 * | `AdministrationDiscoveryController` and `ArtifactDownloadAdapter` — `generated_artifact` | Independently authorized audit filters and full permitted filtered event set. | Python CSV serialization produces the browser download `audit-events.csv`. |
 * | `AccountSessionController` — `generated_text` | Committed recovery challenge and validated signing, origin and SMTP configuration. | Generates a signed recovery link for the configured SMTP relay; challenge persistence does not establish delivery. |
 */

export {};
