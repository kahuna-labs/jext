import * as React from "react";
import { proposalGuardStatus, useProposalLedger, useProposalMutation, useStoryMembershipLedger, useStoryMembershipMutation } from "../../coordinators/SessionBootstrapCoordinator";
import {
  Alert,
  Box,
  Button,
  CircularProgress,
  Menu,
  MenuItem,
  Paper,
  Stack,
  Typography,
  useMediaQuery,
} from "@mui/material";
import { DndContext, DragOverlay, KeyboardSensor, PointerSensor, useDraggable, useDroppable, useSensor, useSensors } from "@dnd-kit/core";
import type { DragEndEvent, DragStartEvent } from "@dnd-kit/core";
import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import type { InfiniteData } from "@tanstack/react-query";

import { DeliveryScopeInterface } from "../../api/DeliveryScopeInterface";
import { RemoteCallCoordinationGuard } from "../../api/RemoteCallCoordinationGuard";
import type {
  DeliverySprintChoicesTransportQuery,
  DeliverySprintContextTransportResponse,
} from "../../api/deliverySprintSchemas";
import type {
  DeliveryWorkTransportPage,
  ProposedWorkTransportResponse,
  WorkItemTransportProjection,
} from "../../api/workSchemas";
import type { AcceptedWorkspaceDeliveryContextBrowserProjection } from "../../models/browserProjections";
import type { ProposalDraft } from "../../mutations/ProposalMutation";
import { UseWorkspaceUiStore } from "../../state/useWorkspaceUiStore";
import { productHorizonTone, workCardActionSx, workCardMetaSx, workCardTitleSx } from "../viewStyling";
import { SharedObjectPopup } from "../work/SharedObjectPopup";
import { DeliverySprintPicker } from "./DeliverySprintPicker";

type AcceptedContext = AcceptedWorkspaceDeliveryContextBrowserProjection;

type ProjectScope = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  projectId: string;
}>;

type SprintScope = ProjectScope & Readonly<{ sprintId: string }>;
type MembershipConflict = Readonly<{ scope: SprintScope; storyId: string; action: "admit" | "remove" }>;

function automaticRunner() {
  const guard = new RemoteCallCoordinationGuard();
  const pending = new Map<string, Promise<unknown>>();
  return <T,>(contextId: string, requestId: string, read: () => Promise<T>): Promise<T> => {
    const key = JSON.stringify([contextId, requestId]);
    const existing = pending.get(key);
    if (existing !== undefined) return existing as Promise<T>;
    const request = guard.dispatchAutomatic(contextId, requestId, read);
    if (request === null) throw new Error("Automatic request coordination is inconsistent");
    const tracked = request.finally(() => pending.delete(key));
    pending.set(key, tracked);
    return tracked;
  };
}

type SprintRequest = Readonly<{
  scope: ProjectScope;
  context: AcceptedContext;
  sprintId: string;
  requestId: string;
  choice: DeliverySprintContextTransportResponse;
}>;

type FailureKind = "denied" | "unavailable" | "conflict" | "failed";

type MenuSelection = Readonly<{
  anchor: HTMLElement;
  scope: SprintScope;
  item: WorkItemTransportProjection;
}>;

function initialContinuation(): string | null {
  return null;
}

function failureKind(error: unknown): FailureKind {
  if (error instanceof Error && "status" in error) {
    if (error.status === 401 || error.status === 403) return "denied";
    if (error.status === 503) return "unavailable";
    if (error.status === 409) return "conflict";
  }
  return "failed";
}

function failureMessage(kind: FailureKind, subject: string): string {
  switch (kind) {
    case "denied":
      return `Access to ${subject} was denied.`;
    case "unavailable":
      return `${subject} is unavailable.`;
    case "conflict":
      return `${subject} could not be loaded because of a conflict.`;
    case "failed":
      return `Unable to load ${subject}.`;
  }
}

function projectScope(context: AcceptedContext | null): ProjectScope | null {
  if (context === null || context.projectId === null) return null;
  return {
    actorId: context.actorId,
    sessionId: context.sessionId,
    workspaceId: context.workspaceId,
    projectId: context.projectId,
  };
}

function sprintScope(context: AcceptedContext | null): SprintScope | null {
  const project = projectScope(context);
  if (project === null || context === null || context.sprint === null) {
    return null;
  }
  if (context.sprint.projectId !== project.projectId) {
    throw new Error("The accepted Sprint does not belong to the accepted Project");
  }
  return { ...project, sprintId: context.sprint.id };
}

function matchesProject(scope: ProjectScope): boolean {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  return (
    current !== null &&
    current.actorId === scope.actorId &&
    current.sessionId === scope.sessionId &&
    current.workspaceId === scope.workspaceId &&
    current.projectId === scope.projectId
  );
}

function matchesSprint(scope: SprintScope): boolean {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  return (
    matchesProject(scope) &&
    current !== null &&
    current.sprint !== null &&
    current.sprint.projectId === scope.projectId &&
    current.sprint.id === scope.sprintId
  );
}

function sameContext(
  left: AcceptedContext | null,
  right: AcceptedContext,
): boolean {
  if (
    left === null ||
    left.actorId !== right.actorId ||
    left.sessionId !== right.sessionId ||
    left.workspaceId !== right.workspaceId ||
    left.projectId !== right.projectId ||
    left.projectName !== right.projectName ||
    left.teamId !== right.teamId ||
    left.perspective !== right.perspective
  ) {
    return false;
  }

  const a = left.sprint;
  const b = right.sprint;
  if (a === null || b === null) {
    if (a !== b) return false;
  } else if (
    a.id !== b.id ||
    a.projectId !== b.projectId ||
    a.teamId !== b.teamId ||
    a.name !== b.name ||
    a.goal !== b.goal ||
    a.state !== b.state ||
    a.startDate !== b.startDate ||
    a.endDate !== b.endDate
  ) {
    return false;
  }

  const x = left.interval;
  const y = right.interval;
  if (x === null || y === null) return x === y;
  return x.startDate === y.startDate && x.endDate === y.endDate;
}

function itemLabel(item: WorkItemTransportProjection): string {
  if (item.title !== undefined) return item.title;
  if (item.workKey !== undefined) return item.workKey;
  return `${item.objectType === "story" ? "Story" : "Task"} ${item.id}`;
}

function ProposedDragHandle({ storyId, label, enabled }: { storyId: string; label: string; enabled: boolean }): React.ReactElement {
  const drag = useDraggable({ id: `proposed:${storyId}`, disabled: !enabled, data: { storyId } });
  return <Button ref={drag.setNodeRef} {...drag.attributes} {...drag.listeners} disabled={!enabled} size="small"
    aria-label={`Drag ${label} to admitted Stories`} sx={{ touchAction: "none", opacity: drag.isDragging ? 0.5 : 1 }}>Drag</Button>;
}

function AdmittedDropArea({ enabled, children }: { enabled: boolean; children: React.ReactNode }): React.ReactElement {
  const drop = useDroppable({ id: "outline-admitted", disabled: !enabled });
  return <Box ref={drop.setNodeRef} sx={{ outline: drop.isOver && enabled ? "2px solid" : undefined,
    outlineColor: "primary.main", minWidth: 0 }}>{children}</Box>;
}

function WorkCard({
  item,
  actorId,
  onInspect,
  onMenu,
}: {
  item: WorkItemTransportProjection;
  actorId: string;
  onInspect(): void;
  onMenu(anchor: HTMLElement): void;
}): React.ReactElement {
  const ownTask = item.objectType === "task" && item.ownerId === actorId;
  const tone = item.objectType === "task"
    ? { surface: "#f1e4d4", edge: "#cda77f" }
    : item.horizon === undefined ? productHorizonTone.later : productHorizonTone[item.horizon];

  return (
    <Paper
      variant="outlined"
      sx={{
        p: 0.875,
        width: item.objectType === "task" ? 144 : "100%",
        flexShrink: 0,
        minWidth: 0,
        borderWidth: ownTask ? 3 : 1,
        borderColor: tone.edge,
        bgcolor: tone.surface,
        borderRadius: "5px",
        overflowWrap: "anywhere",
        "& .MuiTypography-caption": workCardMetaSx,
      }}
    >
      <Stack spacing={0.25}>
        {item.workKey !== undefined && item.title !== undefined && (
          <Typography variant="caption" color="text.secondary">{item.workKey}</Typography>
        )}
        <Button size="small" onClick={onInspect} title={itemLabel(item)}
          sx={{ justifyContent: "flex-start", textAlign: "left", px: 0, py: 0.25, minHeight: 28, color: "text.primary" }}>
          <Box component="span" sx={workCardTitleSx}>{itemLabel(item)}</Box>
        </Button>
        {ownTask && <Typography variant="caption">Your task</Typography>}
        {item.ownerId !== undefined && (
          <Typography variant="caption" noWrap title={`Owner: ${item.ownerId ?? "Unassigned"}`}>
            Owner: {item.ownerId === null ? "Unassigned" : item.ownerId}
          </Typography>
        )}
        {item.workflowStatus !== undefined && (
          <Typography variant="caption">
            Workflow: {item.workflowStatus.replace("_", " ")}
          </Typography>
        )}
        {item.completionPercentage !== undefined && (
          <Typography variant="caption">
            Completion: {item.completionPercentage}%
          </Typography>
        )}
        {item.blocked !== undefined && item.blocked && (
          <Typography variant="caption" sx={{ alignSelf: "start", px: 0.5, borderRadius: "4px",
            bgcolor: "error.main", color: "common.white", fontWeight: 700 }}>Blocked</Typography>
        )}
        {item.reassignmentPending !== undefined && item.reassignmentPending && (
          <Typography variant="caption">Reassignment pending</Typography>
        )}
        {item.taskPoints !== undefined && (
          <Typography variant="caption">
            Task points: {item.taskPoints === null ? "Unestimated" : item.taskPoints}
          </Typography>
        )}
        {item.derivedTaskPoints !== undefined && (
          <Typography variant="caption">
            Task-derived points:{" "}
            {item.derivedTaskPoints.points === null
              ? "Unavailable"
              : item.derivedTaskPoints.points}
            ; {item.derivedTaskPoints.unestimatedTaskCount} unestimated;{" "}
            {item.derivedTaskPoints.complete ? "complete" : "incomplete"}
          </Typography>
        )}
        <Button size="small" aria-label={`Actions for ${itemLabel(item)}`} title="Work item actions"
          onClick={(event) => onMenu(event.currentTarget)}
          sx={{ ...workCardActionSx, alignSelf: "flex-end" }}>⋮</Button>
      </Stack>
    </Paper>
  );
}

export function OutlineView({ onChooseProject, selectionPending = false }: {
  onChooseProject?: () => void;
  selectionPending?: boolean;
} = {}): React.ReactElement {
  const context = UseWorkspaceUiStore((state) => state.acceptedContext);
  const proposalLedger = useProposalLedger();
  const proposalMutation = useProposalMutation();
  const membership = useStoryMembershipMutation();
  const membershipLedger = useStoryMembershipLedger();
  const queryClient = useQueryClient();
  const delivery = React.useMemo(() => new DeliveryScopeInterface(), []);
  const runAutomatic = React.useMemo(() => automaticRunner(), []);
  const explicitReads = React.useRef(new Set<string>());
  const popup = React.useRef<React.ElementRef<typeof SharedObjectPopup>>(null);

  const [search, setSearch] = React.useState("");
  const searchRef = React.useRef(search);
  const [request, setRequest] = React.useState<SprintRequest | null>(null);
  const requestRef = React.useRef<SprintRequest | null>(null);
  const [selectionFailure, setSelectionFailure] = React.useState<{
    context: AcceptedContext;
    kind: FailureKind;
  } | null>(null);
  const [menu, setMenu] = React.useState<MenuSelection | null>(null);
  const [deniedChoicesKey, setDeniedChoicesKey] = React.useState<string | null>(
    null,
  );
  const [deniedWorkKey, setDeniedWorkKey] = React.useState<string | null>(null);
  const [deniedProposedKey, setDeniedProposedKey] = React.useState<string | null>(null);
  const [membershipFeedback, setMembershipFeedback] = React.useState<string | null>(null);
  const [membershipConflicts, setMembershipConflicts] = React.useState<readonly MembershipConflict[]>([]);
  const [dragStory, setDragStory] = React.useState<{ scope: SprintScope; storyId: string } | null>(null);
  const proposalPreparing = React.useRef(new Set<string>());
  const [preparingProposal, setPreparingProposal] = React.useState<ReadonlySet<string>>(new Set());
  const taskOpening = React.useRef(new Set<string>());
  const [openingTask, setOpeningTask] = React.useState<ReadonlySet<string>>(new Set());
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 5 } }), useSensor(KeyboardSensor));
  const reducedMotion = useMediaQuery("(prefers-reduced-motion: reduce)");

  const project = projectScope(context);
  const sprint = sprintScope(context);

  React.useEffect(() => {
    searchRef.current = "";
    setSearch("");
  }, [context?.actorId, context?.sessionId, context?.workspaceId, context?.projectId]);

  const choicesKey = React.useMemo(
    () =>
      [
        "outline",
        "sprint-choices",
        context?.actorId ?? null,
        context?.sessionId ?? null,
        context?.workspaceId ?? null,
        context?.projectId ?? null,
        search,
      ] as const,
    [
      context?.actorId,
      context?.sessionId,
      context?.workspaceId,
      context?.projectId,
      search,
    ],
  );
  const choicesKeyId = JSON.stringify(choicesKey);

  const workKey = React.useMemo(
    () =>
      [
        "outline",
        "work",
        context?.actorId ?? null,
        context?.sessionId ?? null,
        context?.workspaceId ?? null,
        context?.projectId ?? null,
        context?.sprint?.id ?? null,
        "outline",
      ] as const,
    [
      context?.actorId,
      context?.sessionId,
      context?.workspaceId,
      context?.projectId,
      context?.sprint?.id,
    ],
  );
  const workKeyId = JSON.stringify(workKey);

  const proposedKey = React.useMemo(
    () =>
      [
        "outline",
        "proposed-work",
        context?.actorId ?? null,
        context?.sessionId ?? null,
        context?.workspaceId ?? null,
        context?.projectId ?? null,
        context?.sprint?.id ?? null,
      ] as const,
    [
      context?.actorId,
      context?.sessionId,
      context?.workspaceId,
      context?.projectId,
      context?.sprint?.id,
    ],
  );
  const proposedKeyId = JSON.stringify(proposedKey);

  // 
  const choices = useInfiniteQuery({
    queryKey: choicesKey,
    enabled: project !== null && deniedChoicesKey !== choicesKeyId,
    initialPageParam: initialContinuation(),
    retry: false,
    queryFn: async ({ pageParam }) => {
      if (project === null) throw new Error("A Project is required");
      const origin = project;
      const term = search;
      const query: DeliverySprintChoicesTransportQuery =
        pageParam === null
          ? { search: term }
          : { search: term, continuation: pageParam };
      const read = async () => {
        const page = await delivery.discoverSprints(origin, query);
        if (!matchesProject(origin) || searchRef.current !== term) {
          throw new Error("The Sprint chooser request is obsolete");
        }
        return page;
      };
      if (explicitReads.current.has(choicesKeyId)) return read();
      return runAutomatic(
        JSON.stringify([origin.actorId, origin.sessionId, origin.workspaceId]),
        JSON.stringify(["choices", origin.projectId, term, pageParam]), read,
      );
    },
    getNextPageParam: (lastPage) => lastPage.continuation,
  });

  // 
  const work = useInfiniteQuery({
    queryKey: workKey,
    enabled: sprint !== null && deniedWorkKey !== workKeyId,
    initialPageParam: initialContinuation(),
    retry: false,
    queryFn: async ({ pageParam }): Promise<DeliveryWorkTransportPage> => {
      if (sprint === null) throw new Error("A delivery Sprint is required");
      const origin = sprint;
      const read = async () => {
        const result = await delivery.readWork(
          origin,
          pageParam === null
            ? { collection: "outline" }
            : { collection: "outline", continuation: pageParam },
        );
        if (result.collection !== "outline") {
          throw new TypeError("The work page does not match the Outline collection");
        }
        if (!matchesSprint(origin)) {
          throw new Error("The delivery work request is obsolete");
        }
        if (
          result.page.items.some(
            (item) => item.objectType !== "story" && item.objectType !== "task",
          )
        ) {
          throw new TypeError("The Outline page contains a non-delivery work item");
        }
        return result.page;
      };
      if (explicitReads.current.has(workKeyId)) return read();
      return runAutomatic(
        JSON.stringify([origin.actorId, origin.sessionId, origin.workspaceId]),
        JSON.stringify(["outline", origin.projectId, origin.sprintId, pageParam]), read,
      );
    },
    getNextPageParam: (lastPage) => lastPage.continuation,
  });

  const proposed = useInfiniteQuery({
    queryKey: proposedKey,
    enabled: sprint !== null && deniedProposedKey !== proposedKeyId,
    initialPageParam: null as string | null,
    retry: false,
    queryFn: async ({ pageParam }): Promise<ProposedWorkTransportResponse> => {
      if (sprint === null) throw new Error("A delivery Sprint is required");
      const origin = sprint;
      const read = async () => {
        const result = await delivery.readWork(origin, { collection: "proposed",
          ...(pageParam === null ? {} : { continuation: pageParam }) });
        if (result.collection !== "proposed" || !matchesSprint(origin)) {
          throw new Error("The proposed-work request does not match its scope");
        }
        return result.page;
      };
      if (explicitReads.current.has(proposedKeyId)) return read();
      return runAutomatic(
        JSON.stringify([origin.actorId, origin.sessionId, origin.workspaceId]),
        JSON.stringify(["proposed", origin.projectId, origin.sprintId, pageParam]), read,
      );
    },
    getNextPageParam: (page) => page.continuation ?? undefined,
  });

  React.useEffect(() => {
    if (
      choices.error !== null &&
      failureKind(choices.error) === "denied" &&
      deniedChoicesKey !== choicesKeyId
    ) {
      setDeniedChoicesKey(choicesKeyId);
      queryClient.removeQueries({ queryKey: choicesKey, exact: true });
    }
  }, [choices.error, choicesKey, choicesKeyId, deniedChoicesKey, queryClient]);

  React.useEffect(() => {
    if (
      work.error !== null &&
      failureKind(work.error) === "denied" &&
      deniedWorkKey !== workKeyId
    ) {
      setDeniedWorkKey(workKeyId);
      queryClient.removeQueries({ queryKey: workKey, exact: true });
    }
  }, [deniedWorkKey, queryClient, work.error, workKey, workKeyId]);

  React.useEffect(() => {
    if (proposed.error !== null && failureKind(proposed.error) === "denied" &&
        deniedProposedKey !== proposedKeyId) {
      setDeniedProposedKey(proposedKeyId);
      queryClient.removeQueries({ queryKey: proposedKey, exact: true });
    }
  }, [deniedProposedKey, proposed.error, proposedKey, proposedKeyId, queryClient]);

  React.useEffect(() => {
    const pending = requestRef.current;
    if (pending !== null && !sameContext(context, pending.context)) {
      requestRef.current = null;
      setRequest(null);
    }
    setMenu((current) =>
      current !== null && !matchesSprint(current.scope) ? null : current,
    );
  }, [context]);

  React.useEffect(
    () => () => {
      requestRef.current = null;
    },
    [],
  );

  const choicesDenied =
    deniedChoicesKey === choicesKeyId ||
    (choices.error !== null && failureKind(choices.error) === "denied");
  const workDenied =
    deniedWorkKey === workKeyId ||
    (work.error !== null && failureKind(work.error) === "denied");
  const proposedDenied = deniedProposedKey === proposedKeyId ||
    (proposed.error !== null && failureKind(proposed.error) === "denied");

  const choicePages = choicesDenied ? undefined : choices.data?.pages;
  const visibleChoices = choicePages?.flatMap((page) => page.sprints);
  const visibleRequest =
    request !== null && sameContext(context, request.context) ? request : null;

  // 
  function reconcileSprint(
    result: DeliverySprintContextTransportResponse,
    origin: SprintRequest,
  ): void {
    if (
      requestRef.current !== origin ||
      !sameContext(UseWorkspaceUiStore.getState().acceptedContext, origin.context)
    ) {
      return;
    }
    if (
      result.projectId !== origin.scope.projectId ||
      result.sprintId !== origin.sprintId
    ) {
      throw new TypeError("The resolved Sprint does not match its request");
    }

    const next: AcceptedContext = {
      ...origin.context,
      projectId: result.projectId,
      projectName: result.projectName,
      teamId: result.teamId,
      sprint: {
        id: result.sprintId,
        projectId: result.projectId,
        teamId: result.teamId,
        name: result.name,
        goal: result.goal,
        state: result.state,
        startDate: result.startDate,
        endDate: result.endDate,
      },
    };
    requestRef.current = null;
    setRequest(null);
    setSelectionFailure(null);
    UseWorkspaceUiStore.getState().acceptSprint(next);
  }

  function selectSprint(sprintId: string): void {
    if (
      context === null ||
      project === null ||
      selectionPending ||
      choicesDenied ||
      choices.isFetching ||
      choices.isError ||
      visibleChoices === undefined
    ) {
      return;
    }
    const choice = visibleChoices.find(
      (candidate) => candidate.sprintId === sprintId,
    );
    if (choice === undefined) return;

    const origin: SprintRequest = {
      scope: project,
      context,
      sprintId: choice.sprintId,
      requestId: crypto.randomUUID(),
      choice,
    };
    requestRef.current = origin;
    setRequest(origin);
    setSelectionFailure(null);

    void delivery
      .resolveSprint({
        ...origin.scope,
        sprintId: origin.sprintId,
        requestId: origin.requestId,
      })
      .then((result) => reconcileSprint(result, origin))
      .catch((error: unknown) => {
        if (
          requestRef.current !== origin ||
          !sameContext(UseWorkspaceUiStore.getState().acceptedContext, origin.context)
        ) {
          return;
        }
        requestRef.current = null;
        setRequest(null);
        setSelectionFailure({ context: origin.context, kind: failureKind(error) });
      });
  }

  function changeSprintSearch(value: string): void {
    searchRef.current = value;
    setSearch(value);
  }

  function explicitRead(key: string, dispatch: () => Promise<unknown>): void {
    explicitReads.current.add(key);
    void dispatch().finally(() => explicitReads.current.delete(key));
  }

  function loadMoreSprints(): void {
    if (project !== null && choices.hasNextPage && !choices.isFetching) {
      explicitRead(choicesKeyId, () => choices.fetchNextPage({ cancelRefetch: false }));
    }
  }

  function retrySprints(): void {
    if (project === null || choices.isFetching) return;
    if (choicesDenied) {
      setDeniedChoicesKey(null);
      explicitRead(choicesKeyId, () => choices.refetch());
    } else if (choices.isFetchNextPageError && choices.hasNextPage) {
      explicitRead(choicesKeyId, () => choices.fetchNextPage({ cancelRefetch: false }));
    } else {
      explicitRead(choicesKeyId, () => choices.refetch());
    }
  }

  function loadMore(): void {
    if (sprint !== null && work.hasNextPage && !work.isFetching) {
      explicitRead(workKeyId, () => work.fetchNextPage({ cancelRefetch: false }));
    }
  }

  function retryWork(): void {
    if (sprint === null || work.isFetching) return;
    if (workDenied) {
      setDeniedWorkKey(null);
      explicitRead(workKeyId, () => work.refetch());
    } else if (work.isFetchNextPageError && work.hasNextPage) {
      explicitRead(workKeyId, () => work.fetchNextPage({ cancelRefetch: false }));
    } else {
      explicitRead(workKeyId, () => work.refetch());
    }
  }

  function retryProposed(): void {
    if (sprint === null || proposed.isFetching) return;
    if (proposedDenied) {
      setDeniedProposedKey(null);
      explicitRead(proposedKeyId, () => proposed.refetch());
    } else if (proposed.isFetchNextPageError && proposed.hasNextPage) {
      explicitRead(proposedKeyId, () => proposed.fetchNextPage({ cancelRefetch: false }));
    } else {
      explicitRead(proposedKeyId, () => proposed.refetch());
    }
  }

  // 
  function openItem(scope: SprintScope, item: WorkItemTransportProjection, details = false): void {
    if (
      !matchesSprint(scope) ||
      (item.objectType !== "story" && item.objectType !== "task")
    ) {
      return;
    }
    const handle = popup.current;
    if (handle === null) throw new Error("The shared object popup is not mounted");
    const origin = {
      actorId: scope.actorId,
      sessionId: scope.sessionId,
      workspaceId: scope.workspaceId,
      projectId: scope.projectId,
      sprintId: scope.sprintId,
      objectType: item.objectType,
      objectId: item.id,
      revision: item.revision,
      ...(item.parentId !== undefined ? { parentId: item.parentId } : {}),
    };
    if (details) handle.openDetails(origin);
    else handle.open(origin);
  }

  const selectedId = visibleRequest?.sprintId ?? context?.sprint?.id ?? "";
  const selectedLabel =
    visibleRequest !== null
      ? visibleRequest.choice.name
      : context?.sprint?.name;

  const pages = workDenied ? undefined : work.data?.pages;
  const proposedPages = proposedDenied ? undefined : proposed.data?.pages;
  const items = pages?.flatMap((page) => page.items);
  const stories = items?.filter((item) => item.objectType === "story");
  const tasks = items?.filter((item) => item.objectType === "task");
  const storyIds = new Set(stories?.map((story) => story.id));
  const ungroupedTasks = tasks?.filter(
    (task) => task.parentId === undefined || !storyIds.has(task.parentId),
  );

  function currentCreationItem(origin: SprintScope, storyId: string, collection: "proposed" | "admitted"): WorkItemTransportProjection | null {
    if (!matchesSprint(origin) || requestRef.current !== null || proposalMutation === null || membership === null ||
        proposalMutation.isBlocked(origin.workspaceId, storyId) || proposalPreparing.current.has(storyId) ||
        membership.getLedger().entries.some((entry) => entry.workspaceId === origin.workspaceId && entry.projectId === origin.projectId &&
          entry.sprintId === origin.sprintId && entry.storyId === storyId)) return null;
    const key = collection === "proposed" ? proposedKey : workKey;
    const state = queryClient.getQueryState(key);
    if (state?.status !== "success" || state.fetchStatus !== "idle" || state.isInvalidated) return null;
    const item = collection === "proposed"
      ? queryClient.getQueryData<InfiniteData<ProposedWorkTransportResponse>>(key)?.pages.flatMap((page) => page.items)
          .find((entry) => entry.storyId === storyId)?.story
      : queryClient.getQueryData<InfiniteData<DeliveryWorkTransportPage>>(key)?.pages.flatMap((page) => page.items)
          .find((entry) => entry.objectType === "story" && entry.id === storyId);
    if (item === undefined || item.objectType !== "story") return null;
    const allowed = (field: string | null) => item.controls.some((control) => control.actorId === origin.actorId &&
      control.workspaceId === origin.workspaceId && control.resourceId === item.id && control.resourceRevision === item.revision &&
      control.action === "delivery_task_create" && control.field === field && control.relationship === null && control.decision === "allowed");
    return [null, "workKey", "title", "description", "completionCriteria"].every(allowed) ? item : null;
  }

  function addTask(origin: SprintScope, storyId: string, collection: "proposed" | "admitted"): void {
    const item = currentCreationItem(origin, storyId, collection);
    const handle = popup.current;
    if (item === null || handle === null || taskOpening.current.has(storyId)) return;
    const snapshot = JSON.stringify(item);
    taskOpening.current.add(storyId); setOpeningTask(new Set(taskOpening.current));
    const current = () => {
      const latest = currentCreationItem(origin, storyId, collection);
      return latest !== null && JSON.stringify(latest) === snapshot;
    };
    void handle.openTaskCreation({ ...origin, objectType: "story", objectId: storyId, revision: item.revision,
      ...(item.parentId === undefined ? {} : { parentId: item.parentId }),
      ...(item.productId === undefined ? {} : { productId: item.productId }) }, current).catch(() => {
        if (matchesSprint(origin)) setMembershipFeedback("Task creation could not be opened. Check the Story and its current permissions.");
      }).finally(() => { taskOpening.current.delete(storyId); setOpeningTask(new Set(taskOpening.current)); });
  }

  function currentProposalRemoval(origin: SprintScope, storyId: string) {
    if (proposalMutation === null || membership === null || !matchesSprint(origin) || requestRef.current !== null ||
        proposalMutation.isBlocked(origin.workspaceId, storyId) || proposalPreparing.current.has(storyId) ||
        membership.getLedger().entries.some((entry) => entry.workspaceId === origin.workspaceId && entry.projectId === origin.projectId &&
          entry.sprintId === origin.sprintId && entry.storyId === storyId)) return null;
    const state = queryClient.getQueryState<InfiniteData<ProposedWorkTransportResponse>>(proposedKey);
    if (state?.status !== "success" || state.fetchStatus !== "idle" || state.isInvalidated || state.data === undefined) return null;
    const entry = state.data.pages.flatMap((page) => page.items).find((value) => value.storyId === storyId);
    const evidence = entry?.proposalRemoval;
    if (entry === undefined || evidence === undefined || entry.projectRevision === undefined ||
        entry.projectId !== origin.projectId || entry.sprintId !== origin.sprintId ||
        entry.story.id !== storyId || entry.story.revision !== entry.storyRevision ||
        entry.story.proposal?.proposalId !== entry.proposalId || entry.story.proposal.revision !== entry.proposalRevision ||
        entry.story.proposal.projectId !== origin.projectId || entry.story.proposal.sprintId !== origin.sprintId) return null;
    const allowed = (control: typeof evidence.sourceControl, action: string, resourceId: string, revision: number) =>
      control.actorId === origin.actorId && control.workspaceId === origin.workspaceId && control.resourceId === resourceId &&
      control.resourceRevision === revision && control.action === action && control.field === null &&
      control.relationship === null && control.decision === "allowed";
    if (!allowed(evidence.sourceControl, "proposal_plan_source", storyId, entry.storyRevision) ||
        !allowed(evidence.projectControl, "sprint_plan", origin.projectId, entry.projectRevision)) return null;
    return entry;
  }

  async function removeProposal(origin: SprintScope, storyId: string): Promise<void> {
    if (proposalMutation === null) return;
    const entry = currentProposalRemoval(origin, storyId);
    if (entry?.proposalRemoval === undefined) return;
    const productId = entry.proposalRemoval.productId;
    const draft: ProposalDraft = { origin: { actorId: origin.actorId, workspaceId: origin.workspaceId, productId,
      sourceType: "story", sourceId: storyId, affectedStoryIds: [storyId], formerDestinations: [{
        workspaceId: origin.workspaceId, storyId, proposalId: entry.proposalId, projectId: origin.projectId,
        sprintId: origin.sprintId, revision: entry.proposalRevision }] },
      proposal: { operationKind: "proposal.story.remove", intent: { productId, storyId,
        formerProposalId: entry.proposalId, formerSprintId: origin.sprintId }, expectedRevisions: [
          { resourceType: "story", resourceId: storyId, revision: entry.storyRevision },
          { resourceType: "story_proposal", resourceId: entry.proposalId, revision: entry.proposalRevision }] } };
    const snapshot = JSON.stringify(entry);
    proposalPreparing.current.add(storyId); setPreparingProposal(new Set(proposalPreparing.current)); setMembershipFeedback(null);
    try {
      const submission = await proposalMutation.prepareSubmission(draft);
      proposalPreparing.current.delete(storyId);
      const latest = currentProposalRemoval(origin, storyId);
      proposalPreparing.current.add(storyId);
      if (latest === null || JSON.stringify(latest) !== snapshot) throw new Error("Proposal evidence changed");
      await proposalMutation.remove(submission);
      if (matchesSprint(origin)) setMembershipFeedback("Proposal removal confirmed.");
    } catch {
      if (matchesSprint(origin)) setMembershipFeedback(proposalMutation.isBlocked(origin.workspaceId, storyId)
        ? "Proposal outcome is uncertain. Recover the original operation before retrying."
        : "The proposal was not removed. Reload the proposed work before retrying.");
    } finally {
      proposalPreparing.current.delete(storyId); setPreparingProposal(new Set(proposalPreparing.current));
    }
  }

  function recoverProposal(origin: SprintScope, storyId: string): void {
    const submission = proposalMutation?.getSubmission(origin.workspaceId, storyId);
    if (proposalMutation === null || submission === null || submission === undefined || !matchesSprint(origin) ||
        !submission.origin.formerDestinations.some((former) => former.projectId === origin.projectId && former.sprintId === origin.sprintId)) return;
    void proposalMutation.recover(submission).then(() => {
      if (matchesSprint(origin)) setMembershipFeedback("The proposal outcome was recovered.");
    }).catch(() => { if (matchesSprint(origin)) setMembershipFeedback("The proposal outcome remains uncertain."); });
  }

  function guarded(origin: SprintScope, storyId: string): "pending" | "uncertain" | null {
    const phase = membershipLedger?.entries.find((entry) => entry.workspaceId === origin.workspaceId &&
      entry.projectId === origin.projectId && entry.sprintId === origin.sprintId && entry.storyId === storyId)?.operation.phase;
    return phase === "pending" || phase === "uncertain" ? phase : null;
  }

  function currentMembershipItem(origin: SprintScope, storyId: string, action: "admit" | "remove"): WorkItemTransportProjection | null {
    if (membership === null || proposalMutation === null || !matchesSprint(origin) || requestRef.current !== null ||
        proposalPreparing.current.has(storyId) ||
        membershipConflicts.some((conflict) => conflict.scope.workspaceId === origin.workspaceId &&
          conflict.scope.projectId === origin.projectId && conflict.scope.sprintId === origin.sprintId &&
          conflict.storyId === storyId && conflict.action === action) ||
        proposalGuardStatus(proposalMutation.getLedger(), origin.workspaceId, storyId) !== null ||
        membership.getLedger().entries.some((entry) => entry.workspaceId === origin.workspaceId && entry.projectId === origin.projectId &&
          entry.sprintId === origin.sprintId && entry.storyId === storyId)) return null;
    const key = action === "admit" ? proposedKey : workKey;
    const state = queryClient.getQueryState(key);
    if (state?.status !== "success" || state.fetchStatus !== "idle" || state.isInvalidated) return null;
    let item: WorkItemTransportProjection | undefined;
    if (action === "admit") {
      const data = queryClient.getQueryData<InfiniteData<ProposedWorkTransportResponse>>(key);
      const entry = data?.pages.flatMap((page) => page.items).find((candidate) => candidate.storyId === storyId);
      if (entry?.eligible !== true || entry.sprintRevision === undefined || entry.story.revision !== entry.storyRevision ||
          entry.story.membershipRevisions?.find((revision) => revision.resourceType === "sprint" && revision.resourceId === origin.sprintId)?.revision !== entry.sprintRevision ||
          entry.story.membershipRevisions?.find((revision) => revision.resourceType === "story_proposal" && revision.resourceId === entry.proposalId)?.revision !== entry.proposalRevision) return null;
      item = entry.story;
    } else {
      const data = queryClient.getQueryData<InfiniteData<DeliveryWorkTransportPage>>(key);
      item = data?.pages.flatMap((page) => page.items).find((candidate) => candidate.objectType === "story" && candidate.id === storyId);
    }
    if (item === undefined || item.membershipRevisions === undefined ||
        !item.controls.some((control) => control.actorId === origin.actorId && control.workspaceId === origin.workspaceId &&
          control.resourceId === storyId && control.resourceRevision === item!.revision &&
          control.action === (action === "admit" ? "story_admit" : "story_remove") && control.field === null &&
          control.relationship === null && control.decision === "allowed")) return null;
    return item;
  }

  function submitMembership(origin: SprintScope, item: WorkItemTransportProjection, action: "admit" | "remove"): void {
    if (membership === null || item.membershipRevisions === undefined) return;
    const captured = JSON.stringify(item);
    const current = () => {
      const latest = currentMembershipItem(origin, item.id, action);
      return latest !== null && JSON.stringify(latest) === captured;
    };
    if (!current()) { setMembershipFeedback("The Story or its permissions changed. Reload before trying again."); return; }
    setMembershipFeedback(null);
    void membership.submit({ ...origin, storyId: item.id }, action, item.membershipRevisions, current).then((result) => {
      if (result === "rejected") setMembershipConflicts((previous) => [...previous, { scope: origin, storyId: item.id, action }]);
      if (!matchesSprint(origin)) return;
      setMembershipFeedback(result === "confirmed" ? "Sprint membership confirmed." : result === "rejected"
        ? "The membership change was rejected. Reload the current work before retrying."
        : "The membership outcome is uncertain. Recover it before making another change.");
    }).catch(() => { if (matchesSprint(origin)) setMembershipFeedback("The membership change could not be started. Check the current work and permissions."); });
  }

  function recoverMembership(origin: SprintScope, storyId: string): void {
    if (membership === null || !matchesSprint(origin)) return;
    const retained = membership.getLedger().entries.find((entry) => entry.workspaceId === origin.workspaceId &&
      entry.projectId === origin.projectId && entry.sprintId === origin.sprintId && entry.storyId === storyId);
    void membership.recover({ ...origin, storyId }).then((result) => {
      if (result === "rejected" && retained !== undefined) setMembershipConflicts((previous) => [...previous, { scope: origin, storyId,
        action: retained.operation.command.operationKind === "story.membership.admit" ? "admit" : "remove" }]);
      if (matchesSprint(origin)) {
        setMembershipFeedback(result === "confirmed" ? "Sprint membership confirmed." :
          result === "rejected" ? "The membership change was rejected. Reload the current work before retrying." : "The membership outcome remains uncertain.");
      }
    }).catch(() => { if (matchesSprint(origin)) setMembershipFeedback("The membership outcome remains uncertain."); });
  }

  function reloadMembershipConflict(conflict: MembershipConflict): void {
    if (!matchesSprint(conflict.scope)) return;
    const reload = conflict.action === "admit" ? proposed.refetch() : work.refetch();
    void reload.then((result) => {
      if (result.isSuccess && matchesSprint(conflict.scope)) {
        setMembershipConflicts((current) => current.filter((entry) => entry !== conflict));
        setMembershipFeedback(null);
      }
    });
  }

  function dragStart(event: DragStartEvent): void {
    const storyId = event.active.data.current?.storyId;
    if (sprint !== null && typeof storyId === "string" && currentMembershipItem(sprint, storyId, "admit") !== null) setDragStory({ scope: sprint, storyId });
  }
  function dragEnd(event: DragEndEvent): void {
    const drag = dragStory;
    setDragStory(null);
    if (drag === null || !matchesSprint(drag.scope) || event.active.data.current?.storyId !== drag.storyId || event.over?.id !== "outline-admitted") return;
    const item = currentMembershipItem(drag.scope, drag.storyId, "admit");
    if (item !== null) submitMembership(drag.scope, item, "admit");
  }

  function card(item: WorkItemTransportProjection, index: number): React.ReactNode {
    if (sprint === null) return null;
    const origin = sprint;
    return (
      <WorkCard
        key={`${item.objectType}:${item.id}:${index}`}
        item={item}
        actorId={origin.actorId}
        onInspect={() => openItem(origin, item)}
        onMenu={(anchor) => setMenu({ anchor, scope: origin, item })}
      />
    );
  }

  return (
    <DndContext sensors={sensors} onDragStart={dragStart} onDragEnd={dragEnd} onDragCancel={() => setDragStory(null)}>
    <Box component="section" aria-labelledby="outline-title" sx={{ p: { xs: 1.5, sm: 2 }, minWidth: 0 }}>
      <Stack spacing={1.5}>
        <Typography id="outline-title" variant="h5" component="h1">
          Outline
        </Typography>
        {membershipFeedback !== null && <Alert severity="info" onClose={() => setMembershipFeedback(null)}>{membershipFeedback}</Alert>}
        {membershipConflicts.filter((conflict) => matchesSprint(conflict.scope)).map((conflict) => (
          <Alert severity="warning" key={`${conflict.scope.sprintId}:${conflict.storyId}:${conflict.action}`}
            action={<Button color="inherit" size="small" onClick={() => reloadMembershipConflict(conflict)}>Reload work</Button>}>
            Reload Story {conflict.storyId} before retrying the rejected membership change.
          </Alert>
        ))}
        {sprint !== null && proposalLedger?.entries.filter((entry, index, entries) => {
          if (entry.workspaceId !== sprint.workspaceId || entries.findIndex((other) =>
              other.operation.command.operationId === entry.operation.command.operationId) !== index) return false;
          const submission = proposalMutation?.getSubmission(entry.workspaceId, entry.storyId);
          return submission?.origin.formerDestinations.some((former) => former.projectId === sprint.projectId && former.sprintId === sprint.sprintId) === true;
        }).map((entry) => (
          <Alert key={entry.operation.command.operationId} severity={entry.operation.phase === "uncertain" ? "warning" : "info"}
            action={entry.operation.phase === "uncertain" ? <Button color="inherit" size="small"
              onClick={() => recoverProposal(sprint, entry.storyId)}>Recover</Button> : undefined}>
            Story {entry.storyId}: proposal {entry.operation.phase === "uncertain" ? "outcome uncertain" : "change pending"}.
          </Alert>
        ))}
        {sprint !== null && membershipLedger?.entries.filter((entry) => entry.workspaceId === sprint.workspaceId &&
          entry.projectId === sprint.projectId && entry.sprintId === sprint.sprintId).map((entry) => (
          <Alert key={entry.operation.command.operationId} severity={entry.operation.phase === "uncertain" ? "warning" : "info"}
            action={entry.operation.phase === "uncertain" ? <Button color="inherit" size="small"
              onClick={() => recoverMembership(sprint, entry.storyId)}>Recover</Button> : undefined}>
            Story {entry.storyId}: membership {entry.operation.phase === "uncertain" ? "outcome uncertain" : "change pending"}.
          </Alert>
        ))}

        <DeliverySprintPicker key={context?.projectId ?? ""} choices={visibleChoices ?? []} selectedId={selectedId}
          selectedName={selectedLabel} disabled={project === null || selectionPending || visibleRequest !== null || choicesDenied}
          loading={choices.isFetching}
          error={choicesDenied || choices.isError ? failureMessage(choicesDenied ? "denied" : failureKind(choices.error), "Sprint choices") : undefined}
          search={search} onSearch={changeSprintSearch} onSelect={selectSprint}
          onMore={choices.hasNextPage && !choicesDenied ? loadMoreSprints : undefined} onRetry={retrySprints} />

        {project === null ? (
          <Alert severity="info" action={onChooseProject && <Button color="inherit" size="small"
            onClick={onChooseProject} disabled={selectionPending}>Select project</Button>}>
            Select a Project to discover delivery Sprints.
          </Alert>
        ) : (
          <>
            {choices.isFetching && (
              <Box display="flex" alignItems="center" gap={1}>
                <CircularProgress size={18} />
                <Typography>Loading Sprint choices</Typography>
              </Box>
            )}
            {(choicesDenied || choices.isError) && (
              <Alert
                severity={choicesDenied ? "error" : "warning"}
                action={
                  <Button color="inherit" size="small" onClick={retrySprints}>
                    Retry
                  </Button>
                }
              >
                {failureMessage(
                  choicesDenied ? "denied" : failureKind(choices.error),
                  "Sprint choices",
                )}
                {choicePages !== undefined && " Previously loaded choices are stale."}
              </Alert>
            )}
            {!choices.isFetching &&
              !choices.isError &&
              !choicesDenied &&
              visibleChoices !== undefined &&
              visibleChoices.length === 0 && (
                <Typography>
                  {choices.hasNextPage
                    ? "No choices in the loaded pages."
                    : "No matching delivery Sprints."}
                </Typography>
              )}
            {choices.hasNextPage && !choicesDenied && (
              <Button
                onClick={loadMoreSprints}
                disabled={choices.isFetching}
                sx={{ alignSelf: "flex-start" }}
              >
                Load more Sprints
              </Button>
            )}
          </>
        )}

        {visibleRequest !== null && (
          <Typography>Resolving {visibleRequest.choice.name}…</Typography>
        )}
        {selectionFailure !== null &&
          sameContext(context, selectionFailure.context) && (
            <Alert severity="warning">
              {failureMessage(selectionFailure.kind, "Sprint selection")} The
              previous selection remains in place.
            </Alert>
          )}

        {sprint === null || context === null || context.sprint === null ? (
          <Typography>Select a Sprint to inspect its delivery work.</Typography>
        ) : (
          <>
            <Box>
              <Typography variant="h6">{context.sprint.name}</Typography>
              <Typography variant="body2">
                {context.projectName === undefined
                  ? "Project name not disclosed."
                  : context.projectName === null
                    ? "Project name unavailable."
                    : `Project: ${context.projectName}`}
              </Typography>
              <Typography variant="body2">
                {context.sprint.startDate}–{context.sprint.endDate} ·{" "}
                {context.sprint.state} · Team {context.sprint.teamId}
              </Typography>
            </Box>

            <Box
              sx={{
                display: "grid",
                gridTemplateColumns: { xs: "minmax(0, 1fr)", md: "190px minmax(0, 1fr)" },
                gap: 1.5,
                minWidth: 0,
              }}
            >
              <Stack component="aside" spacing={1.25} sx={{ minWidth: 0, maxHeight: { md: "70vh" }, overflow: "auto" }}>
                <Paper variant="outlined" sx={{ borderRadius: "6px", overflow: "hidden", flexShrink: 0 }}>
                  <Typography variant="body2" component="div" sx={{ overflowWrap: "anywhere" }}>
                    <Box component="span" sx={{ display: "block", px: 1, py: 0.875, bgcolor: "#eceef4",
                      borderBottom: 1, borderColor: "divider", textAlign: "center", fontWeight: 700 }}>Sprint goal{context.sprint.goal ? ":" : ""}</Box>
                    {" "}
                    <Box component="span" sx={{ display: "block", p: 1 }}>
                      {context.sprint.goal === undefined ? "Not disclosed." :
                        context.sprint.goal === null ? "Unavailable." : context.sprint.goal || "No Sprint goal."}
                    </Box>
                  </Typography>
                </Paper>
                <Paper variant="outlined" sx={{ borderRadius: "6px", flexShrink: 0, minWidth: 0 }}>
                <Typography variant="subtitle2" sx={{ px: 1, py: 0.875, bgcolor: productHorizonTone.now.surface,
                  borderBottom: 1, borderColor: "divider", textAlign: "center" }}>Proposed work</Typography>
                <Box sx={{ p: 1 }}>
                {proposed.isFetching && <Typography>Loading proposed work</Typography>}
                {(proposedDenied || proposed.isError) && (
                  <Alert
                    severity={proposedDenied ? "error" : "warning"}
                    action={
                      <Button color="inherit" size="small" onClick={retryProposed}>
                        Retry
                      </Button>
                    }
                  >
                    {failureMessage(proposedDenied ? "denied" : failureKind(proposed.error), "proposed work")}
                    {proposedPages !== undefined && " Previously loaded proposals may be stale."}
                  </Alert>
                )}
                {proposedPages?.map((page, pageIndex) => (
                  <Box key={pageIndex} sx={{ mt: 1 }}>
                    <Typography variant="caption" display="block">
                      Provisional points: {page.provisionalPoints ?? "Unavailable"};{" "}
                      {page.unestimatedStoryCount === null ? "unestimated count unavailable" :
                        `${page.unestimatedStoryCount} unestimated`};{" "}
                      {page.provisionalTotalComplete ? "complete" : "incomplete"}.
                    </Typography>
                    {page.items.map((entry) => (
                      <Box key={entry.proposalId} sx={{ mt: 1, p: 0.75, border: 1, borderRadius: "5px",
                        borderColor: productHorizonTone[entry.story.horizon ?? "now"].edge,
                        bgcolor: productHorizonTone[entry.story.horizon ?? "now"].surface,
                        "& .MuiButton-root": { px: 0.5 } }}>
                        <Button size="small" onClick={() => openItem(sprint, entry.story)} title={itemLabel(entry.story)}
                          sx={{ width: "100%", justifyContent: "flex-start", textAlign: "left", color: "text.primary" }}>
                          <Box component="span" sx={workCardTitleSx}>{itemLabel(entry.story)}</Box>
                        </Button>
                        <Button size="small" disabled={currentMembershipItem(sprint, entry.story.id, "admit") === null}
                          onClick={() => submitMembership(sprint, entry.story, "admit")}>+ Sprint</Button>
                        <ProposedDragHandle storyId={entry.story.id} label={itemLabel(entry.story)}
                          enabled={currentMembershipItem(sprint, entry.story.id, "admit") !== null} />
                        <Button size="small" disabled={preparingProposal.has(entry.story.id) || currentProposalRemoval(sprint, entry.story.id) === null}
                          onClick={() => { void removeProposal(sprint, entry.story.id); }}>Remove proposal</Button>
                        <Button size="small" disabled={openingTask.has(entry.story.id) || currentCreationItem(sprint, entry.story.id, "proposed") === null}
                          onClick={() => addTask(sprint, entry.story.id, "proposed")}>Add Task</Button>
                        {guarded(sprint, entry.story.id) !== null && <Typography variant="caption" display="block">
                          Membership {guarded(sprint, entry.story.id) === "pending" ? "pending" : "outcome uncertain"}
                        </Typography>}
                        {proposalGuardStatus(proposalLedger, sprint.workspaceId, entry.story.id) !== null && (
                          <Typography variant="caption" display="block">
                            {proposalGuardStatus(proposalLedger, sprint.workspaceId, entry.story.id) === "pending"
                              ? "Proposal pending" : "Proposal outcome uncertain"}
                          </Typography>
                        )}
                        <Typography variant="caption" display="block">
                          {entry.eligible === null ? "Eligibility unavailable" :
                            entry.eligible ? "Eligible" : "Ineligible"}
                          {entry.provisionalPoints !== undefined &&
                            ` · Provisional points: ${entry.provisionalPoints === null ? "Unestimated" : entry.provisionalPoints}`}
                        </Typography>
                      </Box>
                    ))}
                    {!page.complete && <Typography variant="caption">Results are incomplete.</Typography>}
                  </Box>
                ))}
                {proposedPages !== undefined && proposedPages.every((page) => page.items.length === 0) &&
                  !proposed.hasNextPage && proposedPages.every((page) => page.complete) &&
                  <Typography variant="body2">No proposed work.</Typography>}
                {proposed.hasNextPage && !proposedDenied && (
                  <Button size="small" disabled={proposed.isFetching}
                    onClick={() => explicitRead(proposedKeyId, () => proposed.fetchNextPage({ cancelRefetch: false }))}>
                    Load more proposed work
                  </Button>
                )}
                </Box>
                </Paper>
              </Stack>

              <AdmittedDropArea enabled={dragStory !== null && matchesSprint(dragStory.scope) && currentMembershipItem(dragStory.scope, dragStory.storyId, "admit") !== null}>
              <Paper
                component="section"
                aria-label="User Stories"
                variant="outlined"
                sx={{ minWidth: 0, maxHeight: "70vh", overflow: "auto", borderRadius: "6px" }}
              >
                <Box sx={{ display: "grid", gridTemplateColumns: "148px minmax(176px, 1fr)", minWidth: 324,
                  position: "sticky", top: 0, zIndex: 1, borderBottom: 1, borderColor: "divider" }}>
                  <Typography variant="subtitle2" sx={{ px: 1.25, py: 1.25, textAlign: "center",
                    bgcolor: productHorizonTone.now.surface, borderRight: 1, borderColor: "divider" }}>User Stories</Typography>
                  <Typography variant="subtitle2" sx={{ px: 1.25, py: 1.25, bgcolor: productHorizonTone.next.surface }}>Tasks</Typography>
                </Box>
                <Stack spacing={0} sx={{ "& > :not(.outline-story-row)": { m: 1 } }}>
                  {work.isFetching && (
                    <Box display="flex" alignItems="center" gap={1}>
                      <CircularProgress size={18} />
                      <Typography>Loading admitted work</Typography>
                    </Box>
                  )}
                  {(workDenied || work.isError) && (
                    <Alert
                      severity={workDenied ? "error" : "warning"}
                      action={
                        <Button color="inherit" size="small" onClick={retryWork}>
                          Retry
                        </Button>
                      }
                    >
                      {failureMessage(
                        workDenied ? "denied" : failureKind(work.error),
                        "admitted work and totals",
                      )}
                      {pages !== undefined &&
                        " Previously loaded work and totals may be stale."}
                    </Alert>
                  )}
                  {pages?.map((page, index) => (
                    <Typography key={index} variant="body2">
                      Page {index + 1} reported Task-derived points:{" "}
                      {page.derivedTaskPoints === null ? (
                        "Unavailable."
                      ) : (
                        <>
                          {page.derivedTaskPoints.points === null
                            ? "Unavailable"
                            : page.derivedTaskPoints.points}
                          ; {page.derivedTaskPoints.unestimatedTaskCount} unestimated;{" "}
                          {page.derivedTaskPoints.complete ? "complete" : "incomplete"}.
                        </>
                      )}
                    </Typography>
                  ))}
                  {work.hasNextPage && !workDenied && (
                    <Typography variant="body2">
                      More admitted work is available; the loaded pages are not
                      the complete Sprint.
                    </Typography>
                  )}
                  {stories !== undefined && tasks !== undefined && (
                    <>
                      {stories.length === 0 && tasks.length === 0 && (
                        <Typography>
                          {work.hasNextPage
                            ? "No work in the loaded pages."
                            : "No admitted work."}
                        </Typography>
                      )}
                      {stories.map((story, index) => (
                        <Box
                          key={`story-row:${story.id}:${index}`}
                          className="outline-story-row"
                          sx={{
                            display: "grid",
                            gridTemplateColumns: "148px minmax(176px, 1fr)",
                            minWidth: 324,
                            borderTop: 1,
                            borderColor: "divider",
                          }}
                        >
                          <Box sx={{ p: 1, borderRight: 1, borderColor: "divider" }}>{card(story, index)}</Box>
                          <Box sx={{ display: "flex", alignItems: "flex-start", gap: 1, minWidth: 0, p: 1, overflowX: "auto" }}>
                            {tasks
                              .filter((task) => task.parentId === story.id)
                              .map((task, taskIndex) => card(task, taskIndex))}
                          </Box>
                        </Box>
                      ))}
                      {ungroupedTasks !== undefined && ungroupedTasks.length > 0 && (
                        <Box>
                          <Typography variant="body2">
                            Tasks whose Story is not in the loaded pages
                          </Typography>
                          <Box sx={{ display: "flex", gap: 1, overflowX: "auto" }}>
                            {ungroupedTasks.map((task, index) => card(task, index))}
                          </Box>
                        </Box>
                      )}
                    </>
                  )}
                  {work.hasNextPage && !workDenied && (
                    <Button
                      onClick={loadMore}
                      disabled={work.isFetching}
                      sx={{ alignSelf: "flex-start" }}
                    >
                      Load more work
                    </Button>
                  )}
                </Stack>
              </Paper>
              </AdmittedDropArea>
            </Box>
          </>
        )}
      </Stack>

      <Menu
        anchorEl={menu?.anchor ?? null}
        open={menu !== null}
        onClose={() => setMenu(null)}
      >
        {menu !== null && (
          <MenuItem
            onClick={() => {
              const selected = menu;
              setMenu(null);
              openItem(selected.scope, selected.item);
            }}
          >
            Edit {menu.item.objectType === "story" ? "Story" : "Task"}
          </MenuItem>
        )}
        {menu !== null && (
          <MenuItem onClick={() => {
            const selected = menu;
            setMenu(null);
            openItem(selected.scope, selected.item, true);
          }}>
            Activity and attachments
          </MenuItem>
        )}
        {menu !== null && menu.item.objectType === "story" && (
          <MenuItem disabled={openingTask.has(menu.item.id) || currentCreationItem(menu.scope, menu.item.id, "admitted") === null} onClick={() => {
            const selected = menu;
            setMenu(null);
            addTask(selected.scope, selected.item.id, "admitted");
          }}>Add Task</MenuItem>
        )}
        {menu !== null && menu.item.objectType === "story" && (
          <MenuItem disabled={currentMembershipItem(menu.scope, menu.item.id, "remove") === null} onClick={() => {
            const selected = menu;
            setMenu(null);
            submitMembership(selected.scope, selected.item, "remove");
          }}>Remove from Sprint</MenuItem>
        )}
      </Menu>
      <SharedObjectPopup ref={popup} onClose={() => {}} />
    </Box>
    <DragOverlay dropAnimation={reducedMotion ? null : undefined}>{dragStory !== null ? <Paper sx={{ p: 1 }}>{(() => {
      const item = proposedPages?.flatMap((page) => page.items).find((entry) => entry.storyId === dragStory.storyId)?.story;
      return item === undefined ? "Proposed Story" : itemLabel(item);
    })()}</Paper> : null}</DragOverlay>
    </DndContext>
  );
}

/*  */
