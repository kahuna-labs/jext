import { SharedApiClient, type DispatchOrigin } from "./SharedApiClient";
import { ApiResponseOutcomeInterpreter, type ClientResult } from "./ApiResponseOutcomeInterpreter";
import type { SprintLifecycleBrowserCategory } from "../models/browserCategories";
import type { DerivedTaskPointTotalBrowserValue, ScopedControlAccessBrowserProjection, SprintPlanningSummaryBrowserProjection } from "../models/browserProjections";
import type { RecoverableCommandBrowserValue } from "../state/operationCoordination";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";
import type {
  OperationOutcomeTransportResponse,
  SprintCommandTransportReceipt,
} from "./operationSchemas";

type CalendarInput = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  projectId?: string;
  startDate: string;
  endDate: string;
  continuation?: string;
}>;

export type PlanningCalendarPage = Readonly<{
  projects: readonly Readonly<{
    id: string;
    name: string;
    controls?: readonly ScopedControlAccessBrowserProjection[];
    sprints: readonly Readonly<{
      id: string;
      projectId: string;
      name: string;
      startDate: string;
      endDate: string;
      state: SprintLifecycleBrowserCategory;
      revision: number;
      controls?: readonly ScopedControlAccessBrowserProjection[];
    }>[];
  }>[];
  continuation: string | null;
}>;

type ProjectOrigin = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  projectId: string;
}>;

type SprintOrigin = ProjectOrigin &
  Readonly<{
    sprintId: string;
  }>;

export type SprintReadDispatch = Extract<DispatchOrigin, { kind: "automatic" | "explicit" }> & Readonly<{ signal?: AbortSignal }>;

// Undisclosed fields are omitted. The identity is always bound to the read;
// null numeric values represent unavailable facts, not zero.
export type SprintPlanningDetailsTransportResponse = Readonly<{
  summary: Readonly<Pick<SprintPlanningSummaryBrowserProjection, "actorId" | "workspaceId" | "projectId" | "sprintId"> &
    Partial<Omit<SprintPlanningSummaryBrowserProjection, "actorId" | "workspaceId" | "projectId" | "sprintId">>>;
  goal?: string;
  projectName?: string;
  startReady?: boolean;
  controls: readonly ScopedControlAccessBrowserProjection[];
}>;

type HistoryScope = Readonly<{ actorId: string; workspaceId: string; projectId: string; sprintId: string }>;
type FrozenPlanningTask = Readonly<{ taskId?: string; storyPoints?: number; ownerId?: string }>;
export type SprintPlanningHistoryTransportResponse = HistoryScope & (
  | Readonly<{ availability: "unavailable"; complete: false; tasks: readonly [] }>
  | Readonly<{
      availability: "available";
      id?: string;
      capturedAtUtc?: string;
      tasks: readonly FrozenPlanningTask[];
      complete: boolean;
      summary?: Readonly<{ taskCount?: number | null; points?: number | null }>;
    }>
);

class SprintCommandHttpError extends Error {
  readonly status: number;

  constructor(readonly response: Response) {
    super(`Sprint command returned HTTP ${response.status}`);
    this.name = "SprintCommandHttpError";
    this.status = response.status;
  }
}

function validateDateOnly(value: string): void {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000-")) {
    throw new TypeError("Expected a canonical date-only value");
  }

  const date = new Date(`${value}T00:00:00.000Z`);
  if (
    Number.isNaN(date.getTime()) ||
    date.toISOString().slice(0, 10) !== value
  ) {
    throw new TypeError("Invalid calendar date");
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isSprintState(value: unknown): value is SprintLifecycleBrowserCategory {
  return (
    value === "draft" ||
    value === "planned" ||
    value === "active" ||
    value === "completed" ||
    value === "cancelled"
  );
}

function isInterval(value: unknown): boolean {
  if (!isRecord(value) || typeof value.startDate !== "string" || typeof value.endDate !== "string") return false;
  try {
    validateDateOnly(value.startDate);
    validateDateOnly(value.endDate);
    return value.startDate <= value.endDate;
  } catch {
    return false;
  }
}

function isId(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value.trim() === value;
}

function isRevision(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function isControl(value: unknown, actorId: string, workspaceId: string, resourceId: string, revision?: number): value is ScopedControlAccessBrowserProjection {
  return isRecord(value) && value.actorId === actorId && value.workspaceId === workspaceId &&
    value.resourceId === resourceId && isId(value.action) &&
    (value.field === null || typeof value.field === "string") &&
    (value.relationship === null || typeof value.relationship === "string") &&
    (value.decision === "allowed" || value.decision === "denied" || value.decision === "unavailable") &&
    (value.resourceRevision === null || (isRevision(value.resourceRevision) &&
      (revision === undefined || value.resourceRevision === revision))) &&
    (value.workflowRevision === null || isRevision(value.workflowRevision)) &&
    Array.isArray(value.permittedWorkflowDestinations) && value.permittedWorkflowDestinations.every(
      (state: unknown) => state === "backlog" || state === "in_progress" || state === "review" || state === "done",
    );
}

function parseCalendarPage(value: unknown, input: CalendarInput): PlanningCalendarPage {
  if (!isRecord(value) || !Array.isArray(value.projects) ||
      !(value.continuation === null || isId(value.continuation))) {
    throw new TypeError("Invalid planning calendar page");
  }
  const projects = new Set<string>();
  const sprints = new Set<string>();
  for (const project of value.projects) {
    if (!isRecord(project) || !isId(project.id) || projects.has(project.id) ||
        (input.projectId !== undefined && project.id !== input.projectId) ||
        typeof project.name !== "string" || !Array.isArray(project.sprints) ||
        (project.controls !== undefined && (!Array.isArray(project.controls) ||
          !project.controls.every((control: unknown) => isControl(control, input.actorId, input.workspaceId, project.id as string))))) {
      throw new TypeError("Invalid planning calendar Project");
    }
    projects.add(project.id);
    let previous: { startDate: string; endDate: string; id: string } | undefined;
    for (const sprint of project.sprints) {
      if (!isRecord(sprint) || !isId(sprint.id) || sprints.has(sprint.id) ||
          sprint.projectId !== project.id || typeof sprint.name !== "string" ||
          !isInterval(sprint) || typeof sprint.startDate !== "string" || typeof sprint.endDate !== "string" ||
          sprint.startDate > input.endDate || sprint.endDate < input.startDate ||
          !isSprintState(sprint.state) || !isRevision(sprint.revision) ||
          (sprint.controls !== undefined && (!Array.isArray(sprint.controls) ||
            !sprint.controls.every((control: unknown) => isControl(control, input.actorId, input.workspaceId, sprint.id as string, sprint.revision as number))))) {
        throw new TypeError("Invalid planning calendar Sprint");
      }
      if (previous && (previous.startDate > sprint.startDate ||
          (previous.startDate === sprint.startDate && previous.endDate > sprint.endDate) ||
          (previous.startDate === sprint.startDate && previous.endDate === sprint.endDate && previous.id >= sprint.id))) {
        throw new TypeError("Planning calendar Sprints are out of order");
      }
      previous = { startDate: sprint.startDate, endDate: sprint.endDate, id: sprint.id };
      sprints.add(sprint.id);
    }
  }
  return value as unknown as PlanningCalendarPage;
}

function isNonnegative(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0;
}

function isPointTotal(value: unknown): value is DerivedTaskPointTotalBrowserValue {
  return isRecord(value) && (value.points === null || isNonnegative(value.points)) &&
    isRevision(value.unestimatedTaskCount) && typeof value.complete === "boolean";
}

function parsePlanningDetails(value: unknown, origin: SprintOrigin): SprintPlanningDetailsTransportResponse {
  if (!isRecord(value) || !isRecord(value.summary)) throw new TypeError("Invalid Sprint planning details");
  const summary = value.summary;
  if (summary.actorId !== origin.actorId || summary.workspaceId !== origin.workspaceId ||
      summary.projectId !== origin.projectId || summary.sprintId !== origin.sprintId ||
      (summary.teamId !== undefined && !isId(summary.teamId)) ||
      (summary.name !== undefined && typeof summary.name !== "string") ||
      (summary.state !== undefined && !isSprintState(summary.state)) ||
      (summary.revision !== undefined && !isRevision(summary.revision)) ||
      (summary.pointCapacity !== undefined && summary.pointCapacity !== null && !isNonnegative(summary.pointCapacity)) ||
      (summary.admittedTaskPoints !== undefined && !isPointTotal(summary.admittedTaskPoints)) ||
      (summary.provisionalPoints !== undefined && summary.provisionalPoints !== null && !isNonnegative(summary.provisionalPoints)) ||
      (summary.unestimatedStoryCount !== undefined && !isRevision(summary.unestimatedStoryCount)) ||
      (summary.provisionalTotalComplete !== undefined && typeof summary.provisionalTotalComplete !== "boolean") ||
      (value.goal !== undefined && typeof value.goal !== "string") ||
      (value.projectName !== undefined && typeof value.projectName !== "string") ||
      (value.startReady !== undefined && typeof value.startReady !== "boolean") ||
      !Array.isArray(value.controls)) {
    throw new TypeError("Invalid Sprint planning details fields");
  }
  for (const field of ["startDate", "endDate"] as const) {
    if (summary[field] !== undefined) {
      if (typeof summary[field] !== "string") throw new TypeError("Invalid Sprint planning date");
      validateDateOnly(summary[field]);
    }
  }
  if (typeof summary.startDate === "string" && typeof summary.endDate === "string" && summary.startDate > summary.endDate) {
    throw new TypeError("Invalid Sprint planning interval");
  }
  const controls = value.controls.map((control: unknown) => {
    if (!isControl(control, origin.actorId, origin.workspaceId, origin.sprintId)) {
      throw new TypeError("Sprint planning control does not match its scope");
    }
    // A stale or unbound allow is not usable, but does not hide readable fields.
    return control.decision === "allowed" &&
      (summary.revision === undefined || control.resourceRevision !== summary.revision || summary.teamId === undefined)
      ? { ...control, decision: "unavailable" as const } : control;
  });
  return { ...value, controls } as unknown as SprintPlanningDetailsTransportResponse;
}

/** A full planning summary exists only if every required field was disclosed. */
export function completePlanningSummary(
  summary: SprintPlanningDetailsTransportResponse["summary"],
): SprintPlanningSummaryBrowserProjection | null {
  return summary.teamId !== undefined && summary.name !== undefined && summary.startDate !== undefined &&
    summary.endDate !== undefined && summary.state !== undefined && summary.revision !== undefined &&
    summary.pointCapacity !== undefined && summary.admittedTaskPoints !== undefined &&
    summary.provisionalPoints !== undefined && summary.unestimatedStoryCount !== undefined &&
    summary.provisionalTotalComplete !== undefined ? summary as SprintPlanningSummaryBrowserProjection : null;
}

function parsePlanningHistory(value: unknown, origin: SprintOrigin): SprintPlanningHistoryTransportResponse {
  if (!isRecord(value) || value.actorId !== origin.actorId || value.workspaceId !== origin.workspaceId ||
      value.projectId !== origin.projectId || value.sprintId !== origin.sprintId) {
    throw new TypeError("Sprint history does not match its origin");
  }
  if (value.availability === "unavailable") {
    if ((value.tasks !== undefined && (!Array.isArray(value.tasks) || value.tasks.length !== 0)) ||
        (value.complete !== undefined && value.complete !== false) || value.id !== undefined ||
        value.capturedAtUtc !== undefined || value.summary !== undefined) {
      throw new TypeError("Unavailable Sprint history cannot contain a baseline");
    }
    return { actorId: origin.actorId, workspaceId: origin.workspaceId, projectId: origin.projectId,
      sprintId: origin.sprintId, availability: "unavailable", complete: false, tasks: [] };
  }
  if (value.availability !== "available" || !Array.isArray(value.tasks) || typeof value.complete !== "boolean" ||
      (value.id !== undefined && !isId(value.id)) ||
      (value.capturedAtUtc !== undefined && (typeof value.capturedAtUtc !== "string" ||
        !/(?:Z|[+-]00:00)$/.test(value.capturedAtUtc) || !Number.isFinite(Date.parse(value.capturedAtUtc)))) ||
      (value.summary !== undefined && (!isRecord(value.summary) ||
        (value.summary.taskCount !== undefined && value.summary.taskCount !== null && !isRevision(value.summary.taskCount)) ||
        (value.summary.points !== undefined && value.summary.points !== null && !isNonnegative(value.summary.points))))) {
    throw new TypeError("Invalid Sprint history baseline");
  }
  const ids = new Set<string>();
  for (const task of value.tasks) {
    if (!isRecord(task) || (task.taskId !== undefined && (!isId(task.taskId) || ids.has(task.taskId))) ||
        (task.storyPoints !== undefined && !isNonnegative(task.storyPoints)) ||
        (task.ownerId !== undefined && !isId(task.ownerId))) {
      throw new TypeError("Invalid frozen Task commitment");
    }
    if (typeof task.taskId === "string") ids.add(task.taskId);
  }
  return value as unknown as SprintPlanningHistoryTransportResponse;
}

export function parseSprintCommandReceipt(value: unknown): SprintCommandTransportReceipt {
  if (
    !isRecord(value) ||
    typeof value.operationId !== "string" || !value.operationId ||
    typeof value.sprintId !== "string" || !value.sprintId ||
    typeof value.projectId !== "string" || !value.projectId ||
    typeof value.revision !== "number" || !Number.isSafeInteger(value.revision) || value.revision < 0 ||
    !isSprintState(value.state)
  ) throw new TypeError("Invalid Sprint command receipt");

  if (value.kind === "create") {
    if (typeof value.teamId !== "string" || !value.teamId || !isInterval(value) || value.state !== "draft") {
      throw new TypeError("Invalid Sprint creation receipt");
    }
  } else if (value.kind === "edit") {
    const fields = value.changedFields;
    if (
      !isRecord(fields) || Object.keys(fields).length === 0 ||
      Object.entries(fields).some(([key, item]) =>
        !["name", "goal", "startDate", "endDate"].includes(key) || typeof item !== "string") ||
      !isInterval(value.previousInterval) || !isInterval(value.currentInterval) ||
      !isRecord(value.currentInterval) ||
      (fields.startDate !== undefined && fields.startDate !== value.currentInterval.startDate) ||
      (fields.endDate !== undefined && fields.endDate !== value.currentInterval.endDate)
    ) throw new TypeError("Invalid Sprint edit receipt");
  } else if (value.kind === "transition") {
    const event = value.lifecycleEvent;
    const baseline = value.baseline;
    const start = value.previousState === "planned" && value.state === "active";
    const legalTransition =
      (value.previousState === "draft" && (value.state === "planned" || value.state === "cancelled")) ||
      (value.previousState === "planned" && (value.state === "active" || value.state === "cancelled")) ||
      (value.previousState === "active" && (value.state === "completed" || value.state === "cancelled"));
    if (
      !isSprintState(value.previousState) || !legalTransition ||
      !isRecord(event) || typeof event.actorId !== "string" || !event.actorId ||
      typeof event.recordedAtUtc !== "string" || !Number.isFinite(Date.parse(event.recordedAtUtc)) ||
      (start ? !isRecord(baseline) : baseline !== null) ||
      (isRecord(baseline) && (typeof baseline.baselineId !== "string" || !baseline.baselineId ||
        typeof baseline.capturedAtUtc !== "string" || !Number.isFinite(Date.parse(baseline.capturedAtUtc))))
    ) throw new TypeError("Invalid Sprint transition receipt");
  } else if (value.kind === "capacity") {
    if (typeof value.pointCapacity !== "number" || !Number.isFinite(value.pointCapacity) || value.pointCapacity < 0) {
      throw new TypeError("Invalid Sprint capacity receipt");
    }
  } else {
    throw new TypeError("Unknown Sprint receipt kind");
  }
  return value as unknown as SprintCommandTransportReceipt;
}

function readSprintReceipt(
  value: unknown,
  origin: ProjectOrigin,
  command: RecoverableCommandBrowserValue,
  sprintId: string | null,
  kind: SprintCommandTransportReceipt["kind"],
): SprintCommandTransportReceipt {
  const receipt = parseSprintCommandReceipt(value);

  if (
    receipt.operationId !== command.operationId ||
    receipt.projectId !== origin.projectId || receipt.kind !== kind ||
    (receipt.kind === "transition" && receipt.lifecycleEvent.actorId !== command.actorId) ||
    (sprintId !== null && receipt.sprintId !== sprintId)
  ) {
    throw new Error("Sprint command receipt does not match its origin");
  }

  const envelope = command.envelope;
  if (envelope.operationKind === "sprint.create" && receipt.kind === "create") {
    if (receipt.teamId !== envelope.intent.teamId || receipt.startDate !== envelope.intent.startDate ||
        receipt.endDate !== envelope.intent.endDate) throw new Error("Sprint creation receipt does not match its intent");
  } else if (envelope.operationKind === "sprint.edit" && receipt.kind === "edit") {
    if (Object.keys(receipt.changedFields).length !== Object.keys(envelope.intent).length) {
      throw new Error("Sprint edit receipt omits an intended field");
    }
    for (const [field, value] of Object.entries(receipt.changedFields)) {
      if (!Object.hasOwn(envelope.intent, field) || envelope.intent[field as keyof typeof envelope.intent] !== value) {
        throw new Error("Sprint edit receipt does not match its intent");
      }
    }
    for (const field of ["startDate", "endDate"] as const) {
      if (!Object.hasOwn(receipt.changedFields, field) && receipt.currentInterval[field] !== receipt.previousInterval[field]) {
        throw new Error("Sprint edit receipt changed an unreported date");
      }
    }
  } else if (envelope.operationKind === "sprint.transition" && receipt.kind === "transition") {
    if (receipt.state !== envelope.intent.targetState) throw new Error("Sprint transition receipt does not match its intent");
  } else if (envelope.operationKind === "sprint.capacity" && receipt.kind === "capacity") {
    if (receipt.pointCapacity !== envelope.intent.pointCapacity) throw new Error("Sprint capacity receipt does not match its intent");
  } else {
    throw new Error("Sprint receipt kind does not match its command");
  }
  if (envelope.operationKind !== "sprint.create" &&
      receipt.revision !== envelope.expectedRevisions[0]?.revision + 1) {
    throw new Error("Sprint receipt revision does not match its intent");
  }

  return receipt;
}

function validateSprintCommand(command: RecoverableCommandBrowserValue, origin: ProjectOrigin, sprintId: string | null, kind: SprintCommandTransportReceipt["kind"]): void {
  const envelope = command.envelope;
  const expectedKind = { create: "sprint.create", edit: "sprint.edit", transition: "sprint.transition", capacity: "sprint.capacity" }[kind];
  if (command.actorId !== origin.actorId || command.workspaceId !== origin.workspaceId ||
      command.operationKind !== expectedKind || envelope.operationKind !== expectedKind || envelope.version !== 1 ||
      envelope.scope.actorId !== origin.actorId || envelope.scope.workspaceId !== origin.workspaceId ||
      envelope.scope.projectId !== origin.projectId ||
      (sprintId === null ? envelope.scope.sprintId !== undefined : envelope.scope.sprintId !== sprintId) ||
      Object.keys(envelope.scope).length !== (sprintId === null ? 3 : 4) ||
      !isId(command.operationId) || !/^sha256=[0-9a-f]{64}$/.test(command.intentDigest) ||
      !Array.isArray(envelope.expectedRevisions) || envelope.expectedRevisions.length !== 1) {
    throw new TypeError("Sprint command does not match its origin");
  }
  const revision = envelope.expectedRevisions[0];
  if (revision.resourceType !== (sprintId === null ? "project" : "sprint") ||
      revision.resourceId !== (sprintId ?? origin.projectId) || !isRevision(revision.revision)) {
    throw new TypeError("Sprint command requires its originating resource revision");
  }
  const intent: unknown = envelope.intent;
  if (!isRecord(intent)) throw new TypeError("Invalid Sprint command intent");
  const keys = Object.keys(intent);
  if (envelope.operationKind === "sprint.create") {
    if (keys.length !== 5 || !["teamId", "name", "goal", "startDate", "endDate"].every((key) => Object.hasOwn(intent, key)) ||
        !isId(intent.teamId) || typeof intent.name !== "string" || !intent.name.trim() || typeof intent.goal !== "string" ||
        !isInterval(intent)) throw new TypeError("Invalid Sprint creation intent");
  } else if (envelope.operationKind === "sprint.edit") {
    if (keys.length === 0 || keys.some((key) => !["name", "goal", "startDate", "endDate"].includes(key) || typeof intent[key] !== "string") ||
        (typeof intent.name === "string" && !intent.name.trim())) throw new TypeError("Invalid Sprint edit intent");
    for (const field of ["startDate", "endDate"] as const) {
      if (typeof intent[field] === "string") validateDateOnly(intent[field]);
    }
    if (typeof intent.startDate === "string" && typeof intent.endDate === "string" && intent.startDate > intent.endDate) {
      throw new TypeError("Invalid Sprint edit interval");
    }
  } else if (envelope.operationKind === "sprint.transition") {
    if (keys.length !== 1 || !["planned", "active", "completed", "cancelled"].includes(intent.targetState as string)) {
      throw new TypeError("Invalid Sprint transition intent");
    }
  } else if (envelope.operationKind === "sprint.capacity") {
    if (keys.length !== 1 || !isNonnegative(intent.pointCapacity)) throw new TypeError("Invalid Sprint capacity intent");
  } else {
    throw new TypeError("Unknown Sprint command");
  }
}

function projectSprintsPath(origin: ProjectOrigin): string {
  return (
    `/api/workspaces/${encodeURIComponent(origin.workspaceId)}` +
    `/projects/${encodeURIComponent(origin.projectId)}/sprints`
  );
}

function sprintPath(origin: SprintOrigin): string {
  return `${projectSprintsPath(origin)}/${encodeURIComponent(origin.sprintId)}`;
}

export class SprintLifecycleInterface {
  constructor(private readonly client: SharedApiClient = new SharedApiClient()) {}

  // 
  async readCalendar(input: CalendarInput, dispatch: SprintReadDispatch = { kind: "explicit" }): Promise<ClientResult<PlanningCalendarPage>> {
    validateDateOnly(input.startDate);
    validateDateOnly(input.endDate);
    if (input.startDate > input.endDate) {
      throw new TypeError("Calendar start date must not follow its end date");
    }

    if (!this.client.isCurrentConfirmedContext(input) ||
        (input.projectId !== undefined && !isId(input.projectId)) ||
        (input.continuation !== undefined && !isId(input.continuation))) {
      throw new TypeError("Invalid planning calendar origin or query");
    }
    const path = `/api/workspaces/${encodeURIComponent(input.workspaceId)}/planning/calendar`;
    const url = new URL(path, window.location.origin);
    url.searchParams.set("startDate", input.startDate);
    url.searchParams.set("endDate", input.endDate);
    if (input.projectId !== undefined) url.searchParams.set("projectId", input.projectId);
    if (input.continuation !== undefined) url.searchParams.set("continuation", input.continuation);
    const pending = this.client.request(new Request(url, { method: "GET", headers: { Accept: "application/json" }, signal: dispatch.signal }), dispatch);
    if (pending === null) throw new Error("An equivalent automatic Sprint read is already pending");
    const outcome = await pending;
    const result = await new ApiResponseOutcomeInterpreter().decodeJson(outcome, (body) => parseCalendarPage(body, input));
    if (!this.client.isCurrentConfirmedContext(input)) throw new Error("Planning calendar origin changed");
    return result;
  }

  // 
  async readPlanningDetails(origin: SprintOrigin, dispatch: SprintReadDispatch = { kind: "explicit" }): Promise<SprintPlanningDetailsTransportResponse> {
    const value = await this.readPlanningResource(origin, "planning-details", dispatch);
    return parsePlanningDetails(value, origin);
  }

  // 
  async readPlanningHistory(origin: SprintOrigin, dispatch: SprintReadDispatch = { kind: "explicit" }): Promise<SprintPlanningHistoryTransportResponse> {
    const value = await this.readPlanningResource(origin, "planning-history", dispatch);
    return parsePlanningHistory(value, origin);
  }

  // 
  createSprint(
    origin: ProjectOrigin,
    command: RecoverableCommandBrowserValue,
  ): Promise<SprintCommandTransportReceipt> {
    return this.sendCommand(origin, command, "POST", projectSprintsPath(origin), null, "create");
  }

  // 
  editSprint(
    origin: SprintOrigin,
    command: RecoverableCommandBrowserValue,
  ): Promise<SprintCommandTransportReceipt> {
    return this.sendCommand(origin, command, "PATCH", sprintPath(origin), origin.sprintId, "edit");
  }

  // 
  transition(
    origin: SprintOrigin,
    command: RecoverableCommandBrowserValue,
  ): Promise<SprintCommandTransportReceipt> {
    return this.sendCommand(
      origin,
      command,
      "POST",
      `${sprintPath(origin)}/transitions`,
      origin.sprintId,
      "transition",
    );
  }

  // 
  pointCapacity(
    origin: SprintOrigin,
    command: RecoverableCommandBrowserValue,
  ): Promise<SprintCommandTransportReceipt> {
    return this.sendCommand(
      origin,
      command,
      "PUT",
      `${sprintPath(origin)}/point-capacity`,
      origin.sprintId,
      "capacity",
    );
  }

  // 
  async readOutcome(
    command: RecoverableCommandBrowserValue,
  ): Promise<OperationOutcomeTransportResponse> {
    const captured = structuredClone(command);
    const current = UseWorkspaceUiStore.getState().acceptedContext;
    const scope = captured.envelope.scope;
    const kinds = { "sprint.create": "create", "sprint.edit": "edit", "sprint.transition": "transition", "sprint.capacity": "capacity" } as const;
    const kind = kinds[captured.operationKind as keyof typeof kinds];
    if (current === null || kind === undefined || !isId(scope.projectId)) throw new TypeError("Invalid Sprint recovery origin");
    const origin = { actorId: captured.actorId, sessionId: current.sessionId, workspaceId: captured.workspaceId, projectId: scope.projectId };
    const sprintId = kind === "create" ? null : scope.sprintId;
    if ((sprintId !== null && !isId(sprintId)) || !this.client.isCurrentConfirmedContext(origin)) {
      throw new TypeError("Invalid Sprint recovery origin");
    }
    validateSprintCommand(captured, origin, sprintId ?? null, kind);

    const path =
      `/api/workspaces/${encodeURIComponent(captured.workspaceId)}` +
      `/operation-outcomes/${encodeURIComponent(captured.operationKind)}` +
      `/${encodeURIComponent(captured.operationId)}`;
    const request = new Request(new URL(path, window.location.origin), {
      method: "GET",
      headers: { "X-Operation-Intent-Digest": captured.intentDigest },
    });

    const result = await this.client.request(request, { kind: "recovery" });
    if (result.kind === "transport-error") throw new Error("Sprint outcome request failed", { cause: result.error });
    if (!result.response.ok) throw new SprintCommandHttpError(result.response);
    const body: unknown = await result.response.json();
    if (!this.client.isCurrentConfirmedContext(origin)) throw new Error("Sprint recovery origin changed");
    if (!isRecord(body) || body.operationKind !== captured.operationKind || body.operationId !== captured.operationId ||
        body.intentDigest !== captured.intentDigest) throw new TypeError("Sprint outcome does not match its command");
    if (body.state === "rejected" && body.receipt === null) {
      return { operationKind: captured.operationKind, operationId: captured.operationId, intentDigest: captured.intentDigest, state: "rejected", receipt: null };
    }
    if (body.state === "confirmed") {
      const receipt = readSprintReceipt(body.receipt, origin, captured, sprintId ?? null, kind);
      return { operationKind: captured.operationKind, operationId: captured.operationId, intentDigest: captured.intentDigest, state: "confirmed", receipt };
    }
    throw new TypeError("Sprint outcome has no matching terminal evidence");
  }

  private async readPlanningResource(
    origin: SprintOrigin,
    resource: "planning-details" | "planning-history",
    dispatch: SprintReadDispatch,
  ): Promise<unknown> {
    if (!this.client.isCurrentConfirmedContext(origin) || !isId(origin.projectId) || !isId(origin.sprintId)) {
      throw new TypeError("Invalid Sprint planning origin");
    }
    const request = new Request(
      new URL(`${sprintPath(origin)}/${resource}`, window.location.origin),
      { method: "GET", signal: dispatch.signal },
    );

    const pending = this.client.request(request, dispatch);
    if (pending === null) throw new Error("An equivalent automatic Sprint read is already pending");
    const outcome = await pending;
    if (outcome.kind === "transport-error") throw new Error("Sprint planning request failed", { cause: outcome.error });
    if (!outcome.response.ok) throw new SprintCommandHttpError(outcome.response);
    const value: unknown = await outcome.response.json();
    if (!this.client.isCurrentConfirmedContext(origin)) throw new Error("Sprint planning origin changed");
    return value;
  }

  private async sendCommand(
    origin: ProjectOrigin,
    command: RecoverableCommandBrowserValue,
    method: "POST" | "PATCH" | "PUT",
    path: string,
    sprintId: string | null,
    kind: SprintCommandTransportReceipt["kind"],
  ): Promise<SprintCommandTransportReceipt> {
    const captured = structuredClone(command);
    if (!this.client.isCurrentConfirmedContext(origin)) throw new TypeError("Sprint command context does not match its origin");
    validateSprintCommand(captured, origin, sprintId, kind);

    const response = await this.client.sendRecoverableCommand({
      method,
      path,
      command: captured,
    });
    if (!response.ok) {
      throw new SprintCommandHttpError(response);
    }

    const body: unknown = await response.json();
    const receipt = readSprintReceipt(body, origin, captured, sprintId, kind);
    if (sprintId === null && receipt.state !== "draft") {
      throw new Error("Created Sprint receipt is not in the Draft state");
    }
    return receipt;
  }
}

// 
