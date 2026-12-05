import { alpha, createTheme } from "@mui/material/styles";

export const workspaceColors = {
  brand: "#4f46c8",
  brandDark: "#38309b",
  brandTint: "#eeedfc",
  canvas: "#f5f6fa",
  surface: "#ffffff",
  subtle: "#f8f9fc",
  ink: "#20263d",
  muted: "#626b80",
  border: "#e0e4ed",
  navigation: "#1d2340",
  navigationMuted: "#b9c3de",
  navigationActive: "#343c63",
  navigationAccent: "#bac2ff",
  shadow: "0 2px 8px rgba(32, 38, 61, .04)",
  raisedShadow: "0 8px 28px rgba(32, 38, 61, .09)",
};

const colors = workspaceColors;

export const workspaceTheme = createTheme({
  palette: {
    primary: { main: colors.brand, dark: colors.brandDark, light: colors.brandTint, contrastText: "#fff" },
    secondary: { main: colors.muted },
    background: { default: colors.canvas, paper: colors.surface },
    text: { primary: colors.ink, secondary: colors.muted },
    divider: colors.border,
    success: { main: "#23735a" },
    warning: { main: "#9a5b13" },
    error: { main: "#b13b46" },
    info: { main: "#315f91" },
  },
  shape: { borderRadius: 12 },
  typography: {
    fontFamily: '"Inter", "Segoe UI", system-ui, -apple-system, sans-serif',
    h4: { fontSize: "2rem", fontWeight: 750, letterSpacing: "-0.04em", lineHeight: 1.2 },
    h5: { fontSize: "1.65rem", fontWeight: 750, letterSpacing: "-0.035em", lineHeight: 1.25 },
    h6: { fontSize: "1rem", fontWeight: 700, letterSpacing: "-0.015em" },
    subtitle2: { fontSize: "0.8125rem", fontWeight: 700 },
    body1: { fontSize: "0.875rem", lineHeight: 1.65 },
    body2: { fontSize: "0.8125rem", lineHeight: 1.6 },
    overline: { fontSize: "0.65rem", fontWeight: 700, letterSpacing: "0.12em", lineHeight: 2 },
    button: { fontWeight: 650, textTransform: "none", letterSpacing: 0 },
    caption: { lineHeight: 1.45 },
  },
  components: {
    MuiCssBaseline: {
      styleOverrides: {
        body: { WebkitFontSmoothing: "antialiased" },
        "#root": { minHeight: "100dvh" },
        "*:focus-visible": { outline: `2px solid ${colors.brand}`, outlineOffset: 3 },
        "::selection": { backgroundColor: colors.brandTint, color: colors.ink },
        "@media (prefers-reduced-motion: reduce)": {
          "*, *::before, *::after": {
            scrollBehavior: "auto !important",
            animationDuration: "0.01ms !important",
            transitionDuration: "0.01ms !important",
          },
        },
      },
    },
    MuiButton: {
      defaultProps: { disableElevation: true },
      styleOverrides: {
        root: {
          minHeight: 40, borderRadius: 8, paddingInline: 16,
          "@media (pointer: coarse)": { minHeight: 44 },
        },
        sizeSmall: { minHeight: 36, paddingInline: 12 },
        outlined: { borderColor: colors.border, backgroundColor: colors.surface },
        contained: { "&:hover": { boxShadow: colors.shadow } },
      },
    },
    MuiIconButton: { styleOverrides: { root: { minWidth: 40, minHeight: 40, borderRadius: 8 } } },
    MuiPaper: { styleOverrides: { root: { backgroundImage: "none" } } },
    MuiTextField: { defaultProps: { size: "small" } },
    MuiOutlinedInput: {
      styleOverrides: {
        root: {
          backgroundColor: colors.surface, borderRadius: 8, fontSize: "0.875rem",
          "&.Mui-focused": { boxShadow: `0 0 0 3px ${alpha(colors.brand, 0.1)}` },
        },
        notchedOutline: { borderColor: colors.border },
      },
    },
    MuiFormHelperText: { styleOverrides: { root: { marginLeft: 0, lineHeight: 1.5 } } },
    MuiChip: { styleOverrides: { root: { fontWeight: 650, borderRadius: 6 }, sizeSmall: { height: 26 } } },
    MuiAlert: {
      styleOverrides: {
        root: { borderRadius: 10, alignItems: "center", border: "1px solid transparent" },
        message: { minWidth: 0, overflowWrap: "anywhere" },
        standardSuccess: { backgroundColor: "#d2eddf", borderColor: "#75b998", color: "#174d39" },
        standardInfo: { backgroundColor: "#d6e6fb", borderColor: "#88b3ea", color: "#234f84" },
        standardWarning: { backgroundColor: "#ffebc2", borderColor: "#e3b457", color: "#704309" },
        standardError: { backgroundColor: "#f8dadd", borderColor: "#d7858f", color: "#882d3a" },
      },
    },
    MuiTableContainer: { styleOverrides: { root: { border: `1px solid ${colors.border}`, borderRadius: 10 } } },
    MuiTableCell: {
      styleOverrides: {
        root: { borderColor: colors.border, padding: "12px 16px", fontVariantNumeric: "tabular-nums" },
        head: { color: colors.muted, fontWeight: 700, fontSize: "0.75rem", backgroundColor: colors.subtle },
      },
    },
    MuiDialog: { styleOverrides: { paper: { borderRadius: 16, boxShadow: colors.raisedShadow } } },
    MuiDialogTitle: {
      styleOverrides: { root: { fontSize: "1.125rem", fontWeight: 700, borderBottom: `1px solid ${colors.border}` } },
    },
    MuiDialogActions: {
      styleOverrides: { root: { borderTop: `1px solid ${colors.border}`, flexWrap: "wrap", gap: 8, padding: "16px 24px" } },
    },
    MuiMenu: { styleOverrides: { paper: { border: `1px solid ${colors.border}`, boxShadow: colors.raisedShadow } } },
  },
});
