import { SharedApiClient } from "./SharedApiClient";
import { RequestTransportError } from "./ApiResponseOutcomeInterpreter";
import { isNonblankBlockerReason } from "./collaborationSchemas";
import type { CanonicalDiscussionBrowserProjection } from "../models/browserProjections";
import type { BrowserJsonValue } from "../models/browserCategories";
import type {
  TaskRecipientChoicesTransportQuery,
  TaskRecipientChoicesTransportResponse,
} from "./collaborationContracts";
import type {
  ContributorHandoffTransportRequest,
  HandoffResponseTransportRequest,
  ManagedTaskOwnerTransportRequest,
  TaskBlockerTransportRequest,
  TaskBlockerTransportResponse,
  TaskBlockerSetTransportResponse,
  TaskDeliveryTransportPathParams,
  TaskHandoffTransportResponse,
  TaskOwnershipTransportResponse,
  TaskRevisionTransportRequest,
  WorkCommentTransportRequest,
  WorkMessageTransportResponse,
} from "./collaborationSchemas";

export type WorkDiscussionScope = Readonly<{
  actorId: string;
  workspaceId: string;
  ownerType: CanonicalDiscussionBrowserProjection["ownerType"];
  ownerId: string;
  productId?: string;
  projectId?: string;
  sprintId?: string;
}>;

export type TaskDeliveryScope = Readonly<TaskDeliveryTransportPathParams>;
export type TaskRecipientScope = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  projectId: string;
  sprintId: string;
  taskId: string;
  taskRevision: number;
}>;

export type CollaborationTransportOutcome<T> =
  | Readonly<{ kind: "response"; response: Response; data: T | null }>
  | Readonly<{ kind: "transportFailure"; error: unknown }>;

class CollaborationReadError extends Error {
  constructor(readonly response: Response) {
    super(`Collaboration read failed with HTTP ${response.status}`);
  }

  get status(): number { return this.response.status; }
}

function pathSegment(value: string): string {
  if (value === "" || value === "." || value === "..") {
    throw new TypeError("Invalid collaboration path segment");
  }
  return encodeURIComponent(value);
}

function discussionPath(scope: WorkDiscussionScope): string {
  if (scope.ownerType !== "epic" && scope.ownerType !== "task") {
    throw new TypeError("Discussion is available only for Epics and Tasks");
  }

  return `/api/workspaces/${pathSegment(scope.workspaceId)}/work/${scope.ownerType}/${pathSegment(scope.ownerId)}/discussion`;
}

function taskPath(scope: TaskDeliveryScope): string {
  return `/api/workspaces/${pathSegment(scope.workspace_id)}/projects/${pathSegment(scope.project_id)}/sprints/${pathSegment(scope.sprint_id)}/tasks/${pathSegment(scope.task_id)}`;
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

function isRevision(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isMessage(value: unknown): value is WorkMessageTransportResponse {
  return isRecord(value) && typeof value.id === "string" && value.id.length > 0 &&
    (value.ownerType === "epic" || value.ownerType === "task") &&
    typeof value.ownerId === "string" && value.ownerId.length > 0 &&
    typeof value.authorId === "string" && value.authorId.length > 0 &&
    typeof value.body === "string" &&
    (value.flag === null || value.flag === "blocker" || value.flag === "reassignment" || value.flag === "review") &&
    typeof value.createdAtUtc === "string" && value.createdAtUtc.length > 0;
}

function isActivity(value: unknown): boolean {
  return isRecord(value) && typeof value.id === "string" && value.id.length > 0 &&
    value.objectType === "task" && typeof value.objectId === "string" &&
    typeof value.actorId === "string" && typeof value.action === "string" &&
    (value.before === null || (isRecord(value.before) && isJsonValue(value.before))) &&
    (value.after === null || (isRecord(value.after) && isJsonValue(value.after))) &&
    typeof value.recordedAtUtc === "string";
}

function isBlocker(value: unknown): value is TaskBlockerTransportResponse {
  return isRecord(value) && typeof value.taskId === "string" &&
    typeof value.blocked === "boolean" && isRevision(value.revision);
}

function isBlockerSet(value: unknown): value is TaskBlockerSetTransportResponse {
  return isBlocker(value) && isRecord(value) &&
    isMessage(value.blockerMessage) && isActivity(value.activity);
}

function isOwnership(value: unknown): value is TaskOwnershipTransportResponse {
  return isRecord(value) && typeof value.taskId === "string" &&
    (value.ownerId === null || typeof value.ownerId === "string") &&
    typeof value.reassignmentPending === "boolean" &&
    (value.reassignmentOriginalOwnerId === null || typeof value.reassignmentOriginalOwnerId === "string") &&
    isRevision(value.revision);
}

function isHandoff(value: unknown): value is TaskHandoffTransportResponse {
  return isOwnership(value) && isRecord(value) &&
    isMessage(value.reassignmentMessage) && isActivity(value.activity);
}

function isDiscussion(value: unknown, scope: WorkDiscussionScope): value is CanonicalDiscussionBrowserProjection {
  if (!isRecord(value) || value.actorId !== scope.actorId ||
      value.workspaceId !== scope.workspaceId || value.ownerType !== scope.ownerType ||
      value.ownerId !== scope.ownerId || !Array.isArray(value.messages)) return false;

  const control = value.postingControl;
  if (control !== null && (!isRecord(control) ||
      typeof control.actorId !== "string" || typeof control.workspaceId !== "string" ||
      typeof control.resourceId !== "string" || typeof control.action !== "string" ||
      (control.field !== null && typeof control.field !== "string") ||
      (control.relationship !== null && typeof control.relationship !== "string") ||
      (control.decision !== "allowed" && control.decision !== "denied" && control.decision !== "unavailable") ||
      (control.resourceRevision !== null && !isRevision(control.resourceRevision)) ||
      (control.workflowRevision !== null && !isRevision(control.workflowRevision)) ||
      !Array.isArray(control.permittedWorkflowDestinations) ||
      !control.permittedWorkflowDestinations.every((status: unknown) =>
        status === "backlog" || status === "in_progress" || status === "review" || status === "done"))) return false;

  return value.messages.every((message: unknown) => isRecord(message) &&
    typeof message.id === "string" && typeof message.authorId === "string" &&
    (message.authorUsername === null || typeof message.authorUsername === "string") &&
    typeof message.body === "string" &&
    (message.flag === null || message.flag === "blocker" || message.flag === "reassignment" || message.flag === "review") &&
    typeof message.createdAtUtc === "string");
}

function isRecipientChoices(
  value: unknown,
  scope: TaskRecipientScope,
): value is TaskRecipientChoicesTransportResponse {
  if (!isRecord(value) || value.actorId !== scope.actorId ||
      value.workspaceId !== scope.workspaceId || value.projectId !== scope.projectId ||
      value.sprintId !== scope.sprintId || value.taskId !== scope.taskId ||
      !isRevision(value.taskRevision) || value.taskRevision !== scope.taskRevision || !Array.isArray(value.recipients) ||
      (value.managerRouting !== undefined &&
        (!isRecord(value.managerRouting) || !isJsonValue(value.managerRouting)))) {
    return false;
  }
  const ids = new Set<string>();
  return value.recipients.every((recipient: unknown) => {
    if (!isRecord(recipient) || typeof recipient.accountId !== "string" ||
        recipient.accountId.trim() === "" || recipient.accountId !== recipient.accountId.trim() ||
        ids.has(recipient.accountId) ||
        (recipient.label !== null && typeof recipient.label !== "string") ||
        !isRevision(recipient.accountRevision)) return false;
    ids.add(recipient.accountId);
    return true;
  });
}

function jsonRequest(
  path: string,
  method: "POST" | "PUT" | "DELETE",
  body: object,
): Request {
  return new Request(new URL(path, window.location.origin), {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export class CollaborationInterface {
  constructor(private readonly client = new SharedApiClient()) {}

  async readEligibleRecipients(
    scope: TaskRecipientScope,
  ): Promise<TaskRecipientChoicesTransportResponse & Readonly<{ sessionId: string }>> {
    const origin = { ...scope };
    if (!this.client.isCurrentConfirmedContext(origin)) throw new Error("Task recipient session is unavailable");
    if ([origin.actorId, origin.sessionId, origin.workspaceId, origin.projectId, origin.sprintId, origin.taskId]
      .some((id) => id.trim() === "" || id !== id.trim()) || !isRevision(origin.taskRevision)) {
      throw new TypeError("A Task recipient read requires a complete scope");
    }
    const query: TaskRecipientChoicesTransportQuery = {
      project_id: origin.projectId,
      sprint_id: origin.sprintId,
      task_id: origin.taskId,
    };
    const url = new URL(
      `/api/workspaces/${pathSegment(origin.workspaceId)}/account-choices`,
      window.location.origin,
    );
    for (const [key, value] of Object.entries(query)) url.searchParams.set(key, value);
    const result = await this.read(new Request(url, { method: "GET" }));
    if (!this.client.isCurrentConfirmedContext(origin) || !isRecipientChoices(result, origin)) {
      throw new Error("Task recipient choices do not match their originating scope");
    }
    return { ...result, sessionId: origin.sessionId };
  }

  async readDiscussion(
    scope: WorkDiscussionScope,
  ): Promise<CanonicalDiscussionBrowserProjection> {
    const origin = { ...scope };
    if (!origin.actorId.trim() || !origin.workspaceId.trim() || !origin.ownerId.trim()) {
      throw new TypeError("A discussion requires an actor, workspace and owner");
    }
    const url = new URL(discussionPath(origin), window.location.origin);
    if (origin.projectId !== undefined || origin.sprintId !== undefined) {
      if (!origin.projectId?.trim() || !origin.sprintId?.trim() || origin.ownerType !== "task") {
        throw new TypeError("A delivery discussion requires a Task and Project/Sprint context");
      }
      url.searchParams.set("projectId", origin.projectId);
      url.searchParams.set("sprintId", origin.sprintId);
    } else if (origin.productId?.trim()) {
      url.searchParams.set("productId", origin.productId);
    } else {
      throw new TypeError("A discussion requires Product or delivery context");
    }
    const request = new Request(url, { method: "GET" });
    const result = await this.read(request);
    if (!isDiscussion(result, origin)) {
      throw new Error("The discussion result does not match its originating scope");
    }
    return result;
  }

  // 
  async comment(
    scope: WorkDiscussionScope,
    request: WorkCommentTransportRequest,
  ): Promise<WorkMessageTransportResponse> {
    const path = discussionPath(scope);
    const submitted = { body: request.body, flag: request.flag };
    if (request.body.trim().length === 0) {
      throw new TypeError("A comment body must not be blank");
    }
    if (scope.ownerType === "epic" && request.flag === "review") {
      throw new TypeError("A Review flag requires a Task in Review");
    }
    if (!Number.isSafeInteger(request.revision) || request.revision < 0) {
      throw new TypeError("A comment requires a current object revision");
    }
    const context = request.context;
    if (context.productId !== undefined) {
      if (
        !context.productId.trim() || context.projectId !== undefined ||
        context.sprintId !== undefined ||
        (scope.productId !== undefined && scope.productId !== context.productId) ||
        scope.projectId !== undefined || scope.sprintId !== undefined
      ) {
        throw new TypeError("Comment Product context does not match its origin");
      }
    } else if (
      scope.ownerType !== "task" || !context.projectId?.trim() ||
      !context.sprintId?.trim() ||
      (scope.productId !== undefined && scope.projectId === undefined && scope.sprintId === undefined) ||
      (scope.projectId !== undefined && scope.projectId !== context.projectId) ||
      (scope.sprintId !== undefined && scope.sprintId !== context.sprintId)
    ) {
      throw new TypeError("Comment delivery context does not match its origin");
    }

    const origin = { ...scope };
    const outcome = await this.mutate(
      jsonRequest(path, "POST", {
        body: request.body,
        flag: request.flag,
        revision: request.revision,
        context,
      }), isMessage,
    );
    if (outcome.kind === "transportFailure") throw new RequestTransportError(outcome.error);
    if (!outcome.response.ok) throw outcome.response;
    const message = outcome.data;
    if (message === null || message.ownerType !== origin.ownerType ||
        message.ownerId !== origin.ownerId || message.authorId !== origin.actorId ||
        message.body !== submitted.body || message.flag !== submitted.flag) {
      throw new Error("Comment response does not match its submission");
    }
    return message;
  }

  // 
  setBlocker(
    scope: TaskDeliveryScope,
    request: TaskBlockerTransportRequest,
  ): Promise<CollaborationTransportOutcome<TaskBlockerSetTransportResponse>> {
    if (!isNonblankBlockerReason(request.reason)) throw new TypeError("A blocker reason is required");
    const body: TaskBlockerTransportRequest = { revision: request.revision, reason: request.reason };
    return this.mutate(jsonRequest(`${taskPath(scope)}/blocker`, "POST", body), isBlockerSet);
  }

  // 
  resolveBlocker(
    scope: TaskDeliveryScope,
    request: TaskRevisionTransportRequest,
  ): Promise<CollaborationTransportOutcome<TaskBlockerTransportResponse>> {
    return this.mutate(
      jsonRequest(`${taskPath(scope)}/blocker`, "DELETE", {
        revision: request.revision,
      }), isBlocker,
    );
  }

  // 
  handoff(
    scope: TaskDeliveryScope,
    request: ContributorHandoffTransportRequest,
  ): Promise<CollaborationTransportOutcome<TaskHandoffTransportResponse>> {
    if (request.reason.trim().length === 0) {
      throw new TypeError("A Contributor handoff reason must not be blank");
    }

    return this.mutate(
      jsonRequest(`${taskPath(scope)}/handoffs`, "POST", {
        recipientId: request.recipientId,
        reason: request.reason,
        revision: request.revision,
      }), isHandoff,
    );
  }

  // 
  handoffResponse(
    scope: TaskDeliveryScope,
    request: HandoffResponseTransportRequest,
  ): Promise<CollaborationTransportOutcome<TaskOwnershipTransportResponse>> {
    return this.mutate(
      jsonRequest(`${taskPath(scope)}/handoff-responses`, "POST", {
        response: request.response,
        revision: request.revision,
      }), isOwnership,
    );
  }

  // 
  managedOwner(
    scope: TaskDeliveryScope,
    request: ManagedTaskOwnerTransportRequest,
  ): Promise<CollaborationTransportOutcome<TaskOwnershipTransportResponse>> {
    return this.mutate(
      jsonRequest(`${taskPath(scope)}/managed-owner`, "PUT", {
        recipientId: request.recipientId,
        revision: request.revision,
      }), isOwnership,
    );
  }

  private async read(request: Request): Promise<unknown> {
    const outcome = await this.client.request(request);
    if (outcome.kind === "transport-error") throw new RequestTransportError(outcome.error);
    if (!outcome.response.ok) throw new CollaborationReadError(outcome.response);
    return outcome.response.json() as Promise<unknown>;
  }

  private async mutate<T>(
    request: Request,
    isResult: (value: unknown) => value is T,
  ): Promise<CollaborationTransportOutcome<T>> {
    const outcome = await this.client.request(request);
    if (outcome.kind === "transport-error") {
      return { kind: "transportFailure", error: outcome.error };
    }
    const response = outcome.response;
    let data: T | null = null;
    if (response.ok) {
      try {
        const body: unknown = await response.clone().json();
        if (isResult(body)) data = body;
      } catch {
        // A received response with an unreadable or invalid body is not confirmation.
      }
    }
    return { kind: "response", response, data };
  }
}

// 
