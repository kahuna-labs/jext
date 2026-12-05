import type { AcceptedWorkspaceDeliveryContextBrowserProjection } from "../models/browserProjections";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";
import type { HttpClassification, RequestOutcome } from "./ApiResponseOutcomeInterpreter";
import { SharedApiClient } from "./SharedApiClient";

type OriginScope = Pick<
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  "actorId" | "sessionId" | "workspaceId"
>;

export type CalendarScope = OriginScope & {
  interval: NonNullable<AcceptedWorkspaceDeliveryContextBrowserProjection["interval"]>;
};

export type TimelineSprintScope = OriginScope & {
  projectId: string;
  sprintId: string;
};

export type TimelineRequestOrigin =
  | Readonly<CalendarScope & { kind: "calendar"; requestedContinuation: string | null }>
  | Readonly<TimelineSprintScope & { kind: "detail"; requestedContinuation: string | null }>;

export type TimelineBar = Readonly<{ sprintId: string; startDate: string; endDate: string; name?: string; state?: string }>;
export type TimelineCalendarPage = Readonly<{ actorId: string; workspaceId: string; interval: { startDate: string; endDate: string };
  lanes: readonly Readonly<{ projectId: string; name?: string; intersectingCount: number | null; sprints: readonly TimelineBar[] }>[];
  continuation: string | null }>;
export type TimelineDetailPage = Readonly<{ actorId: string; workspaceId: string; projectId: string; sprintId: string;
  startDate: string; endDate: string; teamId?: string; name?: string; goal?: string; state?: string;
  stories: readonly Readonly<{ storyId: string; title?: string; taskCount: number | null }>[]; continuation: string | null;
  taskCount: number | null; estimatedPoints: number | null; unestimatedTaskCount: number | null;
  completedPoints: number | null; progress: Readonly<{ completionPercentageSum: number | null; taskCount: number | null;
    doneTaskCount: number | null; percentage: number | null; complete: boolean }>;
  admittedTaskPoints?: Readonly<{points: number | null; unestimatedTaskCount: number; complete: boolean}>;
  complete: boolean; gaps: readonly string[] }>;

function object(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
function id(value: unknown): value is string { return typeof value === "string" && value.length > 0 && value === value.trim(); }
function day(value: unknown): value is string {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000-")) return false;
  const parsed = new Date(`${value}T00:00:00.000Z`);
  return Number.isFinite(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value;
}
function optionalText(value: unknown): boolean { return value === undefined || typeof value === "string"; }
function numberOrNull(value: unknown): boolean { return value === null || (typeof value === "number" && Number.isFinite(value) && value >= 0); }
function continuation(value: unknown, requested: string | null): boolean { return value === null || id(value) && value !== requested; }
function fields(value: Record<string, unknown>, required: readonly string[], optional: readonly string[] = []): boolean {
  return required.every(key => Object.hasOwn(value, key)) && Object.keys(value).every(key => required.includes(key) || optional.includes(key));
}
function count(value: unknown): boolean { return value === null || typeof value === "number" && Number.isSafeInteger(value) && value >= 0; }
function lifecycle(value: unknown): boolean { return value === undefined || typeof value === "string" && ["draft", "planned", "active", "completed", "cancelled"].includes(value); }
function validCalendar(value: unknown, origin: Extract<TimelineRequestOrigin, {kind: "calendar"}>): value is TimelineCalendarPage {
  if (!object(value) || !fields(value, ["actorId", "workspaceId", "interval", "lanes", "continuation"]) ||
      value.actorId !== origin.actorId || value.workspaceId !== origin.workspaceId ||
      !object(value.interval) || !fields(value.interval, ["startDate", "endDate"]) ||
      value.interval.startDate !== origin.interval.startDate || value.interval.endDate !== origin.interval.endDate ||
      !continuation(value.continuation, origin.requestedContinuation) || !Array.isArray(value.lanes)) return false;
  const projects = new Set<string>();
  return value.lanes.every(lane => {
    if (!object(lane) || !fields(lane, ["projectId", "intersectingCount", "sprints"], ["name"]) ||
        !id(lane.projectId) || projects.has(lane.projectId) || !optionalText(lane.name) ||
        !count(lane.intersectingCount) || !Array.isArray(lane.sprints) ||
        lane.intersectingCount !== null && lane.intersectingCount !== lane.sprints.length) return false;
    projects.add(lane.projectId);
    const ids = new Set<string>();
    let previous: { startDate: string; endDate: string; sprintId: string } | null = null;
    return lane.sprints.every((bar: unknown) => {
      if (!object(bar) || !fields(bar, ["sprintId", "startDate", "endDate"], ["name", "state"]) ||
          !id(bar.sprintId) || ids.has(bar.sprintId) || !day(bar.startDate) || !day(bar.endDate) ||
          bar.startDate > bar.endDate || bar.startDate > origin.interval.endDate || origin.interval.startDate > bar.endDate ||
          !optionalText(bar.name) || !lifecycle(bar.state)) return false;
      if (previous !== null) {
        const oldId = Array.from(previous.sprintId, ch => ch.codePointAt(0)!);
        const newId = Array.from(bar.sprintId, ch => ch.codePointAt(0)!);
        let comparison = 0;
        for (let index = 0; index < Math.min(oldId.length, newId.length) && comparison === 0; index++) comparison = oldId[index]! - newId[index]!;
        if (comparison === 0) comparison = oldId.length - newId.length;
        if (previous.startDate > bar.startDate || previous.startDate === bar.startDate &&
            (previous.endDate > bar.endDate || previous.endDate === bar.endDate && comparison > 0)) return false;
      }
      previous = { startDate: bar.startDate, endDate: bar.endDate, sprintId: bar.sprintId };
      ids.add(bar.sprintId); return true;
    });
  });
}
function validDetail(value: unknown, origin: Extract<TimelineRequestOrigin, {kind: "detail"}>): value is TimelineDetailPage {
  if (!object(value) || !fields(value, ["actorId", "workspaceId", "projectId", "sprintId", "startDate", "endDate", "stories", "continuation", "taskCount", "estimatedPoints", "unestimatedTaskCount", "completedPoints", "progress", "complete", "gaps"], ["teamId", "name", "goal", "state", "admittedTaskPoints"]) ||
      value.actorId !== origin.actorId || value.workspaceId !== origin.workspaceId || value.projectId !== origin.projectId ||
      value.sprintId !== origin.sprintId || !day(value.startDate) || !day(value.endDate) || value.startDate > value.endDate ||
      !(value.teamId === undefined || id(value.teamId)) || !optionalText(value.name) || !optionalText(value.goal) || !lifecycle(value.state) ||
      !continuation(value.continuation, origin.requestedContinuation) || !Array.isArray(value.stories) ||
      !count(value.taskCount) || !numberOrNull(value.estimatedPoints) || !count(value.unestimatedTaskCount) || !numberOrNull(value.completedPoints) ||
      !object(value.progress) || !fields(value.progress, ["completionPercentageSum", "taskCount", "doneTaskCount", "percentage", "complete"]) ||
      !numberOrNull(value.progress.completionPercentageSum) || !count(value.progress.taskCount) || !count(value.progress.doneTaskCount) ||
      !numberOrNull(value.progress.percentage) || typeof value.progress.complete !== "boolean" ||
      typeof value.complete !== "boolean" || !Array.isArray(value.gaps) || !value.gaps.every(item => typeof item === "string")) return false;
  const stories = new Set<string>();
  if (!value.stories.every(row => object(row) && fields(row, ["storyId", "taskCount"], ["title"]) && id(row.storyId) &&
      !stories.has(row.storyId) && (stories.add(row.storyId), true) && optionalText(row.title) && count(row.taskCount))) return false;
  if (value.admittedTaskPoints !== undefined && (!object(value.admittedTaskPoints) ||
      !fields(value.admittedTaskPoints, ["points", "unestimatedTaskCount", "complete"]) ||
      !numberOrNull(value.admittedTaskPoints.points) || typeof value.admittedTaskPoints.unestimatedTaskCount !== "number" ||
      !count(value.admittedTaskPoints.unestimatedTaskCount) || typeof value.admittedTaskPoints.complete !== "boolean")) return false;
  if (value.progress.complete) {
    if (typeof value.taskCount !== "number" || value.progress.taskCount !== value.taskCount ||
        typeof value.progress.doneTaskCount !== "number" || value.progress.doneTaskCount > value.taskCount ||
        typeof value.progress.completionPercentageSum !== "number" || value.progress.completionPercentageSum > value.taskCount * 100 ||
        (value.taskCount === 0 ? value.progress.percentage !== null : value.progress.percentage !== value.progress.completionPercentageSum / value.taskCount)) return false;
  } else if (value.progress.taskCount !== null || value.progress.doneTaskCount !== null ||
      value.progress.completionPercentageSum !== null || value.progress.percentage !== null || value.taskCount !== null ||
      value.estimatedPoints !== null || value.unestimatedTaskCount !== null || value.completedPoints !== null || value.admittedTaskPoints !== undefined) return false;
  if (value.complete) return value.progress.complete && value.unestimatedTaskCount === 0 && value.gaps.length === 0 &&
    object(value.admittedTaskPoints) && value.admittedTaskPoints.complete === true;
  return value.gaps.length > 0;
}

/** A failed read never implies a confirmed loss of access. */
export class TimelineReadError extends Error {
  constructor(
    readonly origin: TimelineRequestOrigin,
    readonly classification: HttpClassification | "transport-error" | "dispatch-error" | "contract-unavailable" | "obsolete",
    readonly status: number | null = null,
    readonly response?: Response,
    cause?: unknown,
  ) {
    super(`Timeline read failed: ${classification}`, { cause });
    this.name = "TimelineReadError";
  }
}

function isCurrentOrigin(origin: OriginScope): boolean {
  const current = UseWorkspaceUiStore.getState().acceptedContext;
  return current !== null && current.actorId === origin.actorId &&
    current.sessionId === origin.sessionId && current.workspaceId === origin.workspaceId;
}

function addPagination(url: URL, continuation?: string, pageSize?: number): void {
  if (continuation !== undefined) url.searchParams.set("continuation", continuation);
  if (pageSize !== undefined) url.searchParams.set("pageSize", String(pageSize));
}

export class TimelineCalendarInterface {
  constructor(private readonly client = new SharedApiClient()) {}

  async readCalendar(
    scope: CalendarScope,
    continuation?: string,
    pageSize?: number,
  ): Promise<TimelineCalendarPage> {
    const origin: Extract<TimelineRequestOrigin, {kind: "calendar"}> = {
      kind: "calendar",
      actorId: scope.actorId,
      sessionId: scope.sessionId,
      workspaceId: scope.workspaceId,
      interval: { ...scope.interval },
      requestedContinuation: continuation ?? null,
    };
    const url = new URL(
      `/api/workspaces/${encodeURIComponent(origin.workspaceId)}/timeline/calendar`,
      window.location.origin,
    );
    url.searchParams.set("startDate", origin.interval.startDate);
    url.searchParams.set("endDate", origin.interval.endDate);
    addPagination(url, continuation, pageSize);
    const page = await this.read(url, origin);
    if (!validCalendar(page, origin)) throw new TimelineReadError(origin, "contract-unavailable");
    return page;
  }

  async readSprintDetails(
    scope: TimelineSprintScope,
    continuation?: string,
    pageSize?: number,
  ): Promise<TimelineDetailPage> {
    const origin: Extract<TimelineRequestOrigin, {kind: "detail"}> = {
      kind: "detail",
      actorId: scope.actorId,
      sessionId: scope.sessionId,
      workspaceId: scope.workspaceId,
      projectId: scope.projectId,
      sprintId: scope.sprintId,
      requestedContinuation: continuation ?? null,
    };
    const url = new URL(
      `/api/workspaces/${encodeURIComponent(origin.workspaceId)}` +
        `/timeline/projects/${encodeURIComponent(origin.projectId)}` +
        `/sprints/${encodeURIComponent(origin.sprintId)}`,
      window.location.origin,
    );
    addPagination(url, continuation, pageSize);
    const page = await this.read(url, origin);
    if (!validDetail(page, origin)) throw new TimelineReadError(origin, "contract-unavailable");
    return page;
  }

  private async read(url: URL, origin: TimelineRequestOrigin): Promise<unknown> {
    if (!isCurrentOrigin(origin) || !this.client.isCurrentConfirmedContext(origin)) throw new TimelineReadError(origin, "obsolete");

    let outcome: RequestOutcome;
    try {
      outcome = await this.client.request(new Request(url, {
        method: "GET",
        headers: { Accept: "application/json" },
      }));
    } catch (error) {
      throw new TimelineReadError(origin, "dispatch-error", null, undefined, error);
    }
    if (!isCurrentOrigin(origin) || !this.client.isCurrentConfirmedContext(origin)) throw new TimelineReadError(origin, "obsolete");
    if (outcome.kind === "transport-error") {
      throw new TimelineReadError(origin, "transport-error", null, undefined, outcome.error);
    }
    if (!outcome.response.ok) {
      throw new TimelineReadError(origin, outcome.classification, outcome.status, outcome.response);
    }

    let result: unknown;
    try { result = await outcome.response.json(); }
    catch (error) { throw new TimelineReadError(origin, "contract-unavailable", outcome.status, outcome.response, error); }
    if (!isCurrentOrigin(origin) || !this.client.isCurrentConfirmedContext(origin)) throw new TimelineReadError(origin, "obsolete");
    return result;
  }
}
