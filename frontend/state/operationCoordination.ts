import type {
  BrowserJsonValue,
  ProductHorizonBrowserCategory,
  TaskWorkflowBrowserCategory,
} from "../models/browserCategories";
import type {
  ProposalCommandEnvelope,
  SprintCommandEnvelope,
  StoryMembershipCommandEnvelope,
  TaskExecutionCommandEnvelope,
} from "../api/recoverableCommandContracts";
import type { SecurityConfirmationTransportEnvelope } from "../api/operationSchemas";

export type RecoverableCommandEnvelope =
  | ProposalCommandEnvelope
  | SprintCommandEnvelope
  | StoryMembershipCommandEnvelope
  | TaskExecutionCommandEnvelope
  | SecurityConfirmationTransportEnvelope;

type PathScopeKey = "projectId" | "sprintId" | "taskId" | "reviewId";
type RouteScopedEnvelope<Envelope extends RecoverableCommandEnvelope> =
  Omit<Envelope, "scope"> & Readonly<{
    scope: Envelope["scope"] & Readonly<{
      [Key in Exclude<PathScopeKey, keyof Envelope["scope"]>]?: never;
    }>;
  }>;

// The operation kind selects the published intent, revision resources and
// path scope. The outer identity and scope must still be matched to the
// authenticated actor and route at runtime; these values grant no authority.
// The original envelope, including array order and omitted versus null fields,
// is retained for its digest. Proposal receipt matching is defined by
// proposalReceiptMatchesIntent in recoverableCommandContracts.
export type RecoverableCommandBrowserValue<
  Envelope extends RecoverableCommandEnvelope = RecoverableCommandEnvelope,
> = Envelope extends RecoverableCommandEnvelope
  ? Readonly<{
      actorId: string;
      workspaceId: string;
      operationKind: Envelope["operationKind"];
      operationId: string;
      envelope: RouteScopedEnvelope<Envelope>;
      intentDigest: string;
    }>
  : never;

// Uncertain operations retain their identity, envelope and digest until a
// matching authoritative outcome resolves them.
export type RecoverableOperationBrowserState = Readonly<{
  command: RecoverableCommandBrowserValue;
  phase: "pending" | "confirmed" | "rejected" | "failed" | "uncertain";
  receipt: Readonly<Record<string, BrowserJsonValue>> | null;
}>;

// Pending or uncertain operations guard every affected Story, including every
// Story affected by an Epic operation.
export type StoryProposalCoordinationBrowserLedger = Readonly<{
  entries: readonly Readonly<{
    workspaceId: string;
    storyId: string;
    operation: RecoverableOperationBrowserState;
  }>[];
}>;

// An unrelated refresh or invalidation cue does not clear uncertainty.
export type TaskExecutionCoordinationBrowserLedger = Readonly<{
  entries: readonly Readonly<{
    workspaceId: string;
    projectId: string;
    sprintId: string;
    taskId: string;
    operation: RecoverableOperationBrowserState;
  }>[];
}>;

// Admission and removal share the Story/Sprint guard.
export type StorySprintMembershipCoordinationBrowserLedger = Readonly<{
  entries: readonly Readonly<{
    workspaceId: string;
    projectId: string;
    sprintId: string;
    storyId: string;
    operation: RecoverableOperationBrowserState;
  }>[];
}>;

// The edit dialog and date handles share the per-Sprint guard.
export type SprintEditCoordinationBrowserLedger = Readonly<{
  entries: readonly Readonly<{
    workspaceId: string;
    projectId: string;
    sprintId: string;
    operation: RecoverableOperationBrowserState;
  }>[];
}>;

// Later moves use confirmed revisions; provisional placement is not
// confirmation. A null beforeObjectId appends to the destination.
export type ProductPlacementQueueBrowserLedger = Readonly<{
  workspaceId: string;
  productId: string;
  pendingMoves: readonly Readonly<{
    objectIds: readonly string[];
    destinationParentId: string;
    horizon: ProductHorizonBrowserCategory;
    beforeObjectId: string | null;
    expectedRevisions: readonly Readonly<{
      objectId: string;
      revision: number;
    }>[];
  }>[];
  editingPausedForStaleView: boolean;
}>;

// Blocker and handoff-response guards are shared across Board and popup;
// their guard families remain independent.
export type TaskCollaborationGuardsBrowserLedger = Readonly<{
  entries: readonly Readonly<{
    workspaceId: string;
    projectId: string;
    sprintId: string;
    taskId: string;
    blockerPending: boolean;
    handoffPending: boolean;
    handoffResponsePending: boolean;
    managedOwnerPending: boolean;
  }>[];
}>;

// At most one save is in flight per personal context. Queued toggles advance
// only from a confirmed revision and do not change shared Task data.
export type PersonalArrangementSaveBrowserLedger = Readonly<{
  workspaceId: string;
  accountId: string;
  personalContext: string;
  confirmedRevision: number | null;
  savePending: boolean;
  queuedCollapsedColumns: readonly TaskWorkflowBrowserCategory[] | null;
  automaticSavesStopped: boolean;
}>;
