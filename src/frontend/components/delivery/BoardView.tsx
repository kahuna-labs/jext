import * as React from "react";
import { collaborationFeedback, taskExecutionGuardStatus, useCollaborationMutation, useOptionalTaskExecutionMutation, useTaskExecutionLedger } from "../../coordinators/SessionBootstrapCoordinator";
import {
  Alert,
  Box,
  Button,
  ButtonBase,
  CircularProgress,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Menu,
  MenuItem,
  Paper,
  Stack,
  TextField,
  Typography,
  useMediaQuery,
} from "@mui/material";
import { DndContext, DragOverlay, KeyboardSensor, PointerSensor, useDraggable, useDroppable, useSensor, useSensors } from "@dnd-kit/core";
import type { DragEndEvent, DragOverEvent, DragStartEvent } from "@dnd-kit/core";
import {
  useInfiniteQuery,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import type { InfiniteData } from "@tanstack/react-query";

import { DeliveryScopeInterface } from "../../api/DeliveryScopeInterface";
import { ProductBacklogInterface } from "../../api/ProductBacklogInterface";
import { buildTaskExecutionCommand, TaskExecutionCommandError } from "../../api/TaskExecutionInterface";
import { RemoteCallCoordinationGuard } from "../../api/RemoteCallCoordinationGuard";
import { WorkspaceContextInterface } from "../../api/WorkspaceContextInterface";
import type { DeliverySprintChoicesTransportPage } from "../../api/deliverySprintSchemas";
import type { PersonalArrangementTransportResponse } from "../../api/personalArrangementSchemas";
import type {
  DeliveryWorkTransportPage,
  WorkItemTransportProjection,
} from "../../api/workSchemas";
import type { TaskWorkflowBrowserCategory } from "../../models/browserCategories";
import type {
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  CanonicalWorkItemBrowserProjection,
  PersonalBoardArrangementBrowserProjection,
  ScopedControlAccessBrowserProjection,
} from "../../models/browserProjections";
import { PersonalArrangementMutation } from "../../mutations/PersonalArrangementMutation";
import { deliveryQueryKeys } from "../../queries/QueryClient";
import { UseWorkspaceUiStore } from "../../state/useWorkspaceUiStore";
import { boardCardGridSx, boardColumnsSx, workCardActionSx, workCardMetaSx, workCardTitleSx } from "../viewStyling";
import { DeliverySprintPicker } from "./DeliverySprintPicker";
import { SharedObjectPopup } from "../work/SharedObjectPopup";

type ProjectScope = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  projectId: string;
}>;

type SprintScope = ProjectScope & Readonly<{ sprintId: string }>;

type ArrangementScope = Pick<
  PersonalBoardArrangementBrowserProjection,
  "workspaceId" | "accountId" | "personalContext"
>;

type MenuSelection = Readonly<{
  scopeKey: string;
  taskId: string;
  anchor: HTMLElement;
}>;

const columns: readonly Readonly<{
  value: TaskWorkflowBrowserCategory;
  label: string;
  header: string;
  body: string;
  edge: string;
}>[] = [
  { value: "backlog", label: "Backlog", header: "#515969", body: "#eef0f4", edge: "#687181" },
  {
    value: "in_progress",
    label: "In progress",
    header: "#d99518",
    body: "#fff5db",
    edge: "#c7800b",
  },
  { value: "review", label: "Review", header: "#7c4cb4", body: "#f3eefb", edge: "#8350bf" },
  { value: "done", label: "Done", header: "#247754", body: "#eaf6ee", edge: "#267c58" },
];

class ReadHttpError extends Error {
  constructor(readonly status: number) {
    super(`Read failed with HTTP ${status}`);
  }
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

function isDenied(error: unknown): boolean {
  const status = httpStatus(error);
  return status === 401 || status === 403;
}

function readFailure(error: unknown, subject: string): string {
  if (isDenied(error)) return `Access to ${subject} was denied.`;
  const status = httpStatus(error);
  if (status === 503 || (status !== null && status >= 500)) {
    return `${subject} is unavailable.`;
  }
  return `Unable to load ${subject}.`;
}

function isColumn(value: unknown): value is TaskWorkflowBrowserCategory {
  return (
    value === "backlog" ||
    value === "in_progress" ||
    value === "review" ||
    value === "done"
  );
}

function projectIsCurrent(scope: ProjectScope): boolean {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  return (
    current !== null &&
    current.actorId === scope.actorId &&
    current.sessionId === scope.sessionId &&
    current.workspaceId === scope.workspaceId &&
    current.projectId === scope.projectId
  );
}

function sprintIsCurrent(scope: SprintScope): boolean {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  return (
    current !== null &&
    projectIsCurrent(scope) &&
    current.sprint !== null &&
    current.sprint.id === scope.sprintId &&
    current.sprint.projectId === scope.projectId
  );
}

function arrangementIsCurrent(
  scope: ArrangementScope,
  sessionId: string,
): boolean {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  return (
    current !== null &&
    current.actorId === scope.accountId &&
    current.sessionId === sessionId &&
    current.workspaceId === scope.workspaceId &&
    current.perspective === scope.personalContext
  );
}

function parseArrangement(
  value: unknown,
  scope: ArrangementScope,
): PersonalArrangementTransportResponse {
  if (
    typeof value !== "object" ||
    value === null ||
    !("workspaceId" in value) ||
    value.workspaceId !== scope.workspaceId ||
    !("accountId" in value) ||
    value.accountId !== scope.accountId ||
    !("personalContext" in value) ||
    value.personalContext !== scope.personalContext ||
    !("revision" in value) ||
    typeof value.revision !== "number" ||
    !Number.isSafeInteger(value.revision) ||
    value.revision < -1 ||
    !("collapsedColumns" in value) ||
    !Array.isArray(value.collapsedColumns)
  ) {
    throw new TypeError("Invalid personal arrangement response");
  }

  const collapsedColumns: TaskWorkflowBrowserCategory[] = [];
  for (const column of value.collapsedColumns) {
    if (!isColumn(column)) {
      throw new TypeError("Invalid personal arrangement column");
    }
    collapsedColumns.push(column);
  }
  if (value.revision === -1 && collapsedColumns.length !== 0) {
    throw new TypeError("An absent personal arrangement must be empty");
  }

  return {
    workspaceId: scope.workspaceId,
    accountId: scope.accountId,
    personalContext: scope.personalContext,
    revision: value.revision,
    collapsedColumns,
  };
}

async function readArrangement(
  api: WorkspaceContextInterface,
  scope: ArrangementScope,
  sessionId: string,
): Promise<PersonalArrangementTransportResponse> {
  if (!arrangementIsCurrent(scope, sessionId)) {
    throw new Error("The personal arrangement scope is no longer current");
  }

  const outcome: unknown = await api.personalArrangement({
    method: "GET",
    ...scope,
  });
  if (typeof outcome !== "object" || outcome === null || !("kind" in outcome)) {
    throw new TypeError("Invalid personal arrangement read outcome");
  }
  if (outcome.kind === "transport-error" && "error" in outcome) {
    throw outcome.error;
  }
  if (
    outcome.kind !== "http" ||
    !("response" in outcome) ||
    !(outcome.response instanceof Response)
  ) {
    throw new TypeError("Invalid personal arrangement read outcome");
  }

  const response = outcome.response;
  if (!response.ok) throw new ReadHttpError(response.status);
  const body: unknown = await response.json();
  const result = parseArrangement(body, scope);
  if (!arrangementIsCurrent(scope, sessionId)) {
    throw new Error("The personal arrangement scope is no longer current");
  }
  return result;
}

function automaticRunner<T>() {
  const guard = new RemoteCallCoordinationGuard();
  const pending = new Map<string, Promise<T>>();

  return (
    contextId: string,
    requestId: string,
    dispatch: () => Promise<T>,
  ): Promise<T> => {
    const key = JSON.stringify([contextId, requestId]);
    const existing = pending.get(key);
    if (existing !== undefined) return existing;

    const request = guard.dispatchAutomatic(contextId, requestId, dispatch);
    if (request === null) {
      throw new Error("Automatic request coordination is inconsistent");
    }
    const tracked = request.finally(() => pending.delete(key));
    pending.set(key, tracked);
    return tracked;
  };
}

function scopedTask(
  item: WorkItemTransportProjection,
  scope: SprintScope,
): CanonicalWorkItemBrowserProjection {
  return {
    ...item,
    actorId: scope.actorId,
    workspaceId: scope.workspaceId,
    deliveryScope: { sessionId: scope.sessionId, projectId: scope.projectId, sprintId: scope.sprintId },
    controls: item.controls.filter(
      (control) =>
        control.actorId === scope.actorId &&
        control.workspaceId === scope.workspaceId &&
        control.resourceId === item.id &&
        (control.resourceRevision === null ||
          control.resourceRevision === item.revision),
    ),
  };
}

function taskLabel(task: CanonicalWorkItemBrowserProjection): string {
  return task.title !== undefined ? task.title : `Task ${task.id}`;
}

function DraggableTask({ task, selected, enabled, owned, onContextMenu, actions, children }: {
  task: CanonicalWorkItemBrowserProjection; selected: boolean; enabled: boolean; owned: boolean;
  onContextMenu(event: React.MouseEvent<HTMLElement>): void;
  actions: React.ReactNode;
  children: React.ReactNode;
}) {
  const drag = useDraggable({ id: `task:${task.id}`, disabled: !enabled, data: { taskId: task.id } });
  const tone = columns.find(column => column.value === task.workflowStatus);
  return <Paper ref={drag.setNodeRef} variant="outlined" onContextMenu={onContextMenu} sx={{
    display: "flex", flexDirection: "column", p: 0.75, minWidth: 0, minHeight: 116,
    bgcolor: tone?.body ?? "background.paper", borderColor: tone?.edge ?? "divider",
    borderWidth: owned && enabled ? 3 : 2, borderRadius: "5px", overflowWrap: "anywhere",
    outline: selected ? "2px solid" : undefined, outlineColor: "primary.main", outlineOffset: 1,
    opacity: drag.isDragging ? 0.5 : 1,
    "& .MuiTypography-caption": workCardMetaSx,
  }}>
    {children}
    <Stack direction="row" justifyContent="flex-end" useFlexGap flexWrap="wrap" sx={{ mt: "auto" }}>
      <Button ref={drag.setActivatorNodeRef} {...drag.attributes} {...drag.listeners} disabled={!enabled}
        size="small" aria-label={`Drag ${taskLabel(task)} to a workflow column`}
        title="Drag to change status" sx={{ ...workCardActionSx, touchAction: "none" }}>⠿</Button>
      {actions}
    </Stack>
  </Paper>;
}

function WorkflowColumn({ column, collapsed, feedback, children }: {
  column: typeof columns[number]; collapsed: boolean; feedback: "valid" | "invalid" | null; children: React.ReactNode;
}) {
  const drop = useDroppable({ id: `column:${column.value}`, data: { column: column.value } });
  return <Paper ref={drop.setNodeRef} variant="outlined" sx={{ display: "flex", flexDirection: "column",
    minWidth: collapsed ? 120 : 228, flex: collapsed ? "0 0 120px" : "1 0 228px", minHeight: 0,
    borderRadius: "10px", overflow: "hidden",
    backgroundColor: column.body, outline: feedback === null ? undefined : `2px solid ${feedback === "valid" ? "#2e7d32" : "#c62828"}` }}>
    {children}
  </Paper>;
}

export function BoardView({ onChooseProject, selectionPending = false }: {
  onChooseProject?: () => void;
  selectionPending?: boolean;
} = {}) {
  const executionLedger = useTaskExecutionLedger();
  const executionMutation = useOptionalTaskExecutionMutation();
  const collaborationMutation = useCollaborationMutation();
  const queryClient = useQueryClient();
  const delivery = React.useMemo(() => new DeliveryScopeInterface(), []);
  const product = React.useMemo(() => new ProductBacklogInterface(), []);
  const workspace = React.useMemo(() => new WorkspaceContextInterface(), []);
  const arrangementMutation = React.useMemo(
    () => new PersonalArrangementMutation(),
    [],
  );
  const runSprintRead = React.useMemo(
    () => automaticRunner<DeliverySprintChoicesTransportPage>(),
    [],
  );
  const runWorkRead = React.useMemo(
    () => automaticRunner<DeliveryWorkTransportPage>(),
    [],
  );
  const popupRef = React.useRef<React.ElementRef<typeof SharedObjectPopup>>(null);
  const requestSequence = React.useRef(0);
  const explicitReads = React.useRef(new Set<string>());
  const recoveriesInFlight = React.useRef(new Set<string>());
  const preparingMoves = React.useRef(new Set<string>());
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 5 } }), useSensor(KeyboardSensor));
  const reducedMotion = useMediaQuery("(prefers-reduced-motion: reduce)");

  const accepted = UseWorkspaceUiStore((state) => state.acceptedContext);
  const arrangements = UseWorkspaceUiStore((state) => state.personalArrangements);
  const [search, setSearch] = React.useState("");
  const [resolving, setResolving] = React.useState(false);
  const [resolutionError, setResolutionError] = React.useState<string | null>(null);
  const [deniedChoices, setDeniedChoices] = React.useState<string | null>(null);
  const [deniedWork, setDeniedWork] = React.useState<string | null>(null);
  const [preferenceError, setPreferenceError] = React.useState<{
    scopeKey: string;
    message: string;
  } | null>(null);
  const [menu, setMenu] = React.useState<MenuSelection | null>(null);
  const [recovering, setRecovering] = React.useState<ReadonlySet<string>>(() => new Set());
  const [recoveryError, setRecoveryError] = React.useState<{
    key: string;
    message: string;
  } | null>(null);
  const [selection, setSelection] = React.useState<{
    scopeKey: string;
    ids: readonly string[];
  } | null>(null);
  const [dragging, setDragging] = React.useState<{ scopeKey: string; taskId: string } | null>(null);
  const draggingRef = React.useRef<{ scopeKey: string; taskId: string } | null>(null);
  const [hover, setHover] = React.useState<{ column: TaskWorkflowBrowserCategory; valid: boolean } | null>(null);
  const [completion, setCompletion] = React.useState<{ scopeKey: string; taskId: string; taskRevision: number;
    workflowRevision: number; destination: TaskWorkflowBrowserCategory; reopening: boolean } | null>(null);
  const [reopenPercentage, setReopenPercentage] = React.useState("");
  const [moveFeedback, setMoveFeedback] = React.useState<{ scopeKey: string; message: string } | null>(null);
  const [preparing, setPreparing] = React.useState<ReadonlySet<string>>(() => new Set());

  const projectScope = React.useMemo<ProjectScope | null>(() => {
    if (accepted === null || accepted.projectId === null) return null;
    return {
      actorId: accepted.actorId,
      sessionId: accepted.sessionId,
      workspaceId: accepted.workspaceId,
      projectId: accepted.projectId,
    };
  }, [accepted]);

  const sprintScope = React.useMemo<SprintScope | null>(() => {
    if (
      projectScope === null ||
      accepted === null ||
      accepted.sprint === null ||
      accepted.sprint.projectId !== projectScope.projectId
    ) {
      return null;
    }
    return { ...projectScope, sprintId: accepted.sprint.id };
  }, [accepted, projectScope]);

  // The accepted perspective is the Board's personal presentation namespace.
  const arrangementScope = React.useMemo<ArrangementScope | null>(() => {
    if (accepted === null || accepted.perspective !== "Board") return null;
    return {
      workspaceId: accepted.workspaceId,
      accountId: accepted.actorId,
      personalContext: accepted.perspective,
    };
  }, [accepted]);

  const projectKey = JSON.stringify(projectScope);
  const sprintKey = JSON.stringify(sprintScope);
  const arrangementKey = JSON.stringify([
    arrangementScope,
    accepted?.sessionId,
  ]);
  const choiceScopeKey = JSON.stringify([projectScope, search]);

  const choiceQueryKey = [
    "board",
    "sprint-choices",
    projectScope?.actorId,
    projectScope?.sessionId,
    projectScope?.workspaceId,
    projectScope?.projectId,
    search,
  ] as const;
  const workQueryKey = sprintScope === null
    ? ["board", "work", undefined, undefined, undefined, undefined, undefined] as const
    : deliveryQueryKeys.boardWork(sprintScope);

  React.useEffect(() => setSearch(""), [projectKey]);

  React.useEffect(() => {
    requestSequence.current += 1;
    setResolving(false);
    setResolutionError(null);
    setMenu(null);
    setDragging(null);
    draggingRef.current = null;
    setHover(null);
    setCompletion(null);
    setMoveFeedback(null);
  }, [projectKey, sprintKey]);

  // 
  const choices = useInfiniteQuery<
    DeliverySprintChoicesTransportPage,
    unknown,
    InfiniteData<DeliverySprintChoicesTransportPage, string | null>,
    readonly unknown[],
    string | null
  >({
    queryKey: choiceQueryKey,
    enabled: projectScope !== null && deniedChoices !== choiceScopeKey,
    initialPageParam: null,
    retry: false,
    queryFn: ({ pageParam }) => {
      if (projectScope === null) throw new Error("A Project is required");
      const origin = projectScope;
      const term = search;
      const read = async () => {
        if (!projectIsCurrent(origin)) {
          throw new Error("The Sprint chooser scope is no longer current");
        }
        const page = await delivery.discoverSprints(origin, {
          search: term,
          ...(pageParam === null ? {} : { continuation: pageParam }),
        });
        if (!projectIsCurrent(origin)) {
          throw new Error("The Sprint chooser scope is no longer current");
        }
        return page;
      };
      if (explicitReads.current.has(JSON.stringify(choiceQueryKey))) return read();
      return runSprintRead(
        JSON.stringify([origin.actorId, origin.sessionId, origin.workspaceId]),
        JSON.stringify(["choices", origin.projectId, term, pageParam]),
        read,
      );
    },
    getNextPageParam: (page) => page.continuation,
  });

  const work = useInfiniteQuery<
    DeliveryWorkTransportPage,
    unknown,
    InfiniteData<DeliveryWorkTransportPage, string | null>,
    readonly unknown[],
    string | null
  >({
    queryKey: workQueryKey,
    enabled: sprintScope !== null && deniedWork !== sprintKey,
    initialPageParam: null,
    retry: false,
    queryFn: ({ pageParam }) => {
      if (sprintScope === null) throw new Error("A delivery Sprint is required");
      const origin = sprintScope;
      const read = async () => {
        if (!sprintIsCurrent(origin)) {
          throw new Error("The Board scope is no longer current");
        }
        const result = await delivery.readWork(origin, {
          collection: "board",
          ...(pageParam === null ? {} : { continuation: pageParam }),
        });
        if (result.collection !== "board") {
          throw new Error("The work page does not match the Board collection");
        }
        if (!sprintIsCurrent(origin)) {
          throw new Error("The Board scope is no longer current");
        }
        return result.page;
      };
      if (explicitReads.current.has(JSON.stringify(workQueryKey))) return read();
      return runWorkRead(
        JSON.stringify([origin.actorId, origin.sessionId, origin.workspaceId]),
        JSON.stringify(["board", origin.projectId, origin.sprintId, pageParam]),
        read,
      );
    },
    getNextPageParam: (page) => page.continuation,
  });

  React.useEffect(() => {
    if (
      projectScope !== null &&
      choices.isError &&
      !choices.isFetching &&
      isDenied(choices.error) &&
      deniedChoices !== choiceScopeKey
    ) {
      setDeniedChoices(choiceScopeKey);
      queryClient.removeQueries({ queryKey: choiceQueryKey, exact: true });
    }
  }, [
    projectScope,
    choices.isError,
    choices.isFetching,
    choices.error,
    deniedChoices,
    choiceScopeKey,
    queryClient,
    choiceQueryKey,
  ]);

  React.useEffect(() => {
    if (
      sprintScope !== null &&
      work.isError &&
      !work.isFetching &&
      isDenied(work.error) &&
      deniedWork !== sprintKey
    ) {
      setDeniedWork(sprintKey);
      queryClient.removeQueries({ queryKey: workQueryKey, exact: true });
    }
  }, [
    sprintScope,
    work.isError,
    work.isFetching,
    work.error,
    deniedWork,
    sprintKey,
    queryClient,
    workQueryKey,
  ]);

  const preference = React.useSyncExternalStore(
    React.useCallback(
      (notify: () => void) => arrangementMutation.subscribe(notify),
      [arrangementMutation],
    ),
    React.useCallback(
      () =>
        arrangementScope === null
          ? null
          : arrangementMutation.getSnapshot(arrangementScope),
      [arrangementMutation, arrangementScope],
    ),
    React.useCallback(() => null, []),
  );

  // 
  const preferenceRead = useQuery({
    queryKey: ["board", "personal-arrangement", arrangementKey],
    enabled: arrangementScope !== null && accepted !== null,
    retry: false,
    queryFn: async () => {
      if (arrangementScope === null || accepted === null) {
        throw new Error("A personal arrangement scope is required");
      }
      const scope = arrangementScope;
      const sessionId = accepted.sessionId;
      const initialSave = arrangementMutation.getSnapshot(scope);
      let response: PersonalArrangementTransportResponse;
      try {
        response = await readArrangement(workspace, scope, sessionId);
      } catch (error) {
        const latestSave = arrangementMutation.getSnapshot(scope);
        if (arrangementIsCurrent(scope, sessionId) &&
            (latestSave === initialSave || latestSave?.status === "loading" || latestSave?.status === "saving")) {
          arrangementMutation.noteReadFailure(scope, sessionId, isDenied(error) ? "denied" : "unavailable");
        }
        throw error;
      }

      // A concurrent toggle/save owns reconciliation of its newer local state.
      if (arrangementMutation.getSnapshot(scope) === initialSave) {
        UseWorkspaceUiStore.getState().acceptPersonalArrangement(response);
      }
      return response;
    },
  });

  const currentArrangement =
    arrangementScope === null
      ? undefined
      : arrangements.find(
          (item) =>
            item.workspaceId === arrangementScope.workspaceId &&
            item.accountId === arrangementScope.accountId &&
            item.personalContext === arrangementScope.personalContext,
        );

  const choiceDenied =
    deniedChoices === choiceScopeKey ||
    (choices.isError && isDenied(choices.error));
  const workDenied =
    deniedWork === sprintKey || (work.isError && isDenied(work.error));

  const sprintChoices = choiceDenied
    ? []
    : choices.data?.pages.flatMap((page) => page.sprints) ?? [];

  const tasks =
    sprintScope === null || workDenied
      ? []
      : (work.data?.pages.flatMap((page) =>
          page.items
            .filter((item) => item.objectType === "task")
            .map((item) => scopedTask(item, sprintScope)),
        ) ?? []);

  const menuTask =
    menu !== null && menu.scopeKey === sprintKey
      ? tasks.find((task) => task.id === menu.taskId)
      : undefined;

  const staleWork = sprintScope === null || workDenied || work.isError || work.isFetching ||
    queryClient.getQueryState(workQueryKey)?.isInvalidated === true;

  function currentTask(taskId: string): CanonicalWorkItemBrowserProjection | null {
    if (sprintScope === null || !sprintIsCurrent(sprintScope)) return null;
    const state = queryClient.getQueryState<InfiniteData<DeliveryWorkTransportPage, string | null>>(workQueryKey);
    if (state?.status !== "success" || state.fetchStatus !== "idle" || state.isInvalidated || state.data === undefined) return null;
    const matches = state.data.pages.flatMap(page => page.items.filter(item => item.objectType === "task" && item.id === taskId));
    return matches.length === 1 ? scopedTask(matches[0], sprintScope) : null;
  }

  function taskPath(task: CanonicalWorkItemBrowserProjection) {
    if (sprintScope === null) return null;
    return { workspace_id: sprintScope.workspaceId, project_id: sprintScope.projectId,
      sprint_id: sprintScope.sprintId, task_id: task.id };
  }

  function control(task: CanonicalWorkItemBrowserProjection, action: string, field: string | null,
    workflowRevision?: number): ScopedControlAccessBrowserProjection | null {
    const found = task.controls.filter(value => value.actorId === task.actorId && value.workspaceId === task.workspaceId &&
      value.resourceId === task.id && value.resourceRevision === task.revision && value.action === action &&
      value.field === field && value.relationship === null && value.decision === "allowed" &&
      (workflowRevision === undefined || value.workflowRevision === workflowRevision));
    return found.length === 1 ? found[0] : null;
  }

  function collaborationBusy(task: CanonicalWorkItemBrowserProjection): boolean {
    const path = taskPath(task);
    if (path === null) return true;
    const entry = collaborationMutation?.getLedger().entries.find(value => value.workspaceId === path.workspace_id &&
      value.projectId === path.project_id && value.sprintId === path.sprint_id && value.taskId === path.task_id);
    return entry !== undefined && (entry.blockerPending || entry.handoffPending || entry.handoffResponsePending || entry.managedOwnerPending);
  }

  function moveEvidence(taskId: string, destination: TaskWorkflowBrowserCategory): {
    task: CanonicalWorkItemBrowserProjection; workflowRevision: number;
  } | null {
    const task = currentTask(taskId);
    if (task === null || sprintScope === null || executionMutation === null || task.workflowStatus === undefined ||
        task.completionPercentage === undefined || !Number.isFinite(task.completionPercentage) || task.completionPercentage < 0 ||
        task.completionPercentage > 100 || (task.workflowStatus === "done") !== (task.completionPercentage === 100) ||
        task.workflowStatus === destination || collaborationBusy(task)) return null;
    const path = taskPath(task);
    if (path === null || executionMutation.isBlocked(path) || preparingMoves.current.has(JSON.stringify(path))) return null;
    const base = control(task, "task_execution", null);
    if (base === null || base.workflowRevision === null || !Number.isSafeInteger(base.workflowRevision) || base.workflowRevision < 0 ||
        !base.permittedWorkflowDestinations.includes(destination) ||
        control(task, "task_execution", "workflowStatus", base.workflowRevision) === null ||
        ((destination === "done" || task.workflowStatus === "done") &&
          control(task, "task_execution", "completionPercentage", base.workflowRevision) === null)) return null;
    return { task, workflowRevision: base.workflowRevision };
  }

  function requestMove(taskId: string, destination: TaskWorkflowBrowserCategory): void {
    const evidence = moveEvidence(taskId, destination);
    if (evidence === null || sprintScope === null) return;
    setMenu(null); setMoveFeedback(null);
    if (destination === "done" || evidence.task.workflowStatus === "done") {
      setReopenPercentage("");
      setCompletion({ scopeKey: sprintKey, taskId, taskRevision: evidence.task.revision,
        workflowRevision: evidence.workflowRevision, destination, reopening: evidence.task.workflowStatus === "done" });
    } else void submitMove(taskId, destination, evidence.task.revision, evidence.workflowRevision);
  }

  async function submitMove(taskId: string, destination: TaskWorkflowBrowserCategory, taskRevision: number,
    workflowRevision: number, percentage?: number): Promise<void> {
    const evidence = moveEvidence(taskId, destination);
    if (evidence === null || sprintScope === null || executionMutation === null || evidence.task.revision !== taskRevision ||
        evidence.workflowRevision !== workflowRevision) {
      setMoveFeedback({ scopeKey: sprintKey, message: "Task or workflow changed. Refresh before moving it." }); return;
    }
    const origin = sprintScope;
    const path = taskPath(evidence.task);
    if (path === null) return;
    if ((destination === "done" && percentage !== 100) || (evidence.task.workflowStatus === "done" &&
        (percentage === undefined || !Number.isFinite(percentage) || percentage < 0 || percentage >= 100))) return;
    const key = JSON.stringify(path);
    preparingMoves.current.add(key); setPreparing(new Set(preparingMoves.current));
    try {
      const command = await buildTaskExecutionCommand({ origin: { ...origin, taskId }, operationId: crypto.randomUUID(),
        intent: { workflowStatus: destination, ...(percentage === undefined ? {} : { completionPercentage: percentage }) },
        taskRevision, workflowRevision });
      // Hashing is asynchronous: recheck both the current page and guards before dispatch.
      preparingMoves.current.delete(key);
      const current = moveEvidence(taskId, destination);
      preparingMoves.current.add(key);
      if (current === null || current.task.revision !== taskRevision || current.workflowRevision !== workflowRevision ||
          !sprintIsCurrent(origin)) throw new Error("Task or workflow changed before submission.");
      await executionMutation.submit(path, current.task, command);
      if (sprintIsCurrent(origin)) setMoveFeedback({ scopeKey: JSON.stringify(origin), message: "Task move confirmed." });
    } catch (error) {
      if (sprintIsCurrent(origin)) {
        const uncertain = executionMutation.isBlocked(path);
        const conflict = error instanceof TaskExecutionCommandError && error.outcome === "rejected" &&
          error.detail instanceof Response && error.detail.status === 409;
        setMoveFeedback({ scopeKey: JSON.stringify(origin), message: uncertain ? "Task move outcome is uncertain; use Refresh status." :
          conflict ? "Task or workflow changed. Refresh before retrying." : "Task move was not confirmed." });
        if (!uncertain) void queryClient.invalidateQueries({ queryKey: deliveryQueryKeys.boardWork(origin), exact: true });
      }
    } finally { preparingMoves.current.delete(key); setPreparing(new Set(preparingMoves.current)); }
  }

  function dragStart(event: DragStartEvent): void {
    const taskId = event.active.data.current?.taskId;
    if (typeof taskId !== "string" || !columns.some(column => moveEvidence(taskId, column.value) !== null)) return;
    const source = { scopeKey: sprintKey, taskId };
    draggingRef.current = source; setDragging(source); setHover(null);
  }
  function dragOver(event: DragOverEvent): void {
    const source = draggingRef.current, column = event.over?.data.current?.column;
    if (source === null || source.scopeKey !== sprintKey || !isColumn(column)) { setHover(null); return; }
    setHover({ column, valid: moveEvidence(source.taskId, column) !== null });
  }
  function dragEnd(event: DragEndEvent): void {
    const source = draggingRef.current, column = event.over?.data.current?.column;
    draggingRef.current = null; setDragging(null); setHover(null);
    if (source !== null && source.scopeKey === sprintKey && isColumn(column)) requestMove(source.taskId, column);
  }

  const menuProductKey = ["popup-product-actions", sprintScope?.actorId, sprintScope?.sessionId,
    sprintScope?.workspaceId, menuTask?.productId, "task", menuTask?.id, menuTask?.revision,
    "board", sprintScope?.projectId, sprintScope?.sprintId] as const;
  const menuProduct = useQuery({ queryKey: menuProductKey, retry: false,
    enabled: menuTask !== undefined && menuTask.productId !== undefined && sprintScope !== null && !staleWork &&
      control(menuTask, "product_split", null) !== null,
    queryFn: async () => {
      if (sprintScope === null || menuTask?.productId === undefined) throw new Error("Product scope unavailable.");
      const origin = sprintScope, taskId = menuTask.id, revision = menuTask.revision;
      const result = await product.readObject({ actorId: origin.actorId, workspaceId: origin.workspaceId,
        productId: menuTask.productId, objectType: "task", objectId: taskId });
      const current = currentTask(taskId);
      if (!sprintIsCurrent(origin) || current === null || current.revision !== revision || result.status !== "confirmed" ||
          result.data.revision !== revision) throw new Error("Product action evidence is unavailable or stale.");
      return result.data;
    } });

  // 
  function selectSprint(sprintId: string): void {
    if (accepted === null || projectScope === null || selectionPending || choiceDenied || choices.isFetching || choices.isError) return;
    if (!sprintChoices.some((sprint) => sprint.sprintId === sprintId)) return;

    const captured: AcceptedWorkspaceDeliveryContextBrowserProjection = accepted;
    const requestId = String(++requestSequence.current);
    const origin = { ...projectScope, sprintId, requestId };
    setResolving(true);
    setResolutionError(null);

    void delivery.resolveSprint(origin).then(
      (response) => {
        if (
          requestSequence.current !== Number(requestId) ||
          UseWorkspaceUiStore.getState().acceptedContext !== captured
        ) {
          return;
        }
        delivery.reconcileSprintContext(origin, origin, captured, response);
        setResolving(false);
      },
      (error: unknown) => {
        if (
          requestSequence.current !== Number(requestId) ||
          UseWorkspaceUiStore.getState().acceptedContext !== captured
        ) {
          return;
        }
        setResolving(false);
        setResolutionError(readFailure(error, "Sprint context"));
      },
    );
  }

  function explicitRead(key: readonly unknown[], dispatch: () => Promise<unknown>): void {
    const identity = JSON.stringify(key);
    explicitReads.current.add(identity);
    void dispatch().finally(() => explicitReads.current.delete(identity));
  }

  function loadMoreSprints(): void {
    if (choices.hasNextPage && !choices.isFetching && !choiceDenied) {
      explicitRead(choiceQueryKey, () => choices.fetchNextPage());
    }
  }

  function retrySprints(): void {
    if (choices.isFetching || projectScope === null) return;
    if (choiceDenied) {
      setDeniedChoices(null);
      explicitRead(choiceQueryKey, () => choices.refetch());
    } else if (choices.isFetchNextPageError) {
      explicitRead(choiceQueryKey, () => choices.fetchNextPage());
    } else {
      explicitRead(choiceQueryKey, () => choices.refetch());
    }
  }

  function loadMore(): void {
    if (work.hasNextPage && !work.isFetching && !workDenied) {
      explicitRead(workQueryKey, () => work.fetchNextPage());
    }
  }

  function retry(): void {
    if (work.isFetching || sprintScope === null) return;
    if (workDenied) {
      setDeniedWork(null);
      explicitRead(workQueryKey, () => work.refetch());
    } else if (work.isFetchNextPageError) {
      explicitRead(workQueryKey, () => work.fetchNextPage());
    } else {
      explicitRead(workQueryKey, () => work.refetch());
    }
  }

  function toggleColumn(event: React.MouseEvent<HTMLElement>): void {
    if (arrangementScope === null || accepted === null) return;
    const column = event.currentTarget.dataset.column;
    if (!isColumn(column)) throw new TypeError("Invalid Board column");
    const scope = arrangementScope;
    const sessionId = accepted.sessionId;
    if (!arrangementIsCurrent(scope, sessionId)) return;

    UseWorkspaceUiStore.getState().toggleColumn(scope, column);
    const arrangement = UseWorkspaceUiStore.getState().personalArrangements.find(
      (item) =>
        item.workspaceId === scope.workspaceId &&
        item.accountId === scope.accountId &&
        item.personalContext === scope.personalContext,
    );
    if (arrangement === undefined) {
      throw new Error("The toggled personal arrangement is missing");
    }

    setPreferenceError(null);
    void arrangementMutation.save(arrangement).catch((error: unknown) => {
      if (arrangementIsCurrent(scope, sessionId)) {
        setPreferenceError({
          scopeKey: arrangementKey,
          message: readFailure(error, "personal arrangement"),
        });
      }
    });
  }

  function openTask(task: CanonicalWorkItemBrowserProjection): void {
    if (
      sprintScope === null ||
      !sprintIsCurrent(sprintScope) ||
      task.objectType !== "task" ||
      task.actorId !== sprintScope.actorId ||
      task.workspaceId !== sprintScope.workspaceId
    ) {
      return;
    }
    const popup = popupRef.current;
    if (popup === null) throw new Error("The shared object popup is not mounted");
    popup.open({
      actorId: sprintScope.actorId,
      sessionId: sprintScope.sessionId,
      workspaceId: sprintScope.workspaceId,
      projectId: sprintScope.projectId,
      sprintId: sprintScope.sprintId,
      objectType: "task",
      objectId: task.id,
      revision: task.revision,
      ...(task.parentId === undefined ? {} : { parentId: task.parentId }),
    });
  }

  type TaskAction = "product_split" | "set_blocker" | "resolve_blocker" | "handoff" | "managed_owner" | "accept_handoff" | "refuse_handoff";
  function actionAllowed(taskId: string, action: TaskAction): boolean {
    const task = currentTask(taskId);
    if (task === null || collaborationMutation === null || collaborationBusy(task)) return false;
    const path = taskPath(task);
    if (path === null || executionMutation?.isBlocked(path)) return false;
    if (action === "product_split") {
      const state = queryClient.getQueryState<CanonicalWorkItemBrowserProjection>(menuProductKey);
      return menuTask?.id === taskId && control(task, action, null) !== null && state?.status === "success" && state.fetchStatus === "idle" && !state.isInvalidated &&
        state.data !== undefined && state.data.revision === task.revision && control(state.data, action, null) !== null;
    }
    return control(task, action, null) !== null;
  }
  function openTaskAction(taskId: string, action: TaskAction): void {
    if (!actionAllowed(taskId, action) || sprintScope === null) return;
    const task = currentTask(taskId), popup = popupRef.current, origin = sprintScope;
    if (task === null || popup === null) return;
    setMenu(null);
    void popup.openTaskAction({ ...origin, objectType: "task", objectId: task.id, revision: task.revision,
      ...(task.parentId === undefined ? {} : { parentId: task.parentId }) }, action).catch(() => {
      if (sprintIsCurrent(origin)) setMoveFeedback({ scopeKey: JSON.stringify(origin), message: "Task action is unavailable or has changed." });
    });
  }

  // 
  function Task(
    event: React.MouseEvent<HTMLElement>,
    task: CanonicalWorkItemBrowserProjection,
  ): void {
    if (event.ctrlKey || event.metaKey || event.shiftKey) {
      setSelection((previous) => {
        const ids =
          previous !== null && previous.scopeKey === sprintKey
            ? previous.ids
            : [];
        return {
          scopeKey: sprintKey,
          ids: ids.includes(task.id)
            ? ids.filter((id) => id !== task.id)
            : [...ids, task.id],
        };
      });
      return;
    }
    openTask(task);
  }

  function openMenu(
    event: React.MouseEvent<HTMLElement>,
    task: CanonicalWorkItemBrowserProjection,
  ): void {
    event.preventDefault();
    event.stopPropagation();
    setMenu({ scopeKey: sprintKey, taskId: task.id, anchor: event.currentTarget });
  }

  function refreshExecutionStatus(task: CanonicalWorkItemBrowserProjection): void {
    if (sprintScope === null || executionMutation === null || workDenied ||
        !sprintIsCurrent(sprintScope)) return;
    const origin = sprintScope;
    const path = {
      workspace_id: origin.workspaceId,
      project_id: origin.projectId,
      sprint_id: origin.sprintId,
      task_id: task.id,
    };
    const entry = executionMutation.getLedger().entries.find((item) =>
      item.workspaceId === origin.workspaceId && item.projectId === origin.projectId &&
      item.sprintId === origin.sprintId && item.taskId === task.id &&
      item.operation.command.actorId === origin.actorId && item.operation.phase === "uncertain",
    );
    if (entry === undefined) return;
    const key = JSON.stringify([origin, task.id]);
    if (recoveriesInFlight.current.has(key)) return;
    recoveriesInFlight.current.add(key);
    setRecovering(new Set(recoveriesInFlight.current));
    setRecoveryError(null);
    void executionMutation.recover(path, entry.operation).catch((error: unknown) => {
      if (sprintIsCurrent(origin)) {
        setRecoveryError({ key, message: readFailure(error, "Task execution outcome") });
      }
    }).finally(() => {
      recoveriesInFlight.current.delete(key);
      setRecovering(new Set(recoveriesInFlight.current));
    });
  }

  const selectedIds =
    selection !== null && selection.scopeKey === sprintKey ? selection.ids : [];
  const selectedSprintId = accepted?.sprint?.id ?? "";
  const unplaced = tasks.filter(
    (task) => task.workflowStatus === undefined || !isColumn(task.workflowStatus),
  );

  let preferenceStatus = "Personal arrangement not loaded";
  if (preference !== null) {
    preferenceStatus = `Personal arrangement: ${preference.status}`;
  } else if (preferenceRead.isFetching) {
    preferenceStatus = "Loading personal arrangement";
  } else if (preferenceRead.isError) {
    preferenceStatus = readFailure(
      preferenceRead.error,
      "personal arrangement",
    );
  } else if (preferenceRead.data !== undefined) {
    preferenceStatus = "Personal arrangement: confirmed";
  }

  function renderCard(task: CanonicalWorkItemBrowserProjection) {
    const recoveryKey = JSON.stringify([sprintScope, task.id]);
    const executionStatus = sprintScope === null ? null : taskExecutionGuardStatus(executionLedger, {
      workspace_id: sprintScope.workspaceId,
      project_id: sprintScope.projectId,
      sprint_id: sprintScope.sprintId,
      task_id: task.id,
    });
    const collaborationStatuses = sprintScope === null ? [] : collaborationFeedback(collaborationMutation, sprintScope.actorId, {
      workspace_id: sprintScope.workspaceId, project_id: sprintScope.projectId,
      sprint_id: sprintScope.sprintId, task_id: task.id,
    });
    const path = taskPath(task);
    const canDrag = !staleWork && path !== null && !preparing.has(JSON.stringify(path)) &&
      columns.some(column => moveEvidence(task.id, column.value) !== null);
    return (
      <DraggableTask key={task.id} task={task} selected={selectedIds.includes(task.id)} enabled={canDrag}
        owned={sprintScope !== null && task.ownerId === sprintScope.actorId}
        onContextMenu={(event) => openMenu(event, task)}
        actions={
          <Button size="small" onClick={(event) => openMenu(event, task)} sx={workCardActionSx}
            title="Task actions" aria-label={`Actions for ${taskLabel(task)}`}>⋮</Button>
        }>
        <Stack spacing={0.375} sx={{ flex: "1 1 auto" }}>
          <ButtonBase
            onClick={(event) => Task(event, task)}
            onKeyDown={(event) => {
              if (event.key === "F2") {
                event.preventDefault();
                openTask(task);
              }
            }}
            title={taskLabel(task)}
            sx={{ justifyContent: "flex-start", textAlign: "left", borderRadius: "3px" }}
          >
            <Box>
              {task.workKey !== undefined && (
                <Typography variant="caption" color="text.secondary">{task.workKey}</Typography>
              )}
              <Typography variant="subtitle2" sx={workCardTitleSx}>{taskLabel(task)}</Typography>
            </Box>
          </ButtonBase>
          {task.ownerId !== undefined && (
            <Typography variant="caption" noWrap title={`Owner: ${task.ownerId ?? "Unassigned"}`}>
              Owner: {task.ownerId === null ? "Unassigned" : task.ownerId}
            </Typography>
          )}
          {task.completionPercentage !== undefined && (
            <Typography variant="caption" noWrap title={`Completion: ${task.completionPercentage}%`}>
              Completion: {task.completionPercentage}%
            </Typography>
          )}
          {task.completed === true && (
            <Typography variant="caption" color="success.main"><span aria-hidden="true">✓ </span>Completed</Typography>
          )}
          {executionStatus !== null && (
            <Typography variant="caption">
              {executionStatus === "pending" ? "Execution pending" : "Execution outcome uncertain"}
            </Typography>
          )}
          {executionStatus === "uncertain" && (
            <Button
              size="small"
              disabled={executionMutation === null || recovering.has(recoveryKey)}
              onClick={() => refreshExecutionStatus(task)}
            >
              {recovering.has(recoveryKey) ? "Checking status" : "Refresh status"}
            </Button>
          )}
          {executionStatus === "uncertain" && recoveryError?.key === recoveryKey && (
            <Typography variant="caption" color="error">{recoveryError.message}</Typography>
          )}
          {collaborationStatuses.map((status) => <Typography key={status} variant="caption">{status}</Typography>)}
          {task.blocked === true && (
            <Typography variant="caption" sx={{ alignSelf: "start", px: 0.5, borderRadius: "4px",
              bgcolor: "error.main", color: "common.white", fontWeight: 700 }}>Blocked</Typography>
          )}
          {task.reassignmentPending === true && (
            <Typography variant="caption">Reassignment pending</Typography>
          )}
          {task.taskPoints !== undefined && (
            <Typography variant="caption">
              Points: {task.taskPoints === null ? "Unestimated" : task.taskPoints}
            </Typography>
          )}
        </Stack>
      </DraggableTask>
    );
  }

  return (
    <DndContext sensors={sensors} onDragStart={dragStart} onDragOver={dragOver} onDragEnd={dragEnd}
      onDragCancel={() => { draggingRef.current = null; setDragging(null); setHover(null); }}>
    <Box
      component="section"
      aria-label="Board"
      sx={{ display: "flex", flexDirection: "column", minWidth: 0, minHeight: 0, height: "100%", p: { xs: 1.5, sm: 2 } }}
    >
      <Stack spacing={1.25} sx={{ mb: 1.5 }}>
        <Typography variant="h5" component="h1">Board</Typography>
        {projectScope === null ? (
          <Alert severity="info" action={onChooseProject && <Button color="inherit" size="small"
            onClick={onChooseProject} disabled={selectionPending}>Select project</Button>}>
            Select a Project to choose a Sprint.
          </Alert>
        ) : (
          <>
            <DeliverySprintPicker key={projectKey} choices={sprintChoices} selectedId={selectedSprintId}
              selectedName={accepted?.sprint?.name} disabled={selectionPending || resolving || choiceDenied}
              loading={choices.isFetching}
              error={choiceDenied ? "Access to Sprint choices was denied." : choices.isError ? readFailure(choices.error, "Sprint choices") : undefined}
              search={search} onSearch={setSearch} onSelect={selectSprint}
              onMore={choices.hasNextPage && !choiceDenied ? loadMoreSprints : undefined} onRetry={retrySprints} />
            {choices.isFetching && (
              <Box display="flex" alignItems="center" gap={1}>
                <CircularProgress size={16} />
                <Typography variant="body2">Loading Sprint choices</Typography>
              </Box>
            )}
            {(choiceDenied || choices.isError) && (
              <Alert severity="warning">
                {choiceDenied
                  ? "Access to Sprint choices was denied."
                  : readFailure(choices.error, "Sprint choices")}
                {!choiceDenied && choices.data !== undefined &&
                  " Previously loaded choices are stale."}
                <Button size="small" onClick={retrySprints} disabled={choices.isFetching}>
                  Retry
                </Button>
              </Alert>
            )}
            {!choices.isFetching &&
              !choices.isError &&
              !choiceDenied &&
              choices.data !== undefined &&
              sprintChoices.length === 0 && (
                <Typography variant="body2">No matching delivery Sprints.</Typography>
              )}
            {choices.hasNextPage && !choiceDenied && (
              <Button onClick={loadMoreSprints} disabled={choices.isFetching}>
                Load more Sprints
              </Button>
            )}
            {resolving && <Typography>Resolving Sprint context</Typography>}
            {resolutionError !== null && (
              <Alert severity="warning">{resolutionError}</Alert>
            )}
          </>
        )}

        {sprintScope === null && projectScope !== null && (
          <Typography>Select a delivery Sprint to view its Board.</Typography>
        )}
        {sprintScope !== null && work.isFetching && (
          <Box display="flex" alignItems="center" gap={1}>
            <CircularProgress size={16} />
            <Typography variant="body2">Loading Board work</Typography>
          </Box>
        )}
        {sprintScope !== null && (workDenied || work.isError) && (
          <Alert severity="warning">
            {workDenied
              ? "Access to Board work was denied."
              : readFailure(work.error, "Board work")}
            {!workDenied && work.data !== undefined &&
              " Previously loaded work is stale."}
            <Button size="small" onClick={retry} disabled={work.isFetching}>
              Retry
            </Button>
          </Alert>
        )}
        {moveFeedback?.scopeKey === sprintKey && <Alert severity="info">{moveFeedback.message}</Alert>}
      </Stack>

      {sprintScope !== null && !workDenied && (
        <Box sx={boardColumnsSx}>
          {columns.map((column) => {
            const columnTasks = tasks.filter(
              (task) => task.workflowStatus === column.value,
            );
            const collapsed =
              currentArrangement?.collapsedColumns.includes(column.value) === true;
            return (
              <WorkflowColumn
                key={column.value}
                column={column} collapsed={collapsed}
                feedback={hover?.column === column.value ? hover.valid ? "valid" : "invalid" : null}
              >
                <Button
                  data-column={column.value}
                  onClick={toggleColumn}
                  aria-expanded={!collapsed}
                  aria-label={`${column.label} · ${columnTasks.length} displayed · ${collapsed ? "Expand" : "Collapse"}`}
                  title={collapsed ? "Expand column" : "Collapse column"}
                  disabled={arrangementScope === null}
                  sx={{
                    color: column.value === "in_progress" ? "#3f2905" : "common.white",
                    backgroundColor: column.header,
                    borderRadius: 0,
                    justifyContent: "space-between",
                    gap: 0.5,
                    px: 1,
                    minHeight: 42,
                    flexShrink: 0,
                    textAlign: "left",
                    "&:hover": { backgroundColor: column.header },
                  }}
                >
                  {column.label}
                  <Box component="span" aria-hidden="true" sx={{ whiteSpace: "nowrap", fontSize: "0.75rem" }}>
                    {columnTasks.length} {collapsed ? "+" : "−"}
                  </Box>
                </Button>
                {!collapsed && (
                  <Box sx={boardCardGridSx}>
                    {columnTasks.map(renderCard)}
                  </Box>
                )}
              </WorkflowColumn>
            );
          })}
        </Box>
      )}

      {unplaced.length > 0 && (
        <Box sx={{ p: 1 }}>
          <Alert severity="warning">
            Workflow status is unavailable or invalid for {unplaced.length}{" "}
            displayed Task(s).
          </Alert>
          <Stack spacing={1}>{unplaced.map(renderCard)}</Stack>
        </Box>
      )}

      {sprintScope !== null && !workDenied && work.hasNextPage && (
        <Button onClick={loadMore} disabled={work.isFetching}>
          Load more Tasks
        </Button>
      )}
      {sprintScope !== null &&
        !workDenied &&
        !work.isFetching &&
        !work.isError &&
        work.data !== undefined &&
        tasks.length === 0 &&
        !work.hasNextPage && (
          <Typography sx={{ p: 2 }}>No Tasks in this Sprint.</Typography>
        )}

      <Box component="footer" sx={{ display: "flex", justifyContent: "space-between", flexWrap: "wrap",
        gap: 1, mt: 1, px: 1.25, py: 0.5, bgcolor: "background.paper",
        border: 1, borderColor: "divider", borderRadius: "6px", color: "text.secondary" }}>
        <Typography variant="caption" component="div">
          {tasks.length} displayed Task(s)
          {work.hasNextPage ? " · More work available" : ""}
          {selectedIds.length > 0 ? ` · ${selectedIds.length} selected` : ""}
        </Typography>
        <Typography variant="caption" component="div">{preferenceStatus}</Typography>
        {preferenceError?.scopeKey === arrangementKey && (
          <Typography variant="caption" color="error">
            {preferenceError.message}
          </Typography>
        )}
      </Box>

      {/*  */}
      <Menu
        anchorEl={menu?.anchor ?? null}
        open={menuTask !== undefined}
        onClose={() => setMenu(null)}
      >
        <MenuItem
          onClick={() => {
            if (menuTask === undefined) return;
            setMenu(null);
            openTask(menuTask);
          }}
        >
          Inspect
        </MenuItem>
        {menuTask !== undefined && columns.filter(column => column.value !== menuTask.workflowStatus).map(column => (
          <MenuItem key={column.value} disabled={staleWork || moveEvidence(menuTask.id, column.value) === null}
            onClick={() => requestMove(menuTask.id, column.value)}>Move to {column.label}</MenuItem>
        ))}
        {menuTask !== undefined && ([
          ["set_blocker", "Set blocker"], ["resolve_blocker", "Resolve blocker"], ["handoff", "Hand off Task"],
          ["managed_owner", "Assign owner"], ["accept_handoff", "Accept Task"], ["refuse_handoff", "Refuse Task"],
        ] as const).filter(([action]) => menuTask.controls.some(value => value.action === action && value.field === null && value.decision === "allowed"))
          .map(([action, label]) => <MenuItem key={action} disabled={staleWork || !actionAllowed(menuTask.id, action)}
            onClick={() => openTaskAction(menuTask.id, action)}>{label}</MenuItem>)}
        {menuTask !== undefined && control(menuTask, "product_split", null) !== null && menuProduct.data !== undefined && control(menuProduct.data, "product_split", null) !== null &&
          <MenuItem disabled={staleWork || !actionAllowed(menuTask.id, "product_split")}
            onClick={() => openTaskAction(menuTask.id, "product_split")}>Split Task</MenuItem>}
      </Menu>

      <Dialog open={completion !== null} onClose={() => setCompletion(null)} aria-labelledby="board-completion-title">
        <DialogTitle id="board-completion-title">{completion?.reopening ? "Reopen Task" : "Complete Task"}</DialogTitle>
        <DialogContent>
          {completion?.reopening ? <TextField label="Completion after reopening (%)" type="number" value={reopenPercentage}
            onChange={event => setReopenPercentage(event.target.value)} helperText="Enter a value from 0 to less than 100." /> :
            <Typography>Move this Task to Done and set completion to 100%?</Typography>}
        </DialogContent>
        <DialogActions><Button onClick={() => setCompletion(null)}>Cancel</Button>
          <Button disabled={completion === null || completion.scopeKey !== sprintKey ||
            moveEvidence(completion.taskId, completion.destination) === null || (completion.reopening &&
              (reopenPercentage.trim() === "" || !Number.isFinite(Number(reopenPercentage)) || Number(reopenPercentage) < 0 || Number(reopenPercentage) >= 100))}
            onClick={() => {
              if (completion === null || completion.scopeKey !== sprintKey) return;
              const pending = completion;
              setCompletion(null);
              void submitMove(pending.taskId, pending.destination, pending.taskRevision, pending.workflowRevision,
                pending.reopening ? Number(reopenPercentage) : 100);
            }}>Confirm</Button></DialogActions>
      </Dialog>

      <SharedObjectPopup ref={popupRef} onClose={() => setMenu(null)} />
    </Box>
    <DragOverlay dropAnimation={reducedMotion ? null : undefined}>{dragging !== null && dragging.scopeKey === sprintKey && (() => {
      const task = tasks.find(value => value.id === dragging.taskId);
      return task === undefined ? null : <Paper variant="outlined" sx={{ p: 1 }}>{taskLabel(task)}</Paper>;
    })()}</DragOverlay>
    </DndContext>
  );
}

/*  */
