import { SharedApiClient } from "./SharedApiClient";
import { RequestTransportError } from "./ApiResponseOutcomeInterpreter";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";
import type {
  DeliverySprintChoicesTransportPage,
  DeliverySprintChoicesTransportQuery,
  DeliverySprintContextTransportResponse,
} from "./deliverySprintSchemas";
import type {
  DeliveryWorkTransportPage,
  ProposedWorkTransportResponse,
  TaskCreateTransportRequest,
  TaskCreateTransportResponse,
  TaskEstimateTransportRequest,
  TaskEstimateTransportResponse,
  TaskContentTransportRequest,
  TaskContentTransportResponse,
  WorkItemTransportProjection,
} from "./workSchemas";
import type {
  OperationOutcomeTransportResponse,
  OperationRecoveryTransportHeaders,
  StoryMembershipTransportReceipt,
} from "./operationSchemas";
import type {
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  ForYouDeliveryAttentionBrowserProjection,
  ScopedControlAccessBrowserProjection,
} from "../models/browserProjections";
import type { RecoverableCommandBrowserValue } from "../state/operationCoordination";
import type { BrowserJsonValue } from "../models/browserCategories";
import type {
  DeliveryActivityResponse,
  DeliveryAttachmentMetadataResponse,
  DeliveryInspectionSelection,
} from "./deliveryReadContracts";

type IdentityOrigin = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
}>;

type ProjectOrigin = IdentityOrigin & Readonly<{ projectId: string }>;
type SprintOrigin = ProjectOrigin & Readonly<{ sprintId: string }>;
export interface CurrentSprintResolution {
  readonly requestId: string;
  readonly actorId: string;
  readonly sessionId: string;
  readonly workspaceId: string;
  readonly projectId: string;
  readonly sprintId: string;
}
type SprintResolutionOrigin = CurrentSprintResolution;
type StoryOrigin = SprintOrigin & Readonly<{ storyId: string }>;
type TaskOrigin = SprintOrigin & Readonly<{ taskId: string }>;
type MembershipOrigin = Readonly<{
  projectId: string;
  sprintId: string;
  storyId: string;
}>;

type DeliveryWorkObjectType = "story" | "task";

export type DeliveryWorkReadRequest = Readonly<{
  collection: "board" | "outline" | "proposed";
  continuation?: string;
}>;

export type DeliveryWorkReadResult =
  | Readonly<{
      collection: "board";
      page: DeliveryWorkTransportPage;
    }>
  | Readonly<{
      collection: "outline";
      page: DeliveryWorkTransportPage;
    }>
  | Readonly<{
      collection: "proposed";
      page: ProposedWorkTransportResponse;
    }>;

type ClientResult<T> =
  | Readonly<{ kind: "success"; status: number; data: T }>
  | Readonly<{ kind: "httpFailure"; status: number; body: unknown }>
  | Readonly<{ kind: "transportFailure"; error: unknown }>;

class DeliveryHttpError extends Error {
  constructor(
    readonly status: number,
    readonly body: string,
  ) {
    super(`Delivery request failed with HTTP ${status}`);
    this.name = "DeliveryHttpError";
  }
}

function requireContract(
  condition: unknown,
  message: string,
): asserts condition {
  if (!condition) {
    throw new TypeError(message);
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isJsonValue(value: unknown): value is BrowserJsonValue {
  if (value === null || typeof value === "string" || typeof value === "boolean") return true;
  if (typeof value === "number") return Number.isFinite(value);
  if (Array.isArray(value)) return value.every(isJsonValue);
  return isRecord(value) && Object.values(value).every(isJsonValue);
}

function isJsonRecord(value: unknown): boolean {
  return isRecord(value) && Object.values(value).every(isJsonValue);
}

function parseInspectionDetail(
  value: unknown,
  selection: DeliveryInspectionSelection,
  detail: "activity" | "attachments",
): DeliveryActivityResponse | DeliveryAttachmentMetadataResponse {
  requireContract(isRecord(value) && isRecord(value.selection), "Invalid inspection detail");
  const scope = value.selection;
  requireContract(Object.entries(selection).every(([key, item]) => scope[key] === item) &&
    (value.outcome === "allowed" || value.outcome === "denied" || value.outcome === "unavailable"),
    "Inspection detail does not match its origin");
  if (value.outcome === "allowed") {
    if (detail === "activity") {
      requireContract(Array.isArray(value.activities) && value.activities.every((entry: unknown) =>
        isRecord(entry) && typeof entry.id === "string" && entry.id.length > 0 &&
        typeof entry.actorId === "string" && typeof entry.action === "string" &&
        typeof entry.recordedAtUtc === "string" &&
        (entry.before === undefined || entry.before === null || isJsonRecord(entry.before)) &&
        (entry.after === undefined || entry.after === null || isJsonRecord(entry.after))),
        "Invalid activity detail");
    } else {
      requireContract(Array.isArray(value.attachments) && value.attachments.every((entry: unknown) =>
        isRecord(entry) && typeof entry.id === "string" && entry.id.length > 0 &&
        isJsonRecord(entry.metadata)), "Invalid attachment metadata");
    }
  }
  return value as unknown as DeliveryActivityResponse | DeliveryAttachmentMetadataResponse;
}

function isNullableString(value: unknown): boolean {
  return value === null || typeof value === "string";
}

function isNullableBoolean(value: unknown): boolean {
  return value === null || typeof value === "boolean";
}

export function isAttentionProjection(
  value: unknown,
): value is ForYouDeliveryAttentionBrowserProjection {
  if (
    !isRecord(value) ||
    typeof value.actorId !== "string" ||
    typeof value.workspaceId !== "string" ||
    !isNullableString(value.projectId) ||
    !isNullableString(value.sprintId) ||
    !Array.isArray(value.assignedTaskIds) ||
    !value.assignedTaskIds.every((id: unknown) => typeof id === "string") ||
    !Array.isArray(value.assignedTasks) ||
    !Array.isArray(value.messages) ||
    value.messages.length > 50 ||
    typeof value.messagesAvailable !== "boolean" ||
    !Array.isArray(value.burndownCharts) ||
    typeof value.burndownChartsAvailable !== "boolean"
  ) {
    return false;
  }

  const validTasks = value.assignedTasks.every(
    (task: unknown) =>
      isRecord(task) &&
      typeof task.id === "string" &&
      typeof task.projectId === "string" &&
      typeof task.sprintId === "string" &&
      isNullableString(task.sprintName) &&
      typeof task.revision === "number" && Number.isSafeInteger(task.revision) && task.revision >= 0 &&
      isNullableString(task.workKey) &&
      isNullableString(task.title) &&
      (task.workflowStatus === null ||
        task.workflowStatus === "backlog" ||
        task.workflowStatus === "in_progress" ||
        task.workflowStatus === "review" ||
        task.workflowStatus === "done") &&
      (task.completionPercentage === null ||
        (typeof task.completionPercentage === "number" &&
          Number.isFinite(task.completionPercentage) &&
          task.completionPercentage >= 0 && task.completionPercentage <= 100)) &&
      isNullableBoolean(task.blocked) &&
      isNullableBoolean(task.reassignmentPending),
  );
  if (!validTasks) return false;
  const assignedIds = new Set(value.assignedTaskIds as string[]);
  const taskIds = new Set(value.assignedTasks.map((task: unknown) => (task as { id: string }).id));
  if (assignedIds.size !== value.assignedTaskIds.length || assignedIds.size !== taskIds.size ||
      [...taskIds].some((id) => !assignedIds.has(id))) return false;

  return value.messages.every(
    (message: unknown) =>
      isRecord(message) &&
      (message.type === "task" ||
        message.type === "message" ||
        message.type === "activity") &&
      typeof message.taskId === "string" &&
      typeof message.sourceId === "string" &&
      (message.recordedAtUtc === null ||
        typeof message.recordedAtUtc === "string") &&
      (message.flag === null ||
        message.flag === "blocker" ||
        message.flag === "reassignment" ||
        message.flag === "review") &&
      isNullableString(message.body),
  ) && value.burndownCharts.every(
    (chart: unknown) =>
      isRecord(chart) &&
      typeof chart.projectId === "string" &&
      typeof chart.sprintId === "string" &&
      isNullableString(chart.sprintName) &&
      typeof chart.available === "boolean" &&
      Array.isArray(chart.samples) &&
      chart.samples.every(
        (sample: unknown) =>
          isRecord(sample) &&
          typeof sample.recordedAtUtc === "string" &&
          (sample.remainingTasks === null ||
            (typeof sample.remainingTasks === "number" &&
              Number.isInteger(sample.remainingTasks) &&
              sample.remainingTasks >= 0)),
      ),
  );
}

function isNumber(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function isRevision(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isTaskContentFields(value: unknown, allowEmpty = false): value is TaskContentTransportRequest["fields"] {
  if (!isRecord(value)) return false;
  const keys = Object.keys(value);
  return (allowEmpty || keys.length > 0) && keys.every((key) =>
    (key === "title" || key === "description" || key === "completionCriteria") &&
    typeof value[key] === "string");
}

function isLifecycle(value: unknown): boolean {
  return (
    value === "draft" ||
    value === "planned" ||
    value === "active" ||
    value === "completed" ||
    value === "cancelled"
  );
}

function isWorkflow(value: unknown): boolean {
  return (
    value === "backlog" ||
    value === "in_progress" ||
    value === "review" ||
    value === "done"
  );
}

function isHorizon(value: unknown): boolean {
  return (
    value === "now" ||
    value === "next" ||
    value === "later" ||
    value === "done"
  );
}

function isPointTotal(value: unknown): boolean {
  return (
    isRecord(value) &&
    (value.points === null || isNumber(value.points)) &&
    isNumber(value.unestimatedTaskCount) && Number.isSafeInteger(value.unestimatedTaskCount) &&
    value.unestimatedTaskCount >= 0 &&
    typeof value.complete === "boolean"
  );
}

export function isControl(value: unknown): value is ScopedControlAccessBrowserProjection {
  return (
    isRecord(value) &&
    typeof value.actorId === "string" &&
    typeof value.workspaceId === "string" &&
    typeof value.resourceId === "string" &&
    typeof value.action === "string" &&
    (value.field === null || typeof value.field === "string") &&
    (value.relationship === null || typeof value.relationship === "string") &&
    (value.decision === "allowed" ||
      value.decision === "denied" ||
      value.decision === "unavailable") &&
    (value.resourceRevision === null || isNumber(value.resourceRevision)) &&
    (value.workflowRevision === null || isNumber(value.workflowRevision)) &&
    Array.isArray(value.permittedWorkflowDestinations) &&
    value.permittedWorkflowDestinations.every(isWorkflow)
  );
}

function parseSprint(value: unknown): DeliverySprintContextTransportResponse {
  requireContract(isRecord(value), "Invalid delivery Sprint response");
  requireContract(
    typeof value.projectId === "string" &&
      (value.projectName === undefined || value.projectName === null ||
        typeof value.projectName === "string") &&
      typeof value.sprintId === "string" &&
      typeof value.teamId === "string" &&
      typeof value.name === "string" &&
      (value.goal === undefined || value.goal === null ||
        typeof value.goal === "string") &&
      isLifecycle(value.state) &&
      typeof value.startDate === "string" &&
      typeof value.endDate === "string",
    "Invalid delivery Sprint response",
  );

  if (value.admittedTaskPoints !== undefined) {
    const total = value.admittedTaskPoints;
    requireContract(isRecord(total) && (total.points === null ||
      (typeof total.points === "number" && Number.isFinite(total.points) && total.points >= 0)) &&
      typeof total.unestimatedTaskCount === "number" && Number.isSafeInteger(total.unestimatedTaskCount) &&
      total.unestimatedTaskCount >= 0 && typeof total.complete === "boolean", "Invalid admitted Task total");
  }

  // The checks above establish every field of the declared transport type.
  return value as unknown as DeliverySprintContextTransportResponse;
}

function parseSprintChoices(
  value: unknown,
  projectId: string,
): DeliverySprintChoicesTransportPage {
  requireContract(isRecord(value), "Invalid delivery Sprint choices");
  requireContract(
    Array.isArray(value.sprints) &&
      (value.continuation === null ||
        typeof value.continuation === "string"),
    "Invalid delivery Sprint choices",
  );

  const sprints = value.sprints.map(parseSprint);
  requireContract(
    sprints.every((sprint) => sprint.projectId === projectId),
    "Delivery Sprint choices do not match the requested Project",
  );
  return { sprints, continuation: value.continuation };
}

export function parseWorkItem(value: unknown): WorkItemTransportProjection {
  requireContract(isRecord(value), "Invalid delivery work item");
  requireContract(
    (value.objectType === "initiative" ||
      value.objectType === "epic" ||
      value.objectType === "story" ||
      value.objectType === "task") &&
      typeof value.id === "string" &&
      (value.productId === undefined || (typeof value.productId === "string" && value.productId.length > 0)) &&
      isNumber(value.revision) &&
      (value.parentId === undefined || typeof value.parentId === "string") &&
      (value.workKey === undefined || typeof value.workKey === "string") &&
      (value.title === undefined || typeof value.title === "string") &&
      ["description", "notes", "businessValue", "narrative", "acceptanceCriteria", "completionCriteria"]
        .every((field) => value[field] === undefined || typeof value[field] === "string") &&
      ["personaId", "defaultProjectId"]
        .every((field) => value[field] === undefined || value[field] === null || typeof value[field] === "string") &&
      (value.productComplete === undefined || typeof value.productComplete === "boolean") &&
      (value.rank === undefined || value.rank === null || typeof value.rank === "string" || isNumber(value.rank)) &&
      (value.epic === undefined || (isRecord(value.epic) && typeof value.epic.id === "string" &&
        (value.epic.workKey === undefined || typeof value.epic.workKey === "string") &&
        (value.epic.title === undefined || typeof value.epic.title === "string"))) &&
      (value.proposal === undefined || value.proposal === null || (value.objectType === "story" && isRecord(value.proposal) &&
        typeof value.proposal.proposalId === "string" && typeof value.proposal.storyId === "string" &&
        value.proposal.storyId === value.id &&
        typeof value.proposal.projectId === "string" && typeof value.proposal.sprintId === "string" &&
        isNumber(value.proposal.revision) && (value.proposal.eligible === null || typeof value.proposal.eligible === "boolean") &&
        (value.proposal.projectRevision === undefined || isNumber(value.proposal.projectRevision)) &&
        (value.proposal.sprintRevision === undefined || isNumber(value.proposal.sprintRevision)))) &&
      (value.admissions === undefined || (value.objectType === "story" &&
        Array.isArray(value.admissions) && value.admissions.every((admission: unknown) =>
          isRecord(admission) && admission.storyId === value.id &&
          (admission.projectId === undefined || (typeof admission.projectId === "string" && admission.projectId.length > 0)) &&
          (admission.sprintId === undefined || (typeof admission.sprintId === "string" && admission.sprintId.length > 0))))) &&
      (value.membershipRevisions === undefined || (value.objectType === "story" &&
        Array.isArray(value.membershipRevisions) && value.membershipRevisions.length >= 2 &&
        value.membershipRevisions.every((revision: unknown) => isRecord(revision) &&
          ["story", "sprint", "task", "story_proposal", "sprint_story_membership", "sprint_task_membership"].includes(String(revision.resourceType)) &&
          typeof revision.resourceId === "string" && revision.resourceId.length > 0 &&
          Number.isSafeInteger(revision.revision) && (revision.revision as number) >= 0) &&
        new Set(value.membershipRevisions.map((revision: { resourceType: string; resourceId: string }) =>
          JSON.stringify([revision.resourceType, revision.resourceId]))).size === value.membershipRevisions.length)) &&
      (value.restrictions === undefined || (Array.isArray(value.restrictions) &&
        value.restrictions.every((entry: unknown) => isRecord(entry) && typeof entry.action === "string" &&
          (entry.field === null || typeof entry.field === "string") &&
          (entry.relationship === null || typeof entry.relationship === "string") &&
          Array.isArray(entry.restrictions) && entry.restrictions.every((restriction: unknown) => typeof restriction === "string")))) &&
      (value.horizon === undefined || isHorizon(value.horizon)) &&
      (value.ownerId === undefined ||
        value.ownerId === null ||
        typeof value.ownerId === "string") &&
      (value.workflowStatus === undefined || isWorkflow(value.workflowStatus)) &&
      (value.completionPercentage === undefined ||
        isNumber(value.completionPercentage)) &&
      (value.completed === undefined || typeof value.completed === "boolean") &&
      (value.blocked === undefined || typeof value.blocked === "boolean") &&
      (value.reassignmentPending === undefined ||
        typeof value.reassignmentPending === "boolean") &&
      (value.taskPoints === undefined ||
        value.taskPoints === null ||
        isNumber(value.taskPoints)) &&
      (value.provisionalStoryPoints === undefined ||
        value.provisionalStoryPoints === null ||
        isNumber(value.provisionalStoryPoints)) &&
      (value.derivedTaskPoints === undefined ||
        isPointTotal(value.derivedTaskPoints)) &&
      Array.isArray(value.controls) &&
      value.controls.every(isControl),
    "Invalid delivery work item",
  );

  // All required and present optional transport fields were checked above.
  return value as unknown as WorkItemTransportProjection;
}

function requireWorkScope(item: WorkItemTransportProjection, origin: SprintOrigin): void {
  requireContract(item.controls.every((control) => control.actorId === origin.actorId &&
    control.workspaceId === origin.workspaceId && control.resourceId === item.id),
    "Work controls do not match the originating actor and object");
  if (item.proposal !== undefined && item.proposal !== null) {
    requireContract(item.objectType === "story" && item.proposal.storyId === item.id,
      "Work proposal does not match its Story");
  }
  if (item.membershipRevisions !== undefined) {
    requireContract(item.membershipRevisions.some((r) => r.resourceType === "story" && r.resourceId === item.id && r.revision === item.revision) &&
      item.membershipRevisions.some((r) => r.resourceType === "sprint" && r.resourceId === origin.sprintId),
      "Membership revision basis does not match the originating Story and Sprint");
  }
}

function parseWorkPage(value: unknown, origin: SprintOrigin): DeliveryWorkTransportPage {
  requireContract(isRecord(value) && Array.isArray(value.items) &&
    (value.continuation === null || typeof value.continuation === "string") &&
    (value.derivedTaskPoints === null || isPointTotal(value.derivedTaskPoints)),
    "Invalid delivery work page");
  const items = value.items.map(parseWorkItem);
  requireContract(items.every((item) => item.objectType === "story" || item.objectType === "task"),
    "Delivery page contains a non-delivery object");
  items.forEach((item) => requireWorkScope(item, origin));
  return { items, continuation: value.continuation as string | null,
    derivedTaskPoints: value.derivedTaskPoints as DeliveryWorkTransportPage["derivedTaskPoints"] };
}

function parseProposedPage(value: unknown, origin: SprintOrigin): ProposedWorkTransportResponse {
  requireContract(isRecord(value) && value.actorId === origin.actorId &&
    value.workspaceId === origin.workspaceId && value.projectId === origin.projectId &&
    value.sprintId === origin.sprintId && Array.isArray(value.items) &&
    (value.continuation === null || typeof value.continuation === "string") &&
    (value.provisionalPoints === null || isNumber(value.provisionalPoints)) &&
    (value.unestimatedStoryCount === null || (isNumber(value.unestimatedStoryCount) &&
      Number.isSafeInteger(value.unestimatedStoryCount) && value.unestimatedStoryCount >= 0)) &&
    typeof value.provisionalTotalComplete === "boolean" && typeof value.complete === "boolean",
    "Invalid proposed-work page or origin");
  for (const entry of value.items) {
    requireContract(isRecord(entry) && typeof entry.proposalId === "string" &&
      isNumber(entry.proposalRevision) && typeof entry.storyId === "string" &&
      isNumber(entry.storyRevision) && entry.projectId === origin.projectId &&
      entry.sprintId === origin.sprintId &&
      (entry.projectRevision === undefined || isNumber(entry.projectRevision)) &&
      (entry.sprintRevision === undefined || isNumber(entry.sprintRevision)) &&
      (entry.eligible === null || typeof entry.eligible === "boolean") &&
      (entry.provisionalPoints === undefined || entry.provisionalPoints === null || isNumber(entry.provisionalPoints)) &&
      (entry.proposalRemoval === undefined || (isRecord(entry.proposalRemoval) &&
        typeof entry.proposalRemoval.productId === "string" && entry.proposalRemoval.productId.length > 0 &&
        isControl(entry.proposalRemoval.sourceControl) && isControl(entry.proposalRemoval.projectControl) &&
        entry.proposalRemoval.sourceControl.actorId === origin.actorId && entry.proposalRemoval.sourceControl.workspaceId === origin.workspaceId &&
        entry.proposalRemoval.sourceControl.resourceId === entry.storyId && entry.proposalRemoval.sourceControl.resourceRevision === entry.storyRevision &&
        entry.proposalRemoval.projectControl.actorId === origin.actorId && entry.proposalRemoval.projectControl.workspaceId === origin.workspaceId &&
        entry.proposalRemoval.projectControl.resourceId === origin.projectId && entry.projectRevision !== undefined &&
        entry.proposalRemoval.projectControl.resourceRevision === entry.projectRevision)) &&
      Array.isArray(entry.controls) && entry.controls.every(isControl),
      "Invalid proposed-work item");
    const story = parseWorkItem(entry.story);
    requireWorkScope(story, origin);
    requireContract(entry.controls.every((control: unknown) => isRecord(control) &&
      control.actorId === origin.actorId && control.workspaceId === origin.workspaceId &&
      (control.resourceId === entry.storyId || control.resourceId === entry.proposalId)),
      "Proposal controls do not match their originating scope");
    requireContract(story.objectType === "story" && story.id === entry.storyId &&
      story.revision === entry.storyRevision, "Proposed Story does not match its proposal");
    if (isRecord(entry.proposalRemoval)) requireContract(story.productId === entry.proposalRemoval.productId,
      "Proposal removal Product does not match the disclosed Story Product");
  }
  return value as unknown as ProposedWorkTransportResponse;
}

function parseMembershipReceipt(
  value: unknown,
  command: RecoverableCommandBrowserValue,
  origin: MembershipOrigin,
): StoryMembershipTransportReceipt {
  requireContract(isRecord(value), "Invalid membership receipt");
  requireContract(
    typeof value.operationId === "string" &&
      typeof value.sprintId === "string" &&
      typeof value.storyId === "string" &&
      Array.isArray(value.taskIds) &&
      value.taskIds.every((id: unknown) => typeof id === "string" && id.length > 0) &&
      new Set(value.taskIds).size === value.taskIds.length,
    "Invalid membership receipt",
  );
  requireContract(
    value.operationId === command.operationId &&
      value.sprintId === origin.sprintId &&
      value.storyId === origin.storyId,
    "Membership receipt does not match its origin",
  );

  const isRevision = (revision: unknown): boolean =>
    typeof revision === "number" && Number.isSafeInteger(revision) && revision >= 0;
  const ids: unknown[] = value.taskIds;
  requireContract(isRevision(value.storyMembershipRevision), "Invalid Story membership revision");
  requireContract(
    Array.isArray(value.taskMemberships) && value.taskMemberships.length === ids.length &&
    value.taskMemberships.every((item: unknown, index: number) =>
      isRecord(item) && item.taskId === ids[index] && isRevision(item.revision)),
    "Invalid Task membership revisions",
  );
  const effect = value.proposalEffect;
  requireContract(
    effect === null || (isRecord(effect) && typeof effect.proposalId === "string" &&
      effect.proposalId.length > 0 &&
      (typeof effect.formerSprintId === "string" || effect.formerSprintId === null) &&
      (typeof effect.sprintId === "string" || effect.sprintId === null) && isRevision(effect.revision)),
    "Invalid membership proposal effect",
  );
  const assigned = new Set<string>();
  requireContract(
    Array.isArray(value.clearedAssignments) && value.clearedAssignments.every((item: unknown) => {
      if (!isRecord(item) || typeof item.taskId !== "string" || !ids.includes(item.taskId) ||
        assigned.has(item.taskId) || typeof item.previousOwnerId !== "string" || !item.previousOwnerId ||
        !isRevision(item.taskRevision)) return false;
      assigned.add(item.taskId);
      return true;
    }),
    "Invalid cleared assignments",
  );
  requireContract(
    Array.isArray(value.scopeEventIds) &&
      value.scopeEventIds.every((id: unknown) => typeof id === "string" && id.length > 0) &&
      new Set(value.scopeEventIds).size === value.scopeEventIds.length,
    "Invalid membership scope events",
  );
  return value as unknown as StoryMembershipTransportReceipt;
}

function parseMembershipOutcome(
  value: unknown,
  command: RecoverableCommandBrowserValue,
  origin: MembershipOrigin,
): OperationOutcomeTransportResponse {
  requireContract(isRecord(value), "Invalid operation outcome");
  requireContract(
    typeof value.operationKind === "string" &&
      typeof value.operationId === "string" &&
      typeof value.intentDigest === "string" &&
      (value.state === "confirmed" || value.state === "rejected") &&
      ((value.state === "confirmed") === (value.receipt !== null)),
    "Invalid operation outcome",
  );
  requireContract(
    value.operationKind === command.operationKind &&
      value.operationId === command.operationId &&
      value.intentDigest === command.intentDigest,
    "Operation outcome does not match the original command",
  );

  const identity = {
    operationKind: value.operationKind,
    operationId: value.operationId,
    intentDigest: value.intentDigest,
  };
  if (value.state === "rejected") {
    return { ...identity, state: "rejected", receipt: null };
  }
  return {
    ...identity,
    state: "confirmed",
    receipt: parseMembershipReceipt(value.receipt, command, origin),
  };
}

function assertCurrentIdentity(origin: IdentityOrigin): void {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  if (
    current === null ||
    current.actorId !== origin.actorId ||
    current.sessionId !== origin.sessionId ||
    current.workspaceId !== origin.workspaceId
  ) {
    throw new Error("The delivery request origin is no longer current");
  }
}

function currentCommandIdentity(
  command: RecoverableCommandBrowserValue,
): IdentityOrigin {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  if (
    current === null ||
    current.actorId !== command.actorId ||
    current.workspaceId !== command.workspaceId
  ) {
    throw new Error("The membership command does not match the current identity");
  }
  return {
    actorId: current.actorId,
    sessionId: current.sessionId,
    workspaceId: current.workspaceId,
  };
}

function validateCommand(command: RecoverableCommandBrowserValue): void {
  requireContract(
    command.envelope.version === 1 &&
      command.envelope.operationKind === command.operationKind &&
      typeof command.operationId === "string" && command.operationId.length > 0 &&
      command.operationId === command.operationId.trim() &&
      Array.isArray(command.envelope.expectedRevisions) && command.envelope.expectedRevisions.length > 0,
    "Membership command identity does not match its envelope",
  );
  const revisions = new Set<string>();
  for (const revision of command.envelope.expectedRevisions) {
    requireContract(isRecord(revision) && typeof revision.resourceType === "string" && revision.resourceType.length > 0 &&
      typeof revision.resourceId === "string" && revision.resourceId.length > 0 && isRevision(revision.revision),
      "Invalid expected revision resource");
    const key = JSON.stringify([revision.resourceType, revision.resourceId]);
    requireContract(!revisions.has(key), "Duplicate expected revision resource");
    revisions.add(key);
  }
  requireContract(
    /^sha256=[0-9a-f]{64}$/.test(command.intentDigest),
    "Invalid operation intent digest",
  );
}

function validateMembershipCommand(
  command: RecoverableCommandBrowserValue,
  origin: MembershipOrigin & IdentityOrigin,
  kind?: "story.membership.admit" | "story.membership.remove",
): void {
  validateCommand(command);
  const envelope = command.envelope;
  requireContract(
    (command.operationKind === "story.membership.admit" || command.operationKind === "story.membership.remove") &&
    (kind === undefined || command.operationKind === kind) &&
    command.actorId === origin.actorId && command.workspaceId === origin.workspaceId &&
    envelope.scope.actorId === origin.actorId && envelope.scope.workspaceId === origin.workspaceId &&
    Object.keys(envelope.scope).length === 4 &&
    "projectId" in envelope.scope && envelope.scope.projectId === origin.projectId &&
    "sprintId" in envelope.scope && envelope.scope.sprintId === origin.sprintId &&
    "storyId" in envelope.intent && envelope.intent.storyId === origin.storyId &&
    Object.keys(envelope.intent).length === 1 &&
    [origin.projectId, origin.sprintId, origin.storyId].every((id) => id.length > 0 && id === id.trim()) &&
    envelope.expectedRevisions.every((item) => ["story", "sprint", "task", "story_proposal", "sprint_story_membership", "sprint_task_membership"].includes(item.resourceType)) &&
    (command.operationKind !== "story.membership.admit" ||
      (envelope.expectedRevisions.some((item) => item.resourceType === "story" && item.resourceId === origin.storyId) &&
       envelope.expectedRevisions.some((item) => item.resourceType === "sprint" && item.resourceId === origin.sprintId))),
    "Membership command does not match its Story, Sprint and origin",
  );
}

function sameResolutionOrigin(
  left: SprintResolutionOrigin,
  right: SprintResolutionOrigin,
): boolean {
  return (
    left.actorId === right.actorId &&
    left.sessionId === right.sessionId &&
    left.workspaceId === right.workspaceId &&
    left.projectId === right.projectId &&
    left.sprintId === right.sprintId &&
    left.requestId === right.requestId
  );
}

function sameContext(
  left: AcceptedWorkspaceDeliveryContextBrowserProjection,
  right: AcceptedWorkspaceDeliveryContextBrowserProjection,
): boolean {
  if (
    left.actorId !== right.actorId ||
    left.sessionId !== right.sessionId ||
    left.workspaceId !== right.workspaceId ||
    left.perspective !== right.perspective ||
    left.projectId !== right.projectId ||
    left.projectName !== right.projectName ||
    left.teamId !== right.teamId
  ) {
    return false;
  }

  const leftSprint = left.sprint;
  const rightSprint = right.sprint;
  if (leftSprint === null || rightSprint === null) {
    if (leftSprint !== rightSprint) return false;
  } else if (
    leftSprint.id !== rightSprint.id ||
    leftSprint.projectId !== rightSprint.projectId ||
    leftSprint.teamId !== rightSprint.teamId ||
    leftSprint.name !== rightSprint.name ||
    leftSprint.goal !== rightSprint.goal ||
    leftSprint.state !== rightSprint.state ||
    leftSprint.startDate !== rightSprint.startDate ||
    leftSprint.endDate !== rightSprint.endDate
  ) {
    return false;
  }

  const leftInterval = left.interval;
  const rightInterval = right.interval;
  if (leftInterval === null || rightInterval === null) {
    return leftInterval === rightInterval;
  }
  return (
    leftInterval.startDate === rightInterval.startDate &&
    leftInterval.endDate === rightInterval.endDate
  );
}

function url(path: string, query?: URLSearchParams): URL {
  const result = new URL(path, window.location.origin);
  if (query !== undefined) result.search = query.toString();
  return result;
}

function projectPath(origin: ProjectOrigin): string {
  return `/api/workspaces/${encodeURIComponent(origin.workspaceId)}` +
    `/projects/${encodeURIComponent(origin.projectId)}`;
}

function sprintPath(origin: SprintOrigin): string {
  return `${projectPath(origin)}/sprints/${encodeURIComponent(origin.sprintId)}`;
}

export class DeliveryScopeInterface {
  private sprintResolution: Readonly<{
    origin: CurrentSprintResolution;
    context: AcceptedWorkspaceDeliveryContextBrowserProjection;
    response: DeliverySprintContextTransportResponse | null;
  }> | null = null;

  constructor(private readonly client = new SharedApiClient()) {}

  getCurrentSprintResolution(): CurrentSprintResolution | null {
    const current = this.sprintResolution;
    return current !== null && UseWorkspaceUiStore.getState().acceptedContext === current.context
      ? current.origin : null;
  }

  private async response(request: Request): Promise<Response> {
    const outcome = await this.client.request(request);
    if (outcome.kind === "transport-error") throw outcome.error;
    return outcome.response;
  }

  private async readJson<T>(
    origin: IdentityOrigin,
    requestUrl: URL,
    parse: (value: unknown) => T,
  ): Promise<T> {
    assertCurrentIdentity(origin);
    const response = await this.response(new Request(requestUrl, { method: "GET" }));
    if (!response.ok) {
      const body = await response.text();
      assertCurrentIdentity(origin);
      throw new DeliveryHttpError(response.status, body);
    }
    const raw: unknown = await response.json();
    const parsed = parse(raw);
    assertCurrentIdentity(origin);
    return parsed;
  }

  private async writeJson<T>(
    origin: IdentityOrigin,
    requestUrl: URL,
    method: "POST" | "PATCH" | "PUT",
    body: unknown,
    parse: (value: unknown) => T,
  ): Promise<T> {
    assertCurrentIdentity(origin);
    requireContract(this.client.isCurrentConfirmedContext(origin),
      "A matching confirmed session and CSRF token are required for delivery changes");
    const response = await this.response(new Request(requestUrl, {
      method,
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }));
    if (!response.ok) {
      const bodyText = await response.text();
      assertCurrentIdentity(origin);
      throw new DeliveryHttpError(response.status, bodyText);
    }
    const parsed = parse(await response.json());
    assertCurrentIdentity(origin);
    return parsed;
  }

  // 
  async discoverSprints(
    origin: ProjectOrigin,
    query: DeliverySprintChoicesTransportQuery,
  ): Promise<DeliverySprintChoicesTransportPage> {
    const params = new URLSearchParams();
    if (query.search !== undefined) params.set("search", query.search);
    if (query.continuation !== undefined) {
      params.set("continuation", query.continuation);
    }
    return this.readJson(
      origin,
      url(`${projectPath(origin)}/delivery-sprints`, params),
      (value) => parseSprintChoices(value, origin.projectId),
    );
  }

  // 
  async resolveSprint(
    origin: SprintResolutionOrigin,
  ): Promise<DeliverySprintContextTransportResponse> {
    assertCurrentIdentity(origin);
    requireContract(origin.requestId.length > 0, "A Sprint resolution requires a request ID");
    const context = UseWorkspaceUiStore.getState().acceptedContext;
    requireContract(context !== null, "A Sprint resolution requires a confirmed context");
    const resolution = { origin: { ...origin }, context, response: null };
    this.sprintResolution = resolution;
    try {
      const response = await this.readJson(
        origin,
        url(
          `${projectPath(origin)}/delivery-sprints/` +
            `${encodeURIComponent(origin.sprintId)}/context`,
        ),
        (value) => {
          const sprint = parseSprint(value);
          requireContract(
            sprint.projectId === origin.projectId &&
              sprint.sprintId === origin.sprintId,
            "Resolved Sprint does not match the requested Project and Sprint",
          );
          return sprint;
        },
      );
      const confirmed = Object.freeze({ ...response });
      if (this.sprintResolution === resolution) {
        this.sprintResolution = { ...resolution, response: confirmed };
      }
      return confirmed;
    } catch (error) {
      if (this.sprintResolution === resolution) this.sprintResolution = null;
      throw error;
    }
  }

  // 
  reconcileSprintContext(
    origin: SprintResolutionOrigin,
    currentRequest: SprintResolutionOrigin,
    current: AcceptedWorkspaceDeliveryContextBrowserProjection,
    response: DeliverySprintContextTransportResponse,
  ): void {
    const accepted = UseWorkspaceUiStore.getState().acceptedContext;
    const resolution = this.sprintResolution;
    if (
      accepted === null ||
      resolution === null || accepted !== resolution.context ||
      resolution.response !== response ||
      !sameResolutionOrigin(origin, resolution.origin) ||
      !sameContext(accepted, current) ||
      !sameResolutionOrigin(origin, currentRequest) ||
      current.actorId !== origin.actorId ||
      current.sessionId !== origin.sessionId ||
      current.workspaceId !== origin.workspaceId ||
      response.projectId !== origin.projectId ||
      response.sprintId !== origin.sprintId
    ) {
      return;
    }

    this.sprintResolution = null;
    UseWorkspaceUiStore.getState().applyResolvedContext({
      ...current,
      projectId: response.projectId,
      projectName: response.projectName,
      teamId: response.teamId,
      sprint: {
        id: response.sprintId,
        projectId: response.projectId,
        teamId: response.teamId,
        name: response.name,
        goal: response.goal,
        state: response.state,
        startDate: response.startDate,
        endDate: response.endDate,
      },
    });
  }

  async readWork(
    origin: SprintOrigin, request: DeliveryWorkReadRequest & { collection: "board" },
  ): Promise<Extract<DeliveryWorkReadResult, { collection: "board" }>>;
  async readWork(
    origin: SprintOrigin, request: DeliveryWorkReadRequest & { collection: "outline" },
  ): Promise<Extract<DeliveryWorkReadResult, { collection: "outline" }>>;
  async readWork(
    origin: SprintOrigin, request: DeliveryWorkReadRequest & { collection: "proposed" },
  ): Promise<Extract<DeliveryWorkReadResult, { collection: "proposed" }>>;
  async readWork(origin: SprintOrigin, request: DeliveryWorkReadRequest): Promise<DeliveryWorkReadResult>;
  async readWork(
    origin: SprintOrigin,
    request: DeliveryWorkReadRequest,
  ): Promise<DeliveryWorkReadResult> {
    assertCurrentIdentity(origin);
    requireContract(request.collection === "board" || request.collection === "outline" || request.collection === "proposed",
      "Invalid delivery work collection");
    const params = new URLSearchParams();
    if (request.continuation !== undefined) params.set("continuation", request.continuation);
    if (request.collection === "proposed") {
      const page = await this.readJson(origin, url(`${sprintPath(origin)}/proposed-work`, params),
        (value) => parseProposedPage(value, origin));
      return { collection: "proposed", page };
    }
    params.set("collection", request.collection === "board" ? "board_tasks" : "outline_stories");
    const page = await this.readJson(origin, url(`${sprintPath(origin)}/work`, params),
      (value) => parseWorkPage(value, origin));
    return { collection: request.collection, page };
  }

  // 
  async readObject(
    origin: SprintOrigin,
    objectType: DeliveryWorkObjectType,
    objectId: string,
  ): Promise<WorkItemTransportProjection> {
    return this.readJson(
      origin,
      url(
        `${sprintPath(origin)}/objects/${encodeURIComponent(objectType)}/` +
          encodeURIComponent(objectId),
      ),
      (value) => {
        const item = parseWorkItem(value);
        requireWorkScope(item, origin);
        requireContract(
          item.objectType === objectType && item.id === objectId,
          "Delivery object does not match the requested identity",
        );
        return item;
      },
    );
  }

  private async readInspectionDetail(
    origin: SprintOrigin,
    objectType: DeliveryWorkObjectType,
    objectId: string,
    detail: "activity" | "attachments",
  ): Promise<DeliveryActivityResponse | DeliveryAttachmentMetadataResponse> {
    requireContract(objectId.length > 0 && objectId === objectId.trim(), "Invalid inspection object ID");
    const selection: DeliveryInspectionSelection = {
      actorId: origin.actorId, workspaceId: origin.workspaceId, objectType, objectId,
      context: "delivery", projectId: origin.projectId, sprintId: origin.sprintId,
    };
    const query = new URLSearchParams({ context: "delivery", projectId: origin.projectId, sprintId: origin.sprintId });
    const path = `/api/workspaces/${encodeURIComponent(origin.workspaceId)}/work/` +
      `${encodeURIComponent(objectType)}/${encodeURIComponent(objectId)}/${detail}`;
    return this.readJson(origin, url(path, query), (value) => parseInspectionDetail(value, selection, detail));
  }

  async readActivity(origin: SprintOrigin, objectType: DeliveryWorkObjectType, objectId: string): Promise<DeliveryActivityResponse> {
    return this.readInspectionDetail(origin, objectType, objectId, "activity") as Promise<DeliveryActivityResponse>;
  }

  async readAttachments(origin: SprintOrigin, objectType: DeliveryWorkObjectType, objectId: string): Promise<DeliveryAttachmentMetadataResponse> {
    return this.readInspectionDetail(origin, objectType, objectId, "attachments") as Promise<DeliveryAttachmentMetadataResponse>;
  }

  async readForYou(
    origin: IdentityOrigin &
      Readonly<{ projectId?: string; sprintId?: string }>,
  ): Promise<ForYouDeliveryAttentionBrowserProjection> {
    assertCurrentIdentity(origin);
    requireContract(origin.projectId === undefined || (origin.projectId.length > 0 && origin.projectId === origin.projectId.trim()),
      "A Project filter must be nonblank");
    requireContract(origin.sprintId === undefined ||
      (origin.sprintId.length > 0 && origin.sprintId === origin.sprintId.trim() && origin.projectId !== undefined),
      "A Sprint filter requires a Project");
    const params = new URLSearchParams();
    if (origin.projectId !== undefined) params.set("projectId", origin.projectId);
    if (origin.sprintId !== undefined) params.set("sprintId", origin.sprintId);
    return this.readJson(origin, url(`/api/workspaces/${encodeURIComponent(origin.workspaceId)}/for-you`, params),
      (value) => {
        requireContract(isAttentionProjection(value) && value.actorId === origin.actorId &&
          value.workspaceId === origin.workspaceId && value.projectId === (origin.projectId ?? null) &&
          value.sprintId === (origin.sprintId ?? null) &&
          value.assignedTasks.every((task) =>
            (origin.projectId === undefined || task.projectId === origin.projectId) &&
            (origin.sprintId === undefined || task.sprintId === origin.sprintId)) &&
          value.burndownCharts.every((chart) =>
            (origin.projectId === undefined || chart.projectId === origin.projectId) &&
            (origin.sprintId === undefined || chart.sprintId === origin.sprintId)),
          "For You projection does not match its originating scope");
        return value;
      });
  }

  async createTask(
    origin: StoryOrigin,
    request: TaskCreateTransportRequest,
  ): Promise<TaskCreateTransportResponse> {
    requireContract(isRevision(request.expectedStoryRevision) && isRecord(request.fields) &&
      Object.keys(request.fields).length === 4 &&
      typeof request.fields.workKey === "string" && request.fields.workKey.trim().length > 0 &&
      typeof request.fields.title === "string" && request.fields.title.trim().length > 0 && typeof request.fields.description === "string" &&
      typeof request.fields.completionCriteria === "string", "Invalid Task creation request");
    const submitted = { fields: { workKey: request.fields.workKey, title: request.fields.title,
      description: request.fields.description, completionCriteria: request.fields.completionCriteria },
      expectedStoryRevision: request.expectedStoryRevision };
    return this.writeJson(origin, url(`${sprintPath(origin)}/stories/${encodeURIComponent(origin.storyId)}/tasks`),
      "POST", submitted, (value) => {
        requireContract(isRecord(value) && typeof value.taskId === "string" && value.taskId.length > 0 &&
          value.storyId === origin.storyId && value.projectId === origin.projectId &&
          value.sprintId === origin.sprintId && isRevision(value.revision) &&
          (value.membership === null || (isRecord(value.membership) &&
            value.membership.taskId === value.taskId && value.membership.storyId === origin.storyId &&
            value.membership.sprintId === origin.sprintId && isRevision(value.membership.revision))),
          "Task creation confirmation does not match its origin");
        return value as unknown as TaskCreateTransportResponse;
      });
  }

  async saveTaskEstimate(
    origin: TaskOrigin,
    request: TaskEstimateTransportRequest,
  ): Promise<TaskEstimateTransportResponse> {
    requireContract(isRevision(request.expectedRevision) &&
      (request.points === null || (isNumber(request.points) && request.points >= 0)),
      "Invalid Task estimate request");
    const submitted = { points: request.points, expectedRevision: request.expectedRevision };
    return this.writeJson(origin, url(`${sprintPath(origin)}/tasks/${encodeURIComponent(origin.taskId)}/estimate`),
      "PUT", submitted, (value) => {
        requireContract(isRecord(value) && value.taskId === origin.taskId &&
          value.projectId === origin.projectId && value.sprintId === origin.sprintId &&
          value.points === submitted.points && isRevision(value.revision) && value.revision > submitted.expectedRevision,
          "Task estimate confirmation does not match its origin");
        return value as unknown as TaskEstimateTransportResponse;
      });
  }

  async PATCH(
    origin: TaskOrigin,
    request: TaskContentTransportRequest,
  ): Promise<TaskContentTransportResponse> {
    requireContract(isRevision(request.expectedRevision) && isTaskContentFields(request.fields),
      "Invalid Task content request");
    const submitted = { fields: { ...request.fields }, expectedRevision: request.expectedRevision };
    return this.writeJson(origin, url(`${sprintPath(origin)}/tasks/${encodeURIComponent(origin.taskId)}/content`),
      "PATCH", submitted, (value) => {
        requireContract(isRecord(value) && value.taskId === origin.taskId &&
          value.projectId === origin.projectId && value.sprintId === origin.sprintId &&
          isRevision(value.revision) && value.revision > submitted.expectedRevision &&
          typeof value.activityId === "string" && value.activityId.length > 0 &&
          isTaskContentFields(value.changedFields, true), "Invalid Task content confirmation");
        const changed = value.changedFields as Readonly<Record<string, unknown>>;
        const fields = submitted.fields as Readonly<Record<string, unknown>>;
        requireContract(Object.keys(changed).every((key) =>
          Object.hasOwn(fields, key) && changed[key] === fields[key]),
          "Task content confirmation does not match its submission");
        return value as unknown as TaskContentTransportResponse;
      });
  }

  async admitStory(
    origin: StoryOrigin,
    command: RecoverableCommandBrowserValue,
  ): Promise<StoryMembershipTransportReceipt> {
    assertCurrentIdentity(origin);
    validateMembershipCommand(command, origin, "story.membership.admit");
    const response = await this.client.sendRecoverableCommand({
      method: "POST", path: `${sprintPath(origin)}/story-admissions`, command,
    });
    if (!response.ok) {
      const body = await response.text();
      assertCurrentIdentity(origin);
      throw new DeliveryHttpError(response.status, body);
    }
    const receipt = parseMembershipReceipt(await response.json(), command, origin);
    assertCurrentIdentity(origin);
    return receipt;
  }

  async removeFromSprint(
    command: RecoverableCommandBrowserValue,
    origin: MembershipOrigin,
  ): Promise<ClientResult<StoryMembershipTransportReceipt>> {
    const identity = currentCommandIdentity(command);
    const scope = { ...identity, ...origin };
    validateMembershipCommand(command, scope, "story.membership.remove");
    let response: Response;
    try {
      response = await this.client.sendRecoverableCommand({
        method: "POST", path: `${sprintPath(scope)}/story-removals`, command,
      });
    } catch (error) {
      if (error instanceof RequestTransportError) return { kind: "transportFailure", error: error.transportError };
      throw error;
    }
    try {
      assertCurrentIdentity(identity);
    } catch (error) {
      return { kind: "transportFailure", error };
    }
    if (!response.ok) {
      try {
        const body = await response.text();
        assertCurrentIdentity(identity);
        return { kind: "httpFailure", status: response.status, body };
      } catch (error) {
        return { kind: "transportFailure", error };
      }
    }
    try {
      const data = parseMembershipReceipt(await response.json(), command, origin);
      assertCurrentIdentity(identity);
      return { kind: "success", status: response.status, data };
    } catch (error) {
      return { kind: "transportFailure", error };
    }
  }

  async readMembershipOutcome(
    command: RecoverableCommandBrowserValue,
    origin: MembershipOrigin,
  ): Promise<ClientResult<OperationOutcomeTransportResponse>> {
    const identity = currentCommandIdentity(command);
    validateMembershipCommand(command, { ...identity, ...origin });
    // The digest pattern was checked by validateCommand.
    const digest = command.intentDigest as `sha256=${string}`;
    const headers: OperationRecoveryTransportHeaders = {
      "X-Operation-Intent-Digest": digest,
    };
    const path =
      `/api/workspaces/${encodeURIComponent(command.workspaceId)}` +
      `/operation-outcomes/${encodeURIComponent(command.operationKind)}` +
      `/${encodeURIComponent(command.operationId)}`;

    let response: Response;
    try {
      response = await this.response(
        new Request(url(path), { method: "GET", headers: { ...headers } }),
      );
    } catch (error) {
      return { kind: "transportFailure", error };
    }
    if (!response.ok) {
      try {
        const body = await response.text();
        assertCurrentIdentity(identity);
        return { kind: "httpFailure", status: response.status, body };
      } catch (error) {
        return { kind: "transportFailure", error };
      }
    }

    try {
      const raw: unknown = await response.json();
      const data = parseMembershipOutcome(raw, command, origin);
      assertCurrentIdentity(identity);
      return { kind: "success", status: response.status, data };
    } catch (error) {
      return { kind: "transportFailure", error };
    }
  }
}

/*  */
