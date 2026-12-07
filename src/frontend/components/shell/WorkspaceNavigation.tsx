import * as React from "react";
import {
  Alert,
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Drawer,
  FormControl,
  InputLabel,
  List,
  ListItemButton,
  ListItemText,
  MenuItem,
  Select,
  Stack,
  Tab,
  Tabs,
  TextField,
  Typography,
  useMediaQuery,
  useTheme,
} from "@mui/material";

import { WorkspaceContextInterface } from "../../api/WorkspaceContextInterface";
import { DeliveryScopeInterface } from "../../api/DeliveryScopeInterface";
import { ProductBacklogInterface } from "../../api/ProductBacklogInterface";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { sessionCoordinatorBindingStore } from "../../contracts/dependencyInjection";
import { AccessContextCoordinator } from "../../coordinators/AccessContextCoordinator";
import { AccountSessionActionMutation, sessionActionFailureMessage } from "../../mutations/AccountSessionActionMutation";
import { useCommittedSession } from "../../mutations/AccountSignInMutation";
import type { AcceptedWorkspaceDeliveryContextBrowserProjection, AuthorizedSearchDestinationBrowserProjection } from "../../models/browserProjections";
import { withResolvedSprint } from "../../state/deliverySelection";
import { UseWorkspaceUiStore } from "../../state/useWorkspaceUiStore";
import type { WorkspaceNavigationRuntimeStore } from "../../state/workspaceContracts";
import { GlobalSearchOverlay } from "../search/GlobalSearchOverlay";
import { AccountPage } from "../account/AccountPage";
import { AdministrationAccountsView } from "../admin/AdministrationAccountsView";
import { AdministrationProductsView } from "../admin/AdministrationProductsView";
import { AdministrationProjectsView } from "../admin/AdministrationProjectsView";
import { AdministrationTeamsView } from "../admin/AdministrationTeamsView";
import { AdministrationRolesAndPoliciesView } from "../admin/AdministrationRolesAndPoliciesView";
import { AdministrationAuditView } from "../admin/AdministrationAuditView";
import { ProductBacklogView } from "../product/ProductBacklogView";
import { PlanView } from "../planning/PlanView";
import { OutlineView } from "../delivery/OutlineView";
import { BoardView } from "../delivery/BoardView";
import { ForYouView } from "../delivery/ForYouView";
import { PeopleView } from "../people/PeopleView";
import { TimelineView } from "../timeline/TimelineView";
import { PulseView } from "../reporting/PulseView";
import {
  workspaceBrandMarkSx,
  workspaceContentSx,
  workspaceDrawerPaperSx,
  workspaceShellSx,
} from "../viewStyling";

type Perspective = Parameters<
  WorkspaceNavigationRuntimeStore["acceptPerspective"]
>[0];

type SelectionEvent = Readonly<{
  target: Readonly<{ value: string }>;
}>;

// These are contract identifiers. Each control still requires its matching
// server-projected decision and current resource revision.
const productActionIds = {
  handoff: { epic: "product_handoff", story: "product_handoff", task: "product_handoff" },
  removeProposal: "product_handoff",
} as const;

type WorkspaceNavigationHandle = {
  workspace(event: SelectionEvent): void;
  project(event: SelectionEvent): void;
  perspective(perspective: Perspective): void;
  openSearch(): void;
  logout(): void;
};

type WorkspaceNavigationProps = {
  accessContextCoordinator?: AccessContextCoordinator;
  onDiscoveryRecovered?: () => void;
  children?: React.ReactNode;
};

type DiscoveryRequest = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  projectId?: string;
}>;

type Feedback = Readonly<{
  severity: "info" | "warning";
  message: string;
}>;

const navigationGroups: readonly Readonly<{ label: string; entries: readonly Perspective[] }>[] = [
  { label: "Workspace", entries: ["For You", "Product Backlog", "People", "Timeline", "Pulse"] },
  { label: "Delivery", entries: ["Plan", "Outline", "Board"] },
  { label: "Manage", entries: ["Administration", "Account"] },
];

function sameOrigin(
  current: AcceptedWorkspaceDeliveryContextBrowserProjection | null,
  origin: AcceptedWorkspaceDeliveryContextBrowserProjection | null,
): boolean {
  return current === origin;
}

export const WorkspaceNavigation = React.forwardRef<
  WorkspaceNavigationHandle,
  WorkspaceNavigationProps
>(function WorkspaceNavigation({ accessContextCoordinator: providedCoordinator, onDiscoveryRecovered, children }, ref) {
  const theme = useTheme();
  const queryClient = useQueryClient();
  const wide = useMediaQuery(theme.breakpoints.up("md"));
  const acceptedContext = UseWorkspaceUiStore((state) => state.acceptedContext);
  const restoringSelectionSessionId = UseWorkspaceUiStore((state) => state.restoringSelectionSessionId);
  const liveFeedback = UseWorkspaceUiStore((state) => state.liveDeliveryFeedback);
  const committedSession = useCommittedSession();
  const binding = React.useSyncExternalStore(
    sessionCoordinatorBindingStore.subscribe,
    sessionCoordinatorBindingStore.getSnapshot,
    () => null,
  );
  const currentBinding = binding !== null && committedSession !== null &&
    binding.session.accountId === committedSession.accountId &&
    binding.session.sessionId === committedSession.sessionId &&
    binding.session.originatingAttemptId === committedSession.originatingAttemptId ? binding : null;
  const accessContextCoordinator = currentBinding !== null &&
    (providedCoordinator === undefined || providedCoordinator === currentBinding.coordinator) &&
    (acceptedContext === null ||
      (currentBinding.session.accountId === acceptedContext.actorId &&
        currentBinding.session.sessionId === acceptedContext.sessionId))
      ? currentBinding.coordinator : undefined;
  const context = acceptedContext !== null && currentBinding !== null &&
    currentBinding.coordinator === accessContextCoordinator &&
    currentBinding.session.accountId === acceptedContext.actorId &&
    currentBinding.session.sessionId === acceptedContext.sessionId
    ? acceptedContext : null;
  const workspaceContext = React.useMemo(() => new WorkspaceContextInterface(), []);
  const deliveryScope = React.useMemo(() => new DeliveryScopeInterface(), []);
  const productBacklog = React.useMemo(() => new ProductBacklogInterface(), []);
  const searchRef = React.useRef<React.ElementRef<typeof GlobalSearchOverlay>>(null);
  const searchButtonRef = React.useRef<HTMLButtonElement>(null);
  const mainRef = React.useRef<HTMLElement>(null);
  const searchOpenRef = React.useRef(false);
  const requestGeneration = React.useRef(0);
  const mountedRef = React.useRef(false);
  const [drawerOpen, setDrawerOpen] = React.useState(false);
  const [drawerWidth, setDrawerWidth] = React.useState(280);
  const [feedback, setFeedback] = React.useState<Feedback | null>(null);
  const [pendingSelection, setPendingSelection] = React.useState(false);
  const [projectChooserOpen, setProjectChooserOpen] = React.useState(false);
  const [projectSearch, setProjectSearch] = React.useState("");
  const [pendingDiscoveryRefresh, setPendingDiscoveryRefresh] = React.useState(false);
  const discoveryRefreshRef = React.useRef(false);
  const [pendingLogout, setPendingLogout] = React.useState(false);
  const logoutPendingRef = React.useRef(false);
  const [administrationPage, setAdministrationPage] = React.useState(0);
  const [searchProduct, setSearchProduct] = React.useState<Readonly<{
    actorId: string; sessionId: string; workspaceId: string;
    product: Readonly<{ id: string; name?: string; goal?: string; summary?: string }>;
    selectionId: string;
  }> | null>(null);
  const [, refreshDiscovery] = React.useReducer((value: number) => value + 1, 0);
  React.useEffect(() => queryClient.getQueryCache().subscribe((event) => {
    if ((event.type === "added" || event.type === "removed" || event.type === "updated") &&
        event.query.queryKey[0] === "access-context" &&
        (event.query.queryKey[1] === "discovery" || event.query.queryKey[1] === "workspace-choices")) {
      refreshDiscovery();
    }
  }), [queryClient]);
  const discovery = context === null ? undefined : accessContextCoordinator?.currentDiscovery(context);
  const workspaceChoices = accessContextCoordinator?.currentWorkspaceChoices();
  const projectChoices = discovery?.projectChoices ?? [];
  const projectTerm = projectSearch.trim().toLowerCase();
  const matchingProjects = projectChoices.filter((choice) => `${choice.label} ${choice.id}`.toLowerCase().includes(projectTerm));
  const restoringSelection = context !== null && context.sessionId === restoringSelectionSessionId;
  const teamChoices = useQuery({
    queryKey: ["people-team-choices", context?.actorId, context?.sessionId, context?.workspaceId],
    enabled: context !== null && context.perspective === "People" && discovery !== undefined,
    staleTime: Infinity,
    retry: false,
    queryFn: async () => {
      if (context === null) throw new Error("A confirmed workspace is required");
      return workspaceContext.discoverTeams({ actorId: context.actorId, sessionId: context.sessionId, workspaceId: context.workspaceId });
    },
  });

  React.useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      requestGeneration.current += 1;
    };
  }, []);

  React.useEffect(() => {
    setSearchProduct(null);
  }, [context?.actorId, context?.sessionId, context?.workspaceId]);

  React.useEffect(() => {
    requestGeneration.current += 1;
    setFeedback(null);
    setPendingSelection(false);
    setProjectChooserOpen(false);
  }, [context?.actorId, context?.sessionId, context?.workspaceId]);

  React.useEffect(() => {
    if (wide) setDrawerOpen(false);
  }, [wide]);

  const requestDiscovery = React.useCallback(
    async (
      origin: AcceptedWorkspaceDeliveryContextBrowserProjection | null,
      request: DiscoveryRequest,
      stillCurrent?: () => boolean,
      requiredPerspective?: Perspective,
      selectCurrentSprint = false,
    ): Promise<boolean> => {
      const coordinator = accessContextCoordinator;
      if (coordinator === undefined) {
        setFeedback({
          severity: "warning",
          message: "Workspace discovery is unavailable.",
        });
        return false;
      }

      const generation = ++requestGeneration.current;
      const coordinatorGeneration = coordinator.beginDiscoverySelection();
      setPendingSelection(true);
      setFeedback({ severity: "info", message: "Requesting discovery…" });
      const activeRequest = () => mountedRef.current && generation === requestGeneration.current;
      const currentRequest = () => activeRequest() && (stillCurrent === undefined || stillCurrent());
      const validOrigin = () => selectCurrentSprint && request.projectId !== undefined
        ? coordinator.isCurrentDiscoverySelection(coordinatorGeneration, request)
        : sameOrigin(UseWorkspaceUiStore.getState().acceptedContext, origin);

      try {
        const result = await workspaceContext.discover(request);
        if (!currentRequest() || !validOrigin()) {
          return false;
        }

        if (requiredPerspective !== undefined) {
          const posture = result.kind === "confirmed" ? result.value.perspectives.find(
            (entry) => entry.perspective === requiredPerspective,
          ) : undefined;
          if (posture === undefined || posture.decision !== "allowed" || posture.posture === "HIDDEN") {
            setFeedback({ severity: "warning", message: "The destination perspective is unavailable or denied." });
            return false;
          }
        }

        coordinator.reconcileDiscovery(result, request, coordinatorGeneration);

        const accepted = UseWorkspaceUiStore.getState().acceptedContext;
        if (
          result.kind === "confirmed" && accepted !== null && accepted !== origin &&
          accepted.actorId === request.actorId &&
          accepted.sessionId === request.sessionId &&
          accepted.workspaceId === request.workspaceId &&
          (request.projectId === undefined || accepted.projectId === request.projectId) &&
          coordinator.currentDiscovery(accepted) !== undefined
        ) {
          if (selectCurrentSprint && request.projectId !== undefined) {
            try {
              await coordinator.selectProjectSprint({ ...request, projectId: request.projectId }, coordinatorGeneration);
            } catch {
              if (activeRequest() && validOrigin()) setFeedback({ severity: "warning", message: "The project is selected. Choose a Sprint to continue." });
              return true;
            }
          }
          if (activeRequest()) setFeedback(null);
          return true;
        } else {
          setFeedback({ severity: "warning", message: result.kind === "denied"
            ? "The requested selection was denied."
            : "The requested selection is unavailable or could not be confirmed." });
          return false;
        }
      } catch {
        if (currentRequest() && validOrigin()) {
          setFeedback({
            severity: "warning",
            message: "Discovery is unavailable or could not be confirmed.",
          });
        }
        return false;
      } finally {
        if (mountedRef.current && generation === requestGeneration.current) setPendingSelection(false);
      }
    },
    [accessContextCoordinator, workspaceContext],
  );

  const workspace = React.useCallback(
    (event: SelectionEvent): void => {
      const origin = UseWorkspaceUiStore.getState().acceptedContext;
      if (binding === null || accessContextCoordinator !== binding.coordinator ||
          (origin !== null && (origin.actorId !== binding.session.accountId || origin.sessionId !== binding.session.sessionId)) ||
          !workspaceChoices?.some((choice) => choice.id === event.target.value)) {
        setFeedback({ severity: "warning", message: "No workspace context is confirmed." });
        return;
      }
      void requestDiscovery(origin, {
        actorId: binding.session.accountId,
        sessionId: binding.session.sessionId,
        workspaceId: event.target.value,
      });
    },
    [requestDiscovery, binding, accessContextCoordinator, workspaceChoices],
  );

  const project = React.useCallback(
    (event: SelectionEvent): void => {
      const origin = UseWorkspaceUiStore.getState().acceptedContext;
      if (origin === null || discovery === undefined ||
          !discovery.projectChoices.some((choice) => choice.id === event.target.value)) {
        setFeedback({ severity: "warning", message: "No workspace context is confirmed." });
        return;
      }
      void requestDiscovery(origin, {
        actorId: origin.actorId,
        sessionId: origin.sessionId,
        workspaceId: origin.workspaceId,
        projectId: event.target.value,
      }, undefined, undefined, true);
    },
    [requestDiscovery, discovery],
  );

  const openProjectChooser = projectChoices.length === 0 ? undefined : () => {
    setProjectSearch("");
    setProjectChooserOpen(true);
  };

  const retryDiscovery = React.useCallback((): void => {
    if (accessContextCoordinator === undefined || discoveryRefreshRef.current) return;
    discoveryRefreshRef.current = true;
    setPendingDiscoveryRefresh(true);
    setFeedback({ severity: "info", message: "Refreshing workspace discovery…" });
    void accessContextCoordinator.discover().then(() => {
      if (mountedRef.current && sessionCoordinatorBindingStore.getSnapshot()?.coordinator === accessContextCoordinator) {
        if (accessContextCoordinator.currentWorkspaceChoices() === undefined) {
          setFeedback({ severity: "warning", message: "Workspace discovery is still unavailable." });
        } else {
          setFeedback(null);
          onDiscoveryRecovered?.();
        }
      }
    }).catch(() => {
      if (mountedRef.current && sessionCoordinatorBindingStore.getSnapshot()?.coordinator === accessContextCoordinator) {
        setFeedback({ severity: "warning", message: "Workspace discovery could not be refreshed." });
      }
    }).finally(() => {
      discoveryRefreshRef.current = false;
      if (mountedRef.current) setPendingDiscoveryRefresh(false);
    });
  }, [accessContextCoordinator, onDiscoveryRecovered]);

  const perspective = React.useCallback((next: Perspective): void => {
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    const entry = current === null ? undefined : accessContextCoordinator?.currentDiscovery(current)
      ?.value.perspectives.find((item) => item.perspective === next);
    if (current === null || entry === undefined || entry.decision !== "allowed" || entry.posture === "HIDDEN") {
      setFeedback({ severity: "warning", message: entry?.decision === "denied"
        ? "This perspective is denied." : "This perspective is unavailable." });
      return;
    }
    requestGeneration.current += 1;
    accessContextCoordinator?.beginDiscoverySelection();
    setPendingSelection(false);
    UseWorkspaceUiStore.getState().acceptPerspective(next, current);
    setFeedback(null);
    setDrawerOpen(false);
  }, [accessContextCoordinator]);

  const selectPeopleTeam = React.useCallback((event: SelectionEvent): void => {
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    if (context === null || current !== context || accessContextCoordinator?.currentDiscovery(current) === undefined || teamChoices.isStale || teamChoices.isFetching ||
        teamChoices.isError || teamChoices.data?.kind !== "allowed" ||
        !teamChoices.data.teams.some((team) => team.id === event.target.value)) return;
    UseWorkspaceUiStore.getState().acceptContext({ ...current, teamId: event.target.value });
  }, [accessContextCoordinator, context, teamChoices.data, teamChoices.isStale, teamChoices.isFetching, teamChoices.isError]);

  const logout = React.useCallback((): void => {
    if (logoutPendingRef.current || binding === null || accessContextCoordinator !== binding.coordinator) return;
    const origin = binding.session;
    logoutPendingRef.current = true;
    setPendingLogout(true);
    setFeedback({ severity: "info", message: "Ending session…" });
    const mutation = new AccountSessionActionMutation(queryClient, binding.coordinator);
    void mutation.revoke({ actorId: origin.accountId, accountId: origin.accountId,
      sessionId: origin.sessionId, listKind: "logout" }).then(() => {
      if (mountedRef.current && sessionCoordinatorBindingStore.getSnapshot() === binding) {
        setFeedback({ severity: "warning", message: "Session termination has not yet been confirmed." });
      }
    }).catch((error: unknown) => {
      if (mountedRef.current && sessionCoordinatorBindingStore.getSnapshot() === binding) {
        setFeedback({ severity: "warning", message: sessionActionFailureMessage(error, "Session termination") });
      }
    }).finally(() => {
      logoutPendingRef.current = false;
      if (mountedRef.current) setPendingLogout(false);
    });
  }, [binding, accessContextCoordinator, queryClient]);

  // 
  const openSearch = React.useCallback((): void => {
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    const overlay = searchRef.current;
    if (current === null || accessContextCoordinator?.currentDiscovery(current) === undefined || overlay === null || searchOpenRef.current) return;

    overlay.open(current);
    searchOpenRef.current = true;
  }, [accessContextCoordinator]);

  const focusSearch = React.useCallback((): void => {
    if (searchButtonRef.current?.isConnected && !searchButtonRef.current.disabled) searchButtonRef.current.focus();
  }, []);

  const onOpenSearchDestination = React.useCallback(async (
    result: AuthorizedSearchDestinationBrowserProjection,
    origin: AcceptedWorkspaceDeliveryContextBrowserProjection,
    stillCurrent?: () => boolean,
  ): Promise<void> => {
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    if (!sameOrigin(current, origin) || current === null) throw new Error("Search context is no longer current");
    if (result.objectType === "product") {
      const read = await productBacklog.readHierarchy({
        actorId: current.actorId, workspaceId: current.workspaceId, productId: result.id,
        branchType: "product", branchId: result.id,
      });
      if (read.status !== "confirmed") {
        const status = read.status === "unavailable" ? 503 :
          read.status === "rejected" && (read.error === 401 || read.error === 403) ? read.error : undefined;
        throw Object.assign(new Error("The Product destination could not be confirmed"), { status });
      }
      if (!sameOrigin(UseWorkspaceUiStore.getState().acceptedContext, current) ||
          (stillCurrent !== undefined && !stillCurrent())) throw new Error("Search context is no longer current");
      const posture = accessContextCoordinator?.currentDiscovery(current)?.value.perspectives.find(
        (entry) => entry.perspective === "Product Backlog",
      );
      if (posture?.decision !== "allowed" || posture.posture === "HIDDEN") {
        throw new Error("The Product destination is unavailable or denied");
      }
      const directory = accessContextCoordinator?.currentDiscovery(current)?.value.productDirectory;
      if (directory?.decision !== "allowed" || !directory.products.some((item) => item.id === result.id)) {
        throw new Error("The Product directory is unavailable or no longer includes this Product");
      }
      const fields = read.data.product;
      setSearchProduct({ actorId: current.actorId, sessionId: current.sessionId,
        workspaceId: current.workspaceId, selectionId: crypto.randomUUID(), product: {
          id: result.id,
          ...(fields?.name === undefined ? {} : { name: fields.name }),
          ...(fields?.goal === undefined ? {} : { goal: fields.goal }),
          ...(fields?.summary === undefined ? {} : { summary: fields.summary }),
        } });
      UseWorkspaceUiStore.getState().acceptPerspective("Product Backlog", current);
      return;
    }
    if (result.objectType === "sprint") {
      const sprintOrigin = { actorId: current.actorId, sessionId: current.sessionId,
        workspaceId: current.workspaceId, projectId: result.context.projectId,
        sprintId: result.id, requestId: crypto.randomUUID() };
      const resolved = await deliveryScope.resolveSprint(sprintOrigin);
      if (!sameOrigin(UseWorkspaceUiStore.getState().acceptedContext, current) ||
          (stillCurrent !== undefined && !stillCurrent())) throw new Error("Search context is no longer current");
      const confirmed = await requestDiscovery(current, {
        actorId: current.actorId, sessionId: current.sessionId, workspaceId: current.workspaceId,
        projectId: result.context.projectId,
      }, stillCurrent, "Board");
      const selected = UseWorkspaceUiStore.getState().acceptedContext;
      if (!confirmed || selected === null || selected.actorId !== current.actorId ||
          selected.sessionId !== current.sessionId || selected.workspaceId !== current.workspaceId ||
          selected.projectId !== result.context.projectId ||
          (stillCurrent !== undefined && !stillCurrent())) throw new Error("The Sprint destination could not be confirmed");
      UseWorkspaceUiStore.getState().acceptPerspective("Board", withResolvedSprint(selected, resolved));
      return;
    }
    if (result.objectType !== "project") throw new Error("The destination cannot be confirmed");
    const confirmed = await requestDiscovery(current, {
      actorId: current.actorId, sessionId: current.sessionId, workspaceId: current.workspaceId, projectId: result.id,
    }, stillCurrent, undefined, true);
    if (!confirmed) throw new Error("The Project destination could not be confirmed");
  }, [accessContextCoordinator, deliveryScope, productBacklog, requestDiscovery]);

  // 
  React.useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent): void => {
      const isMac = /Mac|iPhone|iPad|iPod/.test(navigator.platform);
      const shortcut = isMac ? event.metaKey : event.ctrlKey;
      const current = UseWorkspaceUiStore.getState().acceptedContext;
      if (
        event.key.toLowerCase() !== "k" ||
        !shortcut ||
        event.altKey ||
        searchOpenRef.current ||
        searchRef.current === null ||
        current === null ||
        accessContextCoordinator?.currentDiscovery(current) === undefined
      ) {
        return;
      }
      event.preventDefault();
      openSearch();
    };

    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [accessContextCoordinator, openSearch]);

  React.useImperativeHandle(
    ref,
    () => ({ workspace, project, perspective, openSearch, logout }),
    [workspace, project, perspective, openSearch, logout],
  );

  const drawerStyle: React.CSSProperties & {
    "--workspace-drawer-width": string;
  } = {
    "--workspace-drawer-width": `${drawerWidth}px`,
  };

  const workspaceLabel = workspaceChoices?.find((choice) => choice.id === context?.workspaceId)?.label;
  const projectLabel = discovery?.projectChoices.find((choice) => choice.id === context?.projectId)?.label;
  const currentLiveStatus = context !== null && liveFeedback?.actorId === context.actorId &&
    liveFeedback.sessionId === context.sessionId && liveFeedback.workspaceId === context.workspaceId
    ? liveFeedback.status : null;

  const administration = context === null ? null : (
    <Box sx={{ px: 2, pt: 2, minWidth: 0 }}>
      <Tabs value={administrationPage} onChange={(_event, value: number) => setAdministrationPage(value)}
        variant="scrollable" scrollButtons="auto" aria-label="Administration"
        sx={{ bgcolor: "background.paper", border: 1, borderColor: "divider", borderRadius: "8px", px: 1 }}>
        <Tab label="Accounts" /><Tab label="Products" /><Tab label="Projects" />
        <Tab label="Teams" /><Tab label="Roles and policies" /><Tab label="Audit" />
      </Tabs>
      {administrationPage === 0 && <AdministrationAccountsView />}
      {administrationPage === 1 && <AdministrationProductsView context={context} />}
      {administrationPage === 2 && <AdministrationProjectsView context={context} />}
      {administrationPage === 3 && <AdministrationTeamsView context={context} />}
      {administrationPage === 4 && <AdministrationRolesAndPoliciesView context={context} />}
      {administrationPage === 5 && <AdministrationAuditView context={context} />}
    </Box>
  );
  let selectedView: React.ReactNode = null;
  if (context !== null) {
    switch (context.perspective) {
      case "Account": selectedView = <AccountPage context={context} />; break;
      case "Administration": selectedView = administration; break;
      case "For You": selectedView = <ForYouView />; break;
      case "Product Backlog": {
        const product = searchProduct !== null && searchProduct.actorId === context.actorId &&
          searchProduct.sessionId === context.sessionId && searchProduct.workspaceId === context.workspaceId
          ? searchProduct : null;
        const directory = discovery?.value.productDirectory;
        const selected = directory?.decision === "allowed" && product !== null &&
          directory.products.some((item) => item.id === product.product.id) ? product : null;
        selectedView = <ProductBacklogView key={JSON.stringify([context.actorId, context.sessionId, context.workspaceId, product?.selectionId ?? "default"])}
          productChoices={directory?.decision !== "allowed" ? undefined : {
            actorId: context.actorId, sessionId: context.sessionId, workspaceId: context.workspaceId,
            products: directory.products,
          }} initialProductId={selected?.product.id} actionIds={productActionIds} />;
        break;
      }
      case "Plan": selectedView = <PlanView />; break;
      case "Outline": selectedView = <OutlineView onChooseProject={openProjectChooser} selectionPending={pendingSelection || restoringSelection} />; break;
      case "Board": selectedView = <BoardView onChooseProject={openProjectChooser} selectionPending={pendingSelection || restoringSelection} />; break;
      case "People": selectedView = <PeopleView context={context} teamId={context.teamId} />; break;
      case "Timeline": selectedView = <TimelineView />; break;
      case "Pulse": selectedView = <PulseView />; break;
    }
  }

  return (
    <Box sx={workspaceShellSx} style={drawerStyle}>
      <Drawer
        variant={wide ? "permanent" : "temporary"}
        open={wide || drawerOpen}
        onClose={() => setDrawerOpen(false)}
        PaperProps={{ sx: workspaceDrawerPaperSx }}
        sx={{
          width: wide ? drawerWidth : undefined,
          flexShrink: 0,
        }}
      >
        <Box
          component="nav"
          aria-label="Workspace navigation"
          sx={{ display: "flex", flexDirection: "column", minHeight: 0, p: 2 }}
        >
          <Stack spacing={1.5}>
            <Stack direction="row" spacing={1.25} alignItems="center" sx={{ px: 0.5, pb: 0.5 }}>
              <Box aria-hidden="true" sx={workspaceBrandMarkSx}>J</Box>
              <Typography variant="h6">Jext</Typography>
            </Stack>
            {workspaceChoices === undefined ? <Alert severity="warning" action={<Button onClick={retryDiscovery}
              disabled={pendingDiscoveryRefresh || accessContextCoordinator === undefined}>Retry</Button>}>
              Workspace choices are unavailable.
            </Alert> : (
              <FormControl fullWidth size="small">
                <InputLabel id="workspace-select-label">Workspace</InputLabel>
                <Select labelId="workspace-select-label" label="Workspace" value={context?.workspaceId ?? ""}
                  onChange={workspace} disabled={pendingSelection}>
                  {workspaceChoices.map((choice) => <MenuItem key={choice.id} value={choice.id}>{choice.label}</MenuItem>)}
                </Select>
              </FormControl>
            )}
            {context !== null && discovery !== undefined && discovery.projectChoices.length > 0 && (
              <FormControl fullWidth size="small">
                <InputLabel id="project-select-label">Project</InputLabel>
                <Select labelId="project-select-label" label="Project" value={context.projectId ?? ""}
                  onChange={project} disabled={pendingSelection}>
                  {discovery.projectChoices.map((choice) => <MenuItem key={choice.id} value={choice.id}>{choice.label}</MenuItem>)}
                </Select>
              </FormControl>
            )}
            {context !== null && discovery === undefined && <Alert severity="warning" action={<Button onClick={retryDiscovery}
              disabled={pendingDiscoveryRefresh || accessContextCoordinator === undefined}>Retry</Button>}>Perspective decisions are unavailable.</Alert>}
            {navigationGroups.map((group) => {
              const entries = group.entries.map((name) => ({ name, posture: discovery?.value.perspectives.find((item) => item.perspective === name) }))
                .filter(({ posture }) => posture !== undefined && posture.decision !== "denied" &&
                  (posture.decision === "unavailable" || posture.posture !== "HIDDEN"));
              return entries.length === 0 ? null : <Box key={group.label}>
                <Typography variant="overline" sx={{ px: 1.5 }}>{group.label}</Typography>
                <Stack spacing={0.5}>{entries.map(({ name, posture }) => <Button key={name} size="small"
                  sx={{ justifyContent: "flex-start", textAlign: "left", minHeight: 42 }}
                  disabled={posture?.decision !== "allowed"} aria-current={context?.perspective === name ? "page" : undefined}
                  onClick={() => perspective(name)}>{name}{posture?.decision === "unavailable" ? " (unavailable)" : ""}</Button>)}</Stack>
              </Box>;
            })}
            {wide && (
              <Stack direction="row" spacing={1} sx={{ borderTop: 1, borderColor: "rgba(185, 195, 222, .25)", pt: 1 }}>
                <Button
                  size="small"
                  onClick={() => setDrawerWidth((width) => Math.max(200, width - 32))}
                  disabled={drawerWidth <= 200}
                  aria-label="Make navigation narrower"
                >
                  Narrower
                </Button>
                <Button
                  size="small"
                  onClick={() => setDrawerWidth((width) => Math.min(480, width + 32))}
                  disabled={drawerWidth >= 480}
                  aria-label="Make navigation wider"
                >
                  Wider
                </Button>
              </Stack>
            )}
            <Button onClick={logout} disabled={pendingLogout || binding === null || accessContextCoordinator !== binding.coordinator}>
              {pendingLogout ? "Ending session…" : "Log out"}
            </Button>
          </Stack>
        </Box>
      </Drawer>

      <Box component="main" ref={mainRef} tabIndex={-1} sx={workspaceContentSx}>
        <Box
          component="header"
          sx={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 1, px: { xs: 2, sm: 3 }, py: 1.25,
            minHeight: 60, bgcolor: "background.paper", borderBottom: 1, borderColor: "divider", flexShrink: 0 }}
        >
          {!wide && (
            <Button onClick={() => setDrawerOpen(true)} aria-label="Open navigation">
              Menu
            </Button>
          )}
          <Stack direction="row" alignItems="baseline" gap={1} useFlexGap flexWrap="wrap"
            sx={{ flex: "1 1 180px", minWidth: 0, overflowWrap: "anywhere" }}>
            <Typography variant="subtitle2">{workspaceLabel ?? "Workspace"}</Typography>
            {openProjectChooser !== undefined && <Button size="small" onClick={openProjectChooser}
              aria-label="Select project" aria-haspopup="dialog" disabled={pendingSelection}
              sx={{ textTransform: "none", minWidth: 0 }}>{projectLabel ?? "Choose a project"}</Button>}
          </Stack>
          {currentLiveStatus === "connected" && (
            <Typography role="status" variant="caption" color="success.main"
              sx={{ display: "inline-flex", alignItems: "center", gap: 0.75, pr: 0.5,
                "&::before": { content: '""', width: 6, height: 6, borderRadius: "50%", bgcolor: "currentColor" } }}>
              Live updates connected.
            </Typography>
          )}
          <Button
            size="small"
            variant="outlined"
            ref={searchButtonRef}
            onClick={openSearch}
            disabled={context === null || discovery === undefined}
          >
            Search
          </Button>
        </Box>
        {feedback !== null && (
          <Alert severity={feedback.severity} role="status">
            {feedback.message}
          </Alert>
        )}
        {currentLiveStatus !== null && currentLiveStatus !== "connected" && (
          <Alert severity="warning" role="status" sx={{ mx: 2, mt: 1 }}>
            {currentLiveStatus === "reconnecting" ? "Live updates reconnecting." : "Live updates unavailable."}
          </Alert>
        )}
        <Box sx={{ flex: "1 1 auto", minWidth: 0, minHeight: 0, width: "100%", maxWidth: 1600, mx: "auto" }}>
          {context?.perspective === "People" && (
            discovery !== undefined && teamChoices.data?.kind === "allowed" && !teamChoices.isError && !teamChoices.isStale ? (
              <FormControl size="small" sx={{ m: 1, minWidth: 180 }}>
                <InputLabel id="people-team-label">Team</InputLabel>
                <Select labelId="people-team-label" label="Team" value={teamChoices.data.teams.some((team) => team.id === context.teamId) ? context.teamId ?? "" : ""}
                  onChange={selectPeopleTeam} disabled={teamChoices.isFetching}>
                  {teamChoices.data.teams.map((team) => <MenuItem key={team.id} value={team.id}>{team.label}</MenuItem>)}
                </Select>
              </FormControl>
            ) : <Alert severity={teamChoices.isFetching ? "info" : "warning"} action={<Button
              onClick={() => void teamChoices.refetch()} disabled={teamChoices.isFetching || discovery === undefined}>Retry</Button>}>
              {teamChoices.isFetching ? "Loading Teams…" : teamChoices.data?.kind === "denied" ? "Team choices were denied." : "Team choices are unavailable."}
            </Alert>
          )}
          {children ?? selectedView}
        </Box>
      </Box>

      <Dialog open={projectChooserOpen && openProjectChooser !== undefined} onClose={() => setProjectChooserOpen(false)}
        fullWidth maxWidth="sm" aria-labelledby="project-chooser-title">
        <DialogTitle id="project-chooser-title">Projects</DialogTitle>
        <DialogContent>
          <TextField autoFocus fullWidth size="small" label="Search projects" value={projectSearch}
            onChange={(event) => setProjectSearch(event.target.value)} sx={{ mt: 1 }} />
          {matchingProjects.length === 0 ? <Typography sx={{ mt: 1 }}>No matching projects.</Typography> : (
            <List dense>
              {matchingProjects.map((choice) => (
                <ListItemButton key={choice.id} selected={choice.id === context?.projectId} disabled={pendingSelection}
                  onClick={() => {
                    setProjectChooserOpen(false);
                    project({ target: { value: choice.id } });
                  }}>
                  <ListItemText primary={choice.label} />
                </ListItemButton>
              ))}
            </List>
          )}
        </DialogContent>
        <DialogActions><Button onClick={() => setProjectChooserOpen(false)}>Close</Button></DialogActions>
      </Dialog>

      <GlobalSearchOverlay
        ref={searchRef}
        focusSearch={focusSearch}
        onOpenSearchDestination={onOpenSearchDestination}
        onClose={(reason, destination) => {
          searchOpenRef.current = false;
          if (reason === "destinationOpened" && destination !== "popup") mainRef.current?.focus();
        }}
      />
    </Box>
  );
});

/*  */
