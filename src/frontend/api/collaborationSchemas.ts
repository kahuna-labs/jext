import type { JsonValue } from "../models/serverCategories";

export interface TaskDeliveryTransportPathParams {
  workspace_id: string;
  project_id: string;
  sprint_id: string;
  task_id: string;
}

export type WorkDiscussionTransportContext =
  | { productId: string; projectId?: never; sprintId?: never }
  | { productId?: never; projectId: string; sprintId: string };

export interface WorkCommentTransportRequest {
  body: string;
  flag: "review" | null;
  // Revision of the selected Epic or Task. A Task revision also covers its
  // current workflow state; the server rereads it before accepting a Review.
  revision: number;
  context: WorkDiscussionTransportContext;
}

export interface WorkMessageTransportResponse {
  id: string;
  ownerType: "epic" | "task";
  ownerId: string;
  authorId: string;
  body: string;
  flag: "blocker" | "reassignment" | "review" | null;
  createdAtUtc: string;
}

export interface TaskActivityTransportResponse {
  id: string;
  objectType: "task";
  objectId: string;
  actorId: string;
  action: string;
  before: Record<string, JsonValue> | null;
  after: Record<string, JsonValue> | null;
  recordedAtUtc: string;
}

export interface TaskRevisionTransportRequest {
  revision: number;
}

export interface TaskBlockerTransportRequest {
  revision: number;
  reason: string;
}

/** Match Python's whitespace handling for a required blocker reason. */
export function isNonblankBlockerReason(reason: unknown): reason is string {
  return typeof reason === "string" && !/^[\p{White_Space}\u001c-\u001f]*$/u.test(reason);
}

export interface TaskBlockerTransportResponse {
  taskId: string;
  blocked: boolean;
  // A committed Set or Resolve advances the submitted Task revision by one.
  revision: number;
}

export interface TaskBlockerSetTransportResponse extends TaskBlockerTransportResponse {
  blockerMessage: WorkMessageTransportResponse;
  activity: TaskActivityTransportResponse;
}

export interface ContributorHandoffTransportRequest {
  recipientId: string;
  reason: string;
  revision: number;
}

export type HandoffResponseTransportRequest =
  | { response: "accept"; revision: number }
  | { response: "refuse"; revision: number };

export interface ManagedTaskOwnerTransportRequest {
  recipientId: string;
  revision: number;
}

export interface TaskOwnershipTransportResponse {
  taskId: string;
  ownerId: string | null;
  reassignmentPending: boolean;
  reassignmentOriginalOwnerId: string | null;
  // A committed handoff, response or managed change advances it by one.
  revision: number;
}

export interface TaskHandoffTransportResponse extends TaskOwnershipTransportResponse {
  reassignmentMessage: WorkMessageTransportResponse;
  activity: TaskActivityTransportResponse;
}
