import type { BrowserJsonValue } from "../models/browserTypes";

export type RecoverableCommandBrowserValue = Readonly<{
  actorId: string;
  workspaceId: string;
  operationKind: string;
  operationId: string;
  envelope: Readonly<{
    version: 1;
    operationKind: string;
    scope: Readonly<Record<string, BrowserJsonValue>>;
    intent: Readonly<Record<string, BrowserJsonValue>>;
    expectedRevisions: readonly Readonly<{
      resourceType: string;
      resourceId: string;
      revision: number;
    }>[];
  }>;
  intentDigest: string;
}>;

export type RecoverableOperationBrowserState = Readonly<{
  command: RecoverableCommandBrowserValue;
  phase: "pending" | "confirmed" | "rejected" | "failed" | "uncertain";
  receipt: Readonly<Record<string, BrowserJsonValue>> | null;
}>;

// Pending or uncertain operations guard each affected Story.
export type StoryProposalCoordinationBrowserLedger = Readonly<{
  entries: readonly Readonly<{
    workspaceId: string;
    storyId: string;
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
