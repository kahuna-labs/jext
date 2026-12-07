import { ApiResponseOutcomeInterpreter } from "./ApiResponseOutcomeInterpreter";
import type { ClientResult, RequestOutcome } from "./ApiResponseOutcomeInterpreter";
import { SharedApiClient } from "./SharedApiClient";
import type {
  PersonalArrangementTransportRequest,
  PersonalArrangementTransportResponse,
} from "./personalArrangementSchemas";
import type { TaskWorkflowBrowserCategory } from "../models/browserCategories";
import type { WorkspaceDiscoveryTransportResponse } from "../models/browserProjections";
import { UseWorkspaceUiStore } from "../state/useWorkspaceUiStore";

export type WorkspaceDiscoveryRequest = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId?: string | null;
  projectId?: string | null;
}>;

export type DiscoveryScope = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string | null;
  projectId: string | null;
}>;

/** The wire projection is produced by the admitted session and scoped authorization. */
export type WorkspaceDiscoveryResponse = WorkspaceDiscoveryTransportResponse;
type AllowedDiscovery = Extract<WorkspaceDiscoveryResponse, { outcome: "allowed" }>;
export type WorkspaceDiscoveryChoice = AllowedDiscovery["workspaces"][number];
export type WorkspaceDiscoveryProject = AllowedDiscovery["projects"][number];
export type WorkspaceDiscoveryTeam = NonNullable<WorkspaceDiscoveryProject["associatedTeam"]>;
export type WorkspaceDiscoveryPerspective = AllowedDiscovery["perspectives"][number];
export type WorkspaceDiscoveryOutcome =
  | Readonly<{
      kind: "confirmed";
      scope: DiscoveryScope;
      value: AllowedDiscovery;
      selectedWorkspaceId: string | null;
      selectedProjectId: string | null;
      workspaceChoices: readonly Readonly<{ id: string; label: string; revision: number }>[];
      projectChoices: readonly Readonly<{ id: string; label: string; revision: number }>[];
    }>
  | Readonly<{ kind: "denied" | "unavailable"; scope: DiscoveryScope; status?: number }>
  | Readonly<{
      kind: "failed";
      scope: DiscoveryScope;
      reason: "invalid-request" | "invalid-response" | "http-error" | "transport-error";
      status?: number;
    }>;

export type TeamDiscoveryScope = Readonly<{ actorId: string; sessionId: string; workspaceId: string }>;
export type TeamDiscoveryOutcome =
  | Readonly<{ kind: "allowed"; scope: TeamDiscoveryScope; teams: readonly Readonly<{ id: string; label: string; revision: number }>[] }>
  | Readonly<{ kind: "denied" | "unavailable"; scope: TeamDiscoveryScope }>;

export type PersonalArrangementCall =
  | Readonly<{
      method: "GET";
      workspaceId: string;
      accountId: string;
      personalContext: string;
    }>
  | Readonly<{
      method: "PUT";
      workspaceId: string;
      accountId: string;
      personalContext: string;
      requestBody: PersonalArrangementTransportRequest;
    }>;

/** Keep the raw response for the existing mutation, with an endpoint-validated result. */
export type PersonalArrangementOutcome = RequestOutcome & Readonly<{
  outcome: ClientResult<PersonalArrangementTransportResponse>;
}>;

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function identifier(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value.trim() === value;
}

function revision(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function choice(value: unknown): value is WorkspaceDiscoveryChoice {
  return record(value) && identifier(value.id) && typeof value.name === "string" && revision(value.revision);
}

function project(value: unknown): value is WorkspaceDiscoveryProject {
  if (!record(value)) return false;
  const team = value.associatedTeam;
  if (!choice(value) || (team !== null && !record(team))) return false;
  if (team === null) return true;
  const membership = team.actorIsMember;
  return choice(team) && (membership === null || typeof membership === "boolean");
}

function productDirectory(value: unknown, workspaceId: string | null): boolean {
  if (workspaceId === null) return value === null;
  if (!record(value)) return false;
  if (value.decision === "denied" || value.decision === "unavailable") return value.products === null;
  if (value.decision !== "allowed" || !Array.isArray(value.products)) return false;
  const ids = new Set<string>();
  return value.products.every((item: unknown) => {
    if (!record(item) || !identifier(item.id) || ids.has(item.id) ||
        (item.name !== undefined && typeof item.name !== "string") ||
        (item.goal !== undefined && typeof item.goal !== "string") ||
        (item.summary !== undefined && typeof item.summary !== "string")) return false;
    ids.add(item.id);
    return true;
  });
}

function perspective(value: unknown): value is WorkspaceDiscoveryPerspective {
  if (!record(value) || !identifier(value.perspective)) return false;
  if (value.decision === "denied" || value.decision === "unavailable") return value.posture === null;
  return value.decision === "allowed" &&
    (value.posture === "HIDDEN" || value.posture === "READ_ONLY" || value.posture === "FULL_ACCESS");
}

function unique<T>(items: readonly T[], key: (item: T) => string): boolean {
  return new Set(items.map(key)).size === items.length;
}

function discovery(value: unknown, scope: DiscoveryScope): WorkspaceDiscoveryResponse | undefined {
  if (!record(value) || value.actorId !== scope.actorId || value.sessionId !== scope.sessionId ||
      value.requestedWorkspaceId !== scope.workspaceId || value.requestedProjectId !== scope.projectId) return undefined;
  if (value.outcome === "denied" || value.outcome === "unavailable") {
    // A non-allowed result must not carry a choice or posture projection.
    if ("workspaces" in value || "projects" in value || "productDirectory" in value || "perspectives" in value) return undefined;
    return value as WorkspaceDiscoveryResponse;
  }
  if (value.outcome !== "allowed" || !Array.isArray(value.workspaces) ||
      !value.workspaces.every(choice) || !Array.isArray(value.projects) ||
      !value.projects.every(project) || !productDirectory(value.productDirectory, scope.workspaceId) || !Array.isArray(value.perspectives) ||
      !value.perspectives.every(perspective) ||
      !unique(value.workspaces, (item: WorkspaceDiscoveryChoice) => item.id) ||
      !unique(value.projects, (item: WorkspaceDiscoveryProject) => item.id) ||
      !unique(value.perspectives, (item: WorkspaceDiscoveryPerspective) => item.perspective) ||
      (scope.workspaceId !== null && !value.workspaces.some((item: WorkspaceDiscoveryChoice) => item.id === scope.workspaceId)) ||
      (scope.projectId !== null && !value.projects.some((item: WorkspaceDiscoveryProject) => item.id === scope.projectId))) return undefined;
  return value as WorkspaceDiscoveryResponse;
}

const workflowColumns: readonly TaskWorkflowBrowserCategory[] = ["backlog", "in_progress", "review", "done"];
function columns(value: unknown): value is TaskWorkflowBrowserCategory[] {
  return Array.isArray(value) && value.every((item) => workflowColumns.includes(item));
}

function arrangement(value: unknown, call: PersonalArrangementCall): PersonalArrangementTransportResponse | undefined {
  if (!record(value) || value.workspaceId !== call.workspaceId || value.accountId !== call.accountId ||
      value.personalContext !== call.personalContext || !columns(value.collapsedColumns) ||
      typeof value.revision !== "number" || !Number.isSafeInteger(value.revision) || value.revision < -1) return undefined;
  if (value.revision === -1 && value.collapsedColumns.length !== 0) return undefined;
  if (call.method === "PUT") {
    const received = new Set(value.collapsedColumns);
    const submitted = new Set(call.requestBody.collapsedColumns);
    if (value.revision !== call.requestBody.revision + 1 || received.size !== submitted.size ||
        [...received].some((column) => !submitted.has(column))) return undefined;
  }
  return {
    workspaceId: call.workspaceId,
    accountId: call.accountId,
    personalContext: call.personalContext,
    collapsedColumns: value.collapsedColumns,
    revision: value.revision,
  };
}

export class WorkspaceContextInterface {
  constructor(
    private readonly client = new SharedApiClient(),
    private readonly interpreter = new ApiResponseOutcomeInterpreter(),
  ) {}

  discover(request: WorkspaceDiscoveryRequest): Promise<WorkspaceDiscoveryOutcome> {
    const scope: DiscoveryScope = {
      actorId: request.actorId,
      sessionId: request.sessionId,
      workspaceId: request.workspaceId ?? null,
      projectId: request.projectId ?? null,
    };
    if (!identifier(scope.actorId) || !identifier(scope.sessionId) ||
        (scope.workspaceId !== null && !identifier(scope.workspaceId)) ||
        (scope.projectId !== null && (!identifier(scope.projectId) || scope.workspaceId === null))) {
      return Promise.resolve({ kind: "failed", scope, reason: "invalid-request" });
    }
    return scope.workspaceId === null
      ? this.discoveryRequest("/api/workspaces/discovery", scope)
      : this.discoveryRequest(`/api/workspaces/${encodeURIComponent(scope.workspaceId)}/discovery`, scope);
  }

  readWorkspaces(context: Readonly<{ actorId: string; sessionId: string }>): Promise<WorkspaceDiscoveryOutcome> {
    return this.discover(context);
  }

  readWorkspace(context: Readonly<{
    actorId: string;
    sessionId: string;
    workspaceId: string;
    projectId?: string;
  }>): Promise<WorkspaceDiscoveryOutcome> {
    return this.discover(context);
  }

  private async discoveryRequest(path: string, scope: DiscoveryScope): Promise<WorkspaceDiscoveryOutcome> {
    const url = new URL(path, window.location.origin);
    if (scope.projectId !== null) url.searchParams.set("projectId", scope.projectId);
    let raw: RequestOutcome;
    try {
      raw = await this.client.request(new Request(url, { method: "GET" }));
    } catch {
      return { kind: "failed", scope, reason: "transport-error" };
    }
    const result = await this.interpreter.decodeJson(raw, (body) => discovery(body, scope));
    if (result.kind === "transport-error") return { kind: "failed", scope, reason: "transport-error" };
    if (result.kind === "invalid-response") return { kind: "failed", scope, reason: "invalid-response", status: result.response.status };
    if (result.kind === "http-error") {
      if (result.classification === "denied" || result.classification === "unavailable") {
        return { kind: result.classification, scope, status: result.status };
      }
      return { kind: "failed", scope, reason: "http-error", status: result.status };
    }
    const value = result.value;
    if (value.outcome !== "allowed") return { kind: value.outcome, scope, status: result.response.status };
    return {
      kind: "confirmed", scope, value,
      selectedWorkspaceId: scope.workspaceId,
      selectedProjectId: scope.projectId,
      workspaceChoices: value.workspaces.map(({ id, name, revision }) => ({ id, label: name, revision })),
      projectChoices: value.projects.map(({ id, name, revision }) => ({ id, label: name, revision })),
    };
  }

  /** Team choices are separately authorized; an omitted list is not an empty list. */
  async discoverTeams(request: TeamDiscoveryScope): Promise<TeamDiscoveryOutcome> {
    const scope = { ...request };
    if (!identifier(scope.actorId) || !identifier(scope.sessionId) || !identifier(scope.workspaceId) ||
        !this.client.isCurrentConfirmedContext(scope)) return { kind: "unavailable", scope };
    try {
      const url = new URL(`/api/workspaces/${encodeURIComponent(scope.workspaceId)}/people/team-choices`, window.location.origin);
      const raw = await this.client.request(new Request(url, { method: "GET" }));
      const result = await this.interpreter.decodeJson(raw, (body) => {
        if (!record(body) || body.actorId !== scope.actorId || body.sessionId !== scope.sessionId ||
            body.workspaceId !== scope.workspaceId || !Array.isArray(body.teams) ||
            !body.teams.every(choice) || !unique(body.teams, (team: WorkspaceDiscoveryChoice) => team.id)) return undefined;
        return body.teams as WorkspaceDiscoveryChoice[];
      });
      if (!this.client.isCurrentConfirmedContext(scope)) return { kind: "unavailable", scope };
      if (result.kind === "http-error" && result.classification === "denied") return { kind: "denied", scope };
      if (result.kind !== "confirmed") return { kind: "unavailable", scope };
      return {
        kind: "allowed", scope,
        teams: result.value.map(({ id, name, revision }) => ({ id, label: name, revision })),
      };
    } catch {
      return { kind: "unavailable", scope };
    }
  }

  async personalArrangement(call: PersonalArrangementCall): Promise<PersonalArrangementOutcome> {
    if (!identifier(call.workspaceId) || !identifier(call.accountId) || !identifier(call.personalContext) ||
        (call.method === "PUT" && (!columns(call.requestBody.collapsedColumns) ||
          !Number.isSafeInteger(call.requestBody.revision) || call.requestBody.revision < -1 ||
          !Number.isSafeInteger(call.requestBody.revision + 1)))) {
      throw new TypeError("Invalid personal arrangement request");
    }
    const origin: PersonalArrangementCall = call.method === "GET"
      ? { method: "GET", workspaceId: call.workspaceId, accountId: call.accountId, personalContext: call.personalContext }
      : { method: "PUT", workspaceId: call.workspaceId, accountId: call.accountId, personalContext: call.personalContext,
          requestBody: { collapsedColumns: [...call.requestBody.collapsedColumns], revision: call.requestBody.revision } };
    const context = UseWorkspaceUiStore.getState().acceptedContext;
    if (context === null || context.actorId !== origin.accountId || context.workspaceId !== origin.workspaceId ||
        !this.client.isCurrentConfirmedContext({ actorId: origin.accountId, sessionId: context.sessionId, workspaceId: origin.workspaceId })) {
      throw new TypeError("Personal arrangement requires the matching confirmed session and workspace");
    }
    const path = `/api/workspaces/${encodeURIComponent(origin.workspaceId)}` +
      `/personal-arrangements/${encodeURIComponent(origin.personalContext)}`;
    const url = new URL(path, window.location.origin);
    const request = origin.method === "GET"
      ? new Request(url, { method: "GET" })
      : new Request(url, {
          method: "PUT", headers: { "Content-Type": "application/json" },
          body: JSON.stringify(origin.requestBody),
        });
    const raw = await this.client.request(request);
    const outcome = await this.interpreter.decodeJson(raw, (body) => arrangement(body, origin));
    return { ...raw, outcome };
  }
}
