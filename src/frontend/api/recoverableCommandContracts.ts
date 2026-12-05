import type {
  OperationOutcomeTransportResponse,
  SecurityConfirmationTransportEnvelope,
  SecurityConfirmationTransportReceipt,
  OperationRecoveryTransportHeaders,
  ProposalCommandTransportReceipt,
  RecoverableMutationTransportHeaders,
  SprintCommandTransportReceipt,
  StoryMembershipTransportReceipt,
  TaskExecutionTransportReceipt,
} from "./operationSchemas";
import type { TaskDeliveryTransportPathParams } from "./collaborationSchemas";
import type { BrowserJsonValue, TaskWorkflowBrowserCategory } from "../models/browserCategories";

// Scope values correlate the command to the admitted actor and route; they do
// not confer authority. Proposal source and destination belong in the intent.
export type WorkspaceCommandScope = Readonly<{ actorId: string; workspaceId: string }>;

export type ExpectedRevision<ResourceType extends string> = Readonly<{
  resourceType: ResourceType;
  resourceId: string;
  revision: number;
}>;

type CommandEnvelope<Kind extends string, Scope, Intent, Revision> = Readonly<{
  version: 1;
  operationKind: Kind;
  scope: Scope;
  intent: Intent;
  expectedRevisions: readonly [Revision, ...Revision[]];
}>;

export type ProposalExpectedRevision = ExpectedRevision<
  "story" | "epic" | "story_proposal" | "sprint"
>;

export type ProposalStoryCreateIntent = Readonly<{
  productId: string;
  storyId: string;
  destinationProjectId: string;
  destinationSprintId: string;
}>;

export type ProposalStoryMoveIntent = ProposalStoryCreateIntent & Readonly<{
  formerProposalId: string;
  formerSprintId: string;
}>;

export type ProposalStoryRemovalIntent = Readonly<{
  productId: string;
  storyId: string;
  formerProposalId: string;
  formerSprintId: string;
}>;

export type ProposalAffectedStory = Readonly<{
  storyId: string;
  storyRevision: number;
}> & (
  | Readonly<{ formerProposalId: null; formerProposalRevision: null; formerSprintId: null }>
  | Readonly<{ formerProposalId: string; formerProposalRevision: number; formerSprintId: string }>
);

export type ProposalEpicHandoffIntent = Readonly<{
  productId: string;
  epicId: string;
  destinationProjectId: string;
  destinationSprintId: string;
  // Complete, nonempty and ordered. Snapshot revisions match expectedRevisions.
  affectedStories: readonly [ProposalAffectedStory, ...ProposalAffectedStory[]];
}>;

// Create: story + destination sprint; move: those + former story_proposal;
// removal: story + former story_proposal; Epic: epic + destination sprint
// + every affected story and its existing story_proposal. IDs are record IDs.
export type ProposalCommandEnvelope =
  | CommandEnvelope<"proposal.story.create", WorkspaceCommandScope, ProposalStoryCreateIntent, ProposalExpectedRevision>
  | CommandEnvelope<"proposal.story.move", WorkspaceCommandScope, ProposalStoryMoveIntent, ProposalExpectedRevision>
  | CommandEnvelope<"proposal.story.remove", WorkspaceCommandScope, ProposalStoryRemovalIntent, ProposalExpectedRevision>
  | CommandEnvelope<"proposal.epic.handoff", WorkspaceCommandScope, ProposalEpicHandoffIntent, ProposalExpectedRevision>;

/** A receipt is evidence only when it matches this operation's retained intent. */
export function proposalReceiptMatchesIntent(
  envelope: ProposalCommandEnvelope,
  operationId: string,
  receipt: ProposalCommandTransportReceipt,
): boolean {
  if (!operationId || receipt.operationId !== operationId ||
      !envelope.scope.actorId || !envelope.scope.workspaceId || !envelope.intent.productId) return false;
  const revisions = new Map<string, number>();
  for (const revision of envelope.expectedRevisions) {
    const key = JSON.stringify([revision.resourceType, revision.resourceId]);
    if (revisions.has(key) || !Number.isSafeInteger(revision.revision) || revision.revision < 0) return false;
    revisions.set(key, revision.revision);
  }
  const revisionOf = (type: string, id: string) => revisions.get(JSON.stringify([type, id]));
  if (envelope.operationKind === "proposal.epic.handoff" &&
      (!envelope.intent.epicId || revisionOf("epic", envelope.intent.epicId) === undefined)) return false;
  if (envelope.operationKind !== "proposal.story.remove" &&
      (!envelope.intent.destinationProjectId || !envelope.intent.destinationSprintId ||
        revisionOf("sprint", envelope.intent.destinationSprintId) === undefined)) return false;
  if (envelope.operationKind === "proposal.epic.handoff" &&
      !envelope.intent.affectedStories.every((story) =>
        revisionOf("story", story.storyId) === story.storyRevision &&
        (story.formerProposalId === null
          ? story.formerProposalRevision === null && story.formerSprintId === null
          : story.formerSprintId !== null && story.formerProposalRevision !== null &&
            revisionOf("story_proposal", story.formerProposalId) === story.formerProposalRevision))) return false;
  const expected = envelope.operationKind === "proposal.epic.handoff"
    ? envelope.intent.affectedStories
    : [{
        storyId: envelope.intent.storyId,
        formerProposalId: envelope.operationKind === "proposal.story.create" ? null : envelope.intent.formerProposalId,
        formerSprintId: envelope.operationKind === "proposal.story.create" ? null : envelope.intent.formerSprintId,
      }];
  if (expected.length === 0 || receipt.stories.length !== expected.length) return false;
  const byStory = new Map(receipt.stories.map((story) => [story.storyId, story]));
  if (byStory.size !== expected.length || new Set(expected.map((story) => story.storyId)).size !== expected.length) return false;
  return expected.every((origin) => {
    const result = byStory.get(origin.storyId);
    if (!origin.storyId || result === undefined || result.formerSprintId !== origin.formerSprintId ||
        (origin.formerProposalId !== null && (!origin.formerProposalId || !origin.formerSprintId)) ||
        revisionOf("story", origin.storyId) === undefined ||
        !Number.isSafeInteger(result.revision) || result.revision < 0) return false;
    const formerRevision = origin.formerProposalId === null ? undefined :
      revisionOf("story_proposal", origin.formerProposalId);
    if (origin.formerProposalId !== null && formerRevision === undefined) return false;
    if (envelope.operationKind === "proposal.story.remove") {
      return result.proposalId === null && result.sprintId === null &&
        result.revision === formerRevision;
    }
    return typeof result.proposalId === "string" && result.proposalId.length > 0 &&
      (origin.formerProposalId === null || result.proposalId === origin.formerProposalId) &&
      (formerRevision === undefined || result.revision === formerRevision + 1) &&
      result.sprintId === envelope.intent.destinationSprintId;
  });
}

export type TaskExecutionScope = WorkspaceCommandScope & Readonly<{
  projectId: string;
  sprintId: string;
  taskId: string;
}>;

// Each present field requires its own current action/field decision. Omission
// preserves the field; neither field accepts null. The server checks the
// combined result and permitted workflow transitions.
export type TaskExecutionIntent =
  | Readonly<{ workflowStatus: TaskWorkflowBrowserCategory; completionPercentage?: number }>
  | Readonly<{ workflowStatus?: TaskWorkflowBrowserCategory; completionPercentage: number }>;

export type TaskExecutionExpectedRevisions =
  | readonly [ExpectedRevision<"task">, ExpectedRevision<"project_workflow">]
  | readonly [ExpectedRevision<"project_workflow">, ExpectedRevision<"task">];

export type TaskExecutionCommandEnvelope = Readonly<{
  version: 1;
  operationKind: "task.execution";
  scope: TaskExecutionScope;
  intent: TaskExecutionIntent;
  expectedRevisions: TaskExecutionExpectedRevisions;
}>;

export const taskExecutionCommandMapping = {
  scopeKeys: {
    actorId: "actorId", workspaceId: "workspaceId", projectId: "projectId",
    sprintId: "sprintId", taskId: "taskId",
  },
  intentKeys: { workflowStatus: "workflowStatus", completionPercentage: "completionPercentage" },
  taskRevisionResource(path: TaskDeliveryTransportPathParams) {
    return { resourceType: "task", resourceId: path.task_id } as const;
  },
  workflowRevisionResource(path: TaskDeliveryTransportPathParams) {
    return { resourceType: "project_workflow", resourceId: path.project_id } as const;
  },
} as const;

export type ProjectCommandScope = WorkspaceCommandScope & Readonly<{ projectId: string }>;
export type SprintCommandScope = ProjectCommandScope & Readonly<{ sprintId: string }>;
export type SprintCreateIntent = Readonly<{
  teamId: string;
  name: string;
  goal: string;
  startDate: string;
  endDate: string;
}>;
type SprintEditFields = Readonly<{ name: string; goal: string; startDate: string; endDate: string }>;
// At least one field is supplied; omission leaves that field unchanged.
export type SprintEditIntent = {
  [Key in keyof SprintEditFields]: Pick<SprintEditFields, Key> & Partial<Omit<SprintEditFields, Key>>
}[keyof SprintEditFields];
export type SprintTransitionIntent = Readonly<{ targetState: "planned" | "active" | "completed" | "cancelled" }>;
export type SprintCapacityIntent = Readonly<{ pointCapacity: number }>;
export type SprintCreateEnvelope = CommandEnvelope<
  "sprint.create", ProjectCommandScope, SprintCreateIntent, ExpectedRevision<"project">
>;
export type SprintEditEnvelope = CommandEnvelope<
  "sprint.edit", SprintCommandScope, SprintEditIntent, ExpectedRevision<"sprint">
>;
export type SprintTransitionEnvelope = CommandEnvelope<
  "sprint.transition", SprintCommandScope, SprintTransitionIntent, ExpectedRevision<"sprint">
>;
export type SprintCapacityEnvelope = CommandEnvelope<
  "sprint.capacity", SprintCommandScope, SprintCapacityIntent, ExpectedRevision<"sprint">
>;
// Create requires the path Project association revision. Edit, transition and
// capacity require the path Sprint revision. Team is the captured Project Team,
// not an independent selection; the server rechecks it and all authority.
export type SprintCommandEnvelope = SprintCreateEnvelope | SprintEditEnvelope |
  SprintTransitionEnvelope | SprintCapacityEnvelope;

// The route supplies Project and Sprint; the Story is the intent, not a path
// parameter. Membership revision IDs use JSON.stringify([sprintId, workId]).
export { membershipRevisionResourceId } from "../models/serverOperations";
export type StoryMembershipIntent = Readonly<{ storyId: string }>;
export type StoryMembershipExpectedRevision = ExpectedRevision<
  "story" | "sprint" | "task" | "story_proposal" |
  "sprint_story_membership" | "sprint_task_membership"
>;
// Proposed until the delivery controller adopts these operation kinds.
// Admission captures the Story and destination Sprint revisions. Removal
// captures the applicable revisions. Any membership resource identifies its
// Sprint/Story or Sprint/Task pair; the server rechecks children and effects.
export type StoryAdmissionEnvelope = CommandEnvelope<
  "story.membership.admit", SprintCommandScope, StoryMembershipIntent, StoryMembershipExpectedRevision
>;
export type StoryRemovalEnvelope = CommandEnvelope<
  "story.membership.remove", SprintCommandScope, StoryMembershipIntent, StoryMembershipExpectedRevision
>;
export type StoryMembershipCommandEnvelope = StoryAdmissionEnvelope | StoryRemovalEnvelope;

// Route families are separate from route matching and never grant authority.
export const recoverableOperationKindsByRoute = {
  proposal: ["proposal.story.create", "proposal.story.move", "proposal.story.remove", "proposal.epic.handoff"],
  sprintCreate: ["sprint.create"],
  sprintEdit: ["sprint.edit"],
  sprintTransition: ["sprint.transition"],
  sprintPointCapacity: ["sprint.capacity"],
  storyAdmission: ["story.membership.admit"],
  storyRemoval: ["story.membership.remove"],
  taskExecution: ["task.execution"],
  securityConfirmation: ["security.review.confirm"],
} as const;

/** Validate only declared calendar-date fields; omitted edit fields stay omitted. */
export function validateCanonicalIntentDates(
  operationKind: string,
  intent: Readonly<Record<string, BrowserJsonValue>>,
): void {
  if (operationKind !== "sprint.create" && operationKind !== "sprint.edit") return;
  for (const field of ["startDate", "endDate"] as const) {
    if (!Object.prototype.hasOwnProperty.call(intent, field)) {
      if (operationKind === "sprint.create") throw new TypeError(`Missing ${field}`);
      continue;
    }
    const value = intent[field];
    if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000-")) {
      throw new TypeError(`Invalid canonical ${field}`);
    }
    const date = new Date(`${value}T00:00:00.000Z`);
    if (Number.isNaN(date.getTime()) || date.toISOString().slice(0, 10) !== value) {
      throw new TypeError(`Invalid calendar ${field}`);
    }
  }
}

export interface SecurityConfirmationHttpTransportContract {
  method: "POST";
  path: "/api/workspaces/{workspace_id}/security/reviews/{review_id}/confirm";
  pathParams: { workspace_id: string; review_id: string };
  queryParams: Record<string, never>;
  headers: RecoverableMutationTransportHeaders;
  requestBody: SecurityConfirmationTransportEnvelope;
  responseBody: SecurityConfirmationTransportReceipt;
}

export interface ProposalCommandHttpTransportContract {
  method: "POST";
  path: "/api/workspaces/{workspace_id}/planning/proposal-commands";
  pathParams: { workspace_id: string };
  queryParams: {};
  headers: RecoverableMutationTransportHeaders;
  requestBody: ProposalCommandEnvelope;
  responseBody: ProposalCommandTransportReceipt;
}

export interface GenericOperationRecoveryHttpTransportContract {
  method: "GET";
  path: "/api/workspaces/{workspace_id}/operation-outcomes/{operation_kind}/{operation_id}";
  pathParams: {
    workspace_id: string;
    operation_kind: string;
    operation_id: string;
  };
  queryParams: {};
  headers: OperationRecoveryTransportHeaders;
  requestBody: null;
  responseBody: OperationOutcomeTransportResponse;
}

export type SprintCommandHttpTransportContract =
  | {
      method: "POST";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints";
      pathParams: { workspace_id: string; project_id: string };
      queryParams: {};
      headers: RecoverableMutationTransportHeaders;
      requestBody: SprintCreateEnvelope;
      responseBody: Extract<SprintCommandTransportReceipt, { kind: "create" }>;
    }
  | {
      method: "PATCH";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}";
      pathParams: {
        workspace_id: string;
        project_id: string;
        sprint_id: string;
      };
      queryParams: {};
      headers: RecoverableMutationTransportHeaders;
      requestBody: SprintEditEnvelope;
      responseBody: Extract<SprintCommandTransportReceipt, { kind: "edit" }>;
    }
  | {
      method: "POST";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/transitions";
      pathParams: {
        workspace_id: string;
        project_id: string;
        sprint_id: string;
      };
      queryParams: {};
      headers: RecoverableMutationTransportHeaders;
      requestBody: SprintTransitionEnvelope;
      responseBody: Extract<SprintCommandTransportReceipt, { kind: "transition" }>;
    }
  | {
      method: "PUT";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/point-capacity";
      pathParams: {
        workspace_id: string;
        project_id: string;
        sprint_id: string;
      };
      queryParams: {};
      headers: RecoverableMutationTransportHeaders;
      requestBody: SprintCapacityEnvelope;
      responseBody: Extract<SprintCommandTransportReceipt, { kind: "capacity" }>;
    };

export type StoryMembershipHttpTransportContract =
  | {
      method: "POST";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/story-admissions";
      pathParams: {
        workspace_id: string;
        project_id: string;
        sprint_id: string;
      };
      queryParams: {};
      headers: RecoverableMutationTransportHeaders;
      requestBody: StoryAdmissionEnvelope;
      responseBody: StoryMembershipTransportReceipt;
    }
  | {
      method: "POST";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/story-removals";
      pathParams: {
        workspace_id: string;
        project_id: string;
        sprint_id: string;
      };
      queryParams: {};
      headers: RecoverableMutationTransportHeaders;
      requestBody: StoryRemovalEnvelope;
      responseBody: StoryMembershipTransportReceipt;
    };

export type TaskExecutionHttpTransportContract =
  | {
      method: "POST";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/tasks/{task_id}/execution";
      pathParams: {
        workspace_id: string;
        project_id: string;
        sprint_id: string;
        task_id: string;
      };
      queryParams: {};
      headers: RecoverableMutationTransportHeaders;
      requestBody: TaskExecutionCommandEnvelope;
      responseBody: TaskExecutionTransportReceipt;
    }
  | {
      method: "GET";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/tasks/{task_id}/execution-outcomes/{operation_id}";
      pathParams: {
        workspace_id: string;
        project_id: string;
        sprint_id: string;
        task_id: string;
        operation_id: string;
      };
      queryParams: {};
      headers: OperationRecoveryTransportHeaders;
      requestBody: null;
      responseBody: OperationOutcomeTransportResponse;
    };
