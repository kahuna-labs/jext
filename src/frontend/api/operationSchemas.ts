import type {
  BrowserJsonValue,
  SprintLifecycleBrowserCategory,
  TaskWorkflowBrowserCategory,
} from "../models/browserCategories";

export interface RecoverableMutationTransportHeaders {
  // The server derives the intent digest from the envelope, not a mutation header.
  "X-CSRF-Token": string;
  "Idempotency-Key": string;
}

export interface OperationRecoveryTransportHeaders {
  // The original digest is supplied only for an authorized outcome read.
  "X-Operation-Intent-Digest": `sha256=${string}`;
}

export interface ProposalCommandTransportReceipt {
  operationId: string;
  stories: readonly Readonly<{
    storyId: string;
    proposalId: string | null;
    sprintId: string | null;
    // Null means there was no former proposal; it does not mean unknown.
    formerSprintId: string | null;
    // On removal this is the deleted proposal's last revision.
    revision: number;
  }>[];
}

interface SprintReceiptBase {
  operationId: string;
  sprintId: string;
  projectId: string;
  revision: number;
  state: SprintLifecycleBrowserCategory;
}

type SprintDateInterval = Readonly<{ startDate: string; endDate: string }>;

export type SprintCommandTransportReceipt = SprintReceiptBase & (
  | Readonly<{ kind: "create"; teamId: string; startDate: string; endDate: string }>
  | Readonly<{
      kind: "edit";
      changedFields: Readonly<Partial<Record<"name" | "goal" | "startDate" | "endDate", string>>>;
      previousInterval: SprintDateInterval;
      currentInterval: SprintDateInterval;
    }>
  | Readonly<{
      kind: "transition";
      previousState: SprintLifecycleBrowserCategory;
      lifecycleEvent: Readonly<{ actorId: string; recordedAtUtc: string }>;
      // Start has a frozen baseline; other transitions have none.
      baseline: Readonly<{ baselineId: string; capturedAtUtc: string }> | null;
    }>
  | Readonly<{ kind: "capacity"; pointCapacity: number }>
);

export interface StoryMembershipTransportReceipt {
  operationId: string;
  sprintId: string;
  storyId: string;
  taskIds: readonly string[];
  storyMembershipRevision: number;
  // In the same order as taskIds.
  taskMemberships: readonly Readonly<{ taskId: string; revision: number }>[];
  proposalEffect: Readonly<{
    proposalId: string;
    formerSprintId: string | null;
    sprintId: string | null;
    revision: number;
  }> | null;
  clearedAssignments: readonly Readonly<{ taskId: string; previousOwnerId: string; taskRevision: number }>[];
  scopeEventIds: readonly string[];
}

export interface TaskExecutionTransportReceipt {
  operationId: string;
  projectId: string;
  sprintId: string;
  taskId: string;
  workflowStatus: TaskWorkflowBrowserCategory;
  completionPercentage: number;
  completed: boolean;
  revision: number;
}

type SecurityScope = Readonly<{
  kind: "workspace" | "project" | "team" | "item";
  resourceId: string;
}>;

export type SecurityConfirmationTransportEnvelope = Readonly<{
  version: 1;
  operationKind: "security.review.confirm";
  scope: Readonly<{ actorId: string; workspaceId: string; reviewId: string }>;
  intent: Readonly<Record<string, BrowserJsonValue>>;
  expectedRevisions: readonly Readonly<{
    resourceType: string;
    resourceId: string;
    revision: number;
  }>[];
}>;

export interface SecurityConfirmationTransportReceipt {
  operationId: string;
  reviewId: string;
  change:
    | Readonly<{ kind: "role"; roleId: string; scope: SecurityScope; revision: number }>
    | Readonly<{
        kind: "binding";
        roleId: string;
        principalKind: "account" | "security_group";
        principalId: string;
        scope: SecurityScope;
      }>
    | Readonly<{ kind: "policy"; policyId: string; scope: SecurityScope; revision: number }>;
  auditEventId: string;
}

type OperationOutcomeReceipt =
  | ProposalCommandTransportReceipt
  | SprintCommandTransportReceipt
  | StoryMembershipTransportReceipt
  | TaskExecutionTransportReceipt
  | SecurityConfirmationTransportReceipt;

interface OperationOutcomeIdentity {
  operationKind: string;
  operationId: string;
  intentDigest: string;
}

// Both wire states are terminal. Confirmation requires the committed receipt;
// rejection records that no domain effects committed and carries no receipt. Callers
// must still validate the original operation identity, digest, receipt variant
// and scope before settling a guard. Missing, denied, malformed or unavailable
// outcomes are not wire states and leave the operation unresolved.
export type OperationOutcomeTransportResponse = OperationOutcomeIdentity & (
  | Readonly<{ state: "confirmed"; receipt: OperationOutcomeReceipt }>
  | Readonly<{ state: "rejected"; receipt: null }>
);
