import type {
  OperationOutcomeTransportResponse as CanonicalOperationOutcomeTransportResponse,
} from "./operationSchemas";

export interface RecoverableMutationTransportHeaders {
  "X-CSRF-Token": string;
  "Idempotency-Key": string;
}

export interface OperationRecoveryTransportHeaders {
  "X-Operation-Intent-Digest": `sha256=${string}`;
}

export interface ProposalCommandTransportReceipt {
  operationId: string;
  stories: readonly Readonly<{
    storyId: string;
    proposalId: string | null;
    sprintId: string | null;
    formerSprintId: string | null;
    revision: number;
  }>[];
}

export interface StoryMembershipTransportReceipt {
  operationId: string;
  sprintId: string;
  storyId: string;
  taskIds: readonly string[];
  storyMembershipRevision: number;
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

export type OperationOutcomeTransportResponse = CanonicalOperationOutcomeTransportResponse;
