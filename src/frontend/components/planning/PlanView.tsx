import * as React from "react";
import { workspaceToolbarSx } from "../viewStyling";
import { proposalGuardStatus, useProposalLedger, useProposalMutation } from "../../coordinators/SessionBootstrapCoordinator";
import dayjs from "dayjs";
import { DndContext, DragOverlay, KeyboardSensor, PointerSensor, pointerWithin, rectIntersection, useDraggable, useDroppable, useSensor, useSensors } from "@dnd-kit/core";
import type { CollisionDetection, DragEndEvent, DragOverEvent, DragStartEvent } from "@dnd-kit/core";
import { useInfiniteQuery, useQuery, useQueryClient, type InfiniteData } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import {
  Alert,
  Box,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControl,
  InputLabel,
  Menu,
  MenuItem,
  Select,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import type { SelectChangeEvent } from "@mui/material/Select";

import { CapacityInterface } from "../../api/CapacityInterface";
import { AdministrationDiscoveryInterface } from "../../api/AdministrationDiscoveryInterface";
import { DeliveryScopeInterface } from "../../api/DeliveryScopeInterface";
import { PlanProposalInterface } from "../../api/PlanProposalInterface";
import { SprintLifecycleInterface, parseSprintCommandReceipt, type PlanningCalendarPage, type SprintPlanningDetailsTransportResponse, type SprintPlanningHistoryTransportResponse, type SprintReadDispatch } from "../../api/SprintLifecycleInterface";
import { WorkspaceContextInterface } from "../../api/WorkspaceContextInterface";
import type { ClientResult } from "../../api/ApiResponseOutcomeInterpreter";
import type {
  BrowserJsonValue,
  SprintLifecycleBrowserCategory,
} from "../../models/browserCategories";
import type {
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  CanonicalWorkItemBrowserProjection,
  CurrentStoryProposalBrowserProjection,
  DerivedTaskPointTotalBrowserValue,
  SprintPlanningSummaryBrowserProjection,
  ScopedControlAccessBrowserProjection,
} from "../../models/browserProjections";
import { UseWorkspaceUiStore } from "../../state/useWorkspaceUiStore";
import { confirmedProtectedRead, ProtectedReadQuery } from "../../queries/ProtectedReadQuery";
import { planningQueryKeys } from "../../queries/QueryClient";
import { sessionCoordinatorBindingStore } from "../../contracts/dependencyInjection";
import { SprintChangeMutation, type SprintCommandTarget } from "../../mutations/SprintChangeMutation";
import { digestRecoverableEnvelope } from "../../api/SharedApiClient";
import { SharedObjectPopup } from "../work/SharedObjectPopup";
import type { ProposalExpectedRevision, SprintCapacityEnvelope, SprintCreateEnvelope, SprintEditEnvelope, SprintTransitionEnvelope } from "../../api/recoverableCommandContracts";
import type { ProposalDraft } from "../../mutations/ProposalMutation";
import type { RecoverableCommandBrowserValue } from "../../state/operationCoordination";
import type { SprintCommandTransportReceipt } from "../../api/operationSchemas";

type Context = AcceptedWorkspaceDeliveryContextBrowserProjection;
type Scale = "Quarter" | "Year";
type EditableSprint = Pick<SprintPlanningSummaryBrowserProjection,
  "actorId" | "workspaceId" | "projectId" | "sprintId" | "teamId" | "name" | "startDate" | "endDate" | "state" | "revision">;

function editableSprint(summary: SprintPlanningDetailsTransportResponse["summary"]): EditableSprint | null {
  return summary.teamId !== undefined && summary.name !== undefined && summary.startDate !== undefined &&
    summary.endDate !== undefined && summary.state !== undefined && summary.revision !== undefined
    ? summary as EditableSprint : null;
}

type PlanReadScope = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  projectId: string | null;
  initiativeId?: string;
  epicId?: string;
  search: string;
  startDate: string;
  endDate: string;
  collection?: string;
  continuation?: string;
}>;

type SprintScope = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  projectId: string;
  sprintId: string;
}>;

type PlanningWorkEntry = Readonly<{
  item: CanonicalWorkItemBrowserProjection;
  rank?: BrowserJsonValue;
  proposal?: (CurrentStoryProposalBrowserProjection & Readonly<{ eligible: boolean | null }>) | null;
  proposalSources?: readonly Readonly<{ projectId: string; control: ScopedControlAccessBrowserProjection; projectControl: ScopedControlAccessBrowserProjection }>[];
}>;

type AvailableWorkPage = Readonly<{
  entries: readonly PlanningWorkEntry[];
  complete: boolean;
  continuation: string | null;
}>;

type CalendarSprint = PlanningCalendarPage["projects"][number]["sprints"][number];

type PlanningDetails = SprintPlanningDetailsTransportResponse;

type ScheduledCapacity = Readonly<{
  projectScheduledHours: number | null;
  unresolvedInputs: readonly string[];
}>;

type FrozenBaselineProjection = SprintPlanningHistoryTransportResponse;

type Selection = Readonly<{
  scope: SprintScope;
  sprint: CalendarSprint;
  requestId: string;
}>;

type ResolutionStatus = "pending" | "confirmed" | "denied" | "unavailable" | "failed";
type CreateValues = { projectId: string; name: string; goal: string; startDate: string; endDate: string };
type EditValues = Omit<CreateValues, "projectId">;

const DAY_WIDTH = 28;
const PROJECT_WIDTH = 160;
const SPRINT_TRACK_SPACING = 48;
const SPRINT_TRACK_TOP = 8;

const sprintColors: Record<SprintLifecycleBrowserCategory, string> = {
  draft: "#757575",
  planned: "#1565c0",
  active: "#b26a00",
  completed: "#2e7d32",
  cancelled: "#7b1fa2",
};

const lifecycleLabels = {
  planned: "Mark Planned",
  active: "Start Sprint",
  completed: "Complete Sprint",
  cancelled: "Cancel Sprint",
} as const;

function intervalFor(focus: string, scale: Scale) {
  const date = dayjs(focus);
  const start =
    scale === "Quarter"
      ? date.startOf("month").month(Math.floor(date.month() / 3) * 3)
      : date.startOf("year");
  const months = scale === "Quarter" ? 3 : 12;
  return {
    startDate: start.format("YYYY-MM-DD"),
    endDate: start.add(months, "month").subtract(1, "day").format("YYYY-MM-DD"),
  };
}

function sameIdentity(context: Context | null, scope: SprintScope): boolean {
  return (
    context !== null &&
    context.actorId === scope.actorId &&
    context.sessionId === scope.sessionId &&
    context.workspaceId === scope.workspaceId
  );
}

function failureKind(error: unknown): "denied" | "unavailable" | "failed" {
  if (typeof error === "object" && error !== null) {
    if ("status" in error) {
      if (error.status === 401 || error.status === 403) return "denied";
      if (error.status === 503) return "unavailable";
    }
    if (
      "kind" in error &&
      error.kind === "http" &&
      "response" in error &&
      error.response instanceof Response
    ) {
      if (error.response.status === 401 || error.response.status === 403) {
        return "denied";
      }
      if (error.response.status === 503) return "unavailable";
    }
  }
  return "failed";
}

function confirmedCalendar<T>(result: ClientResult<T>): T {
  if (result.kind === "confirmed") return result.value;
  if (result.kind === "http-error") {
    throw Object.assign(new Error(`Planning calendar returned HTTP ${result.status}`), { status: result.status });
  }
  if (result.kind === "transport-error") throw new Error("Planning calendar request failed", { cause: result.error });
  throw new Error("Planning calendar response was invalid", { cause: result.error });
}

function compareSprints(left: CalendarSprint, right: CalendarSprint): number {
  if (left.startDate !== right.startDate) {
    return left.startDate < right.startDate ? -1 : 1;
  }
  if (left.endDate !== right.endDate) {
    return left.endDate < right.endDate ? -1 : 1;
  }
  return left.id === right.id ? 0 : left.id < right.id ? -1 : 1;
}

function mergeCalendarPages(pages: readonly PlanningCalendarPage[]): PlanningCalendarPage["projects"] {
  const lanes = new Map<string, { project: PlanningCalendarPage["projects"][number]; sprints: Map<string, CalendarSprint> }>();
  for (const page of pages) {
    for (const project of page.projects) {
      let lane = lanes.get(project.id);
      if (lane === undefined) {
        lane = { project, sprints: new Map() };
        lanes.set(project.id, lane);
      }
      for (const sprint of project.sprints) {
        const previous = lane.sprints.get(sprint.id);
        if (previous === undefined || sprint.revision > previous.revision) lane.sprints.set(sprint.id, sprint);
      }
    }
  }
  return Array.from(lanes.values(), ({ project, sprints }) => ({ ...project, sprints: [...sprints.values()] }));
}

// 
function calculateCapacityRatio(
  total: DerivedTaskPointTotalBrowserValue,
  capacity: SprintPlanningSummaryBrowserProjection["pointCapacity"],
): { percentage: number | null; tone: string; complete: boolean } {
  if (total.points === null || capacity === null || capacity === 0) {
    return { percentage: null, tone: "unavailable", complete: total.complete };
  }
  const percentage = (100 * total.points) / capacity;
  return {
    percentage,
    tone: percentage <= 90 ? "green" : percentage <= 100 ? "yellow" : "red",
    complete: total.complete,
  };
}

function ReadFeedback({
  subject,
  fetching,
  error,
  hasData,
  retry,
}: {
  subject: string;
  fetching: boolean;
  error: unknown;
  hasData: boolean;
  retry(): void;
}) {
  if (error !== null) {
    const kind = failureKind(error);
    const message =
      kind === "denied"
        ? `Access to ${subject} was denied.`
        : kind === "unavailable"
          ? `${subject} is unavailable.`
          : `Unable to load ${subject}.`;
    return (
      <Alert
        severity={kind === "denied" ? "error" : "warning"}
        action={
          <Button color="inherit" size="small" onClick={retry} disabled={fetching}>
            Retry
          </Button>
        }
      >
        {message}
        {hasData && kind !== "denied" && " Previously loaded data may be stale."}
      </Alert>
    );
  }
  return fetching ? <Typography variant="body2">Loading {subject}…</Typography> : null;
}

function CapacitySummary({ summary }: { summary: SprintPlanningDetailsTransportResponse["summary"] }) {
  const total = summary.admittedTaskPoints;
  const ratio = total !== undefined && summary.pointCapacity !== undefined
    ? calculateCapacityRatio(total, summary.pointCapacity) : null;
  const color =
    ratio?.tone === "green"
      ? "success.main"
      : ratio?.tone === "yellow"
        ? "warning.main"
        : ratio?.tone === "red"
          ? "error.main"
          : "text.secondary";

  return (
    <Stack spacing={0.5}>
      <Typography>
        Admitted Task points: {total?.points ?? "Unavailable"}
        {total !== undefined && <> {" · "}Unestimated Tasks: {total.points === null && !total.complete && total.unestimatedTaskCount === 0
          ? "Unavailable" : total.unestimatedTaskCount}
          {" · "}{total.complete ? "Complete" : "Incomplete"}</>}
      </Typography>
      <Typography>
        Confirmed point capacity:{" "}
        {summary.pointCapacity ?? "Unavailable"}
      </Typography>
      <Typography sx={{ color }}>
        Advisory capacity:{" "}
        {ratio?.percentage == null
          ? "Unavailable"
          : `${ratio.percentage.toFixed(1)}% (${ratio.tone})`}
        {ratio !== null && !ratio.complete && " · Incomplete estimate coverage"}
      </Typography>
      <Typography>
        Provisional proposal points:{" "}
        {summary.provisionalPoints ?? "Unavailable"}
        {summary.unestimatedStoryCount !== undefined && <> {" · "}Unestimated Stories: {summary.unestimatedStoryCount}</>}
        {summary.provisionalTotalComplete !== undefined && <> {" · "}{summary.provisionalTotalComplete ? "Complete" : "Incomplete"}</>}
      </Typography>
    </Stack>
  );
}

type ProposalTarget = Readonly<{ kind: "sprint"; projectId: string; sprintId: string }> | Readonly<{ kind: "backlog" }>;
const planningCollision: CollisionDetection = args => args.pointerCoordinates === null
  ? rectIntersection(args) : pointerWithin(args);

function PlanningStoryCard({ entry, enabled, children }: { entry: PlanningWorkEntry; enabled: boolean; children: React.ReactNode }) {
  const drag = useDraggable({ id: `plan-story:${entry.item.id}`, disabled: !enabled, data: { storyId: entry.item.id } });
  return <Box ref={drag.setNodeRef} sx={{ border: 1, borderColor: "divider", p: 1, opacity: drag.isDragging ? 0.5 : 1 }}>
    {children}
    <Button ref={drag.setActivatorNodeRef} {...drag.attributes} {...drag.listeners} disabled={!enabled} size="small"
      aria-label={`Drag ${entry.item.title ?? entry.item.id}`} sx={{ touchAction: "none" }}>Drag</Button>
  </Box>;
}

function PlanningSprintDrop({ sprint, left, width, top, feedback, children }: {
  sprint: CalendarSprint; left: number; width: number; top: number; feedback: "valid" | "invalid" | null; children: React.ReactNode;
}) {
  const drop = useDroppable({ id: `plan-sprint:${JSON.stringify([sprint.projectId, sprint.id])}`,
    data: { kind: "sprint", projectId: sprint.projectId, sprintId: sprint.id } });
  return <Box ref={drop.setNodeRef} sx={{ position: "absolute", left, width, minWidth: 0, top, height: 40,
    outline: feedback === null ? undefined : `3px solid ${feedback === "valid" ? "#2e7d32" : "#c62828"}` }}>{children}</Box>;
}

function PlanningBacklogDrop({ feedback }: { feedback: "valid" | "invalid" | null }) {
  const drop = useDroppable({ id: "plan-proposed-backlog", data: { kind: "backlog" } });
  return <Box ref={drop.setNodeRef} sx={{ border: 1, p: 1, borderColor: feedback === "valid" ? "success.main" :
    feedback === "invalid" ? "error.main" : "divider" }}><Typography variant="caption">Proposed Backlog</Typography></Box>;
}

function PlanWorkspace({ context }: { context: Context }) {
  const proposalLedger = useProposalLedger();
  const proposalMutation = useProposalMutation();
  const lifecycle = React.useMemo(() => new SprintLifecycleInterface(), []);
  const planning = React.useMemo(() => new PlanProposalInterface(), []);
  const capacity = React.useMemo(() => new CapacityInterface(), []);
  const delivery = React.useMemo(() => new DeliveryScopeInterface(), []);
  const workspaceApi = React.useMemo(() => new WorkspaceContextInterface(), []);
  const administration = React.useMemo(() => new AdministrationDiscoveryInterface(), []);
  const queryClient = useQueryClient();
  const sprintMutation = React.useMemo(() => new SprintChangeMutation({ context, lifecycle, queryClient }), [lifecycle, queryClient]);
  sprintMutation.setContext(context);
  const [sprintMutationVersion, updateSprintMutation] = React.useReducer((value: number) => value + 1, 0);
  React.useEffect(() => sprintMutation.subscribe(updateSprintMutation), [sprintMutation]);
  const [createOpen, setCreateOpen] = React.useState(false);
  const createPreparing = React.useRef(false);
  const [preparingCreation, setPreparingCreation] = React.useState(false);
  const [sprintFeedback, setSprintFeedback] = React.useState<string | null>(null);
  const [sprintConflict, setSprintConflict] = React.useState(false);
  const [creationConflict, setCreationConflict] = React.useState(false);
  const [lifecycleConfirmation, setLifecycleConfirmation] = React.useState<{ projectId: string; sprintId: string; state: string } | null>(null);
  const [recoveringSprint, setRecoveringSprint] = React.useState<string | null>(null);
  const recoveryPending = React.useRef(false);
  const createForm = useForm<CreateValues>({ defaultValues: { projectId: "", name: "", goal: "", startDate: "", endDate: "" } });
  const editForm = useForm<EditValues>({ defaultValues: { name: "", goal: "", startDate: "", endDate: "" } });
  const [editOrigin, setEditOrigin] = React.useState<{ summary: EditableSprint; goal: string } | null>(null);
  const [capacityDraft, setCapacityDraft] = React.useState<{ target: SprintCommandTarget; value: string; generation: number } | null>(null);
  const [capacityOpen, setCapacityOpen] = React.useState(false);
  const [capacityConflict, setCapacityConflict] = React.useState(false);
  const capacityDraftRef = React.useRef(capacityDraft);
  capacityDraftRef.current = capacityDraft;
  const capacityOrigins = React.useRef(new Map<string, { target: SprintCommandTarget; value: string; generation: number }>());
  const [transitionOrigin, setTransitionOrigin] = React.useState<{ summary: SprintCommandTarget; targetState: "planned" | "active" | "completed" | "cancelled" } | null>(null);
  const sprintPreparing = React.useRef(false);
  const [preparingSprint, setPreparingSprint] = React.useState(false);
  const [datePreview, setDatePreview] = React.useState<{ summary: EditableSprint; field: "startDate" | "endDate"; value: string; pointerId: number; startX: number } | null>(null);
  const datePreviewRef = React.useRef(datePreview);
  datePreviewRef.current = datePreview;
  const createProjectId = createForm.watch("projectId");
  const selectionGeneration = React.useRef(0);
  const creationOrigins = React.useRef(new Map<string, { generation: number; projectId: string; name: string; teamId: string; draft: CreateValues }>());
  const handledCreations = React.useRef(new Set<string>());
  const protectedRead = React.useMemo(() => new ProtectedReadQuery(queryClient), [queryClient]);
  const explicitReads = React.useRef(new Set<string>());
  const dispatchContext = JSON.stringify(["plan", context.actorId, context.sessionId, context.workspaceId]);

  function sprintDispatch(queryKey: readonly unknown[], continuation: string | null = null, signal?: AbortSignal): SprintReadDispatch {
    const key = JSON.stringify(queryKey);
    return explicitReads.current.has(key)
      ? { kind: "explicit", signal }
      : { kind: "automatic", contextId: dispatchContext, requestIdentity: JSON.stringify([queryKey, continuation]), signal };
  }

  async function explicitRead(queryKey: readonly unknown[], read: () => Promise<unknown>): Promise<void> {
    const key = JSON.stringify(queryKey);
    explicitReads.current.add(key);
    try { await read(); } finally { explicitReads.current.delete(key); }
  }

  async function readProtected<T>(queryKey: readonly unknown[], read: () => Promise<T>, signal?: AbortSignal): Promise<T> {
    const origin = { actorId: context.actorId, sessionId: context.sessionId, workspaceId: context.workspaceId, queryKey };
    let value: T;
    try {
      value = await read();
    } catch (error) {
      if (signal?.aborted) throw error;
      if (protectedRead.subscribe(origin, null, error) === "read-access-lost") {
        throw Object.assign(new Error("Plan read access was lost"), { status: 403 });
      }
      throw error;
    }
    if (signal?.aborted) throw new Error("Plan read was superseded");
    const controls = typeof value === "object" && value !== null && "controls" in value && Array.isArray(value.controls)
      ? value.controls as ScopedControlAccessBrowserProjection[] : [];
    const settlement = protectedRead.subscribe(origin, confirmedProtectedRead(origin, controls));
    if (settlement === "read-access-lost") throw Object.assign(new Error("Plan read access was lost"), { status: 403 });
    if (settlement !== "accepted") throw new Error("The Plan read is no longer available");
    return value;
  }

  const [scale, setScale] = React.useState<Scale>("Quarter");
  const [focus, setFocus] = React.useState(() => dayjs().format("YYYY-MM-DD"));
  const [recenter, setRecenter] = React.useState(0);
  const [initiativeId, setInitiativeId] = React.useState<string | null>(null);
  const [initiativeLabel, setInitiativeLabel] = React.useState("");
  const [epicId, setEpicId] = React.useState<string | null>(null);
  const [search, setSearch] = React.useState("");
  const [projectId, setProjectId] = React.useState<string | null>(null);
  const [projectFeedback, setProjectFeedback] = React.useState<string | null>(null);
  const [projectPending, setProjectPending] = React.useState(false);
  const initializedProject = React.useRef(false);
  const [selection, setSelection] = React.useState<Selection | null>(null);
  const [resolutionStatus, setResolutionStatus] =
    React.useState<ResolutionStatus | null>(null);

  const selectionRef = React.useRef<Selection | null>(null);
  const popupRef = React.useRef<React.ElementRef<typeof SharedObjectPopup>>(null);
  const projectChangeSequence = React.useRef(0);
  const proposalPreparing = React.useRef(new Set<string>());
  const inspectionPreparing = React.useRef(new Set<string>());
  const [preparingStories, setPreparingStories] = React.useState<ReadonlySet<string>>(() => new Set());
  const [inspectingStories, setInspectingStories] = React.useState<ReadonlySet<string>>(() => new Set());
  const [storyMenu, setStoryMenu] = React.useState<{ storyId: string; anchor: HTMLElement } | null>(null);
  const [draggedStory, setDraggedStory] = React.useState<{ storyId: string; scope: string } | null>(null);
  const draggedStoryRef = React.useRef<{ storyId: string; scope: string } | null>(null);
  const [proposalHover, setProposalHover] = React.useState<{ target: ProposalTarget; valid: boolean } | null>(null);
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 5 } }), useSensor(KeyboardSensor));
  const viewportRef = React.useRef<HTMLDivElement | null>(null);
  const barRefs = React.useRef(new Map<string, HTMLButtonElement>());
  const interval = intervalFor(focus, scale);
  const binding = React.useSyncExternalStore(sessionCoordinatorBindingStore.subscribe, sessionCoordinatorBindingStore.getSnapshot, () => null);
  const [, refreshDiscovery] = React.useReducer((value: number) => value + 1, 0);
  React.useEffect(() => queryClient.getQueryCache().subscribe((event) => {
    if ((event.type === "added" || event.type === "removed" || event.type === "updated") &&
        event.query.queryKey[0] === "access-context" && event.query.queryKey[1] === "discovery") {
      refreshDiscovery();
    }
  }), [queryClient]);
  const discovery = binding?.session.accountId === context.actorId && binding.session.sessionId === context.sessionId
    ? binding.coordinator.currentDiscovery(context) : undefined;
  React.useEffect(() => {
    if (initializedProject.current || discovery === undefined) return;
    initializedProject.current = true;
    setProjectId(context.projectId !== null && discovery.projectChoices.some((project) => project.id === context.projectId)
      ? context.projectId : null);
  }, [context.projectId, discovery]);

  React.useEffect(
    () => () => {
      selectionGeneration.current += 1;
      selectionRef.current = null;
      projectChangeSequence.current += 1;
    },
    [],
  );

  const scope: PlanReadScope = {
    actorId: context.actorId,
    sessionId: context.sessionId,
    workspaceId: context.workspaceId,
    projectId,
    ...(initiativeId !== null ? { initiativeId } : {}),
    search,
    startDate: interval.startDate,
    endDate: interval.endDate,
  };
  const interactionScope = JSON.stringify([context.actorId, context.sessionId, context.workspaceId,
    projectId, initiativeId, epicId, search, interval.startDate, interval.endDate]);
  const interactionScopeRef = React.useRef(interactionScope);
  interactionScopeRef.current = interactionScope;
  // Story-title filtering is local to the authorized pages already loaded.
  // It must not filter the parent Epic collection by the Epic's own title.
  const storyQueryKey = [...planningQueryKeys.epicStories(scope, epicId), { initiativeId, search: "" }] as const;

  const createTeam = useQuery({
    queryKey: ["plan-create-team", context.actorId, context.sessionId, context.workspaceId, createProjectId],
    enabled: createOpen && createProjectId !== "",
    retry: false,
    queryFn: async () => {
      const result = await administration.projectTeam({ actorId: context.actorId, workspaceId: context.workspaceId, projectId: createProjectId });
      if (result.kind !== "confirmed") throw new Error("Project Team could not be resolved");
      return result.value;
    },
  });

  // 
  const calendar = useInfiniteQuery({
    queryKey: planningQueryKeys.calendar(scope),
    initialPageParam: null as string | null,
    retry: false,
    queryFn: ({ pageParam, queryKey, signal }): Promise<PlanningCalendarPage> => readProtected(queryKey, async () => {
      const page: PlanningCalendarPage = confirmedCalendar(await lifecycle.readCalendar({
        actorId: scope.actorId,
        sessionId: scope.sessionId,
        workspaceId: scope.workspaceId,
        startDate: scope.startDate,
        endDate: scope.endDate,
        ...(scope.projectId !== null ? { projectId: scope.projectId } : {}),
        ...(pageParam !== null ? { continuation: pageParam } : {}),
      }, sprintDispatch(queryKey, pageParam, signal)));
      return page;
    }, signal),
    getNextPageParam: (page) => page.continuation ?? undefined,
  });

  // 
  const work = useInfiniteQuery({
    queryKey: planningQueryKeys.workSelection(scope, { ...(initiativeId !== null ? { initiativeId } : {}), search: "", filters: {} }),
    initialPageParam: null as string | null,
    retry: false,
    queryFn: ({ pageParam, queryKey, signal }): Promise<AvailableWorkPage> => readProtected(queryKey, async () => {
      const request: PlanReadScope = {
        ...scope,
        search: "",
        ...(pageParam !== null ? { continuation: pageParam } : {}),
      };
      const page: AvailableWorkPage = await planning.readAvailableWork(request, signal);
      if (
        page.entries.some(
          ({ item }) =>
            item.actorId !== request.actorId ||
            item.workspaceId !== request.workspaceId,
        )
      ) {
        throw new Error("Planning work does not match its originating scope");
      }
      return page;
    }, signal),
    getNextPageParam: (page) => page.continuation ?? undefined,
  });

  // 
  const stories = useInfiniteQuery({
    queryKey: storyQueryKey,
    enabled: epicId !== null,
    initialPageParam: null as string | null,
    retry: false,
    queryFn: ({ pageParam, queryKey, signal }): Promise<AvailableWorkPage> => readProtected(queryKey, async () => {
      if (epicId === null) throw new Error("An Epic selection is required");
      const request: PlanReadScope = {
        ...scope,
        search: "",
        epicId,
        ...(pageParam !== null ? { continuation: pageParam } : {}),
      };
      const page: AvailableWorkPage = await planning.readAvailableWork(request, signal);
      if (
        page.entries.some(
          ({ item }) =>
            item.actorId !== request.actorId ||
            item.workspaceId !== request.workspaceId,
        )
      ) {
        throw new Error("Story page does not match its originating scope");
      }
      return page;
    }, signal),
    getNextPageParam: (page) => page.continuation ?? undefined,
  });

  // 
  const details = useQuery({
    queryKey: selection === null ? ["plan-sprint-details", null] : planningQueryKeys.sprintDetails(selection.scope),
    enabled: selection !== null,
    retry: false,
    queryFn: ({ queryKey, signal }): Promise<PlanningDetails> => readProtected(queryKey, async () => {
      if (selection === null) throw new Error("A Sprint selection is required");
      const origin = selection.scope;
      const result: PlanningDetails = await lifecycle.readPlanningDetails(origin, sprintDispatch(queryKey, null, signal));
      const summary = result.summary;
      if (
        summary.actorId !== origin.actorId ||
        summary.workspaceId !== origin.workspaceId ||
        summary.projectId !== origin.projectId ||
        summary.sprintId !== origin.sprintId
      ) {
        throw new Error("Sprint details do not match their originating scope");
      }
      return result;
    }, signal),
  });

  const scheduled = useQuery({
    queryKey: selection === null ? ["plan-sprint-scheduled-capacity", null] : planningQueryKeys.scheduledCapacity(selection.scope),
    enabled: selection !== null,
    retry: false,
    queryFn: ({ queryKey }): Promise<ScheduledCapacity> => readProtected(queryKey, async () => {
      if (selection === null) throw new Error("A Sprint selection is required");
      const origin = selection.scope;
      return capacity.readSprintCapacity({
        actorId: origin.actorId,
        workspaceId: origin.workspaceId,
        projectId: origin.projectId,
        sprintId: origin.sprintId,
      });
    }),
  });

  const history = useQuery({
    queryKey: selection === null ? ["plan-sprint-history", null] : planningQueryKeys.history(selection.scope),
    enabled: selection !== null,
    retry: false,
    queryFn: ({ queryKey, signal }): Promise<FrozenBaselineProjection> => readProtected(queryKey, async () => {
      if (selection === null) throw new Error("A Sprint selection is required");
      return lifecycle.readPlanningHistory(selection.scope, sprintDispatch(queryKey, null, signal));
    }, signal),
  });

  const detailsRef = React.useRef(details);
  detailsRef.current = details;
  React.useEffect(() => {
    if (details.isFetching || details.isError) {
      datePreviewRef.current = null;
      setDatePreview(null);
    }
  }, [details.isFetching, details.isError]);
  const currentSummary = details.data === undefined ? null : editableSprint(details.data.summary);
  const capacitySummary = details.data?.summary;
  const lifecycleTarget: SprintCommandTarget | null = capacitySummary?.teamId === undefined ||
    capacitySummary.state === undefined || capacitySummary.revision === undefined ? null : {
      actorId: capacitySummary.actorId, workspaceId: capacitySummary.workspaceId,
      projectId: capacitySummary.projectId, sprintId: capacitySummary.sprintId,
      state: capacitySummary.state, revision: capacitySummary.revision,
      ...(capacitySummary.name !== undefined ? { name: capacitySummary.name } : {}),
      ...(capacitySummary.startDate !== undefined ? { startDate: capacitySummary.startDate } : {}),
      ...(capacitySummary.endDate !== undefined ? { endDate: capacitySummary.endDate } : {}),
    };
  const capacityTarget: SprintCommandTarget | null = capacitySummary?.state === undefined || capacitySummary.revision === undefined ||
    capacitySummary.pointCapacity === undefined
    ? null : { actorId: capacitySummary.actorId, workspaceId: capacitySummary.workspaceId, projectId: capacitySummary.projectId,
      sprintId: capacitySummary.sprintId, state: capacitySummary.state, revision: capacitySummary.revision };
  const displayedCapacityTarget = capacityTarget ?? (capacityDraft !== null && selection?.scope.projectId === capacityDraft.target.projectId &&
    selection.scope.sprintId === capacityDraft.target.sprintId ? capacityDraft.target : null);
  function currentSprint(summary: SprintCommandTarget): boolean {
    const selected = selectionRef.current;
    const latest = detailsRef.current;
    return selected !== null && selected.scope.projectId === summary.projectId && selected.scope.sprintId === summary.sprintId &&
      sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, selected.scope) &&
      !latest.isFetching && !latest.isError && queryClient.getQueryState(planningQueryKeys.sprintDetails(selected.scope))?.isInvalidated !== true &&
      latest.data?.summary.revision === summary.revision &&
      latest.data.summary.projectId === summary.projectId && latest.data.summary.sprintId === summary.sprintId;
  }
  function sprintAllowed(summary: SprintCommandTarget, action: string, field: string | null = null): boolean {
    return currentSprint(summary) && detailsRef.current.data?.controls.some((control) => control.actorId === context.actorId &&
      control.workspaceId === context.workspaceId && control.resourceId === summary.sprintId &&
      control.resourceRevision === summary.revision && control.action === action && control.field === field &&
      control.relationship === null && control.decision === "allowed") === true;
  }
  function sprintBlocked(summary: SprintCommandTarget): boolean {
    return sprintConflict || sprintPreparing.current || sprintMutation.editLedger.entries.some((entry) => entry.workspaceId === summary.workspaceId &&
      entry.projectId === summary.projectId && entry.sprintId === summary.sprintId);
  }
  function capacityAllowed(target: SprintCommandTarget): boolean {
    return detailsRef.current.data?.summary.pointCapacity !== undefined && sprintAllowed(target, "sprint_capacity") &&
      sprintAllowed(target, "sprint_capacity", "storyPointCapacity");
  }
  async function sendSprintChange(summary: SprintCommandTarget, envelope: SprintEditEnvelope | SprintTransitionEnvelope, authorized: () => boolean): Promise<boolean> {
    if (!authorized() || sprintBlocked(summary)) return false;
    const generation = selectionGeneration.current;
    sprintPreparing.current = true;
    setPreparingSprint(true);
    setSprintFeedback(null);
    setSprintConflict(false);
    let command: RecoverableCommandBrowserValue | undefined;
    try {
      command = { actorId: context.actorId, workspaceId: context.workspaceId, operationKind: envelope.operationKind,
        operationId: crypto.randomUUID(), envelope, intentDigest: await digestRecoverableEnvelope(envelope) } as RecoverableCommandBrowserValue;
      if (!authorized()) return false;
      if (envelope.operationKind === "sprint.edit") await sprintMutation.edit(summary, command);
      else await sprintMutation.transition(summary, command);
      return sprintMutation.operations.some((operation) => operation.command.operationId === command?.operationId && operation.phase === "confirmed");
    } catch (error) {
      const failure = command === undefined ? null : sprintMutation.operations.some((operation) => operation.command.operationId === command?.operationId)
        ? sprintMutation.getFailure(command) : null;
      if (selectionGeneration.current === generation) setSprintConflict(failure?.kind === "conflict");
      if (selectionGeneration.current === generation) setSprintFeedback(failure?.kind === "conflict" ? "The Sprint changed or is not ready. Refresh its details before trying again." :
        failure?.kind === "uncertain" ? "The Sprint outcome is uncertain; recover it before another change." :
        failure?.kind === "denied" ? "You no longer have permission to change this Sprint." :
        error instanceof Error ? error.message : "Sprint change did not complete.");
      return false;
    } finally {
      sprintPreparing.current = false;
      setPreparingSprint(false);
    }
  }
  React.useEffect(() => {
    for (const [operationId, origin] of capacityOrigins.current) {
      const operation = sprintMutation.operations.find(value => value.command.operationId === operationId);
      if (operation === undefined || operation.phase === "pending" || operation.phase === "uncertain") continue;
      capacityOrigins.current.delete(operationId);
      if (operation.phase !== "confirmed") continue;
      const current = capacityDraftRef.current;
      if (current !== null && current.generation === origin.generation && current.value === origin.value &&
          current.target.actorId === origin.target.actorId && current.target.workspaceId === origin.target.workspaceId &&
          current.target.projectId === origin.target.projectId && current.target.sprintId === origin.target.sprintId &&
          current.target.revision === origin.target.revision) {
        setCapacityDraft(null);
        setCapacityOpen(false);
        setCapacityConflict(false);
      }
    }
  }, [sprintMutation, sprintMutationVersion]);

  function openCapacity(target: SprintCommandTarget): void {
    const old = capacityDraftRef.current;
    const sameDraft = old !== null && old.target.projectId === target.projectId && old.target.sprintId === target.sprintId;
    if (sameDraft && (sprintBlocked(target) || !capacityAllowed(target))) { setCapacityOpen(true); return; }
    if (!capacityAllowed(target) || sprintBlocked(target)) return;
    if (old !== null && (old.target.projectId !== target.projectId || old.target.sprintId !== target.sprintId ||
        old.target.revision !== target.revision)) {
      const unresolved = sprintMutation.editLedger.entries.some(entry => entry.workspaceId === old.target.workspaceId &&
        entry.projectId === old.target.projectId && entry.sprintId === old.target.sprintId);
      if (unresolved) { setSprintFeedback("The earlier point-capacity draft is awaiting its outcome."); return; }
      if (!sameDraft) { setSprintFeedback("Return to the earlier Sprint to finish or discard its point-capacity draft."); return; }
    }
    if (old === null || old.target.projectId !== target.projectId || old.target.sprintId !== target.sprintId) {
      const value = detailsRef.current.data?.summary.pointCapacity;
      setCapacityDraft({ target, value: value == null ? "" : String(value), generation: selectionGeneration.current });
      setCapacityConflict(false);
    }
    setCapacityOpen(true);
    setSprintFeedback(capacityConflict ? "The Sprint changed; the draft is retained. Refresh before saving." : null);
  }

  async function savePointCapacity(): Promise<void> {
    const draft = capacityDraftRef.current;
    if (draft === null || capacityConflict || draft.value.trim() === "" || !capacityAllowed(draft.target) || sprintBlocked(draft.target)) return;
    const pointCapacity = Number(draft.value);
    if (!Number.isFinite(pointCapacity) || pointCapacity < 0) return;
    const target = draft.target;
    const envelope: SprintCapacityEnvelope = { version: 1, operationKind: "sprint.capacity",
      scope: { actorId: target.actorId, workspaceId: target.workspaceId, projectId: target.projectId, sprintId: target.sprintId },
      intent: { pointCapacity }, expectedRevisions: [{ resourceType: "sprint", resourceId: target.sprintId, revision: target.revision }] };
    sprintPreparing.current = true; setPreparingSprint(true); setSprintFeedback(null);
    let command: RecoverableCommandBrowserValue<SprintCapacityEnvelope> | undefined;
    try {
      command = { actorId: target.actorId, workspaceId: target.workspaceId, operationKind: "sprint.capacity",
        operationId: crypto.randomUUID(), envelope, intentDigest: await digestRecoverableEnvelope(envelope) };
      if (!capacityAllowed(target) ||
          capacityDraftRef.current?.target.revision !== target.revision) throw new Error("The Sprint or its authority changed.");
      capacityOrigins.current.set(command.operationId, { ...draft });
      await sprintMutation.savePointCapacity(target, command);
    } catch (error) {
      const failure = command !== undefined && sprintMutation.operations.some(value => value.command.operationId === command?.operationId)
        ? sprintMutation.getFailure(command) : null;
      if (command !== undefined && !sprintMutation.operations.some(value => value.command.operationId === command?.operationId))
        capacityOrigins.current.delete(command.operationId);
      const currentDraft = capacityDraftRef.current;
      if (failure?.kind === "conflict" && currentDraft !== null &&
          currentDraft.target.projectId === draft.target.projectId && currentDraft.target.sprintId === draft.target.sprintId &&
          currentDraft.target.revision === draft.target.revision) setCapacityConflict(true);
      if (selectionGeneration.current === draft.generation) setSprintFeedback(failure?.kind === "uncertain"
        ? "Point-capacity outcome is uncertain; the draft is retained."
        : failure?.kind === "conflict" ? "The Sprint changed; the draft is retained. Refresh before saving."
        : error instanceof Error ? error.message : "Point capacity was not confirmed.");
    } finally { sprintPreparing.current = false; setPreparingSprint(false); }
  }
  async function editSprint(values: EditValues): Promise<void> {
    const origin = editOrigin;
    if (origin === null || !sprintAllowed(origin.summary, "sprint_create") || sprintBlocked(origin.summary)) return;
    const fields = {} as { name?: string; goal?: string; startDate?: string; endDate?: string };
    for (const field of ["name", "goal", "startDate", "endDate"] as const) {
      const previous = field === "goal" ? origin.goal : origin.summary[field];
      if (typeof values[field] === "string" && (field !== "goal" || detailsRef.current.data?.goal !== undefined) &&
          values[field] !== previous && sprintAllowed(origin.summary, "sprint_create", field)) fields[field] = values[field];
    }
    if (Object.keys(fields).length === 0 || (fields.name !== undefined && !fields.name.trim())) return;
    if ((fields.startDate ?? origin.summary.startDate) > (fields.endDate ?? origin.summary.endDate)) {
      setSprintFeedback("Start date must not be after the end date.");
      return;
    }
    const envelope: SprintEditEnvelope = { version: 1, operationKind: "sprint.edit",
      scope: { actorId: context.actorId, workspaceId: context.workspaceId, projectId: origin.summary.projectId, sprintId: origin.summary.sprintId },
      intent: fields as SprintEditEnvelope["intent"], expectedRevisions: [{ resourceType: "sprint", resourceId: origin.summary.sprintId, revision: origin.summary.revision }] };
    const generation = selectionGeneration.current;
    const saved = await sendSprintChange(origin.summary, envelope, () => sprintAllowed(origin.summary, "sprint_create") &&
      Object.keys(fields).every((field) => sprintAllowed(origin.summary, "sprint_create", field)));
    if (saved && selectionGeneration.current === generation && JSON.stringify(editForm.getValues()) === JSON.stringify(values)) setEditOrigin(null);
  }
  async function confirmLifecycle(): Promise<void> {
    const origin = transitionOrigin;
    if (origin === null) return;
    const action = origin.targetState === "planned" ? "sprint_create" : origin.targetState === "active" ? "sprint_start" : "sprint_complete";
    if (!sprintAllowed(origin.summary, action) || sprintBlocked(origin.summary) ||
        (origin.targetState === "active" && details.data?.startReady !== true)) return;
    const envelope: SprintTransitionEnvelope = { version: 1, operationKind: "sprint.transition",
      scope: { actorId: context.actorId, workspaceId: context.workspaceId, projectId: origin.summary.projectId, sprintId: origin.summary.sprintId },
      intent: { targetState: origin.targetState }, expectedRevisions: [{ resourceType: "sprint", resourceId: origin.summary.sprintId, revision: origin.summary.revision }] };
    const generation = selectionGeneration.current;
    setLifecycleConfirmation(null);
    if (await sendSprintChange(origin.summary, envelope, () => sprintAllowed(origin.summary, action) &&
      (origin.targetState !== "active" || detailsRef.current.data?.startReady === true)) && selectionGeneration.current === generation) {
      setLifecycleConfirmation({ projectId: origin.summary.projectId, sprintId: origin.summary.sprintId, state: origin.targetState });
      setTransitionOrigin(null);
    }
  }
  async function submitBoundary(summary: EditableSprint, field: "startDate" | "endDate", value: string): Promise<void> {
    if (draggedStoryRef.current !== null || value === summary[field] || (field === "startDate" && value > summary.endDate) ||
        (field === "endDate" && value < summary.startDate) || !sprintAllowed(summary, "sprint_create") ||
        !sprintAllowed(summary, "sprint_create", field) || sprintBlocked(summary)) return;
    const envelope: SprintEditEnvelope = { version: 1, operationKind: "sprint.edit",
      scope: { actorId: context.actorId, workspaceId: context.workspaceId, projectId: summary.projectId, sprintId: summary.sprintId },
      intent: { [field]: value } as SprintEditEnvelope["intent"],
      expectedRevisions: [{ resourceType: "sprint", resourceId: summary.sprintId, revision: summary.revision }] };
    await sendSprintChange(summary, envelope, () => sprintAllowed(summary, "sprint_create") && sprintAllowed(summary, "sprint_create", field));
  }
  function beginDatePreview(event: React.PointerEvent<HTMLButtonElement>, summary: EditableSprint, field: "startDate" | "endDate"): void {
    if (draggedStoryRef.current !== null || !sprintAllowed(summary, "sprint_create") || !sprintAllowed(summary, "sprint_create", field) || sprintBlocked(summary)) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture(event.pointerId);
    const preview = { summary, field, value: summary[field], pointerId: event.pointerId, startX: event.clientX };
    datePreviewRef.current = preview;
    setDatePreview(preview);
  }
  function moveDatePreview(event: React.PointerEvent<HTMLButtonElement>): void {
    const preview = datePreviewRef.current;
    if (preview === null || preview.pointerId !== event.pointerId) return;
    const offset = Math.round((event.clientX - preview.startX) / DAY_WIDTH);
    let value = dayjs(preview.summary[preview.field]).add(offset, "day").format("YYYY-MM-DD");
    if (preview.field === "startDate" && value > preview.summary.endDate) value = preview.summary.endDate;
    if (preview.field === "endDate" && value < preview.summary.startDate) value = preview.summary.startDate;
    const next = { ...preview, value };
    datePreviewRef.current = next;
    setDatePreview(next);
  }
  function endDatePreview(event: React.PointerEvent<HTMLButtonElement>, submit: boolean): void {
    const preview = datePreviewRef.current;
    if (preview === null || preview.pointerId !== event.pointerId) return;
    datePreviewRef.current = null;
    setDatePreview(null);
    if (submit) void submitBoundary(preview.summary, preview.field, preview.value);
  }

  const calendarDenied = calendar.isError && failureKind(calendar.error) === "denied";
  const workDenied = work.isError && failureKind(work.error) === "denied";
  const storiesDenied = stories.isError && failureKind(stories.error) === "denied";
  const detailsDenied = details.isError && failureKind(details.error) === "denied";
  const scheduledDenied = scheduled.isError && failureKind(scheduled.error) === "denied";
  const historyDenied = history.isError && failureKind(history.error) === "denied";

  const projects = calendarDenied
    ? []
    : mergeCalendarPages(calendar.data?.pages ?? []);
  const entries = workDenied
    ? []
    : Array.from(new Map((work.data?.pages.flatMap((page) => page.entries) ?? [])
        .map((entry) => [`${entry.item.objectType}:${entry.item.id}`, entry])).values());
  const storyEntries = storiesDenied
    ? []
    : stories.data?.pages.flatMap((page) => page.entries) ?? [];
  const gridReady = calendar.data !== undefined && !calendarDenied;
  const creationChoices = (discovery?.value.projects ?? []).filter((project) => {
    const lane = projects.find((item) => item.id === project.id);
    return lane?.controls?.some((control) => control.actorId === context.actorId &&
      control.workspaceId === context.workspaceId && control.resourceId === project.id &&
      control.resourceRevision === project.revision && control.action === "sprint_create" &&
      control.field === null && control.relationship === null && control.decision === "allowed") === true;
  });
  const createPending = sprintMutation.operations.some((operation) => operation.command.operationKind === "sprint.create" &&
    (operation.phase === "pending" || operation.phase === "uncertain"));
  const creationEligibility = React.useRef({ choices: creationChoices, discovery, team: createTeam.data, projectId: createProjectId,
    pending: createTeam.isFetching || createTeam.isError || calendar.isFetching || calendar.isError });
  creationEligibility.current = { choices: creationChoices, discovery, team: createTeam.data, projectId: createProjectId,
    pending: createTeam.isFetching || createTeam.isError || calendar.isFetching || calendar.isError };

  React.useEffect(() => {
    for (const operation of sprintMutation.operations) {
      const origin = creationOrigins.current.get(operation.command.operationId);
      if (origin === undefined || operation.phase !== "confirmed" || operation.receipt === null ||
          handledCreations.current.has(operation.command.operationId)) continue;
      handledCreations.current.add(operation.command.operationId);
      let receipt: SprintCommandTransportReceipt;
      try { receipt = parseSprintCommandReceipt(operation.receipt); } catch { continue; }
      if (receipt.kind !== "create") continue;
      const created = receipt;
      const readScope = { actorId: context.actorId, sessionId: context.sessionId, workspaceId: context.workspaceId,
        projectId: created.projectId, sprintId: created.sprintId };
      void lifecycle.readPlanningDetails(readScope, { kind: "explicit" }).then((detail) => {
        const summary = detail.summary;
        if (selectionGeneration.current !== origin.generation || !sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, readScope) ||
            (projectId !== null && projectId !== origin.projectId) || summary.projectId !== created.projectId ||
            summary.sprintId !== created.sprintId || summary.revision !== created.revision || summary.teamId !== origin.teamId ||
            summary.name !== origin.name || summary.startDate !== created.startDate || summary.endDate !== created.endDate ||
            summary.state !== "draft") return;
        selectSprint({ id: created.sprintId, projectId: created.projectId, name: summary.name,
          startDate: summary.startDate, endDate: summary.endDate, state: summary.state, revision: summary.revision });
        if (JSON.stringify(createForm.getValues()) === JSON.stringify(origin.draft)) setCreateOpen(false);
      }).catch(() => {
        if (selectionGeneration.current === origin.generation && sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, readScope)) {
          setSprintFeedback("Sprint creation was confirmed, but its authorized details could not be loaded.");
        }
      });
    }
  }, [sprintMutation, sprintMutationVersion, context, lifecycle, projectId]);

  async function createSprint(values: CreateValues): Promise<void> {
    const choice = creationChoices.find((project) => project.id === values.projectId);
    if (choice === undefined || creationConflict || calendar.isFetching || calendar.isError || discovery === undefined || createPending || createPreparing.current ||
        createTeam.isFetching || createTeam.isError || createTeam.data == null || createProjectId !== values.projectId ||
        !sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, { ...context, projectId: values.projectId, sprintId: "" })) return;
    const intent = { teamId: createTeam.data.id, name: values.name.trim(), goal: values.goal,
      startDate: values.startDate, endDate: values.endDate };
    const envelope: SprintCreateEnvelope = { version: 1, operationKind: "sprint.create",
      scope: { actorId: context.actorId, workspaceId: context.workspaceId, projectId: choice.id }, intent,
      expectedRevisions: [{ resourceType: "project", resourceId: choice.id, revision: choice.revision }] };
    const generation = selectionGeneration.current;
    createPreparing.current = true;
    setPreparingCreation(true);
    setSprintFeedback(null);
    let command: RecoverableCommandBrowserValue<SprintCreateEnvelope> | undefined;
    try {
      command = { actorId: context.actorId,
        workspaceId: context.workspaceId, operationKind: "sprint.create", operationId: crypto.randomUUID(),
        envelope, intentDigest: await digestRecoverableEnvelope(envelope) };
      const latest = creationEligibility.current;
      if (selectionGeneration.current !== generation || !sameIdentity(UseWorkspaceUiStore.getState().acceptedContext,
          { ...context, projectId: choice.id, sprintId: "" }) || latest.discovery === undefined || latest.pending ||
          latest.projectId !== choice.id || latest.team?.id !== intent.teamId ||
          !latest.choices.some((project) => project.id === choice.id && project.revision === choice.revision)) return;
      creationOrigins.current.set(command.operationId, { generation, projectId: choice.id, name: intent.name, teamId: intent.teamId, draft: { ...values } });
      await sprintMutation.create({ actorId: context.actorId, workspaceId: context.workspaceId, projectId: choice.id,
        ...intent, command });
    } catch (error) {
      if (selectionGeneration.current === generation && sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, { ...context, projectId: choice.id, sprintId: "" })) {
        const failure = command !== undefined && sprintMutation.operations.some(value => value.command.operationId === command?.operationId)
          ? sprintMutation.getFailure(command) : null;
        setCreationConflict(failure?.kind === "conflict");
        setSprintFeedback(failure?.kind === "uncertain" ? "The Sprint outcome is uncertain; recover it before another creation." :
          failure?.kind === "conflict" ? "The Project or Team changed. Refresh Plan before trying again." :
          failure?.kind === "denied" ? "You no longer have permission to create this Sprint." :
          error instanceof Error ? error.message : "Sprint creation did not complete.");
      }
    } finally {
      createPreparing.current = false;
      setPreparingCreation(false);
    }
  }

  // 
  React.useLayoutEffect(() => {
    const viewport = viewportRef.current;
    if (viewport === null || !gridReady) return;
    const position = dayjs(focus).diff(dayjs(interval.startDate), "day");
    viewport.scrollLeft = Math.max(
      0,
      PROJECT_WIDTH + position * DAY_WIDTH - viewport.clientWidth / 2,
    );
  }, [gridReady, interval.startDate, interval.endDate, recenter]);

  function changeScale(event: SelectChangeEvent<string>): void {
    if (event.target.value === "Quarter" || event.target.value === "Year") {
      setScale(event.target.value);
    }
  }

  function shiftInterval(direction: -1 | 1): void {
    setFocus((current) =>
      dayjs(current)
        .add(direction * (scale === "Quarter" ? 3 : 12), "month")
        .format("YYYY-MM-DD"),
    );
  }

  function today(): void {
    setFocus(dayjs().format("YYYY-MM-DD"));
    setRecenter((value) => value + 1);
  }

  // 
  function selectSprint(sprint: CalendarSprint): void {
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    if (
      current === null ||
      current.actorId !== context.actorId ||
      current.sessionId !== context.sessionId ||
      current.workspaceId !== context.workspaceId
    ) {
      return;
    }
    selectionGeneration.current += 1;
    setLifecycleConfirmation(null);
    setSprintConflict(false);
    draggedStoryRef.current = null; setDraggedStory(null); setProposalHover(null); setStoryMenu(null);
    datePreviewRef.current = null;
    setDatePreview(null);
    const next: Selection = {
      scope: {
        actorId: context.actorId,
        sessionId: context.sessionId,
        workspaceId: context.workspaceId,
        projectId: sprint.projectId,
        sprintId: sprint.id,
      },
      sprint,
      requestId: crypto.randomUUID(),
    };
    selectionRef.current = next;
    setSelection(next);
    setResolutionStatus("pending");
    void resolveDelivery(next);
  }

  async function resolveDelivery(origin: Selection): Promise<void> {
    try {
      const acceptedOrigin = UseWorkspaceUiStore.getState().acceptedContext;
      const currentBinding = sessionCoordinatorBindingStore.getSnapshot();
      if (!sameIdentity(acceptedOrigin, origin.scope) || acceptedOrigin === null || currentBinding === null ||
          !currentBinding.coordinator.isCurrentCommittedSession(origin.scope) ||
          currentBinding.coordinator.currentDiscovery(acceptedOrigin) === undefined) {
        setResolutionStatus("unavailable");
        return;
      }
      const request = { ...origin.scope, requestId: origin.requestId };
      const discoveryRequest = { actorId: origin.scope.actorId, sessionId: origin.scope.sessionId,
        workspaceId: origin.scope.workspaceId, projectId: origin.scope.projectId };
      const generation = currentBinding.coordinator.beginDiscoverySelection();
      const [result, discovered] = await Promise.all([
        delivery.resolveSprint(request), workspaceApi.discover(discoveryRequest),
      ]);
      const current = UseWorkspaceUiStore.getState().acceptedContext;
      if (selectionRef.current === origin && current !== acceptedOrigin && sameIdentity(current, origin.scope)) {
        setResolutionStatus("failed");
        return;
      }
      if (selectionRef.current !== origin || current !== acceptedOrigin ||
          sessionCoordinatorBindingStore.getSnapshot() !== currentBinding ||
          !currentBinding.coordinator.isCurrentDiscoverySelection(generation, discoveryRequest)) return;
      const posture = discovered.kind === "confirmed" ? discovered.value.perspectives.find(item => item.perspective === "Plan") : undefined;
      const active = delivery.getCurrentSprintResolution();
      if (discovered.kind !== "confirmed" || discovered.scope.actorId !== origin.scope.actorId ||
          discovered.scope.sessionId !== origin.scope.sessionId || discovered.scope.workspaceId !== origin.scope.workspaceId ||
          discovered.scope.projectId !== origin.scope.projectId || discovered.selectedWorkspaceId !== origin.scope.workspaceId ||
          discovered.selectedProjectId !== origin.scope.projectId || posture?.decision !== "allowed" || posture.posture === "HIDDEN" ||
          active === null || active.requestId !== request.requestId || active.projectId !== request.projectId ||
          active.sprintId !== request.sprintId || result.projectId !== request.projectId || result.sprintId !== request.sprintId) {
        setResolutionStatus("unavailable");
        return;
      }
      delivery.reconcileSprintContext(request, active, acceptedOrigin, result);
      const delivered = UseWorkspaceUiStore.getState().acceptedContext;
      if (delivered === null || delivered === acceptedOrigin || delivered.projectId !== request.projectId || delivered.sprint?.id !== request.sprintId) {
        setResolutionStatus("failed");
        return;
      }
      currentBinding.coordinator.reconcileDiscovery(discovered, discoveryRequest, generation);
      const accepted = UseWorkspaceUiStore.getState().acceptedContext;
      const confirmed = accepted === null ? undefined : currentBinding.coordinator.currentDiscovery(accepted);
      const permitted = confirmed?.value.perspectives.find(item => item.perspective === "Plan");
      if (accepted === null || accepted.projectId !== request.projectId || accepted.sprint?.id !== request.sprintId ||
          permitted?.decision !== "allowed" || permitted.posture === "HIDDEN") {
        if (accepted === delivered) UseWorkspaceUiStore.getState().applyDeliveryContext(acceptedOrigin);
        setResolutionStatus("failed");
        return;
      }
      setResolutionStatus("confirmed");
    } catch (error) {
      if (
        selectionRef.current === origin &&
        sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin.scope)
      ) {
        setResolutionStatus(failureKind(error));
      }
    }
  }

  // 
  function onBarKeyDown(
    event: React.KeyboardEvent<HTMLButtonElement>,
    sprint: CalendarSprint,
    lane: readonly CalendarSprint[],
  ): void {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    event.preventDefault();
    const index = lane.findIndex((item) => item.id === sprint.id);
    const neighbor = lane[index + (event.key === "ArrowLeft" ? -1 : 1)];
    if (neighbor !== undefined) {
      barRefs.current.get(JSON.stringify([neighbor.projectId, neighbor.id]))?.focus();
    }
  }

  // 
  const initiatives = entries.filter(({ item }) => item.objectType === "initiative");
  const epics = entries.filter(({ item }) => item.objectType === "epic");
  const searchTerm = search.trim().toLocaleLowerCase();
  const visibleEpics = epics.filter(({ item }) => {
    if (initiativeId !== null && item.parentId !== initiativeId) return false;
    if (searchTerm !== "") {
      const key = [...planningQueryKeys.epicStories(scope, item.id), { initiativeId, search: "" }] as const;
      const state = queryClient.getQueryState<InfiniteData<AvailableWorkPage, string | null>>(key);
      const loaded = state?.status === "success" && !state.isInvalidated ? state.data : undefined;
      if (loaded !== undefined && loaded.pages.at(-1)?.complete &&
          !loaded.pages.some(page => page.entries.some(({ item: story }) => story.objectType === "story" &&
            story.parentId === item.id && story.horizon === "now" &&
            story.title?.toLocaleLowerCase().includes(searchTerm)))) return false;
    }
    return true;
  });
  const visibleStories = storyEntries.filter(
    ({ item }) =>
      item.objectType === "story" &&
      item.horizon === "now" &&
      item.parentId === epicId &&
      (searchTerm === "" ||
        (item.title !== undefined &&
          item.title.toLocaleLowerCase().includes(searchTerm))),
  );

  function currentStory(storyId: string): PlanningWorkEntry | null {
    if (!sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, { ...context, projectId: projectId ?? "", sprintId: "" }) ||
        interactionScopeRef.current !== interactionScope || epicId === null) return null;
    const state = queryClient.getQueryState<InfiniteData<AvailableWorkPage, string | null>>(storyQueryKey);
    if (state?.status !== "success" || state.fetchStatus !== "idle" || state.isInvalidated || state.data === undefined) return null;
    const matches = state.data.pages.flatMap(page => page.entries.filter(entry => entry.item.objectType === "story" && entry.item.id === storyId));
    return matches.length === 1 && matches[0].item.parentId === epicId && matches[0].item.horizon === "now" ? matches[0] : null;
  }

  const menuEntry = storyMenu === null ? null : currentStory(storyMenu.storyId);
  const inspectionScope: SprintScope | null = menuEntry?.proposal != null ? {
    actorId: context.actorId, sessionId: context.sessionId, workspaceId: context.workspaceId,
    projectId: menuEntry.proposal.projectId, sprintId: menuEntry.proposal.sprintId,
  } : selection?.scope ?? null;
  const inspectionKey = ["plan-story-inspection", context.actorId, context.sessionId, context.workspaceId,
    inspectionScope?.projectId, inspectionScope?.sprintId, menuEntry?.item.id, menuEntry?.item.revision] as const;
  const inspection = useQuery({ queryKey: inspectionKey, retry: false,
    enabled: menuEntry !== null && inspectionScope !== null && (menuEntry.proposal != null ||
      menuEntry.proposalSources?.some(value => value.projectId === inspectionScope.projectId) === true),
    queryFn: async () => {
      if (menuEntry === null || inspectionScope === null) throw new Error("Story inspection scope is unavailable.");
      const origin = inspectionScope, story = menuEntry.item;
      const result = await delivery.readObject(origin, "story", story.id);
      const current = currentStory(story.id);
      if (current === null || current.item.revision !== story.revision || result.revision !== story.revision ||
          (result.parentId !== undefined && story.parentId !== undefined && result.parentId !== story.parentId) ||
          !sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin)) throw new Error("Story inspection became stale.");
      const item: CanonicalWorkItemBrowserProjection = { ...result, actorId: origin.actorId, workspaceId: origin.workspaceId,
        deliveryScope: { sessionId: origin.sessionId, projectId: origin.projectId, sprintId: origin.sprintId } };
      return { origin, item };
    } });

  function sourceAllowed(entry: PlanningWorkEntry, targetProjectId: string): boolean {
    const choices = entry.proposalSources?.filter(value => value.projectId === targetProjectId) ?? [];
    if (choices.length !== 1) return false;
    const { control: source, projectControl } = choices[0];
    return source.actorId === context.actorId && source.workspaceId === context.workspaceId && source.resourceId === entry.item.id &&
      source.resourceRevision === entry.item.revision && source.action === "proposal_plan_source" && source.field === null &&
      source.relationship === null && source.decision === "allowed" && projectControl.actorId === context.actorId &&
      projectControl.workspaceId === context.workspaceId && projectControl.resourceId === targetProjectId &&
      projectControl.resourceRevision !== null && Number.isSafeInteger(projectControl.resourceRevision) &&
      projectControl.action === "sprint_plan" && projectControl.field === null && projectControl.relationship === null &&
      projectControl.decision === "allowed";
  }

  function proposalEvidence(storyId: string, target: ProposalTarget): { entry: PlanningWorkEntry; sprint?: CalendarSprint } | null {
    const entry = currentStory(storyId);
    if (entry === null || proposalMutation === null || entry.item.productId === undefined || entry.proposal === undefined ||
        proposalMutation.isBlocked(context.workspaceId, storyId) || proposalPreparing.current.has(storyId) || datePreviewRef.current !== null) return null;
    const former = entry.proposal;
    if (former !== null && !sourceAllowed(entry, former.projectId)) return null;
    if (target.kind === "backlog") return former === null ? null : { entry };
    if (!sourceAllowed(entry, target.projectId) || (former?.projectId === target.projectId && former.sprintId === target.sprintId)) return null;
    const state = queryClient.getQueryState<InfiniteData<PlanningCalendarPage, string | null>>(planningQueryKeys.calendar(scope));
    if (state?.status !== "success" || state.fetchStatus !== "idle" || state.isInvalidated || state.data === undefined) return null;
    const lane = mergeCalendarPages(state.data.pages).find(project => project.id === target.projectId);
    const sprint = lane?.sprints.find(value => value.id === target.sprintId && value.projectId === target.projectId);
    const laneControl = lane?.controls?.find(value => value.actorId === context.actorId && value.workspaceId === context.workspaceId &&
      value.resourceId === target.projectId && value.action === "sprint_plan" && value.field === null && value.relationship === null &&
      value.decision === "allowed" && value.resourceRevision !== null);
    const source = entry.proposalSources?.find(value => value.projectId === target.projectId);
    if (sprint === undefined || laneControl === undefined || source === undefined ||
        laneControl.resourceRevision !== source.projectControl.resourceRevision ||
        !["draft", "planned", "active"].includes(sprint.state)) return null;
    return { entry, sprint };
  }

  function canInspectStory(storyId: string): boolean {
    const entry = currentStory(storyId), proposal = entry?.proposal;
    if (entry === null) return false;
    const read = queryClient.getQueryState<{ origin: SprintScope; item: CanonicalWorkItemBrowserProjection }>(inspectionKey);
    if (storyMenu?.storyId === storyId && read?.status === "success" && read.fetchStatus === "idle" && !read.isInvalidated &&
        read.data?.item.id === storyId && read.data.item.revision === entry.item.revision) return true;
    if (proposal == null) return false;
    return entry.item.controls.some(value => value.actorId === context.actorId && value.workspaceId === context.workspaceId &&
      value.resourceId === storyId && value.resourceRevision === entry.item.revision && value.action === "proposal_inspection_read" &&
      value.field === null && value.relationship === null && value.decision === "allowed");
  }
  function canRequestInspection(storyId: string): boolean {
    const entry = currentStory(storyId);
    return entry !== null && !inspectionPreparing.current.has(storyId) && (entry.proposal != null ||
      (selection !== null && entry.proposalSources?.some(value => value.projectId === selection.scope.projectId) === true));
  }
  async function inspectFromCard(storyId: string): Promise<void> {
    const entry = currentStory(storyId);
    if (entry === null || !canRequestInspection(storyId)) return;
    const origin: SprintScope | null = entry.proposal != null ? { actorId: context.actorId, sessionId: context.sessionId,
      workspaceId: context.workspaceId, projectId: entry.proposal.projectId, sprintId: entry.proposal.sprintId } : selection?.scope ?? null;
    if (origin === null) return;
    const capturedScope = interactionScope;
    inspectionPreparing.current.add(storyId); setInspectingStories(new Set(inspectionPreparing.current));
    try {
      const result = await delivery.readObject(origin, "story", storyId);
      const current = currentStory(storyId);
      if (interactionScopeRef.current !== capturedScope || current === null || current.item.revision !== entry.item.revision ||
          result.revision !== entry.item.revision || (result.parentId !== undefined && result.parentId !== entry.item.parentId) ||
          !sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin)) throw new Error("Story inspection became stale.");
      const item: CanonicalWorkItemBrowserProjection = { ...result, actorId: origin.actorId, workspaceId: origin.workspaceId,
        deliveryScope: { sessionId: origin.sessionId, projectId: origin.projectId, sprintId: origin.sprintId } };
      const popup = popupRef.current;
      if (popup === null) throw new Error("Story inspection is unavailable.");
      popup.openResolved({ ...origin, objectType: "story", objectId: storyId, revision: item.revision,
        ...(item.parentId === undefined ? {} : { parentId: item.parentId }) }, item);
    } catch {
      if (interactionScopeRef.current === capturedScope) setSprintFeedback("Story inspection is unavailable or was denied.");
    } finally { inspectionPreparing.current.delete(storyId); setInspectingStories(new Set(inspectionPreparing.current)); }
  }
  function inspectStory(storyId: string): void {
    const entry = currentStory(storyId), proposal = entry?.proposal;
    if (entry === null || popupRef.current === null || !canInspectStory(storyId)) return;
    const read = queryClient.getQueryState<{ origin: SprintScope; item: CanonicalWorkItemBrowserProjection }>(inspectionKey);
    if (storyMenu?.storyId === storyId && read?.status === "success" && read.fetchStatus === "idle" && !read.isInvalidated &&
        read.data?.item.id === storyId && read.data.item.revision === entry.item.revision) {
      const { origin, item } = read.data;
      setStoryMenu(null);
      try { popupRef.current.openResolved({ ...origin, objectType: "story", objectId: storyId, revision: item.revision,
        ...(item.parentId === undefined ? {} : { parentId: item.parentId }) }, item); }
      catch { setSprintFeedback("Story inspection is unavailable or was denied."); }
      return;
    }
    if (proposal == null) return;
    setStoryMenu(null);
    void popupRef.current.openObject({ actorId: context.actorId, sessionId: context.sessionId, workspaceId: context.workspaceId,
      projectId: proposal.projectId, sprintId: proposal.sprintId, objectType: "story", objectId: storyId,
      revision: entry.item.revision, ...(entry.item.parentId === undefined ? {} : { parentId: entry.item.parentId }) })
      .catch(() => { if (interactionScopeRef.current === interactionScope) setSprintFeedback("Story inspection is unavailable or was denied."); });
  }

  async function submitProposal(storyId: string, target: ProposalTarget): Promise<void> {
    const evidence = proposalEvidence(storyId, target);
    if (evidence === null || proposalMutation === null) return;
    const entry = evidence.entry, productId = entry.item.productId!;
    const former = entry.proposal ?? null;
    const formerDestinations = former === null ? [] : [{ workspaceId: context.workspaceId, storyId,
      proposalId: former.proposalId, projectId: former.projectId, sprintId: former.sprintId, revision: former.revision }];
    const revisions: [ProposalExpectedRevision, ...ProposalExpectedRevision[]] = [
      { resourceType: "story", resourceId: storyId, revision: entry.item.revision }];
    if (former !== null) revisions.push({ resourceType: "story_proposal", resourceId: former.proposalId, revision: former.revision });
    const origin = { actorId: context.actorId, workspaceId: context.workspaceId, productId, sourceType: "story" as const,
      sourceId: storyId, affectedStoryIds: [storyId], formerDestinations };
    let draft: ProposalDraft;
    if (target.kind === "backlog") {
      if (former === null) return;
      draft = { origin, proposal: { operationKind: "proposal.story.remove", intent: { productId, storyId,
        formerProposalId: former.proposalId, formerSprintId: former.sprintId }, expectedRevisions: revisions } };
    } else {
      if (evidence.sprint === undefined) return;
      revisions.push({ resourceType: "sprint", resourceId: target.sprintId, revision: evidence.sprint.revision });
      const intent = { productId, storyId, destinationProjectId: target.projectId, destinationSprintId: target.sprintId };
      draft = { origin: { ...origin, projectId: target.projectId, sprintId: target.sprintId }, proposal: former === null
        ? { operationKind: "proposal.story.create", intent, expectedRevisions: revisions }
        : { operationKind: "proposal.story.move", intent: { ...intent, formerProposalId: former.proposalId,
            formerSprintId: former.sprintId }, expectedRevisions: revisions } };
    }
    const capturedScope = interactionScope;
    const sourceSnapshot = JSON.stringify([entry.item.revision, entry.item.productId, entry.proposal,
      entry.proposalSources, evidence.sprint?.revision]);
    proposalPreparing.current.add(storyId); setPreparingStories(new Set(proposalPreparing.current)); setSprintFeedback(null);
    try {
      const submission = await proposalMutation.prepareSubmission(draft);
      proposalPreparing.current.delete(storyId);
      const latest = proposalEvidence(storyId, target);
      proposalPreparing.current.add(storyId);
      if (interactionScopeRef.current !== capturedScope || latest === null ||
          JSON.stringify([latest.entry.item.revision, latest.entry.item.productId, latest.entry.proposal,
            latest.entry.proposalSources, latest.sprint?.revision]) !== sourceSnapshot) throw new Error("Planning evidence changed.");
      await proposalMutation.submit(submission);
      if (interactionScopeRef.current === capturedScope) setSprintFeedback("Proposal confirmed.");
    } catch {
      if (interactionScopeRef.current === capturedScope) setSprintFeedback(proposalMutation.isBlocked(context.workspaceId, storyId)
        ? "Proposal outcome is uncertain; check its original outcome before retrying." : "Proposal was not confirmed; refresh the planning data before retrying.");
    } finally { proposalPreparing.current.delete(storyId); setPreparingStories(new Set(proposalPreparing.current)); }
  }

  function dropTarget(data: Record<string, unknown> | undefined): ProposalTarget | null {
    if (data?.kind === "backlog") return { kind: "backlog" };
    return data?.kind === "sprint" && typeof data.projectId === "string" && typeof data.sprintId === "string"
      ? { kind: "sprint", projectId: data.projectId, sprintId: data.sprintId } : null;
  }
  function dragStart(event: DragStartEvent): void {
    const storyId = event.active.data.current?.storyId;
    if (typeof storyId !== "string" || !canDragStory(storyId)) return;
    const source = { storyId, scope: interactionScope }; draggedStoryRef.current = source; setDraggedStory(source); setProposalHover(null);
  }
  function dragOver(event: DragOverEvent): void {
    const source = draggedStoryRef.current, target = dropTarget(event.over?.data.current);
    setProposalHover(source !== null && source.scope === interactionScope && target !== null
      ? { target, valid: proposalEvidence(source.storyId, target) !== null } : null);
  }
  function dragEnd(event: DragEndEvent): void {
    const source = draggedStoryRef.current, target = dropTarget(event.over?.data.current);
    draggedStoryRef.current = null; setDraggedStory(null); setProposalHover(null);
    if (source !== null && source.scope === interactionScope && target !== null) void submitProposal(source.storyId, target);
  }
  function canDragStory(storyId: string): boolean {
    return proposalEvidence(storyId, { kind: "backlog" }) !== null || projects.some(project => project.sprints.some(sprint =>
      proposalEvidence(storyId, { kind: "sprint", projectId: project.id, sprintId: sprint.id }) !== null));
  }

  const days = dayjs(interval.endDate).diff(dayjs(interval.startDate), "day") + 1;
  const dates = Array.from({ length: days }, (_, index) =>
    dayjs(interval.startDate).add(index, "day"),
  );
  const selectionVisible = selection !== null &&
    (projectId === null || selection.scope.projectId === projectId) &&
    selection.sprint.startDate <= interval.endDate && selection.sprint.endDate >= interval.startDate;

  async function changeProject(value: string): Promise<void> {
    if (discovery === undefined || (value !== "" && !discovery.projectChoices.some(choice => choice.id === value))) return;
    const request = ++projectChangeSequence.current;
    const origin = interactionScope;
    const targetScope = { ...scope, projectId: value || null };
    const key = planningQueryKeys.calendar(targetScope);
    setProjectFeedback(null);
    setProjectPending(true);
    try {
      // Discovery makes a Project selectable, but the planning read independently
      // confirms the current Project and planning permissions before changing scope.
      const page = await readProtected(key, async () => confirmedCalendar(await lifecycle.readCalendar({
        actorId: context.actorId, sessionId: context.sessionId, workspaceId: context.workspaceId,
        startDate: targetScope.startDate, endDate: targetScope.endDate,
        ...(value !== "" ? { projectId: value } : {}),
      })));
      if (request !== projectChangeSequence.current || interactionScopeRef.current !== origin ||
          !sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, { ...context, projectId: value, sprintId: "" })) return;
      const latestDiscovery = binding?.coordinator.currentDiscovery(context);
      if (latestDiscovery === undefined || (value !== "" && !latestDiscovery.projectChoices.some(choice => choice.id === value))) return;
      const closed = await popupRef.current?.requestClose();
      const currentDiscovery = binding?.coordinator.currentDiscovery(context);
      if (closed === "stayed" || request !== projectChangeSequence.current || interactionScopeRef.current !== origin ||
          !sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, { ...context, projectId: value, sprintId: "" }) ||
          currentDiscovery === undefined || (value !== "" && !currentDiscovery.projectChoices.some(choice => choice.id === value))) return;
      queryClient.setQueryData<InfiniteData<PlanningCalendarPage, string | null>>(key, { pages: [page], pageParams: [null] });
      selectionGeneration.current += 1;
      draggedStoryRef.current = null; setDraggedStory(null); setProposalHover(null); setStoryMenu(null);
      datePreviewRef.current = null;
      setDatePreview(null);
      setProjectId(value || null);
      setInitiativeId(null); setInitiativeLabel(""); setEpicId(null);
      if (selectionRef.current !== null && value !== "" && selectionRef.current.scope.projectId !== value) {
        selectionRef.current = null; setSelection(null); setResolutionStatus(null);
      }
    } catch {
      if (request === projectChangeSequence.current && interactionScopeRef.current === origin &&
          sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, { ...context, projectId: value, sprintId: "" })) {
        setProjectFeedback("The selected Project is unavailable for planning.");
      }
    } finally {
      if (request === projectChangeSequence.current) setProjectPending(false);
    }
  }

  return (
    <DndContext sensors={sensors} collisionDetection={planningCollision} onDragStart={dragStart} onDragOver={dragOver} onDragEnd={dragEnd}
      onDragCancel={() => { draggedStoryRef.current = null; setDraggedStory(null); setProposalHover(null); }}>
    <Box component="section" aria-label="Plan" sx={{ p: 2, minWidth: 0 }}>
      <Stack spacing={2}>
        <Typography variant="h5" component="h1">Plan</Typography>
        <Box sx={workspaceToolbarSx}>
          <FormControl size="small" sx={{ flex: "1 1 240px", minWidth: 0, maxWidth: { md: 420 } }}>
            <InputLabel id="plan-project-label" shrink>Project</InputLabel>
            <Select labelId="plan-project-label" label="Project" value={projectId ?? ""} displayEmpty
              renderValue={(value) => value === "" ? "All Projects" : discovery?.projectChoices.find(choice => choice.id === value)?.label ?? value}
              disabled={discovery === undefined}
              onChange={(event: SelectChangeEvent<string>) => { void changeProject(event.target.value); }}>
              <MenuItem value="">All Projects</MenuItem>
              {discovery?.projectChoices.map((choice) => <MenuItem key={choice.id} value={choice.id}>{choice.label}</MenuItem>)}
            </Select>
          </FormControl>
          <Button variant="contained" sx={{ ml: { md: "auto" } }} disabled={creationChoices.length === 0 || calendar.isFetching || calendar.isError}
            onClick={() => {
              if (!createPending) {
                const startDate = dayjs(focus).format("YYYY-MM-DD");
                createForm.reset({ projectId: projectId !== null && creationChoices.some((choice) => choice.id === projectId) ? projectId : "",
                  name: "", goal: "", startDate, endDate: dayjs(startDate).add(13, "day").format("YYYY-MM-DD") });
                setSprintFeedback(null); setCreationConflict(false);
              }
              setCreateOpen(true);
            }}>Create Sprint</Button>
        </Box>
        {projectPending && <Typography variant="caption" role="status">Checking Project planning access…</Typography>}
        {projectFeedback !== null && <Alert severity="warning">{projectFeedback}</Alert>}
        {discovery === undefined && <Alert severity="info">Project choices are unavailable; the current Plan scope is retained.</Alert>}
        {sprintFeedback !== null && <Alert severity="warning">{sprintFeedback}</Alert>}
        {sprintConflict && !createOpen && editOrigin === null && transitionOrigin === null && selection !== null && (
          <Button disabled={details.isFetching || calendar.isFetching} onClick={() => {
            const selected = selection;
            const generation = selectionGeneration.current;
            void (async () => {
              let detailSucceeded = false;
              let calendarSucceeded = false;
              await explicitRead(planningQueryKeys.sprintDetails(selected.scope), async () => {
                detailSucceeded = (await details.refetch()).isSuccess;
              });
              await explicitRead(planningQueryKeys.calendar(scope), async () => {
                calendarSucceeded = (await calendar.refetch()).isSuccess;
              });
              if (selectionGeneration.current === generation && detailSucceeded && calendarSucceeded) {
                setSprintConflict(false);
                setSprintFeedback("Sprint details refreshed. Review them before trying again.");
              }
            })().catch(() => setSprintFeedback("Sprint details could not be refreshed."));
          }}>Refresh Sprint details</Button>
        )}
        {sprintMutation.operations.filter((operation) => operation.phase === "pending" || operation.phase === "uncertain").map((operation) => (
          <Alert key={operation.command.operationId} severity="info" action={operation.phase === "uncertain" ? (
            <Button color="inherit" disabled={recoveringSprint !== null} onClick={() => {
              if (recoveryPending.current) return;
              recoveryPending.current = true;
              setRecoveringSprint(operation.command.operationId);
              void sprintMutation.recoverOutcome(operation).catch(() => setSprintFeedback("The Sprint outcome remains uncertain."))
                .finally(() => { recoveryPending.current = false; setRecoveringSprint(null); });
            }}>Retry outcome</Button>
          ) : undefined}>{operation.command.operationKind}: {operation.phase === "pending" ? "Pending" : "Outcome uncertain"}</Alert>
        ))}
        <Dialog open={createOpen} onClose={() => setCreateOpen(false)} fullWidth maxWidth="sm">
          <Box component="form" onSubmit={createForm.handleSubmit(createSprint)}>
            <DialogTitle>Create Sprint</DialogTitle>
            <DialogContent><Stack spacing={2} sx={{ pt: 1 }}>
              <TextField required select label="Project" {...createForm.register("projectId", { required: true })}
                value={createProjectId} onChange={(event) => createForm.setValue("projectId", event.target.value, { shouldValidate: true })}>
                <MenuItem value="">Select a Project</MenuItem>
                {creationChoices.map((project) => <MenuItem key={project.id} value={project.id}>{project.name}</MenuItem>)}
              </TextField>
              <Typography variant="body2">Team: {createProjectId === "" ? "Select a Project" : createTeam.isFetching ? "Loading…" :
                createTeam.isError ? "Unavailable" : createTeam.data?.name ?? "No Team association"}</Typography>
              <TextField required label="Name" {...createForm.register("name", { required: true, validate: (value) => value.trim().length > 0 })}
                error={Boolean(createForm.formState.errors.name)} helperText={createForm.formState.errors.name ? "Enter a Sprint name." : undefined} />
              <TextField label="Goal" {...createForm.register("goal")} />
              <TextField required label="Start" type="date" InputLabelProps={{ shrink: true }} {...createForm.register("startDate", { required: true,
                validate: (value) => dayjs(value).isValid() && dayjs(value).format("YYYY-MM-DD") === value && value <= createForm.getValues("endDate") })}
                error={Boolean(createForm.formState.errors.startDate)} helperText={createForm.formState.errors.startDate ? "Enter a valid date on or before the end date." : undefined} />
              <TextField required label="End" type="date" InputLabelProps={{ shrink: true }} {...createForm.register("endDate", { required: true,
                validate: (value) => dayjs(value).isValid() && dayjs(value).format("YYYY-MM-DD") === value && value >= createForm.getValues("startDate") })}
                error={Boolean(createForm.formState.errors.endDate)} helperText={createForm.formState.errors.endDate ? "Enter a valid date on or after the start date." : undefined} />
              <Typography variant="body2">Initial point capacity: 30</Typography>
              {sprintFeedback !== null && <Alert severity="warning">{sprintFeedback}</Alert>}
              {creationConflict && <Button disabled={preparingCreation} onClick={() => {
                if (createPreparing.current || binding === null || binding === undefined) return;
                const project = createForm.getValues("projectId");
                createPreparing.current = true; setPreparingCreation(true);
                void (async () => {
                  try {
                    await binding.coordinator.discover();
                    let calendarSucceeded = false;
                    await explicitRead(planningQueryKeys.calendar(scope), async () => {
                      calendarSucceeded = (await calendar.refetch()).isSuccess;
                    });
                    const team = await createTeam.refetch();
                    if (!calendarSucceeded || !team.isSuccess || createForm.getValues("projectId") !== project ||
                        !sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, { ...context, projectId: project, sprintId: "" })) {
                      throw new Error("Project or Team could not be refreshed.");
                    }
                    setCreationConflict(false);
                    setSprintFeedback("Project and Team refreshed. Review your draft before creating the Sprint.");
                  } catch { setSprintFeedback("Project or Team could not be refreshed. Your draft is retained."); }
                  finally { createPreparing.current = false; setPreparingCreation(false); }
                })();
              }}>Refresh Project and Team</Button>}
              {sprintMutation.operations.filter(operation => operation.phase === "uncertain" &&
                operation.command.operationKind === "sprint.create").map(operation => (
                <Button key={operation.command.operationId} disabled={recoveringSprint !== null} onClick={() => {
                  if (recoveryPending.current) return;
                  recoveryPending.current = true; setRecoveringSprint(operation.command.operationId);
                  void sprintMutation.recoverOutcome(operation).then(() => {
                    const recovered = sprintMutation.operations.find(item => item.command.operationId === operation.command.operationId);
                    setSprintFeedback(recovered?.phase === "confirmed" ? null : "The Sprint creation was rejected.");
                  }).catch(() => setSprintFeedback("The Sprint outcome remains uncertain."))
                    .finally(() => { recoveryPending.current = false; setRecoveringSprint(null); });
                }}>Retry outcome</Button>
              ))}
            </Stack></DialogContent>
            <DialogActions><Button onClick={() => setCreateOpen(false)}>Close</Button>
              <Button type="submit" disabled={createPending || creationConflict || preparingCreation || !creationChoices.some(choice => choice.id === createProjectId) || createTeam.data == null || createTeam.isFetching || createTeam.isError || calendar.isFetching || calendar.isError}>Create</Button>
            </DialogActions>
          </Box>
        </Dialog>

        <Stack
          direction={{ xs: "column", md: "row" }}
          spacing={2}
          alignItems="stretch"
        >
          <Box
            component="aside"
            aria-label="Available Stories"
            sx={{ width: { xs: "100%", md: 280 }, flexShrink: 0, overflow: "auto" }}
          >
            <Stack spacing={1}>
              <Typography variant="h6">Available Stories</Typography>
              <FormControl size="small" fullWidth>
                <InputLabel id="plan-initiative-label" shrink>Initiative</InputLabel>
                <Select
                  labelId="plan-initiative-label"
                  label="Initiative"
                  value={initiativeId ?? ""}
                  displayEmpty
                  renderValue={(value) => value === "" ? "All initiatives" : initiatives.find(({ item }) => item.id === value)?.item.title ?? (initiativeLabel || value)}
                  onChange={(event: SelectChangeEvent<string>) => {
                    const value = event.target.value;
                    if (
                      value === "" ||
                      initiatives.some(({ item }) => item.id === value)
                    ) {
                      setInitiativeId(value === "" ? null : value);
                      setInitiativeLabel(initiatives.find(({ item }) => item.id === value)?.item.title ?? value);
                      setEpicId(null);
                    }
                  }}
                >
                  <MenuItem value="">All initiatives</MenuItem>
                  {initiativeId !== null && !initiatives.some(({ item }) => item.id === initiativeId) &&
                    <MenuItem value={initiativeId}>{initiativeLabel || initiativeId}</MenuItem>}
                  {initiatives.map(({ item }) => (
                    <MenuItem key={item.id} value={item.id}>
                      {item.title ?? item.id}
                    </MenuItem>
                  ))}
                </Select>
              </FormControl>
              <TextField
                size="small"
                label="Search Story titles"
                value={search}
                onChange={(event: React.ChangeEvent<HTMLInputElement>) =>
                  setSearch(event.target.value)
                }
              />
              {searchTerm !== "" && <Typography variant="caption">Search filters loaded Stories; expand Epics to check more.</Typography>}
              <ReadFeedback
                subject="available work"
                fetching={work.isFetching}
                error={work.isError ? work.error : null}
                hasData={work.data !== undefined}
                retry={() => {
                  if (work.isFetchNextPageError) void work.fetchNextPage();
                  else void work.refetch();
                }}
              />
              {!workDenied && work.data?.pages.some((page) => !page.complete) && (
                <Typography variant="caption">Available work results are incomplete.</Typography>
              )}
              {work.data !== undefined && !workDenied && visibleEpics.length === 0 && (
                <Typography variant="body2">
                  {work.hasNextPage
                    ? "No matching Epics among loaded items. More results are available."
                    : "No matching Epics."}
                </Typography>
              )}
              {visibleEpics.map(({ item }) => (
                <Box key={item.id} sx={{ border: 1, borderColor: "divider", p: 1 }}>
                  <Button
                    fullWidth
                    sx={{ justifyContent: "flex-start" }}
                    aria-expanded={epicId === item.id}
                    onClick={() => setEpicId((current) => current === item.id ? null : item.id)}
                  >
                    {item.title ?? item.id}
                  </Button>
                  {epicId === item.id && (
                    <Stack spacing={1} sx={{ mt: 1 }}>
                      <ReadFeedback
                        subject="Epic Stories"
                        fetching={stories.isFetching}
                        error={stories.isError ? stories.error : null}
                        hasData={stories.data !== undefined}
                        retry={() => {
                          if (stories.isFetchNextPageError) void stories.fetchNextPage();
                          else void stories.refetch();
                        }}
                      />
                      {!storiesDenied && stories.data?.pages.some((page) => !page.complete) && (
                        <Typography variant="caption">Story results are incomplete.</Typography>
                      )}
                      <PlanningBacklogDrop feedback={proposalHover?.target.kind === "backlog"
                        ? proposalHover.valid ? "valid" : "invalid" : null} />
                      {proposalHover !== null && <Typography variant="caption" role="status">{proposalHover.valid ? "Proposal target available" : "Proposal target unavailable"}</Typography>}
                      {visibleStories.map((entry) => {
                        const { item: story, proposal } = entry;
                        return <PlanningStoryCard key={story.id} entry={entry} enabled={!preparingStories.has(story.id) && canDragStory(story.id)}>
                          <Button size="small" disabled={inspectingStories.has(story.id) || !canRequestInspection(story.id)}
                            onClick={() => void inspectFromCard(story.id)}>
                            {story.workKey !== undefined && `${story.workKey} · `}
                            {story.title ?? story.id}
                          </Button>
                          <Button size="small" aria-label={`Actions for ${story.title ?? story.id}`}
                            onClick={event => { event.stopPropagation(); setStoryMenu({ storyId: story.id, anchor: event.currentTarget }); }}>Actions</Button>
                          {proposalGuardStatus(proposalLedger, context.workspaceId, story.id) !== null && (
                            <Typography variant="caption" display="block">
                              {proposalGuardStatus(proposalLedger, context.workspaceId, story.id) === "pending"
                                ? "Proposal pending" : "Proposal outcome uncertain"}
                            </Typography>
                          )}
                          {proposalGuardStatus(proposalLedger, context.workspaceId, story.id) === "uncertain" && (
                            <Button size="small" disabled={proposalMutation === null} onClick={() => {
                              const submission = proposalMutation?.getSubmission(context.workspaceId, story.id);
                              if (submission === null || submission === undefined) return;
                              void proposalMutation?.recover(submission).catch(() => setSprintFeedback("The proposal outcome remains uncertain."));
                            }}>Retry proposal outcome</Button>
                          )}
                          {proposal !== undefined && proposal !== null && (
                            <Typography variant="caption">
                              Proposed: Project {proposal.projectId}, Sprint {proposal.sprintId} ·{" "}
                              {proposal.eligible === null ? "Eligibility unavailable" :
                                proposal.eligible ? "Eligible" : "Ineligible"}
                            </Typography>
                          )}
                          {story.derivedTaskPoints !== undefined && (
                            <Typography variant="caption" display="block">
                              Task points:{" "}
                              {story.derivedTaskPoints.points === null
                                ? "Unavailable"
                                : story.derivedTaskPoints.points}
                              {" · "}{story.derivedTaskPoints.unestimatedTaskCount} unestimated
                              {" · "}
                              {story.derivedTaskPoints.complete ? "Complete" : "Incomplete"}
                            </Typography>
                          )}
                        </PlanningStoryCard>;
                      })}
                      {stories.data !== undefined && !storiesDenied && visibleStories.length === 0 && (
                        <Typography variant="body2">
                          {stories.hasNextPage
                            ? "No matching Stories among loaded items. More results are available."
                            : "No matching Stories."}
                        </Typography>
                      )}
                      {stories.hasNextPage && (
                        <Button
                          disabled={stories.isFetchingNextPage}
                          onClick={() => void stories.fetchNextPage()}
                        >
                          {stories.isFetchingNextPage ? "Loading Stories…" : "More Stories"}
                        </Button>
                      )}
                    </Stack>
                  )}
                </Box>
              ))}
              {work.hasNextPage && (
                <Button
                  disabled={work.isFetchingNextPage}
                  onClick={() => void work.fetchNextPage()}
                >
                  {work.isFetchingNextPage ? "Loading Epics…" : "More Epics"}
                </Button>
              )}
              {(work.hasNextPage || stories.hasNextPage) && (
                <Typography variant="caption">Results are partial.</Typography>
              )}
            </Stack>
          </Box>

          <Box sx={{ flex: "1 1 0", minWidth: 0 }}>
            <Stack spacing={1}>
              <Stack direction="row" spacing={1} alignItems="center" flexWrap="wrap">
                <Button onClick={() => shiftInterval(-1)}>Previous</Button>
                <Button onClick={today}>Today</Button>
                <Button onClick={() => shiftInterval(1)}>Next</Button>
                <FormControl size="small" sx={{ minWidth: 120 }}>
                  <InputLabel id="plan-scale-label">Scale</InputLabel>
                  <Select
                    labelId="plan-scale-label"
                    label="Scale"
                    value={scale}
                    onChange={changeScale}
                  >
                    <MenuItem value="Quarter">Quarter</MenuItem>
                    <MenuItem value="Year">Year</MenuItem>
                  </Select>
                </FormControl>
                <Typography>
                  {interval.startDate} – {interval.endDate}
                </Typography>
              </Stack>
              <ReadFeedback
                subject="calendar"
                fetching={calendar.isFetching}
                error={calendar.isError ? calendar.error : null}
                hasData={calendar.data !== undefined}
                retry={() => {
                  void explicitRead(planningQueryKeys.calendar(scope), () =>
                    calendar.isFetchNextPageError ? calendar.fetchNextPage() : calendar.refetch());
                }}
              />
              {gridReady && (
                <Box
                  ref={viewportRef}
                  aria-label="Sprint calendar"
                  sx={{ overflowX: "auto", border: 1, borderColor: "divider" }}
                >
                  <Box sx={{ width: PROJECT_WIDTH + days * DAY_WIDTH }}>
                    <Box sx={{ display: "flex", height: 36 }}>
                      <Box sx={{ width: PROJECT_WIDTH, flexShrink: 0, p: 1 }}>
                        Project
                      </Box>
                      {dates.map((date) => (
                        <Box
                          key={date.format("YYYY-MM-DD")}
                          title={date.format("YYYY-MM-DD")}
                          sx={{
                            width: DAY_WIDTH,
                            flexShrink: 0,
                            textAlign: "center",
                            borderLeft: 1,
                            borderColor: "divider",
                            fontSize: 11,
                          }}
                        >
                          {date.format("D")}
                        </Box>
                      ))}
                    </Box>
                    {projects.map((project) => {
                      const lane = [...project.sprints].sort(compareSprints);
                      const visibleLane = lane.flatMap((sprint) => {
                        const preview = datePreview?.summary.projectId === sprint.projectId && datePreview.summary.sprintId === sprint.id ? datePreview : null;
                        const visualStart = preview?.field === "startDate" ? preview.value : sprint.startDate;
                        const visualEnd = preview?.field === "endDate" ? preview.value : sprint.endDate;
                        return visualEnd < interval.startDate || visualStart > interval.endDate
                          ? [] : [{ sprint, preview, visualStart, visualEnd }];
                      }).sort((left, right) => left.visualStart.localeCompare(right.visualStart) || compareSprints(left.sprint, right.sprint));
                      const trackEnds: string[] = [];
                      const placed = visibleLane.map((entry) => {
                        let track = trackEnds.findIndex((end) => end < entry.visualStart);
                        if (track < 0) track = trackEnds.length;
                        trackEnds[track] = entry.visualEnd;
                        return { ...entry, track };
                      });
                      return (
                        <Box
                          key={project.id}
                          sx={{ display: "flex", minHeight: Math.max(58, 16 + 40 + Math.max(0, trackEnds.length - 1) * SPRINT_TRACK_SPACING), borderTop: 1, borderColor: "divider" }}
                        >
                          <Box sx={{ width: PROJECT_WIDTH, flexShrink: 0, p: 1 }}>
                            {project.name}
                          </Box>
                          <Box sx={{ position: "relative", width: days * DAY_WIDTH }}>
                            {placed.map(({ sprint, preview, visualStart, visualEnd, track }) => {
                              const start =
                                visualStart < interval.startDate
                                  ? interval.startDate
                                  : visualStart;
                              const end =
                                visualEnd > interval.endDate
                                  ? interval.endDate
                                  : visualEnd;
                              const left = dayjs(start).diff(dayjs(interval.startDate), "day");
                              const width = dayjs(end).diff(dayjs(start), "day") + 1;
                              const key = JSON.stringify([sprint.projectId, sprint.id]);
                              const selected =
                                selection?.scope.projectId === sprint.projectId &&
                                selection.scope.sprintId === sprint.id;
                              const handleSummary = selected && currentSummary?.revision === sprint.revision &&
                                currentSummary.projectId === sprint.projectId && currentSummary.sprintId === sprint.id &&
                                (currentSummary.state === "draft" || currentSummary.state === "planned") ? currentSummary : null;
                              return (<React.Fragment key={key}>
                                <PlanningSprintDrop sprint={sprint} left={left * DAY_WIDTH} width={width * DAY_WIDTH}
                                  top={SPRINT_TRACK_TOP + track * SPRINT_TRACK_SPACING}
                                  feedback={proposalHover?.target.kind === "sprint" && proposalHover.target.projectId === sprint.projectId &&
                                    proposalHover.target.sprintId === sprint.id ? proposalHover.valid ? "valid" : "invalid" : null}>
                                <Button
                                  ref={(node) => {
                                    if (node === null) barRefs.current.delete(key);
                                    else barRefs.current.set(key, node);
                                  }}
                                  variant="contained"
                                  aria-pressed={selected}
                                  title={`${sprint.name}: ${visualStart} – ${visualEnd} (${preview ? "unsubmitted preview" : sprint.state})`}
                                  onClick={() => selectSprint(sprint)}
                                  onKeyDown={(event) => onBarKeyDown(event, sprint, lane)}
                                  sx={{
                                    position: "absolute",
                                    left: 0,
                                    width: "100%",
                                    minWidth: 0,
                                    top: 0,
                                    height: 40,
                                    overflow: "hidden",
                                    whiteSpace: "nowrap",
                                    bgcolor: sprintColors[sprint.state],
                                    outline: selected ? "3px solid currentColor" : undefined,
                                  }}
                                >
                                  {sprint.name}
                                </Button>
                                </PlanningSprintDrop>
                                {handleSummary !== null && (["startDate", "endDate"] as const).map((field) => {
                                  const unclipped = field === "startDate" ? sprint.startDate >= interval.startDate : sprint.endDate <= interval.endDate;
                                  if (!unclipped || !sprintAllowed(handleSummary, "sprint_create") || !sprintAllowed(handleSummary, "sprint_create", field)) return null;
                                  return <Button key={field} aria-label={`${field === "startDate" ? "Start" : "End"} date for ${sprint.name}`}
                                    disabled={preparingSprint || sprintBlocked(handleSummary) || draggedStory !== null}
                                    onPointerDown={(event) => beginDatePreview(event, handleSummary, field)}
                                    onPointerMove={moveDatePreview}
                                    onPointerUp={(event) => endDatePreview(event, true)}
                                    onPointerCancel={(event) => endDatePreview(event, false)}
                                    onKeyDown={(event) => {
                                      if (event.key === "Escape") { datePreviewRef.current = null; setDatePreview(null); return; }
                                      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
                                      event.preventDefault(); event.stopPropagation();
                                      const amount = (event.key === "ArrowLeft" ? -1 : 1) * (event.shiftKey ? 7 : 1);
                                      void submitBoundary(handleSummary, field, dayjs(handleSummary[field]).add(amount, "day").format("YYYY-MM-DD"));
                                    }}
                                    sx={{ position: "absolute", left: (field === "startDate" ? left : left + width) * DAY_WIDTH - 4,
                                      minWidth: 8, width: 8, p: 0, top: SPRINT_TRACK_TOP + track * SPRINT_TRACK_SPACING, height: 40, zIndex: 2, bgcolor: "background.paper", touchAction: "none" }} />;
                                })}
                              </React.Fragment>);
                            })}
                          </Box>
                        </Box>
                      );
                    })}
                  </Box>
                </Box>
              )}
              {gridReady && projects.length === 0 && (
                <Typography>No Projects in this calendar interval.</Typography>
              )}
              {calendar.hasNextPage && (
                <Stack direction="row" alignItems="center" spacing={1}>
                  <Button
                    disabled={calendar.isFetchingNextPage}
                    onClick={() => void explicitRead(planningQueryKeys.calendar(scope), () => calendar.fetchNextPage())}
                  >
                    {calendar.isFetchingNextPage ? "Loading Projects…" : "More Projects"}
                  </Button>
                  <Typography variant="caption">Calendar results are partial.</Typography>
                </Stack>
              )}
              <Typography variant="caption">
                Draft: gray · Planned: blue · Active: amber · Completed: green · Cancelled: purple
              </Typography>
            </Stack>
          </Box>
        </Stack>

        {selectionVisible && selection !== null && (
          <Box component="section" aria-label="Selected Sprint details">
            <Stack spacing={1}>
              <Typography variant="h6">{selection.sprint.name}</Typography>
              {lifecycleConfirmation?.projectId === selection.scope.projectId && lifecycleConfirmation.sprintId === selection.scope.sprintId && (
                <Alert severity="success">Sprint transition confirmed: {lifecycleConfirmation.state}.</Alert>
              )}
              <ReadFeedback
                subject="Sprint details"
                fetching={details.isFetching}
                error={details.isError ? details.error : null}
                hasData={details.data !== undefined}
                retry={() => { if (selection !== null) void explicitRead(planningQueryKeys.sprintDetails(selection.scope), () => details.refetch()); }}
              />
              {details.data !== undefined && !detailsDenied && (
                <>
                  <Typography>
                    Project: {details.data.projectName ?? details.data.summary.projectId}
                    {details.data.summary.teamId !== undefined && <> {" · "}Team: {details.data.summary.teamId}</>}
                  </Typography>
                  {(details.data.summary.startDate !== undefined || details.data.summary.endDate !== undefined ||
                    details.data.summary.state !== undefined || details.data.summary.revision !== undefined) && (
                    <Typography>
                      {details.data.summary.startDate !== undefined && <>Start: {details.data.summary.startDate} </>}
                      {details.data.summary.endDate !== undefined && <>End: {details.data.summary.endDate} </>}
                      {details.data.summary.state !== undefined && <>{details.data.summary.state} </>}
                      {details.data.summary.revision !== undefined && <>Revision {details.data.summary.revision}</>}
                    </Typography>
                  )}
                  {details.data.goal !== undefined && (
                    <Typography>Goal: {details.data.goal}</Typography>
                  )}
                  {details.data.startReady !== undefined && (
                    <Typography>
                      Start readiness: {details.data.startReady ? "Ready" : "Not ready"}
                    </Typography>
                  )}
                  <CapacitySummary summary={details.data.summary} />
                  {displayedCapacityTarget !== null && <Button sx={{ alignSelf: "flex-start" }}
                    disabled={!(capacityDraft?.target.projectId === displayedCapacityTarget.projectId &&
                      capacityDraft.target.sprintId === displayedCapacityTarget.sprintId) &&
                      (preparingSprint || sprintBlocked(displayedCapacityTarget) || !capacityAllowed(displayedCapacityTarget))}
                    onClick={() => openCapacity(displayedCapacityTarget)}>Edit point capacity</Button>}
                  {(currentSummary !== null || lifecycleTarget !== null) && (
                    <Stack direction="row" spacing={1} flexWrap="wrap">
                      {currentSummary !== null && <Button disabled={preparingSprint || sprintBlocked(currentSummary) ||
                        !["draft", "planned"].includes(currentSummary.state) || !sprintAllowed(currentSummary, "sprint_create")}
                        onClick={() => {
                          editForm.reset({ name: currentSummary.name, goal: details.data?.goal ?? "",
                            startDate: currentSummary.startDate, endDate: currentSummary.endDate });
                          setSprintFeedback(null); setSprintConflict(false);
                          setEditOrigin({ summary: currentSummary, goal: details.data?.goal ?? "" });
                        }}>Edit Sprint</Button>}
                      {lifecycleTarget !== null && ([
                        ...(lifecycleTarget.state === "draft" ? ["planned", "cancelled"] as const : []),
                        ...(lifecycleTarget.state === "planned" ? ["active", "cancelled"] as const : []),
                        ...(lifecycleTarget.state === "active" ? ["completed", "cancelled"] as const : []),
                      ]).map((targetState) => {
                        const action = targetState === "planned" ? "sprint_create" : targetState === "active" ? "sprint_start" : "sprint_complete";
                        return <Button key={targetState} disabled={preparingSprint || sprintBlocked(lifecycleTarget) || !sprintAllowed(lifecycleTarget, action) ||
                          (targetState === "active" && details.data?.startReady !== true)}
                          onClick={() => { setSprintFeedback(null); setSprintConflict(false); setTransitionOrigin({ summary: lifecycleTarget, targetState }); }}>{lifecycleLabels[targetState]}</Button>;
                      })}
                    </Stack>
                  )}
                </>
              )}
              <Typography variant="subtitle1">Scheduled capacity</Typography>
              <ReadFeedback
                subject="scheduled capacity"
                fetching={scheduled.isFetching}
                error={scheduled.isError ? scheduled.error : null}
                hasData={scheduled.data !== undefined}
                retry={() => void scheduled.refetch()}
              />
              {scheduled.data !== undefined && !scheduledDenied && (
                <>
                  <Typography>
                    Scheduled hours:{" "}
                    {scheduled.data.projectScheduledHours === null ? "Unavailable" : scheduled.data.projectScheduledHours}
                  </Typography>
                  {scheduled.data.unresolvedInputs.map((input) => (
                    <Typography key={input} variant="body2">
                      Unresolved: {input}
                    </Typography>
                  ))}
                </>
              )}
              <Typography variant="subtitle1">Frozen commitment</Typography>
              <ReadFeedback
                subject="Sprint history"
                fetching={history.isFetching}
                error={history.isError ? history.error : null}
                hasData={history.data !== undefined}
                retry={() => { if (selection !== null) void explicitRead(planningQueryKeys.history(selection.scope), () => history.refetch()); }}
              />
              {history.data !== undefined && !historyDenied && (
                <Stack spacing={0.5}>
                  {history.data.availability === "unavailable" ? <Typography>Baseline unavailable.</Typography> : (
                    <>
                      <Typography>
                        Baseline: {history.data.id ?? "Not disclosed"}
                        {" · "}Captured: {history.data.capturedAtUtc ?? "Not disclosed"}
                        {" · "}{history.data.complete ? "Complete" : "Incomplete"}
                      </Typography>
                      {history.data.summary !== undefined && (
                        <Typography variant="body2">
                          {history.data.summary.taskCount !== undefined && <>Tasks: {history.data.summary.taskCount ?? "Unavailable"} </>}
                          {history.data.summary.points !== undefined && <>Points: {history.data.summary.points ?? "Unavailable"}</>}
                        </Typography>
                      )}
                    </>
                  )}
                  {history.data.tasks.map((task, index) => (
                    <Typography key={task.taskId ?? index} variant="body2">
                      Task: {task.taskId ?? "Not disclosed"}
                      {" · "}Points: {task.storyPoints ?? "Not disclosed"}
                      {" · "}Owner: {task.ownerId ?? "Not disclosed"}
                    </Typography>
                  ))}
                </Stack>
              )}
              {resolutionStatus === "pending" && (
                <Typography variant="body2">Resolving delivery context…</Typography>
              )}
              {resolutionStatus !== null &&
                resolutionStatus !== "pending" &&
                resolutionStatus !== "confirmed" && (
                  <Alert
                    severity={resolutionStatus === "denied" ? "error" : "warning"}
                    action={
                      <Button
                        color="inherit"
                        size="small"
                        onClick={() => {
                          const current = selectionRef.current;
                          if (current !== null) {
                            setResolutionStatus("pending");
                            void resolveDelivery(current);
                          }
                        }}
                      >
                        Retry
                      </Button>
                    }
                  >
                    Delivery context{" "}
                    {resolutionStatus === "denied"
                      ? "was denied"
                      : resolutionStatus === "unavailable"
                        ? "is unavailable"
                        : "could not be resolved"}
                    . The planning selection is retained.
                  </Alert>
                )}
            </Stack>
          </Box>
        )}
        <Menu open={storyMenu !== null} anchorEl={storyMenu?.anchor ?? null} onClose={() => setStoryMenu(null)}>
          {inspection.isFetching && <MenuItem disabled>Loading Story inspection…</MenuItem>}
          {inspection.isError && <MenuItem disabled>{failureKind(inspection.error) === "denied" ? "Story inspection denied" : "Story inspection unavailable"}</MenuItem>}
          <MenuItem disabled={storyMenu === null || !canInspectStory(storyMenu.storyId)}
            onClick={() => { if (storyMenu !== null) inspectStory(storyMenu.storyId); }}>Inspect Story</MenuItem>
          {storyMenu !== null && projects.flatMap(project => project.sprints.map(sprint => {
            const target: ProposalTarget = { kind: "sprint", projectId: project.id, sprintId: sprint.id };
            return <MenuItem key={JSON.stringify([project.id, sprint.id])}
              disabled={proposalEvidence(storyMenu.storyId, target) === null}
              onClick={() => { const id = storyMenu.storyId; setStoryMenu(null); void submitProposal(id, target); }}>
              Propose to {project.name} · {sprint.name}
            </MenuItem>;
          }))}
          <MenuItem disabled={storyMenu === null || proposalEvidence(storyMenu.storyId, { kind: "backlog" }) === null}
            onClick={() => { if (storyMenu === null) return; const id = storyMenu.storyId; setStoryMenu(null); void submitProposal(id, { kind: "backlog" }); }}>
            Remove proposal
          </MenuItem>
        </Menu>
        <Dialog open={capacityOpen && capacityDraft !== null} onClose={() => setCapacityOpen(false)} fullWidth maxWidth="sm"
          aria-labelledby="plan-capacity-title">
          <DialogTitle id="plan-capacity-title">Edit point capacity</DialogTitle>
          {capacityDraft !== null && <>
            <DialogContent><Stack spacing={2} sx={{ pt: 1 }}>
              <Typography>Project {capacityDraft.target.projectId} · Sprint {capacityDraft.target.sprintId} · Revision {capacityDraft.target.revision}</Typography>
              <Typography variant="body2">Point capacity is advisory; scheduled hours and committed work remain separate.</Typography>
              {sprintFeedback !== null && <Alert severity="warning">{sprintFeedback}</Alert>}
              {!currentSprint(capacityDraft.target) && <Alert severity="warning">This draft belongs to a different or changed Sprint. Its value is retained.</Alert>}
              {capacityConflict && selection !== null && selection.scope.projectId === capacityDraft.target.projectId &&
                selection.scope.sprintId === capacityDraft.target.sprintId && (
                  <Button disabled={preparingSprint || details.isFetching} onClick={() => {
                    const selected = selection;
                    const origin = capacityDraft.target;
                    const generation = selectionGeneration.current;
                    void explicitRead(planningQueryKeys.sprintDetails(selected.scope), async () => {
                      const result = await details.refetch();
                      const draft = capacityDraftRef.current;
                      if (selectionGeneration.current !== generation || draft === null ||
                          draft.target.projectId !== origin.projectId || draft.target.sprintId !== origin.sprintId ||
                          draft.target.revision !== origin.revision) return;
                      if (result.isSuccess) {
                        setCapacityConflict(false);
                        setSprintFeedback("Sprint details refreshed. Review the updated revision before saving.");
                      } else {
                        setSprintFeedback("Sprint details could not be refreshed. The draft is retained.");
                      }
                    });
                  }}>Refresh Sprint details</Button>
                )}
              <TextField label="Point capacity" type="number" value={capacityDraft.value} inputProps={{ min: 0, step: "any" }}
                onChange={event => setCapacityDraft(current => current === null ? null : { ...current, value: event.target.value })}
                error={capacityDraft.value.trim() !== "" && (!Number.isFinite(Number(capacityDraft.value)) || Number(capacityDraft.value) < 0)}
                helperText="Enter a nonnegative number." />
              {capacityTarget !== null && capacityTarget.projectId === capacityDraft.target.projectId &&
                capacityTarget.sprintId === capacityDraft.target.sprintId && capacityTarget.revision !== capacityDraft.target.revision &&
                <Button disabled={capacityConflict || preparingSprint || sprintBlocked(capacityTarget) || !capacityAllowed(capacityTarget)}
                  onClick={() => setCapacityDraft(current => current === null ? null : { ...current, target: capacityTarget, generation: selectionGeneration.current })}>
                  Use the updated Sprint revision</Button>}
              {sprintMutation.operations.filter(operation => operation.command.envelope.operationKind === "sprint.capacity" &&
                operation.command.envelope.scope.projectId === capacityDraft.target.projectId &&
                operation.command.envelope.scope.sprintId === capacityDraft.target.sprintId && operation.phase === "uncertain").map(operation =>
                <Button key={operation.command.operationId} disabled={recoveryPending.current} onClick={() => {
                  if (recoveryPending.current) return;
                  recoveryPending.current = true; setRecoveringSprint(operation.command.operationId);
                  void sprintMutation.recoverOutcome(operation).catch(() => setSprintFeedback("The point-capacity outcome remains uncertain."))
                    .finally(() => { recoveryPending.current = false; setRecoveringSprint(null); });
                }}>{recoveringSprint === operation.command.operationId ? "Checking…" : "Check original outcome"}</Button>)}
            </Stack></DialogContent>
            <DialogActions><Button onClick={() => setCapacityOpen(false)}>Close</Button>
              <Button disabled={preparingSprint || sprintBlocked(capacityDraft.target)} onClick={() => { setCapacityDraft(null); setCapacityOpen(false); setCapacityConflict(false); }}>Discard</Button>
              <Button disabled={capacityConflict || preparingSprint || sprintBlocked(capacityDraft.target) || !capacityAllowed(capacityDraft.target) || capacityDraft.value.trim() === "" ||
                !Number.isFinite(Number(capacityDraft.value)) || Number(capacityDraft.value) < 0 ||
                (capacitySummary?.pointCapacity != null && currentSprint(capacityDraft.target) && Number(capacityDraft.value) === capacitySummary.pointCapacity)}
                onClick={() => void savePointCapacity()}>Save</Button></DialogActions>
          </>}
        </Dialog>
        <Dialog open={editOrigin !== null} onClose={() => setEditOrigin(null)} fullWidth maxWidth="sm">
          <Box component="form" onSubmit={editForm.handleSubmit(editSprint)}>
            <DialogTitle>Edit Sprint</DialogTitle>
            <DialogContent><Stack spacing={2} sx={{ pt: 1 }}>
              {(["name", "goal", "startDate", "endDate"] as const).map((field) => (
                <TextField key={field} label={{ name: "Name", goal: "Goal", startDate: "Start", endDate: "End" }[field]}
                  type={field === "startDate" || field === "endDate" ? "date" : "text"}
                  InputLabelProps={{ shrink: true }} disabled={editOrigin === null || !sprintAllowed(editOrigin.summary, "sprint_create", field) ||
                    (field === "goal" && details.data?.goal === undefined)}
                  {...editForm.register(field, { validate: (value) => field === "name" ? value.trim().length > 0 :
                    field === "startDate" || field === "endDate" ? dayjs(value).isValid() && dayjs(value).format("YYYY-MM-DD") === value : true })}
                  error={Boolean(editForm.formState.errors[field])} helperText={editForm.formState.errors[field] ?
                    field === "name" ? "Enter a Sprint name." : "Enter a valid date." : undefined} />
              ))}
              {sprintFeedback !== null && <Alert severity="warning">{sprintFeedback}</Alert>}
              {sprintConflict && editOrigin !== null && selection !== null && (
                <Button onClick={() => {
                  const origin = editOrigin;
                  const selected = selection;
                  const generation = selectionGeneration.current;
                  if (selected.scope.projectId !== origin.summary.projectId || selected.scope.sprintId !== origin.summary.sprintId) return;
                  void explicitRead(planningQueryKeys.sprintDetails(selected.scope), async () => {
                    const result = await details.refetch();
                    const fresh = result.data === undefined ? null : editableSprint(result.data.summary);
                    if (!result.isSuccess || fresh === null || selectionGeneration.current !== generation) return;
                    const values = editForm.getValues();
                    editForm.reset({ name: values.name === origin.summary.name ? fresh.name : values.name,
                      goal: values.goal === origin.goal ? result.data?.goal ?? "" : values.goal,
                      startDate: values.startDate === origin.summary.startDate ? fresh.startDate : values.startDate,
                      endDate: values.endDate === origin.summary.endDate ? fresh.endDate : values.endDate });
                    setEditOrigin({ summary: fresh, goal: result.data?.goal ?? "" });
                    setSprintConflict(false);
                    setSprintFeedback("Sprint details refreshed. Review your draft before saving.");
                  });
                }}>Refresh Sprint details</Button>
              )}
              {editOrigin !== null && sprintMutation.operations.filter(operation => operation.phase === "uncertain" &&
                operation.command.envelope.operationKind === "sprint.edit" &&
                operation.command.envelope.scope.projectId === editOrigin.summary.projectId &&
                operation.command.envelope.scope.sprintId === editOrigin.summary.sprintId).map(operation => (
                <Button key={operation.command.operationId} disabled={recoveringSprint !== null} onClick={() => {
                  if (recoveryPending.current) return;
                  const origin = editOrigin;
                  const generation = selectionGeneration.current;
                  recoveryPending.current = true; setRecoveringSprint(operation.command.operationId);
                  void sprintMutation.recoverOutcome(operation).then(() => {
                    const recovered = sprintMutation.operations.find(item => item.command.operationId === operation.command.operationId);
                    if (selectionGeneration.current !== generation) return;
                    if (recovered?.phase !== "confirmed") { setSprintFeedback("The Sprint change was rejected."); return; }
                    const intent: Partial<EditValues> = operation.command.envelope.operationKind === "sprint.edit" ? operation.command.envelope.intent : {};
                    const values = editForm.getValues();
                    if ((["name", "goal", "startDate", "endDate"] as const).every(field =>
                      values[field] === (intent[field] ?? (field === "goal" ? origin.goal : origin.summary[field])))) {
                      setEditOrigin(null);
                    }
                    setSprintFeedback("Sprint edit confirmed.");
                  }).catch(() => setSprintFeedback("The Sprint outcome remains uncertain."))
                    .finally(() => { recoveryPending.current = false; setRecoveringSprint(null); });
                }}>Retry outcome</Button>
              ))}
            </Stack></DialogContent>
            <DialogActions><Button onClick={() => setEditOrigin(null)}>Close</Button>
              <Button type="submit" disabled={editOrigin === null || sprintConflict || preparingSprint || sprintBlocked(editOrigin.summary) || !sprintAllowed(editOrigin.summary, "sprint_create")}>Save</Button>
            </DialogActions>
          </Box>
        </Dialog>
        <Dialog open={transitionOrigin !== null} onClose={() => setTransitionOrigin(null)}>
          <DialogTitle>Confirm Sprint transition</DialogTitle>
          <DialogContent>
            {transitionOrigin !== null && <Typography>{lifecycleLabels[transitionOrigin.targetState]}: {transitionOrigin.summary.name ?? "Sprint"}?</Typography>}
            {sprintFeedback !== null && <Alert severity="warning">{sprintFeedback}</Alert>}
            {sprintConflict && transitionOrigin !== null && selection !== null && (
              <Button onClick={() => {
                const selected = selection;
                const generation = selectionGeneration.current;
                if (selected.scope.projectId !== transitionOrigin.summary.projectId || selected.scope.sprintId !== transitionOrigin.summary.sprintId) return;
                void explicitRead(planningQueryKeys.sprintDetails(selected.scope), async () => {
                  const result = await details.refetch();
                  if (result.isSuccess && selectionGeneration.current === generation) {
                    setSprintConflict(false);
                    setTransitionOrigin(null);
                    setSprintFeedback("Sprint details refreshed. Review them before trying again.");
                  }
                });
              }}>Refresh Sprint details</Button>
            )}
            {transitionOrigin !== null && sprintMutation.operations.filter((operation) =>
              operation.phase === "uncertain" && operation.command.envelope.operationKind === "sprint.transition" &&
              operation.command.envelope.scope.projectId === transitionOrigin.summary.projectId &&
              operation.command.envelope.scope.sprintId === transitionOrigin.summary.sprintId &&
              operation.command.envelope.intent.targetState === transitionOrigin.targetState).map((operation) => (
                <Button key={operation.command.operationId} disabled={recoveringSprint !== null} onClick={() => {
                  if (recoveryPending.current) return;
                  const origin = transitionOrigin;
                  const generation = selectionGeneration.current;
                  recoveryPending.current = true;
                  setRecoveringSprint(operation.command.operationId);
                  void sprintMutation.recoverOutcome(operation).then(() => {
                    const recovered = sprintMutation.operations.find((item) => item.command.operationId === operation.command.operationId);
                    if (selectionGeneration.current !== generation) return;
                    if (recovered?.phase === "confirmed") {
                      setLifecycleConfirmation({ projectId: origin.summary.projectId, sprintId: origin.summary.sprintId, state: origin.targetState });
                      setSprintFeedback(null);
                      setTransitionOrigin(null);
                    } else setSprintFeedback("The Sprint change was rejected.");
                  }).catch(() => {
                    if (selectionGeneration.current === generation) setSprintFeedback("The Sprint outcome remains uncertain.");
                  })
                    .finally(() => { recoveryPending.current = false; setRecoveringSprint(null); });
                }}>Retry outcome</Button>
              ))}
          </DialogContent>
          <DialogActions><Button onClick={() => setTransitionOrigin(null)}>Cancel</Button>
            <Button disabled={transitionOrigin === null || preparingSprint || sprintBlocked(transitionOrigin.summary) ||
              !sprintAllowed(transitionOrigin.summary, transitionOrigin.targetState === "planned" ? "sprint_create" : transitionOrigin.targetState === "active" ? "sprint_start" : "sprint_complete") ||
              (transitionOrigin.targetState === "active" && details.data?.startReady !== true)} onClick={() => void confirmLifecycle()}>Confirm</Button>
          </DialogActions>
        </Dialog>
        <SharedObjectPopup ref={popupRef} onClose={() => {}} />
      </Stack>
    </Box>
    <DragOverlay>{draggedStory !== null && draggedStory.scope === interactionScope && (() => {
      const entry = visibleStories.find(value => value.item.id === draggedStory.storyId);
      return entry === undefined ? null : <Box sx={{ p: 1, bgcolor: "background.paper", border: 1 }}>{entry.item.title ?? entry.item.id}</Box>;
    })()}</DragOverlay>
    </DndContext>
  );
}

export function PlanView() {
  const context = UseWorkspaceUiStore((state) => state.acceptedContext);
  if (context === null) {
    return <Alert severity="info">A confirmed workspace is required for Plan.</Alert>;
  }
  return (
    <PlanWorkspace
      key={JSON.stringify([context.actorId, context.sessionId, context.workspaceId])}
      context={context}
    />
  );
}

/*

*/
