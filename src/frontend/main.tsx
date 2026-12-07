import * as React from "react";
import { createRoot } from "react-dom/client";
import { Alert, Box, Button, CssBaseline, Paper, Stack, Typography } from "@mui/material";
import { ThemeProvider } from "@mui/material/styles";
import { workspaceColors, workspaceTheme } from "./components/workspaceTheme";
import { workspaceBrandMarkSx } from "./components/viewStyling";
import { QueryClientProvider } from "@tanstack/react-query";
import { queryClient } from "./queries/QueryClient";
import { SessionBootstrapCoordinator } from "./coordinators/SessionBootstrapCoordinator";
import { sessionCoordinatorBindingStore } from "./contracts/dependencyInjection";
import { restoreCommittedSession, useCommittedSession } from "./mutations/AccountSignInMutation";
import type { AuthenticatedSessionIdentityBrowserProjection } from "./models/browserProjections";
import { SignInForm } from "./components/account/SignInForm";
import { InvitationAndRecoveryForms } from "./components/account/InvitationAndRecoveryForms";
import { WorkspaceNavigation } from "./components/shell/WorkspaceNavigation";
import {
  GuardContextCleanupCoordinator,
  GuardContextProvider,
  useActiveGuardContext,
} from "./coordinators/GuardContextCleanupCoordinator";

function WorkspaceLifecycle(): React.ReactElement {
  const guardContext = useActiveGuardContext();
  const session = useCommittedSession();
  const [restoration, setRestoration] = React.useState<"checking" | "ready" | "unavailable">("checking");
  const [restorePending, setRestorePending] = React.useState(false);
  const restorationSequence = React.useRef(0);
  const mounted = React.useRef(false);
  const checkSession = React.useCallback(async () => {
    const sequence = ++restorationSequence.current;
    setRestorePending(true);
    const result = await restoreCommittedSession();
    if (mounted.current && sequence === restorationSequence.current) {
      setRestoration(result === "unavailable" ? "unavailable" : "ready");
      setRestorePending(false);
    }
  }, []);
  React.useEffect(() => {
    mounted.current = true;
    void checkSession();
    return () => { mounted.current = false; restorationSequence.current++; };
  }, [checkSession]);
  const [failedSession, setFailedSession] = React.useState<AuthenticatedSessionIdentityBrowserProjection | null>(null);
  const onBootstrapFailure = React.useCallback((failed: AuthenticatedSessionIdentityBrowserProjection) => {
    setFailedSession(failed);
  }, []);
  const onDiscoveryRecovered = React.useCallback(() => setFailedSession(null), []);
  const binding = React.useSyncExternalStore(
    sessionCoordinatorBindingStore.subscribe,
    sessionCoordinatorBindingStore.getSnapshot,
    () => null,
  );
  const coordinator = session !== null && binding !== null &&
    session.accountId === binding.session.accountId &&
    session.sessionId === binding.session.sessionId &&
    session.originatingAttemptId === binding.session.originatingAttemptId
    ? binding.coordinator : null;
  const bootstrapFailed = session !== null && failedSession !== null &&
    session.accountId === failedSession.accountId &&
    session.sessionId === failedSession.sessionId &&
    session.originatingAttemptId === failedSession.originatingAttemptId;
  return React.createElement(
    React.Fragment,
    null,
    React.createElement(SessionBootstrapCoordinator, { guardContext, onFailure: onBootstrapFailure }),
    React.createElement(GuardContextCleanupCoordinator),
    session === null && restoration === "checking"
      ? React.createElement("div", { role: "status" }, "Checking session…")
      : session === null
      ? React.createElement(
          Box,
          { component: "main", sx: {
            minHeight: "100dvh", display: "grid", placeItems: "center", px: 2, py: { xs: 4, sm: 7 },
            backgroundImage: `radial-gradient(ellipse at 15% 15%, ${workspaceColors.brandTint}, transparent 60%)`,
          } },
          React.createElement(Stack, { spacing: 2, sx: { width: "100%", maxWidth: 680, alignItems: "center" } },
            React.createElement(Stack, { direction: "row", spacing: 1.25, alignItems: "center", sx: { width: "100%", maxWidth: 460 } },
              React.createElement(Box, { "aria-hidden": true, sx: workspaceBrandMarkSx }, "J"),
              React.createElement(Typography, { variant: "h6", variantMapping: { h6: "p" } }, "Jext"),
            ),
            React.createElement(Paper, { variant: "outlined", sx: {
              width: "100%", maxWidth: 460, p: { xs: 2.5, sm: 4 }, boxShadow: workspaceColors.raisedShadow,
            } },
              React.createElement(Stack, { spacing: 2 },
                restoration === "unavailable" && React.createElement(
                  Alert, { severity: "warning", role: "alert", action: React.createElement(
                    Button, { type: "button", disabled: restorePending, onClick: () => void checkSession() }, "Retry session",
                  ) }, "Session confirmation is unavailable.",
                ),
                React.createElement(SignInForm),
              ),
            ),
            React.createElement(Paper, { variant: "outlined", sx: { width: "100%", p: { xs: 2.5, sm: 3 } } },
              React.createElement(InvitationAndRecoveryForms),
            ),
          ),
        )
      : coordinator !== null
        ? React.createElement(
            React.Fragment,
            null,
            React.createElement(WorkspaceNavigation, { accessContextCoordinator: coordinator, onDiscoveryRecovered }),
            bootstrapFailed && React.createElement("div", { role: "alert" }, "Workspace initialization could not be completed."),
          )
        : React.createElement("div", { role: bootstrapFailed ? "alert" : "status" },
            bootstrapFailed ? "Session confirmation is unavailable." : "Confirming session…"),
  );
}

const container = document.getElementById("root");

if (container === null) {
  throw new Error("The application root element is missing.");
}

createRoot(container).render(
  React.createElement(
    ThemeProvider,
    { theme: workspaceTheme },
    React.createElement(CssBaseline),
    React.createElement(
      QueryClientProvider,
      { client: queryClient },
      React.createElement(GuardContextProvider, {
        children: React.createElement(WorkspaceLifecycle),
      }),
    ),
  ),
);
