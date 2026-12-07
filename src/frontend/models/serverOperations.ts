import type { JsonValue } from "./serverCategories";

export type ExpectedResourceRevisionServerValue = Readonly<{
  resource_type: string;
  resource_id: string;
  revision: number;
}>;

// These types address sprint_stories and sprint_tasks rows respectively.
// The ID is the compact JSON array [sprintId, storyId/taskId], in that order.
export const SPRINT_STORY_MEMBERSHIP_RESOURCE_TYPE = "sprint_story_membership";
export const SPRINT_TASK_MEMBERSHIP_RESOURCE_TYPE = "sprint_task_membership";

export function membershipRevisionResourceId(sprintId: string, workId: string): string {
  return JSON.stringify([sprintId, workId]);
}

// Preserve array order and omitted versus null values. Duplicate revision
// resources and reuse of an operation identity for different intent are invalid.
export type RecoverableCommandEnvelopeServerValue = Readonly<{
  version: 1;
  operation_kind: string;
  scope: Record<string, JsonValue>;
  intent: Record<string, JsonValue>;
  expected_revisions: readonly ExpectedResourceRevisionServerValue[];
}>;

// Identity is (workspace_id, actor_id, operation_kind, operation_id).
// Absence of a matching outcome does not prove failure.
export type RecoverableOperationOutcomeServerRecord = Readonly<{
  workspace_id: string;
  actor_id: string;
  operation_kind: string;
  operation_id: string;
  intent_digest: string;
  state: "confirmed" | "rejected";
  receipt: Record<string, JsonValue> | null;
  revision: number;
  task_project_id: string | null;
  task_sprint_id: string | null;
  task_id: string | null;
}>;

// An authorized invalidation hint, not a domain record or receipt.
export type CommittedInvalidationCueServerRecord = Readonly<{
  sequence: number;
  workspace_id: string;
  scope: Record<string, JsonValue>;
  kind: string;
}>;
