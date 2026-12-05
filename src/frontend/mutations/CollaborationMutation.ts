import { MutationObserver } from "@tanstack/react-query";
import { CollaborationInterface, type CollaborationTransportOutcome } from "../api/CollaborationInterface";
import type {
  ContributorHandoffTransportRequest,
  HandoffResponseTransportRequest,
  ManagedTaskOwnerTransportRequest,
  TaskBlockerTransportRequest,
  TaskBlockerTransportResponse,
  TaskDeliveryTransportPathParams,
  TaskOwnershipTransportResponse,
  TaskRevisionTransportRequest,
} from "../api/collaborationSchemas";
import type {
  CanonicalWorkItemBrowserProjection,
  AuthenticatedSessionIdentityBrowserProjection,
  ScopedControlAccessBrowserProjection,
} from "../models/browserProjections";
import type { TaskCollaborationGuardsBrowserLedger } from "../state/operationCoordination";
import { collaborationInvalidationKeys, type QueryClient } from "../queries/QueryClient";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";
import { getCommittedSession } from "./AccountSignInMutation";

type CollaborationOrigin = Readonly<{
  actorId: string;
  sessionId: string;
  path: Readonly<TaskDeliveryTransportPathParams>;
  requestId: string;
}>;

type EligibleRecipientSnapshot = Readonly<{
  actorId: string;
  sessionId: string;
  path: Readonly<TaskDeliveryTransportPathParams>;
  taskRevision: number;
  recipientIds: readonly string[];
}>;

type HandoffRecipients = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  projectId: string;
  sprintId: string;
  taskId: string;
  taskRevision: number;
  recipientIds: readonly string[];
}>;

type CollaborationReceipt =
  | TaskBlockerTransportResponse
  | TaskOwnershipTransportResponse;

type TransportOutcome<T> = CollaborationTransportOutcome<T>;

type CollaborationVariables =
  | Readonly<{
      operation: "setBlocker";
      origin: CollaborationOrigin;
      request: TaskBlockerTransportRequest;
    }>
  | Readonly<{
      operation: "resolveBlocker";
      origin: CollaborationOrigin;
      request: TaskRevisionTransportRequest;
    }>
  | Readonly<{
      operation: "handoff";
      origin: CollaborationOrigin;
      request: ContributorHandoffTransportRequest;
    }>
  | Readonly<{
      operation: "handoffResponse";
      origin: CollaborationOrigin;
      request: HandoffResponseTransportRequest;
    }>
  | Readonly<{
      operation: "managedOwner";
      origin: CollaborationOrigin;
      request: ManagedTaskOwnerTransportRequest;
    }>;

type GuardFamily = "blocker" | "handoff" | "handoffResponse" | "managedOwner";

type CollaborationFeedback = Readonly<{
  actorId: string;
  requestId: string;
  phase:
    | "pending"
    | "confirmed"
    | "denied"
    | "conflict"
    | "rejected"
    | "unavailable"
    | "uncertain"
    | "failed";
  response?: Response;
  receipt?: CollaborationReceipt;
  error?: unknown;
}>;

function samePath(
  left: Readonly<TaskDeliveryTransportPathParams>,
  right: Readonly<TaskDeliveryTransportPathParams>,
): boolean {
  return (
    left.workspace_id === right.workspace_id &&
    left.project_id === right.project_id &&
    left.sprint_id === right.sprint_id &&
    left.task_id === right.task_id
  );
}

function sameOrigin(left: CollaborationOrigin, right: CollaborationOrigin): boolean {
  return (
    left.actorId === right.actorId &&
    left.sessionId === right.sessionId &&
    left.requestId === right.requestId &&
    samePath(left.path, right.path)
  );
}

function copyPath(
  path: Readonly<TaskDeliveryTransportPathParams>,
): Readonly<TaskDeliveryTransportPathParams> {
  return {
    workspace_id: path.workspace_id,
    project_id: path.project_id,
    sprint_id: path.sprint_id,
    task_id: path.task_id,
  };
}

function copyOrigin(origin: CollaborationOrigin): CollaborationOrigin {
  return {
    actorId: origin.actorId,
    sessionId: origin.sessionId,
    path: copyPath(origin.path),
    requestId: origin.requestId,
  };
}

function familyOf(operation: CollaborationVariables["operation"]): GuardFamily {
  switch (operation) {
    case "setBlocker":
    case "resolveBlocker":
      return "blocker";
    case "handoff":
      return "handoff";
    case "handoffResponse":
      return "handoffResponse";
    case "managedOwner":
      return "managedOwner";
  }
}

function taskKey(path: Readonly<TaskDeliveryTransportPathParams>): string {
  return JSON.stringify([
    path.workspace_id,
    path.project_id,
    path.sprint_id,
    path.task_id,
  ]);
}

function guardKey(
  path: Readonly<TaskDeliveryTransportPathParams>,
  family: GuardFamily,
): string {
  return JSON.stringify([taskKey(path), family]);
}

function sameRequest(
  left: CollaborationVariables,
  right: CollaborationVariables,
): boolean {
  if (left.operation !== right.operation) {
    return false;
  }

  switch (left.operation) {
    case "setBlocker":
      return (
        right.operation === "setBlocker" &&
        left.request.revision === right.request.revision &&
        left.request.reason === right.request.reason
      );
    case "resolveBlocker":
      return (
        right.operation === "resolveBlocker" &&
        left.request.revision === right.request.revision
      );
    case "handoff":
      return (
        right.operation === "handoff" &&
        left.request.revision === right.request.revision &&
        left.request.recipientId === right.request.recipientId &&
        left.request.reason === right.request.reason
      );
    case "handoffResponse":
      return (
        right.operation === "handoffResponse" &&
        left.request.revision === right.request.revision &&
        left.request.response === right.request.response
      );
    case "managedOwner":
      return (
        right.operation === "managedOwner" &&
        left.request.revision === right.request.revision &&
        left.request.recipientId === right.request.recipientId
      );
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function validateBlockerEvidence(
  variables: Extract<CollaborationVariables, { operation: "setBlocker" }>,
  receipt: CollaborationReceipt,
): void {
  const value: unknown = receipt;
  if (!isRecord(value)) throw new Error("Invalid blocker receipt");
  const message = value.blockerMessage;
  const activity = value.activity;
  const reason = variables.request.reason;
  // Match Python str.strip(), which also recognizes the four ASCII separators.
  const expectedBody = reason === undefined || /^[\p{White_Space}\u001c-\u001f]*$/u.test(reason)
    ? "Task marked blocked; no reason provided."
    : reason;
  if (
    !isRecord(message) || !isRecord(activity) ||
    typeof message.id !== "string" || message.id === "" ||
    message.ownerType !== "task" || message.ownerId !== variables.origin.path.task_id ||
    message.authorId !== variables.origin.actorId || message.flag !== "blocker" ||
    message.body !== expectedBody ||
    typeof message.createdAtUtc !== "string" || message.createdAtUtc === "" ||
    typeof activity.id !== "string" || activity.id === "" ||
    activity.objectType !== "task" || activity.objectId !== variables.origin.path.task_id ||
    activity.actorId !== variables.origin.actorId ||
    typeof activity.action !== "string" || activity.action === "" ||
    typeof activity.recordedAtUtc !== "string" || activity.recordedAtUtc === "" ||
    !isRecord(activity.before) || activity.before.blocked !== false ||
    !isRecord(activity.after) || activity.after.blocked !== true
  ) {
    throw new Error("Blocker receipt does not match its committed message and activity");
  }
}

function validateHandoffEvidence(
  variables: Extract<CollaborationVariables, { operation: "handoff" }>,
  receipt: CollaborationReceipt,
): void {
  const value: unknown = receipt;
  if (!isRecord(value)) throw new Error("Invalid handoff receipt");
  const message = value.reassignmentMessage;
  const activity = value.activity;
  if (
    !isRecord(message) || !isRecord(activity) ||
    typeof message.id !== "string" || message.id === "" ||
    message.ownerType !== "task" || message.ownerId !== variables.origin.path.task_id ||
    message.authorId !== variables.origin.actorId || message.flag !== "reassignment" ||
    message.body !== variables.request.reason ||
    typeof message.createdAtUtc !== "string" || message.createdAtUtc === "" ||
    typeof activity.id !== "string" || activity.id === "" ||
    activity.objectType !== "task" || activity.objectId !== variables.origin.path.task_id ||
    activity.actorId !== variables.origin.actorId ||
    typeof activity.action !== "string" || activity.action === "" ||
    typeof activity.recordedAtUtc !== "string" || activity.recordedAtUtc === "" ||
    !isRecord(activity.before) || activity.before.owner_id !== variables.origin.actorId ||
    !isRecord(activity.after) || activity.after.owner_id !== variables.request.recipientId ||
    activity.after.reassignment_pending !== true ||
    activity.after.reassignment_original_owner_id !== variables.origin.actorId
  ) {
    throw new Error("Handoff receipt does not match its committed message and activity");
  }
}

function validateReceipt(
  variables: CollaborationVariables,
  receipt: CollaborationReceipt,
): void {
  if (receipt.taskId !== variables.origin.path.task_id) {
    throw new Error("Collaboration receipt does not match the originating Task");
  }

  if (
    !Number.isSafeInteger(variables.request.revision) ||
    variables.request.revision < 0 ||
    !Number.isSafeInteger(receipt.revision) ||
    receipt.revision !== variables.request.revision + 1
  ) {
    throw new TypeError("Collaboration receipt does not match the submitted revision");
  }

  switch (variables.operation) {
    case "setBlocker":
      if (!("blocked" in receipt) || receipt.blocked !== true) {
        throw new Error("Blocker receipt does not confirm the submitted Set");
      }
      validateBlockerEvidence(variables, receipt);
      return;
    case "resolveBlocker":
      if (!("blocked" in receipt) || receipt.blocked !== false) {
        throw new Error("Blocker receipt does not confirm the submitted Resolve");
      }
      return;
    case "handoff":
      if (
        !("ownerId" in receipt) ||
        receipt.ownerId !== variables.request.recipientId ||
        receipt.reassignmentPending !== true ||
        receipt.reassignmentOriginalOwnerId !== variables.origin.actorId
      ) {
        throw new Error("Ownership receipt does not confirm the submitted handoff");
      }
      validateHandoffEvidence(variables, receipt);
      return;
    case "handoffResponse":
      if (
        !("ownerId" in receipt) ||
        receipt.reassignmentPending !== false ||
        receipt.reassignmentOriginalOwnerId !== null ||
        typeof receipt.ownerId !== "string" ||
        receipt.ownerId.length === 0 ||
        (variables.request.response === "accept" &&
          receipt.ownerId !== variables.origin.actorId)
      ) {
        throw new Error("Ownership receipt does not confirm the handoff response");
      }
      return;
    case "managedOwner":
      if (
        !("ownerId" in receipt) ||
        receipt.ownerId !== variables.request.recipientId ||
        receipt.reassignmentPending !== false ||
        receipt.reassignmentOriginalOwnerId !== null
      ) {
        throw new Error("Ownership receipt does not confirm the selected owner");
      }
      return;
  }
}

export class CollaborationMutation {
  private disposed = false;
  private version = 0;
  private readonly pending = new Map<string, CollaborationVariables>();
  private readonly feedback = new Map<string, CollaborationFeedback>();
  private readonly listeners = new Set<() => void>();
  private ledger: TaskCollaborationGuardsBrowserLedger = { entries: [] };

  constructor(
    private readonly queryClient?: QueryClient,
    private readonly collaboration = new CollaborationInterface(),
    private readonly ownerSession?: AuthenticatedSessionIdentityBrowserProjection,
  ) {}

  private currentSession(): boolean {
    if (this.disposed) return false;
    const session = getCommittedSession();
    return session !== null && (this.ownerSession === undefined || (
      session.accountId === this.ownerSession.accountId &&
      session.sessionId === this.ownerSession.sessionId &&
      session.originatingAttemptId === this.ownerSession.originatingAttemptId
    ));
  }

  readonly getLedger = (): TaskCollaborationGuardsBrowserLedger => this.ledger;
  readonly getVersion = (): number => this.version;

  dispose(): void {
    this.disposed = true;
    this.pending.clear();
    this.feedback.clear();
    this.rebuildLedger();
    this.emit();
    this.listeners.clear();
  }

  readonly subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  readonly blockerIsPending = (path: TaskDeliveryTransportPathParams): boolean =>
    this.pending.has(guardKey(path, "blocker"));

  readonly handoffResponseIsPending = (path: TaskDeliveryTransportPathParams): boolean =>
    this.pending.has(guardKey(path, "handoffResponse"));

  readonly sharedTaskGuards = {
    subscribe: this.subscribe,
    blockerIsPending: this.blockerIsPending,
    handoffResponseIsPending: this.handoffResponseIsPending,
  };

  getFeedback(
    actorId: string,
    path: TaskDeliveryTransportPathParams,
    family: GuardFamily,
  ): CollaborationFeedback | undefined {
    const value = this.feedback.get(guardKey(path, family));
    return value?.actorId === actorId ? value : undefined;
  }

  // 
  async setBlocker(
    actorId: string,
    path: TaskDeliveryTransportPathParams,
    access: ScopedControlAccessBrowserProjection,
    request: TaskBlockerTransportRequest,
    task: CanonicalWorkItemBrowserProjection,
  ): Promise<void> {
    this.requireAccess(actorId, path, access, request.revision, "setBlocker", task);
    const variables: CollaborationVariables = {
      operation: "setBlocker",
      origin: this.newOrigin(actorId, path),
      request:
        request.reason === undefined
          ? { revision: request.revision }
          : { revision: request.revision, reason: request.reason },
    };
    await this.start(variables);
  }

  settleBlocker(
    actorId: string,
    path: TaskDeliveryTransportPathParams,
    result: TaskBlockerTransportResponse | null,
    error: unknown,
    requestId: string,
  ): void {
    this.settleLegacy(
      actorId,
      path,
      "setBlocker",
      result,
      error,
      requestId,
    );
  }

  // 
  async submitBlockerResolution(
    actorId: string,
    path: TaskDeliveryTransportPathParams,
    access: ScopedControlAccessBrowserProjection,
    request: TaskRevisionTransportRequest,
    task: CanonicalWorkItemBrowserProjection,
  ): Promise<void> {
    this.requireAccess(actorId, path, access, request.revision, "resolveBlocker", task);
    await this.start({
      operation: "resolveBlocker",
      origin: this.newOrigin(actorId, path),
      request: { revision: request.revision },
    });
  }

  settleBlockerResolution(
    actorId: string,
    path: TaskDeliveryTransportPathParams,
    result: TaskBlockerTransportResponse | null,
    error: unknown,
    requestId: string,
  ): void {
    this.settleLegacy(
      actorId,
      path,
      "resolveBlocker",
      result,
      error,
      requestId,
    );
  }

  // 
  async submitHandoff(
    actorId: string,
    path: TaskDeliveryTransportPathParams,
    access: ScopedControlAccessBrowserProjection,
    recipients: HandoffRecipients,
    request: ContributorHandoffTransportRequest,
    task: CanonicalWorkItemBrowserProjection,
  ): Promise<void> {
    if (
      recipients.actorId !== actorId || recipients.sessionId !== getCommittedSession()?.sessionId ||
      recipients.workspaceId !== path.workspace_id ||
      recipients.projectId !== path.project_id ||
      recipients.sprintId !== path.sprint_id ||
      recipients.taskId !== path.task_id ||
      recipients.taskRevision !== request.revision ||
      !recipients.recipientIds.includes(request.recipientId) ||
      request.reason.trim() === ""
    ) {
      throw new Error("Handoff recipient, scope or reason is invalid");
    }

    this.requireAccess(actorId, path, access, request.revision, "handoff", task);

    await this.start({
      operation: "handoff",
      origin: this.newOrigin(actorId, path),
      request: {
        recipientId: request.recipientId,
        reason: request.reason,
        revision: request.revision,
      },
    });
  }

  settleHandoff(
    actorId: string,
    path: TaskDeliveryTransportPathParams,
    result: TaskOwnershipTransportResponse | null,
    error: unknown,
    requestId: string,
  ): void {
    this.settleLegacy(actorId, path, "handoff", result, error, requestId);
  }

  // 
  submitHandoffResponse(
    origin: CollaborationOrigin,
    task: CanonicalWorkItemBrowserProjection,
    control: ScopedControlAccessBrowserProjection,
    request: HandoffResponseTransportRequest,
  ): void {
    this.requireTask(origin, task, request.revision);
    if (request.response !== "accept" && request.response !== "refuse") throw new Error("Invalid handoff response");
    if (task.reassignmentPending !== true || task.ownerId !== origin.actorId) {
      throw new Error("The actor is not the pending Task recipient");
    }
    this.requireAccess(
      origin.actorId,
      origin.path,
      control,
      request.revision,
      request.response === "accept" ? "acceptHandoff" : "refuseHandoff",
      task,
    );

    const variables: CollaborationVariables = {
      operation: "handoffResponse",
      origin: copyOrigin(origin),
      request: { response: request.response, revision: request.revision },
    };
    this.startVoid(variables);
  }

  settleHandoffResponse(
    origin: CollaborationOrigin,
    request: HandoffResponseTransportRequest,
    outcome: TransportOutcome<TaskOwnershipTransportResponse>,
  ): void {
    const pending = this.pending.get(guardKey(origin.path, "handoffResponse"));
    if (
      pending === undefined ||
      pending.operation !== "handoffResponse" ||
      !sameOrigin(pending.origin, origin) ||
      pending.request.response !== request.response ||
      pending.request.revision !== request.revision
    ) {
      return;
    }
    this.onSettled(outcome, null, pending);
  }

  // 
  submitManagedOwner(
    origin: CollaborationOrigin,
    task: CanonicalWorkItemBrowserProjection,
    control: ScopedControlAccessBrowserProjection,
    choices: EligibleRecipientSnapshot,
    request: ManagedTaskOwnerTransportRequest,
  ): void {
    this.requireTask(origin, task, request.revision);
    if (
      choices.actorId !== origin.actorId || choices.sessionId !== origin.sessionId ||
      !samePath(choices.path, origin.path) ||
      choices.taskRevision !== request.revision ||
      !choices.recipientIds.includes(request.recipientId)
    ) {
      throw new Error("Managed-owner recipient choices do not match the Task");
    }
    this.requireAccess(
      origin.actorId,
      origin.path,
      control,
      request.revision,
      "managedOwner",
      task,
    );

    this.startVoid({
      operation: "managedOwner",
      origin: copyOrigin(origin),
      request: {
        recipientId: request.recipientId,
        revision: request.revision,
      },
    });
  }

  settleManagedOwner(
    origin: CollaborationOrigin,
    request: ManagedTaskOwnerTransportRequest,
    outcome: TransportOutcome<TaskOwnershipTransportResponse>,
  ): void {
    const pending = this.pending.get(guardKey(origin.path, "managedOwner"));
    if (
      pending === undefined ||
      pending.operation !== "managedOwner" ||
      !sameOrigin(pending.origin, origin) ||
      pending.request.recipientId !== request.recipientId ||
      pending.request.revision !== request.revision
    ) {
      return;
    }
    this.onSettled(outcome, null, pending);
  }

  // 
  onSettled(
    data: TransportOutcome<CollaborationReceipt> | undefined,
    error: Error | null,
    variables: CollaborationVariables,
  ): void {
    if (!this.currentSession()) return;
    const session = getCommittedSession();
    if (session === null || session.accountId !== variables.origin.actorId ||
        session.sessionId !== variables.origin.sessionId) return;
    const family = familyOf(variables.operation);
    const key = guardKey(variables.origin.path, family);
    const pending = this.pending.get(key);
    if (
      pending === undefined ||
      !sameOrigin(pending.origin, variables.origin) ||
      !sameRequest(pending, variables)
    ) {
      return;
    }

    const base = {
      actorId: pending.origin.actorId,
      requestId: pending.origin.requestId,
    };

    if (error !== null) {
      this.releaseUncertainPending(pending);
      this.feedback.set(key, { ...base, phase: "uncertain", error });
      this.emit();
      return;
    }
    if (data === undefined) {
      const missing = new Error("Collaboration settlement has no outcome");
      this.releaseUncertainPending(pending);
      this.feedback.set(key, { ...base, phase: "uncertain", error: missing });
      this.emit();
      throw missing;
    }
    if (data.kind === "transportFailure") {
      this.releaseUncertainPending(pending);
      this.feedback.set(key, {
        ...base,
        phase: "uncertain",
        error: data.error,
      });
      this.emit();
      return;
    }

    const response = data.response;
    if (!response.ok) {
      if (response.status >= 500 || response.status === 408) {
        this.releaseUncertainPending(pending);
        this.feedback.set(key, { ...base, phase: "uncertain", response });
        this.emit();
        return;
      }
      this.pending.delete(key); this.rebuildLedger();
      const phase =
        response.status === 401 || response.status === 403
          ? "denied"
          : response.status === 409
            ? "conflict"
            : response.status === 503
              ? "unavailable"
              : "rejected";
      this.feedback.set(key, { ...base, phase, response });
      this.emit();
      return;
    }

    const receipt = data.data;
    if (receipt === null) {
      const missing = new Error("Confirmed collaboration response has no receipt");
      this.releaseUncertainPending(pending);
      this.feedback.set(key, { ...base, phase: "uncertain", response, error: missing });
      this.emit();
      throw missing;
    }

    this.confirmReceipt(pending, receipt, response);
  }

  private confirmReceipt(
    pending: CollaborationVariables,
    receipt: CollaborationReceipt,
    response?: Response,
  ): void {
    const key = guardKey(pending.origin.path, familyOf(pending.operation));
    const base = { actorId: pending.origin.actorId, requestId: pending.origin.requestId };
    try {
      validateReceipt(pending, receipt);
    } catch (validationError) {
      this.releaseUncertainPending(pending);
      this.feedback.set(key, {
        ...base,
        phase: "uncertain",
        response,
        error: validationError,
      });
      this.emit();
      throw validationError;
    }

    this.pending.delete(key); this.rebuildLedger();
    this.feedback.set(key, { ...base, phase: "confirmed", response, receipt });
    this.emit();

    try {
      this.reconcileConfirmed(pending, receipt);
    } catch (refreshError) {
      this.feedback.set(key, {
        ...base,
        phase: "confirmed",
        response,
        receipt,
        error: refreshError,
      });
      this.emit();
      throw refreshError;
    }
  }

  private releaseUncertainPending(pending: CollaborationVariables): void {
    const key = guardKey(pending.origin.path, familyOf(pending.operation));
    if (this.pending.get(key) !== pending) return;
    this.pending.delete(key);
    this.rebuildLedger();
  }

  reconcileConfirmed(
    variables: CollaborationVariables,
    receipt: CollaborationReceipt,
  ): void {
    const session = getCommittedSession();
    if (!this.currentSession() || session === null ||
        session.accountId !== variables.origin.actorId ||
        session.sessionId !== variables.origin.sessionId) return;
    validateReceipt(variables, receipt);
    const client = this.queryClient;
    if (client === undefined) throw new Error("The shared QueryClient is required for collaboration");
    const { actorId, path } = variables.origin;
    for (const queryKey of collaborationInvalidationKeys({
      actorId, sessionId: variables.origin.sessionId, workspaceId: path.workspace_id, projectId: path.project_id,
      sprintId: path.sprint_id, taskId: path.task_id,
    }, variables.operation, client)) {
      void client.invalidateQueries({ queryKey, exact: true });
    }
  }

  private requireAccess(
    actorId: string,
    path: Readonly<TaskDeliveryTransportPathParams>,
    access: ScopedControlAccessBrowserProjection,
    revision: number,
    operation:
      | "setBlocker"
      | "resolveBlocker"
      | "handoff"
      | "acceptHandoff"
      | "refuseHandoff"
      | "managedOwner",
    task: CanonicalWorkItemBrowserProjection,
  ): void {
    if (!this.currentSession()) throw new Error("The collaboration session is no longer current");
    const session = getCommittedSession();
    const context = UseWorkspaceUiStore.getState().acceptedContext;
    if (
      session === null || context === null ||
      session.accountId !== actorId || context.actorId !== actorId ||
      context.sessionId !== session.sessionId || context.workspaceId !== path.workspace_id ||
      access.actorId !== actorId ||
      access.workspaceId !== path.workspace_id ||
      access.resourceId !== path.task_id ||
      access.decision !== "allowed" ||
      access.resourceRevision !== revision
    ) {
      throw new Error("Collaboration control is denied, stale or mismatched");
    }

    const expected = { setBlocker: "set_blocker", resolveBlocker: "resolve_blocker", handoff: "handoff",
      acceptHandoff: "accept_handoff", refuseHandoff: "refuse_handoff", managedOwner: "managed_owner" } as const;
    if (access.action !== expected[operation] || access.field !== null || access.relationship !== null ||
        !Number.isSafeInteger(revision) || revision < 0 || ![path.workspace_id, path.project_id, path.sprint_id, path.task_id].every(id => typeof id === "string" && id.length > 0 && id === id.trim()) ||
        task.actorId !== actorId || task.workspaceId !== path.workspace_id || task.objectType !== "task" ||
        task.id !== path.task_id || task.revision !== revision || task.deliveryScope?.sessionId !== session.sessionId ||
        task.deliveryScope.projectId !== path.project_id || task.deliveryScope.sprintId !== path.sprint_id ||
        !Array.isArray(task.controls) || !task.controls.some(item => item.actorId === access.actorId && item.workspaceId === access.workspaceId &&
          item.resourceId === access.resourceId && item.action === access.action && item.field === access.field && item.relationship === access.relationship &&
          item.resourceRevision === access.resourceRevision && item.workflowRevision === access.workflowRevision && item.decision === access.decision &&
          Array.isArray(item.permittedWorkflowDestinations) && Array.isArray(access.permittedWorkflowDestinations) &&
          item.permittedWorkflowDestinations.length === access.permittedWorkflowDestinations.length &&
          item.permittedWorkflowDestinations.every((value: unknown, index: number) => value === access.permittedWorkflowDestinations[index]))) {
      throw new Error(`The scoped ${operation} control is unavailable or stale`);
    }
  }

  private requireTask(
    origin: CollaborationOrigin,
    task: CanonicalWorkItemBrowserProjection,
    revision: number,
  ): void {
    if (
      task.actorId !== origin.actorId ||
      task.workspaceId !== origin.path.workspace_id ||
      task.objectType !== "task" ||
      task.id !== origin.path.task_id ||
      task.deliveryScope?.sessionId !== origin.sessionId || task.deliveryScope.projectId !== origin.path.project_id ||
      task.deliveryScope.sprintId !== origin.path.sprint_id || task.revision !== revision
    ) {
      throw new Error("Task projection does not match the collaboration origin");
    }
  }

  private settleLegacy(
    actorId: string,
    path: TaskDeliveryTransportPathParams,
    operation: "setBlocker" | "resolveBlocker" | "handoff",
    result: CollaborationReceipt | null,
    error: unknown,
    requestId: string,
  ): void {
    if (!this.currentSession()) return;
    const pending = this.pending.get(guardKey(path, familyOf(operation)));
    const session = getCommittedSession();
    if (
      pending === undefined ||
      session === null || session.accountId !== pending.origin.actorId ||
      session.sessionId !== pending.origin.sessionId ||
      pending.operation !== operation ||
      pending.origin.actorId !== actorId ||
      pending.origin.requestId !== requestId ||
      !samePath(pending.origin.path, path)
    ) {
      return;
    }
    if (result === null && error == null) {
      throw new Error("Collaboration settlement has neither result nor error");
    }
    if (error != null) {
      const outcome: TransportOutcome<CollaborationReceipt> =
        error instanceof Response && !error.ok
          ? { kind: "response", response: error, data: null }
          : { kind: "transportFailure", error };
      this.onSettled(outcome, null, pending);
      return;
    }
    if (result === null) return;
    this.confirmReceipt(pending, result);
  }

  private newOrigin(
    actorId: string,
    path: TaskDeliveryTransportPathParams,
  ): CollaborationOrigin {
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    if (current === null || current.actorId !== actorId || current.workspaceId !== path.workspace_id) {
      throw new Error("Collaboration requires the originating session and workspace");
    }
    return {
      actorId,
      sessionId: current.sessionId,
      path: copyPath(path),
      requestId: globalThis.crypto.randomUUID(),
    };
  }

  private startVoid(variables: CollaborationVariables): void {
    void this.start(variables).catch((error: unknown) => {
      const key = guardKey(variables.origin.path, familyOf(variables.operation));
      const current = this.feedback.get(key);
      if (
        current !== undefined &&
        current.requestId === variables.origin.requestId
      ) {
        this.feedback.set(key, { ...current, error });
        this.emit();
      }
    });
  }

  private start(variables: CollaborationVariables): Promise<void> {
    if (!this.currentSession()) throw new Error("The collaboration session is no longer current");
    const client = this.queryClient;
    if (client === undefined) {
      throw new Error("The shared QueryClient is required for collaboration");
    }
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    const session = getCommittedSession();
    if (current === null || session === null || session.accountId !== variables.origin.actorId ||
        session.sessionId !== variables.origin.sessionId || current.actorId !== variables.origin.actorId ||
        current.sessionId !== variables.origin.sessionId || current.workspaceId !== variables.origin.path.workspace_id) {
      throw new Error("The collaboration session or workspace is no longer current");
    }

    const family = familyOf(variables.operation);
    const key = guardKey(variables.origin.path, family);
    if (this.pending.has(key)) {
      throw new Error("A conflicting collaboration request is pending");
    }

    const observer = new MutationObserver<
      TransportOutcome<CollaborationReceipt>,
      Error,
      CollaborationVariables
    >(client, {
      mutationFn: (submitted) => this.execute(submitted),
      onSettled: (data, error, submitted) => {
        this.onSettled(data, error, submitted);
      },
    });

    this.pending.set(key, variables);
    this.feedback.set(key, {
      actorId: variables.origin.actorId,
      requestId: variables.origin.requestId,
      phase: "pending",
    });
    this.rebuildLedger();
    this.emit();

    return observer.mutate(variables).then(() => undefined);
  }

  private async execute(
    variables: CollaborationVariables,
  ): Promise<TransportOutcome<CollaborationReceipt>> {
    switch (variables.operation) {
      case "setBlocker":
        return this.interpretResult(
          await this.collaboration.setBlocker(
            variables.origin.path,
            variables.request,
          ),
        );
      case "resolveBlocker":
        return this.interpretResult(
          await this.collaboration.resolveBlocker(
            variables.origin.path,
            variables.request,
          ),
        );
      case "handoff":
        return this.interpretResult(
          await this.collaboration.handoff(
            variables.origin.path,
            variables.request,
          ),
        );
      case "handoffResponse":
        return this.interpretResult(
          await this.collaboration.handoffResponse(
            variables.origin.path,
            variables.request,
          ),
        );
      case "managedOwner":
        return this.interpretResult(
          await this.collaboration.managedOwner(
            variables.origin.path,
            variables.request,
          ),
        );
    }
  }

  private interpretResult(
    result: CollaborationTransportOutcome<CollaborationReceipt>,
  ): TransportOutcome<CollaborationReceipt> {
    return result;
  }

  private rebuildLedger(): void {
    const entries = new Map<
      string,
      {
        workspaceId: string;
        projectId: string;
        sprintId: string;
        taskId: string;
        blockerPending: boolean;
        handoffPending: boolean;
        handoffResponsePending: boolean;
        managedOwnerPending: boolean;
      }
    >();

    for (const variables of this.pending.values()) {
      const path = variables.origin.path;
      const key = taskKey(path);
      let entry = entries.get(key);
      if (entry === undefined) {
        entry = {
          workspaceId: path.workspace_id,
          projectId: path.project_id,
          sprintId: path.sprint_id,
          taskId: path.task_id,
          blockerPending: false,
          handoffPending: false,
          handoffResponsePending: false,
          managedOwnerPending: false,
        };
        entries.set(key, entry);
      }

      switch (familyOf(variables.operation)) {
        case "blocker":
          entry.blockerPending = true;
          break;
        case "handoff":
          entry.handoffPending = true;
          break;
        case "handoffResponse":
          entry.handoffResponsePending = true;
          break;
        case "managedOwner":
          entry.managedOwnerPending = true;
          break;
      }
    }

    this.ledger = { entries: Array.from(entries.values()) };
  }

  private emit(): void {
    this.version += 1;
    for (const listener of this.listeners) {
      listener();
    }
  }
}

// 
