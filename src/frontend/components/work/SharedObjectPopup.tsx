import * as React from "react";
import { collaborationFeedback, proposalGuardStatus, taskExecutionGuardStatus, useCollaborationMutation, useOptionalTaskExecutionMutation, useProposalLedger, useProposalMutation, useTaskExecutionLedger } from "../../coordinators/SessionBootstrapCoordinator";
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Controller, useForm } from "react-hook-form";
import {
  Alert,
  Box,
  Button,
  CircularProgress,
  Checkbox,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  Divider,
  FormControlLabel,
  List,
  ListItem,
  ListItemText,
  MenuItem,
  Stack,
  TextField,
  Typography,
} from "@mui/material";

import { ProductBacklogInterface } from "../../api/ProductBacklogInterface";
import { DeliveryScopeInterface } from "../../api/DeliveryScopeInterface";
import { buildTaskExecutionCommand, TaskExecutionCommandError } from "../../api/TaskExecutionInterface";
import type { TaskExecutionIntent } from "../../api/recoverableCommandContracts";
import { RemoteCallCoordinationGuard } from "../../api/RemoteCallCoordinationGuard";
import { CollaborationInterface } from "../../api/CollaborationInterface";
import { isNonblankBlockerReason } from "../../api/collaborationSchemas";
import { PlanProposalInterface } from "../../api/PlanProposalInterface";
import type { ProposalAffectedStory, ProposalExpectedRevision } from "../../api/recoverableCommandContracts";
import type { ProposalDraft } from "../../mutations/ProposalMutation";
import type { ClientResult } from "../../api/ProductBacklogInterface";
import type { WorkCommentTransportRequest } from "../../api/collaborationSchemas";
import { ObjectSaveMutation, type ObjectSaveSubmission } from "../../mutations/ObjectSaveMutation";
import { CommentMutation, type CommentSubmissionContext } from "../../mutations/CommentMutation";
import type { TaskWorkflowBrowserCategory } from "../../models/browserCategories";
import type {
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  CanonicalDiscussionBrowserProjection,
  CanonicalWorkItemBrowserProjection,
  ScopedControlAccessBrowserProjection,
} from "../../models/browserProjections";
import type { BrowserJsonValue, ProductHorizonBrowserCategory } from "../../models/browserCategories";
import { UseWorkspaceUiStore } from "../../state/useWorkspaceUiStore";
import { objectSaveQueryKeys, popupQueryKeys, productQueryKeys, taskCreationQueryKeys } from "../../queries/QueryClient";

type PopupOrigin = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  objectType: CanonicalWorkItemBrowserProjection["objectType"];
  objectId: string;
  revision: number;
  productId?: string;
  projectId?: string;
  sprintId?: string;
  parentId?: string;
}>;

export type ProductCreateTarget = Readonly<{
  actorId: string; sessionId: string; workspaceId: string; productId: string;
  parentType: "product" | "initiative" | "epic" | "story"; parentId: string; parentRevision: number;
  childType: "initiative" | "epic" | "story" | "task"; horizon?: ProductHorizonBrowserCategory;
  controls: readonly ScopedControlAccessBrowserProjection[];
}>;

type PopupHandle = {
  openObject(origin: PopupOrigin): Promise<void>;
  openTaskCreation(origin: PopupOrigin, stillCurrent: () => boolean): Promise<void>;
  openTaskAction(origin: PopupOrigin, action: "product_split" | "set_blocker" | "resolve_blocker" | "handoff" | "managed_owner" | "accept_handoff" | "refuse_handoff"): Promise<void>;
  openResolved(origin: PopupOrigin, item: CanonicalWorkItemBrowserProjection): void;
  open(origin: PopupOrigin): void;
  openDetails(origin: PopupOrigin): void;
  openProductCreate(target: ProductCreateTarget): void;
  save(values: Readonly<Record<string, unknown>>): Promise<void>;
  execution(
    values: Readonly<{
      workflowStatus?: TaskWorkflowBrowserCategory;
      completionPercentage?: number;
    }>,
  ): Promise<void>;
  requestClose(): Promise<"closed" | "stayed">;
  close(event: object): void;
};

type PopupProps = {
  onClose(): void;
};

type Selection = Readonly<{
  origin: PopupOrigin;
  sequence: number;
}>;

type ContentValues = Record<string, string>;
type CreateTaskValues = { workKey: string; title: string; description: string; completionCriteria: string };
type EstimateValues = { points: string };
type ExecutionValues = { workflowStatus: TaskWorkflowBrowserCategory; completionPercentage: string };
const contentFields: Record<CanonicalWorkItemBrowserProjection["objectType"], readonly string[]> = {
  initiative: ["title", "description", "notes"],
  epic: ["workKey", "title", "description", "businessValue", "defaultProjectId"],
  story: ["workKey", "title", "narrative", "description", "acceptanceCriteria", "defaultProjectId", "personaId", "productComplete", "provisionalStoryPoints"],
  task: ["workKey", "title", "description", "completionCriteria"],
};
const createTaskFields = ["workKey", "title", "description", "completionCriteria"] as const;
const productCreateFields: Record<ProductCreateTarget["childType"], readonly string[]> = {
  initiative: ["title", "description", "notes"], epic: ["workKey", "title", "description", "businessValue"],
  story: ["workKey", "title", "narrative", "description", "acceptanceCriteria"], task: createTaskFields,
};
const contentLabels: Record<string, string> = { workKey: "Work key", title: "Title", description: "Description",
  notes: "Notes", businessValue: "Business value", narrative: "Narrative", acceptanceCriteria: "Acceptance criteria",
  completionCriteria: "Completion criteria", defaultProjectId: "Default Project ID", personaId: "Persona ID",
  productComplete: "Product complete", provisionalStoryPoints: "Provisional Story points" };
function contentValue(field: string, value: string): BrowserJsonValue {
  if (field === "defaultProjectId" || field === "personaId") return value === "" ? null : value;
  if (field === "productComplete") return value === "true";
  if (field === "provisionalStoryPoints") {
    if (value.trim() === "") return null;
    const number = Number(value);
    if (!Number.isFinite(number) || number < 0) throw new TypeError("Story points must be a non-negative number.");
    return number;
  }
  return value;
}
function displayContent(value: BrowserJsonValue): string { return value === null ? "" : String(value); }
function sameContent(left: BrowserJsonValue, right: BrowserJsonValue): boolean {
  return JSON.stringify(left) === JSON.stringify(right);
}
function controlAllowed(item: CanonicalWorkItemBrowserProjection, action: string, field: string | null): boolean {
  return item.controls.some(control => control.actorId === item.actorId && control.workspaceId === item.workspaceId &&
    control.resourceId === item.id && control.resourceRevision === item.revision && control.action === action &&
    control.field === field && control.relationship === null && control.decision === "allowed");
}
function detailDecision(item: CanonicalWorkItemBrowserProjection, origin: PopupOrigin, panel: DetailPanel): "allowed" | "denied" | "unavailable" {
  const context = origin.projectId !== undefined && origin.sprintId !== undefined ? "delivery" : "product";
  const action = `${panel === "activity" ? "activity" : "attachment"}_${context}_read`;
  const matching = item.controls.filter(control => control.actorId === origin.actorId && control.workspaceId === origin.workspaceId &&
    control.resourceId === origin.objectId && control.resourceRevision === item.revision && control.action === action &&
    control.field === null && control.relationship === null);
  return matching.length === 1 ? matching[0].decision : "unavailable";
}
function definiteWriteFailure(error: unknown): boolean {
  return error instanceof Error && error.name === "DeliveryHttpError" && "status" in error &&
    typeof error.status === "number" && error.status >= 400 && error.status < 500 && error.status !== 408;
}

type CommentValues = { body: string; flag: "review" | null };
type CommentSubmission = Readonly<{
  selection: Selection;
  scope: Pick<CanonicalDiscussionBrowserProjection, "actorId" | "workspaceId" | "ownerType" | "ownerId">;
  context: CommentSubmissionContext;
  access: ScopedControlAccessBrowserProjection;
  draft: WorkCommentTransportRequest;
}>;

type ReadFailureKind = "denied" | "rejected" | "unavailable" | "failed";
type DetailPanel = "activity" | "attachments";
type DetailState = Readonly<{
  selection: Selection;
  panel: DetailPanel;
  status: "loading" | "allowed" | "denied" | "unavailable" | "failed";
  entries: readonly Readonly<{ id: string; text: string }>[];
}>;

function activityText(entry: Readonly<{
  actorId: string; action: string; recordedAtUtc: string;
  before?: Readonly<Record<string, BrowserJsonValue>> | null;
  after?: Readonly<Record<string, BrowserJsonValue>> | null;
}>): string {
  const changes = [entry.before === undefined ? null : `Before: ${JSON.stringify(entry.before)}`,
    entry.after === undefined ? null : `After: ${JSON.stringify(entry.after)}`].filter((value) => value !== null);
  return [entry.action, entry.actorId, entry.recordedAtUtc, ...changes].join(" · ");
}

class PopupReadError extends Error {
  constructor(readonly kind: ReadFailureKind) {
    super(kind);
  }
}

function matchesIdentity(
  context: AcceptedWorkspaceDeliveryContextBrowserProjection | null,
  origin: Pick<PopupOrigin, "actorId" | "sessionId" | "workspaceId">,
): boolean {
  return (
    context !== null &&
    context.actorId === origin.actorId &&
    context.sessionId === origin.sessionId &&
    context.workspaceId === origin.workspaceId
  );
}

function requireIdentity(origin: PopupOrigin): void {
  if (!matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin)) {
    throw new Error("The popup session or workspace is no longer current");
  }
}

function objectKey(instance: string, selection: Selection) {
  return popupQueryKeys.object(instance, selection.sequence, selection.origin);
}

function discussionKey(instance: string, selection: Selection) {
  return popupQueryKeys.discussion(instance, selection.sequence, selection.origin);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isDiscussionPostingControl(value: unknown): boolean {
  if (!isRecord(value) || !Array.isArray(value.permittedWorkflowDestinations)) {
    return false;
  }
  return (
    typeof value.actorId === "string" &&
    typeof value.workspaceId === "string" &&
    typeof value.resourceId === "string" &&
    typeof value.action === "string" &&
    (value.field === null || typeof value.field === "string") &&
    (value.relationship === null || typeof value.relationship === "string") &&
    (value.decision === "allowed" ||
      value.decision === "denied" ||
      value.decision === "unavailable") &&
    (value.resourceRevision === null ||
      typeof value.resourceRevision === "number") &&
    (value.workflowRevision === null ||
      typeof value.workflowRevision === "number") &&
    value.permittedWorkflowDestinations.every(
      (status: unknown) =>
        status === "backlog" ||
        status === "in_progress" ||
        status === "review" ||
        status === "done",
    )
  );
}

function isDiscussion(
  value: unknown,
): value is CanonicalDiscussionBrowserProjection {
  if (
    !isRecord(value) ||
    typeof value.actorId !== "string" ||
    typeof value.workspaceId !== "string" ||
    (value.ownerType !== "epic" && value.ownerType !== "task") ||
    typeof value.ownerId !== "string" ||
    !Array.isArray(value.messages) ||
    (value.postingControl !== null &&
      !isDiscussionPostingControl(value.postingControl))
  ) {
    return false;
  }

  return value.messages.every(
    (message: unknown) =>
      isRecord(message) &&
      typeof message.id === "string" &&
      typeof message.authorId === "string" &&
      (message.authorUsername === null ||
        typeof message.authorUsername === "string") &&
      typeof message.body === "string" &&
      (message.flag === null ||
        message.flag === "blocker" ||
        message.flag === "reassignment" ||
        message.flag === "review") &&
      typeof message.createdAtUtc === "string",
  );
}

function classifyFailure(error: unknown): ReadFailureKind {
  if (error instanceof PopupReadError) {
    return error.kind;
  }

  if (error instanceof Error && "status" in error) {
    const status = error.status;
    if (status === 401 || status === 403) return "denied";
    if (status === 503) return "unavailable";
  }

  if (isRecord(error) && error.kind === "http" && error.response instanceof Response) {
    if (error.response.status === 401 || error.response.status === 403) {
      return "denied";
    }
    if (error.response.status === 503) return "unavailable";
  }

  return "failed";
}

function failureText(kind: ReadFailureKind, subject: string): string {
  switch (kind) {
    case "denied":
      return `Access to ${subject} was denied.`;
    case "rejected":
      return `The ${subject} request was rejected.`;
    case "unavailable":
      return `${subject} is unavailable.`;
    case "failed":
      return `Unable to load ${subject}.`;
  }
}

function validateObject(
  item: CanonicalWorkItemBrowserProjection,
  origin: PopupOrigin,
): CanonicalWorkItemBrowserProjection {
  if (
    item.actorId !== origin.actorId ||
    item.workspaceId !== origin.workspaceId ||
    item.objectType !== origin.objectType ||
    item.id !== origin.objectId ||
    (origin.parentId !== undefined && item.parentId !== origin.parentId)
  ) {
    throw new Error("The object result does not match its originating scope");
  }
  return item;
}

function ObjectFields({
  item,
}: {
  item: CanonicalWorkItemBrowserProjection;
}) {
  return (
    <Stack spacing={1}>
      {item.workKey !== undefined && (
        <Typography variant="body2">Key: {item.workKey}</Typography>
      )}
      {item.title !== undefined && (
        <Typography variant="body1">{item.title}</Typography>
      )}
      {([
        ["Description", item.description],
        ["Notes", item.notes],
        ["Business value", item.businessValue],
        ["Narrative", item.narrative],
        ["Acceptance criteria", item.acceptanceCriteria],
        ["Completion criteria", item.completionCriteria],
      ] as const).map(([label, value]) => value !== undefined && (
        <Typography key={label} variant="body2" sx={{ whiteSpace: "pre-wrap" }}>
          {label}: {value}
        </Typography>
      ))}
      {item.personaId !== undefined && (
        <Typography variant="body2">Persona: {item.personaId ?? "None"}</Typography>
      )}
      {item.defaultProjectId !== undefined && (
        <Typography variant="body2">Default Project: {item.defaultProjectId ?? "None"}</Typography>
      )}
      {item.productComplete !== undefined && (
        <Typography variant="body2">Product status: {item.productComplete ? "Done" : "Not done"}</Typography>
      )}
      {item.epic !== undefined && (
        <Typography variant="body2">Epic: {item.epic.title ?? item.epic.workKey ?? item.epic.id}</Typography>
      )}
      {item.horizon !== undefined && (
        <Typography variant="body2">Horizon: {item.horizon}</Typography>
      )}
      {item.ownerId !== undefined && (
        <Typography variant="body2">
          Owner: {item.ownerId === null ? "Unassigned" : item.ownerId}
        </Typography>
      )}
      {item.workflowStatus !== undefined && (
        <Typography variant="body2">
          Workflow: {item.workflowStatus.replace("_", " ")}
        </Typography>
      )}
      {item.completionPercentage !== undefined && (
        <Typography variant="body2">
          Completion: {item.completionPercentage}%
        </Typography>
      )}
      {item.completed !== undefined && (
        <Typography variant="body2">
          {item.completed ? "Completed" : "Not completed"}
        </Typography>
      )}
      {item.blocked !== undefined && (
        <Typography variant="body2">
          {item.blocked ? "Blocked" : "Not blocked"}
        </Typography>
      )}
      {item.reassignmentPending !== undefined && (
        <Typography variant="body2">
          {item.reassignmentPending
            ? "Reassignment pending"
            : "No reassignment pending"}
        </Typography>
      )}
      {item.taskPoints !== undefined && (
        <Typography variant="body2">
          Task points: {item.taskPoints === null ? "Unestimated" : item.taskPoints}
        </Typography>
      )}
      {item.provisionalStoryPoints !== undefined && (
        <Typography variant="body2">
          Provisional Story points:{" "}
          {item.provisionalStoryPoints === null
            ? "Unestimated"
            : item.provisionalStoryPoints}
        </Typography>
      )}
      {item.derivedTaskPoints !== undefined && (
        <Typography variant="body2">
          Task-derived points:{" "}
          {item.derivedTaskPoints.points === null
            ? "Unavailable"
            : item.derivedTaskPoints.points}
          {"; "}
          {item.derivedTaskPoints.unestimatedTaskCount} unestimated
          {"; "}
          {item.derivedTaskPoints.complete ? "complete" : "incomplete"}
        </Typography>
      )}
    </Stack>
  );
}

type PopupHandoffSource = Readonly<{
  selection: Selection;
  productId: string;
  item: CanonicalWorkItemBrowserProjection & { objectType: "epic" | "story" | "task" };
}>;

function confirmedChoice<T>(result: ClientResult<T>): T {
  if (result.status !== "confirmed") throw new PopupReadError(result.status === "rejected"
    ? result.error === 401 || result.error === 403 ? "denied" : "rejected"
    : result.status === "unavailable" ? "unavailable" : "failed");
  return result.data;
}

/** A local handoff retains the exact inspected source and every choice page. */
function PopupHandoff({ source, currentSource, onClose }: {
  source: PopupHandoffSource;
  currentSource(): CanonicalWorkItemBrowserProjection | null;
  onClose(): void;
}) {
  const { selection, productId, item } = source;
  const origin = selection.origin;
  const api = React.useMemo(() => new PlanProposalInterface(), []);
  const delivery = React.useMemo(() => new DeliveryScopeInterface(), []);
  const collaboration = React.useMemo(() => new CollaborationInterface(), []);
  const proposalMutation = useProposalMutation();
  const proposalLedger = useProposalLedger();
  const collaborationMutation = useCollaborationMutation();
  const queryClient = useQueryClient();
  const [projectId, setProjectId] = React.useState("");
  const [sprintId, setSprintId] = React.useState("");
  const [recipientId, setRecipientId] = React.useState("");
  const [reason, setReason] = React.useState("");
  const [feedback, setFeedback] = React.useState<string | null>(null);
  const [submitting, setSubmitting] = React.useState(false);
  const submittingRef = React.useRef(false);
  const [submittedStories, setSubmittedStories] = React.useState<readonly string[]>([]);
  const defaultApplied = React.useRef(false);
  const scope = { actorId: origin.actorId, workspaceId: origin.workspaceId, productId,
    sourceType: item.objectType, sourceId: item.id } as const;
  const choicePrefix = ["popup-handoff", origin.actorId, origin.sessionId, origin.workspaceId,
    productId, item.objectType, item.id, item.revision, selection.sequence] as const;
  const projectsKey = [...choicePrefix, "projects"] as const;
  const sprintsKey = [...choicePrefix, "sprints", projectId] as const;
  const storiesKey = [...choicePrefix, "stories", projectId, sprintId] as const;
  const taskKey = [...choicePrefix, "task", projectId, sprintId] as const;
  const assertSource = () => {
    const current = currentSource();
    if (current === null || current.id !== item.id || current.objectType !== item.objectType ||
        current.revision !== item.revision || !controlAllowed(current, "product_handoff", null) ||
        (current.objectType !== "task" && current.horizon !== "now")) {
      throw new Error("The handoff source or its authority changed.");
    }
    return current;
  };
  const projects = useQuery({ queryKey: projectsKey, retry: false,
    queryFn: async () => {
      assertSource();
      const result = confirmedChoice(await api.readHandoffProjects(scope));
      assertSource();
      return result;
    } });
  const sprints = useInfiniteQuery({ queryKey: sprintsKey, enabled: projectId !== "", retry: false,
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam }) => {
      assertSource();
      const result = confirmedChoice(await api.readHandoffSprints({ ...scope, projectId, kind: "sprints",
        ...(pageParam === null ? {} : { continuation: pageParam }) }));
      assertSource();
      if (result.kind !== "sprints" || result.sourceRevision !== item.revision) throw new Error("The source changed.");
      return result;
    }, getNextPageParam: last => last.continuation ?? undefined });
  const stories = useInfiniteQuery({ queryKey: storiesKey,
    enabled: item.objectType === "epic" && projectId !== "" && sprintId !== "", retry: false,
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam }) => {
      if (item.objectType !== "epic") throw new Error("An Epic is required.");
      assertSource();
      const result = confirmedChoice(await api.readHandoffSprints({ ...scope, sourceType: "epic", projectId,
        sprintId, kind: "affectedStories", ...(pageParam === null ? {} : { continuation: pageParam }) }));
      assertSource();
      if (result.kind !== "affectedStories" || result.sourceRevision !== item.revision) throw new Error("The source changed.");
      return result;
    }, getNextPageParam: last => last.continuation ?? undefined });

  const sprintPages = sprints.data?.pages ?? [];
  const orderedPages = (pages: readonly Readonly<{ requestContinuation: string | null; continuation: string | null; complete: boolean }>[]) => pages.length > 0 &&
    new Set(pages.map(page => page.requestContinuation)).size === pages.length && pages.every((page, index) =>
      page.requestContinuation === (index === 0 ? null : pages[index - 1].continuation) &&
      (index === pages.length - 1 ? page.complete && page.continuation === null : !page.complete && page.continuation !== null));
  const sprintChoices = sprintPages.flatMap(page => page.kind === "sprints" ? page.sprints : []);
  const completeSprints = orderedPages(sprintPages) && sprintPages.every(page => page.kind === "sprints") &&
    new Set(sprintChoices.map(value => value.id)).size === sprintChoices.length;
  const selectedSprint = sprintChoices.find(value => value.id === sprintId && value.eligible);
  const selectedProject = projects.data?.projects.find(value => value.projectId === projectId && value.eligible);
  React.useEffect(() => {
    if (defaultApplied.current || projects.isFetching || projects.isError || projects.data?.complete !== true) return;
    defaultApplied.current = true;
    const choices = projects.data.projects;
    const preferred = [item.defaultProjectId, origin.projectId].find(id =>
      id != null && choices.some(project => project.projectId === id && project.eligible));
    setProjectId(preferred ?? "");
  }, [projects.data, projects.isFetching, projects.isError, item.defaultProjectId, origin.projectId]);

  const storyPages = stories.data?.pages ?? [];
  const affected = storyPages.flatMap(page => page.kind === "affectedStories" ? page.stories : []);
  const eligibleStories = affected.filter(story => story.eligible === true);
  const completeStories = orderedPages(storyPages) && storyPages.every(page => page.kind === "affectedStories" &&
    page.sprintRevision === selectedSprint?.revision) && eligibleStories.length > 0 &&
    affected.every(story => story.eligible !== null && (story.eligible !== true || story.proposal !== undefined)) &&
    new Set(affected.map(story => story.storyId)).size === affected.length;
  const taskChoices = useQuery({ queryKey: taskKey, retry: false,
    enabled: item.objectType === "task" && selectedProject !== undefined && selectedSprint !== undefined && completeSprints,
    queryFn: async () => {
      assertSource();
      const taskScope = { actorId: origin.actorId, sessionId: origin.sessionId, workspaceId: origin.workspaceId,
        projectId, sprintId };
      const read = await delivery.readObject(taskScope, "task", item.id);
      assertSource();
      if (read.revision !== item.revision) throw new Error("The Task changed.");
      const task: CanonicalWorkItemBrowserProjection = { ...read, actorId: origin.actorId, workspaceId: origin.workspaceId,
        deliveryScope: { sessionId: origin.sessionId, projectId, sprintId } };
      const control = task.controls.find(value => value.actorId === origin.actorId && value.workspaceId === origin.workspaceId &&
        value.resourceId === task.id && value.resourceRevision === task.revision && value.action === "handoff" &&
        value.field === null && value.relationship === null && value.decision === "allowed");
      if (control === undefined) throw new Error("Task handoff is unavailable.");
      const choices = await collaboration.readEligibleRecipients({ ...taskScope, taskId: task.id, taskRevision: task.revision });
      assertSource();
      return { task, control, choices };
    } });
  const path = { workspace_id: origin.workspaceId, project_id: projectId, sprint_id: sprintId, task_id: item.id };
  const taskGuarded = collaborationMutation?.getLedger().entries.some(entry => entry.workspaceId === path.workspace_id &&
    entry.projectId === path.project_id && entry.sprintId === path.sprint_id && entry.taskId === path.task_id && entry.handoffPending) === true;
  const pendingStory = [...submittedStories, ...(proposalLedger?.entries ?? []).map(entry => entry.storyId)].find(id => {
    if (proposalGuardStatus(proposalLedger, origin.workspaceId, id) !== "uncertain") return false;
    const retained = proposalMutation?.getSubmission(origin.workspaceId, id);
    return retained?.origin.actorId === origin.actorId && retained.origin.productId === productId &&
      (item.objectType === "story" ? retained.origin.affectedStoryIds.includes(item.id) :
        retained.origin.sourceType === item.objectType && retained.origin.sourceId === item.id);
  });
  const noStale = (key: readonly unknown[]) => !queryClient.getQueryState(key)?.isInvalidated;
  const sourceValid = (() => { try { assertSource(); return true; } catch { return false; } })();
  const baseReady = sourceValid && !submitting && projects.data?.complete === true && !projects.isFetching && !projects.isError &&
    noStale(projectsKey) && selectedProject !== undefined && completeSprints && !sprints.isFetching && !sprints.isError &&
    noStale(sprintsKey) && selectedSprint !== undefined;
  const ready = baseReady && (item.objectType === "task" ? collaborationMutation !== null && !taskGuarded &&
    !taskChoices.isFetching && !taskChoices.isError && noStale(taskKey) && taskChoices.data !== undefined &&
    taskChoices.data.choices.recipients.some(value => value.accountId === recipientId) && reason.trim().length > 0 :
    proposalMutation !== null && (item.objectType === "story" ? item.proposal !== undefined &&
      proposalGuardStatus(proposalLedger, origin.workspaceId, item.id) === null : completeStories &&
      !stories.isFetching && !stories.isError && noStale(storiesKey) && eligibleStories.every(story =>
        proposalGuardStatus(proposalLedger, origin.workspaceId, story.storyId) === null)));

  async function submit(): Promise<void> {
    if (!ready || submittingRef.current || selectedSprint === undefined || !noStale(projectsKey) || !noStale(sprintsKey) ||
        (item.objectType === "epic" && !noStale(storiesKey)) || (item.objectType === "task" && !noStale(taskKey))) return;
    try { assertSource(); } catch { setFeedback("The source changed; reopen handoff."); return; }
    submittingRef.current = true; setSubmitting(true); setFeedback(null);
    try {
      if (item.objectType === "task") {
        const evidence = taskChoices.data;
        if (evidence === undefined || collaborationMutation === null) return;
        await collaborationMutation.submitHandoff(origin.actorId, path, evidence.control, {
          actorId: evidence.choices.actorId, sessionId: origin.sessionId, workspaceId: evidence.choices.workspaceId,
          projectId: evidence.choices.projectId, sprintId: evidence.choices.sprintId, taskId: evidence.choices.taskId,
          taskRevision: evidence.choices.taskRevision, recipientIds: evidence.choices.recipients.map(value => value.accountId),
        }, { recipientId, reason, revision: evidence.task.revision }, evidence.task);
        if (!matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin)) return;
        const outcome = collaborationMutation.getFeedback(origin.actorId, path, "handoff");
        if (outcome?.phase === "confirmed") onClose();
        else setFeedback(outcome?.phase === "uncertain" ? "The Task handoff outcome is uncertain." : "The Task handoff was not confirmed.");
        return;
      }
      if (proposalMutation === null) return;
      const draftOrigin = { actorId: origin.actorId, workspaceId: origin.workspaceId, productId, projectId, sprintId };
      let draft: ProposalDraft;
      if (item.objectType === "story" && item.proposal !== undefined) {
        const prior = item.proposal;
        const revisions: [ProposalExpectedRevision, ...ProposalExpectedRevision[]] = [
          { resourceType: "story", resourceId: item.id, revision: item.revision },
          { resourceType: "sprint", resourceId: sprintId, revision: selectedSprint.revision }];
        if (prior !== null) revisions.push({ resourceType: "story_proposal", resourceId: prior.proposalId, revision: prior.revision });
        const intent = { productId, storyId: item.id, destinationProjectId: projectId, destinationSprintId: sprintId };
        draft = { origin: { ...draftOrigin, sourceType: "story", sourceId: item.id, affectedStoryIds: [item.id],
          formerDestinations: prior === null ? [] : [{ workspaceId: origin.workspaceId, storyId: item.id,
            proposalId: prior.proposalId, projectId: prior.projectId, sprintId: prior.sprintId, revision: prior.revision }] },
          proposal: prior === null ? { operationKind: "proposal.story.create", intent, expectedRevisions: revisions } :
            { operationKind: "proposal.story.move", intent: { ...intent, formerProposalId: prior.proposalId,
              formerSprintId: prior.sprintId }, expectedRevisions: revisions } };
      } else if (item.objectType === "epic" && completeStories) {
        const revisions: [ProposalExpectedRevision, ...ProposalExpectedRevision[]] = [
          { resourceType: "epic", resourceId: item.id, revision: item.revision },
          { resourceType: "sprint", resourceId: sprintId, revision: selectedSprint.revision }];
        const formerDestinations: ProposalDraft["origin"]["formerDestinations"][number][] = [];
        const entries = eligibleStories.map((story): ProposalAffectedStory => {
          revisions.push({ resourceType: "story", resourceId: story.storyId, revision: story.revision });
          if (story.proposal == null) return { storyId: story.storyId, storyRevision: story.revision,
            formerProposalId: null, formerProposalRevision: null, formerSprintId: null };
          revisions.push({ resourceType: "story_proposal", resourceId: story.proposal.proposalId, revision: story.proposal.revision });
          formerDestinations.push({ workspaceId: origin.workspaceId, storyId: story.storyId, ...story.proposal });
          return { storyId: story.storyId, storyRevision: story.revision, formerProposalId: story.proposal.proposalId,
            formerProposalRevision: story.proposal.revision, formerSprintId: story.proposal.sprintId };
        });
        if (entries.length === 0) return;
        draft = { origin: { ...draftOrigin, sourceType: "epic", sourceId: item.id,
          affectedStoryIds: entries.map(story => story.storyId), formerDestinations }, affectedStoryPages: storyPages,
          proposal: { operationKind: "proposal.epic.handoff", intent: { productId, epicId: item.id,
            destinationProjectId: projectId, destinationSprintId: sprintId,
            affectedStories: entries as [ProposalAffectedStory, ...ProposalAffectedStory[]] }, expectedRevisions: revisions } };
      } else return;
      setSubmittedStories(draft.origin.affectedStoryIds);
      await proposalMutation.submit(draft);
      if (matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin)) onClose();
    } catch {
      if (matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin))
        setFeedback("The handoff was not confirmed. The selection is retained; check any uncertain outcome before retrying.");
    } finally { submittingRef.current = false; setSubmitting(false); }
  }

  async function recover(retry: boolean): Promise<void> {
    if (proposalMutation === null || pendingStory === undefined || submittingRef.current) return;
    const submission = proposalMutation.getSubmission(origin.workspaceId, pendingStory);
    if (submission === null) return;
    submittingRef.current = true; setSubmitting(true);
    try {
      if (retry) await proposalMutation.retry(submission); else await proposalMutation.recover(submission);
      if (matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin)) setFeedback("The proposal outcome was checked. Refresh the source before another change.");
    } catch { setFeedback("The proposal outcome remains uncertain."); }
    finally { submittingRef.current = false; setSubmitting(false); }
  }

  return <Dialog open onClose={() => { if (!submitting) onClose(); }} fullWidth maxWidth="sm" aria-label="Send to Outline">
    <DialogTitle>Send to Outline</DialogTitle>
    <DialogContent dividers><Stack spacing={2}>
      <Typography>{item.title ?? item.id} · {item.objectType}</Typography>
      {!sourceValid && <Alert severity="warning">The source or its permission changed; reopen handoff.</Alert>}
      {feedback !== null && <Alert severity="warning">{feedback}</Alert>}
      {item.objectType === "story" && item.proposal === undefined &&
        <Alert severity="warning">Current proposal evidence is unavailable; refresh the Story before submitting.</Alert>}
      {pendingStory !== undefined && <Stack direction="row" spacing={1}>
        <Button disabled={submitting} onClick={() => void recover(false)}>Check proposal outcome</Button>
        <Button disabled={submitting} onClick={() => void recover(true)}>Retry original proposal</Button>
      </Stack>}
      {projects.isFetching && <Typography>Loading Projects…</Typography>}
      {projects.isError && <Alert severity="warning" action={<Button onClick={() => void projects.refetch()}>Retry</Button>}>{failureText(classifyFailure(projects.error), "Project choices")}</Alert>}
      {projects.data !== undefined && !projects.data.complete && <Alert severity="warning">Project choices are incomplete.</Alert>}
      {projects.data?.complete === true && !projects.isFetching && projects.data.projects.every(value => !value.eligible) &&
        <Typography>No eligible Projects.</Typography>}
      <TextField select label="Project" value={projectId} disabled={submitting || pendingStory !== undefined || !sourceValid || projects.isFetching || projects.data?.complete !== true}
        onChange={event => { setProjectId(event.target.value); setSprintId(""); setRecipientId(""); setFeedback(null); }}>
        <MenuItem value="">Select a Project</MenuItem>
        {projects.data?.projects.filter(value => value.eligible).map(value => <MenuItem key={value.projectId} value={value.projectId}>{value.name ?? value.projectId}</MenuItem>)}
      </TextField>
      {sprints.isError && <Alert severity="warning" action={<Button onClick={() => void sprints.refetch()}>Retry</Button>}>{failureText(classifyFailure(sprints.error), "Sprint choices")}</Alert>}
      <TextField select label="Sprint" value={sprintId} disabled={submitting || pendingStory !== undefined || !sourceValid || selectedProject === undefined || !completeSprints || sprints.isFetching}
        onChange={event => { setSprintId(event.target.value); setRecipientId(""); setFeedback(null); }}>
        <MenuItem value="">Select a Sprint</MenuItem>
        {sprintChoices.filter(value => value.eligible).map(value => <MenuItem key={value.id} value={value.id}>{value.name ?? value.id}</MenuItem>)}
      </TextField>
      {sprints.hasNextPage && <Button disabled={sprints.isFetchingNextPage} onClick={() => void sprints.fetchNextPage()}>Load more Sprints</Button>}
      {sprintPages.length > 0 && !completeSprints && !sprints.hasNextPage && <Alert severity="warning">Sprint choices are incomplete.</Alert>}
      {completeSprints && !sprints.isFetching && sprintChoices.every(value => !value.eligible) && <Typography>No eligible Sprints.</Typography>}
      {item.objectType === "epic" && selectedSprint !== undefined && <>
        {stories.isError && <Alert severity="warning" action={<Button onClick={() => void stories.refetch()}>Retry</Button>}>{failureText(classifyFailure(stories.error), "affected Stories")}</Alert>}
        {stories.hasNextPage && <Button disabled={stories.isFetchingNextPage} onClick={() => void stories.fetchNextPage()}>Load more Stories</Button>}
        {storyPages.length > 0 && !completeStories && !stories.hasNextPage && <Alert severity="warning">A complete nonempty eligible Story set is required.</Alert>}
        {completeStories && <Typography>{eligibleStories.length} eligible Stories</Typography>}
      </>}
      {item.objectType === "task" && selectedSprint !== undefined && <>
        {taskChoices.isError && <Alert severity="warning" action={<Button onClick={() => void taskChoices.refetch()}>Retry</Button>}>{failureText(classifyFailure(taskChoices.error), "Task handoff choices")}</Alert>}
        <TextField select label="Recipient" value={recipientId} disabled={submitting || !taskChoices.data || taskGuarded}
          onChange={event => setRecipientId(event.target.value)}>
          <MenuItem value="">Select a recipient</MenuItem>
          {taskChoices.data?.choices.recipients.map(value => <MenuItem key={value.accountId} value={value.accountId}>{value.label ?? value.accountId}</MenuItem>)}
        </TextField>
        <TextField label="Handoff reason" value={reason} disabled={submitting || taskGuarded} onChange={event => setReason(event.target.value)} />
      </>}
    </Stack></DialogContent>
    <DialogActions><Button disabled={submitting} onClick={onClose}>Cancel</Button>
      <Button disabled={!ready} onClick={() => void submit()}>{submitting ? "Sending…" : "Confirm"}</Button></DialogActions>
  </Dialog>;
}

export const SharedObjectPopup = React.forwardRef<PopupHandle, PopupProps>(
  function SharedObjectPopup({ onClose }, ref) {
    const proposalLedger = useProposalLedger();
    const executionLedger = useTaskExecutionLedger();
    const collaborationMutation = useCollaborationMutation();
    const executionMutation = useOptionalTaskExecutionMutation();
    const queryClient = useQueryClient();
    const instance = React.useId();
    const product = React.useMemo(() => new ProductBacklogInterface(), []);
    const delivery = React.useMemo(() => new DeliveryScopeInterface(), []);
    const collaboration = React.useMemo(() => new CollaborationInterface(), []);
    const automaticDeliveryRead = React.useMemo(() => {
      const guard = new RemoteCallCoordinationGuard();
      const pending = new Map<string, Promise<CanonicalWorkItemBrowserProjection>>();
      return (contextId: string, requestId: string, read: () => Promise<CanonicalWorkItemBrowserProjection>) => {
        const key = JSON.stringify([contextId, requestId]);
        const current = pending.get(key);
        if (current !== undefined) return current;
        const request = guard.dispatchAutomatic(contextId, requestId, read);
        if (request === null) throw new Error("Automatic request coordination is inconsistent");
        const tracked = request.finally(() => pending.delete(key));
        pending.set(key, tracked);
        return tracked;
      };
    }, []);

    const acceptedContext = React.useSyncExternalStore(
      React.useCallback(
        (notify: () => void) => UseWorkspaceUiStore.subscribe(notify),
        [],
      ),
      () => UseWorkspaceUiStore.getState().acceptedContext,
      () => UseWorkspaceUiStore.getState().acceptedContext,
    );

    const [selection, setSelection] = React.useState<Selection | null>(null);
    const selectionRef = React.useRef<Selection | null>(null);
    const [productCreate, setProductCreate] = React.useState<ProductCreateTarget | null>(null);
    const productCreateRef = React.useRef<ProductCreateTarget | null>(null);
    const sequenceRef = React.useRef(0);
    const editForm = useForm<ContentValues>({ defaultValues: {} });
    const productCreateForm = useForm<ContentValues>({ defaultValues: {} });
    const createForm = useForm<CreateTaskValues>({ defaultValues: { workKey: "", title: "", description: "", completionCriteria: "" } });
    const estimateForm = useForm<EstimateValues>({ defaultValues: { points: "" } });
    const executionForm = useForm<ExecutionValues>({ defaultValues: { workflowStatus: "backlog", completionPercentage: "" } });
    const [executionFeedback, setExecutionFeedback] = React.useState<string | null>(null);
    const [executionPreparing, setExecutionPreparing] = React.useState(false);
    const executionPreparingRef = React.useRef(false);
    const [executionRecovering, setExecutionRecovering] = React.useState(false);
    const [createOpen, setCreateOpen] = React.useState(false);
    const [actionPanel, setActionPanel] = React.useState<"split" | "delete" | "blocker" | "ownership" | null>(null);
    const [proposalHandoff, setProposalHandoff] = React.useState<PopupHandoffSource | null>(null);
    const [splitTitles, setSplitTitles] = React.useState<readonly string[]>(["", ""]);
    const splitTitlesRef = React.useRef(splitTitles);
    splitTitlesRef.current = splitTitles;
    const [splitDescriptions, setSplitDescriptions] = React.useState<readonly string[]>(["", ""]);
    const splitDescriptionsRef = React.useRef(splitDescriptions);
    splitDescriptionsRef.current = splitDescriptions;
    const splitDescriptionBase = React.useRef("");
    const [blockerReason, setBlockerReason] = React.useState("");
    const [blockerIntent, setBlockerIntent] = React.useState<Readonly<{
      sequence: number; revision: number; operation: "set_blocker" | "resolve_blocker";
    }> | null>(null);
    const [blockerSubmitted, setBlockerSubmitted] = React.useState(false);
    const [recipientId, setRecipientId] = React.useState("");
    const [handoffReason, setHandoffReason] = React.useState("");
    const [handoffIntent, setHandoffIntent] = React.useState<Readonly<{
      sequence: number; revision: number; recipientId: string; recipientLabel: string; reason: string;
    }> | null>(null);
    const [actionFeedback, setActionFeedback] = React.useState<string | null>(null);
    const [actionDiscard, setActionDiscard] = React.useState(false);
    const nextActionPanel = React.useRef<typeof actionPanel>(null);
    const [editFeedback, setEditFeedback] = React.useState<string | null>(null);
    const [creationConflict, setCreationConflict] = React.useState(false);
    const [writePending, setWritePending] = React.useState(false);
    const [writeUncertain, setWriteUncertain] = React.useState(false);
    const [productRecovery, setProductRecovery] = React.useState<"uncertain" | "conflict" | null>(null);
    const writePendingRef = React.useRef(false);
    const writeUncertainRef = React.useRef(false);
    const initializedEditor = React.useRef<number | null>(null);
    const saveOwner = React.useMemo(() => new ObjectSaveMutation({
      read: (submission: ObjectSaveSubmission) => {
        const create = productCreateRef.current;
        if (submission.kind === "product" && submission.objectId === undefined && create !== null &&
            create.actorId === submission.actorId && create.sessionId === submission.sessionId && create.workspaceId === submission.workspaceId &&
            create.productId === submission.productId && create.parentId === submission.parentId && create.childType === submission.objectType) {
          const values = productCreateForm.getValues();
          return Object.fromEntries(Object.keys(submission.fields).map(field => [field,
            field === "horizon" ? create.horizon ?? null : contentValue(field, values[field] ?? "")]));
        }
        const current = selectionRef.current;
        if (current === null || current.origin.actorId !== submission.actorId || current.origin.sessionId !== submission.sessionId ||
            current.origin.workspaceId !== submission.workspaceId ||
            (submission.kind === "product" && submission.objectId === undefined
              ? current.origin.objectId !== submission.parentId || current.origin.objectType !== "story"
              : current.origin.objectId !== submission.objectId || current.origin.objectType !== submission.objectType)) return null;
        try {
          const values: Record<string, string> = submission.kind === "product" && submission.objectId === undefined ? { ...createForm.getValues() } : editForm.getValues();
          return Object.fromEntries(Object.keys(submission.fields).map(field => [field, contentValue(field, values[field] ?? "")]));
        } catch { return null; }
      },
      confirm: (submission, result) => {
        const productDraft = productCreateRef.current;
        if (submission.kind === "product" && submission.objectId === undefined && productDraft !== null &&
            productDraft.parentId === submission.parentId && productDraft.productId === submission.productId &&
            matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, productDraft)) {
          for (const field of Object.keys(result.unchangedFields)) if (field !== "horizon") productCreateForm.resetField(field, { defaultValue: "" });
          return;
        }
        const current = selectionRef.current;
        if (current === null || !matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, current.origin)) return;
        const isCreate = submission.kind === "product" && submission.objectId === undefined;
        for (const field of Object.keys(result.unchangedFields)) {
          if (isCreate && createTaskFields.includes(field as typeof createTaskFields[number])) {
            const name = field as typeof createTaskFields[number];
            createForm.resetField(name, { defaultValue: "" });
          } else if (!isCreate) editForm.resetField(field, { defaultValue: editForm.getValues(field) });
        }
      },
    }, product, delivery, queryClient), [product, delivery, queryClient, editForm.getValues, editForm.resetField, createForm.getValues, createForm.resetField, productCreateForm.getValues, productCreateForm.resetField]);
    const hasWorkDraft = React.useCallback(() => productCreateRef.current !== null ? productCreateForm.formState.isDirty :
      selectionRef.current !== null && (editForm.formState.isDirty || createForm.formState.isDirty || estimateForm.formState.isDirty || executionForm.formState.isDirty ||
      proposalHandoff !== null || (actionPanel === "split" && (splitTitles.some(title => title.length > 0) || splitDescriptions.some(description => description !== splitDescriptionBase.current))) ||
      (actionPanel === "blocker" && blockerReason.length > 0) || (actionPanel === "ownership" && (recipientId.length > 0 || handoffReason.length > 0))),
      [editForm.formState.isDirty, createForm.formState.isDirty, estimateForm.formState.isDirty, productCreateForm.formState.isDirty,
        executionForm.formState.isDirty, proposalHandoff, actionPanel, splitTitles, splitDescriptions, blockerReason, recipientId, handoffReason]);
    const [objectFailure, setObjectFailure] =
      React.useState<ReadFailureKind | null>(null);
    const [discussionOpen, setDiscussionOpen] = React.useState(false);
    const [discussionFailure, setDiscussionFailure] =
      React.useState<ReadFailureKind | null>(null);
    const [detail, setDetail] = React.useState<DetailState | null>(null);
    const detailRef = React.useRef(detail);
    detailRef.current = detail;
    const detailSequence = React.useRef(0);
    const commentMutation = React.useMemo(
      () => new CommentMutation(collaboration, undefined, queryClient),
      [collaboration, queryClient],
    );
    const commentForm = useForm<CommentValues>({ defaultValues: { body: "", flag: null } });
    const commentBody = commentForm.watch("body");
    const commentFlag = commentForm.watch("flag");
    const hasCommentDraft = React.useCallback(() => {
      const draft = commentForm.getValues();
      return draft.body.length > 0 || draft.flag !== null;
    }, [commentForm.getValues]);
    const commentPending = React.useRef(false);
    const [confirmCommentDiscard, setConfirmCommentDiscard] = React.useState(false);
    const closeDecision = React.useRef<((result: "closed" | "stayed") => void) | null>(null);
    const [commentFeedback, setCommentFeedback] = React.useState<
      { severity: "success" | "warning" | "error"; text: string } | null
    >(null);
    const commentRequest = useMutation<void, unknown, CommentSubmission>({
      mutationFn: (submission) => commentMutation.submit(
        instance, submission.scope, submission.context, submission.access, submission.draft,
      ),
      onSuccess: (_data, submission) => {
        if (selectionRef.current !== submission.selection ||
            !matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, submission.selection.origin)) return;
        const current = commentForm.getValues();
        if (current.body === submission.draft.body && current.flag === submission.draft.flag) {
          commentForm.reset({ body: "", flag: null });
        }
        setCommentFeedback({ severity: "success", text: "Comment saved." });
      },
      onError: (error, submission) => {
        if (selectionRef.current !== submission.selection) return;
        const rejected = error instanceof Response && [400, 401, 403, 404, 409, 422].includes(error.status);
        setCommentFeedback({
          severity: rejected ? "error" : "warning",
          text: rejected ? "Comment was rejected. Your draft is retained." :
            "Comment could not be confirmed. Your draft is retained.",
        });
      },
      onSettled: () => { commentPending.current = false; },
    });

    // 
    const object = React.useCallback(
      async (origin: PopupOrigin): Promise<CanonicalWorkItemBrowserProjection> => {
        requireIdentity(origin);

        if (origin.projectId !== undefined || origin.sprintId !== undefined) {
          if (
            origin.projectId === undefined ||
            origin.sprintId === undefined ||
            (origin.objectType !== "story" && origin.objectType !== "task")
          ) {
            throw new Error("The delivery object scope is incomplete");
          }

          const item = await delivery.readObject(
            {
              actorId: origin.actorId,
              sessionId: origin.sessionId,
              workspaceId: origin.workspaceId,
              projectId: origin.projectId,
              sprintId: origin.sprintId,
            },
            origin.objectType,
            origin.objectId,
          );
          requireIdentity(origin);
          return validateObject(
            {
              ...item,
              actorId: origin.actorId,
              workspaceId: origin.workspaceId,
              deliveryScope: { sessionId: origin.sessionId, projectId: origin.projectId, sprintId: origin.sprintId },
            },
            origin,
          );
        }

        if (origin.productId === undefined) {
          throw new Error("The Product object scope is incomplete");
        }

        const result = await product.readObject({
          actorId: origin.actorId,
          workspaceId: origin.workspaceId,
          productId: origin.productId,
          objectType: origin.objectType,
          objectId: origin.objectId,
        });
        requireIdentity(origin);

        if (result.status !== "confirmed") {
          switch (result.status) {
            case "rejected":
              throw new PopupReadError(result.error === 401 || result.error === 403 ? "denied" : "rejected");
            case "unavailable":
              throw new PopupReadError("unavailable");
            case "failed":
            case "uncertain":
              throw new PopupReadError("failed");
          }
        }

        return validateObject(result.data, origin);
      },
      [delivery, product],
    );

    const selectedObjectKey =
      selection === null
        ? (["shared-object-popup", instance, "closed-object"] as const)
        : objectKey(instance, selection);

    const objectQuery = useQuery<CanonicalWorkItemBrowserProjection, unknown>({
      queryKey: selectedObjectKey,
      enabled: selection !== null,
      retry: false,
      retryOnMount: false,
      staleTime: Infinity,
      queryFn: () => {
        if (selection === null) {
          throw new Error("An object selection is required");
        }
        const origin = selection.origin;
        if (origin.projectId === undefined && origin.sprintId === undefined) return object(origin);
        return automaticDeliveryRead(
          JSON.stringify([origin.actorId, origin.sessionId, origin.workspaceId]),
          JSON.stringify([instance, selection.sequence, origin.projectId, origin.sprintId, origin.objectType, origin.objectId]),
          () => object(origin),
        );
      },
    });

    // Story Persona choices are independently authorized for the originating Product.
    const personaOrigin = selection?.origin;
    const personaControl = objectQuery.data?.personaChoicesControl;
    const personaChoicesAllowed = personaOrigin !== undefined && personaOrigin.productId !== undefined &&
      objectQuery.data !== undefined && controlAllowed(objectQuery.data, "product_content_update", null) &&
      controlAllowed(objectQuery.data, "product_content_update", "personaId") &&
      personaControl?.actorId === personaOrigin.actorId && personaControl.workspaceId === personaOrigin.workspaceId &&
      personaControl.resourceId === personaOrigin.productId && personaControl.action === "persona_read" &&
      personaControl.field === null && personaControl.relationship === null && personaControl.decision === "allowed" &&
      personaControl.resourceRevision !== null;
    const personaKey = personaOrigin?.productId === undefined
      ? (["shared-object-popup", instance, "no-persona-choices"] as const)
      : productQueryKeys.personas(personaOrigin, personaOrigin.productId);
    const personaChoices = useQuery({
      queryKey: personaKey,
      enabled: personaOrigin?.objectType === "story" && personaOrigin.productId !== undefined &&
        personaOrigin.projectId === undefined && objectQuery.data?.personaId !== undefined && personaChoicesAllowed,
      retry: false,
      queryFn: async () => {
        if (personaOrigin?.productId === undefined) throw new Error("A Product is required");
        requireIdentity(personaOrigin);
        const result = await product.persona({ actorId: personaOrigin.actorId, workspaceId: personaOrigin.workspaceId,
          productId: personaOrigin.productId, action: "list" });
        requireIdentity(personaOrigin);
        return confirmedChoice(result);
      },
    });
    const personaChoicesCurrent = personaChoicesAllowed && personaOrigin !== undefined &&
      matchesIdentity(acceptedContext, personaOrigin) && personaChoices.isSuccess && !personaChoices.isFetching &&
      !personaChoices.isError && queryClient.getQueryState(personaKey)?.isInvalidated === false;

    // 
    const readDiscussion = React.useCallback(
      async (origin: PopupOrigin): Promise<CanonicalDiscussionBrowserProjection> => {
        requireIdentity(origin);
        if (origin.objectType !== "epic" && origin.objectType !== "task") {
          throw new Error("Discussion is available only for Epics and Tasks");
        }

        const result = await collaboration.readDiscussion({
          actorId: origin.actorId,
          workspaceId: origin.workspaceId,
          ownerType: origin.objectType,
          ownerId: origin.objectId,
          ...(origin.productId !== undefined
            ? { productId: origin.productId }
            : {}),
          ...(origin.projectId !== undefined
            ? { projectId: origin.projectId }
            : {}),
          ...(origin.sprintId !== undefined
            ? { sprintId: origin.sprintId }
            : {}),
        });
        requireIdentity(origin);

        if (
          !isDiscussion(result) ||
          result.actorId !== origin.actorId ||
          result.workspaceId !== origin.workspaceId ||
          result.ownerType !== origin.objectType ||
          result.ownerId !== origin.objectId
        ) {
          throw new Error("The discussion result does not match its origin");
        }

        return result;
      },
      [collaboration],
    );

    const selectedDiscussionKey =
      selection === null
        ? (["shared-object-popup", instance, "closed-discussion"] as const)
        : discussionKey(instance, selection);

    const discussionQuery = useQuery<CanonicalDiscussionBrowserProjection, unknown>({
      queryKey: selectedDiscussionKey,
      enabled: selection !== null && discussionOpen,
      retry: false,
      retryOnMount: false,
      staleTime: Infinity,
      queryFn: () => {
        if (selection === null) {
          throw new Error("An object selection is required");
        }
        return readDiscussion(selection.origin);
      },
    });

    const currentObjectFailure = objectQuery.isError
      ? classifyFailure(objectQuery.error)
      : objectQuery.isSuccess ? null : objectFailure;
    const currentDiscussionFailure = discussionQuery.isError
      ? classifyFailure(discussionQuery.error)
      : discussionQuery.isSuccess ? null : discussionFailure;

    React.useEffect(() => {
      const item = objectQuery.data;
      if (selection === null || item === undefined || !matchesIdentity(acceptedContext, selection.origin)) return;
      const initializing = initializedEditor.current !== selection.sequence;
      const values: ContentValues = {};
      for (const field of contentFields[item.objectType]) {
        const value = item[field as keyof CanonicalWorkItemBrowserProjection];
        if (value !== undefined && (value === null || typeof value === "string" || typeof value === "number" || typeof value === "boolean")) {
          values[field] = displayContent(value);
        }
      }
      if (initializing) {
        initializedEditor.current = selection.sequence;
        editForm.reset(values);
        estimateForm.reset({ points: item.taskPoints == null ? "" : String(item.taskPoints) });
        if (item.workflowStatus !== undefined && item.completionPercentage !== undefined)
          executionForm.reset({ workflowStatus: item.workflowStatus, completionPercentage: String(item.completionPercentage) });
      } else {
        for (const [field, value] of Object.entries(values)) {
          if (!editForm.getFieldState(field).isDirty) editForm.resetField(field, { defaultValue: value });
        }
        if (!estimateForm.getFieldState("points").isDirty) estimateForm.reset({ points: item.taskPoints == null ? "" : String(item.taskPoints) });
        if (!executionForm.formState.isDirty && item.workflowStatus !== undefined && item.completionPercentage !== undefined)
          executionForm.reset({ workflowStatus: item.workflowStatus, completionPercentage: String(item.completionPercentage) });
      }
    }, [selection, objectQuery.data, acceptedContext, editForm.reset, editForm.resetField, editForm.getFieldState,
      estimateForm.reset, estimateForm.getFieldState, executionForm.reset, executionForm.formState.isDirty]);

    const removeSelectionQueries = React.useCallback(
      (current: Selection) => {
        queryClient.removeQueries({
          queryKey: objectKey(instance, current),
          exact: true,
        });
        queryClient.removeQueries({
          queryKey: discussionKey(instance, current),
          exact: true,
        });
      },
      [instance, queryClient],
    );

    const openObject = React.useCallback(
      async (origin: PopupOrigin): Promise<void> => {
        if (productCreateRef.current !== null) throw new Error("Finish or discard the Product creation draft first.");
        const previous = selectionRef.current;
        if (previous !== null) {
          if (commentPending.current || writePendingRef.current || writeUncertainRef.current || executionPreparingRef.current || hasCommentDraft() || hasWorkDraft()) {
            setCommentFeedback({ severity: "warning", text: "Finish or discard the current draft before opening another item." });
            throw new Error("The current draft prevents opening another item");
          }
          removeSelectionQueries(previous);
        }

        commentForm.reset({ body: "", flag: null });
        editForm.reset({}); createForm.reset(); estimateForm.reset(); executionForm.reset(); initializedEditor.current = null;
        setCreateOpen(false); setCreationConflict(false); setEditFeedback(null); setExecutionFeedback(null);
        setProposalHandoff(null);
        setActionPanel(null); setSplitTitles(["", ""]); setSplitDescriptions(["", ""]); splitDescriptionBase.current = ""; setBlockerReason(""); setRecipientId(""); setHandoffReason(""); setHandoffIntent(null); setActionFeedback(null);
        setCommentFeedback(null);

        const next: Selection = {
          origin: structuredClone(origin),
          sequence: ++sequenceRef.current,
        };
        selectionRef.current = next;
        setSelection(next);
        setObjectFailure(null);
        setDiscussionOpen(false);
        setDiscussionFailure(null);
        detailSequence.current += 1;
        setDetail(null);

        try {
          await queryClient.fetchQuery({
            queryKey: objectKey(instance, next),
            queryFn: () => object(next.origin),
            retry: false,
            staleTime: 0,
          });
          if (selectionRef.current !== next) {
            throw new Error("The popup selection changed before inspection completed");
          }
          requireIdentity(next.origin);
        } catch (error) {
          if (selectionRef.current === next) {
            setObjectFailure(classifyFailure(error));
          }
          throw error;
        }
      },
      [commentForm.reset, editForm.reset, createForm.reset, estimateForm.reset, executionForm.reset, hasCommentDraft, hasWorkDraft, instance, object, queryClient, removeSelectionQueries],
    );

    // Search has already performed the independently authorized object read.
    const openResolved = React.useCallback(
      (origin: PopupOrigin, item: CanonicalWorkItemBrowserProjection): void => {
        requireIdentity(origin);
        validateObject(item, origin);
        if (item.deliveryScope !== undefined && (item.deliveryScope.sessionId !== origin.sessionId ||
            item.deliveryScope.projectId !== origin.projectId || item.deliveryScope.sprintId !== origin.sprintId)) {
          throw new Error("The resolved object delivery scope does not match its origin");
        }
        if (item.revision !== origin.revision) {
          throw new Error("The resolved object revision does not match its origin");
        }
        if (productCreateRef.current !== null) throw new Error("Finish or discard the Product creation draft first.");
        const previous = selectionRef.current;
        if (previous !== null) {
          if (commentPending.current || writePendingRef.current || writeUncertainRef.current || executionPreparingRef.current || hasCommentDraft() || hasWorkDraft()) {
            setCommentFeedback({ severity: "warning", text: "Finish or discard the current draft before opening another item." });
            throw new Error("The current draft prevents opening another item");
          }
          removeSelectionQueries(previous);
        }
        commentForm.reset({ body: "", flag: null });
        editForm.reset({}); createForm.reset(); estimateForm.reset(); executionForm.reset(); initializedEditor.current = null;
        setCreateOpen(false); setCreationConflict(false); setEditFeedback(null); setExecutionFeedback(null);
        setProposalHandoff(null);
        setActionPanel(null); setSplitTitles(["", ""]); setSplitDescriptions(["", ""]); splitDescriptionBase.current = ""; setBlockerReason(""); setRecipientId(""); setHandoffReason(""); setHandoffIntent(null); setActionFeedback(null);
        setCommentFeedback(null);
        const next: Selection = {
          origin: structuredClone(origin),
          sequence: ++sequenceRef.current,
        };
        const resolvedItem = origin.projectId !== undefined && origin.sprintId !== undefined
          ? { ...item, deliveryScope: { sessionId: origin.sessionId, projectId: origin.projectId, sprintId: origin.sprintId } }
          : item;
        queryClient.setQueryData(objectKey(instance, next), resolvedItem);
        selectionRef.current = next;
        setObjectFailure(null);
        setDiscussionOpen(false);
        setDiscussionFailure(null);
        detailSequence.current += 1;
        setDetail(null);
        setSelection(next);
      },
      [commentForm.reset, editForm.reset, createForm.reset, estimateForm.reset, executionForm.reset, hasCommentDraft, hasWorkDraft, instance, queryClient, removeSelectionQueries],
    );

    const retryObject = React.useCallback(async (): Promise<boolean> => {
      const current = selectionRef.current;
      if (current === null) return false;

      setObjectFailure(null);
      try {
        await queryClient.fetchQuery({
          queryKey: objectKey(instance, current),
          queryFn: () => object(current.origin),
          retry: false,
          staleTime: 0,
        });
        return selectionRef.current === current;
      } catch (error) {
        if (selectionRef.current === current) {
          setObjectFailure(classifyFailure(error));
        }
        return false;
      }
    }, [instance, object, queryClient]);

    const discussion = React.useCallback(async (): Promise<void> => {
      const current = selectionRef.current;
      if (current === null) {
        throw new Error("An object selection is required");
      }

      setDiscussionOpen(true);
      setDiscussionFailure(null);
      try {
        await queryClient.fetchQuery({
          queryKey: discussionKey(instance, current),
          queryFn: () => readDiscussion(current.origin),
          retry: false,
          staleTime: 0,
        });
      } catch (error) {
        if (selectionRef.current === current) {
          setDiscussionFailure(classifyFailure(error));
        }
      }
    }, [instance, queryClient, readDiscussion]);

    const readDetail = React.useCallback(async (current: Selection, panel: DetailPanel,
      fallbackToAttachments = false): Promise<void> => {
      const request = ++detailSequence.current;
      const origin = current.origin;
      const state = queryClient.getQueryState<CanonicalWorkItemBrowserProjection>(objectKey(instance, current));
      const item = state?.status === "success" && state.fetchStatus === "idle" && !state.isInvalidated &&
        state.data !== undefined && matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin)
        ? validateObject(state.data, origin) : undefined;
      const decision = item === undefined ? "unavailable" : detailDecision(item, origin, panel);
      if (decision !== "allowed") {
        if (panel === "activity" && decision === "denied" && fallbackToAttachments && item !== undefined &&
            detailDecision(item, origin, "attachments") === "allowed") {
          await readDetail(current, "attachments");
          return;
        }
        setDetail({ selection: current, panel, status: fallbackToAttachments ? "unavailable" : decision, entries: [] });
        return;
      }
      setDetail((previous) => ({
        selection: current, panel, status: "loading",
        entries: previous?.selection === current && previous.panel === panel ? previous.entries : [],
      }));
      try {
        requireIdentity(origin);
        let status: DetailState["status"];
        let entries: DetailState["entries"] = [];
        let sessionRejected = false;
        if (origin.projectId !== undefined && origin.sprintId !== undefined &&
            (origin.objectType === "story" || origin.objectType === "task")) {
          const scope = { actorId: origin.actorId, sessionId: origin.sessionId,
            workspaceId: origin.workspaceId, projectId: origin.projectId, sprintId: origin.sprintId };
          if (panel === "activity") {
            const result = await delivery.readActivity(scope, origin.objectType, origin.objectId);
            status = result.outcome;
            if (result.outcome === "allowed") entries = result.activities.map((entry) => ({
              id: entry.id, text: activityText(entry),
            }));
          } else {
            const result = await delivery.readAttachments(scope, origin.objectType, origin.objectId);
            status = result.outcome;
            if (result.outcome === "allowed") entries = result.attachments.map((entry) => ({
              id: entry.id, text: JSON.stringify(entry.metadata),
            }));
          }
        } else if (origin.productId !== undefined && origin.projectId === undefined && origin.sprintId === undefined) {
          const scope = { actorId: origin.actorId, sessionId: origin.sessionId,
            workspaceId: origin.workspaceId, productId: origin.productId,
            objectType: origin.objectType, objectId: origin.objectId };
          if (panel === "activity") {
            const result = await product.readActivity(scope);
            sessionRejected = result.status === "rejected" && result.error === 401;
            status = result.status === "confirmed" ? "allowed" :
              result.status === "rejected" && (result.error === 401 || result.error === 403 || result.error === "Inspection denied")
                ? "denied" : result.status === "unavailable" ? "unavailable" : "failed";
            if (result.status === "confirmed") entries = result.data.activities.map((entry) => ({
              id: entry.id, text: activityText(entry),
            }));
          } else {
            const result = await product.readAttachments(scope);
            status = result.status === "confirmed" ? "allowed" :
              result.status === "rejected" && (result.error === 401 || result.error === 403 || result.error === "Inspection denied")
                ? "denied" : result.status === "unavailable" ? "unavailable" : "failed";
            if (result.status === "confirmed") entries = result.data.attachments.map((entry) => ({
              id: entry.id, text: JSON.stringify(entry.metadata),
            }));
          }
        } else {
          throw new Error("The inspection context is incomplete");
        }
        requireIdentity(origin);
        if (selectionRef.current !== current || request !== detailSequence.current) return;
        if (panel === "activity" && status === "denied" && !sessionRejected && fallbackToAttachments) {
          await readDetail(current, "attachments");
          return;
        }
        setDetail((previous) => ({ selection: current, panel, status,
          entries: status === "allowed" ? entries : status === "denied" ? [] :
            previous?.selection === current && previous.panel === panel ? previous.entries : [] }));
      } catch (error) {
        if (selectionRef.current !== current || request !== detailSequence.current) return;
        const failure = classifyFailure(error);
        const sessionRejected = error instanceof Error && "status" in error && error.status === 401;
        if (panel === "activity" && failure === "denied" && !sessionRejected && fallbackToAttachments) {
          await readDetail(current, "attachments");
          return;
        }
        setDetail((previous) => ({ selection: current, panel,
          status: failure === "denied" ? "denied" : failure === "unavailable" ? "unavailable" : "failed",
          entries: failure !== "denied" && previous?.selection === current && previous.panel === panel ? previous.entries : [] }));
      }
    }, [delivery, product, queryClient, instance]);

    React.useEffect(() => {
      const current = selectionRef.current;
      const active = detailRef.current;
      if (objectQuery.data !== undefined && current !== null && active?.selection === current)
        void readDetail(current, active.panel);
    }, [objectQuery.data, readDetail]);

    const openDetails = React.useCallback((origin: PopupOrigin): void => {
      const opening = openObject(origin);
      const current = selectionRef.current;
      void opening.then(() => {
        if (current !== null && selectionRef.current === current) return readDetail(current, "activity", true);
      }).catch(() => {});
    }, [openObject, readDetail]);

    const finishClose = React.useCallback(
      (): void => {
        const current = selectionRef.current;
        if (current === null && productCreateRef.current === null) return;

        selectionRef.current = null;
        if (current !== null) removeSelectionQueries(current);
        productCreateRef.current = null; setProductCreate(null); productCreateForm.reset({});
        setProposalHandoff(null);
        setSelection(null);
        setDiscussionOpen(false);
        setObjectFailure(null);
        setDiscussionFailure(null);
        detailSequence.current += 1;
        setDetail(null);
        setConfirmCommentDiscard(false);
        setCommentFeedback(null);
        commentForm.reset({ body: "", flag: null });
        editForm.reset({}); createForm.reset(); estimateForm.reset(); executionForm.reset(); initializedEditor.current = null;
        setCreateOpen(false); setCreationConflict(false); setEditFeedback(null); setExecutionFeedback(null);
        setActionPanel(null); setSplitTitles(["", ""]); setSplitDescriptions(["", ""]); splitDescriptionBase.current = ""; setBlockerReason(""); setRecipientId(""); setHandoffReason(""); setHandoffIntent(null); setActionFeedback(null);
        onClose();
      },
      [commentForm.reset, editForm.reset, createForm.reset, estimateForm.reset, executionForm.reset, productCreateForm.reset, onClose, removeSelectionQueries],
    );

    const refreshProductAfterWrite = React.useCallback(async (): Promise<void> => {
      const target = productCreateRef.current;
      const current = selectionRef.current;
      const cached = current === null ? undefined : queryClient.getQueryData<CanonicalWorkItemBrowserProjection>(objectKey(instance, current));
      const origin = target ?? current?.origin;
      const productId = target?.productId ?? current?.origin.productId ?? cached?.productId;
      if (origin === undefined || productId === undefined || writePendingRef.current || productRecovery === null ||
          !matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin)) return;
      writePendingRef.current = true; setWritePending(true);
      try {
        const scope = { actorId: origin.actorId, sessionId: origin.sessionId, workspaceId: origin.workspaceId, productId };
        const hierarchy = await product.readHierarchy({ ...scope, branchType: "product", branchId: productId });
        if (hierarchy.status !== "confirmed" || !matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin) ||
            productCreateRef.current !== target || selectionRef.current !== current) throw new Error("The Product could not be refreshed.");
        let missing = false;
        if (target !== null) {
          let parent: { revision?: number; controls?: readonly ScopedControlAccessBrowserProjection[] } | undefined;
          if (target.parentType === "product") parent = hierarchy.data.product;
          else {
            const result = await product.readObject({ ...scope, objectType: target.parentType, objectId: target.parentId });
            if (result.status === "confirmed") parent = result.data;
            else if (result.error === 404) missing = true;
            else throw new Error("The Product parent could not be refreshed.");
          }
          if (!missing && (parent === undefined || parent.revision === undefined || !Array.isArray(parent.controls)))
            throw new Error("The Product parent permissions could not be refreshed.");
          if (!matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin) || productCreateRef.current !== target)
            throw new Error("The Product context changed.");
          const refreshed = { ...target, parentRevision: parent?.revision ?? target.parentRevision, controls: parent?.controls ?? [] };
          productCreateRef.current = refreshed; setProductCreate(refreshed);
        } else if (current !== null) {
          const result = await product.readObject({ ...scope, objectType: current.origin.objectType, objectId: current.origin.objectId });
          if (result.status === "confirmed") {
            if (!await retryObject()) throw new Error("The work item could not be refreshed.");
          } else if (result.error === 404) {
            missing = true;
            await retryObject(); // Marks the retained inspection stale and disables its controls.
          } else throw new Error("The work item could not be refreshed.");
          if (selectionRef.current !== current || !matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin))
            throw new Error("The Product context changed.");
        }
        saveOwner.resumeProductAfterRefresh(scope);
        void queryClient.invalidateQueries({ queryKey: productQueryKeys.hierarchy(scope, productId) });
        writeUncertainRef.current = false; setWriteUncertain(false); setProductRecovery(null);
        const message = missing ? "The work item or parent is no longer available. The earlier action was not confirmed; your draft is retained." :
          productRecovery === "uncertain" ? "Product refreshed. The earlier action remains unconfirmed; review your retained draft before retrying." :
          "Product refreshed. Review your retained draft before retrying.";
        setEditFeedback(message); setActionFeedback(message);
      } catch (error) {
        const message = error instanceof Error ? error.message : "The Product could not be refreshed.";
        setEditFeedback(message); setActionFeedback(message);
      } finally { writePendingRef.current = false; setWritePending(false); }
    }, [instance, product, productRecovery, queryClient, retryObject, saveOwner]);

    const requestClose = React.useCallback(
      (): Promise<"closed" | "stayed"> => {
        if (selectionRef.current === null && productCreateRef.current === null) return Promise.resolve("closed");
        if (commentPending.current || writePendingRef.current || writeUncertainRef.current || executionPreparingRef.current) {
          setCommentFeedback({ severity: "warning", text: "A change is pending or awaiting confirmation." });
          return Promise.resolve("stayed");
        }
        if (hasCommentDraft() || hasWorkDraft()) {
          if (closeDecision.current !== null) return Promise.resolve("stayed");
          setConfirmCommentDiscard(true);
          return new Promise((resolve) => { closeDecision.current = resolve; });
        }
        finishClose();
        return Promise.resolve("closed");
      },
      [finishClose, hasCommentDraft, hasWorkDraft],
    );

    const close = React.useCallback((_event: object): void => {
      void requestClose();
    }, [requestClose]);

    const stay = React.useCallback(() => {
      setConfirmCommentDiscard(false);
      const resolve = closeDecision.current;
      closeDecision.current = null;
      resolve?.("stayed");
    }, []);

    const discard = React.useCallback(() => {
      if (commentPending.current || writePendingRef.current || writeUncertainRef.current || executionPreparingRef.current) return;
      const resolve = closeDecision.current;
      closeDecision.current = null;
      finishClose();
      resolve?.("closed");
    }, [finishClose]);

    React.useEffect(() => {
      if (
        selection !== null &&
        !matchesIdentity(acceptedContext, selection.origin)
      ) {
        close({});
      }
    }, [acceptedContext, close, commentRequest.isPending, selection]);

    React.useEffect(() => {
      if (productCreate !== null && !matchesIdentity(acceptedContext, productCreate)) void requestClose();
    }, [acceptedContext, productCreate, requestClose]);

    React.useEffect(
      () => () => {
        const current = selectionRef.current;
        selectionRef.current = null;
        closeDecision.current?.("stayed");
        closeDecision.current = null;
        if (current !== null) removeSelectionQueries(current);
      },
      [removeSelectionQueries],
    );

    const currentWritable = React.useCallback(() => {
      const current = selectionRef.current;
      if (current === null) throw new Error("An object selection is required");
      requireIdentity(current.origin);
      const state = queryClient.getQueryState<CanonicalWorkItemBrowserProjection>(objectKey(instance, current));
      if (state?.status !== "success" || state.fetchStatus !== "idle" || state.isInvalidated || state.data === undefined)
        throw new Error("A current object projection is required.");
      return { current, item: validateObject(state.data, current.origin) };
    }, [instance, queryClient]);

    const openProductCreate = React.useCallback((target: ProductCreateTarget): void => {
      if (!matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, target) || selectionRef.current !== null ||
          productCreateRef.current !== null || writePendingRef.current || writeUncertainRef.current) throw new Error("The popup is unavailable for a new draft.");
      const expected = { product: "initiative", initiative: "epic", epic: "story", story: "task" } as const;
      if (expected[target.parentType] !== target.childType || !target.productId || !target.parentId ||
          !Number.isSafeInteger(target.parentRevision) || target.parentRevision < 0 ||
          target.parentType === "product" && target.parentId !== target.productId ||
          (target.childType === "epic" || target.childType === "story") &&
            (target.horizon === undefined || !["now", "next", "later", "done"].includes(target.horizon) || target.childType === "epic" && target.horizon === "done") ||
          (target.childType === "initiative" || target.childType === "task") && target.horizon !== undefined ||
          !target.controls.some(control => control.actorId === target.actorId && control.workspaceId === target.workspaceId &&
            control.resourceId === target.parentId && control.resourceRevision === target.parentRevision &&
            control.action === "product_content_create" && control.field === null && control.relationship === null && control.decision === "allowed")) {
        throw new Error("The Product creation scope or action is unavailable.");
      }
      const captured = structuredClone(target);
      productCreateRef.current = captured; setProductCreate(captured);
      productCreateForm.reset(Object.fromEntries(productCreateFields[captured.childType].map(field => [field, ""])));
      setEditFeedback(null);
    }, [productCreateForm.reset]);

    const submitProductCreate = React.useCallback(async (values: ContentValues): Promise<void> => {
      const target = productCreateRef.current;
      if (target === null || writePendingRef.current || writeUncertainRef.current ||
          !matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, target)) throw new Error("The Product creation draft is no longer current.");
      const fields: Record<string, BrowserJsonValue> = {};
      for (const field of productCreateFields[target.childType]) fields[field] = contentValue(field, values[field] ?? "");
      if (target.horizon !== undefined) fields.horizon = target.horizon;
      if (typeof fields.title !== "string" || !fields.title.trim() ||
          Object.hasOwn(fields, "workKey") && (typeof fields.workKey !== "string" || !fields.workKey.trim())) throw new Error("Title and work key are required.");
      writePendingRef.current = true; setWritePending(true); setEditFeedback(null);
      let submitted = false;
      try {
        const result = target.parentType === "product"
          ? await product.readHierarchy({ actorId: target.actorId, workspaceId: target.workspaceId, productId: target.productId, branchType: "product", branchId: target.productId })
          : await product.readObject({ actorId: target.actorId, workspaceId: target.workspaceId, productId: target.productId,
              objectType: target.parentType, objectId: target.parentId });
        if (productCreateRef.current !== target || !matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, target) || result.status !== "confirmed")
          throw new Error("The Product parent could not be confirmed.");
        const parent = target.parentType === "product" && "product" in result.data ? result.data.product : result.data;
        if (parent === undefined || !("revision" in parent) || !("controls" in parent) || !Array.isArray(parent.controls))
          throw new Error("The Product parent permissions could not be confirmed.");
        if (parent.revision !== target.parentRevision) {
          writeUncertainRef.current = true; setWriteUncertain(true); setProductRecovery("conflict");
          throw new Error("The Product parent changed. Refresh it before retrying.");
        }
        submitted = true;
        await saveOwner.submit({ kind: "product", actorId: target.actorId, sessionId: target.sessionId, workspaceId: target.workspaceId,
          productId: target.productId, objectType: target.childType, parentId: target.parentId, parentRevision: target.parentRevision,
          controls: parent.controls, fields, submittedDraft: fields });
        if (productCreateRef.current === target) {
          const newer = productCreateFields[target.childType].some(field => (productCreateForm.getValues(field) ?? "") !== "");
          if (newer) setEditFeedback("Created successfully; newer draft values were retained.");
          else finishClose();
        }
      } catch (error) {
        if (submitted && (saveOwner.phase === "uncertain" || saveOwner.error === 409)) {
          writeUncertainRef.current = true; setWriteUncertain(true);
          setProductRecovery(saveOwner.phase === "uncertain" ? "uncertain" : "conflict");
        }
        if (productCreateRef.current === target) setEditFeedback(submitted && saveOwner.phase === "uncertain" ? "Creation outcome is uncertain; your draft is retained." : error instanceof Error ? error.message : "Creation failed.");
        throw error;
      } finally { writePendingRef.current = false; setWritePending(false); }
    }, [product, saveOwner, finishClose, productCreateForm.getValues]);

    const save = React.useCallback(async (values: Readonly<Record<string, unknown>>): Promise<void> => {
      if (writePendingRef.current || writeUncertainRef.current) throw new Error("A change is pending or awaiting confirmation.");
      const { current, item } = currentWritable();
      const origin = current.origin;
      const deliveryTask = origin.projectId !== undefined && origin.sprintId !== undefined && item.objectType === "task";
      if (!deliveryTask && origin.productId === undefined) throw new Error("This object cannot be edited in the current context.");
      const action = deliveryTask ? "delivery_task_content" : "product_content_update";
      if (!controlAllowed(item, action, null)) throw new Error("Content editing is unavailable.");
      const fields: Record<string, BrowserJsonValue> = {};
      for (const field of contentFields[item.objectType]) {
        if (!Object.hasOwn(values, field) || !controlAllowed(item, action, field) ||
            deliveryTask && !["title", "description", "completionCriteria"].includes(field)) continue;
        const raw = values[field];
        const value = typeof raw === "string" ? contentValue(field, raw) : raw;
        if (!(value === null || typeof value === "string" || typeof value === "number" && Number.isFinite(value) || typeof value === "boolean"))
          throw new TypeError("Invalid content value.");
        const old = item[field as keyof CanonicalWorkItemBrowserProjection];
        if (old !== undefined && !sameContent(value, old as BrowserJsonValue)) {
          if (field === "personaId" && (!personaChoicesCurrent ||
              queryClient.getQueryState(personaKey)?.isInvalidated !== false ||
              queryClient.getQueryState(personaKey)?.fetchStatus !== "idle" ||
              (value !== null && !personaChoices.data?.personas.some(persona => persona.id === value)))) {
            throw new Error("Persona choices are unavailable or have changed. Refresh them before saving.");
          }
          fields[field] = value;
        }
      }
      if (Object.keys(fields).length === 0) throw new Error("There are no permitted changes to save.");
      const base = { actorId: origin.actorId, sessionId: origin.sessionId, workspaceId: origin.workspaceId,
        objectId: item.id, fields, submittedDraft: { ...fields }, controls: item.controls, expectedRevision: item.revision };
      const submission: ObjectSaveSubmission = deliveryTask
        ? { ...base, kind: "delivery", objectType: "task", projectId: origin.projectId!, sprintId: origin.sprintId! }
        : { ...base, kind: "product", objectType: item.objectType, productId: origin.productId!,
            ...(origin.parentId === undefined ? {} : { parentId: origin.parentId }) };
      writePendingRef.current = true; setWritePending(true); setEditFeedback(null);
      try {
        await saveOwner.submit(submission);
        if (selectionRef.current === current) setEditFeedback("Changes saved.");
      } catch (error) {
        if (saveOwner.phase === "uncertain" || (submission.kind === "product" && saveOwner.error === 409)) {
          writeUncertainRef.current = true; setWriteUncertain(true);
          if (submission.kind === "product") setProductRecovery(saveOwner.phase === "uncertain" ? "uncertain" : "conflict");
        }
        if (selectionRef.current === current) setEditFeedback(saveOwner.phase === "uncertain" ? "Save outcome is uncertain; your draft is retained." : "Changes could not be saved; your draft is retained.");
        throw error;
      } finally { writePendingRef.current = false; setWritePending(false); }
    }, [currentWritable, saveOwner, personaChoicesCurrent, personaChoices.data, personaKey, queryClient]);

    const createTask = React.useCallback(async (values: CreateTaskValues): Promise<void> => {
      if (writePendingRef.current || writeUncertainRef.current || creationConflict) throw new Error("A change is pending or requires a refresh.");
      const { current, item } = currentWritable();
      if (item.objectType !== "story") throw new Error("A Story is required to create a Task.");
      const origin = current.origin;
      const deliveryContext = origin.projectId !== undefined && origin.sprintId !== undefined;
      const action = deliveryContext ? "delivery_task_create" : "product_content_create";
      if ((!deliveryContext && origin.productId === undefined) || !controlAllowed(item, action, null) ||
          createTaskFields.some(field => !controlAllowed(item, action, field))) throw new Error("Task creation is unavailable.");
      const fields = { workKey: values.workKey, title: values.title, description: values.description, completionCriteria: values.completionCriteria };
      if (!fields.workKey.trim() || !fields.title.trim()) throw new Error("Task key and title are required.");
      writePendingRef.current = true; setWritePending(true); setEditFeedback(null);
      let dispatched = false;
      try {
        if (deliveryContext) {
          dispatched = true;
          const result = await delivery.createTask({ actorId: origin.actorId, sessionId: origin.sessionId, workspaceId: origin.workspaceId,
            projectId: origin.projectId!, sprintId: origin.sprintId!, storyId: item.id }, { fields, expectedStoryRevision: item.revision });
          if (matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin)) {
            for (const key of taskCreationQueryKeys(queryClient, { actorId: origin.actorId, sessionId: origin.sessionId,
              workspaceId: origin.workspaceId, objectType: "task", objectId: result.taskId, parentId: item.id,
              projectId: origin.projectId!, sprintId: origin.sprintId!,
              ...(item.productId === undefined ? {} : { productId: item.productId }) })) {
              void queryClient.invalidateQueries({ queryKey: key, exact: true });
            }
          }
          if (selectionRef.current === current && matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin))
            for (const field of createTaskFields) if (createForm.getValues(field) === fields[field]) createForm.resetField(field, { defaultValue: "" });
        } else {
          await saveOwner.submit({ kind: "product", actorId: origin.actorId, sessionId: origin.sessionId, workspaceId: origin.workspaceId,
            productId: origin.productId!, objectType: "task", parentId: item.id, parentRevision: item.revision,
            fields, submittedDraft: fields, controls: item.controls });
        }
        if (selectionRef.current === current) { setCreateOpen(false); setEditFeedback("Task created."); }
      } catch (error) {
        if (saveOwner.phase === "uncertain" || dispatched && !definiteWriteFailure(error)) { writeUncertainRef.current = true; setWriteUncertain(true); }
        if (!deliveryContext && (saveOwner.phase === "uncertain" || saveOwner.error === 409)) {
          writeUncertainRef.current = true; setWriteUncertain(true);
          setProductRecovery(saveOwner.phase === "uncertain" ? "uncertain" : "conflict");
        }
        if (selectionRef.current === current) {
          if (deliveryContext && error instanceof Error && error.name === "DeliveryHttpError" && "status" in error && error.status === 409) {
            setCreationConflict(true);
            setEditFeedback("The Story changed. Refresh it before retrying; your Task draft is retained.");
          } else setEditFeedback(writeUncertainRef.current ? "Task creation outcome is uncertain; your draft is retained." : "Task creation failed; your draft is retained.");
        }
        return;
      } finally { writePendingRef.current = false; setWritePending(false); }
    }, [creationConflict, currentWritable, createForm.getValues, createForm.resetField, delivery, queryClient, saveOwner]);

    const saveTaskEstimate = React.useCallback(async (values: EstimateValues): Promise<void> => {
      if (writePendingRef.current || writeUncertainRef.current) throw new Error("A change is pending or awaiting confirmation.");
      const { current, item } = currentWritable();
      const origin = current.origin;
      if (item.objectType !== "task" || origin.projectId === undefined || origin.sprintId === undefined ||
          !controlAllowed(item, "task_estimate", null) || !controlAllowed(item, "task_estimate", "taskPoints")) throw new Error("Task estimation is unavailable.");
      const points = values.points.trim() === "" ? null : Number(values.points);
      if (points !== null && (!Number.isFinite(points) || points < 0)) throw new Error("Points must be a non-negative number.");
      writePendingRef.current = true; setWritePending(true); setEditFeedback(null);
      try {
        const result = await delivery.saveTaskEstimate({ actorId: origin.actorId, sessionId: origin.sessionId, workspaceId: origin.workspaceId,
          projectId: origin.projectId, sprintId: origin.sprintId, taskId: item.id }, { points, expectedRevision: item.revision });
        if (selectionRef.current === current && matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin)) {
          for (const key of objectSaveQueryKeys(queryClient, { actorId: origin.actorId, sessionId: origin.sessionId,
            workspaceId: origin.workspaceId, objectType: "task", objectId: result.taskId,
            projectId: origin.projectId, sprintId: origin.sprintId }, [])) void queryClient.invalidateQueries({ queryKey: key, exact: true });
          if (estimateForm.getValues("points") === values.points) estimateForm.reset({ points: values.points });
          setEditFeedback("Task estimate saved.");
        }
      } catch (error) {
        if (!definiteWriteFailure(error)) { writeUncertainRef.current = true; setWriteUncertain(true); }
        if (selectionRef.current === current) setEditFeedback(writeUncertainRef.current ? "Estimate outcome is uncertain; your draft is retained." : "Estimate could not be saved; your draft is retained.");
        throw error;
      } finally { writePendingRef.current = false; setWritePending(false); }
    }, [currentWritable, delivery, estimateForm.getValues, estimateForm.reset, queryClient]);

    const requestActionPanel = React.useCallback((next: typeof actionPanel, requestedBlocker?: "set_blocker" | "resolve_blocker"): void => {
      if (writePendingRef.current || writeUncertainRef.current) { setActionFeedback("A change is pending or awaiting confirmation."); return; }
      const origin = selectionRef.current?.origin;
      if (origin?.projectId !== undefined && origin.sprintId !== undefined) {
        const guard = collaborationMutation?.getLedger().entries.find(entry => entry.workspaceId === origin.workspaceId &&
          entry.projectId === origin.projectId && entry.sprintId === origin.sprintId && entry.taskId === origin.objectId);
        if (guard?.blockerPending || guard?.handoffPending || guard?.handoffResponsePending || guard?.managedOwnerPending) {
          setActionFeedback("A Task action is pending or awaiting confirmation."); return;
        }
      }
      if (next === "blocker") {
        const { current, item } = currentWritable();
        const operation = item.blocked === true ? "resolve_blocker" : "set_blocker";
        if (item.objectType !== "task" || typeof item.blocked !== "boolean" ||
            (requestedBlocker !== undefined && requestedBlocker !== operation) || !controlAllowed(item, operation, null))
          throw new Error("The blocker action is unavailable or has changed.");
        setBlockerIntent({ sequence: current.sequence, revision: item.revision, operation });
        setBlockerSubmitted(false);
      }
      const dirty = actionPanel === "split" && (splitTitles.some(title => title.length > 0) || splitDescriptions.some(description => description !== splitDescriptionBase.current)) ||
        actionPanel === "blocker" && blockerReason.length > 0 || actionPanel === "ownership" && (recipientId.length > 0 || handoffReason.length > 0);
      if (dirty) { nextActionPanel.current = next; setActionDiscard(true); return; }
      if (next === "split" && actionPanel !== "split") {
        const { item } = currentWritable();
        splitDescriptionBase.current = item.objectType === "task" ? item.description ?? "" : "";
        setSplitDescriptions([splitDescriptionBase.current, splitDescriptionBase.current]);
      }
      setActionPanel(next); setActionFeedback(null);
    }, [actionPanel, splitTitles, splitDescriptions, blockerReason, recipientId, handoffReason, collaborationMutation, currentWritable]);

    const taskCollaboration = React.useCallback(async (operation: "set_blocker" | "resolve_blocker" | "handoff" | "managed_owner" | "accept_handoff" | "refuse_handoff",
      choices?: Readonly<{ actorId: string; sessionId: string; workspaceId: string; projectId: string; sprintId: string; taskId: string;
        taskRevision: number; recipients: readonly Readonly<{ accountId: string }>[] }>): Promise<void> => {
      const { current, item } = currentWritable(), origin = current.origin;
      if (collaborationMutation === null || item.objectType !== "task" || origin.projectId === undefined || origin.sprintId === undefined ||
          item.deliveryScope?.sessionId !== origin.sessionId || !controlAllowed(item, operation, null)) throw new Error("The Task action is unavailable.");
      if ((operation === "set_blocker" || operation === "resolve_blocker") &&
          (blockerIntent === null || blockerIntent.sequence !== current.sequence || blockerIntent.revision !== item.revision ||
           blockerIntent.operation !== operation || item.blocked !== (operation === "resolve_blocker")))
        throw new Error("The blocker action or Task revision changed. Reopen the confirmation.");
      if (operation === "set_blocker" && !isNonblankBlockerReason(blockerReason))
        throw new Error("A blocker reason is required.");
      const control = item.controls.find(value => value.action === operation && value.field === null && value.relationship === null &&
        value.actorId === origin.actorId && value.workspaceId === origin.workspaceId && value.resourceId === item.id &&
        value.resourceRevision === item.revision && value.decision === "allowed");
      if (control === undefined) throw new Error("The Task control changed.");
      const path = { workspace_id: origin.workspaceId, project_id: origin.projectId, sprint_id: origin.sprintId, task_id: item.id };
      const feedbackOrigin = { actorId: origin.actorId, sessionId: origin.sessionId, path, requestId: crypto.randomUUID() };
      setActionFeedback(null);
      if (operation === "set_blocker") await collaborationMutation.setBlocker(origin.actorId, path, control, { revision: item.revision, reason: blockerReason }, item);
      else if (operation === "resolve_blocker") await collaborationMutation.submitBlockerResolution(origin.actorId, path, control, { revision: item.revision }, item);
      else if (operation === "accept_handoff" || operation === "refuse_handoff") collaborationMutation.submitHandoffResponse(feedbackOrigin, item, control,
        { revision: item.revision, response: operation === "accept_handoff" ? "accept" : "refuse" });
      else {
        const choiceState = queryClient.getQueryState(["popup-task-recipients", origin.actorId, origin.sessionId, origin.workspaceId,
          origin.projectId, origin.sprintId, origin.objectId, item.revision]);
        if (choiceState?.status !== "success" || choiceState.fetchStatus !== "idle" || choiceState.isInvalidated || choiceState.data !== choices ||
            choices === undefined || choices.actorId !== origin.actorId || choices.sessionId !== origin.sessionId || choices.workspaceId !== origin.workspaceId ||
            choices.projectId !== origin.projectId || choices.sprintId !== origin.sprintId || choices.taskId !== item.id ||
            choices.taskRevision !== item.revision || !choices.recipients.some(value => value.accountId === recipientId)) throw new Error("Current recipient choices are required.");
        if (operation === "handoff") {
          if (handoffIntent === null || handoffIntent.sequence !== current.sequence || handoffIntent.revision !== item.revision ||
              handoffIntent.recipientId !== recipientId || handoffIntent.reason !== handoffReason || !handoffReason.trim())
            throw new Error("The handoff selection or Task revision changed. Reopen the confirmation.");
          await collaborationMutation.submitHandoff(origin.actorId, path, control, { actorId: choices.actorId, sessionId: choices.sessionId,
            workspaceId: choices.workspaceId, projectId: choices.projectId, sprintId: choices.sprintId, taskId: choices.taskId,
            taskRevision: choices.taskRevision, recipientIds: choices.recipients.map(value => value.accountId) },
            { recipientId, reason: handoffReason, revision: item.revision }, item);
        } else collaborationMutation.submitManagedOwner(feedbackOrigin, item, control, { actorId: choices.actorId, sessionId: choices.sessionId,
          path, taskRevision: choices.taskRevision, recipientIds: choices.recipients.map(value => value.accountId) }, { recipientId, revision: item.revision });
      }
      if (selectionRef.current === current) {
        if (operation === "set_blocker" || operation === "resolve_blocker") {
          if (collaborationMutation.getFeedback(origin.actorId, path, "blocker")?.phase === "confirmed") {
            setActionPanel(null); setBlockerIntent(null); setBlockerReason("");
          }
        } else if (operation === "handoff") {
          const phase = collaborationMutation.getFeedback(origin.actorId, path, "handoff")?.phase;
          if (phase === "confirmed") {
            setHandoffIntent(null); setActionPanel(null); setRecipientId(""); setHandoffReason("");
            setActionFeedback("Task handoff confirmed.");
          } else setActionFeedback(phase === "uncertain" ? "The handoff outcome is uncertain; the draft is retained." : "The handoff was not confirmed; the draft is retained.");
        } else setActionFeedback("The Task action was submitted; confirmed state updates only after settlement.");
      }
    }, [currentWritable, collaborationMutation, blockerReason, blockerIntent, recipientId, handoffReason, handoffIntent, queryClient]);

    const execution = React.useCallback(async (values: Readonly<{ workflowStatus?: TaskWorkflowBrowserCategory; completionPercentage?: number }>): Promise<void> => {
      if (executionPreparingRef.current || executionMutation === null) throw new Error("Task execution is unavailable.");
      const { current, item } = currentWritable();
      const origin = current.origin;
      if (item.objectType !== "task" || origin.projectId === undefined || origin.sprintId === undefined ||
          item.deliveryScope?.sessionId !== origin.sessionId || item.deliveryScope.projectId !== origin.projectId ||
          item.deliveryScope.sprintId !== origin.sprintId || item.workflowStatus === undefined || item.completionPercentage === undefined)
        throw new Error("A current delivery Task and workflow are required.");
      const base = item.controls.find(control => control.actorId === origin.actorId && control.workspaceId === origin.workspaceId &&
        control.resourceId === item.id && control.resourceRevision === item.revision && control.action === "task_execution" &&
        control.field === null && control.relationship === null && control.decision === "allowed" &&
        typeof control.workflowRevision === "number" && Number.isSafeInteger(control.workflowRevision) && control.workflowRevision >= 0);
      if (base === undefined || base.workflowRevision === null) throw new Error("Task execution permission is unavailable.");
      const workflowStatus = values.workflowStatus === item.workflowStatus ? undefined : values.workflowStatus;
      const completionPercentage = values.completionPercentage === item.completionPercentage ? undefined : values.completionPercentage;
      if (workflowStatus === undefined && completionPercentage === undefined) throw new Error("No execution changes were submitted.");
      if (workflowStatus !== undefined && (!controlAllowed(item, "task_execution", "workflowStatus") || !base.permittedWorkflowDestinations.includes(workflowStatus)))
        throw new Error("That workflow transition is unavailable.");
      if (completionPercentage !== undefined && (!controlAllowed(item, "task_execution", "completionPercentage") ||
          !Number.isFinite(completionPercentage) || completionPercentage < 0 || completionPercentage > 100)) throw new Error("Completion must be permitted and between 0 and 100.");
      if (((workflowStatus ?? item.workflowStatus) === "done") !== ((completionPercentage ?? item.completionPercentage) === 100))
        throw new Error("Done and 100% completion must agree.");
      const path = { workspace_id: origin.workspaceId, project_id: origin.projectId, sprint_id: origin.sprintId, task_id: item.id };
      if (executionMutation.isBlocked(path)) throw new Error("Task execution is already pending or unresolved.");
      const intent: TaskExecutionIntent = workflowStatus !== undefined
        ? { workflowStatus, ...(completionPercentage === undefined ? {} : { completionPercentage }) }
        : { completionPercentage: completionPercentage! };
      executionPreparingRef.current = true; setExecutionPreparing(true); setExecutionFeedback(null);
      try {
        const command = await buildTaskExecutionCommand({ origin: { actorId: origin.actorId, workspaceId: origin.workspaceId,
          projectId: origin.projectId, sprintId: origin.sprintId, taskId: item.id }, operationId: crypto.randomUUID(), intent,
          taskRevision: item.revision, workflowRevision: base.workflowRevision });
        if (selectionRef.current !== current || currentWritable().item.revision !== item.revision) throw new Error("The Task selection changed.");
        await executionMutation.submit(path, item, command);
        if (selectionRef.current === current && matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin)) {
          const currentValues = executionForm.getValues();
          if ((workflowStatus === undefined || currentValues.workflowStatus === workflowStatus) &&
              (completionPercentage === undefined || Number(currentValues.completionPercentage) === completionPercentage)) {
            executionForm.reset({ workflowStatus: workflowStatus ?? item.workflowStatus,
              completionPercentage: String(completionPercentage ?? item.completionPercentage) });
          }
          setExecutionFeedback("Task execution confirmed.");
        }
      } catch (error) {
        if (selectionRef.current === current) {
          const conflict = error instanceof TaskExecutionCommandError && error.outcome === "rejected" && error.detail instanceof Response && error.detail.status === 409;
          setExecutionFeedback(conflict ? "Task or workflow changed. Refresh before retrying." :
            executionMutation.isBlocked(path) ? "Execution outcome is uncertain. Check its outcome before retrying." :
            error instanceof Error ? error.message : "Task execution failed.");
        }
        throw error;
      } finally { executionPreparingRef.current = false; setExecutionPreparing(false); }
    }, [currentWritable, executionForm.getValues, executionForm.reset, executionMutation]);

    const recoverExecution = React.useCallback(async (): Promise<void> => {
      const current = selectionRef.current;
      if (current === null || executionMutation === null || current.origin.projectId === undefined || current.origin.sprintId === undefined || executionRecovering) return;
      const origin = current.origin;
      const path = { workspace_id: origin.workspaceId, project_id: origin.projectId!, sprint_id: origin.sprintId!, task_id: origin.objectId };
      const entry = executionMutation.getLedger().entries.find(item => item.workspaceId === path.workspace_id && item.projectId === path.project_id &&
        item.sprintId === path.sprint_id && item.taskId === path.task_id && item.operation.command.actorId === origin.actorId && item.operation.phase === "uncertain");
      if (entry === undefined) return;
      setExecutionRecovering(true); setExecutionFeedback(null);
      try {
        await executionMutation.recover(path, entry.operation);
        if (selectionRef.current === current) {
          const settled = executionMutation.getLedger().entries.find(item => item.workspaceId === path.workspace_id && item.projectId === path.project_id &&
            item.sprintId === path.sprint_id && item.taskId === path.task_id);
          if (settled?.operation.phase === "confirmed" && settled.operation.receipt !== null &&
              settled.operation.command.envelope.operationKind === "task.execution") {
            const receipt = settled.operation.receipt, intended = settled.operation.command.envelope.intent, values = executionForm.getValues();
            if ((intended.workflowStatus === undefined || values.workflowStatus === intended.workflowStatus) &&
                (intended.completionPercentage === undefined || Number(values.completionPercentage) === intended.completionPercentage) &&
                (receipt.workflowStatus === "backlog" || receipt.workflowStatus === "in_progress" || receipt.workflowStatus === "review" || receipt.workflowStatus === "done") &&
                typeof receipt.completionPercentage === "number") executionForm.reset({ workflowStatus: receipt.workflowStatus, completionPercentage: String(receipt.completionPercentage) });
          }
          setExecutionFeedback(settled?.operation.phase === "confirmed" ? "Task execution confirmed." : "Task execution was rejected.");
        }
      } catch { if (selectionRef.current === current) setExecutionFeedback("The execution outcome is still unavailable."); }
      finally { setExecutionRecovering(false); }
    }, [executionMutation, executionRecovering, executionForm.getValues, executionForm.reset]);

    const openTaskCreation = React.useCallback(async (origin: PopupOrigin, stillCurrent: () => boolean): Promise<void> => {
      if (origin.objectType !== "story" || origin.projectId === undefined || origin.sprintId === undefined)
        throw new Error("A delivery Story and Sprint are required.");
      await openObject(origin);
      const { current, item } = currentWritable();
      const context = UseWorkspaceUiStore.getState().acceptedContext;
      if (!stillCurrent() || context?.projectId !== origin.projectId || context.sprint?.id !== origin.sprintId ||
          current.origin.objectId !== origin.objectId || item.objectType !== "story" || item.revision !== origin.revision ||
          (origin.productId !== undefined && item.productId !== origin.productId) ||
          !controlAllowed(item, "delivery_task_create", null) ||
          createTaskFields.some(field => !controlAllowed(item, "delivery_task_create", field)))
        throw new Error("The Story, creation controls or revision changed.");
      setCreateOpen(true);
    }, [openObject, currentWritable]);

    const openTaskAction = React.useCallback(async (origin: PopupOrigin,
      action: "product_split" | "set_blocker" | "resolve_blocker" | "handoff" | "managed_owner" | "accept_handoff" | "refuse_handoff"): Promise<void> => {
      await openObject(origin);
      const { item, current } = currentWritable();
      if (current.origin.objectId !== origin.objectId || item.objectType !== "task" || item.revision !== origin.revision)
        throw new Error("The Task action or revision changed.");
      if (action === "product_split") {
        const productId = origin.productId ?? item.productId;
        if (productId === undefined || (origin.productId === undefined && !controlAllowed(item, "product_split", null)))
          throw new Error("The Product split action is unavailable.");
        const result = await product.readObject({ actorId: origin.actorId, workspaceId: origin.workspaceId, productId,
          objectType: "task", objectId: item.id });
        if (selectionRef.current !== current || currentWritable().item.revision !== item.revision ||
            (origin.productId === undefined && !controlAllowed(currentWritable().item, "product_split", null)) || result.status !== "confirmed" ||
            result.data.revision !== item.revision || !controlAllowed(result.data, "product_split", null))
          throw new Error("The Product split action or revision changed.");
      } else if (!controlAllowed(item, action, null)) throw new Error("The Task action or revision changed.");
      if (origin.projectId === undefined || origin.sprintId === undefined || executionMutation?.isBlocked({
        workspace_id: origin.workspaceId, project_id: origin.projectId, sprint_id: origin.sprintId, task_id: origin.objectId }))
        throw new Error("Task execution is pending or awaiting confirmation.");
      const guard = collaborationMutation?.getLedger().entries.find(entry => entry.workspaceId === origin.workspaceId &&
        entry.projectId === origin.projectId && entry.sprintId === origin.sprintId && entry.taskId === origin.objectId);
      if (guard?.blockerPending || guard?.handoffPending || guard?.handoffResponsePending || guard?.managedOwnerPending)
        throw new Error("A Task action is pending or awaiting confirmation.");
      requestActionPanel(action === "product_split" ? "split" :
        action === "set_blocker" || action === "resolve_blocker" ? "blocker" : "ownership",
        action === "set_blocker" || action === "resolve_blocker" ? action : undefined);
    }, [openObject, currentWritable, collaborationMutation, executionMutation, product, requestActionPanel]);

    React.useImperativeHandle(
      ref,
      () => ({
        openObject,
        openTaskCreation,
        openTaskAction,
        openResolved,
        openDetails,
        openProductCreate,
        open(origin) {
          void openObject(origin).catch(() => {});
        },
        save,
        execution,
        requestClose,
        close,
      }),
      [close, execution, openDetails, openObject, openTaskAction, openTaskCreation, openResolved, openProductCreate, requestClose, save],
    );

    const identityCurrent =
      selection !== null && matchesIdentity(acceptedContext, selection.origin);
    const item =
      identityCurrent && currentObjectFailure !== "denied"
        ? objectQuery.data
        : undefined;
    const messages =
      identityCurrent && currentDiscussionFailure !== "denied"
        ? discussionQuery.data
        : undefined;
    const actionProductId = selection?.origin.productId ?? item?.productId;
    const productActionKey = ["popup-product-actions", selection?.origin.actorId, selection?.origin.sessionId,
      selection?.origin.workspaceId, actionProductId, selection?.origin.objectType, selection?.origin.objectId, item?.revision] as const;
    const productActionRead = useQuery({
      queryKey: productActionKey,
      enabled: identityCurrent && selection !== null && item !== undefined && selection.origin.productId === undefined &&
        actionProductId !== undefined && ["product_split", "product_delete", "product_handoff"].some(action => controlAllowed(item, action, null)),
      retry: false,
      queryFn: async () => {
        if (selection === null || item === undefined || actionProductId === undefined) throw new Error("Product action scope is unavailable.");
        const origin = selection.origin;
        const result = await product.readObject({ actorId: origin.actorId, workspaceId: origin.workspaceId, productId: actionProductId,
          objectType: item.objectType, objectId: item.id });
        if (selectionRef.current !== selection || !matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin) || result.status !== "confirmed" ||
            result.data.id !== item.id || result.data.revision !== item.revision) throw new Error("Product action evidence is unavailable or stale.");
        return result.data;
      },
    });
    const deliveryProductAction = (action: string) => selection?.origin.productId !== undefined ||
      (item !== undefined && controlAllowed(item, action, null));
    const productActionItem = selection?.origin.productId !== undefined ? item :
      !["product_split", "product_delete", "product_handoff"].some(deliveryProductAction) ||
      productActionRead.isFetching || productActionRead.isError || queryClient.getQueryState(productActionKey)?.isInvalidated ? undefined : productActionRead.data;

    const splitParentKey = ["popup-split-parent", selection?.origin.actorId, selection?.origin.sessionId,
      selection?.origin.workspaceId, actionProductId, productActionItem?.objectType, productActionItem?.parentId] as const;
    const splitParent = useQuery({
      queryKey: splitParentKey,
      enabled: actionPanel === "split" && deliveryProductAction("product_split") && selection !== null && actionProductId !== undefined &&
        productActionItem?.parentId !== undefined && (productActionItem.objectType === "story" || productActionItem.objectType === "task"),
      retry: false,
      queryFn: async () => {
        if (selection === null || actionProductId === undefined || productActionItem?.parentId === undefined ||
            (productActionItem.objectType !== "story" && productActionItem.objectType !== "task")) throw new Error("The split parent is unavailable.");
        const result = await product.readObject({ actorId: selection.origin.actorId, workspaceId: selection.origin.workspaceId,
          productId: actionProductId, objectType: productActionItem.objectType === "story" ? "epic" : "story", objectId: productActionItem.parentId });
        if (selectionRef.current !== selection || result.status !== "confirmed") throw new Error("The split parent is unavailable.");
        return result.data;
      },
    });
    const splitParentCurrent = deliveryProductAction("product_split") && splitParent.isSuccess && !splitParent.isFetching &&
      !queryClient.getQueryState(splitParentKey)?.isInvalidated ? splitParent.data : undefined;

    const productStructure = React.useCallback(async (operation: "split" | "delete"): Promise<void> => {
      if (writePendingRef.current || writeUncertainRef.current) throw new Error("A change is pending or awaiting confirmation.");
      const { current, item } = currentWritable(), origin = current.origin;
      const productId = origin.productId ?? item.productId;
      const productItem = origin.productId !== undefined ? item : productActionRead.data;
      const action = operation === "split" ? "product_split" : "product_delete";
      if (productId === undefined || productItem === undefined || productItem.id !== item.id || productItem.revision !== item.revision ||
          (origin.productId === undefined && !controlAllowed(item, action, null)) ||
          (origin.productId === undefined && (productActionRead.isFetching || productActionRead.isError || queryClient.getQueryState(productActionKey)?.isInvalidated)) ||
          !controlAllowed(productItem, action, null)) throw new Error("This Product action is unavailable.");
      if (commentPending.current || hasCommentDraft() || editForm.formState.isDirty || createForm.formState.isDirty ||
          estimateForm.formState.isDirty || executionForm.formState.isDirty ||
          executionLedger?.entries.some(entry => entry.workspaceId === origin.workspaceId && entry.taskId === item.id &&
            (entry.operation.phase === "pending" || entry.operation.phase === "uncertain")) ||
          collaborationMutation?.getLedger().entries.some(entry => entry.workspaceId === origin.workspaceId && entry.taskId === item.id &&
            (entry.blockerPending || entry.handoffPending || entry.handoffResponsePending || entry.managedOwnerPending)))
        throw new Error("Finish or resolve the other work-item draft or operation first.");
      const parentId = item.objectType === "initiative" ? productId : productItem.parentId;
      if (parentId === undefined) throw new Error("The saved parent is unavailable.");
      if (operation === "split" && (item.objectType !== "story" && item.objectType !== "task" ||
          splitTitles.length < 2 || splitTitles.length > 50 || splitTitles.some(title => !title.trim())))
        throw new Error("Enter between two and 50 replacement names.");
      const submitted = [...splitTitles];
      const submittedDescriptions = [...splitDescriptions];
      if (operation === "split" && (splitParentCurrent === undefined || splitParentCurrent.id !== parentId ||
          !controlAllowed(splitParentCurrent, "product_content_create", null) ||
          !controlAllowed(splitParentCurrent, "product_content_create", "title") ||
          (item.objectType === "task" && submittedDescriptions.some(description => description !== splitDescriptionBase.current) &&
            !controlAllowed(splitParentCurrent, "product_content_create", "description"))))
        throw new Error("Replacement creation permission is unavailable.");
      writePendingRef.current = true; setWritePending(true); setActionFeedback(null);
      try {
        const common = { actorId: origin.actorId, workspaceId: origin.workspaceId, productId,
          objectId: item.id, parentId, expectedRevision: item.revision };
        const result = operation === "split" && (item.objectType === "story" || item.objectType === "task")
          ? await product.split({ ...common, objectType: item.objectType, results: submitted.map((title, index) => {
              const fields: Record<string, BrowserJsonValue> = {};
              if (item.objectType === "task" && item.description !== undefined && submittedDescriptions[index] !== splitDescriptionBase.current)
                fields.description = submittedDescriptions[index] ?? "";
              return { title, fields };
            }) })
          : await product.delete({ ...common, objectType: item.objectType });
        if (result.status !== "confirmed") {
          if (result.status === "uncertain" || result.error === 409) {
            writeUncertainRef.current = true; setWriteUncertain(true);
            setProductRecovery(result.status === "uncertain" ? "uncertain" : "conflict");
          }
          setActionFeedback(result.status === "uncertain" ? "Outcome uncertain; the draft is retained." : "The action was not confirmed."); return;
        }
        if (!matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin)) return;
        for (const key of objectSaveQueryKeys(queryClient, { actorId: origin.actorId, sessionId: origin.sessionId,
          workspaceId: origin.workspaceId, productId, objectType: item.objectType, objectId: item.id, parentId,
          ...(origin.projectId === undefined ? {} : { projectId: origin.projectId }),
          ...(origin.sprintId === undefined ? {} : { sprintId: origin.sprintId }) }, []))
          void queryClient.invalidateQueries({ queryKey: key, exact: true });
        if (selectionRef.current !== current) return;
        if (operation === "split" && (splitTitlesRef.current.length !== submitted.length ||
            splitTitlesRef.current.some((title, index) => title !== submitted[index]) ||
            splitDescriptionsRef.current.some((description, index) => description !== submittedDescriptions[index]))) {
          setActionFeedback("Split confirmed; newer draft values were retained. The source has been replaced.");
        } else {
          setActionPanel(null); setSplitTitles(["", ""]); setActionFeedback(operation === "split" ? "Split confirmed." : "Deletion confirmed.");
          finishClose();
        }
      } catch (error) {
        if (selectionRef.current === current) setActionFeedback(error instanceof Error ? error.message : "The action failed.");
        throw error;
      } finally { writePendingRef.current = false; setWritePending(false); }
    }, [currentWritable, product, queryClient, productActionRead.data, productActionRead.isFetching, productActionRead.isError, productActionKey, splitTitles, splitDescriptions, splitParentCurrent, editForm.formState.isDirty, createForm.formState.isDirty,
      estimateForm.formState.isDirty, executionForm.formState.isDirty, executionLedger, collaborationMutation, hasCommentDraft, finishClose]);

    const recipientKey = ["popup-task-recipients", selection?.origin.actorId, selection?.origin.sessionId,
      selection?.origin.workspaceId, selection?.origin.projectId, selection?.origin.sprintId, selection?.origin.objectId, item?.revision] as const;
    const recipientChoices = useQuery({
      queryKey: recipientKey,
      enabled: actionPanel === "ownership" && identityCurrent && item?.objectType === "task" &&
        selection?.origin.projectId !== undefined && selection.origin.sprintId !== undefined &&
        (controlAllowed(item, "handoff", null) || controlAllowed(item, "managed_owner", null)),
      retry: false,
      queryFn: async () => {
        if (selection === null || item?.objectType !== "task" || selection.origin.projectId === undefined || selection.origin.sprintId === undefined)
          throw new Error("The Task recipient scope is unavailable.");
        const origin = selection.origin;
        const result = await collaboration.readEligibleRecipients({ actorId: origin.actorId, sessionId: origin.sessionId,
          workspaceId: origin.workspaceId, projectId: origin.projectId!, sprintId: origin.sprintId!, taskId: item.id, taskRevision: item.revision });
        if (selectionRef.current !== selection || !matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, origin))
          throw new Error("The Task recipient selection changed.");
        return result;
      },
    });
    const executionStatus = selection !== null && item?.objectType === "task" &&
      selection.origin.projectId !== undefined && selection.origin.sprintId !== undefined
      ? taskExecutionGuardStatus(executionLedger, {
          workspace_id: selection.origin.workspaceId,
          project_id: selection.origin.projectId,
          sprint_id: selection.origin.sprintId,
          task_id: selection.origin.objectId,
        }) : null;
    const collaborationStatuses = selection !== null && item?.objectType === "task" &&
      selection.origin.projectId !== undefined && selection.origin.sprintId !== undefined
      ? collaborationFeedback(collaborationMutation, selection.origin.actorId, {
        workspace_id: selection.origin.workspaceId, project_id: selection.origin.projectId,
        sprint_id: selection.origin.sprintId, task_id: selection.origin.objectId,
      }) : [];

    let commentSubmission: CommentSubmission | null = null;
    if (selection !== null && item !== undefined && messages?.postingControl != null &&
        (item.objectType === "epic" || item.objectType === "task") &&
        currentDiscussionFailure === null && currentObjectFailure === null) {
      const origin = selection.origin;
      const transportContext = origin.productId !== undefined &&
          origin.projectId === undefined && origin.sprintId === undefined
        ? { productId: origin.productId }
        : origin.productId === undefined && origin.projectId !== undefined &&
            origin.sprintId !== undefined && item.objectType === "task"
          ? { projectId: origin.projectId, sprintId: origin.sprintId }
          : null;
      if (transportContext !== null) {
        commentSubmission = {
          selection,
          scope: { actorId: origin.actorId, workspaceId: origin.workspaceId,
            ownerType: item.objectType, ownerId: item.id },
          context: transportContext.productId !== undefined
            ? { sessionId: origin.sessionId, productId: transportContext.productId,
                currentResourceRevision: item.revision, currentWorkflowRevision: null,
                currentTaskWorkflowStatus: item.objectType === "task" ? item.workflowStatus ?? null : null }
            : { sessionId: origin.sessionId, projectId: transportContext.projectId,
                sprintId: transportContext.sprintId, currentResourceRevision: item.revision,
                currentWorkflowRevision: null, currentTaskWorkflowStatus: item.workflowStatus ?? null },
          access: messages.postingControl,
          draft: { body: commentBody, flag: commentFlag, revision: item.revision, context: transportContext },
        };
      }
    }
    const commentOriginPending = commentRequest.isPending && commentRequest.variables?.selection === selection;
    const commentCanCompose = commentSubmission !== null &&
      (commentOriginPending || commentMutation.canCompose(
        instance, commentSubmission.scope, commentSubmission.context, commentSubmission.access,
        { ...commentSubmission.draft, flag: null },
      ));
    const commentCanSend = commentSubmission !== null && !commentOriginPending &&
      commentMutation.canSubmit(instance, commentSubmission.scope, commentSubmission.context,
        commentSubmission.access, commentSubmission.draft);
    const submitComment = commentForm.handleSubmit((values) => {
      if (commentSubmission === null || selectionRef.current !== commentSubmission.selection ||
          commentPending.current) return;
      const submission: CommentSubmission = {
        ...commentSubmission, draft: { ...commentSubmission.draft, ...values },
      };
      if (!commentMutation.canSubmit(instance, submission.scope, submission.context,
          submission.access, submission.draft)) return;
      commentPending.current = true;
      setCommentFeedback(null);
      commentRequest.mutate(submission);
    });

    return (
      <>
      <Dialog
        open={selection !== null}
        onClose={(event) => close(event)}
        fullWidth
        maxWidth="md"
        aria-labelledby="shared-object-popup-title"
      >
        <DialogTitle id="shared-object-popup-title">
          {item?.title !== undefined
            ? item.title
            : selection !== null
              ? selection.origin.objectType
              : "Work item"}
        </DialogTitle>
        <DialogContent dividers>
          {identityCurrent && (
            <Stack spacing={2}>
              {objectQuery.isFetching && (
                <Box display="flex" alignItems="center" gap={1}>
                  <CircularProgress size={18} />
                  <Typography>Loading object</Typography>
                </Box>
              )}
              {currentObjectFailure !== null && (
                <Alert
                  severity={currentObjectFailure === "denied" ? "error" : "warning"}
                  action={
                    <Button
                      color="inherit"
                      size="small"
                      onClick={() => void retryObject()}
                    >
                      Retry
                    </Button>
                  }
                >
                  {failureText(currentObjectFailure, "object inspection")}
                  {item !== undefined && " Previously loaded data may be stale."}
                </Alert>
              )}
              {productRecovery !== null && <Alert severity="warning" action={<Button color="inherit" disabled={writePending}
                onClick={() => void refreshProductAfterWrite()}>Refresh Product</Button>}>
                {productRecovery === "uncertain" ? "The Product action is unconfirmed. Refresh the current view before continuing." :
                  "The Product changed. Refresh the current view before continuing."}
              </Alert>}
              {item !== undefined && (
                <>
                  <ObjectFields item={item} />
                  <Stack direction="row" spacing={1}>
                    <Button disabled={selection === null || currentObjectFailure !== null || objectQuery.isFetching ||
                      detailDecision(item, selection.origin, "activity") !== "allowed"}
                      onClick={() => { if (selection !== null) void readDetail(selection, "activity"); }}>Activity</Button>
                    <Button disabled={selection === null || currentObjectFailure !== null || objectQuery.isFetching ||
                      detailDecision(item, selection.origin, "attachments") !== "allowed"}
                      onClick={() => { if (selection !== null) void readDetail(selection, "attachments"); }}>Attachments</Button>
                  </Stack>
                  {detail !== null && detail.selection === selection && (
                    <Box component="section" aria-label={detail.panel === "activity" ? "Activity" : "Attachments"}>
                      <Typography variant="subtitle2">{detail.panel === "activity" ? "Activity" : "Attachments"}</Typography>
                      {detail.status === "loading" && <Typography>Loading {detail.panel}…</Typography>}
                      {detail.status !== "loading" && detail.status !== "allowed" && (
                        <Alert severity={detail.status === "denied" ? "error" : "warning"}>
                          {failureText(detail.status === "denied" ? "denied" : detail.status === "unavailable" ? "unavailable" : "failed", detail.panel)}
                          {detail.entries.length > 0 && " Previously loaded data may be stale."}
                        </Alert>
                      )}
                      {detail.status === "allowed" && detail.entries.length === 0 && <Typography>No {detail.panel}.</Typography>}
                      {detail.entries.length > 0 && <List dense>{detail.entries.map((entry) => (
                        <ListItem key={entry.id}><ListItemText primary={entry.text} /></ListItem>
                      ))}</List>}
                      {detail.panel === "attachments" && <Typography variant="body2">Uploads are unavailable.</Typography>}
                    </Box>
                  )}
                  {executionStatus !== null && (
                    <Alert severity="info">
                      {executionStatus === "pending" ? "Execution pending" : "Execution outcome uncertain"}
                    </Alert>
                  )}
                  {executionFeedback !== null && <Alert severity="info" action={<Button color="inherit" onClick={() => void retryObject()}>Refresh Task</Button>}>{executionFeedback}</Alert>}
                  {executionStatus === "uncertain" && <Button disabled={executionRecovering} onClick={() => void recoverExecution()}>
                    {executionRecovering ? "Checking…" : "Check execution outcome"}</Button>}
                  {selection !== null && item.objectType === "task" && selection.origin.projectId !== undefined &&
                    selection.origin.sprintId !== undefined && item.workflowStatus !== undefined && item.completionPercentage !== undefined && (() => {
                      const base = item.controls.find(control => control.actorId === item.actorId && control.workspaceId === item.workspaceId &&
                        control.resourceId === item.id && control.resourceRevision === item.revision && control.action === "task_execution" &&
                        control.field === null && control.relationship === null && control.decision === "allowed" &&
                        control.workflowRevision !== null && Number.isSafeInteger(control.workflowRevision));
                      if (base === undefined) return null;
                      const fieldAllowed = (field: string) => item.controls.some(control => control.actorId === item.actorId &&
                        control.workspaceId === item.workspaceId && control.resourceId === item.id && control.resourceRevision === item.revision &&
                        control.workflowRevision === base.workflowRevision && control.action === "task_execution" && control.field === field &&
                        control.relationship === null && control.decision === "allowed");
                      const available = currentObjectFailure === null && !objectQuery.isFetching && executionStatus === null &&
                        !executionPreparing && !writePending && !writeUncertain;
                      const statuses = [item.workflowStatus, ...base.permittedWorkflowDestinations].filter((value, index, all) => all.indexOf(value) === index);
                      return <Box component="form" aria-label="Task execution" onSubmit={event => {
                        void executionForm.handleSubmit(values => {
                          const percentage = values.completionPercentage.trim() === "" ? NaN : Number(values.completionPercentage);
                          return execution({ workflowStatus: values.workflowStatus, completionPercentage: percentage })
                            .catch(error => { if (!(error instanceof TaskExecutionCommandError)) setExecutionFeedback(error instanceof Error ? error.message : "Task execution failed."); });
                        })(event);
                      }}><Stack spacing={1}>
                        <Typography variant="subtitle2">Execution</Typography>
                        <Controller control={executionForm.control} name="workflowStatus" render={({ field }) =>
                          <TextField select {...field} label="Workflow" value={field.value} disabled={!available || !fieldAllowed("workflowStatus")}>
                            {statuses.map(status => <MenuItem key={status} value={status}>{status.replace("_", " ")}</MenuItem>)}
                          </TextField>} />
                        <Controller control={executionForm.control} name="completionPercentage" render={({ field }) =>
                          <TextField {...field} label="Completion (%)" type="number" value={field.value ?? ""}
                            disabled={!available || !fieldAllowed("completionPercentage")} />} />
                        <Button type="submit" disabled={!available || !executionForm.formState.isDirty}>Update execution</Button>
                      </Stack></Box>;
                    })()}
                  {collaborationStatuses.map((status) => <Alert key={status} severity="info">{status}</Alert>)}
                  {commentFeedback !== null && <Alert severity={commentFeedback.severity}>{commentFeedback.text}</Alert>}
                  {item.objectType === "story" &&
                    proposalGuardStatus(proposalLedger, item.workspaceId, item.id) !== null && (
                      <Alert severity="info">
                        {proposalGuardStatus(proposalLedger, item.workspaceId, item.id) === "pending"
                          ? "Proposal pending" : "Proposal outcome uncertain"}
                      </Alert>
                    )}
                  {editFeedback !== null && <Alert severity={writeUncertain || creationConflict ? "warning" : "info"}
                    action={creationConflict ? <Button color="inherit" disabled={objectQuery.isFetching} onClick={() => {
                      const current = selectionRef.current;
                      void retryObject().then((refreshed) => {
                        if (refreshed && selectionRef.current === current) {
                          setCreationConflict(false);
                          setEditFeedback("Story refreshed. Review your Task draft before retrying.");
                        }
                      });
                    }}>Refresh Story</Button> : undefined}>{editFeedback}</Alert>}
                  {writePending && <Typography role="status">Saving changes…</Typography>}
                  {(() => {
                    if (selection === null) return null;
                    const origin = selection.origin;
                    const deliveryTask = item.objectType === "task" && origin.projectId !== undefined && origin.sprintId !== undefined;
                    const action = deliveryTask ? "delivery_task_content" : origin.productId !== undefined ? "product_content_update" : null;
                    const editable = action !== null && controlAllowed(item, action, null) && currentObjectFailure === null && !objectQuery.isFetching && !writeUncertain;
                    const available = editable && !writePending;
                    const fields = contentFields[item.objectType].filter(field => item[field as keyof CanonicalWorkItemBrowserProjection] !== undefined &&
                      (!deliveryTask || ["title", "description", "completionCriteria"].includes(field)));
                    return action !== null && fields.length > 0 ? <Box component="form" aria-label="Edit work item"
                      onSubmit={event => { void editForm.handleSubmit(values => save(values).catch(error => setEditFeedback(writeUncertainRef.current ? "Save outcome is uncertain; your draft is retained." : error instanceof Error ? error.message : "Changes could not be saved.")))(event); }}>
                      <Stack spacing={1}>
                        <Typography variant="subtitle2">Edit details</Typography>
                        {fields.map(field => field === "personaId"
                          ? <Controller key={field} control={editForm.control} name={field} render={({ field: input }) => {
                              const value = input.value ?? "";
                              const choices = personaChoicesCurrent ? personaChoices.data?.personas ?? [] : [];
                              return <React.Fragment><TextField select label="Persona" fullWidth {...input} value={value}
                                disabled={!editable || !controlAllowed(item, action, field) || !personaChoicesCurrent}
                                helperText={!personaChoicesAllowed || personaChoices.isError ? "Persona choices are unavailable." :
                                  personaChoices.isFetching ? "Loading Persona choices…" :
                                  personaChoicesCurrent && choices.length === 0 ? "No Personas available." : undefined}>
                                <MenuItem value="">None</MenuItem>
                                {value !== "" && !choices.some(persona => persona.id === value) &&
                                  <MenuItem value={value} disabled>Current Persona unavailable</MenuItem>}
                                {choices.map(persona => <MenuItem key={persona.id} value={persona.id}>{persona.name ?? persona.id}</MenuItem>)}
                              </TextField>{personaChoices.isError && <Button type="button" disabled={personaChoices.isFetching}
                                onClick={() => void personaChoices.refetch()}>Retry Persona choices</Button>}</React.Fragment>;
                            }} />
                          : field === "productComplete"
                          ? <Controller key={field} control={editForm.control} name={field} render={({ field: input }) =>
                              <TextField select label={contentLabels[field] ?? field} fullWidth {...input} value={input.value ?? "false"}
                                disabled={!editable || !controlAllowed(item, action, field)}>
                                <MenuItem value="false">No</MenuItem><MenuItem value="true">Yes</MenuItem>
                              </TextField>} />
                          : <Controller key={field} control={editForm.control} name={field} render={({ field: input }) =>
                              <TextField label={contentLabels[field] ?? field} fullWidth {...input} value={input.value ?? ""}
                                type={field === "provisionalStoryPoints" ? "number" : "text"}
                                disabled={!editable || !controlAllowed(item, action, field)} />} />)}
                        <Button type="submit" disabled={!available || !editForm.formState.isDirty}>Save details</Button>
                      </Stack>
                    </Box> : null;
                  })()}
                  {selection !== null && item.objectType === "story" && (() => {
                    const origin = selection.origin;
                    const action = origin.projectId !== undefined && origin.sprintId !== undefined ? "delivery_task_create" :
                      origin.productId !== undefined ? "product_content_create" : null;
                    const allowed = action !== null && controlAllowed(item, action, null) &&
                      createTaskFields.every(field => controlAllowed(item, action, field)) &&
                      currentObjectFailure === null && !objectQuery.isFetching && !writePending && !writeUncertain;
                    if (action === null || (!createOpen && !controlAllowed(item, action, null))) return null;
                    return <Box component="section" aria-label="Create Task">
                      {!createOpen ? <Button disabled={!allowed || creationConflict} onClick={() => setCreateOpen(true)}>Create Task</Button> :
                        <Box component="form" onSubmit={event => { void createForm.handleSubmit(values => createTask(values).catch(error => setEditFeedback(error instanceof Error ? error.message : "Task could not be created.")))(event); }}>
                          <Stack spacing={1}>
                            <Typography variant="subtitle2">New Task</Typography>
                            {createTaskFields.map(field => <Controller key={field} control={createForm.control} name={field}
                              rules={field === "workKey" || field === "title" ? { required: true, validate: value => value.trim().length > 0 } : {}}
                              render={({ field: input, fieldState }) => <TextField label={contentLabels[field] ?? field} fullWidth {...input}
                                value={input.value ?? ""} error={fieldState.invalid} helperText={fieldState.invalid ? "Required" : undefined}
                                disabled={!allowed || !controlAllowed(item, action, field)} />} />)}
                            <Stack direction="row" spacing={1}>
                              <Button type="submit" disabled={!allowed || creationConflict}>Create</Button>
                              <Button disabled={writePending || writeUncertain} onClick={() => { createForm.reset(); setCreateOpen(false); if (!creationConflict) setEditFeedback(null); }}>Cancel</Button>
                            </Stack>
                          </Stack>
                        </Box>}
                    </Box>;
                  })()}
                  {selection !== null && item.objectType === "task" && selection.origin.projectId !== undefined &&
                    selection.origin.sprintId !== undefined && controlAllowed(item, "task_estimate", null) && (
                    <Box component="form" aria-label="Task estimate" onSubmit={event => { void estimateForm.handleSubmit(values => saveTaskEstimate(values).catch(error => setEditFeedback(writeUncertainRef.current ? "Estimate outcome is uncertain; your draft is retained." : error instanceof Error ? error.message : "Estimate could not be saved.")))(event); }}>
                      <Stack direction="row" spacing={1} alignItems="center">
                        <Controller control={estimateForm.control} name="points" render={({ field }) =>
                          <TextField label="Task points" type="number" {...field} value={field.value ?? ""}
                            disabled={!controlAllowed(item, "task_estimate", "taskPoints") || currentObjectFailure !== null || objectQuery.isFetching || writePending || writeUncertain} />} />
                        <Button type="submit" disabled={(!estimateForm.formState.isDirty && item.taskPoints !== undefined) || !controlAllowed(item, "task_estimate", "taskPoints") ||
                          currentObjectFailure !== null || objectQuery.isFetching || writePending || writeUncertain}>Save estimate</Button>
                      </Stack>
                    </Box>
                  )}
                  {actionFeedback !== null && <Alert severity={writeUncertain ? "warning" : "info"}>{actionFeedback}</Alert>}
                  {selection !== null && selection.origin.productId === undefined && actionProductId !== undefined && productActionRead.isError &&
                    ["product_split", "product_delete", "product_handoff"].some(deliveryProductAction) &&
                    <Alert severity="warning" action={<Button color="inherit" onClick={() => void productActionRead.refetch()}>Retry</Button>}>Product actions are unavailable.</Alert>}
                  {selection !== null && productActionItem !== undefined && (
                    <Stack direction="row" spacing={1}>
                      {(productActionItem.objectType === "epic" || productActionItem.objectType === "story" || productActionItem.objectType === "task") &&
                        deliveryProductAction("product_handoff") && controlAllowed(productActionItem, "product_handoff", null) && <Button
                          disabled={actionProductId === undefined || writePending || writeUncertain || objectQuery.isFetching ||
                            currentObjectFailure !== null || (productActionItem.objectType !== "task" && productActionItem.horizon !== "now")}
                          onClick={() => {
                            if (actionProductId === undefined || selection === null ||
                                (productActionItem.objectType !== "epic" && productActionItem.objectType !== "story" && productActionItem.objectType !== "task")) return;
                            setProposalHandoff({ selection, productId: actionProductId, item: { ...productActionItem, objectType: productActionItem.objectType } });
                          }}>Send to Outline</Button>}
                      {(item.objectType === "story" || item.objectType === "task") && deliveryProductAction("product_split") && controlAllowed(productActionItem, "product_split", null) &&
                        <Button disabled={writePending || writeUncertain || objectQuery.isFetching || currentObjectFailure !== null}
                          onClick={() => requestActionPanel("split")}>Split</Button>}
                      {deliveryProductAction("product_delete") && controlAllowed(productActionItem, "product_delete", null) && <Button disabled={writePending || writeUncertain || objectQuery.isFetching || currentObjectFailure !== null}
                        onClick={() => requestActionPanel("delete")}>Delete</Button>}
                    </Stack>
                  )}
                  {actionPanel !== null && <Button disabled={writePending || writeUncertain} onClick={() => requestActionPanel(null)}>Close action</Button>}
                  {actionPanel === "split" && <Box component="section" aria-label="Split work item"><Stack spacing={1}>
                    <Typography>Splitting replaces this item.{item.objectType === "story" ? " Story Tasks move to the first replacement." : ""}</Typography>
                    {splitParent.isFetching && <Typography>Checking replacement permissions…</Typography>}
                    {deliveryProductAction("product_split") && splitParent.isError && <Alert severity="warning" action={<Button onClick={() => void splitParent.refetch()}>Retry</Button>}>Replacement permissions are unavailable.</Alert>}
                    {splitTitles.map((title, index) => <React.Fragment key={index}><TextField label={`Replacement ${index + 1}`} value={title}
                      disabled={writePending || writeUncertain} onChange={event => setSplitTitles(values => values.map((value, i) => i === index ? event.target.value : value))} />
                      {item.objectType === "task" && item.description !== undefined && <TextField label={`Replacement ${index + 1} description`}
                        value={splitDescriptions[index] ?? ""} disabled={writePending || writeUncertain || splitParentCurrent === undefined ||
                          !controlAllowed(splitParentCurrent, "product_content_create", "description")}
                        onChange={event => setSplitDescriptions(values => values.map((value, i) => i === index ? event.target.value : value))} />}</React.Fragment>)}
                    <Stack direction="row" spacing={1}>
                      <Button disabled={writePending || writeUncertain || splitTitles.length >= 50} onClick={() => { setSplitTitles(values => [...values, ""]); setSplitDescriptions(values => [...values, splitDescriptionBase.current]); }}>Add result</Button>
                      <Button disabled={writePending || writeUncertain || splitTitles.length <= 2} onClick={() => { setSplitTitles(values => values.slice(0, -1)); setSplitDescriptions(values => values.slice(0, -1)); }}>Remove last</Button>
                      <Button disabled={writePending || writeUncertain || splitTitles.some(title => !title.trim()) || splitParentCurrent === undefined ||
                        !controlAllowed(splitParentCurrent, "product_content_create", null) || !controlAllowed(splitParentCurrent, "product_content_create", "title")}
                        onClick={() => void productStructure("split").catch(error => setActionFeedback(error instanceof Error ? error.message : "The split failed."))}>Confirm split</Button>
                    </Stack>
                  </Stack></Box>}
                  {actionPanel === "delete" && <Alert severity="warning" action={<Button color="inherit" disabled={writePending || writeUncertain || !deliveryProductAction("product_delete")}
                    onClick={() => void productStructure("delete").catch(error => setActionFeedback(error instanceof Error ? error.message : "The deletion failed."))}>Confirm delete</Button>}>
                    Delete {item.title ?? item.id} and its eligible branch permanently?
                  </Alert>}
                  {selection !== null && item.objectType === "task" && selection.origin.projectId !== undefined && selection.origin.sprintId !== undefined && (() => {
                    const path = { workspace_id: selection.origin.workspaceId, project_id: selection.origin.projectId,
                      sprint_id: selection.origin.sprintId, task_id: item.id };
                    const guard = collaborationMutation?.getLedger().entries.find(entry => entry.workspaceId === path.workspace_id &&
                      entry.projectId === path.project_id && entry.sprintId === path.sprint_id && entry.taskId === path.task_id);
                    const blockerUncertain = blockerSubmitted && collaborationMutation?.getFeedback(selection.origin.actorId, path, "blocker")?.phase === "uncertain";
                    const dismissBlocker = () => {
                      if (guard?.blockerPending) return;
                      setActionPanel(null); setBlockerIntent(null); setBlockerSubmitted(false);
                      if (!blockerUncertain) setBlockerReason("");
                      setActionFeedback(null);
                    };
                    const available = currentObjectFailure === null && !objectQuery.isFetching && collaborationMutation !== null;
                    const canBlock = item.blocked === true ? controlAllowed(item, "resolve_blocker", null) :
                      item.blocked === false && controlAllowed(item, "set_blocker", null);
                    const canOwn = ["handoff", "managed_owner", "accept_handoff", "refuse_handoff"].some(action => controlAllowed(item, action, null));
                    const choices = recipientChoices.data;
                    const choiceReady = choices !== undefined && !recipientChoices.isFetching && !recipientChoices.isError &&
                      !queryClient.getQueryState(recipientKey)?.isInvalidated && choices.taskRevision === item.revision;
                    const perform = (operation: "set_blocker" | "resolve_blocker" | "handoff" | "managed_owner" | "accept_handoff" | "refuse_handoff") =>
                      void taskCollaboration(operation, choiceReady ? choices : undefined).catch(error => setActionFeedback(error instanceof Error ? error.message : "Task action failed."));
                    return <Box component="section" aria-label="Task collaboration"><Stack spacing={1}>
                      <Stack direction="row" spacing={1}>
                        {canBlock && <Button disabled={!available || guard?.blockerPending} onClick={() => requestActionPanel("blocker")}>{item.blocked ? "Resolve blocker" : "Set blocker"}</Button>}
                        {canOwn && <Button disabled={!available} onClick={() => requestActionPanel("ownership")}>Ownership</Button>}
                      </Stack>
                      {actionPanel === "blocker" && blockerIntent !== null && <Dialog open
                        aria-labelledby="blocker-confirmation-title"
                        onClose={dismissBlocker}>
                        <DialogTitle id="blocker-confirmation-title">{blockerIntent.operation === "set_blocker" ? "Set blocker?" : "Resolve blocker?"}</DialogTitle>
                        <DialogContent><Stack spacing={2} sx={{ pt: 1 }}>
                          <Typography>{blockerIntent.operation === "set_blocker" ? "Mark this Task as blocked?" : "Clear this Task’s blocker?"}</Typography>
                          {blockerIntent.operation === "set_blocker" && <TextField label="Blocker reason" required helperText="A reason is required." value={blockerReason} onChange={event => setBlockerReason(event.target.value)} disabled={!available || guard?.blockerPending} />}
                          {collaborationStatuses.map(status => <Alert key={status} severity="info">{status}</Alert>)}
                          {actionFeedback !== null && <Alert severity="warning">{actionFeedback}</Alert>}
                        </Stack></DialogContent>
                        <DialogActions><Button disabled={guard?.blockerPending} onClick={dismissBlocker}>{blockerUncertain ? "Close" : "No"}</Button>
                          <Button disabled={!available || guard?.blockerPending || !canBlock || blockerIntent.sequence !== selection.sequence || blockerIntent.revision !== item.revision ||
                            blockerIntent.operation !== (item.blocked ? "resolve_blocker" : "set_blocker") ||
                            (blockerIntent.operation === "set_blocker" && !isNonblankBlockerReason(blockerReason))}
                            onClick={() => { setBlockerSubmitted(true); perform(blockerIntent.operation); }}>Yes</Button></DialogActions>
                      </Dialog>}
                      {actionPanel === "ownership" && <Stack spacing={1}>
                        {recipientChoices.isFetching && <Typography>Loading eligible recipients…</Typography>}
                        {recipientChoices.isError && <Alert severity="warning" action={<Button color="inherit" onClick={() => void recipientChoices.refetch()}>Retry</Button>}>{failureText(classifyFailure(recipientChoices.error), "Recipient choices")}</Alert>}
                        {choiceReady && choices.recipients.length === 0 && <Typography>No eligible recipients.</Typography>}
                        {(controlAllowed(item, "handoff", null) || controlAllowed(item, "managed_owner", null)) && <TextField select label="Recipient" value={recipientId}
                          onChange={event => setRecipientId(event.target.value)} disabled={!choiceReady || !available}>
                          <MenuItem value="">Select a recipient</MenuItem>
                          {choices?.recipients.map(recipient => <MenuItem key={recipient.accountId} value={recipient.accountId}>{recipient.label ?? recipient.accountId}</MenuItem>)}
                        </TextField>}
                        {controlAllowed(item, "handoff", null) && <><TextField label="Handoff reason" value={handoffReason} onChange={event => setHandoffReason(event.target.value)} disabled={!available || guard?.handoffPending} />
                          <Button disabled={!available || !choiceReady || !recipientId || !handoffReason.trim() || guard?.handoffPending} onClick={() => {
                            const recipient = choices?.recipients.find(value => value.accountId === recipientId);
                            if (recipient !== undefined) setHandoffIntent({ sequence: selection.sequence, revision: item.revision,
                              recipientId, recipientLabel: recipient.label ?? recipient.accountId, reason: handoffReason });
                          }}>Hand off</Button></>}
                        {controlAllowed(item, "managed_owner", null) && <Button disabled={!available || !choiceReady || !recipientId || guard?.managedOwnerPending} onClick={() => perform("managed_owner")}>Assign owner</Button>}
                        {controlAllowed(item, "accept_handoff", null) && <Button disabled={!available || guard?.handoffResponsePending} onClick={() => perform("accept_handoff")}>Accept Task</Button>}
                        {controlAllowed(item, "refuse_handoff", null) && <Button disabled={!available || guard?.handoffResponsePending} onClick={() => perform("refuse_handoff")}>Refuse Task</Button>}
                      </Stack>}
                      {handoffIntent !== null && <Dialog open aria-labelledby="task-handoff-confirmation-title"
                        onClose={() => { if (!guard?.handoffPending) setHandoffIntent(null); }}>
                        <DialogTitle id="task-handoff-confirmation-title">Confirm Task handoff</DialogTitle>
                        <DialogContent><Stack spacing={1} sx={{ pt: 1 }}>
                          <Typography>Hand off this Task to {handoffIntent.recipientLabel}?</Typography>
                          <Typography>Reason: {handoffIntent.reason}</Typography>
                          {collaborationStatuses.map(status => <Alert key={status} severity="info">{status}</Alert>)}
                          {actionFeedback !== null && <Alert severity="warning">{actionFeedback}</Alert>}
                        </Stack></DialogContent>
                        <DialogActions>
                          <Button disabled={guard?.handoffPending} onClick={() => setHandoffIntent(null)}>Cancel</Button>
                          <Button disabled={!available || !choiceReady || guard?.handoffPending || handoffIntent.sequence !== selection.sequence ||
                            handoffIntent.revision !== item.revision || handoffIntent.recipientId !== recipientId || handoffIntent.reason !== handoffReason ||
                            !controlAllowed(item, "handoff", null)} onClick={() => perform("handoff")}>Confirm handoff</Button>
                        </DialogActions>
                      </Dialog>}
                    </Stack></Box>;
                  })()}
                  {(item.objectType === "epic" || item.objectType === "task") && (
                    <>
                      <Divider />
                      <Button
                        onClick={() => void discussion()}
                        disabled={discussionQuery.isFetching}
                      >
                        {discussionOpen ? "Refresh discussion" : "Open discussion"}
                      </Button>
                      {discussionOpen && (
                        <Box component="section" aria-label="Discussion">
                          {discussionQuery.isFetching && (
                            <Typography>Loading discussion</Typography>
                          )}
                          {currentDiscussionFailure !== null && (
                            <Alert severity="warning">
                              {failureText(currentDiscussionFailure, "discussion")}
                              {messages !== undefined &&
                                " Previously loaded messages may be stale."}
                            </Alert>
                          )}
                          {messages !== undefined && (
                            messages.messages.length === 0 ? (
                              <Typography>No messages.</Typography>
                            ) : (
                              <List dense>
                                {messages.messages.map((message) => (
                                  <ListItem key={message.id} alignItems="flex-start">
                                    <ListItemText
                                      primary={message.body}
                                      secondary={
                                        <>
                                          {message.authorUsername ?? message.authorId} ·{" "}
                                          {message.createdAtUtc}
                                          {message.flag !== null && <Box component="span" sx={{ color: message.flag === "blocker" ? "error.main" : undefined }}>{` · ${message.flag}`}</Box>}
                                        </>
                                      }
                                    />
                                  </ListItem>
                                ))}
                              </List>
                            )
                          )}
                          {messages !== undefined && (commentCanCompose ? (
                            <Box component="form" onSubmit={(event) => void submitComment(event)} sx={{ mt: 2 }}>
                              <Stack spacing={1}>
                                <TextField
                                  label="Comment"
                                  multiline
                                  fullWidth
                                  {...commentForm.register("body", { validate: (value) =>
                                    value.trim().length > 0 || "Enter a comment." })}
                                  error={Boolean(commentForm.formState.errors.body)}
                                  helperText={commentForm.formState.errors.body?.message}
                                />
                                {item.objectType === "task" && (
                                  <FormControlLabel
                                    control={<Checkbox checked={commentFlag === "review"}
                                      disabled={item.workflowStatus !== "review" && commentFlag !== "review"}
                                      onChange={(_event, checked) => commentForm.setValue("flag", checked ? "review" : null)} />}
                                    label="Review comment"
                                  />
                                )}
                                <Button type="submit" disabled={!commentCanSend}>
                                  {commentOriginPending ? "Sending…" : "Send"}
                                </Button>
                              </Stack>
                            </Box>
                          ) : <Alert severity="info" sx={{ mt: 2 }}>Posting is unavailable for this discussion.</Alert>)}
                        </Box>
                      )}
                    </>
                  )}
                </>
              )}
            </Stack>
          )}
        </DialogContent>
        <DialogActions>
          <Button onClick={(event) => close(event)}>Close</Button>
        </DialogActions>
      </Dialog>
      {proposalHandoff !== null && <PopupHandoff key={proposalHandoff.selection.sequence} source={proposalHandoff}
        onClose={() => setProposalHandoff(current => current === proposalHandoff ? null : current)} currentSource={() => {
          if (selectionRef.current !== proposalHandoff.selection || writePendingRef.current || writeUncertainRef.current ||
              !matchesIdentity(UseWorkspaceUiStore.getState().acceptedContext, proposalHandoff.selection.origin)) return null;
          const objectState = queryClient.getQueryState<CanonicalWorkItemBrowserProjection>(objectKey(instance, proposalHandoff.selection));
          if (objectState?.status !== "success" || objectState.fetchStatus !== "idle" || objectState.isInvalidated || objectState.data === undefined) return null;
          if (proposalHandoff.selection.origin.productId !== undefined) return objectState.data;
          if (!controlAllowed(objectState.data, "product_handoff", null)) return null;
          const actionState = queryClient.getQueryState<CanonicalWorkItemBrowserProjection>(productActionKey);
          return actionState?.status === "success" && actionState.fetchStatus === "idle" && !actionState.isInvalidated &&
            actionState.data?.revision === objectState.data.revision ? actionState.data : null;
        }} />}
      <Dialog open={productCreate !== null} onClose={() => void requestClose()} fullWidth maxWidth="sm" aria-labelledby="product-create-title">
        <DialogTitle id="product-create-title">{productCreate === null ? "Create work" : `Create ${productCreate.childType}`}</DialogTitle>
        {productCreate !== null && (() => {
          const target = productCreate;
          const fields = productCreateFields[target.childType];
          const required = target.horizon === undefined ? fields : [...fields, "horizon"];
          const allowed = required.every(field => target.controls.some(control => control.actorId === target.actorId &&
            control.workspaceId === target.workspaceId && control.resourceId === target.parentId && control.resourceRevision === target.parentRevision &&
            control.action === "product_content_create" && control.field === field && control.relationship === null && control.decision === "allowed"));
          return <Box component="form" onSubmit={event => { void productCreateForm.handleSubmit(values => submitProductCreate(values).catch(() => {}))(event); }}>
            <DialogContent dividers><Stack spacing={2}>
              <Typography>Parent: {target.parentId}{target.horizon === undefined ? "" : ` · ${target.horizon}`}</Typography>
              {productRecovery !== null && <Alert severity="warning" action={<Button color="inherit" disabled={writePending}
                onClick={() => void refreshProductAfterWrite()}>Refresh Product</Button>}>
                {productRecovery === "uncertain" ? "The Product action is unconfirmed. Refresh the current view before continuing." :
                  "The Product changed. Refresh the current view before continuing."}
              </Alert>}
              {editFeedback !== null && <Alert severity={writeUncertain ? "warning" : "info"}>{editFeedback}</Alert>}
              {!allowed && <Alert severity="warning">Required creation fields are unavailable.</Alert>}
              {fields.map(field => <Controller key={field} control={productCreateForm.control} name={field}
                rules={field === "title" || field === "workKey" ? { required: true, validate: value => value.trim().length > 0 } : {}}
                render={({ field: input, fieldState }) => <TextField label={contentLabels[field] ?? field} fullWidth {...input}
                  value={input.value ?? ""} error={fieldState.invalid} helperText={fieldState.invalid ? "Required" : undefined}
                  disabled={!allowed || writePending || writeUncertain} />} />)}
            </Stack></DialogContent>
            <DialogActions><Button disabled={writePending || writeUncertain} onClick={() => void requestClose()}>Cancel</Button>
              <Button type="submit" disabled={!allowed || writePending || writeUncertain}>Create</Button></DialogActions>
          </Box>;
        })()}
      </Dialog>
      <Dialog open={actionDiscard} onClose={() => setActionDiscard(false)} aria-labelledby="action-discard-title">
        <DialogTitle id="action-discard-title">Discard action draft?</DialogTitle>
        <DialogContent>The current action draft has not been submitted.</DialogContent>
        <DialogActions><Button onClick={() => setActionDiscard(false)}>Stay</Button>
          <Button onClick={() => { setSplitTitles(["", ""]); setBlockerReason(""); setRecipientId(""); setHandoffReason("");
            splitDescriptionBase.current = nextActionPanel.current === "split" && item?.objectType === "task" ? item.description ?? "" : "";
            setSplitDescriptions([splitDescriptionBase.current, splitDescriptionBase.current]);
            setActionPanel(nextActionPanel.current); nextActionPanel.current = null; setActionDiscard(false); setActionFeedback(null); }}>Discard</Button></DialogActions>
      </Dialog>
      <Dialog open={confirmCommentDiscard} onClose={stay} aria-labelledby="discard-comment-title">
        <DialogTitle id="discard-comment-title">Discard unsaved changes?</DialogTitle>
        <DialogContent>Your draft has not been saved.</DialogContent>
        <DialogActions>
          <Button onClick={stay}>Stay</Button>
          <Button onClick={discard}>Discard</Button>
        </DialogActions>
      </Dialog>
      </>
    );
  },
);

/*  */
