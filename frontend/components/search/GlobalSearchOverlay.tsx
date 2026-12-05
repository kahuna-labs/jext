import * as React from "react";
import {
  Alert,
  Box,
  Button,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  ListItemButton,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { GlobalSearchInterface } from "../../api/GlobalSearchInterface";
import { ProductBacklogInterface } from "../../api/ProductBacklogInterface";
import { DeliveryScopeInterface } from "../../api/DeliveryScopeInterface";
import { AdministrationDiscoveryInterface } from "../../api/AdministrationDiscoveryInterface";
import { hasValidSearchDestinationContext } from "../../api/reportingSearchContracts";
import type { WorkItemTransportProjection } from "../../api/workSchemas";
import type {
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  AuthorizedSearchDestinationBrowserProjection,
  CanonicalWorkItemBrowserProjection,
} from "../../models/browserProjections";
import { UseWorkspaceUiStore } from "../../state/useWorkspaceUiStore";
import { SharedObjectPopup } from "../work/SharedObjectPopup";
type GlobalSearchOverlayProps = {
  onClose(reason: "dismissed" | "destinationOpened", destination?: "workspace" | "popup"): void;
  focusSearch(): void;
  onOpenSearchDestination(result: AuthorizedSearchDestinationBrowserProjection, context: AcceptedWorkspaceDeliveryContextBrowserProjection, stillCurrent?: () => boolean): Promise<void>;
};

type GlobalSearchOverlayHandle = {
  open(context: AcceptedWorkspaceDeliveryContextBrowserProjection): void;
  openResult(result: AuthorizedSearchDestinationBrowserProjection): void;
};

type OverlaySelection = Readonly<{
  sequence: number;
  context: AcceptedWorkspaceDeliveryContextBrowserProjection;
}>;

type SearchOrigin = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  term: string;
  overlaySequence: number;
  cycle: number;
}>;

type SearchProjection = Readonly<{
  origin: SearchOrigin;
  results: readonly AuthorizedSearchDestinationBrowserProjection[];
}>;

type SearchState = {
  overlay: OverlaySelection | null;
  input: string;
  cycle: number;
};

type FailureKind = "denied" | "unavailable" | "failed";

class DestinationReadError extends Error {
  constructor(readonly kind: FailureKind) {
    super(kind);
  }
}

const EMPTY_RESULTS: readonly AuthorizedSearchDestinationBrowserProjection[] = [];

const WORK_ITEM_FIELDS = [
  "objectType", "id", "revision", "parentId", "workKey", "title", "description", "notes",
  "businessValue", "narrative", "acceptanceCriteria", "completionCriteria", "personaId",
  "defaultProjectId", "productComplete", "epic", "rank", "horizon", "ownerId", "workflowStatus",
  "completionPercentage", "completed", "blocked", "reassignmentPending", "taskPoints",
  "provisionalStoryPoints", "derivedTaskPoints", "proposal", "admissions", "controls", "restrictions",
] as const satisfies readonly (keyof WorkItemTransportProjection)[];

function canonicalItem(item: WorkItemTransportProjection, origin: SearchOrigin): CanonicalWorkItemBrowserProjection {
  const fields = Object.fromEntries(WORK_ITEM_FIELDS.filter((key) => Object.hasOwn(item, key))
    .map((key) => [key, item[key]])) as unknown as WorkItemTransportProjection;
  return { ...fields, actorId: origin.actorId, workspaceId: origin.workspaceId };
}

const GROUP_LABELS: Record<
  AuthorizedSearchDestinationBrowserProjection["objectType"],
  string
> = {
  product: "Products",
  initiative: "Initiatives",
  epic: "Epics",
  story: "Stories",
  task: "Tasks",
  project: "Projects",
  sprint: "Sprints",
  user: "Users",
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isSearchDestination(
  value: unknown,
): value is AuthorizedSearchDestinationBrowserProjection {
  if (!isRecord(value)) return false;

  const objectType = value.objectType;
  return (
    (objectType === "product" ||
      objectType === "initiative" ||
      objectType === "epic" ||
      objectType === "story" ||
      objectType === "task" ||
      objectType === "project" ||
      objectType === "sprint" ||
      objectType === "user") &&
    typeof value.id === "string" && value.id.trim().length > 0 &&
    (value.label === null || typeof value.label === "string") &&
    (value.preview === null || typeof value.preview === "string") &&
    hasValidSearchDestinationContext(objectType, value.context)
  );
}

function isSearchDestinationArray(
  value: unknown,
): value is readonly AuthorizedSearchDestinationBrowserProjection[] {
  return Array.isArray(value) && value.every(isSearchDestination);
}

function sameIdentity(
  current: AcceptedWorkspaceDeliveryContextBrowserProjection | null,
  origin: Pick<SearchOrigin, "actorId" | "sessionId" | "workspaceId">,
): boolean {
  return (
    current !== null &&
    current.actorId === origin.actorId &&
    current.sessionId === origin.sessionId &&
    current.workspaceId === origin.workspaceId
  );
}

function failureKind(error: unknown): FailureKind {
  if (error instanceof DestinationReadError) return error.kind;
  if (error instanceof Error && "status" in error) {
    if (error.status === 401 || error.status === 403) return "denied";
    if (error.status === 503) return "unavailable";
  }
  return "failed";
}

function destinationKey(
  result: AuthorizedSearchDestinationBrowserProjection,
): string {
  return JSON.stringify([result.objectType, result.id, result.context]);
}

function groupResults(
  results: readonly AuthorizedSearchDestinationBrowserProjection[],
): Array<{
  type: AuthorizedSearchDestinationBrowserProjection["objectType"];
  entries: Array<{
    result: AuthorizedSearchDestinationBrowserProjection;
    index: number;
  }>;
}> {
  const groups: Array<{
    type: AuthorizedSearchDestinationBrowserProjection["objectType"];
    entries: Array<{
      result: AuthorizedSearchDestinationBrowserProjection;
      index: number;
    }>;
  }> = [];

  results.forEach((result, index) => {
    const last = groups[groups.length - 1];
    if (last !== undefined && last.type === result.objectType) {
      last.entries.push({ result, index });
    } else {
      groups.push({ type: result.objectType, entries: [{ result, index }] });
    }
  });

  return groups;
}

export const GlobalSearchOverlay = React.forwardRef<
  GlobalSearchOverlayHandle,
  GlobalSearchOverlayProps
>(function GlobalSearchOverlay({ onClose, focusSearch, onOpenSearchDestination }, ref) {
  const queryClient = useQueryClient();
  const searchInterface = React.useMemo(() => new GlobalSearchInterface(), []);
  const productInterface = React.useMemo(() => new ProductBacklogInterface(), []);
  const deliveryInterface = React.useMemo(() => new DeliveryScopeInterface(), []);
  const directoryInterface = React.useMemo(() => new AdministrationDiscoveryInterface(), []);
  const popupRef = React.useRef<React.ElementRef<typeof SharedObjectPopup>>(null);
  const instanceId = React.useId();
  const listId = React.useId();
  const acceptedContext = UseWorkspaceUiStore((state) => state.acceptedContext);

  const [overlay, setOverlay] = React.useState<OverlaySelection | null>(null);
  const [input, setInput] = React.useState("");
  const [cycle, setCycle] = React.useState(0);
  const [highlight, setHighlight] = React.useState<string | null>(null);
  const [deniedScope, setDeniedScope] = React.useState<string | null>(null);
  const [destinationPending, setDestinationPending] = React.useState(false);
  const [destinationFailure, setDestinationFailure] =
    React.useState<FailureKind | null>(null);
  const [directoryUser, setDirectoryUser] = React.useState<Readonly<{
    actorId: string; sessionId: string; workspaceId: string; accountId: string; name: string;
  }> | null>(null);

  const stateRef = React.useRef<SearchState>({
    overlay: null,
    input: "",
    cycle: 0,
  });
  const displayedRef =
    React.useRef<readonly AuthorizedSearchDestinationBrowserProjection[]>(
      EMPTY_RESULTS,
    );
  const focusTargetRef = React.useRef<HTMLElement | null>(null);
  const dialogRef = React.useRef<HTMLDivElement | null>(null);
  const sequenceRef = React.useRef(0);
  const handoffRef = React.useRef(0);
  const handoffPendingRef = React.useRef(false);
  const animationFrameRef = React.useRef<number | null>(null);
  const closeReasonRef = React.useRef<"dismissed" | "destinationOpened">("dismissed");
  const closeDestinationRef = React.useRef<"workspace" | "popup">("workspace");

  const term = input.trim();
  const identityMatches =
    overlay !== null && sameIdentity(acceptedContext, overlay.context);

  const scopeId = React.useMemo(
    () =>
      overlay === null
        ? null
        : JSON.stringify([
            overlay.sequence,
            overlay.context.actorId,
            overlay.context.sessionId,
            overlay.context.workspaceId,
            cycle,
            term,
          ]),
    [overlay, cycle, term],
  );

  const queryKey = React.useMemo(
    () =>
      [
        "global-search-overlay",
        instanceId,
        overlay?.sequence,
        overlay?.context.actorId,
        overlay?.context.sessionId,
        overlay?.context.workspaceId,
        cycle,
        term,
      ] as const,
    [instanceId, overlay, cycle, term],
  );

  const originIsCurrent = React.useCallback((origin: SearchOrigin): boolean => {
    const current = stateRef.current;
    return (
      current.overlay !== null &&
      current.overlay.sequence === origin.overlaySequence &&
      current.overlay.context.actorId === origin.actorId &&
      current.overlay.context.sessionId === origin.sessionId &&
      current.overlay.context.workspaceId === origin.workspaceId &&
      current.cycle === origin.cycle &&
      current.input.trim() === origin.term &&
      sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin)
    );
  }, []);

  // 
  const searchQuery = useQuery<SearchProjection, unknown>({
    queryKey,
    enabled:
      overlay !== null &&
      identityMatches &&
      term.length > 0 &&
      deniedScope !== scopeId,
    retry: false,
    refetchOnWindowFocus: false,
    queryFn: async () => {
      if (overlay === null || term.length === 0) {
        throw new Error("A current nonblank search scope is required");
      }

      const origin: SearchOrigin = {
        actorId: overlay.context.actorId,
        sessionId: overlay.context.sessionId,
        workspaceId: overlay.context.workspaceId,
        term,
        overlaySequence: overlay.sequence,
        cycle,
      };

      if (!originIsCurrent(origin)) {
        throw new Error("The search request is obsolete");
      }

      const outcome: unknown = await searchInterface.search(
        {
          actorId: origin.actorId,
          sessionId: origin.sessionId,
          workspaceId: origin.workspaceId,
          query: origin.term,
        },
        JSON.stringify([instanceId, origin.overlaySequence, origin.cycle]),
      );

      if (!originIsCurrent(origin)) {
        throw new Error("The search response is obsolete");
      }

      // GlobalSearchInterface must return its decoded authorized result array.
      if (!isSearchDestinationArray(outcome)) {
        throw new Error("The search response contract is unavailable");
      }

      return { origin, results: outcome };
    },
  });

  const queryFailure = searchQuery.isError
    ? failureKind(searchQuery.error)
    : null;
  const accessLost = scopeId !== null && deniedScope === scopeId;
  const projection =
    identityMatches &&
    term.length > 0 &&
    !accessLost &&
    queryFailure !== "denied" &&
    searchQuery.data !== undefined &&
    originIsCurrent(searchQuery.data.origin)
      ? searchQuery.data
      : undefined;
  const displayed = projection?.results ?? EMPTY_RESULTS;
  displayedRef.current = displayed;

  React.useEffect(() => {
    if (
      scopeId !== null &&
      identityMatches &&
      searchQuery.isError &&
      failureKind(searchQuery.error) === "denied"
    ) {
      setDeniedScope(scopeId);
      queryClient.removeQueries({ queryKey, exact: true });
    }
  }, [
    identityMatches,
    queryClient,
    queryKey,
    scopeId,
    searchQuery.error,
    searchQuery.isError,
  ]);

  React.useEffect(() => {
    setHighlight((current) =>
      current !== null &&
      !displayed.some((result) => destinationKey(result) === current)
        ? null
        : current,
    );
  }, [displayed]);

  const clearHandoff = React.useCallback(() => {
    handoffRef.current += 1;
    handoffPendingRef.current = false;
    setDestinationPending(false);
    setDestinationFailure(null);
  }, []);

  // 
  const open = React.useCallback(
    (context: AcceptedWorkspaceDeliveryContextBrowserProjection): void => {
      focusTargetRef.current =
        document.activeElement instanceof HTMLElement
          ? document.activeElement
          : null;
      closeReasonRef.current = "dismissed";

      const next: OverlaySelection = {
        sequence: ++sequenceRef.current,
        context,
      };
      const nextCycle = stateRef.current.cycle + 1;
      stateRef.current = { overlay: next, input: "", cycle: nextCycle };
      displayedRef.current = EMPTY_RESULTS;
      setOverlay(next);
      setInput("");
      setCycle(nextCycle);
      setHighlight(null);
      setDeniedScope(null);
      clearHandoff();
      queryClient.removeQueries({
        queryKey: ["global-search-overlay", instanceId],
      });
    },
    [clearHandoff, instanceId, queryClient],
  );

  // 
  const search = React.useCallback(
    (value: string): void => {
      const previous = stateRef.current;
      const nextCycle =
        previous.input.trim() === value.trim()
          ? previous.cycle
          : previous.cycle + 1;
      stateRef.current = { ...previous, input: value, cycle: nextCycle };
      displayedRef.current = EMPTY_RESULTS;
      setInput(value);
      setCycle(nextCycle);
      setHighlight(null);
      setDeniedScope(null);
      clearHandoff();
    },
    [clearHandoff],
  );

  // 
  const restoreFocus = React.useCallback((): void => {
    const target = focusTargetRef.current;
    focusTargetRef.current = null;

    if (
      target !== null &&
      target !== document.body &&
      target.isConnected &&
      !target.matches(":disabled") &&
      target.closest("[hidden], [inert]") === null
    ) {
      target.focus();
      if (document.activeElement === target) return;
    }

    const active = document.activeElement;
    if (
      active instanceof HTMLElement &&
      dialogRef.current?.contains(active)
    ) {
      active.blur();
    }
    focusSearch();
  }, [focusSearch]);

  const closeOverlay = React.useCallback(
    (reason: "dismissed" | "destinationOpened", destination: "workspace" | "popup" = "workspace"): void => {
      if (stateRef.current.overlay === null) return;
      closeReasonRef.current = reason;
      closeDestinationRef.current = destination;

      stateRef.current = {
        overlay: null,
        input: "",
        cycle: stateRef.current.cycle + 1,
      };
      displayedRef.current = EMPTY_RESULTS;
      setOverlay(null);
      setInput("");
      setHighlight(null);
      setDeniedScope(null);
      clearHandoff();
      queryClient.removeQueries({
        queryKey: ["global-search-overlay", instanceId],
      });
    },
    [clearHandoff, instanceId, queryClient],
  );

  const dismiss = React.useCallback((_event: object, reason: string): void => {
    if (reason === "escapeKeyDown" || reason === "backdropClick" ||
        reason === "closeButton" || reason === "contextChanged") closeOverlay("dismissed");
  }, [closeOverlay]);

  React.useEffect(() => {
    if (overlay !== null && !identityMatches) {
      dismiss({}, "contextChanged");
    }
  }, [dismiss, identityMatches, overlay]);

  React.useEffect(() => {
    if (directoryUser !== null && !sameIdentity(acceptedContext, directoryUser)) {
      setDirectoryUser(null);
    }
  }, [acceptedContext, directoryUser]);

  React.useEffect(
    () => () => {
      stateRef.current.overlay = null;
      handoffRef.current += 1;
      if (animationFrameRef.current !== null) {
        window.cancelAnimationFrame(animationFrameRef.current);
      }
      queryClient.removeQueries({
        queryKey: ["global-search-overlay", instanceId],
      });
    },
    [instanceId, queryClient],
  );

  // 
  const openResult = React.useCallback(
    (result: AuthorizedSearchDestinationBrowserProjection): void => {
      const current = stateRef.current;
      const selection = current.overlay;
      const selected = displayedRef.current.find((item) => item === result);
      if (
        selection === null ||
        selected === undefined ||
        current.input.trim().length === 0 ||
        !sameIdentity(
          UseWorkspaceUiStore.getState().acceptedContext,
          selection.context,
        ) ||
        handoffPendingRef.current
      ) {
        return;
      }

      const origin: SearchOrigin = {
        actorId: selection.context.actorId,
        sessionId: selection.context.sessionId,
        workspaceId: selection.context.workspaceId,
        term: current.input.trim(),
        overlaySequence: selection.sequence,
        cycle: current.cycle,
      };
      const handoff = ++handoffRef.current;
      handoffPendingRef.current = true;
      setDestinationPending(true);
      setDestinationFailure(null);

      void (async () => {
        try {
          const stillCurrent = () => handoffRef.current === handoff && originIsCurrent(origin) &&
            displayedRef.current.some((item) => destinationKey(item) === destinationKey(selected));
          const checkCurrent = (): boolean => {
            if (stillCurrent()) return true;
            if (handoffRef.current === handoff && originIsCurrent(origin)) {
              throw new DestinationReadError("unavailable");
            }
            return false;
          };
          if (selected.objectType === "initiative" || selected.objectType === "epic" ||
              selected.objectType === "story" || selected.objectType === "task") {
            let item: CanonicalWorkItemBrowserProjection;
            if (selected.context.productId !== undefined) {
              const result = await productInterface.readObject({
                actorId: origin.actorId, workspaceId: origin.workspaceId,
                productId: selected.context.productId,
                objectType: selected.objectType, objectId: selected.id,
              });
              if (result.status !== "confirmed") {
                throw new DestinationReadError(result.status === "rejected" ? "denied" :
                  result.status === "unavailable" ? "unavailable" : "failed");
              }
              item = canonicalItem(result.data, origin);
            } else {
              if (selected.objectType !== "story" && selected.objectType !== "task") {
                throw new DestinationReadError("failed");
              }
              const result = await deliveryInterface.readObject({
                actorId: origin.actorId, sessionId: origin.sessionId, workspaceId: origin.workspaceId,
                projectId: selected.context.projectId, sprintId: selected.context.sprintId,
              }, selected.objectType, selected.id);
              item = canonicalItem(result, origin);
            }
            if (!checkCurrent()) return;
            const popup = popupRef.current;
            if (popup === null) throw new DestinationReadError("unavailable");
            popup.openResolved({
              actorId: origin.actorId, sessionId: origin.sessionId, workspaceId: origin.workspaceId,
              objectType: selected.objectType, objectId: selected.id, revision: item.revision,
              ...selected.context,
              ...(item.parentId === undefined ? {} : { parentId: item.parentId }),
            }, item);
            closeOverlay("destinationOpened", "popup");
          } else if (selected.objectType === "user") {
            const read = await directoryInterface.choices({
              actorId: origin.actorId, workspaceId: origin.workspaceId,
              resourceType: "account", resourceId: selected.id,
            });
            if (read.kind !== "confirmed") {
              throw new DestinationReadError(read.kind === "denied" ? "denied" :
                read.kind === "unavailable" ? "unavailable" : "failed");
            }
            const account = read.value.accounts?.find((candidate) => candidate.accountId === selected.id);
            if (account === undefined) throw new DestinationReadError("unavailable");
            if (!checkCurrent()) return;
            setDirectoryUser({ actorId: origin.actorId, sessionId: origin.sessionId,
              workspaceId: origin.workspaceId, accountId: account.accountId, name: account.name });
            closeOverlay("destinationOpened", "popup");
          } else {
            await onOpenSearchDestination(selected, selection.context, stillCurrent);
            if (checkCurrent()) closeOverlay("destinationOpened");
          }
        } catch (error) {
          if (handoffRef.current === handoff && originIsCurrent(origin)) {
            setDestinationFailure(failureKind(error));
          }
        } finally {
          if (handoffRef.current === handoff && originIsCurrent(origin)) {
            handoffPendingRef.current = false;
            setDestinationPending(false);
          }
        }
      })();
    },
    [closeOverlay, deliveryInterface, directoryInterface, onOpenSearchDestination, originIsCurrent, productInterface],
  );

  React.useImperativeHandle(ref, () => ({ open, openResult }), [
    open,
    openResult,
  ]);

  const selectedIndex =
    highlight === null
      ? -1
      : displayed.findIndex((result) => destinationKey(result) === highlight);

  // 
  const resultsOnKeyDown = (
    event: React.KeyboardEvent<HTMLDivElement>,
  ): void => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (displayed.length === 0) return;
      event.preventDefault();
      const next =
        event.key === "ArrowDown"
          ? selectedIndex < 0
            ? 0
            : Math.min(selectedIndex + 1, displayed.length - 1)
          : selectedIndex < 0
            ? displayed.length - 1
            : Math.max(selectedIndex - 1, 0);
      setHighlight(destinationKey(displayed[next]));
      return;
    }

    if (event.key === "Enter" && selectedIndex >= 0) {
      event.preventDefault();
      openResult(displayed[selectedIndex]);
    }
  };

  const groups = groupResults(displayed);
  const shownFailure = accessLost ? "denied" : queryFailure;

  return (
    <>
    <Dialog
      ref={dialogRef}
      open={overlay !== null}
      onClose={dismiss}
      disableRestoreFocus
      fullWidth
      maxWidth="sm"
      aria-labelledby={`${listId}-title`}
      TransitionProps={{
        onExited: () => {
          animationFrameRef.current = window.requestAnimationFrame(() => {
            animationFrameRef.current = null;
            if (stateRef.current.overlay !== null) return;
            const reason = closeReasonRef.current;
            if (reason === "dismissed") restoreFocus();
            else focusTargetRef.current = null;
            onClose(reason, closeDestinationRef.current);
          });
        },
      }}
    >
      <DialogTitle id={`${listId}-title`}>Search</DialogTitle>
      <DialogContent dividers>
        <Box onKeyDown={resultsOnKeyDown}>
          <TextField
            autoFocus
            fullWidth
            label="Search workspace"
            value={input}
            onChange={(event) => search(event.target.value)}
            inputProps={{
              role: "combobox",
              "aria-expanded": term.length > 0,
              "aria-controls": listId,
              "aria-activedescendant":
                selectedIndex >= 0
                  ? `${listId}-option-${selectedIndex}`
                  : undefined,
              "aria-autocomplete": "list",
            }}
          />

          <Stack spacing={1} sx={{ mt: 2 }}>
            {term.length === 0 && (
              <Typography color="text.secondary">
                Enter a search term.
              </Typography>
            )}

            {term.length > 0 && searchQuery.isFetching && (
              <Box display="flex" alignItems="center" gap={1} role="status">
                <CircularProgress size={18} />
                <Typography>Searching…</Typography>
              </Box>
            )}

            {term.length > 0 && shownFailure !== null && (
              <Alert
                severity={shownFailure === "denied" ? "error" : "warning"}
                action={
                  <Button
                    color="inherit"
                    size="small"
                    onClick={() => {
                      if (accessLost) {
                        setDeniedScope(null);
                      } else {
                        void searchQuery.refetch();
                      }
                    }}
                  >
                    Retry
                  </Button>
                }
              >
                {shownFailure === "denied"
                  ? "Search access was denied."
                  : shownFailure === "unavailable"
                    ? "Search is unavailable."
                    : "Search could not be completed."}
                {projection !== undefined &&
                  " Previously loaded results may be stale."}
              </Alert>
            )}

            {term.length > 0 &&
              searchQuery.isSuccess &&
              projection !== undefined &&
              projection.results.length === 0 && (
                <Typography role="status">No results.</Typography>
              )}

            {destinationPending && (
              <Typography role="status">Opening destination…</Typography>
            )}
            {destinationFailure !== null && (
              <Alert severity="warning" role="status">
                {destinationFailure === "denied"
                  ? "Access to the destination was denied."
                  : destinationFailure === "unavailable"
                    ? "The destination is unavailable."
                    : "The destination could not be opened."}
              </Alert>
            )}

            {projection !== undefined && displayed.length > 0 && (
              <Box
                id={listId}
                role="listbox"
                aria-label="Search results"
                sx={{ maxHeight: "50vh", overflowY: "auto" }}
              >
                {groups.map((group, groupIndex) => (
                  <Box
                    key={`${group.type}-${groupIndex}`}
                    role="group"
                    aria-label={GROUP_LABELS[group.type]}
                  >
                    <Typography
                      variant="overline"
                      component="div"
                      sx={{ px: 2, pt: 1 }}
                    >
                      {GROUP_LABELS[group.type]}
                    </Typography>
                    {group.entries.map(({ result, index }) => {
                      const key = destinationKey(result);
                      return (
                        <ListItemButton
                          key={`${key}-${index}`}
                          id={`${listId}-option-${index}`}
                          role="option"
                          aria-selected={index === selectedIndex}
                          selected={index === selectedIndex}
                          tabIndex={-1}
                          disabled={destinationPending}
                          onMouseMove={() => setHighlight(key)}
                          onFocus={() => setHighlight(key)}
                          onClick={() => openResult(result)}
                          sx={{ display: "block" }}
                        >
                          <Typography>{result.label ?? result.id}</Typography>
                          {result.preview !== null && (
                            <Typography variant="body2" color="text.secondary">
                              {result.preview}
                            </Typography>
                          )}
                        </ListItemButton>
                      );
                    })}
                  </Box>
                ))}
              </Box>
            )}
          </Stack>
        </Box>
      </DialogContent>
      <DialogActions>
        <Button onClick={(event) => dismiss(event, "closeButton")}>Close</Button>
      </DialogActions>
    </Dialog>
    <SharedObjectPopup ref={popupRef} onClose={() => {}} />
    <Dialog open={directoryUser !== null && sameIdentity(acceptedContext, directoryUser)}
      onClose={() => setDirectoryUser(null)} aria-labelledby={`${listId}-user-title`}>
      <DialogTitle id={`${listId}-user-title`}>User</DialogTitle>
      <DialogContent dividers>
        <Typography>{directoryUser?.name}</Typography>
        <Typography variant="body2">{directoryUser?.accountId}</Typography>
      </DialogContent>
      <DialogActions><Button onClick={() => setDirectoryUser(null)}>Close</Button></DialogActions>
    </Dialog>
    </>
  );
});

/*

*/
