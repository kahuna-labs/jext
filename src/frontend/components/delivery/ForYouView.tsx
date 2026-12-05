import * as React from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Box,
  Button,
  CircularProgress,
  List,
  ListItem,
  ListItemText,
  Paper,
  Stack,
  Typography,
} from "@mui/material";
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import { DeliveryScopeInterface, isAttentionProjection } from "../../api/DeliveryScopeInterface";
import { RemoteCallCoordinationGuard } from "../../api/RemoteCallCoordinationGuard";
import { WorkspaceContextInterface } from "../../api/WorkspaceContextInterface";
import { sessionCoordinatorBindingStore } from "../../contracts/dependencyInjection";
import type { BrowserJsonValue } from "../../models/browserCategories";
import type { ForYouDeliveryAttentionBrowserProjection } from "../../models/browserProjections";
import { getCommittedSession } from "../../mutations/AccountSignInMutation";
import { LiveRefreshQuery } from "../../queries/LiveRefreshQuery";
import { deliveryQueryKeys } from "../../queries/QueryClient";
import { UseWorkspaceUiStore } from "../../state/useWorkspaceUiStore";
import { SharedObjectPopup } from "../work/SharedObjectPopup";

type ReadOrigin = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
}>;
type AssignedTask = ForYouDeliveryAttentionBrowserProjection["assignedTasks"][number];
type BurndownChart = ForYouDeliveryAttentionBrowserProjection["burndownCharts"][number];

/** The caller applies this only to confirmed Task messages. */
export function forYouMessagesQueryKey(
  actorId: string,
  workspaceId: string,
  context: Readonly<Record<string, BrowserJsonValue>>,
): readonly unknown[] | null {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  if (current === null || current.actorId !== actorId || current.workspaceId !== workspaceId ||
      (context.sessionId !== undefined && context.sessionId !== current.sessionId)) {
    return null;
  }
  const validId = (value: BrowserJsonValue | undefined): value is string =>
    typeof value === "string" && value.length > 0 && value.trim() === value;
  const productContext = validId(context.productId) &&
    context.projectId === undefined && context.sprintId === undefined;
  const deliveryContext = context.productId === undefined &&
    validId(context.projectId) && validId(context.sprintId);
  if (!productContext && !deliveryContext) return null;

  // This view reads the entire workspace, so either valid Task context can
  // affect it. The protected reread decides which messages are visible.
  return deliveryQueryKeys.forYou(current);
}

const automaticReadGuard = new RemoteCallCoordinationGuard();
const automaticReads = new Map<
  string,
  Promise<ForYouDeliveryAttentionBrowserProjection>
>();

function originKey(origin: ReadOrigin): string {
  return JSON.stringify([origin.actorId, origin.sessionId, origin.workspaceId]);
}

function isCurrentOrigin(origin: ReadOrigin): boolean {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  return (
    current !== null &&
    current.actorId === origin.actorId &&
    current.sessionId === origin.sessionId &&
    current.workspaceId === origin.workspaceId
  );
}

function httpStatus(error: unknown): number | null {
  if (
    error instanceof Error &&
    "status" in error &&
    typeof error.status === "number"
  ) {
    return error.status;
  }
  return null;
}

async function readForYou(
  delivery: DeliveryScopeInterface,
  origin: ReadOrigin,
): Promise<ForYouDeliveryAttentionBrowserProjection> {
  if (!isCurrentOrigin(origin)) {
    throw new Error("The For You request origin is no longer current");
  }

  const result: unknown = await delivery.readForYou(origin);
  if (
    !isAttentionProjection(result) ||
    result.actorId !== origin.actorId ||
    result.workspaceId !== origin.workspaceId ||
    result.projectId !== null ||
    result.sprintId !== null
  ) {
    throw new Error("The For You result does not match its origin");
  }
  if (!isCurrentOrigin(origin)) {
    throw new Error("The For You request origin is no longer current");
  }

  return result;
}

function readAutomatically(
  origin: ReadOrigin,
  dispatch: () => Promise<ForYouDeliveryAttentionBrowserProjection>,
): Promise<ForYouDeliveryAttentionBrowserProjection> {
  const key = originKey(origin);
  const existing = automaticReads.get(key);
  if (existing !== undefined) {
    return existing;
  }

  const request = automaticReadGuard.dispatchAutomatic(
    key,
    "readForYou",
    dispatch,
  );
  if (request === null) {
    throw new Error("The automatic For You read is already in progress");
  }

  const tracked = request.finally(() => {
    if (automaticReads.get(key) === tracked) {
      automaticReads.delete(key);
    }
  });
  automaticReads.set(key, tracked);
  return tracked;
}

export function ForYouView(): React.ReactElement {
  const queryClient = useQueryClient();
  const context = UseWorkspaceUiStore((state) => state.acceptedContext);
  const delivery = React.useMemo(() => new DeliveryScopeInterface(), []);
  const workspace = React.useMemo(() => new WorkspaceContextInterface(), []);
  const liveRefresh = React.useMemo(() => new LiveRefreshQuery(queryClient), [queryClient]);
  const popup = React.useRef<React.ElementRef<typeof SharedObjectPopup>>(null);
  const explicitRetry = React.useRef(false);
  const resolutionSequence = React.useRef(0);
  const mounted = React.useRef(false);
  const [resolvingChart, setResolvingChart] = React.useState<string | null>(null);
  const [resolutionFailure, setResolutionFailure] = React.useState<string | null>(null);
  const [deniedScope, setDeniedScope] = React.useState<string | null>(null);

  React.useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; resolutionSequence.current += 1; };
  }, []);

  React.useEffect(() => {
    resolutionSequence.current += 1;
    setResolvingChart(null);
    setResolutionFailure(null);
  }, [context]);

  const origin = React.useMemo<ReadOrigin | null>(() => {
    if (context === null) return null;
    return {
      actorId: context.actorId,
      sessionId: context.sessionId,
      workspaceId: context.workspaceId,
    };
  }, [context?.actorId, context?.sessionId, context?.workspaceId]);

  const scopeKey = origin === null ? null : originKey(origin);
  const queryKey = React.useMemo(
    () =>
      origin === null
        ? (["for-you", "inactive"] as const)
        : deliveryQueryKeys.forYou(origin),
    [origin],
  );

  const query = useQuery<ForYouDeliveryAttentionBrowserProjection, unknown>({
    queryKey,
    enabled: origin !== null && deniedScope !== scopeKey,
    retry: false,
    queryFn: () => {
      if (origin === null) {
        throw new Error("A confirmed workspace context is required");
      }
      const requestOrigin = origin;
      const dispatch = () => readForYou(delivery, requestOrigin);
      return explicitRetry.current
        ? dispatch()
        : readAutomatically(requestOrigin, dispatch);
    },
  });

  const status = query.isError ? httpStatus(query.error) : null;
  const receivedDenial = status === 401 || status === 403;
  const accessDenied =
    receivedDenial || (scopeKey !== null && deniedScope === scopeKey);

  React.useEffect(() => {
    if (
      origin !== null &&
      scopeKey !== null &&
      receivedDenial &&
      isCurrentOrigin(origin)
    ) {
      setDeniedScope(scopeKey);
      queryClient.removeQueries({ queryKey, exact: true });
    }
  }, [origin, queryClient, queryKey, receivedDenial, scopeKey]);

  React.useEffect(() => {
    if (origin !== null && query.isError && !receivedDenial && isCurrentOrigin(origin)) {
      liveRefresh.subscribe({ ...origin, queryKey, collection: "for-you" }, undefined, query.error);
    }
  }, [liveRefresh, origin, query.error, query.isError, queryKey, receivedDenial]);

  const refetch = query.refetch;

  const retry = React.useCallback(async (): Promise<void> => {
    if (origin === null || scopeKey === null || !isCurrentOrigin(origin)) {
      return;
    }

    explicitRetry.current = true;
    try {
      const result = await refetch({ cancelRefetch: false });
      if (result.isSuccess && isCurrentOrigin(origin)) {
        setDeniedScope((previous) => (previous === scopeKey ? null : previous));
      }
    } finally {
      explicitRetry.current = false;
    }
  }, [origin, refetch, scopeKey]);

  const projection =
    origin !== null && isCurrentOrigin(origin) && !accessDenied
      ? query.data
      : undefined;

  const failedRefresh = query.isError && !accessDenied;
  const failureMessage =
    status === 503 ? "For You is unavailable." : "Unable to load For You.";

  const taskGroups = new Map<string, { projectId: string; sprintId: string; sprintName: string | null; tasks: AssignedTask[] }>();
  for (const task of projection?.assignedTasks ?? []) {
    const key = JSON.stringify([task.projectId, task.sprintId]);
    const group = taskGroups.get(key);
    if (group === undefined) {
      taskGroups.set(key, { projectId: task.projectId, sprintId: task.sprintId, sprintName: task.sprintName, tasks: [task] });
    } else {
      group.tasks.push(task);
    }
  }

  function openTask(task: AssignedTask): void {
    if (origin === null || !isCurrentOrigin(origin) || projection === undefined ||
        !projection.assignedTasks.includes(task)) return;
    popup.current?.open({
      ...origin,
      objectType: "task",
      objectId: task.id,
      projectId: task.projectId,
      sprintId: task.sprintId,
      revision: task.revision,
    });
  }

  async function openSprint(chart: BurndownChart): Promise<void> {
    const captured = UseWorkspaceUiStore.getState().acceptedContext;
    const binding = sessionCoordinatorBindingStore.getSnapshot();
    const session = getCommittedSession();
    if (origin === null || captured === null || captured.perspective !== "For You" ||
        !isCurrentOrigin(origin) || projection === undefined || !projection.burndownCharts.includes(chart) ||
        binding === null || session === null || binding.session.accountId !== origin.actorId ||
        binding.session.sessionId !== origin.sessionId ||
        binding.session.originatingAttemptId !== session.originatingAttemptId ||
        session.accountId !== origin.actorId || session.sessionId !== origin.sessionId ||
        binding.coordinator.currentDiscovery(captured) === undefined) {
      setResolutionFailure("Sprint navigation is unavailable.");
      return;
    }

    const request = { ...origin, projectId: chart.projectId };
    const requestId = crypto.randomUUID();
    const sprintOrigin = { ...request, sprintId: chart.sprintId, requestId };
    const generation = binding.coordinator.beginDiscoverySelection();
    const sequence = ++resolutionSequence.current;
    const ownsRequest = () => mounted.current && sequence === resolutionSequence.current &&
      UseWorkspaceUiStore.getState().acceptedContext === captured &&
      sessionCoordinatorBindingStore.getSnapshot() === binding;
    const current = () => ownsRequest() && binding.coordinator.isCurrentDiscoverySelection(generation, request);
    setResolvingChart(JSON.stringify([chart.projectId, chart.sprintId]));
    setResolutionFailure(null);

    try {
      const [resolved, discovered] = await Promise.all([
        delivery.resolveSprint(sprintOrigin),
        workspace.discover(request),
      ]);
      if (!current()) return;
      const outline = discovered.kind === "confirmed"
        ? discovered.value.perspectives.find((entry) => entry.perspective === "Outline")
        : undefined;
      const active = delivery.getCurrentSprintResolution();
      if (discovered.kind !== "confirmed" || discovered.scope.actorId !== origin.actorId ||
          discovered.scope.sessionId !== origin.sessionId || discovered.scope.workspaceId !== origin.workspaceId ||
          discovered.scope.projectId !== chart.projectId || discovered.selectedWorkspaceId !== origin.workspaceId ||
          discovered.selectedProjectId !== chart.projectId ||
          outline?.decision !== "allowed" || outline.posture === "HIDDEN" ||
          active === null || active.requestId !== requestId || active.projectId !== chart.projectId ||
          active.sprintId !== chart.sprintId || resolved.projectId !== chart.projectId ||
          resolved.sprintId !== chart.sprintId || binding.coordinator.currentDiscovery(captured) === undefined) {
        setResolutionFailure("Sprint context or Outline access is unavailable or denied.");
        return;
      }

      delivery.reconcileSprintContext(sprintOrigin, active, captured, resolved);
      const delivered = UseWorkspaceUiStore.getState().acceptedContext;
      if (delivered === null || delivered === captured || delivered.projectId !== chart.projectId ||
          delivered.sprint?.id !== chart.sprintId) return;
      binding.coordinator.reconcileDiscovery(discovered, request, generation);
      const accepted = UseWorkspaceUiStore.getState().acceptedContext;
      const confirmed = accepted === null ? undefined : binding.coordinator.currentDiscovery(accepted);
      const confirmedOutline = confirmed?.value.perspectives.find((entry) => entry.perspective === "Outline");
      if (accepted === null || accepted.projectId !== chart.projectId || accepted.sprint?.id !== chart.sprintId ||
          confirmedOutline?.decision !== "allowed" || confirmedOutline.posture === "HIDDEN") {
        if (accepted === delivered) UseWorkspaceUiStore.getState().applyDeliveryContext(captured);
        setResolutionFailure("Outline access could not be confirmed.");
        return;
      }
      // Preserve the independently disclosed name from the Sprint resolution.
      UseWorkspaceUiStore.getState().applyDeliveryContext({ ...accepted, projectName: delivered.projectName });
      const ready = UseWorkspaceUiStore.getState().acceptedContext;
      if (ready !== null) UseWorkspaceUiStore.getState().acceptPerspective("Outline", ready);
    } catch (error) {
      if (current()) {
        const status = httpStatus(error);
        setResolutionFailure(status === 401 || status === 403
          ? "Sprint context was denied." : "Sprint context is unavailable.");
      }
    } finally {
      if (ownsRequest()) setResolvingChart(null);
    }
  }

  return (
    <Box component="section" aria-labelledby="for-you-title" sx={{ p: 2 }}>
      <Stack spacing={2}>
        <Typography id="for-you-title" variant="h5" component="h1">
          For You
        </Typography>

        {origin === null && (
          <Alert severity="info">A confirmed workspace is required.</Alert>
        )}

        {origin !== null && (
          <>
            {query.isFetching && (
              <Box display="flex" alignItems="center" gap={1} role="status">
                <CircularProgress size={18} />
                <Typography>Loading For You</Typography>
              </Box>
            )}

            {accessDenied && (
              <Alert
                severity="error"
                action={
                  <Button
                    color="inherit"
                    size="small"
                    disabled={query.isFetching}
                    onClick={() => void retry()}
                  >
                    Retry
                  </Button>
                }
              >
                Access to For You was denied.
              </Alert>
            )}

            {failedRefresh && (
              <Alert
                severity="warning"
                action={
                  <Button
                    color="inherit"
                    size="small"
                    disabled={query.isFetching}
                    onClick={() => void retry()}
                  >
                    Retry
                  </Button>
                }
              >
                {failureMessage}
                {projection !== undefined && " Previously loaded data is stale."}
              </Alert>
            )}

            {resolutionFailure !== null && <Alert severity="warning">{resolutionFailure}</Alert>}
            {resolvingChart !== null && (
              <Typography role="status">Resolving Sprint context…</Typography>
            )}

            {projection !== undefined && (
              <>
                <Box
                  sx={{
                    display: "grid",
                    gridTemplateColumns: {
                      xs: "minmax(0, 1fr)",
                      md: "minmax(0, 2fr) minmax(0, 1fr)",
                    },
                    gap: 2,
                    alignItems: "start",
                  }}
                >
                  <Paper component="section" variant="outlined" sx={{ p: 2, minWidth: 0 }}>
                    <Typography variant="h6">Assigned Tasks</Typography>
                    {projection.assignedTasks.length === 0 ? (
                      <Typography>No assigned Tasks.</Typography>
                    ) : (
                      <Box sx={{ display: "flex", gap: 1, overflowX: "auto" }}>
                        {[...taskGroups.entries()].map(([key, group]) => (
                          <Paper key={key} variant="outlined" sx={{ p: 1, minWidth: 220, flex: "1 0 220px" }}>
                            <Typography variant="subtitle2">
                              {group.sprintName ?? "Sprint name unavailable"}
                            </Typography>
                            <Stack spacing={1} sx={{ maxHeight: 400, overflowY: "auto" }}>
                              {group.tasks.map((task, index) => (
                                <Button key={`${task.id}:${index}`} variant="outlined" onClick={() => openTask(task)}
                                  sx={{ display: "block", textAlign: "left", textTransform: "none" }}>
                                  <Typography variant="body2" component="span" sx={{ display: "block" }}>{task.workKey ?? "Task key unavailable"}</Typography>
                                  <Typography component="span" sx={{ display: "block" }}>{task.title ?? "Task title unavailable"}</Typography>
                                  <Typography variant="caption" component="span" sx={{ display: "block" }}>
                                    {task.workflowStatus === null ? "Workflow unavailable" : task.workflowStatus.replace("_", " ")}
                                    {task.completionPercentage === null ? " · Completion unavailable" : ` · ${task.completionPercentage}%`}
                                  </Typography>
                                  {task.blocked === true && <Typography variant="caption" component="span" sx={{ display: "block" }} color="error">Blocked</Typography>}
                                  {task.blocked === null && <Typography variant="caption" component="span" sx={{ display: "block" }}>Blocked status unavailable</Typography>}
                                  {task.reassignmentPending === true && <Typography variant="caption" component="span" sx={{ display: "block" }} color="warning.main">Reassigned</Typography>}
                                  {task.reassignmentPending === null && <Typography variant="caption" component="span" sx={{ display: "block" }}>Reassignment status unavailable</Typography>}
                                  {task.workflowStatus === "review" && <Typography variant="caption" component="span" sx={{ display: "block" }} color="secondary">Review</Typography>}
                                </Button>
                              ))}
                            </Stack>
                          </Paper>
                        ))}
                      </Box>
                    )}
                  </Paper>

                  <Paper component="section" variant="outlined" sx={{ p: 2, minWidth: 0 }}>
                    <Typography variant="h6">Messages</Typography>
                    {!projection.messagesAvailable ? (
                      <Alert severity="info">Messages are unavailable.</Alert>
                    ) : projection.messages.length === 0 ? (
                      <Typography>No messages.</Typography>
                    ) : (
                      <List dense aria-label="Messages" sx={{ maxHeight: 400, overflowY: "auto" }}>
                        {projection.messages.map((message, index) => (
                          <ListItem
                            key={`${message.type}:${message.sourceId}:${index}`}
                            alignItems="flex-start"
                          >
                            <ListItemText
                              primary={
                                <>{message.type}{message.flag !== null && <Box component="span"
                                  sx={{ color: message.flag === "blocker" ? "error.main" : undefined }}>
                                  {` · ${message.flag === "blocker" ? "Blocked" : message.flag === "reassignment" ? "Reassigned" : "Review"}`}
                                </Box>}</>
                              }
                              secondary={
                                <>
                                  {message.body ?? "Message text unavailable"}
                                  {" · "}
                                  Task: {message.taskId}
                                  {" · "}
                                  Source: {message.sourceId}
                                  {" · "}
                                  {message.recordedAtUtc === null
                                    ? "Time unavailable"
                                    : message.recordedAtUtc}
                                </>
                              }
                            />
                          </ListItem>
                        ))}
                      </List>
                    )}
                  </Paper>
                </Box>

                <Paper component="section" variant="outlined" sx={{ p: 2 }}>
                  <Typography variant="h6">Sprint burndown</Typography>
                  {!projection.burndownChartsAvailable ? (
                    <Alert severity="info">Compact burndown evidence is unavailable.</Alert>
                  ) : projection.burndownCharts.length === 0 ? (
                    <Typography>No Sprint charts.</Typography>
                  ) : (
                    <Box sx={{ display: "flex", flexWrap: "wrap", gap: 2 }}>
                      {projection.burndownCharts.map((chart, index) => (
                        <Paper key={`${chart.projectId}:${chart.sprintId}:${index}`} variant="outlined" sx={{ p: 1, flex: "1 1 300px", minWidth: 0 }}>
                          <Button onClick={() => void openSprint(chart)} disabled={resolvingChart !== null}
                            sx={{ textTransform: "none" }}>
                            {chart.sprintName ?? "Sprint name unavailable"}
                          </Button>
                          {!chart.available ? (
                            <Alert severity="info">Burndown evidence is unavailable.</Alert>
                          ) : chart.samples.length === 0 ? (
                            <Typography>No recorded samples.</Typography>
                          ) : (
                            <>
                              {chart.samples.some((sample) => sample.remainingTasks !== null) ? (
                                <Box sx={{ width: "100%", height: 150 }} aria-hidden="true">
                                  <ResponsiveContainer width="100%" height="100%">
                                    <LineChart data={[...chart.samples]} margin={{ top: 5, right: 10, bottom: 5, left: 0 }}>
                                      <CartesianGrid strokeDasharray="3 3" />
                                      <XAxis dataKey="recordedAtUtc" hide />
                                      <YAxis allowDecimals={false} width={35} domain={["dataMin", "dataMax"]} />
                                      <Tooltip />
                                      <Line type="linear" dataKey="remainingTasks" name="Remaining Tasks" stroke="#6750a4" connectNulls={false} />
                                    </LineChart>
                                  </ResponsiveContainer>
                                </Box>
                              ) : <Typography>Remaining Task counts are unavailable.</Typography>}
                              <List dense aria-label={`Burndown samples for ${chart.sprintName ?? "Sprint"}`}>
                                {chart.samples.map((sample, sampleIndex) => (
                                  <ListItem key={`${sample.recordedAtUtc}:${sampleIndex}`}>
                                    <ListItemText primary={sample.recordedAtUtc}
                                      secondary={sample.remainingTasks === null ? "Remaining Tasks unavailable" : `${sample.remainingTasks} remaining Tasks`} />
                                  </ListItem>
                                ))}
                              </List>
                            </>
                          )}
                        </Paper>
                      ))}
                    </Box>
                  )}
                </Paper>
              </>
            )}
          </>
        )}
      </Stack>
      <SharedObjectPopup ref={popup} onClose={() => {}} />
    </Box>
  );
}
