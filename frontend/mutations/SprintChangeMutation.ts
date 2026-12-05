import { MutationObserver } from "@tanstack/react-query";
import { ApiResponseOutcomeInterpreter } from "../api/ApiResponseOutcomeInterpreter";
import { SharedApiClient } from "../api/SharedApiClient";
import { SprintLifecycleInterface, parseSprintCommandReceipt } from "../api/SprintLifecycleInterface";
import type {
  OperationOutcomeTransportResponse,
  SprintCommandTransportReceipt,
} from "../api/operationSchemas";
import type {
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  SprintPlanningSummaryBrowserProjection,
} from "../models/browserProjections";
import { SprintLifecycleServerStateMachine } from "../models/serverSprintEvidence";
import { planningQueryKeys, queryClient, type QueryClient } from "../queries/QueryClient";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";
import type {
  RecoverableCommandBrowserValue,
  RecoverableOperationBrowserState,
  SprintEditCoordinationBrowserLedger,
} from "../state/operationCoordination";

export type SprintCreationSubmission = Readonly<{
  actorId: string;
  workspaceId: string;
  projectId: string;
  teamId: string;
  name: string;
  goal: string;
  startDate: string;
  endDate: string;
  command: RecoverableCommandBrowserValue;
}>;

export type MutationOutcome =
  | SprintCommandTransportReceipt
  | OperationOutcomeTransportResponse
  | RecoverableOperationBrowserState;

type FailureKind = "denied" | "conflict" | "rejected" | "failed" | "uncertain";

type ProjectOrigin = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  projectId: string;
}>;

export type SprintCommandTarget = Readonly<Pick<SprintPlanningSummaryBrowserProjection,
  "actorId" | "workspaceId" | "projectId" | "sprintId" | "state" | "revision"> &
  Partial<Pick<SprintPlanningSummaryBrowserProjection, "name" | "startDate" | "endDate">>>;

type RecordBase = {
  command: RecoverableCommandBrowserValue;
  origin: ProjectOrigin;
  operation: RecoverableOperationBrowserState;
  failure: Readonly<{ kind: FailureKind; error: unknown }> | null;
};

type CommandRecord =
  | (RecordBase & {
      kind: "create";
      submission: SprintCreationSubmission;
      sprint: null;
    })
  | (RecordBase & {
      kind: "edit" | "transition" | "capacity";
      submission: null;
      sprint: SprintCommandTarget;
    });

type Options = Readonly<{
  context?: AcceptedWorkspaceDeliveryContextBrowserProjection;
  lifecycle?: SprintLifecycleInterface;
  client?: SharedApiClient;
  queryClient?: QueryClient;
}>;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function validateDate(value: string): void {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000-")) {
    throw new TypeError("Expected a canonical calendar date");
  }
  const date = new Date(`${value}T00:00:00.000Z`);
  if (Number.isNaN(date.getTime()) || date.toISOString().slice(0, 10) !== value) {
    throw new TypeError("Invalid calendar date");
  }
}

function validateUnicode(value: string): void {
  for (let index = 0; index < value.length; index += 1) {
    const unit = value.charCodeAt(index);
    if (unit >= 0xd800 && unit <= 0xdbff) {
      const next = value.charCodeAt(index + 1);
      if (next < 0xdc00 || next > 0xdfff || Number.isNaN(next)) {
        throw new TypeError("JSON strings cannot contain unpaired surrogates");
      }
      index += 1;
    } else if (unit >= 0xdc00 && unit <= 0xdfff) {
      throw new TypeError("JSON strings cannot contain unpaired surrogates");
    }
  }
}

function jsonString(value: string): string {
  validateUnicode(value);
  return JSON.stringify(value);
}

function canonicalize(value: unknown, ancestors: Set<object>): string {
  if (value === null) return "null";
  if (typeof value === "string") return jsonString(value);
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "number") {
    if (!Number.isFinite(value)) throw new TypeError("JSON numbers must be finite");
    return JSON.stringify(value);
  }
  if (typeof value !== "object") {
    throw new TypeError("Unsupported JSON value");
  }
  if (ancestors.has(value)) throw new TypeError("JSON values cannot be cyclic");
  if (Object.getOwnPropertySymbols(value).length !== 0) {
    throw new TypeError("JSON objects cannot have symbol properties");
  }

  ancestors.add(value);
  try {
    if (Array.isArray(value)) {
      const entries: string[] = [];
      for (let index = 0; index < value.length; index += 1) {
        if (!Object.prototype.hasOwnProperty.call(value, index)) {
          throw new TypeError("JSON arrays cannot contain holes");
        }
        entries.push(canonicalize(value[index], ancestors));
      }
      return `[${entries.join(",")}]`;
    }

    const prototype = Object.getPrototypeOf(value);
    if (prototype !== Object.prototype && prototype !== null) {
      throw new TypeError("JSON objects must be plain objects");
    }

    const entries: string[] = [];
    for (const key of Object.keys(value).sort()) {
      const descriptor = Object.getOwnPropertyDescriptor(value, key);
      if (descriptor === undefined || !("value" in descriptor)) {
        throw new TypeError("JSON properties must contain values");
      }
      entries.push(
        `${jsonString(key)}:${canonicalize(descriptor.value, ancestors)}`,
      );
    }
    return `{${entries.join(",")}}`;
  } finally {
    ancestors.delete(value);
  }
}

async function digestEnvelope(
  envelope: RecoverableCommandBrowserValue["envelope"],
): Promise<string> {
  const bytes = new TextEncoder().encode(canonicalize(envelope, new Set<object>()));
  const digest = await globalThis.crypto.subtle.digest("SHA-256", bytes);
  const hex = Array.from(new Uint8Array(digest), (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
  return `sha256=${hex}`;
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
    left.intentDigest === right.intentDigest
  );
}

function sameOperationIdentity(
  left: RecoverableCommandBrowserValue,
  right: RecoverableCommandBrowserValue,
): boolean {
  return left.actorId === right.actorId && left.workspaceId === right.workspaceId &&
    left.operationKind === right.operationKind && left.operationId === right.operationId;
}

function validateCommand(command: RecoverableCommandBrowserValue): void {
  if (
    command.envelope.version !== 1 ||
    command.operationKind !== command.envelope.operationKind ||
    !/^sha256=[0-9a-f]{64}$/.test(command.intentDigest)
  ) {
    throw new TypeError("Invalid recoverable Sprint command");
  }
  const revisions = new Set<string>();
  for (const revision of command.envelope.expectedRevisions) {
    const key = JSON.stringify([revision.resourceType, revision.resourceId]);
    if (revisions.has(key)) {
      throw new TypeError("Duplicate expected revision resource");
    }
    revisions.add(key);
  }
}

function readReceipt(value: unknown, record: CommandRecord): SprintCommandTransportReceipt {
  const receipt = parseSprintCommandReceipt(value);
  if (
    receipt.operationId !== record.command.operationId ||
    receipt.projectId !== record.origin.projectId || receipt.kind !== record.kind ||
    (record.kind !== "create" && receipt.sprintId !== record.sprint.sprintId) ||
    (receipt.kind === "transition" && receipt.lifecycleEvent.actorId !== record.command.actorId) ||
    (record.kind === "create" && receipt.kind === "create" &&
      (receipt.teamId !== record.submission.teamId ||
       receipt.startDate !== record.submission.startDate || receipt.endDate !== record.submission.endDate))
  ) {
    throw new Error("Sprint receipt does not match its originating command");
  }
  const envelope = record.command.envelope;
  if (envelope.operationKind === "sprint.create" && receipt.kind === "create") {
    if (receipt.teamId !== envelope.intent.teamId || receipt.startDate !== envelope.intent.startDate ||
        receipt.endDate !== envelope.intent.endDate) {
      throw new Error("Sprint creation receipt does not match its intent");
    }
  } else if (envelope.operationKind === "sprint.edit" && receipt.kind === "edit") {
    if (record.kind !== "create" && receipt.state !== record.sprint.state) {
      throw new Error("Sprint edit receipt changed the lifecycle state");
    }
    if (Object.keys(receipt.changedFields).length !== Object.keys(envelope.intent).length) {
      throw new Error("Sprint edit receipt omits an intended field");
    }
    for (const [field, value] of Object.entries(receipt.changedFields)) {
      if (!Object.hasOwn(envelope.intent, field) ||
          envelope.intent[field as keyof typeof envelope.intent] !== value) {
        throw new Error("Sprint edit receipt does not match its intent");
      }
    }
    for (const field of ["startDate", "endDate"] as const) {
      if (!Object.hasOwn(receipt.changedFields, field) &&
          receipt.currentInterval[field] !== receipt.previousInterval[field]) {
        throw new Error("Sprint edit receipt changed an unreported date");
      }
    }
    if (record.kind !== "create" &&
        (receipt.previousInterval.startDate !== record.sprint.startDate ||
         receipt.previousInterval.endDate !== record.sprint.endDate)) {
      throw new Error("Sprint edit receipt does not match its originating interval");
    }
  } else if (envelope.operationKind === "sprint.transition" && receipt.kind === "transition") {
    if (receipt.state !== envelope.intent.targetState ||
        (record.kind !== "create" && receipt.previousState !== record.sprint.state)) {
      throw new Error("Sprint transition receipt does not match its intent");
    }
  } else if (envelope.operationKind === "sprint.capacity" && receipt.kind === "capacity") {
    if (receipt.pointCapacity !== envelope.intent.pointCapacity ||
        (record.kind !== "create" && receipt.state !== record.sprint.state)) {
      throw new Error("Sprint capacity receipt does not match its intent");
    }
  } else {
    throw new Error("Sprint receipt kind does not match its command");
  }
  if (envelope.operationKind !== "sprint.create" &&
      receipt.revision !== envelope.expectedRevisions[0]?.revision + 1) {
    throw new Error("Sprint receipt revision does not match its intent");
  }
  return receipt;
}

function receiptState(
  command: RecoverableCommandBrowserValue,
  receipt: SprintCommandTransportReceipt,
): RecoverableOperationBrowserState {
  return {
    command,
    phase: "confirmed",
    receipt: { ...receipt },
  };
}

export class SprintChangeMutation {
  private context: AcceptedWorkspaceDeliveryContextBrowserProjection | undefined;
  private readonly lifecycle: SprintLifecycleInterface;
  private readonly queryClient: QueryClient;
  private readonly interpreter = new ApiResponseOutcomeInterpreter();
  private readonly records: CommandRecord[] = [];
  private readonly listeners = new Set<() => void>();

  constructor(options: Options = {}) {
    this.context = options.context;
    this.lifecycle = options.lifecycle ?? new SprintLifecycleInterface(options.client ?? new SharedApiClient());
    this.queryClient = options.queryClient ?? queryClient;
  }

  setContext(context: AcceptedWorkspaceDeliveryContextBrowserProjection): void {
    this.context = context;
  }

  subscribe(listener: () => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  get operations(): readonly RecoverableOperationBrowserState[] {
    return this.records.map((record) => record.operation);
  }

  get editLedger(): SprintEditCoordinationBrowserLedger {
    return {
      entries: this.records.flatMap((record) => {
        if (
          record.kind === "create" ||
          (record.operation.phase !== "pending" &&
            record.operation.phase !== "uncertain")
        ) {
          return [];
        }
        return [{
          workspaceId: record.origin.workspaceId,
          projectId: record.origin.projectId,
          sprintId: record.sprint.sprintId,
          operation: record.operation,
        }];
      }),
    };
  }

  getFailure(
    command: RecoverableCommandBrowserValue,
  ): Readonly<{ kind: FailureKind; error: unknown }> | null {
    return this.findRecord(command).failure;
  }

  // 
  async create(input: SprintCreationSubmission): Promise<void> {
    const submission = structuredClone(input);
    if (
      !submission.projectId || submission.projectId.trim() !== submission.projectId ||
      !submission.teamId || submission.teamId.trim() !== submission.teamId ||
      !submission.name.trim()
    ) {
      throw new TypeError("A Project, resolved Team and Sprint name are required");
    }
    validateDate(submission.startDate);
    validateDate(submission.endDate);
    if (submission.startDate > submission.endDate) {
      throw new TypeError("Sprint start date must not follow its end date");
    }

    const origin = this.origin(
      submission.actorId,
      submission.workspaceId,
      submission.projectId,
    );
    this.validateIdentity(submission.command, origin, "create", null);
    const envelope = submission.command.envelope;
    if (envelope.operationKind !== "sprint.create" ||
        Object.keys(envelope.intent).length !== 5 ||
        envelope.intent.teamId !== submission.teamId || envelope.intent.name !== submission.name ||
        envelope.intent.goal !== submission.goal || envelope.intent.startDate !== submission.startDate ||
        envelope.intent.endDate !== submission.endDate) {
      throw new TypeError("Sprint creation intent does not match its captured draft");
    }
    this.assertAvailable(submission.command, null);
    const record: CommandRecord = {
      kind: "create",
      submission,
      sprint: null,
      origin,
      command: submission.command,
      operation: { command: submission.command, phase: "pending", receipt: null },
      failure: null,
    };
    await this.execute(record, () =>
      this.lifecycle.createSprint(origin, record.command),
    );
  }

  // 
  async edit(
    sprint: SprintCommandTarget,
    command: RecoverableCommandBrowserValue,
  ): Promise<void> {
    if (sprint.state !== "draft" && sprint.state !== "planned") {
      throw new TypeError("Only Draft or Planned Sprints can be edited");
    }
    const record = this.sprintRecord("edit", sprint, command);
    const origin = { ...record.origin, sprintId: record.sprint.sprintId };
    await this.execute(record, () =>
      this.lifecycle.editSprint(origin, record.command),
    );
  }

  // 
  async transition(
    sprint: SprintCommandTarget,
    command: RecoverableCommandBrowserValue,
  ): Promise<void> {
    const record = this.sprintRecord("transition", sprint, command);
    const origin = { ...record.origin, sprintId: record.sprint.sprintId };
    await this.execute(record, () =>
      this.lifecycle.transition(origin, record.command),
    );
  }

  // 
  async savePointCapacity(
    sprint: SprintCommandTarget,
    command: RecoverableCommandBrowserValue,
  ): Promise<void> {
    const record = this.sprintRecord("capacity", sprint, command);
    const origin = { ...record.origin, sprintId: record.sprint.sprintId };
    await this.execute(record, () =>
      this.lifecycle.pointCapacity(origin, record.command),
    );
  }

  settleCreation(input: SprintCreationSubmission, outcome: MutationOutcome): void {
    const record = this.findRecord(input.command);
    if (
      record.kind !== "create" ||
      record.submission.actorId !== input.actorId ||
      record.submission.workspaceId !== input.workspaceId ||
      record.submission.projectId !== input.projectId ||
      record.submission.teamId !== input.teamId ||
      record.submission.name !== input.name ||
      record.submission.goal !== input.goal ||
      record.submission.startDate !== input.startDate ||
      record.submission.endDate !== input.endDate
    ) {
      throw new Error("Creation settlement does not match its originating draft");
    }

    if ("command" in outcome) {
      this.requireOwnedOperation(record, outcome);
      this.reconcile(outcome);
      return;
    }
    if ("receipt" in outcome) {
      this.settleRecovered(record, outcome);
      return;
    }
    if (record.operation.phase !== "pending") {
      throw new Error("Only a pending Sprint creation accepts its direct receipt");
    }
    let receipt: SprintCommandTransportReceipt;
    try {
      receipt = readReceipt(outcome, record);
    } catch (error) {
      this.setFailure(record, "uncertain", error);
      throw error;
    }
    record.operation = receiptState(record.command, receipt);
    record.failure = null;
    this.reconcileConfirmed(record.operation);
    this.notify();
  }

  settleEdit(
    sprint: SprintCommandTarget,
    operation: RecoverableOperationBrowserState,
  ): void {
    this.settleSprint("edit", sprint, operation);
  }

  settleTransition(
    sprint: SprintCommandTarget,
    operation: RecoverableOperationBrowserState,
  ): void {
    this.settleSprint("transition", sprint, operation);
  }

  settleCapacity(
    sprint: SprintCommandTarget,
    operation: RecoverableOperationBrowserState,
  ): void {
    this.settleSprint("capacity", sprint, operation);
  }

  // 
  onSettled(
    data: SprintCommandTransportReceipt | undefined,
    error: unknown,
    command?: RecoverableCommandBrowserValue,
  ): void {
    const record = command === undefined
      ? this.findPendingForSettlement(data)
      : this.findRecord(command);

    if (record.operation.phase !== "pending") {
      throw new Error("Sprint command is not pending");
    }

    if (data !== undefined && (error === null || error === undefined)) {
      let receipt: SprintCommandTransportReceipt;
      try {
        receipt = readReceipt(data, record);
      } catch (receiptError) {
        this.setFailure(record, "uncertain", receiptError);
        throw receiptError;
      }
      record.operation = receiptState(record.command, receipt);
      record.failure = null;
      this.routeSettlement(record);
      this.notify();
      return;
    }

    if (data !== undefined) {
      const settlementError = new Error("Sprint settlement contains both data and error");
      this.setFailure(record, "uncertain", settlementError);
      throw settlementError;
    }

    const source =
      error instanceof Error && "response" in error && error.response instanceof Response
        ? error.response
        : error;
    const interpreted = this.interpreter.interpret(source);
    if (interpreted.kind === "transport-error") {
      this.setFailure(record, "uncertain", error);
      return;
    }
    const status = interpreted.status;
    const kind: FailureKind =
      status === 409 ? "conflict" :
      status === 401 || status === 403 ? "denied" :
      status === 400 || status === 422 ? "rejected" :
      "uncertain";
    this.setFailure(record, kind, error);
  }

  reconcileConfirmed(operation: RecoverableOperationBrowserState): void {
    const record = this.findRecord(operation.command);
    this.requireOwnedOperation(record, operation);
    if (operation.phase !== "confirmed" || operation.receipt === null) {
      throw new Error("A matching confirmed Sprint receipt is required");
    }
    const receipt = readReceipt(operation.receipt, record);
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    if (current === null || current.actorId !== record.origin.actorId ||
        current.sessionId !== record.origin.sessionId || current.workspaceId !== record.origin.workspaceId) return;
    const scope = { ...record.origin, sprintId: receipt.sprintId };
    void this.queryClient.invalidateQueries({ queryKey: planningQueryKeys.sprintDetails(scope), exact: true });
    if (receipt.kind === "edit" &&
        (receipt.previousInterval.startDate !== receipt.currentInterval.startDate ||
         receipt.previousInterval.endDate !== receipt.currentInterval.endDate)) {
      void this.queryClient.invalidateQueries({ queryKey: planningQueryKeys.scheduledCapacity(scope), exact: true });
    }
    if (receipt.kind === "transition") {
      void this.queryClient.invalidateQueries({ queryKey: planningQueryKeys.history(scope), exact: true });
    }
    const intervals = receipt.kind === "create" ? [receipt] : receipt.kind === "edit"
      ? [receipt.previousInterval, receipt.currentInterval]
      : record.sprint?.startDate !== undefined && record.sprint.endDate !== undefined
        ? [{ startDate: record.sprint.startDate, endDate: record.sprint.endDate }] : [];
    void this.queryClient.invalidateQueries({ predicate: ({ queryKey: key }) => {
      if (key[0] !== "plan-calendar" || key[1] !== scope.actorId || key[2] !== scope.sessionId ||
          key[3] !== scope.workspaceId || (key[4] !== null && key[4] !== scope.projectId) ||
          typeof key[5] !== "string" || typeof key[6] !== "string") return false;
      return intervals.length === 0 || intervals.some((interval) => interval.startDate <= (key[6] as string) && interval.endDate >= (key[5] as string));
    } });
    if (receipt.kind === "transition") {
      void this.queryClient.invalidateQueries({ predicate: ({ queryKey: key }) => {
        if (key[0] !== "delivery-report" || key[1] !== scope.sessionId || !isRecord(key[2])) return false;
        const selection = key[2];
        if (selection.actorId !== scope.actorId || selection.workspaceId !== scope.workspaceId ||
            (selection.projectId !== null && selection.projectId !== scope.projectId) ||
            !Array.isArray(selection.sprintIds)) return false;
        return selection.sprintIds.length === 0 || selection.sprintIds.includes(scope.sprintId) ||
          (Array.isArray(selection.comparisonSprintIds) && selection.comparisonSprintIds.includes(scope.sprintId));
      } });
    }
  }

  reconcileFailure(operation: RecoverableOperationBrowserState): void {
    const record = this.findRecord(operation.command);
    this.requireOwnedOperation(record, operation);
    if (
      operation.phase !== "rejected" &&
      operation.phase !== "failed" &&
      operation.phase !== "uncertain"
    ) {
      throw new Error("A failed or uncertain Sprint operation is required");
    }
    // Plan owns the originating draft and date-handle preview.
  }

  async recoverOutcome(operation: RecoverableOperationBrowserState): Promise<void> {
    const record = this.findRecord(operation.command);
    this.requireOwnedOperation(record, operation);
    if (operation.phase !== "uncertain") {
      throw new Error("Only an uncertain Sprint operation can be recovered");
    }
    const current = this.origin(record.command.actorId, record.command.workspaceId, record.origin.projectId);
    if (current.sessionId !== record.origin.sessionId) throw new Error("Sprint recovery session changed");
    const outcome = await this.lifecycle.readOutcome(record.command);
    this.requireOwnedOperation(record, operation);
    this.settleRecovered(record, outcome);
  }

  private settleRecovered(record: CommandRecord, outcome: unknown): void {
    if (record.operation.phase !== "uncertain") {
      throw new Error("Only an uncertain Sprint operation can be recovered");
    }
    const active = UseWorkspaceUiStore.getState().acceptedContext;
    if (active === null || active.actorId !== record.origin.actorId ||
        active.sessionId !== record.origin.sessionId || active.workspaceId !== record.origin.workspaceId) {
      throw new Error("Sprint recovery origin changed");
    }
    if (!isRecord(outcome) || outcome.operationKind !== record.command.operationKind ||
        outcome.operationId !== record.command.operationId || outcome.intentDigest !== record.command.intentDigest) {
      throw new Error("Sprint outcome does not match its originating command");
    }
    if (outcome.state === "rejected" && outcome.receipt === null) {
      this.setFailure(record, "rejected", new Error("Sprint command was rejected"));
      return;
    }
    if (outcome.state !== "confirmed") {
      throw new Error("Sprint outcome lacks terminal evidence");
    }
    const receipt = readReceipt(outcome.receipt, record);
    record.operation = receiptState(record.command, receipt);
    record.failure = null;
    this.routeSettlement(record);
    this.notify();
  }

  private origin(actorId: string, workspaceId: string, projectId: string): ProjectOrigin {
    const context = this.context;
    if (
      context === undefined ||
      context.actorId !== actorId ||
      context.workspaceId !== workspaceId
    ) {
      throw new Error("Matching accepted session and workspace context is required");
    }
    return { actorId, sessionId: context.sessionId, workspaceId, projectId };
  }

  private validateIdentity(
    command: RecoverableCommandBrowserValue,
    origin: ProjectOrigin,
    kind: CommandRecord["kind"],
    sprint: SprintCommandTarget | null,
  ): void {
    validateCommand(command);
    const envelope = command.envelope;
    const scope = envelope.scope;
    const expectedKind = `sprint.${kind}`;
    if (command.actorId !== origin.actorId || command.workspaceId !== origin.workspaceId ||
        command.operationKind !== expectedKind || envelope.operationKind !== expectedKind ||
        !command.operationId || command.operationId.trim() !== command.operationId ||
        scope.actorId !== origin.actorId || scope.workspaceId !== origin.workspaceId ||
        scope.projectId !== origin.projectId ||
        (sprint === null ? scope.sprintId !== undefined : scope.sprintId !== sprint.sprintId) ||
        Object.keys(scope).length !== (sprint === null ? 3 : 4)) {
      throw new TypeError("Command identity does not match its origin");
    }
    const revisions = envelope.expectedRevisions;
    const revision = revisions[0];
    if (revisions.length !== 1 || revision === undefined ||
        Object.keys(revision).length !== 3 ||
        revision.resourceType !== (sprint === null ? "project" : "sprint") ||
        revision.resourceId !== (sprint?.sprintId ?? origin.projectId) ||
        !Number.isSafeInteger(revision.revision) || revision.revision < 0 ||
        (sprint !== null && revision.revision !== sprint.revision)) {
      throw new TypeError("Command does not carry its captured resource revision");
    }
  }

  private sprintRecord(
    kind: "edit" | "transition" | "capacity",
    sprintInput: SprintCommandTarget,
    commandInput: RecoverableCommandBrowserValue,
  ): Extract<CommandRecord, { kind: "edit" | "transition" | "capacity" }> {
    const sprint = structuredClone(sprintInput);
    const command = structuredClone(commandInput);
    const origin = this.origin(sprint.actorId, sprint.workspaceId, sprint.projectId);
    this.validateIdentity(command, origin, kind, sprint);
    const envelope = command.envelope;
    if (envelope.operationKind === "sprint.edit") {
      if (sprint.startDate === undefined || sprint.endDate === undefined || sprint.name === undefined)
        throw new TypeError("Sprint edit requires current name and dates");
      const intent = envelope.intent;
      const keys = Object.keys(intent);
      if (keys.length === 0 || keys.some((key) =>
        !["name", "goal", "startDate", "endDate"].includes(key) ||
        typeof intent[key as keyof typeof intent] !== "string") ||
        (intent.name !== undefined && !intent.name.trim())) {
        throw new TypeError("Invalid Sprint edit intent");
      }
      if (intent.startDate !== undefined) validateDate(intent.startDate);
      if (intent.endDate !== undefined) validateDate(intent.endDate);
      if ((intent.startDate ?? sprint.startDate) > (intent.endDate ?? sprint.endDate)) {
        throw new TypeError("Sprint start date must not follow its end date");
      }
      if (intent.goal === undefined &&
          (intent.name === undefined || intent.name === sprint.name) &&
          (intent.startDate === undefined || intent.startDate === sprint.startDate) &&
          (intent.endDate === undefined || intent.endDate === sprint.endDate)) {
        throw new TypeError("Sprint edit contains no changed fields");
      }
    } else if (envelope.operationKind === "sprint.transition") {
      if (Object.keys(envelope.intent).length !== 1 ||
          !SprintLifecycleServerStateMachine.LEGAL_TRANSITIONS.some(
            ([from, to]) => from === sprint.state && to === envelope.intent.targetState,
          )) {
        throw new TypeError("Invalid Sprint lifecycle transition");
      }
    } else if (envelope.operationKind === "sprint.capacity") {
      const value = envelope.intent.pointCapacity;
      if (Object.keys(envelope.intent).length !== 1 || typeof value !== "number" ||
          !Number.isFinite(value) || value < 0) {
        throw new TypeError("Invalid Sprint point capacity");
      }
    } else {
      throw new TypeError("Invalid Sprint command intent");
    }
    this.assertAvailable(command, sprint);
    return {
      kind,
      sprint,
      submission: null,
      origin,
      command,
      operation: { command, phase: "pending", receipt: null },
      failure: null,
    };
  }

  private assertAvailable(
    command: RecoverableCommandBrowserValue,
    sprint: SprintCommandTarget | null,
  ): void {
    for (const record of this.records) {
      if (sameOperationIdentity(record.command, command)) {
        throw new Error("Sprint operation identity is already retained");
      }
      if (record.operation.phase !== "pending" && record.operation.phase !== "uncertain") {
        continue;
      }
      if (sprint === null && record.kind === "create") {
        throw new Error("A Sprint creation is pending or unresolved");
      }
      if (
        sprint !== null &&
        record.kind !== "create" &&
        record.origin.workspaceId === sprint.workspaceId &&
        record.origin.projectId === sprint.projectId &&
        record.sprint.sprintId === sprint.sprintId
      ) {
        throw new Error("A Sprint operation is pending or unresolved");
      }
    }
  }

  private async execute(
    record: CommandRecord,
    send: () => Promise<SprintCommandTransportReceipt>,
  ): Promise<void> {
    this.records.push(record);
    this.notify();

    try {
      const digest = await digestEnvelope(record.command.envelope);
      if (digest !== record.command.intentDigest) {
        throw new TypeError("Command digest does not match its envelope");
      }
    } catch (error) {
      this.setFailure(record, "failed", error);
      throw error;
    }

    const observer = new MutationObserver<SprintCommandTransportReceipt, unknown, void>(
      this.queryClient,
      {
        mutationFn: send,
        onSettled: (data, error) => this.onSettled(data, error, record.command),
      },
    );
    await observer.mutate();
  }

  private setFailure(record: CommandRecord, kind: FailureKind, error: unknown): void {
    record.failure = { kind, error };
    record.operation = {
      command: record.command,
      phase: kind === "uncertain" ? "uncertain" : kind === "failed" ? "failed" : "rejected",
      receipt: null,
    };
    this.routeSettlement(record);
    this.notify();
  }

  private routeSettlement(record: CommandRecord): void {
    if (record.kind === "create") {
      this.settleCreation(record.submission, record.operation);
    } else if (record.kind === "edit") {
      this.settleEdit(record.sprint, record.operation);
    } else if (record.kind === "transition") {
      this.settleTransition(record.sprint, record.operation);
    } else {
      this.settleCapacity(record.sprint, record.operation);
    }
  }

  private settleSprint(
    kind: "edit" | "transition" | "capacity",
    sprint: SprintCommandTarget,
    operation: RecoverableOperationBrowserState,
  ): void {
    const record = this.findRecord(operation.command);
    if (
      record.kind !== kind ||
      record.sprint.actorId !== sprint.actorId ||
      record.sprint.workspaceId !== sprint.workspaceId ||
      record.sprint.projectId !== sprint.projectId ||
      record.sprint.sprintId !== sprint.sprintId ||
      record.sprint.revision !== sprint.revision
    ) {
      throw new Error("Sprint settlement does not match its origin");
    }
    this.requireOwnedOperation(record, operation);
    this.reconcile(operation);
  }

  private reconcile(operation: RecoverableOperationBrowserState): void {
    if (operation.phase === "confirmed") {
      this.reconcileConfirmed(operation);
    } else {
      this.reconcileFailure(operation);
    }
  }

  private findRecord(command: RecoverableCommandBrowserValue): CommandRecord {
    const record = this.records.find((entry) => sameCommand(entry.command, command));
    if (record === undefined) throw new Error("Sprint operation is not retained");
    return record;
  }

  private requireOwnedOperation(
    record: CommandRecord,
    operation: RecoverableOperationBrowserState,
  ): void {
    if (record.operation !== operation || !sameCommand(record.command, operation.command)) {
      throw new Error("Sprint operation does not match the retained state");
    }
  }

  private findPendingForSettlement(
    data: SprintCommandTransportReceipt | undefined,
  ): CommandRecord {
    const candidates = this.records.filter(
      (record) =>
        record.operation.phase === "pending" &&
        (data === undefined || record.command.operationId === data.operationId),
    );
    if (candidates.length !== 1) {
      throw new Error("Sprint settlement requires its originating command");
    }
    const record = candidates[0];
    if (record === undefined) throw new Error("Sprint operation is not retained");
    return record;
  }

  private notify(): void {
    for (const listener of this.listeners) listener();
  }
}

// 
