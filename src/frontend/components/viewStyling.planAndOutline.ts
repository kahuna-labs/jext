/**
 * View styling contract
 *
 * The reusable MUI sx artifacts are owned by ./viewStyling:
 *
 * - workspaceShellSx: flex layout, zero minimum width, 100dvh minimum height,
 *   a visible 2px focus outline with 2px offset, and reduced-motion treatment
 *   for descendant animations, transitions, and scrolling.
 * - workspaceDrawerPaperSx: border-box sizing, width min(85vw, 320px) on
 *   extra-small screens and var(--workspace-drawer-width, 280px) from medium
 *   screens, with a maximum width of 100vw.
 * - workspaceContentSx: flexible column layout with zero minimum dimensions
 *   and automatic overflow.
 * - boardColumnsSx: flexible horizontal layout with zero minimum dimensions
 *   and horizontal scrolling.
 * - boardCardGridSx: two equal, shrinkable grid columns, start-aligned content,
 *   vertical scrolling, and zero minimum height.
 *
 * WorkspaceNavigation applies the shell, drawer, and content artifacts. It uses
 * a responsive MUI drawer, retains implemented resize controls, and omits empty
 * navigation headings. This implements sl-13-req-452.
 *
 * SignInForm, InvitationAndRecoveryForms, and AccountPage use readable, labeled
 * MUI forms with validation, pending states, and keyboard focus, including at
 * narrow widths.
 *
 * Administration views and AdministrationProductsView.ProductOwnerSelector use
 * contained lists, forms, and dialogs with readable labels, focus, and
 * pending/disabled states. Audit uses a dense chronological list, with detail
 * and export at the bottom.
 *
 * GlobalSearchOverlay is focused above the retained perspective and visually
 * distinguishes object groups, the selected result, and keyboard focus.
 *
 * ProductBacklogView uses a light content region and breadcrumb. Overview has
 * labeled goal and summary, a Personas panel, and stacked bordered Initiative
 * rows. Prioritization uses a narrow Initiative rail and bordered horizon cells:
 * pale lavender for Now, pale beige for Next, and pale gray for Later, with an
 * optional Done cell in the same grid. Storyboard uses horizontally scrollable
 * Epic columns, bounded Story rows, and compact cards colored by each Story's
 * own horizon.
 *
 * SharedObjectPopup uses contained, scrollable forms with distinct editable,
 * read-only, and unavailable controls. Activity and Attachments are mutually
 * exclusive, uploads are disabled, and confirmation and unsent-comment
 * safeguards are visible.
 *
 * PlanView places a narrow, scrollable Available Stories rail beside a
 * bordered, horizontally scrollable Sprint calendar on wide screens, with
 * selected-Sprint details below. Regions stack when needed. Draft is gray,
 * Planned blue, Active amber, Completed green, and Cancelled purple. Capacity
 * colors are accompanied by numbers and completeness text.
 *
 * OutlineView places the Sprint selector below the title. A narrow goal and
 * proposal rail sits beside a wider, vertically scrollable Story/Task matrix.
 * Long Task rows remain horizontally accessible. Cards are compact, and the
 * Contributor's own Tasks have a thicker border in the existing color.
 *
 * BoardView applies boardColumnsSx and boardCardGridSx. Each workflow column
 * has a usable minimum width, independent card scrolling, a saturated labeled
 * header, and a lightly tinted body. Backlog is gray, in progress amber, review
 * purple, and done green. Counts and personal-arrangement status share one slim
 * footer; completion and blocker meaning are also expressed in text or symbols.
 *
 * PeopleView provides readable Team and interval controls, member lanes, and
 * allocation details with contained scrolling and distinct read-only and
 * editable controls.
 *
 * TimelineView uses a fixed-width Project-label column beside a horizontally
 * scrollable date grid, a lifecycle legend, and chronologically arranged Sprint
 * bars. Selected details remain in a scrollable region below the calendar.
 *
 * PulseView keeps export feedback beside Export and renders responsive charts
 * and value tables with labeled units, visible unavailable states, and
 * accessible range controls.
 *
 * ForYouView renders compact Sprint Task columns alongside a bounded Messages
 * column, followed by reduced burndown charts. Blocked, Reassigned, and Review
 * signals retain textual meaning alongside color.
 */

export {};
