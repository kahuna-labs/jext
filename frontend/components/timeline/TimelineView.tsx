import React, {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import dayjs, { type Dayjs } from "dayjs";
import isoWeek from "dayjs/plugin/isoWeek";
import {
  Alert,
  Box,
  Button,
  FormControl,
  InputLabel,
  MenuItem,
  Select,
  Stack,
  Typography,
  type SelectChangeEvent,
} from "@mui/material";
import {
  useInfiniteQuery,
  useQueryClient,
  type InfiniteData,
} from "@tanstack/react-query";
import { RemoteCallCoordinationGuard } from "../../api/RemoteCallCoordinationGuard";
import { TimelineCalendarInterface, TimelineReadError } from "../../api/TimelineCalendarInterface";
import type { TimelineCalendarPage, TimelineDetailPage, TimelineBar } from "../../api/TimelineCalendarInterface";
import { DeliveryScopeInterface } from "../../api/DeliveryScopeInterface";
import type { DeliverySprintContextTransportResponse } from "../../api/deliverySprintSchemas";
import { WorkspaceContextInterface } from "../../api/WorkspaceContextInterface";
import { sessionCoordinatorBindingStore } from "../../contracts/dependencyInjection";
import type { AcceptedWorkspaceDeliveryContextBrowserProjection } from "../../models/browserProjections";
import { confirmedProtectedRead, confirmedProtectedReadLoss, ProtectedReadQuery } from "../../queries/ProtectedReadQuery";
import { UseWorkspaceUiStore } from "../../state/useWorkspaceUiStore";

dayjs.extend(isoWeek);

type Scale = "Week" | "Month" | "Quarter" | "Year";
type Interval = Readonly<{ startDate: string; endDate: string }>;
type Origin = Pick<
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  "actorId" | "sessionId" | "workspaceId"
>;

const dayWidth = 52;

function period(focus: Dayjs, scale: Scale): Interval {
  let start: Dayjs;
  let end: Dayjs;

  switch (scale) {
    case "Week":
      start = focus.startOf("isoWeek");
      end = start.add(6, "day");
      break;
    case "Month":
      start = focus.startOf("month");
      end = start.add(1, "month").subtract(1, "day");
      break;
    case "Quarter":
      start = focus.month(Math.floor(focus.month() / 3) * 3).startOf("month");
      end = start.add(3, "month").subtract(1, "day");
      break;
    case "Year":
      start = focus.startOf("year");
      end = start.add(1, "year").subtract(1, "day");
      break;
  }

  return {
    startDate: start.format("YYYY-MM-DD"),
    endDate: end.format("YYYY-MM-DD"),
  };
}

function movePeriod(focus: Dayjs, scale: Scale, direction: -1 | 1): Dayjs {
  const start = dayjs(period(focus, scale).startDate);
  switch (scale) {
    case "Week":
      return start.add(direction, "week");
    case "Month":
      return start.add(direction, "month");
    case "Quarter":
      return start.add(direction * 3, "month");
    case "Year":
      return start.add(direction, "year");
  }
}

function currentOriginMatches(origin: Origin): boolean {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  return (
    current !== null &&
    current.actorId === origin.actorId &&
    current.sessionId === origin.sessionId &&
    current.workspaceId === origin.workspaceId &&
    current.perspective === "Timeline"
  );
}

function originKey(origin: Origin): string {
  return JSON.stringify([origin.actorId, origin.sessionId, origin.workspaceId]);
}

const lifecycleLegend = [
  { label: "Draft", color: "grey.600" },
  { label: "Planned", color: "primary.main" },
  { label: "Active", color: "warning.dark" },
  { label: "Completed", color: "success.main" },
  { label: "Cancelled", color: "secondary.main" },
] as const;

function TimelineContent({ origin }: { origin: Origin }): React.ReactElement {
  const [scale, setScale] = useState<Scale>("Quarter");
  const [focus, setFocus] = useState(() => dayjs());
  const [todayRequest, setTodayRequest] = useState(0);
  const [accessPermitted, setAccessPermitted] = useState(true);
  const [accessPending, setAccessPending] = useState(false);
  const [accessMessage, setAccessMessage] = useState<string | null>(null);
  const [selected, setSelected] = useState<{ projectId: string; sprintId: string } | null>(null);
  const [detailDenied, setDetailDenied] = useState(false);

  const selectedRef = useRef<{ projectId: string; sprintId: string } | null>(null);
  const resolutionSequence = useRef(0);
  const [resolution, setResolution] = useState<{
    request: { actorId: string; sessionId: string; workspaceId: string; projectId: string; sprintId: string; requestId: string };
    value: DeliverySprintContextTransportResponse;
  } | null>(null);
  const [resolutionMessage, setResolutionMessage] = useState<string | null>(null);
  const [resolving, setResolving] = useState(false);
  const [opening, setOpening] = useState(false);
  const mounted = useRef(false);
  const explicitCalendarRead = useRef(false);
  const viewportRef = useRef<HTMLDivElement>(null);
  const gridRef = useRef<HTMLDivElement>(null);
  const positionedRef = useRef<{ interval: string; todayRequest: number } | null>(
    null,
  );

  const calendarApi = useMemo(() => new TimelineCalendarInterface(), []);
  const workspaceApi = useMemo(() => new WorkspaceContextInterface(), []);
  const delivery = useMemo(() => new DeliveryScopeInterface(), []);
  const guard = useMemo(() => new RemoteCallCoordinationGuard(), []);
  const queryClient = useQueryClient();
  const protectedRead = useMemo(
    () => new ProtectedReadQuery(queryClient),
    [queryClient],
  );

  const interval = useMemo(() => period(focus, scale), [focus, scale]);
  const queryKey = useMemo(
    () =>
      [
        "timeline",
        "calendar",
        origin.actorId,
        origin.sessionId,
        origin.workspaceId,
        interval.startDate,
        interval.endDate,
      ] as const,
    [
      origin.actorId,
      origin.sessionId,
      origin.workspaceId,
      interval.startDate,
      interval.endDate,
    ],
  );

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      guard.clearContext(originKey(origin));
    };
  }, [guard, origin]);

  // 
  const calendar = useInfiniteQuery<
    TimelineCalendarPage,
    Error,
    InfiniteData<TimelineCalendarPage, string | undefined>,
    typeof queryKey,
    string | undefined
  >({
    queryKey,
    enabled: accessPermitted,
    initialPageParam: undefined,
    retry: false,
    queryFn: async ({ pageParam }) => {
      const read = async (): Promise<TimelineCalendarPage> => {
        const scope = { ...origin, queryKey };
        let page: TimelineCalendarPage;
        try {
          page = await calendarApi.readCalendar(
            { ...origin, interval },
            pageParam,
          );
        } catch (error) {
          const confirmedLoss = error instanceof TimelineReadError && error.classification === "denied" && error.status === 403;
          const settlement = confirmedLoss ? protectedRead.subscribe(scope, confirmedProtectedReadLoss(scope)) : protectedRead.subscribe(scope, null, error);
          if (settlement === "read-access-lost" && mounted.current && currentOriginMatches(origin)) {
            setAccessPermitted(false);
            setAccessMessage("Access to the Timeline calendar was lost.");
          }
          throw error;
        }

        if (!currentOriginMatches(origin)) {
          throw new Error("The Timeline calendar request is obsolete");
        }

        const settlement = protectedRead.subscribe(scope, confirmedProtectedRead(scope));
        if (settlement === "read-access-lost" && mounted.current && currentOriginMatches(origin)) {
          setAccessPermitted(false);
          setAccessMessage("Access to the Timeline calendar was lost.");
        }
        if (settlement !== "accepted") throw new Error("The Timeline read is no longer available");
        return page;
      };

      if (explicitCalendarRead.current) {
        return read();
      }

      const release = guard.tryBeginAutomatic(
        originKey(origin),
        JSON.stringify([
          "timeline-calendar",
          interval.startDate,
          interval.endDate,
          pageParam,
        ]),
      );
      if (release === null) {
        throw new Error("The Timeline calendar request is already pending");
      }
      try {
        return await read();
      } finally {
        release();
      }
    },
    getNextPageParam: (lastPage, _pages, _lastParam, params) => {
      const next = lastPage.continuation;
      return next === null || params.includes(next) ? undefined : next;
    },
  });

  const detailKey = ["timeline", "detail", origin.actorId, origin.sessionId, origin.workspaceId,
    selected?.projectId ?? null, selected?.sprintId ?? null] as const;
  const detail = useInfiniteQuery<TimelineDetailPage, Error, InfiniteData<TimelineDetailPage, string | undefined>, typeof detailKey, string | undefined>({
    queryKey: detailKey,
    enabled: accessPermitted && selected !== null && !detailDenied,
    initialPageParam: undefined,
    retry: false,
    queryFn: async ({ pageParam }) => {
      if (selected === null) throw new Error("A Sprint must be selected");
      const target = selected;
      let page: TimelineDetailPage;
      try {
        page = await calendarApi.readSprintDetails({ ...origin, ...target }, pageParam);
      } catch (error) {
        if (mounted.current && currentOriginMatches(origin) && selectedRef.current === target &&
            error instanceof TimelineReadError && error.classification === "denied" && error.status === 403) {
          const scope = { ...origin, queryKey: detailKey, resourceId: target.sprintId };
          if (protectedRead.subscribe(scope, confirmedProtectedReadLoss(scope)) === "read-access-lost") {
            ++resolutionSequence.current;
            setResolution(null);
            setResolutionMessage(null);
            setResolving(false);
            setDetailDenied(true);
          }
        }
        throw error;
      }
      if (!currentOriginMatches(origin) || selectedRef.current !== target) throw new Error("The Sprint selection is obsolete");
      return page;
    },
    getNextPageParam: (page, _pages, _param, params) => page.continuation === null || params.includes(page.continuation)
      ? undefined : page.continuation,
  });

  const detailPages = useMemo(() => {
    if (selected === null || detailDenied || detail.data === undefined) return { pages: [], invalid: false };
    const pages = detail.data.pages;
    const cursors = new Set<string>(), stories = new Set<string>();
    const first = pages[0];
    for (const [index, page] of pages.entries()) {
      const parameter = detail.data.pageParams[index];
      if (page.actorId !== origin.actorId || page.workspaceId !== origin.workspaceId ||
          page.projectId !== selected.projectId || page.sprintId !== selected.sprintId ||
          (index === 0 ? parameter !== undefined : parameter !== pages[index - 1]?.continuation || parameter === undefined || cursors.has(parameter))) return { pages: [], invalid: true };
      if (parameter !== undefined) cursors.add(parameter);
      if (first !== undefined && JSON.stringify([page.startDate, page.endDate, page.teamId, page.name, page.goal, page.state,
          page.taskCount, page.estimatedPoints, page.unestimatedTaskCount, page.completedPoints, page.progress, page.admittedTaskPoints]) !==
          JSON.stringify([first.startDate, first.endDate, first.teamId, first.name, first.goal, first.state,
          first.taskCount, first.estimatedPoints, first.unestimatedTaskCount, first.completedPoints, first.progress, first.admittedTaskPoints])) return { pages: [], invalid: true };
      for (const story of page.stories) {
        if (stories.has(story.storyId)) return { pages: [], invalid: true };
        stories.add(story.storyId);
      }
    }
    const cursor = pages.at(-1)?.continuation;
    if (cursor !== null && cursor !== undefined && cursors.has(cursor)) return { pages: [], invalid: true };
    return { pages, invalid: false };
  }, [detail.data, detailDenied, selected, origin.actorId, origin.workspaceId]);

  function selectSprint(projectId: string, sprintId: string): void {
    const target = { projectId, sprintId };
    selectedRef.current = target;
    setDetailDenied(false);
    setSelected(target);
    setResolution(null);
    setResolutionMessage(null);
    setResolving(false);
    const sequence = ++resolutionSequence.current;
    const context = UseWorkspaceUiStore.getState().acceptedContext;
    const binding = sessionCoordinatorBindingStore.getSnapshot();
    if (context === null || !currentOriginMatches(origin) || binding === null ||
        !binding.coordinator.isCurrentCommittedSession(origin) || binding.coordinator.currentDiscovery(context) === undefined) {
      setResolutionMessage("Delivery entry is unavailable for this Sprint; its details may still be inspected.");
      return;
    }
    const request = { ...origin, ...target, requestId: crypto.randomUUID() };
    const discoveryRequest = { ...origin, projectId };
    const generation = binding.coordinator.beginDiscoverySelection();
    const current = () => mounted.current && resolutionSequence.current === sequence && selectedRef.current === target &&
      UseWorkspaceUiStore.getState().acceptedContext === context && sessionCoordinatorBindingStore.getSnapshot() === binding &&
      binding.coordinator.isCurrentDiscoverySelection(generation, discoveryRequest);
    setResolving(true);
    void Promise.all([delivery.resolveSprint(request), workspaceApi.discover(discoveryRequest)]).then(([value, discovered]) => {
      if (!current()) return;
      const posture = discovered.kind === "confirmed" ? discovered.value.perspectives.find(item => item.perspective === "Timeline") : undefined;
      const active = delivery.getCurrentSprintResolution();
      if (discovered.kind !== "confirmed" || discovered.scope.actorId !== origin.actorId ||
          discovered.scope.sessionId !== origin.sessionId || discovered.scope.workspaceId !== origin.workspaceId ||
          discovered.scope.projectId !== projectId || discovered.selectedWorkspaceId !== origin.workspaceId ||
          discovered.selectedProjectId !== projectId || posture?.decision !== "allowed" || posture.posture === "HIDDEN" ||
          active === null || active.requestId !== request.requestId || active.projectId !== projectId ||
          active.sprintId !== sprintId || value.projectId !== projectId || value.sprintId !== sprintId) {
        setResolutionMessage("Delivery entry is unavailable for this Sprint; its details may still be inspected.");
        return;
      }
      delivery.reconcileSprintContext(request, active, context, value);
      const delivered = UseWorkspaceUiStore.getState().acceptedContext;
      if (delivered === null || delivered === context || delivered.projectId !== projectId || delivered.sprint?.id !== sprintId) {
        setResolutionMessage("Sprint context could not be confirmed.");
        return;
      }
      binding.coordinator.reconcileDiscovery(discovered, discoveryRequest, generation);
      const accepted = UseWorkspaceUiStore.getState().acceptedContext;
      const confirmed = accepted === null ? undefined : binding.coordinator.currentDiscovery(accepted);
      const permitted = confirmed?.value.perspectives.find(item => item.perspective === "Timeline");
      if (accepted === null || accepted.projectId !== projectId || accepted.sprint?.id !== sprintId ||
          permitted?.decision !== "allowed" || permitted.posture === "HIDDEN") {
        if (accepted === delivered || accepted !== null && accepted.actorId === origin.actorId &&
            accepted.sessionId === origin.sessionId && accepted.workspaceId === origin.workspaceId &&
            accepted.projectId === projectId && accepted.sprint?.id === sprintId && accepted.perspective === "Timeline") {
          UseWorkspaceUiStore.getState().applyDeliveryContext(context);
        }
        setResolutionMessage("Sprint context could not be confirmed.");
        return;
      }
      setResolution({ request, value });
    }).catch(() => {
      if (mounted.current && resolutionSequence.current === sequence && selectedRef.current === target)
        setResolutionMessage("Delivery entry is unavailable for this Sprint; its details may still be inspected.");
    }).finally(() => { if (mounted.current && resolutionSequence.current === sequence) setResolving(false); });
  }

  function closeDetails(): void {
    ++resolutionSequence.current;
    selectedRef.current = null;
    setSelected(null); setDetailDenied(false); setResolution(null); setResolutionMessage(null); setResolving(false);
  }

  async function openDelivery(perspective: "Outline" | "Board"): Promise<void> {
    const captured = resolution;
    const target = selectedRef.current;
    const binding = sessionCoordinatorBindingStore.getSnapshot();
    const context = UseWorkspaceUiStore.getState().acceptedContext;
    if (opening || captured === null || target === null || binding === null ||
        captured.request.projectId !== target.projectId || captured.request.sprintId !== target.sprintId ||
        context === null || context.projectId !== target.projectId || context.sprint?.id !== target.sprintId ||
        !currentOriginMatches(origin) || !binding.coordinator.isCurrentCommittedSession(origin)) return;
    const request = { ...origin, projectId: target.projectId };
    const generation = binding.coordinator.beginDiscoverySelection();
    const current = () => mounted.current && selectedRef.current === target &&
      UseWorkspaceUiStore.getState().acceptedContext === context &&
      sessionCoordinatorBindingStore.getSnapshot() === binding && binding.coordinator.isCurrentDiscoverySelection(generation, request);
    setOpening(true); setResolutionMessage(null);
    try {
      const discovered = await workspaceApi.discover(request);
      if (!current()) return;
      const posture = discovered.kind === "confirmed" ? discovered.value.perspectives.find(item => item.perspective === perspective) : undefined;
      if (discovered.kind !== "confirmed" || discovered.scope.actorId !== origin.actorId ||
          discovered.scope.sessionId !== origin.sessionId || discovered.scope.workspaceId !== origin.workspaceId ||
          discovered.scope.projectId !== target.projectId || discovered.selectedWorkspaceId !== origin.workspaceId ||
          discovered.selectedProjectId !== target.projectId || posture?.decision !== "allowed" || posture.posture === "HIDDEN" ||
          captured.value.projectId !== target.projectId || captured.value.sprintId !== target.sprintId) {
        setResolutionMessage(`${perspective} access or Sprint context is unavailable or denied.`); return;
      }
      binding.coordinator.reconcileDiscovery(discovered, request, generation);
      const accepted = UseWorkspaceUiStore.getState().acceptedContext;
      const confirmed = accepted === null ? undefined : binding.coordinator.currentDiscovery(accepted);
      const permitted = confirmed?.value.perspectives.find(item => item.perspective === perspective);
      if (accepted === null || accepted.projectId !== target.projectId || accepted.sprint?.id !== target.sprintId ||
          permitted?.decision !== "allowed" || permitted.posture === "HIDDEN") {
        if (accepted !== null && accepted.actorId === origin.actorId &&
            accepted.sessionId === origin.sessionId && accepted.workspaceId === origin.workspaceId && accepted.projectId === target.projectId) {
          UseWorkspaceUiStore.getState().applyDeliveryContext(context);
        }
        setResolution(null);
        setResolutionMessage(`${perspective} access could not be confirmed. Select the Sprint to try again.`); return;
      }
      UseWorkspaceUiStore.getState().acceptPerspective(perspective, accepted);
    } catch {
      if (current()) setResolutionMessage(`${perspective} access is unavailable.`);
    } finally { if (mounted.current) setOpening(false); }
  }

  const calendarRows = useMemo(() => {
    if (calendar.data === undefined) return { rows: [], invalid: false };
    const projectIds = new Set<string>();
    const cursors = new Set<string>();
    const rows: Array<{ projectId: string; name?: string; count: number | null; height: number;
      bars: Array<{ bar: TimelineBar; left: number; width: number; level: number }> }> = [];
    for (const [index, page] of calendar.data.pages.entries()) {
      const parameter = calendar.data.pageParams[index];
      const previous = index === 0 ? undefined : calendar.data.pages[index - 1]?.continuation;
      if (page.actorId !== origin.actorId || page.workspaceId !== origin.workspaceId ||
          page.interval.startDate !== interval.startDate || page.interval.endDate !== interval.endDate ||
          (index === 0 ? parameter !== undefined : parameter !== previous || parameter === undefined || cursors.has(parameter))) {
        return { rows: [], invalid: true };
      }
      if (parameter !== undefined) cursors.add(parameter);
      for (const lane of page.lanes) {
        if (projectIds.has(lane.projectId)) return { rows: [], invalid: true };
        projectIds.add(lane.projectId);
        const ends: string[] = [];
        const bars = lane.sprints.map(bar => {
          const start = bar.startDate < interval.startDate ? interval.startDate : bar.startDate;
          const end = bar.endDate > interval.endDate ? interval.endDate : bar.endDate;
          let level = ends.findIndex(previousEnd => previousEnd < start);
          if (level < 0) level = ends.length;
          ends[level] = end;
          return { bar, level, left: dayjs(start).diff(dayjs(interval.startDate), "day") * dayWidth,
            width: (dayjs(end).diff(dayjs(start), "day") + 1) * dayWidth };
        });
        rows.push({ projectId: lane.projectId, name: lane.name, count: lane.intersectingCount,
          height: Math.max(48, ends.length * 34 + 12), bars });
      }
    }
    const finalCursor = calendar.data.pages.at(-1)?.continuation;
    if (finalCursor !== null && finalCursor !== undefined && cursors.has(finalCursor)) return { rows: [], invalid: true };
    return { rows, invalid: false };
  }, [calendar.data, origin.actorId, origin.workspaceId, interval.startDate, interval.endDate]);

  async function moreProjects(): Promise<void> {
    if (calendar.hasNextPage && !calendar.isFetching && !calendarRows.invalid) await calendar.fetchNextPage();
  }

  // 
  function previousPeriod(): void {
    setFocus((current) => movePeriod(current, scale, -1));
  }

  function nextPeriod(): void {
    setFocus((current) => movePeriod(current, scale, 1));
  }

  // 
  function changeScale(event: SelectChangeEvent<string>): void {
    const value = event.target.value;
    if (
      value !== "Week" &&
      value !== "Month" &&
      value !== "Quarter" &&
      value !== "Year"
    ) {
      throw new Error("Invalid Timeline scale");
    }
    setScale(value);
  }

  // 
  function today(): void {
    setFocus(dayjs());
    setTodayRequest((request) => request + 1);
  }

  // 
  async function retryCalendar(): Promise<void> {
    if (!accessPermitted || calendar.isFetching) {
      return;
    }
    explicitCalendarRead.current = true;
    try {
      await calendar.refetch({ cancelRefetch: false });
    } finally {
      explicitCalendarRead.current = false;
    }
  }

  async function retryAccess(): Promise<void> {
    if (accessPending) {
      return;
    }

    const captured = UseWorkspaceUiStore.getState().acceptedContext;
    const binding = sessionCoordinatorBindingStore.getSnapshot();
    if (captured === null || !currentOriginMatches(origin) || binding === null ||
        !binding.coordinator.isCurrentCommittedSession(origin)) {
      setAccessMessage("Workspace access could not be confirmed.");
      return;
    }
    const request = { ...origin, ...(captured.projectId === null ? {} : { projectId: captured.projectId }) };
    const generation = binding.coordinator.beginDiscoverySelection();
    const isCurrent = () => mounted.current && currentOriginMatches(origin) &&
      UseWorkspaceUiStore.getState().acceptedContext === captured &&
      sessionCoordinatorBindingStore.getSnapshot() === binding &&
      binding.coordinator.isCurrentDiscoverySelection(generation, request);
    setAccessPending(true);
    setAccessPermitted(false);
    setAccessMessage(null);
    try {
      const result = await workspaceApi.discover(request);
      if (!isCurrent()) return;
      const posture = result.kind === "confirmed"
        ? result.value.perspectives.find((entry) => entry.perspective === "Timeline")
        : undefined;
      if (result.kind !== "confirmed" || posture?.decision !== "allowed") {
        setAccessMessage(result.kind === "denied" || posture?.decision === "denied"
          ? "Workspace access was denied." : "The workspace access assessment is unavailable.");
        return;
      }
      binding.coordinator.reconcileDiscovery(result, request, generation);
      const accepted = UseWorkspaceUiStore.getState().acceptedContext;
      const confirmed = accepted === null ? undefined : binding.coordinator.currentDiscovery(accepted);
      const confirmedPosture = confirmed?.value.perspectives.find((entry) => entry.perspective === "Timeline");
      if (accepted === captured || confirmedPosture?.decision !== "allowed") {
        setAccessMessage("The workspace access assessment could not be verified.");
        return;
      }
      if (confirmedPosture.posture === "HIDDEN") {
        setAccessMessage("Timeline is unavailable in this workspace.");
        return;
      }
      setAccessPermitted(true);
    } catch {
      if (isCurrent()) {
        setAccessMessage("The workspace access request failed.");
      }
    } finally {
      if (mounted.current && currentOriginMatches(origin)) {
        setAccessPending(false);
      }
    }
  }

  // 
  useLayoutEffect(() => {
    const viewport = viewportRef.current;
    const grid = gridRef.current;
    if (viewport === null || grid === null) {
      return;
    }

    const intervalKey = `${interval.startDate}/${interval.endDate}`;
    const previous = positionedRef.current;
    const intervalChanged = previous === null || previous.interval !== intervalKey;
    const todayRequested =
      previous !== null && previous.todayRequest !== todayRequest;
    if (!intervalChanged && !todayRequested) {
      return;
    }

    const todayDate = dayjs().format("YYYY-MM-DD");
    if (todayDate >= interval.startDate && todayDate <= interval.endDate) {
      const dayIndex = dayjs(todayDate).diff(dayjs(interval.startDate), "day");
      const gridLeft =
        grid.getBoundingClientRect().left -
        viewport.getBoundingClientRect().left +
        viewport.scrollLeft;
      viewport.scrollLeft =
        gridLeft + (dayIndex + 0.5) * dayWidth - viewport.clientWidth / 2;
    } else {
      viewport.scrollLeft = 0;
    }

    positionedRef.current = { interval: intervalKey, todayRequest };
  }, [interval.startDate, interval.endDate, todayRequest]);

  const days = dayjs(interval.endDate).diff(dayjs(interval.startDate), "day") + 1;

  return (
    <Box component="section" aria-labelledby="timeline-title" sx={{ p: 2, minWidth: 0 }}>
      <Typography id="timeline-title" variant="h5" component="h1" gutterBottom>
        Timeline
      </Typography>

      <Stack
        direction={{ xs: "column", sm: "row" }}
        spacing={1}
        alignItems={{ sm: "center" }}
        sx={{ mb: 2 }}
      >
        <FormControl size="small" sx={{ minWidth: 140 }}>
          <InputLabel id="timeline-scale-label">Scale</InputLabel>
          <Select<string>
            labelId="timeline-scale-label"
            label="Scale"
            value={scale}
            onChange={changeScale}
          >
            <MenuItem value="Week">Week</MenuItem>
            <MenuItem value="Month">Month</MenuItem>
            <MenuItem value="Quarter">Quarter</MenuItem>
            <MenuItem value="Year">Year</MenuItem>
          </Select>
        </FormControl>
        <Button onClick={previousPeriod}>Previous period</Button>
        <Button onClick={nextPeriod}>Next period</Button>
        <Button onClick={today}>Today</Button>
        <Typography aria-live="polite">
          {interval.startDate} – {interval.endDate}
        </Typography>
      </Stack>

      <Stack direction="row" spacing={2} useFlexGap flexWrap="wrap" sx={{ mb: 1 }}>
        {lifecycleLegend.map(({ label, color }) => (
          <Stack key={label} direction="row" spacing={0.5} alignItems="center">
            <Box
              aria-hidden="true"
              sx={{ width: 12, height: 12, bgcolor: color, borderRadius: 0.5 }}
            />
            <Typography variant="caption">{label}</Typography>
          </Stack>
        ))}
      </Stack>

      <Box sx={{ display: "flex", border: 1, borderColor: "divider", minWidth: 0 }}>
        <Box sx={{ width: 160, flex: "0 0 160px", borderRight: 1, borderColor: "divider" }}>
          <Typography variant="subtitle2" sx={{ height: 34, px: 1, pt: 0.5 }}>Projects</Typography>
          {accessPermitted && calendarRows.rows.map(row => (
            <Box key={row.projectId} sx={{ height: row.height, borderTop: 1, borderColor: "divider", pt: 0.5, px: 1 }}>
              <Typography variant="body2">{row.name ?? "Project"}</Typography>
              <Typography variant="caption">{row.count === null ? "Sprint count unavailable" : `${row.count} Sprints`}</Typography>
            </Box>
          ))}
        </Box>
        <Box
          ref={viewportRef}
          role="region"
          aria-label="Timeline dates"
          tabIndex={0}
          sx={{ minWidth: 0, flex: 1, overflowX: "auto" }}
        >
          <Box
            ref={gridRef}
            sx={{ display: "flex", width: days * dayWidth, height: 34 }}
          >
            {Array.from({ length: days }, (_, index) => {
              const date = dayjs(interval.startDate).add(index, "day");
              return (
                <Box
                  key={date.format("YYYY-MM-DD")}
                  sx={{
                    width: dayWidth,
                    flex: `0 0 ${dayWidth}px`,
                    p: 0.5,
                    borderRight: 1,
                    borderColor: "divider",
                    textAlign: "center",
                  }}
                >
                  <Typography variant="caption" component="time" dateTime={date.format("YYYY-MM-DD")}>
                    {date.format("D MMM")}
                  </Typography>
                </Box>
              );
            })}
          </Box>
          {accessPermitted && calendarRows.rows.map(row => (
            <Box key={row.projectId} sx={{ position: "relative", width: days * dayWidth, height: row.height,
              borderTop: 1, borderColor: "divider" }}>
              {row.bars.map(({ bar, left, width, level }) => {
                const color = lifecycleLegend.find(item => item.label.toLowerCase() === bar.state)?.color ?? "grey.500";
                const active = selected?.projectId === row.projectId && selected.sprintId === bar.sprintId;
                return <Button key={bar.sprintId} size="small" variant="contained" aria-pressed={active}
                  data-timeline-bar="true"
                  onKeyDown={event => {
                    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
                    const buttons = Array.from(event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>("button[data-timeline-bar]") ?? []);
                    const index = buttons.indexOf(event.currentTarget);
                    const neighbor = buttons[index + (event.key === "ArrowRight" ? 1 : -1)];
                    if (neighbor !== undefined) { event.preventDefault(); neighbor.focus(); }
                  }}
                  aria-label={`${bar.name ?? `Sprint ${bar.sprintId}`}, ${bar.startDate} to ${bar.endDate}, ${bar.state ?? "state unavailable"}`}
                  title={`${bar.name ?? "Sprint"}: ${bar.startDate} – ${bar.endDate}`}
                  onClick={() => selectSprint(row.projectId, bar.sprintId)}
                  sx={{ position: "absolute", left, width, top: level * 34 + 6, height: 28,
                    overflow: "hidden", whiteSpace: "nowrap", bgcolor: color, textTransform: "none" }}>
                  {bar.name ?? "Sprint"}
                </Button>;
              })}
            </Box>
          ))}
        </Box>
      </Box>

      <Stack spacing={1} sx={{ mt: 2 }}>
        {accessPending && <Alert severity="info">Checking workspace access.</Alert>}
        {accessMessage !== null && <Alert severity="warning">{accessMessage}</Alert>}
        {!accessPermitted && (
          <Button onClick={() => void retryAccess()} disabled={accessPending}>
            Retry access
          </Button>
        )}
        {accessPermitted && calendar.isFetching && (
          <Alert severity="info">Loading the Timeline calendar.</Alert>
        )}
        {accessPermitted && calendar.isError && (
          <Alert severity="warning">
            {calendar.error instanceof TimelineReadError && calendar.error.classification === "denied"
              ? "Access to this Timeline calendar was denied."
              : "The Timeline calendar is unavailable."}
          </Alert>
        )}
        {accessPermitted && calendar.data !== undefined && calendarRows.invalid && (
          <Alert severity="warning">The Timeline pages could not be matched to this period.</Alert>
        )}
        {accessPermitted && calendar.data !== undefined && !calendarRows.invalid && calendarRows.rows.length === 0 && !calendar.isFetching && (
          <Alert severity="info">No Projects are available for this period.</Alert>
        )}
        {accessPermitted && calendar.isError && calendar.data !== undefined && !calendarRows.invalid && (
          <Alert severity="warning">Showing previously loaded Timeline data; it may be out of date.</Alert>
        )}
        {accessPermitted && calendarRows.rows.some(row => row.count === null) && (
          <Alert severity="info">Some Sprint counts are unavailable.</Alert>
        )}
        {accessPermitted && calendar.hasNextPage && !calendarRows.invalid && (
          <Button onClick={() => void moreProjects()} disabled={calendar.isFetching}>More Projects</Button>
        )}
        {accessPermitted && calendar.isError && (
          <Button onClick={() => void retryCalendar()} disabled={calendar.isFetching}>
            Retry calendar
          </Button>
        )}
      </Stack>

      {selected !== null && (
        <Box component="section" aria-label="Sprint details" sx={{ mt: 2, p: 2, border: 1, borderColor: "divider" }}>
          <Stack spacing={1}>
            <Stack direction="row" spacing={1} alignItems="center">
              <Typography variant="h6">{detailPages.pages[0]?.name ?? "Sprint details"}</Typography>
              <Button onClick={closeDetails}>Close</Button>
            </Stack>
            {detail.isFetching && <Typography role="status">Loading Sprint details…</Typography>}
            {detailDenied && <Alert severity="warning">Access to these Sprint details was denied.</Alert>}
            {!detailDenied && detail.isError && <Alert severity="warning">Sprint details are unavailable.{detail.data !== undefined ? " Previously loaded details may be out of date." : ""}</Alert>}
            {detailPages.invalid && <Alert severity="warning">Sprint detail pages could not be matched. Refresh the selection.</Alert>}
            {!detailPages.invalid && detailPages.pages[0] !== undefined && (() => {
              const first = detailPages.pages[0];
              return <>
                <Typography>{first.startDate} – {first.endDate} · {first.state ?? "State unavailable"}</Typography>
                {first.goal !== undefined && <Typography>Goal: {first.goal}</Typography>}
                {first.teamId !== undefined && <Typography>Team: {first.teamId}</Typography>}
                <Typography>Tasks: {first.taskCount ?? "unavailable"}; estimated points: {first.estimatedPoints ?? "unavailable"}; unestimated tasks: {first.unestimatedTaskCount ?? "unavailable"}; completed points: {first.completedPoints ?? "unavailable"}</Typography>
                <Typography>Progress: {first.progress.percentage === null ? "unavailable" : `${first.progress.percentage}%`} ({first.progress.doneTaskCount ?? "?"} of {first.progress.taskCount ?? "?"} tasks done)</Typography>
                {detailPages.pages.some(page => !page.complete) && <Alert severity="info">Some admitted work evidence is incomplete.</Alert>}
                {detailPages.pages.flatMap(page => page.stories).map(story => <Typography key={story.storyId}>
                  {story.title ?? "Story"} · {story.taskCount === null ? "Task count unavailable" : `${story.taskCount} tasks`}
                </Typography>)}
                {detail.hasNextPage && <Button disabled={detail.isFetching} onClick={() => void detail.fetchNextPage()}>More Stories</Button>}
              </>;
            })()}
            {detailDenied ? <Button onClick={() => setDetailDenied(false)}>Retry details</Button> :
              detail.isError && <Button disabled={detail.isFetching} onClick={() => void detail.refetch()}>Retry details</Button>}
            {resolving && <Typography role="status">Checking delivery entry…</Typography>}
            {resolutionMessage !== null && <Alert severity="info">{resolutionMessage}</Alert>}
            <Stack direction="row" spacing={1}>
              <Button disabled={resolution === null || resolving || opening} onClick={() => void openDelivery("Outline")}>Open Outline</Button>
              <Button disabled={resolution === null || resolving || opening} onClick={() => void openDelivery("Board")}>Open Board</Button>
            </Stack>
          </Stack>
        </Box>
      )}


    </Box>
  );
}

export function TimelineView(): React.ReactElement | null {
  const context = UseWorkspaceUiStore((state) => state.acceptedContext);
  const initialOrigin = useRef(context === null ? null : originKey(context));

  if (context === null) {
    return <Alert severity="warning">Workspace context is unavailable.</Alert>;
  }
  if (context.perspective !== "Timeline") {
    return null;
  }
  if (initialOrigin.current !== originKey(context)) {
    return <Alert severity="warning">Workspace access must be confirmed again.</Alert>;
  }

  return (
    <TimelineContent
      origin={{
        actorId: context.actorId,
        sessionId: context.sessionId,
        workspaceId: context.workspaceId,
      }}
    />
  );
}

/*  */
