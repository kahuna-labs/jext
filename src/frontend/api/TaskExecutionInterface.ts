import { digestRecoverableEnvelope, SharedApiClient } from "./SharedApiClient";
import { RequestTransportError } from "./ApiResponseOutcomeInterpreter";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";
import type { TaskExecutionCommandEnvelope, TaskExecutionIntent } from "./recoverableCommandContracts";
import type {
  OperationOutcomeTransportResponse,
  TaskExecutionTransportReceipt,
} from "./operationSchemas";
import type { RecoverableCommandBrowserValue } from "../state/operationCoordination";

export type TaskDeliveryScope = Readonly<{
  actorId: string;
  workspaceId: string;
  projectId: string;
  sprintId: string;
  taskId: string;
}>;

type IdentityOrigin = Readonly<{ actorId: string; workspaceId: string; sessionId: string }>;

/** A rejected response or pre-dispatch failure is distinct from uncertainty. */
export class TaskExecutionCommandError extends Error {
  constructor(readonly outcome: "rejected" | "failed" | "uncertain", readonly detail: unknown) {
    super(outcome === "rejected" ? "Task execution was rejected" :
      outcome === "failed" ? "Task execution could not be dispatched" : "Task execution outcome is uncertain");
    this.name = "TaskExecutionCommandError";
  }
}

/** A failed or mismatched recovery read never resolves the retained command. */
export class TaskExecutionRecoveryUnavailableError extends Error {
  constructor(readonly detail: unknown) {
    super("Task execution outcome is unavailable");
    this.name = "TaskExecutionRecoveryUnavailableError";
  }
}

function captureIdentity(origin: TaskDeliveryScope): IdentityOrigin {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  if (current === null || current.actorId !== origin.actorId || current.workspaceId !== origin.workspaceId) {
    throw new Error("The Task execution identity is no longer current");
  }
  return { actorId: current.actorId, workspaceId: current.workspaceId, sessionId: current.sessionId };
}

function assertIdentity(origin: IdentityOrigin): void {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  if (current === null || current.actorId !== origin.actorId ||
      current.workspaceId !== origin.workspaceId || current.sessionId !== origin.sessionId) {
    throw new Error("The Task execution identity is no longer current");
  }
}

function validateCommand(
  command: RecoverableCommandBrowserValue,
  origin: TaskDeliveryScope,
): asserts command is RecoverableCommandBrowserValue<TaskExecutionCommandEnvelope> {
  const envelope = command.envelope;
  const scope = envelope.scope;
  if (
    [origin.actorId, origin.workspaceId, origin.projectId, origin.sprintId, origin.taskId]
      .some((id) => typeof id !== "string" || id.length === 0) ||
    !command.operationId || command.operationId.trim() !== command.operationId ||
    command.actorId !== origin.actorId ||
    command.workspaceId !== origin.workspaceId ||
    Object.keys(envelope).length !== 5 ||
    !["version", "operationKind", "scope", "intent", "expectedRevisions"].every((key) => Object.hasOwn(envelope, key)) ||
    envelope.version !== 1 ||
    command.operationKind !== "task.execution" || envelope.operationKind !== command.operationKind ||
    !isRecord(scope) || Object.keys(scope).length !== 5 ||
    scope.actorId !== origin.actorId || scope.workspaceId !== origin.workspaceId ||
    scope.projectId !== origin.projectId || scope.sprintId !== origin.sprintId || scope.taskId !== origin.taskId
  ) {
    throw new TypeError("Command identity does not match its origin");
  }

  if (!/^sha256=[0-9a-f]{64}$/.test(command.intentDigest)) {
    throw new TypeError("Invalid operation intent digest");
  }

  const intent = envelope.intent;
  if (!isRecord(intent) || Object.keys(intent).length === 0 ||
      Object.keys(intent).some((key) => key !== "workflowStatus" && key !== "completionPercentage")) {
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
  if (Object.hasOwn(intent, "workflowStatus") && Object.hasOwn(intent, "completionPercentage") &&
      (intent.workflowStatus === "done") !== (intent.completionPercentage === 100)) {
    throw new TypeError("Task workflow and completion intent do not agree");
  }

  if (!Array.isArray(envelope.expectedRevisions) || envelope.expectedRevisions.length !== 2) {
    throw new TypeError("Task and workflow revisions are required");
  }
  const revisions = new Set<string>();
  for (const revision of envelope.expectedRevisions) {
    if (!isRecord(revision) || Object.keys(revision).length !== 3 ||
        !Number.isSafeInteger(revision.revision) || (revision.revision as number) < 0 ||
        !((revision.resourceType === "task" && revision.resourceId === origin.taskId) ||
          (revision.resourceType === "project_workflow" && revision.resourceId === origin.projectId)) ||
        revisions.has(revision.resourceType as string)) {
      throw new TypeError("Invalid or duplicate Task execution revision");
    }
    revisions.add(revision.resourceType as string);
  }
}

/** Build a retained command from already-authorized, independently selected fields. */
export async function buildTaskExecutionCommand(input: Readonly<{
  origin: TaskDeliveryScope;
  operationId: string;
  intent: TaskExecutionIntent;
  taskRevision: number;
  workflowRevision: number;
}>): Promise<RecoverableCommandBrowserValue<TaskExecutionCommandEnvelope>> {
  const { origin, operationId, intent, taskRevision, workflowRevision } = structuredClone(input);
  const envelope: TaskExecutionCommandEnvelope = {
    version: 1,
    operationKind: "task.execution",
    scope: { actorId: origin.actorId, workspaceId: origin.workspaceId, projectId: origin.projectId,
      sprintId: origin.sprintId, taskId: origin.taskId },
    intent,
    expectedRevisions: [
      { resourceType: "task", resourceId: origin.taskId, revision: taskRevision },
      { resourceType: "project_workflow", resourceId: origin.projectId, revision: workflowRevision },
    ],
  };
  const command: RecoverableCommandBrowserValue<TaskExecutionCommandEnvelope> = {
    actorId: origin.actorId, workspaceId: origin.workspaceId, operationKind: "task.execution",
    operationId, envelope, intentDigest: await digestRecoverableEnvelope(envelope),
  };
  validateCommand(command, origin);
  return command;
}

function taskPath(origin: TaskDeliveryScope): string {
  return (
    `/api/workspaces/${encodeURIComponent(origin.workspaceId)}` +
    `/projects/${encodeURIComponent(origin.projectId)}` +
    `/sprints/${encodeURIComponent(origin.sprintId)}` +
    `/tasks/${encodeURIComponent(origin.taskId)}`
  );
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function validateReceipt(
  value: unknown,
  command: RecoverableCommandBrowserValue,
  origin: TaskDeliveryScope,
): TaskExecutionTransportReceipt {
  if (!isRecord(value)) {
    throw new TypeError("Invalid Task execution receipt");
  }

  if (
    value.operationId !== command.operationId ||
    value.projectId !== origin.projectId ||
    value.sprintId !== origin.sprintId ||
    value.taskId !== origin.taskId
  ) {
    throw new TypeError("Task execution receipt does not match its origin");
  }

  const status = value.workflowStatus;
  const percentage = value.completionPercentage;
  const completed = value.completed;
  const revision = value.revision;
  const envelope = command.envelope;
  if (envelope.operationKind !== "task.execution") {
    throw new TypeError("Task execution receipt requires an execution command");
  }
  const taskRevision = envelope.expectedRevisions.find((item) => item.resourceType === "task")?.revision;

  if (
    (status !== "backlog" &&
      status !== "in_progress" &&
      status !== "review" &&
      status !== "done") ||
    typeof percentage !== "number" ||
    !Number.isFinite(percentage) ||
    percentage < 0 ||
    percentage > 100 ||
    typeof completed !== "boolean" ||
    typeof revision !== "number" ||
    !Number.isSafeInteger(revision) || revision < 0 ||
    taskRevision === undefined || revision < taskRevision ||
    (envelope.intent.workflowStatus !== undefined && status !== envelope.intent.workflowStatus) ||
    (envelope.intent.completionPercentage !== undefined && percentage !== envelope.intent.completionPercentage) ||
    completed !== (status === "done") ||
    completed !== (percentage === 100)
  ) {
    throw new TypeError("Invalid Task execution receipt state");
  }
  return {
    operationId: command.operationId,
    projectId: origin.projectId,
    sprintId: origin.sprintId,
    taskId: origin.taskId,
    workflowStatus: status,
    completionPercentage: percentage,
    completed,
    revision,
  };
}

export class TaskExecutionInterface {
  constructor(private readonly client = new SharedApiClient()) {}

  async execute(
    command: RecoverableCommandBrowserValue,
    origin: TaskDeliveryScope,
  ): Promise<TaskExecutionTransportReceipt> {
    let retained: RecoverableCommandBrowserValue;
    let scope: TaskDeliveryScope;
    let identity: IdentityOrigin;
    try {
      retained = structuredClone(command);
      scope = structuredClone(origin);
      validateCommand(retained, scope);
      identity = captureIdentity(scope);
    } catch (error) {
      throw new TaskExecutionCommandError("failed", error);
    }

    let response: Response;
    try {
      response = await this.client.sendRecoverableCommand({
        method: "POST",
        path: `${taskPath(scope)}/execution`,
        command: retained,
      });
    } catch (error) {
      throw new TaskExecutionCommandError(error instanceof RequestTransportError ? "uncertain" : "failed", error);
    }

    try {
      assertIdentity(identity);
    } catch (error) {
      throw new TaskExecutionCommandError("uncertain", error);
    }
    if (!response.ok) {
      const rejected = [400, 401, 403, 404, 409, 422].includes(response.status);
      throw new TaskExecutionCommandError(rejected ? "rejected" : "uncertain", response);
    }

    try {
      const receipt: unknown = await response.json();
      assertIdentity(identity);
      return validateReceipt(receipt, retained, scope);
    } catch (error) {
      throw new TaskExecutionCommandError("uncertain", error);
    }
  }

  async readExecutionOutcome(
    command: RecoverableCommandBrowserValue,
    origin: TaskDeliveryScope,
  ): Promise<OperationOutcomeTransportResponse> {
    try {
      const retained = structuredClone(command);
      const scope = structuredClone(origin);
      validateCommand(retained, scope);
      const identity = captureIdentity(scope);
      if (await digestRecoverableEnvelope(retained.envelope) !== retained.intentDigest) {
        throw new TypeError("Task execution digest does not match its retained envelope");
      }
      assertIdentity(identity);
      const path = `${taskPath(scope)}/execution-outcomes/${encodeURIComponent(retained.operationId)}`;
      const result = await this.client.request(new Request(new URL(path, window.location.origin), {
        method: "GET",
        headers: { "X-Operation-Intent-Digest": retained.intentDigest },
      }), { kind: "recovery" });
      assertIdentity(identity);
      if (result.kind === "transport-error") throw result.error;
      if (!result.response.ok) throw result.response;

      const body: unknown = await result.response.json();
      assertIdentity(identity);
      if (!isRecord(body) || body.operationKind !== retained.operationKind ||
          body.operationId !== retained.operationId || body.intentDigest !== retained.intentDigest) {
        throw new TypeError("Task execution outcome does not match its operation");
      }
      const matching = { operationKind: retained.operationKind, operationId: retained.operationId,
        intentDigest: retained.intentDigest };
      if (body.state === "rejected" && body.receipt === null) {
        return { ...matching, state: "rejected", receipt: null };
      }
      if (body.state === "confirmed") {
        return { ...matching, state: "confirmed", receipt: validateReceipt(body.receipt, retained, scope) };
      }
      throw new TypeError("Invalid Task execution outcome state");
    } catch (error) {
      throw new TaskExecutionRecoveryUnavailableError(error);
    }
  }
}

// 
