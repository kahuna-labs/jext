import * as React from "react";
import dayjs from "dayjs";
import utc from "dayjs/plugin/utc";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Alert,
  Box,
  Button,
  FormControl,
  InputLabel,
  MenuItem,
  Select,
  Slider,
  Stack,
  Tab,
  Tabs,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableRow,
  TextField,
  Typography,
} from "@mui/material";
import { Bar, BarChart, Brush, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

import type { ContributorSelection, DeliveryReportTransportResponse, ReportContributor, ReportMetricSample } from "../../api/reportingSchemas";
import { DeliveryReportingInterface } from "../../api/DeliveryReportingInterface";
import { RemoteCallCoordinationGuard } from "../../api/RemoteCallCoordinationGuard";
import type { BrowserJsonValue } from "../../models/browserCategories";
import type {
  AcceptedDeliveryReportSelectionBrowserValue,
  AcceptedWorkspaceDeliveryContextBrowserProjection,
} from "../../models/browserProjections";
import { DeliveryReportQuery } from "../../queries/DeliveryReportQuery";
import { DeliveryReportQueryKeys } from "../../queries/QueryClient";
import { DeliveryReportExportMutation } from "../../mutations/DeliveryReportExportMutation";
import { UseWorkspaceUiStore } from "../../state/useWorkspaceUiStore";
import { workspaceToolbarSx } from "../viewStyling";
import { workspaceColors } from "../workspaceTheme";
import { SharedObjectPopup } from "../work/SharedObjectPopup";

dayjs.extend(utc);

type Selection = AcceptedDeliveryReportSelectionBrowserValue;
type DeliveryContext = AcceptedWorkspaceDeliveryContextBrowserProjection;

type ScopeState = Readonly<{
  selection: Selection;
  generation: number;
}>;

type DateDraft = Readonly<{
  start: string;
  end: string;
}>;

type ReportScopeChange =
  | Readonly<{ kind: "date"; field: "start" | "end"; value: string }>
  | Readonly<{
      kind: "patch";
      patch: Partial<
        Pick<
          Selection,
          | "projectId"
          | "teamId"
          | "fieldFilters"
          | "dateRange"
          | "sprintIds"
          | "comparisonSprintIds"
          | "cutoff"
        >
      >;
    }>;

const metrics = [
  "Committed vs. completed points",
  "Sprint velocity",
  "Burnup",
  "Burndown",
  "Progress burndown",
  "Cycle time",
  "Throughput",
  "Task completion",
] as const;

type Metric = (typeof metrics)[number];
type ThroughputGrouping = "Daily" | "Weekly" | "Sprint";

const metricKeys: Record<Metric, readonly string[]> = {
  "Committed vs. completed points": ["commitment", "completed"],
  "Sprint velocity": ["velocity"],
  Burnup: ["burnup"],
  Burndown: ["burndown"],
  "Progress burndown": ["progressBurndown"],
  "Cycle time": ["cycleTime"],
  Throughput: ["throughput"],
  "Task completion": ["taskCompletion"],
};
const comparisonKeys = new Set(["commitment", "completed", "completion", "scopeEvents", "scopeEventCount", "scopeAdded", "scopeRemoved", "throughput", "cycleTime"]);

type Inspection = Readonly<{
  scopeKey: string;
  generation: number;
  metric: string;
  sprintId: string;
  sample: ReportMetricSample | null;
  constraint: ContributorSelection | null;
  result: DeliveryReportTransportResponse | null;
  pending: boolean;
  error: boolean;
}>;

function isMetric(value: string): value is Metric {
  return metrics.some((metric) => metric === value);
}

function isGrouping(value: string): value is ThroughputGrouping {
  return value === "Daily" || value === "Weekly" || value === "Sprint";
}

function isUtcDate(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const parsed = dayjs.utc(`${value}T00:00:00.000Z`);
  return parsed.isValid() && parsed.format("YYYY-MM-DD") === value;
}

function utcDateTime(value: string): string | null {
  const match =
    /^(\d{4}-\d{2}-\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,6}))?)?(Z|\+00:00)?$/.exec(
      value,
    );
  if (match === null) return null;

  const date = match[1];
  const hours = match[2];
  const minutes = match[3];
  const seconds = match[4] === undefined ? "00" : match[4];
  const milliseconds =
    match[5] === undefined ? "000" : match[5].slice(0, 3).padEnd(3, "0");

  if (
    !isUtcDate(date) ||
    Number(hours) > 23 ||
    Number(minutes) > 59 ||
    Number(seconds) > 59
  ) {
    return null;
  }

  const parsed = dayjs.utc(
    `${date}T${hours}:${minutes}:${seconds}.${milliseconds}Z`,
  );
  if (!parsed.isValid()) return null;
  return parsed.toISOString();
}

function validateJson(value: BrowserJsonValue): void {
  if (typeof value === "number" && !Number.isFinite(value)) {
    throw new TypeError("Report filters must contain finite JSON numbers.");
  }
  if (value !== null && typeof value === "object") {
    for (const child of Object.values(value)) validateJson(child);
  }
}

function validateSelection(selection: Selection, context: DeliveryContext): void {
  if (
    selection.actorId !== context.actorId ||
    selection.workspaceId !== context.workspaceId
  ) {
    throw new Error("The report selection does not match the current context.");
  }

  validateJson(selection.fieldFilters);

  if (selection.dateRange !== null) {
    const { startUtcDate, endUtcDate } = selection.dateRange;
    if (
      !isUtcDate(startUtcDate) ||
      !isUtcDate(endUtcDate) ||
      startUtcDate > endUtcDate
    ) {
      throw new Error("Report dates must be valid and ordered UTC dates.");
    }
  }

  if (selection.cutoff !== null) {
    if (Object.keys(selection.fieldFilters).length !== 0) {
      throw new Error("Historical reports do not support these field filters.");
    }
    if (
      selection.cutoff.kind === "utcTime" &&
      utcDateTime(selection.cutoff.utcTime) === null
    ) {
      throw new Error("The historical cutoff must be a valid UTC date and time.");
    }
  }
}

function selectionKey(selection: Selection): string {
  const serialized = JSON.stringify(selection, (_key, value: unknown) => {
    if (value !== null && typeof value === "object" && !Array.isArray(value)) {
      return Object.fromEntries(
        Object.entries(value).sort(([left], [right]) =>
          left < right ? -1 : left > right ? 1 : 0,
        ),
      );
    }
    return value;
  });
  if (serialized === undefined) {
    throw new TypeError("The report selection cannot be serialized.");
  }
  return serialized;
}

function contextSprint(context: DeliveryContext) {
  const sprint = context.sprint;
  if (sprint === null || context.projectId !== sprint.projectId) return null;
  return sprint;
}

function initializeReportScope(context: DeliveryContext): Selection {
  const sprint = contextSprint(context);
  const interval = context.interval;
  const today = dayjs.utc().format("YYYY-MM-DD");

  const selection: Selection = {
    actorId: context.actorId,
    workspaceId: context.workspaceId,
    projectId: context.projectId,
    teamId: sprint === null ? context.teamId : sprint.teamId,
    fieldFilters: {},
    dateRange:
      interval !== null
        ? { startUtcDate: interval.startDate, endUtcDate: interval.endDate }
        : sprint === null
          ? { startUtcDate: today, endUtcDate: today }
          : null,
    sprintIds: sprint === null ? [] : [sprint.id],
    comparisonSprintIds: null,
    cutoff: null,
  };

  validateSelection(selection, context);
  return selection;
}

function dateDraftFor(selection: Selection): DateDraft {
  return selection.dateRange === null
    ? { start: "", end: "" }
    : {
        start: selection.dateRange.startUtcDate,
        end: selection.dateRange.endUtcDate,
      };
}

function PulseForContext({ context }: { context: DeliveryContext }) {
  const queryClient = useQueryClient();
  const [initialSelection] = React.useState(() =>
    initializeReportScope(context),
  );
  const [scope, setScope] = React.useState<ScopeState>(() => ({
    selection: initialSelection,
    generation: 0,
  }));
  const scopeRef = React.useRef(scope);
  const [dateDraft, setDateDraft] = React.useState<DateDraft>(() =>
    dateDraftFor(initialSelection),
  );
  const dateDraftRef = React.useRef(dateDraft);
  const [dateError, setDateError] = React.useState<string | null>(null);
  const [cutoffDraft, setCutoffDraft] = React.useState("");
  const [cutoffError, setCutoffError] = React.useState<string | null>(null);
  const [comparison, setComparison] = React.useState<readonly [string, string]>([
    "",
    "",
  ]);
  const [selectedMetric, setSelectedMetric] = React.useState<Metric>(
    "Committed vs. completed points",
  );
  const [grouping, setGrouping] = React.useState<ThroughputGrouping>("Daily");
  const [confirmedResultKey, setConfirmedResultKey] = React.useState<
    string | null
  >(null);
  const [page, setPage] = React.useState(0);
  const [ranges, setRanges] = React.useState<Record<string, readonly [number, number]>>({});
  const [inspection, setInspection] = React.useState<Inspection | null>(null);
  const inspectionRef = React.useRef<Inspection | null>(null);
  const [detailsTab, setDetailsTab] = React.useState(0);
  const popupRef = React.useRef<React.ElementRef<typeof SharedObjectPopup>>(null);
  const inspectionSequence = React.useRef(0);

  const [guard] = React.useState(() => new RemoteCallCoordinationGuard());
  const [reportQuery] = React.useState(
    () =>
      new DeliveryReportQuery(queryClient, {
        actorId: context.actorId,
        sessionId: context.sessionId,
        workspaceId: context.workspaceId,
      }, new DeliveryReportingInterface()),
  );

  const selection = scope.selection;
  const currentKey = selectionKey(selection);
  const queryKey = React.useMemo(
    () => DeliveryReportQueryKeys.report(context.sessionId, selection),
    [context.sessionId, selection],
  );
  const guardContext = JSON.stringify([
    context.actorId,
    context.sessionId,
    context.workspaceId,
  ]);

  const report = useQuery<DeliveryReportTransportResponse, Error>({
    queryKey,
    // Live invalidation may refetch through either observer of this cache key.
    queryFn: () => reportQuery.request(selection, {
      kind: "automatic",
      contextId: guardContext,
      requestIdentity: JSON.stringify(["delivery-report", currentKey, scope.generation]),
    }),
    enabled: false,
    retry: false,
    structuralSharing: false,
  });

  // 
  React.useEffect(() => {
    const release = guard.tryBeginAutomatic(
      guardContext,
      `report:${scope.generation}`,
    );
    if (release === null) return;

    const initialCount = queryClient.getQueryState(queryKey)?.dataUpdateCount;
    let started = false;
    let released = false;

    const releaseCycle = () => {
      if (!released) {
        released = true;
        release();
      }
    };

    const observe = () => {
      if (!started) return;
      const state = queryClient.getQueryState(queryKey);
      if (state === undefined) return;

      if (
        state.status === "success" &&
        state.fetchStatus === "idle" &&
        state.dataUpdateCount > (initialCount === undefined ? 0 : initialCount) &&
        scopeRef.current.generation === scope.generation &&
        state.data !== undefined &&
        reportQuery.isCurrentResult(selection, state.data as DeliveryReportTransportResponse)
      ) {
        setConfirmedResultKey(currentKey);
      }
      if (state.fetchStatus === "idle") releaseCycle();
    };

    const unsubscribe = queryClient.getQueryCache().subscribe(observe);
    try {
      reportQuery.subscribe(selection);
      started = true;
      observe();
    } catch (error) {
      unsubscribe();
      releaseCycle();
      throw error;
    }

    return () => {
      unsubscribe();
      releaseCycle();
    };
  }, [
    currentKey,
    guard,
    guardContext,
    queryClient,
    queryKey,
    reportQuery,
    scope.generation,
    selection,
  ]);

  React.useEffect(
    () => () => {
      reportQuery.dispose();
      guard.clearContext(guardContext);
    },
    [guard, guardContext, reportQuery],
  );

  // 
  React.useEffect(() => {
    reportQuery.reconcile(selection, report);
  }, [
    reportQuery,
    selection,
    report.status,
    report.data,
    report.error,
    report.isFetching,
  ]);

  const acceptReportSelection = (candidate: Selection): void => {
    const snapshot = structuredClone(candidate);
    validateSelection(snapshot, context);

    const previous = scopeRef.current;
    if (selectionKey(previous.selection) === selectionKey(snapshot)) return;

    void queryClient.cancelQueries({
      queryKey: DeliveryReportQueryKeys.report(context.sessionId, previous.selection),
      exact: true,
    });

    const next: ScopeState = {
      selection: snapshot,
      generation: previous.generation + 1,
    };
    scopeRef.current = next;
    inspectionSequence.current += 1;
    reportQuery.invalidateContributor();
    inspectionRef.current = null;
    setInspection(null);
    setDetailsTab(0);
    popupRef.current?.close({});
    setPage(0);
    setRanges({});
    setComparison(snapshot.comparisonSprintIds ?? ["", ""]);
    setConfirmedResultKey(null);
    setScope(next);
  };

  // 
  const reportScope = (change: ReportScopeChange): void => {
    const current = scopeRef.current.selection;

    if (change.kind === "date") {
      const nextDraft: DateDraft = {
        ...dateDraftRef.current,
        [change.field]: change.value,
      };
      dateDraftRef.current = nextDraft;
      setDateDraft(nextDraft);

      if (
        !isUtcDate(nextDraft.start) ||
        !isUtcDate(nextDraft.end) ||
        nextDraft.start > nextDraft.end
      ) {
        setDateError("Enter valid UTC dates with Start no later than End.");
        return;
      }

      setDateError(null);
      acceptReportSelection({
        ...current,
        dateRange: {
          startUtcDate: nextDraft.start,
          endUtcDate: nextDraft.end,
        },
        sprintIds: [],
      });
      return;
    }

    const next = { ...current, ...change.patch };
    validateSelection(next, context);
    if ("dateRange" in change.patch) {
      const nextDraft = dateDraftFor(next);
      dateDraftRef.current = nextDraft;
      setDateDraft(nextDraft);
      setDateError(null);
    }
    acceptReportSelection(next);
  };

  // 
  const selectedSprint = (): void => {
    const sprint = contextSprint(context);
    if (sprint === null) return;
    reportScope({
      kind: "patch",
      patch: { dateRange: null, sprintIds: [sprint.id] },
    });
  };

  // 
  const allTime = (): void => {
    reportScope({
      kind: "patch",
      patch: { dateRange: null, sprintIds: [] },
    });
  };

  // 
  const asOfUtcTime = (value: string): void => {
    setCutoffDraft(value);
    const utcTime = utcDateTime(value);
    if (utcTime === null) {
      setCutoffError("Enter a valid UTC date and time.");
      return;
    }
    if (Object.keys(scopeRef.current.selection.fieldFilters).length !== 0) {
      setCutoffError("Historical reports do not support these field filters.");
      return;
    }

    setCutoffError(null);
    reportScope({
      kind: "patch",
      patch: { cutoff: { kind: "utcTime", utcTime } },
    });
  };

  // 
  const returnToLiveReport = (): void => {
    setCutoffDraft("");
    setCutoffError(null);
    reportScope({ kind: "patch", patch: { cutoff: null } });
  };

  const matchingReport = confirmedResultKey === currentKey && report.data !== undefined &&
    reportQuery.hasMatchingOrigin(selection, report.data) ? report.data : undefined;
  const currentReportState = () => queryClient.getQueryState(queryKey);
  const reportCurrent = matchingReport !== undefined && reportQuery.isCurrentResult(selection, matchingReport) && !report.isError && !report.isFetching &&
    currentReportState()?.isInvalidated === false;
  const isCurrentReport = (): boolean => {
    const state = currentReportState();
    const active = UseWorkspaceUiStore.getState().acceptedContext;
    return reportCurrent && scopeRef.current.generation === scope.generation && active !== null &&
      active.actorId === context.actorId && active.sessionId === context.sessionId && active.workspaceId === context.workspaceId &&
      matchingReport !== undefined && reportQuery.isCurrentResult(selection, matchingReport) &&
      state !== undefined && state.data === matchingReport && !state.isInvalidated && state.fetchStatus === "idle";
  };
  const availableSprints =
    matchingReport !== undefined && reportCurrent
      ? matchingReport.sprintIds
      : [];

  const asOfRecordedEvent = (eventId: string): void => {
    if (!isCurrentReport() || !matchingReport?.recordedEvents.some((event) => event.eventId === eventId)) return;
    if (Object.keys(scopeRef.current.selection.fieldFilters).length !== 0) {
      setCutoffError("Historical reports do not support these field filters.");
      return;
    }
    setCutoffError(null);
    reportScope({ kind: "patch", patch: { cutoff: { kind: "recordedEvent", eventId } } });
  };

  // 
  const comparisonSprints = (values: readonly string[]): void => {
    if (!isCurrentReport()) return;
    const first = values[0];
    const second = values[1];
    if (first === undefined || second === undefined) {
      throw new Error("Two comparison selector values are required.");
    }
    if (
      (first !== "" && !availableSprints.includes(first) && first !== selection.comparisonSprintIds?.[0]) ||
      (second !== "" && !availableSprints.includes(second) && second !== selection.comparisonSprintIds?.[1])
    ) {
      throw new Error("The comparison selection is not in the current report.");
    }

    setComparison([first, second]);
    if (first === "" || second === "") {
      if (selection.comparisonSprintIds !== null) {
        reportScope({ kind: "patch", patch: { comparisonSprintIds: null } });
        setComparison([first, second]);
      }
      return;
    }

    reportScope({
      kind: "patch",
      patch: {
        dateRange: null,
        comparisonSprintIds: [first, second],
      },
    });
  };

  // 
  const metric = (value: string): void => {
    if (!isMetric(value)) throw new Error("Unsupported report metric.");
    inspectionSequence.current += 1;
    reportQuery.invalidateContributor();
    inspectionRef.current = null;
    setInspection(null);
    setDetailsTab(0);
    setSelectedMetric(value);
  };

  const throughputGrouping = (value: string): void => {
    if (!isGrouping(value)) throw new Error("Unsupported throughput grouping.");
    inspectionSequence.current += 1;
    reportQuery.invalidateContributor();
    inspectionRef.current = null;
    setInspection(null);
    setGrouping(value);
  };

  const samplesFor = (key: string, sprintId: string): readonly ReportMetricSample[] =>
    (matchingReport?.metrics[key]?.samples ?? []).filter((sample) =>
      sample.sprintId === sprintId && (key !== "throughput" || sample.grouping === grouping.toLowerCase()),
    );

  const orderedSprints = [...(matchingReport?.sprintIds ?? [])].sort((a, b) => {
    const latest = (id: string): string | null => {
      const times = metricKeys[selectedMetric].flatMap((key) => samplesFor(key, id))
        .flatMap((sample) => {
          const match = sample.utcTime?.match(/^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,6}))?(?:Z|\+00:00)$/);
          return match ? [`${match[1]}.${(match[2] ?? "").padEnd(6, "0")}Z`] : [];
        });
      return times.length === 0 ? null : times.reduce((value, time) => time > value ? time : value);
    };
    const left = latest(a);
    const right = latest(b);
    if (left === null && right !== null) return 1;
    if (right === null && left !== null) return -1;
    if (left !== null && right !== null && left !== right) return left > right ? -1 : 1;
    return a < b ? -1 : a > b ? 1 : 0;
  });
  const comparisonIds: readonly string[] = selection.comparisonSprintIds ?? [];
  const pinned = orderedSprints.filter((id) => comparisonIds.includes(id));
  const otherSprints = orderedSprints.filter((id) => !pinned.includes(id));
  const chartsPerSprint = Math.max(1, metricKeys[selectedMetric].filter((key) => matchingReport?.metrics[key] !== undefined).length);
  const pageSize = Math.max(1, Math.floor(6 / chartsPerSprint) - pinned.length);
  const pageCount = Math.max(1, Math.ceil(otherSprints.length / pageSize));
  const safePage = Math.min(page, pageCount - 1);
  const visible = new Set([...pinned, ...otherSprints.slice(safePage * pageSize, (safePage + 1) * pageSize)]);
  const visibleSprints = orderedSprints.filter((id) => visible.has(id));

  React.useEffect(() => {
    setPage((value) => Math.min(value, pageCount - 1));
    setRanges((previous) => {
      const next: Record<string, readonly [number, number]> = {};
      for (const [key, metricValue] of Object.entries(matchingReport?.metrics ?? {})) {
        for (const sprintId of matchingReport?.sprintIds ?? []) {
          const count = metricValue.samples.filter((sample) => sample.sprintId === sprintId &&
            (key !== "throughput" || sample.grouping === grouping.toLowerCase())).length;
          if (count === 0) continue;
          const id = `${key}:${sprintId}`;
          const old = previous[id] ?? [0, count - 1];
          const start = Math.max(0, Math.min(old[0], count - 1));
          next[id] = [start, Math.max(start, Math.min(old[1], count - 1))];
        }
      }
      return next;
    });
  }, [matchingReport, grouping, pageCount]);

  React.useEffect(() => {
    inspectionSequence.current += 1;
    reportQuery.invalidateContributor();
    inspectionRef.current = null;
    setInspection(null);
    setDetailsTab(0);
  }, [matchingReport, reportCurrent, reportQuery]);

  const exportDecision = reportCurrent ? matchingReport?.exportDecision ?? null : null;
  const currentRevisionBasis = reportCurrent ? matchingReport?.currentRevisionBasis ?? null : null;
  const matchingRevisionBasis = (): boolean =>
    currentRevisionBasis !== null && exportDecision !== null &&
    selectionKey(currentRevisionBasis.selection) === currentKey &&
    (({ contributor, ...decisionSelection }) => contributor == null && selectionKey(decisionSelection) === currentKey)(exportDecision.selection) &&
    JSON.stringify(Object.entries(currentRevisionBasis.revisions).sort()) === JSON.stringify(Object.entries(exportDecision.revisionBasis).sort()) &&
    (selection.projectId === null || exportDecision.access.resourceId === selection.projectId) &&
    exportDecision.access.field === null && exportDecision.access.relationship === null &&
    exportDecision.access.resourceRevision !== null &&
    currentRevisionBasis.revisions[`project:${exportDecision.access.resourceId}`] === exportDecision.access.resourceRevision;
  const exportContext = exportDecision === null ? null : {
    sessionId: context.sessionId,
    selection,
    exportDecision,
    currentRevisionBasis,
  };
  const exportMutation = DeliveryReportExportMutation(exportContext, (origin) => {
    const active = UseWorkspaceUiStore.getState().acceptedContext;
    const queryState = currentReportState();
    return active !== null && active.actorId === context.actorId && active.sessionId === context.sessionId &&
      active.workspaceId === context.workspaceId && scopeRef.current.generation === scope.generation &&
      selectionKey(scopeRef.current.selection) === selectionKey(origin) &&
      matchingReport !== undefined && reportQuery.isCurrentResult(origin, matchingReport) &&
      queryState !== undefined && queryState.data === matchingReport && !queryState.isInvalidated && queryState.fetchStatus === "idle";
  });
  const canExport = exportDecision?.access.decision === "allowed" &&
    matchingRevisionBasis() && !exportMutation.isPending;

  const updateRange = (key: string, sprintId: string, range: readonly number[]): void => {
    if (!isCurrentReport() || range.length !== 2 || !range.every(Number.isFinite)) return;
    const count = samplesFor(key, sprintId).length;
    if (count === 0) return;
    const start = Math.max(0, Math.min(Math.round(range[0]), count - 1));
    const end = Math.max(start, Math.min(Math.round(range[1]), count - 1));
    setRanges((previous) => ({ ...previous, [`${key}:${sprintId}`]: [start, end] }));
  };

  const expandDetails = (key: string, sprintId: string): void => {
    if (!isCurrentReport() || !matchingReport?.sprintIds.includes(sprintId) || !matchingReport.metrics[key]) return;
    inspectionSequence.current += 1;
    reportQuery.invalidateContributor();
    const next: Inspection = { scopeKey: currentKey, generation: scope.generation, metric: key, sprintId,
      sample: null, constraint: null, result: null, pending: false, error: false };
    inspectionRef.current = next;
    setInspection(next);
    setDetailsTab(0);
  };

  const inspectSample = (key: string, sprintId: string, sample: ReportMetricSample): void => {
    if (!isCurrentReport() ||
        matchingReport?.metrics[key]?.available !== true || !samplesFor(key, sprintId).includes(sample) || !sample.available || sample.value === null) return;
    let constraint: ContributorSelection | null = null;
    if (key === "commitment") constraint = { kind: "commitment", metric: "commitment", sprintId, value: sample.value };
    else if ((key === "burnup" || key === "burndown" || key === "progressBurndown" || key === "velocity") && sample.utcTime !== null) {
      constraint = { kind: "point", metric: key, sprintId, utcTime: sample.utcTime, value: sample.value };
    } else if (key === "throughput" && sample.startUtcTime && sample.endUtcTime) {
      constraint = { kind: "throughputBucket", metric: "throughput", sprintId, startUtcTime: sample.startUtcTime, endUtcTime: sample.endUtcTime, value: sample.value };
    } else if (key === "taskCompletion" && selection.projectId !== null && selection.cutoff === null) {
      constraint = { kind: "taskCompletion", metric: "taskCompletion", sprintId };
    }
    const serial = ++inspectionSequence.current;
    reportQuery.invalidateContributor();
    const next: Inspection = { scopeKey: currentKey, generation: scope.generation, metric: key, sprintId,
      sample, constraint, result: null, pending: constraint !== null, error: false };
    inspectionRef.current = next;
    setInspection(next);
    setDetailsTab(constraint === null ? 0 : 1);
    if (constraint === null) return;
    const originatingReport = matchingReport;
    const requestSelection = { ...selection, metric: key, inspection: constraint };
    void reportQuery.request(requestSelection).then((result) => {
      if (serial !== inspectionSequence.current || scopeRef.current.generation !== scope.generation ||
          currentReportState()?.data !== originatingReport || currentReportState()?.isInvalidated || currentReportState()?.fetchStatus !== "idle" ||
          inspectionRef.current !== next || !reportQuery.apply(requestSelection, result)) return;
      const settled = { ...next, pending: false, result };
      inspectionRef.current = settled;
      setInspection(settled);
    }, () => {
      if (serial !== inspectionSequence.current || inspectionRef.current !== next || scopeRef.current.generation !== scope.generation) return;
      const failed = { ...next, pending: false, error: true };
      inspectionRef.current = failed;
      setInspection(failed);
    });
  };

  const openContribution = (contribution: ReportContributor): void => {
    const current = inspectionRef.current;
    if (!isCurrentReport() || current === null || current.scopeKey !== currentKey || current.generation !== scope.generation ||
        current.result?.contributors?.includes(contribution) !== true) return;
    const origin = { actorId: context.actorId, sessionId: context.sessionId, workspaceId: context.workspaceId,
      objectType: contribution.objectType, objectId: contribution.id, revision: contribution.revision,
      ...(contribution.parentId === undefined ? {} : { parentId: contribution.parentId }),
      ...(contribution.context.kind === "product" ? { productId: contribution.context.productId } :
        { projectId: contribution.context.projectId, sprintId: contribution.context.sprintId }) };
    // The popup retains the inspection error or the unsent-draft warning.
    void popupRef.current?.openObject(origin).catch(() => {});
  };

  const historicalPoint = (): void => {
    const current = inspectionRef.current;
    const value = current?.sample?.utcTime;
    if (!isCurrentReport() || current === null || current.generation !== scope.generation || current.scopeKey !== currentKey ||
        current.sample === null || !samplesFor(current.metric, current.sprintId).includes(current.sample) ||
        value == null || Object.keys(selection.fieldFilters).length !== 0) return;
    const time = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)$/.test(value) ? new Date(value) : null;
    if (time === null || Number.isNaN(time.getTime())) return;
    reportScope({ kind: "patch", patch: { cutoff: { kind: "utcTime", utcTime: value } } });
  };

  const renderComparison = (): React.ReactNode => {
    if (selection.comparisonSprintIds === null) return null;
    const entries = Object.entries(matchingReport?.comparisonValues ?? {}).filter(([name, value]) =>
      comparisonKeys.has(name) && value.firstSprintId === selection.comparisonSprintIds?.[0] && value.secondSprintId === selection.comparisonSprintIds?.[1]);
    return <Box><Typography variant="h6">Comparison</Typography>
      {entries.length === 0 ? <Typography>Comparison values unavailable.</Typography> :
        <Table size="small" aria-label="Sprint comparison"><TableHead><TableRow><TableCell>Measure</TableCell><TableCell>First</TableCell><TableCell>Second</TableCell><TableCell>Difference (second − first)</TableCell></TableRow></TableHead>
          <TableBody>{entries.map(([name, value]) => <TableRow key={name}><TableCell>{name} ({value.unit})</TableCell>
            <TableCell>{value.firstValue ?? "Unavailable"}{value.firstComplete ? "" : " (partial)"}</TableCell>
            <TableCell>{value.secondValue ?? "Unavailable"}{value.secondComplete ? "" : " (partial)"}</TableCell>
            <TableCell>{value.available && value.firstValue !== null && value.secondValue !== null ? value.secondValue - value.firstValue : "Unavailable"}</TableCell></TableRow>)}</TableBody></Table>}
      <Typography variant="body2">Workload is unavailable.</Typography></Box>;
  };

  const renderMetric = (): React.ReactNode => {
    if (selectedMetric === "Task completion" && selection.cutoff !== null) {
      return <Alert severity="info">Current Task completion is unavailable for an As of report.</Alert>;
    }
    if (selectedMetric === "Task completion" && (selection.projectId === null || matchingReport?.sprintIds.length === 0)) {
      return <Alert severity="info">Current Task completion requires a Project and a reported Sprint.</Alert>;
    }
    if (matchingReport === undefined || !metricKeys[selectedMetric].some((key) => matchingReport.metrics[key])) {
      return <Alert severity="info">The selected metric is unavailable in the current report response.</Alert>;
    }
    return <Stack spacing={2}>
      <Stack direction="row" alignItems="center" spacing={1}>
        <Typography>{orderedSprints.length} reported Sprints</Typography>
        <Button disabled={!reportCurrent || safePage === 0} onClick={() => { if (isCurrentReport()) setPage((value) => Math.max(0, value - 1)); }}>Newer Sprints</Button>
        <Button disabled={!reportCurrent || safePage >= pageCount - 1} onClick={() => { if (isCurrentReport()) setPage((value) => Math.min(pageCount - 1, value + 1)); }}>Older Sprints</Button>
        <Typography>Page {safePage + 1} of {pageCount}</Typography>
      </Stack>
      <Box sx={{ display: "grid", gridTemplateColumns: { xs: "1fr", md: "repeat(2, minmax(0, 1fr))" }, gap: 2 }}>
        {visibleSprints.map((sprintId) => <Box key={sprintId} sx={{ border: 1, borderColor: "divider",
          borderRadius: "8px", bgcolor: "background.paper", p: 2, minWidth: 0 }}>
          <Typography variant="h6">Sprint {sprintId}</Typography>
          {metricKeys[selectedMetric].map((key) => {
            const metricValue = matchingReport.metrics[key];
            if (metricValue === undefined) return <Typography key={key}>{key}: Unavailable</Typography>;
            const samples = samplesFor(key, sprintId);
            const savedRange = ranges[`${key}:${sprintId}`] ?? [0, Math.max(0, samples.length - 1)];
            const start = Math.max(0, Math.min(savedRange[0], samples.length - 1));
            const range = [start, Math.max(start, Math.min(savedRange[1], samples.length - 1))];
            const data = samples.map((sample, index) => ({ ...sample, index, chartValue: metricValue.available && sample.available ? sample.value : null }));
            const bar = key === "commitment" || key === "throughput";
            const clickIndex = (index: number) => { const sample = samples[index]; if (sample !== undefined) inspectSample(key, sprintId, sample); };
            const chartContent = <><CartesianGrid stroke={workspaceColors.border} strokeDasharray="3 3" /><XAxis dataKey="utcTime" /><YAxis /><Tooltip />
              {bar ? <Bar dataKey="chartValue" fill={workspaceColors.brand} onClick={(_data, index) => clickIndex(index)} /> :
                <Line type="linear" dataKey="chartValue" stroke={workspaceColors.brand} connectNulls={false} dot={(props: { cx?: number; cy?: number; payload?: { index?: number } }) => {
                  const index = props.payload?.index;
                  return props.cx === undefined || props.cy === undefined || index === undefined ? <g /> :
                    <circle cx={props.cx} cy={props.cy} r={4} fill={workspaceColors.brand} onClick={() => clickIndex(index)} />;
                }} />}
              {samples.length > 0 && <Brush dataKey="utcTime" startIndex={range[0]} endIndex={range[1]} onChange={(value) => {
                if (value.startIndex !== undefined && value.endIndex !== undefined) updateRange(key, sprintId, [value.startIndex, value.endIndex]);
              }} />}</>;
            return <Box key={key} sx={{ mt: 2 }}>
              <Typography>{key} ({metricValue.unit}) {metricValue.available ? "" : "— unavailable"}{metricValue.complete ? "" : " — partial evidence"}</Typography>
              {samples.length === 0 ? <Typography variant="body2">No recorded samples available.</Typography> :
                <ResponsiveContainer width="100%" height={220}>{bar ? <BarChart data={data}>{chartContent}</BarChart> : <LineChart data={data}>{chartContent}</LineChart>}</ResponsiveContainer>}
              <Slider getAriaLabel={(index) => `${index === 0 ? "Start" : "End"} of ${key} range for Sprint ${sprintId}`} value={[range[0], range[1]]}
                min={0} max={Math.max(1, samples.length - 1)} step={1} disabled={samples.length === 0 || !reportCurrent}
                onChange={(_event, value) => { if (Array.isArray(value)) updateRange(key, sprintId, value); }} />
              <Button disabled={!reportCurrent} onClick={() => expandDetails(key, sprintId)}>Expand details</Button>
              {key === "taskCompletion" && <Box>
                <Typography variant="body2">Current Task completion; older Sprints are not historical snapshots.</Typography>
                {samples.map((sample, index) => <Typography key={index} variant="body2">
                  {metricValue.available && sample.available && sample.value !== null ? `${sample.value} ${metricValue.unit}` : "Unavailable"};
                  done {sample.doneCount ?? "unavailable"} / total {sample.totalCount ?? "unavailable"}; {sample.complete ? "complete" : "partial"}
                  {sample.utcTime ? `; recorded ${sample.utcTime}` : ""}
                </Typography>)}
              </Box>}
            </Box>;
          })}
        </Box>)}
      </Box>
    </Stack>;
  };

  const renderInspection = (): React.ReactNode => {
    if (!reportCurrent || inspection === null || inspection.scopeKey !== currentKey || inspection.generation !== scope.generation || matchingReport === undefined) return null;
    const samples = samplesFor(inspection.metric, inspection.sprintId);
    const metricValue = matchingReport.metrics[inspection.metric];
    if (metricValue === undefined) return null;
    const result = inspection.result;
    const label = inspection.metric === "burndown" ? "Incomplete Tasks" : inspection.metric === "progressBurndown" ? "In-scope Tasks" :
      inspection.metric === "burnup" || inspection.metric === "velocity" || inspection.metric === "throughput" ? "Qualifying completed work" : "Contributing work";
    return <Box component="section" aria-label="Report details">
      <Typography variant="h6">{inspection.metric} — Sprint {inspection.sprintId}</Typography>
      <Tabs value={detailsTab} onChange={(_event, value: number) => { if (value === 0 || value === 1) setDetailsTab(value); }} aria-label="Report detail tabs">
        <Tab label="Recorded values" /><Tab label={label} />
      </Tabs>
      {detailsTab === 0 ? <Table size="small" aria-label="Recorded values"><TableHead><TableRow><TableCell>Recorded time</TableCell><TableCell>Value ({metricValue.unit})</TableCell><TableCell>Evidence</TableCell><TableCell>Inspect</TableCell></TableRow></TableHead>
        <TableBody>{samples.map((sample, index) => <TableRow key={index}><TableCell>{sample.utcTime ?? "Unavailable"}</TableCell>
          <TableCell>{metricValue.available && sample.available && sample.value !== null ? sample.value : "Unavailable"}</TableCell>
          <TableCell>{sample.complete ? "Complete" : "Partial"}{sample.doneCount != null || sample.totalCount != null ? `; done ${sample.doneCount ?? "unavailable"} / total ${sample.totalCount ?? "unavailable"}` : ""}</TableCell>
          <TableCell><Button disabled={!reportCurrent || !metricValue.available || !sample.available || sample.value === null} onClick={() => inspectSample(inspection.metric, inspection.sprintId, sample)}>Inspect value</Button></TableCell></TableRow>)}</TableBody></Table> :
        <Stack spacing={1}>
          {inspection.pending && <Typography>Loading contributing work.</Typography>}
          {inspection.error && <Alert severity="warning">Contributing work could not be verified.</Alert>}
          {!inspection.pending && !inspection.error && (result === null || result.contributorAvailable !== true) && <Typography>Contributing work is unavailable. Select a recorded value to inspect it.</Typography>}
          {result?.contributorAvailable === true && <>
            <Typography>{result.contributorComplete ? "Complete evidence" : "Partial evidence"}{result.contributorEvidenceTime ? `; recorded ${result.contributorEvidenceTime}` : ""}</Typography>
            {result.contributors === null ? <Typography>Contributors unavailable.</Typography> : result.contributors.length === 0 ? <Typography>No disclosed contributors.</Typography> :
              result.contributors.map((item) => <Box key={`${item.objectType}:${item.id}`}>
                <Button disabled={!reportCurrent} onClick={() => openContribution(item)}>{item.label ?? item.id}</Button>
                <Typography component="span" variant="body2"> {item.points != null ? `${item.points} points` : ""}{item.percentage != null ? ` ${item.percentage}%` : ""}{item.evidenceTime ? `; ${item.evidenceTime}` : ""}{item.complete ? "" : "; partial"}</Typography>
              </Box>)}
          </>}
        </Stack>}
      {inspection.sample?.utcTime && <Button disabled={!reportCurrent || Object.keys(selection.fieldFilters).length !== 0} onClick={historicalPoint}>View selected historical time</Button>}
    </Box>;
  };

  const selectedContextSprint = contextSprint(context);
  const recordedEventId = selection.cutoff?.kind === "recordedEvent" ? selection.cutoff.eventId : "";
  const firstComparison = availableSprints.includes(comparison[0]) || comparison[0] === selection.comparisonSprintIds?.[0]
    ? comparison[0]
    : "";
  const secondComparison = availableSprints.includes(comparison[1]) || comparison[1] === selection.comparisonSprintIds?.[1]
    ? comparison[1]
    : "";

  return (
    <Box component="section" aria-labelledby="pulse-title" sx={{ p: 2, minWidth: 0 }}>
      <Stack spacing={2}>
        <Typography id="pulse-title" variant="h5" component="h1">
          Pulse
        </Typography>

        <Box sx={workspaceToolbarSx}>
          <TextField
            label="Start date (UTC)"
            type="date"
            value={dateDraft.start}
            onChange={(event) =>
              reportScope({
                kind: "date",
                field: "start",
                value: event.target.value,
              })
            }
            error={dateError !== null}
            InputLabelProps={{ shrink: true }}
          />
          <TextField
            label="End date (UTC)"
            type="date"
            value={dateDraft.end}
            onChange={(event) =>
              reportScope({
                kind: "date",
                field: "end",
                value: event.target.value,
              })
            }
            error={dateError !== null}
            InputLabelProps={{ shrink: true }}
          />
          <Button
            onClick={selectedSprint}
            disabled={selectedContextSprint === null}
          >
            Selected Sprint
          </Button>
          <Button onClick={allTime}>All time</Button>
        </Box>
        {dateError !== null && <Alert severity="error">{dateError}</Alert>}

        <Stack direction={{ xs: "column", sm: "row" }} spacing={2}>
          <TextField
            label="As of UTC time"
            type="datetime-local"
            value={cutoffDraft}
            onChange={(event) => asOfUtcTime(event.target.value)}
            error={cutoffError !== null}
            helperText={cutoffError}
            InputLabelProps={{ shrink: true }}
          />
          <Button
            onClick={returnToLiveReport}
            disabled={selection.cutoff === null}
          >
            Return to live report
          </Button>
          <FormControl sx={{ minWidth: 220 }}>
            <InputLabel id="pulse-recorded-event-label">Recorded event</InputLabel>
            <Select labelId="pulse-recorded-event-label" label="Recorded event"
              value={matchingReport?.recordedEvents.some((event) => event.eventId === recordedEventId) ? recordedEventId : ""}
              disabled={!reportCurrent || (matchingReport?.recordedEvents.length ?? 0) === 0 || Object.keys(selection.fieldFilters).length !== 0}
              onChange={(event) => asOfRecordedEvent(event.target.value)}>
              <MenuItem value="" disabled>Select an event</MenuItem>
              {(matchingReport?.recordedEvents ?? []).map((event) => <MenuItem key={event.eventId} value={event.eventId}>{event.recordedAtUtc} — {event.eventId}</MenuItem>)}
            </Select>
          </FormControl>
        </Stack>

        {selection.cutoff !== null && (
          <Typography variant="body2">
            As of:{" "}
            {selection.cutoff.kind === "utcTime"
              ? selection.cutoff.utcTime
              : selection.cutoff.eventId}
          </Typography>
        )}

        <Stack direction={{ xs: "column", sm: "row" }} spacing={2}>
          <FormControl fullWidth>
            <InputLabel id="pulse-comparison-first-label">
              First comparison Sprint
            </InputLabel>
            <Select
              labelId="pulse-comparison-first-label"
              label="First comparison Sprint"
              value={firstComparison}
              disabled={availableSprints.length === 0}
              onChange={(event) =>
                comparisonSprints([event.target.value, secondComparison])
              }
            >
              <MenuItem value="">None</MenuItem>
              {firstComparison !== "" && !availableSprints.includes(firstComparison) && (
                <MenuItem value={firstComparison} disabled>{firstComparison} (unavailable)</MenuItem>
              )}
              {availableSprints.map((id) => (
                <MenuItem key={id} value={id}>
                  {id}
                </MenuItem>
              ))}
            </Select>
          </FormControl>
          <FormControl fullWidth>
            <InputLabel id="pulse-comparison-second-label">
              Second comparison Sprint
            </InputLabel>
            <Select
              labelId="pulse-comparison-second-label"
              label="Second comparison Sprint"
              value={secondComparison}
              disabled={availableSprints.length === 0}
              onChange={(event) =>
                comparisonSprints([firstComparison, event.target.value])
              }
            >
              <MenuItem value="">None</MenuItem>
              {secondComparison !== "" && !availableSprints.includes(secondComparison) && (
                <MenuItem value={secondComparison} disabled>{secondComparison} (unavailable)</MenuItem>
              )}
              {availableSprints.map((id) => (
                <MenuItem key={id} value={id}>
                  {id}
                </MenuItem>
              ))}
            </Select>
          </FormControl>
        </Stack>

        <Stack direction={{ xs: "column", sm: "row" }} spacing={2}>
          <FormControl fullWidth>
            <InputLabel id="pulse-metric-label">Metric</InputLabel>
            <Select
              labelId="pulse-metric-label"
              label="Metric"
              value={selectedMetric}
              onChange={(event) => metric(event.target.value)}
            >
              {metrics.map((item) => (
                <MenuItem key={item} value={item}>
                  {item}
                </MenuItem>
              ))}
            </Select>
          </FormControl>
          {selectedMetric === "Throughput" && (
            <FormControl fullWidth>
              <InputLabel id="pulse-throughput-grouping-label">
                Throughput grouping
              </InputLabel>
              <Select
                labelId="pulse-throughput-grouping-label"
                label="Throughput grouping"
                value={grouping}
                onChange={(event) => throughputGrouping(event.target.value)}
              >
                <MenuItem value="Daily">Daily</MenuItem>
                <MenuItem value="Weekly">Weekly</MenuItem>
                <MenuItem value="Sprint">Sprint</MenuItem>
              </Select>
            </FormControl>
          )}
        </Stack>

        <Stack direction="row" spacing={2} alignItems="center">
          <Button variant="contained" disabled={!canExport} onClick={() => exportMutation.submit(selection)}>
            Export
          </Button>
          <Typography variant="body2">
            {exportMutation.feedback.phase === "pending" ? "Preparing export." :
             exportMutation.feedback.phase === "presenting" ? "Preparing download." :
             exportMutation.feedback.phase === "confirmed" ? "Download ready." :
             exportMutation.feedback.phase === "denied" ? "Export denied." :
             exportMutation.feedback.phase === "unavailable" ? "Export authorization unavailable." :
             exportMutation.feedback.phase === "http-error" ? ([401, 403].includes(exportMutation.feedback.response.status) ? "Export denied." : exportMutation.feedback.response.status === 503 ? "Export unavailable." : "Export failed.") :
             exportMutation.feedback.phase === "error" ? "Export could not be confirmed." :
             !canExport ? "Export authorization or its current revision is unavailable for this selection." : ""}
          </Typography>
        </Stack>

        {(report.isPending || report.isFetching) && (
          <Alert severity="info">
            {matchingReport === undefined
              ? "Loading report."
              : "Refreshing report; previously loaded data may be stale."}
          </Alert>
        )}
        {report.isError && (
          <Alert
            severity="error"
            action={
              <Button
                color="inherit"
                size="small"
                onClick={() => {
                  void queryClient.fetchQuery({
                    queryKey,
                    queryFn: () => reportQuery.request(selection),
                    staleTime: 0,
                    retry: false,
                    structuralSharing: false,
                  }).catch(() => undefined);
                }}
              >
                Retry
              </Button>
            }
          >
            Unable to refresh the current report. Any displayed data may be stale.
          </Alert>
        )}
        {matchingReport !== undefined && (
          <Box component="section" aria-label="Report results">
            <Typography variant="subtitle1">Reported Sprint IDs</Typography>
            {matchingReport.sprintIds.length === 0 ? (
              <Typography variant="body2">No Sprints were reported.</Typography>
            ) : (
              <Box component="ul">
                {matchingReport.sprintIds.map((id) => (
                  <li key={id}>{id}</li>
                ))}
              </Box>
            )}
            <Stack spacing={1}>
              {renderMetric()}
              {renderComparison()}
              {renderInspection()}
            </Stack>
          </Box>
        )}
      </Stack>
      <SharedObjectPopup ref={popupRef} onClose={() => {}} />
    </Box>
  );
}

export function PulseView() {
  const context = React.useSyncExternalStore(
    React.useCallback(
      (notify: () => void) => UseWorkspaceUiStore.subscribe(notify),
      [],
    ),
    () => UseWorkspaceUiStore.getState().acceptedContext,
    () => UseWorkspaceUiStore.getState().acceptedContext,
  );

  if (context === null) {
    return <Alert severity="info">A confirmed workspace context is required.</Alert>;
  }

  return <PulseForContext key={JSON.stringify(context)} context={context} />;
}

/*  */
