import { TaskExecutionCommandError, TaskExecutionInterface } from "../api/TaskExecutionInterface";
import { getCommittedSession } from "./AccountSignInMutation";
import { queryClient, reconcileTaskExecution } from "../queries/QueryClient";
import type { QueryClient } from "@tanstack/react-query";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";
import type {
  OperationOutcomeTransportResponse,
  TaskExecutionTransportReceipt,
} from "../api/operationSchemas";
import type { TaskDeliveryTransportPathParams } from "../api/collaborationSchemas";
import { taskExecutionCommandMapping } from "../api/recoverableCommandContracts";
import type { AuthenticatedSessionIdentityBrowserProjection, CanonicalWorkItemBrowserProjection } from "../models/browserProjections";
import type {
  RecoverableCommandBrowserValue,
  RecoverableOperationBrowserState,
  TaskExecutionCoordinationBrowserLedger,
} from "../state/operationCoordination";

type Entry = Readonly<{
  sessionId: string;
  originatingAttemptId: string;
  path: TaskDeliveryTransportPathParams;
  task: CanonicalWorkItemBrowserProjection;
  operation: RecoverableOperationBrowserState;
}>;

type Store = {
  disposed: boolean;
  ownerSession: AuthenticatedSessionIdentityBrowserProjection | undefined;
  entries: Map<string, Entry>;
  listeners: Set<() => void>;
  ledger: TaskExecutionCoordinationBrowserLedger;
};

const EMPTY_LEDGER: TaskExecutionCoordinationBrowserLedger = Object.freeze({ entries: Object.freeze([]) });

type SettlementContext = Readonly<{
  path: TaskDeliveryTransportPathParams;
  operation: RecoverableOperationBrowserState;
}>;

function pathKey(path: TaskDeliveryTransportPathParams): string {
  return JSON.stringify([
    path.workspace_id,
    path.project_id,
    path.sprint_id,
    path.task_id,
  ]);
}

function freezeDeep<T>(value: T): T {
  if (typeof value === "object" && value !== null) {
    for (const child of Object.values(value)) {
      freezeDeep(child);
    }
    Object.freeze(value);
  }
  return value;
}

function snapshot<T>(value: T): T {
  return freezeDeep(structuredClone(value));
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function sameValue(left: unknown, right: unknown): boolean {
  if (left === right) {
    return true;
  }
  if (Array.isArray(left) && Array.isArray(right)) {
    return (
      left.length === right.length &&
      left.every((value, index) => sameValue(value, right[index]))
    );
  }
  if (!isRecord(left) || !isRecord(right)) {
    return false;
  }
  const leftKeys = Object.keys(left);
  const rightKeys = Object.keys(right);
  return (
    leftKeys.length === rightKeys.length &&
    leftKeys.every(
      (key) =>
        Object.prototype.hasOwnProperty.call(right, key) &&
        sameValue(left[key], right[key]),
    )
  );
}

function sameCommand(
  left: RecoverableCommandBrowserValue,
  right: RecoverableCommandBrowserValue,
): boolean {
  return (
    left.actorId === right.actorId &&
    left.workspaceId === right.workspaceId &&
    left.operationKind === right.operationKind &&
    left.operationId === right.operationId &&
    left.intentDigest === right.intentDigest &&
    sameValue(left.envelope, right.envelope)
  );
}

function receiptFrom(
  value: unknown,
  path: TaskDeliveryTransportPathParams,
  command: RecoverableCommandBrowserValue,
): TaskExecutionTransportReceipt {
  if (!isRecord(value)) {
    throw new TypeError("Invalid Task execution receipt");
  }

  const {
    operationId,
    projectId,
    sprintId,
    taskId,
    workflowStatus,
    completionPercentage,
    completed,
    revision,
  } = value;

  const envelope = command.envelope;
  if (envelope.operationKind !== "task.execution") {
    throw new TypeError("Task execution receipt requires an execution command");
  }
  const taskRevision = envelope.expectedRevisions.find(
    (item) => item.resourceType === "task" && item.resourceId === path.task_id,
  )?.revision;

  if (
    operationId !== command.operationId ||
    projectId !== path.project_id ||
    sprintId !== path.sprint_id ||
    taskId !== path.task_id ||
    (workflowStatus !== "backlog" &&
      workflowStatus !== "in_progress" &&
      workflowStatus !== "review" &&
      workflowStatus !== "done") ||
    typeof completionPercentage !== "number" ||
    !Number.isFinite(completionPercentage) ||
    completionPercentage < 0 ||
    completionPercentage > 100 ||
    typeof completed !== "boolean" ||
    typeof revision !== "number" ||
    !Number.isSafeInteger(revision) || revision < 0 ||
    taskRevision === undefined || revision < taskRevision ||
    (envelope.intent.workflowStatus !== undefined && workflowStatus !== envelope.intent.workflowStatus) ||
    (envelope.intent.completionPercentage !== undefined && completionPercentage !== envelope.intent.completionPercentage) ||
    completed !== (workflowStatus === "done") ||
    completed !== (completionPercentage === 100)
  ) {
    throw new TypeError("Task execution receipt does not match its operation");
  }

  return {
    operationId,
    projectId,
    sprintId,
    taskId,
    workflowStatus,
    completionPercentage,
    completed,
    revision,
  };
}

function receiptRecord(
  receipt: TaskExecutionTransportReceipt,
): NonNullable<RecoverableOperationBrowserState["receipt"]> {
  return {
    operationId: receipt.operationId,
    projectId: receipt.projectId,
    sprintId: receipt.sprintId,
    taskId: receipt.taskId,
    workflowStatus: receipt.workflowStatus,
    completionPercentage: receipt.completionPercentage,
    completed: receipt.completed,
    revision: receipt.revision,
  };
}

function outcomeFrom(
  value: unknown,
  path: TaskDeliveryTransportPathParams,
  command: RecoverableCommandBrowserValue,
): OperationOutcomeTransportResponse & { receipt: TaskExecutionTransportReceipt | null } {
  if (!isRecord(value)) {
    throw new TypeError("Invalid Task execution outcome");
  }
  const { operationKind, operationId, intentDigest, state } = value;
  if (
    typeof operationKind !== "string" || operationKind !== command.operationKind ||
    operationId !== command.operationId ||
    intentDigest !== command.intentDigest ||
    (state !== "confirmed" && state !== "rejected") ||
    ((state === "confirmed") !== (value.receipt !== null))
  ) {
    throw new TypeError("Task execution outcome does not match its operation");
  }

  const identity = { operationKind, operationId, intentDigest };
  if (state === "rejected") {
    return { ...identity, state: "rejected", receipt: null };
  }
  return {
    ...identity,
    state: "confirmed",
    receipt: receiptFrom(value.receipt, path, command),
  };
}

function validateSubmission(
  path: TaskDeliveryTransportPathParams,
  task: CanonicalWorkItemBrowserProjection,
  command: RecoverableCommandBrowserValue,
): void {
  if (
    task.objectType !== "task" ||
    task.id !== path.task_id ||
    task.workspaceId !== path.workspace_id ||
    task.deliveryScope?.projectId !== path.project_id || task.deliveryScope.sprintId !== path.sprint_id ||
    command.workspaceId !== path.workspace_id ||
    command.actorId !== task.actorId ||
    command.envelope.version !== 1 ||
    command.operationKind !== "task.execution" ||
    command.envelope.operationKind !== command.operationKind ||
    !command.operationId || command.operationId.trim() !== command.operationId ||
    !/^sha256=[0-9a-f]{64}$/.test(command.intentDigest)
  ) {
    throw new TypeError("Task execution command does not match its origin");
  }

  const envelope = command.envelope;
  if (envelope.operationKind !== "task.execution") {
    throw new TypeError("Invalid Task execution operation kind");
  }
  const scope = envelope.scope;
  if (Object.keys(envelope).length !== 5 || Object.keys(scope).length !== 5 ||
      scope.actorId !== command.actorId || scope.workspaceId !== path.workspace_id ||
      scope.projectId !== path.project_id || scope.sprintId !== path.sprint_id || scope.taskId !== path.task_id ||
      [path.workspace_id, path.project_id, path.sprint_id, path.task_id].some((id) => !id)) {
    throw new TypeError("Task execution scope does not match its route");
  }

  const intent = envelope.intent;
  const intentKeys = Object.keys(intent);
  if (intentKeys.length === 0 || intentKeys.some((key) =>
    key !== taskExecutionCommandMapping.intentKeys.workflowStatus &&
    key !== taskExecutionCommandMapping.intentKeys.completionPercentage)) {
    throw new TypeError("Invalid Task execution intent");
  }
  if (Object.hasOwn(intent, "workflowStatus") &&
      !["backlog", "in_progress", "review", "done"].includes(intent.workflowStatus as string)) {
    throw new TypeError("Invalid Task workflow status");
  }
  if (Object.hasOwn(intent, "completionPercentage") &&
      (typeof intent.completionPercentage !== "number" || !Number.isFinite(intent.completionPercentage) ||
       intent.completionPercentage < 0 || intent.completionPercentage > 100)) {
    throw new TypeError("Invalid Task completion percentage");
  }
  const status = intent.workflowStatus ?? task.workflowStatus;
  const percentage = intent.completionPercentage ?? task.completionPercentage;
  if (status === undefined || percentage === undefined || typeof percentage !== "number" || !Number.isFinite(percentage) ||
      percentage < 0 || percentage > 100 || (status === "done") !== (percentage === 100)) {
    throw new TypeError("Task workflow and completion do not agree");
  }

  const taskResource = taskExecutionCommandMapping.taskRevisionResource(path);
  const workflowResource = taskExecutionCommandMapping.workflowRevisionResource(path);
  const revisions = envelope.expectedRevisions;
  if (!Array.isArray(revisions) || revisions.length !== 2 ||
      revisions.some((revision) => !Number.isSafeInteger(revision.revision) || revision.revision < 0) ||
      revisions.filter((revision) => revision.resourceType === taskResource.resourceType &&
        revision.resourceId === taskResource.resourceId && revision.revision === task.revision).length !== 1 ||
      revisions.filter((revision) => revision.resourceType === workflowResource.resourceType &&
        revision.resourceId === workflowResource.resourceId).length !== 1) {
    throw new TypeError("Task execution revisions do not match their resources");
  }

  const workflowRevision = revisions.find(revision => revision.resourceType === workflowResource.resourceType &&
    revision.resourceId === workflowResource.resourceId)?.revision;
  if (workflowRevision === undefined || !Array.isArray(task.controls)) throw new TypeError("Task workflow evidence is unavailable");
  const controlFor = (field: string | null) => task.controls.filter(control =>
    control.actorId === command.actorId && control.workspaceId === path.workspace_id && control.resourceId === path.task_id &&
    control.action === "task_execution" && control.field === field && control.relationship === null &&
    control.resourceRevision === task.revision && control.workflowRevision === workflowRevision && control.decision === "allowed");
  const base = controlFor(null);
  if (base.length !== 1 || !Array.isArray(base[0]?.permittedWorkflowDestinations)) throw new TypeError("Task execution action is unavailable or stale");
  for (const field of intentKeys) {
    if (controlFor(field).length !== 1) throw new TypeError(`Task execution field ${field} is unavailable or stale`);
  }
  if (intent.workflowStatus !== undefined && intent.workflowStatus !== task.workflowStatus &&
      !base[0]!.permittedWorkflowDestinations.includes(intent.workflowStatus)) {
    throw new TypeError("Task workflow transition is unavailable");
  }
}

export class TaskExecutionMutation {
  private store: Store = {
    disposed: false,
    ownerSession: undefined,
    entries: new Map(),
    listeners: new Set(),
    ledger: EMPTY_LEDGER,
  };

  private settlementContext: SettlementContext | undefined;

  constructor(
    private readonly execution = new TaskExecutionInterface(),
    private readonly client: QueryClient = queryClient,
    private readonly session?: AuthenticatedSessionIdentityBrowserProjection,
  ) {}

  private isActive(): boolean {
    const current = getCommittedSession();
    const matches = (identity: AuthenticatedSessionIdentityBrowserProjection | undefined) =>
      identity === undefined || (current !== null && current.accountId === identity.accountId &&
        current.sessionId === identity.sessionId && current.originatingAttemptId === identity.originatingAttemptId);
    return !this.store.disposed && current !== null && matches(this.session) && matches(this.store.ownerSession);
  }

  dispose(): void {
    this.store.disposed = true;
    this.store.entries.clear();
    this.store.listeners.clear();
    this.store.ledger = EMPTY_LEDGER;
  }

  subscribe(listener: () => void): () => void {
    this.store.listeners.add(listener);
    return () => {
      this.store.listeners.delete(listener);
    };
  }

  getLedger(): TaskExecutionCoordinationBrowserLedger {
    return this.isActive() ? this.store.ledger : EMPTY_LEDGER;
  }

  getTask(
    path: TaskDeliveryTransportPathParams,
  ): CanonicalWorkItemBrowserProjection | undefined {
    return this.isActive() ? this.store.entries.get(pathKey(path))?.task : undefined;
  }

  // 
  isBlocked(path: TaskDeliveryTransportPathParams): boolean {
    if (!this.isActive()) return false;
    const entry = this.store.entries.get(pathKey(path));
    return (
      entry !== undefined &&
      (entry.operation.phase === "pending" ||
        entry.operation.phase === "uncertain")
    );
  }

  async submit(
    path: TaskDeliveryTransportPathParams,
    task: CanonicalWorkItemBrowserProjection,
    command: RecoverableCommandBrowserValue,
  ): Promise<void> {
    if (!this.isActive()) throw new Error("The Task execution session is no longer current");
    const origin = snapshot(path);
    const taskSnapshot = snapshot(task);
    const commandSnapshot = snapshot(command);

    if (this.isBlocked(origin)) {
      throw new Error("Task execution is already pending or unresolved");
    }
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    const committed = getCommittedSession();
    if (current === null || current.actorId !== commandSnapshot.actorId || current.workspaceId !== origin.workspace_id ||
      taskSnapshot.deliveryScope?.sessionId !== current.sessionId ||
      committed === null || committed.accountId !== current.actorId || committed.sessionId !== current.sessionId ||
      (this.session !== undefined && (current.actorId !== this.session.accountId || current.sessionId !== this.session.sessionId))) {
      throw new Error("Task execution requires the originating session and workspace");
    }
    validateSubmission(origin, taskSnapshot, commandSnapshot);
    this.store.ownerSession ??= snapshot(committed);

    const operation: RecoverableOperationBrowserState = snapshot({
      command: commandSnapshot,
      phase: "pending",
      receipt: null,
    });
    this.put({ path: origin, task: taskSnapshot, operation, sessionId: current.sessionId,
      originatingAttemptId: committed.originatingAttemptId });

    const observer = new TaskExecutionMutation(this.execution, this.client, this.session);
    observer.store = this.store;
    observer.settlementContext = { path: origin, operation };
    const onSettled = observer.onSettled.bind(observer);

    let raw: unknown;
    try {
      raw = await this.execution.execute(commandSnapshot, {
        actorId: commandSnapshot.actorId,
        workspaceId: origin.workspace_id,
        projectId: origin.project_id,
        sprintId: origin.sprint_id,
        taskId: origin.task_id,
      });
    } catch (error) {
      if (!this.isActive()) throw error;
      onSettled(undefined, error);
      throw error;
    }

    if (!this.isActive()) throw new Error("The Task execution session is no longer current");

    let receipt: TaskExecutionTransportReceipt;
    try {
      receipt = receiptFrom(raw, origin, commandSnapshot);
    } catch (error) {
      onSettled(undefined, error);
      throw error;
    }
    onSettled(receipt, undefined);
  }

  settle(
    path: TaskDeliveryTransportPathParams,
    operation: RecoverableOperationBrowserState,
  ): void {
    const entry = this.match(path, operation);
    switch (operation.phase) {
      case "confirmed":
        this.reconcileConfirmedExecution(path, operation);
        return;
      case "rejected":
      case "failed":
        if (operation.receipt !== null) {
          throw new TypeError("Unsuccessful execution cannot carry a receipt");
        }
        if (entry.operation.phase === operation.phase) {
          return;
        }
        this.requireActive(entry);
        if (operation.phase === "failed" && entry.operation.phase !== "pending") {
          throw new Error("A pre-dispatch failure cannot resolve an uncertain execution");
        }
        this.put({
          ...entry,
          operation: snapshot({
            command: entry.operation.command,
            phase: operation.phase,
            receipt: null,
          }),
        });
        return;
      case "uncertain":
        this.retainUnresolvedExecution(path, operation);
        return;
      case "pending":
        throw new TypeError("Execution settlement is not a validated outcome");
    }
  }

  // 
  async recover(
    path: TaskDeliveryTransportPathParams,
    operation: RecoverableOperationBrowserState,
  ): Promise<void> {
    const entry = this.match(path, operation);
    if (entry.operation.phase !== "uncertain") {
      throw new Error("Only an unresolved Task execution can be recovered");
    }

    const retained = entry.operation;
    const origin = entry.path;
    const raw = await this.execution.readExecutionOutcome(retained.command, {
      actorId: retained.command.actorId,
      workspaceId: origin.workspace_id,
      projectId: origin.project_id,
      sprintId: origin.sprint_id,
      taskId: origin.task_id,
    });
    if (!this.isActive()) throw new Error("The Task execution session is no longer current");
    const result = outcomeFrom(raw, origin, retained.command);
    this.reconcileRecoveredOutcome(origin, retained, result);
  }

  reconcileOutcome(
    path: TaskDeliveryTransportPathParams,
    operation: RecoverableOperationBrowserState,
  ): void {
    this.settle(path, operation);
  }

  // 
  onSettled(
    data: TaskExecutionTransportReceipt | undefined,
    error: unknown,
  ): void {
    const context = this.settlementContext;
    if (context === undefined) {
      throw new Error("Task execution settlement requires its submission context");
    }
    const entry = this.match(context.path, context.operation);
    if (entry.operation.phase !== "pending") {
      throw new Error("Task execution settlement is no longer pending");
    }

    if (error !== null && error !== undefined) {
      if (error instanceof TaskExecutionCommandError && error.outcome !== "uncertain") {
        this.settle(context.path, {
          command: entry.operation.command,
          phase: error.outcome,
          receipt: null,
        });
        return;
      }
      this.retainUnresolvedExecution(context.path, context.operation);
      return;
    }
    if (data === undefined) {
      this.retainUnresolvedExecution(context.path, context.operation);
      throw new TypeError("Task execution settled without a receipt");
    }

    let receipt: TaskExecutionTransportReceipt;
    try {
      receipt = receiptFrom(data, context.path, entry.operation.command);
    } catch (receiptError) {
      this.retainUnresolvedExecution(context.path, context.operation);
      throw receiptError;
    }
    this.settle(context.path, {
      command: entry.operation.command,
      phase: "confirmed",
      receipt: receiptRecord(receipt),
    });
  }

  // 
  reconcileConfirmedExecution(
    path: TaskDeliveryTransportPathParams,
    operation: RecoverableOperationBrowserState,
  ): void {
    const entry = this.match(path, operation);
    if (operation.phase !== "confirmed" || operation.receipt === null) {
      throw new TypeError("Confirmed Task execution requires a receipt");
    }
    const receipt = receiptFrom(operation.receipt, entry.path, entry.operation.command);

    if (entry.operation.phase === "confirmed") {
      if (!sameValue(entry.operation.receipt, receiptRecord(receipt))) {
        throw new TypeError("Confirmed Task execution receipt changed");
      }
    } else {
      this.requireActive(entry);
      if (receipt.revision < entry.task.revision) {
        throw new TypeError("Task execution receipt is older than the projection");
      }
      this.put({
        ...entry,
        task: snapshot({
          ...entry.task,
          workflowStatus: receipt.workflowStatus,
          completionPercentage: receipt.completionPercentage,
          completed: receipt.completed,
          revision: receipt.revision,
        }),
        operation: snapshot({
          command: entry.operation.command,
          phase: "confirmed",
          receipt: receiptRecord(receipt),
        }),
      });
    }

    reconcileTaskExecution(this.client, {
      actorId: entry.operation.command.actorId,
      sessionId: entry.sessionId,
      workspaceId: path.workspace_id,
      projectId: path.project_id,
      sprintId: path.sprint_id,
      taskId: path.task_id,
    }, receipt);
  }

  retainUnresolvedExecution(
    path: TaskDeliveryTransportPathParams,
    operation: RecoverableOperationBrowserState,
  ): void {
    const entry = this.match(path, operation);
    if (entry.operation.phase === "uncertain") {
      return;
    }
    this.requireActive(entry);
    this.put({
      ...entry,
      operation: snapshot({
        command: entry.operation.command,
        phase: "uncertain",
        receipt: null,
      }),
    });
  }

  reconcileRecoveredOutcome(
    path: TaskDeliveryTransportPathParams,
    operation: RecoverableOperationBrowserState,
    result: OperationOutcomeTransportResponse,
  ): void {
    const entry = this.match(path, operation);
    if (entry.operation.phase !== "uncertain") {
      throw new Error("Task execution is not unresolved");
    }
    const outcome = outcomeFrom(result, entry.path, entry.operation.command);
    if (outcome.state === "rejected") {
      this.settle(entry.path, {
        command: entry.operation.command,
        phase: "rejected",
        receipt: null,
      });
      return;
    }

    this.settle(entry.path, {
      command: entry.operation.command,
      phase: "confirmed",
      receipt: receiptRecord(outcome.receipt),
    });
  }

  // 
  reconcilePopupResult(
    path: TaskDeliveryTransportPathParams,
    operation: RecoverableOperationBrowserState,
  ): void {
    this.settle(path, operation);
  }

  private match(
    path: TaskDeliveryTransportPathParams,
    operation: RecoverableOperationBrowserState,
  ): Entry {
    if (!this.isActive()) throw new Error("The Task execution session is no longer current");
    const entry = this.store.entries.get(pathKey(path));
    const committed = getCommittedSession();
    if (
      entry === undefined ||
      committed === null || committed.accountId !== entry.operation.command.actorId ||
      committed.sessionId !== entry.sessionId || committed.originatingAttemptId !== entry.originatingAttemptId ||
      !sameCommand(entry.operation.command, operation.command)
    ) {
      throw new Error("Task execution operation does not match its retained origin");
    }
    return entry;
  }

  private requireActive(entry: Entry): void {
    if (
      entry.operation.phase !== "pending" &&
      entry.operation.phase !== "uncertain"
    ) {
      throw new Error("Task execution operation is already settled");
    }
  }

  private put(entry: Entry): void {
    const retained = snapshot(entry);
    this.store.entries.set(pathKey(retained.path), retained);
    this.store.ledger = freezeDeep({
      entries: Array.from(this.store.entries.values(), (item) => ({
        workspaceId: item.path.workspace_id,
        projectId: item.path.project_id,
        sprintId: item.path.sprint_id,
        taskId: item.path.task_id,
        operation: item.operation,
      })),
    });
    for (const listener of this.store.listeners) {
      listener();
    }
  }
}

// 
