import type { SxProps, Theme } from "@mui/material/styles";
import { workspaceColors } from "./workspaceTheme";

export const workspaceBrandMarkSx: SxProps<Theme> = {
  display: "grid",
  placeItems: "center",
  width: 36,
  height: 36,
  flexShrink: 0,
  borderRadius: "9px",
  bgcolor: "primary.main",
  color: "primary.contrastText",
  fontSize: "1.125rem",
  fontWeight: 750,
};

export const workspaceToolbarSx: SxProps<Theme> = {
  display: "flex",
  flexWrap: "wrap",
  alignItems: "center",
  gap: 1.5,
  p: 1.5,
  bgcolor: "background.paper",
  border: 1,
  borderColor: "divider",
  borderRadius: "8px",
  minWidth: 0,
};

// Drawer resizing is personal presentation and must not mutate shared work.
export const workspaceShellSx: SxProps<Theme> = {
  display: "flex",
  minWidth: 0,
  minHeight: "100dvh",
  "& :focus-visible": {
    outline: "2px solid currentColor",
    outlineOffset: "2px",
  },
  "@media (prefers-reduced-motion: reduce)": {
    "& *, & *::before, & *::after": {
      animationDuration: "0.01ms",
      animationIterationCount: 1,
      transitionDuration: "0.01ms",
      scrollBehavior: "auto",
    },
  },
};

export const workspaceDrawerPaperSx: SxProps<Theme> = {
  boxSizing: "border-box",
  width: {
    xs: "min(85vw, 320px)",
    md: "var(--workspace-drawer-width, 280px)",
  },
  maxWidth: "100vw",
  bgcolor: workspaceColors.navigation,
  color: "common.white",
  "& .MuiTypography-overline, & .MuiTypography-body2, & .MuiButton-root": {
    color: workspaceColors.navigationMuted,
  },
  "& .MuiButton-root:hover, & .MuiButton-root[aria-current=page]": {
    bgcolor: workspaceColors.navigationActive,
    color: "common.white",
  },
  "& .MuiButton-root[aria-current=page]": {
    boxShadow: `inset 3px 0 ${workspaceColors.navigationAccent}`,
  },
  "& .MuiButton-root.Mui-disabled": { color: "#97a2be" },
  "& .MuiOutlinedInput-root": {
    bgcolor: "transparent",
    color: "common.white",
    "& .MuiOutlinedInput-notchedOutline": { borderColor: "#59617d" },
    "&:hover .MuiOutlinedInput-notchedOutline, &.Mui-focused .MuiOutlinedInput-notchedOutline": {
      borderColor: workspaceColors.navigationAccent,
    },
    "& .MuiSelect-select.Mui-disabled": { WebkitTextFillColor: workspaceColors.navigationMuted },
  },
  "& .MuiSelect-icon, & .MuiFormLabel-root, & .MuiFormLabel-root.Mui-focused": {
    color: workspaceColors.navigationMuted,
  },
  "& :focus-visible": { outlineColor: workspaceColors.navigationAccent },
};

export const workspaceContentSx: SxProps<Theme> = {
  display: "flex",
  flex: "1 1 0",
  flexDirection: "column",
  minWidth: 0,
  minHeight: 0,
  overflow: "auto",
};

export const boardColumnsSx: SxProps<Theme> = {
  display: "flex",
  flex: "1 1 0",
  minWidth: 0,
  minHeight: 0,
  overflowX: "auto",
  gap: 1.5,
  p: 1,
  border: 1,
  borderColor: "divider",
  borderRadius: "10px",
};

export const boardCardGridSx: SxProps<Theme> = {
  display: "grid",
  gridTemplateColumns: "repeat(2, minmax(0, 1fr))",
  alignContent: "start",
  overflowY: "auto",
  minHeight: 0,
  gap: 1,
  p: 1,
};

export const workCardActionSx = {
  minWidth: 30,
  minHeight: 30,
  px: 0.5,
  py: 0,
  color: "text.secondary",
  fontSize: "1rem",
  lineHeight: 1,
  "@media (pointer: coarse)": { minWidth: 44, minHeight: 44 },
} as const;

export const workCardTitleSx = {
  display: "-webkit-box",
  WebkitBoxOrient: "vertical",
  WebkitLineClamp: 3,
  overflow: "hidden",
  overflowWrap: "anywhere",
  fontWeight: 700,
  lineHeight: 1.25,
} as const;

export const workCardMetaSx = { fontSize: "0.6875rem", lineHeight: 1.35 } as const;

export const productHorizonTone = {
  now: { surface: "#f0eefb", edge: "#c5bdf1" },
  next: { surface: "#f6f0e7", edge: "#d9c4aa" },
  later: { surface: "#f0f2f5", edge: "#c9ced9" },
  done: { surface: "#eaf5ee", edge: "#b9d6c6" },
};

export const viewStylingInfo = [
  {
    recipient: "WorkspaceNavigation",
    staticStylingContract:
      "Apply workspaceShellSx, workspaceDrawerPaperSx and workspaceContentSx; use a usable responsive MUI drawer and content region, retain implemented resize controls, visible focus and reduced-motion treatment. Omit empty navigation headings. This implements sl-13-req-452.",
  },
  {
    recipient: "SignInForm, InvitationAndRecoveryForms, AccountPage",
    staticStylingContract:
      "Use readable, labeled MUI forms with visible validation, pending states and keyboard focus; keep content usable at narrow widths.",
  },
  {
    recipient:
      "Administration views and AdministrationProductsView.ProductOwnerSelector",
    staticStylingContract:
      "Use contained lists, forms and dialogs with readable labels, focus and pending/disabled states. Audit remains a dense chronological list with detail and export at the bottom.",
  },
  {
    recipient: "GlobalSearchOverlay",
    staticStylingContract:
      "Render a focused overlay above the retained perspective, with visually distinct object groups, selected result and keyboard focus.",
  },
  {
    recipient: "ProductBacklogView",
    staticStylingContract:
      "Use a light content region and breadcrumb. Overview has labeled goal/summary, Personas panel and stacked bordered Initiative rows. Prioritization uses a narrow Initiative rail and bordered horizon cells; Now is pale lavender, Next pale beige and Later pale gray, with optional Done in the same grid. Storyboard uses horizontally scrollable Epic columns, bounded Story rows and compact cards colored by each Story’s own horizon.",
  },
  {
    recipient: "SharedObjectPopup",
    staticStylingContract:
      "Use contained, scrollable forms with distinct editable, read-only and unavailable controls; keep Activity and Attachments mutually exclusive and uploads disabled. Provide visible confirmation and unsent-comment safeguards.",
  },
  {
    recipient: "PlanView",
    staticStylingContract:
      "On wide screens place a narrow scrollable Available Stories rail beside the bordered, horizontally scrollable Sprint calendar; place selected-Sprint details below it. Stack regions when needed. Use Draft gray, Planned blue, Active amber, Completed green and Cancelled purple; accompany capacity colors with numbers and completeness text.",
  },
  {
    recipient: "OutlineView",
    staticStylingContract:
      "Place the Sprint selector below the title. Use a narrow goal/proposal rail and a wider vertically scrollable Story/Task matrix; keep long Task rows horizontally accessible. Use compact cards and a thicker existing-color border for the Contributor’s own Tasks.",
  },
  {
    recipient: "BoardView",
    staticStylingContract:
      "Apply boardColumnsSx and boardCardGridSx; give each workflow column a usable minimum width, independent card scrolling, saturated labeled header and lightly tinted body. Use gray for backlog, amber for in progress, purple for review and green for done. Keep counts and personal-arrangement status in one slim footer; display completion and blocker meaning in text or symbols as well as color.",
  },
  {
    recipient: "PeopleView",
    staticStylingContract:
      "Provide readable Team and interval controls, member lanes and allocation details with contained scrolling and distinct read-only versus editable controls.",
  },
  {
    recipient: "TimelineView",
    staticStylingContract:
      "Use a fixed-width Project-label column beside a horizontally scrollable date grid, lifecycle legend and chronologically arranged Sprint bars. Keep selected details in a scrollable region below the calendar.",
  },
  {
    recipient: "PulseView",
    staticStylingContract:
      "Keep export feedback beside Export; render responsive charts and value tables with labeled units, visible unavailable states and accessible range controls.",
  },
  {
    recipient: "ForYouView",
    staticStylingContract:
      "Render compact Sprint Task columns alongside a bounded Messages column, followed by reduced burndown charts. Preserve textual Blocked, Reassigned and Review signals alongside their colors.",
  },
] as const;
