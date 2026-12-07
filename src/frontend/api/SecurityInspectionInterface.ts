import type {
  IAdministrationRolesAndPoliciesView,
  InspectionOrigin,
  InspectionRequestOrigin,
  InspectionSelection,
  ISecurityInspectionInterface,
} from "../contracts/dependencyInjection";
import { ApiResponseOutcomeInterpreter } from "./ApiResponseOutcomeInterpreter";
import type { RequestOutcome } from "./ApiResponseOutcomeInterpreter";
import type { AccessDecisionBrowserCategory, BrowserJsonValue } from "../models/browserCategories";
import { RemoteCallCoordinationGuard } from "./RemoteCallCoordinationGuard";
import { SharedApiClient } from "./SharedApiClient";

export type InspectionCandidateScope = InspectionRequestOrigin & Readonly<{
  mode: InspectionOrigin["mode"];
  selection: Partial<InspectionSelection>;
}>;

export type BoundInspectionOrigin = InspectionOrigin & Pick<InspectionRequestOrigin, "sessionId">;

export type InspectionCandidatesProjection = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  mode: InspectionOrigin["mode"];
  scope: Readonly<{ kind: InspectionSelection["scopeKind"]; resourceId: string }>;
  selection: Partial<InspectionSelection>;
  principals: readonly Readonly<{ id: string; name: string; revision: number | null }>[];
  resources: readonly Readonly<{ resourceKind: string; id: string; name: string; revision: number | null }>[];
  actions: readonly string[];
  scopes: readonly Readonly<{ kind: InspectionSelection["scopeKind"]; resourceId: string }>[];
}>;

/** Decision evidence bound to the exact inspection selection. */
export type InspectionDecisionProjection = Readonly<{
  origin: BoundInspectionOrigin;
  decision: AccessDecisionBrowserCategory;
  origins: readonly BrowserJsonValue[];
  restrictions: readonly string[];
}>;

export type InspectionFailureKind =
  | "denied"
  | "unavailable"
  | "invalid"
  | "stale"
  | "suppressed"
  | "clientFailure"
  | "httpFailure"
  | "transportFailure";

/** A failure contains no candidate or decision data. */
export type InspectionBoundaryOutcome<Scope, Value> =
  | Readonly<{ kind: "confirmed"; scope: Scope; value: Value; status: number }>
  | Readonly<{ kind: InspectionFailureKind; scope: Scope; status?: number; error?: unknown }>;

const selectionKeys = [
  "scopeKind", "scopeId", "principalId", "resourceKind", "resourceId", "action", "field", "relationship",
] as const;

function canonical(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value.trim() === value;
}

function validOrigin(origin: InspectionRequestOrigin): boolean {
  return canonical(origin.actorId) && canonical(origin.sessionId) && canonical(origin.workspaceId) &&
    origin.workspaceId !== "." && origin.workspaceId !== "..";
}

function validSelection(selection: unknown, partial: boolean): boolean {
  if (typeof selection !== "object" || selection === null || Array.isArray(selection)) return false;
  const values = selection as Record<string, unknown>;
  if (Object.keys(values).some((key) => !selectionKeys.some((allowed) => allowed === key))) return false;
  return selectionKeys.every((key) => {
    if (!Object.hasOwn(values, key)) return partial;
    const value = values[key];
    if (key === "scopeKind") return value === "workspace" || value === "project" || value === "team" || value === "item";
    return (key === "field" || key === "relationship") && value === null || canonical(value);
  });
}

function samePartialSelection(left: Partial<InspectionSelection>, right: Partial<InspectionSelection>): boolean {
  return selectionKeys.every((key) => Object.hasOwn(left, key) === Object.hasOwn(right, key) && left[key] === right[key]);
}

function validCandidateProjection(value: unknown, origin: InspectionCandidateScope): value is InspectionCandidatesProjection {
  if (typeof value !== "object" || value === null || Array.isArray(value)) return false;
  const projection = value as InspectionCandidatesProjection;
  if (Object.keys(value).some((key) => !["actorId", "sessionId", "workspaceId", "mode", "scope", "selection", "principals", "resources", "actions", "scopes"].includes(key))) return false;
  if (projection.actorId !== origin.actorId || projection.sessionId !== origin.sessionId ||
      projection.workspaceId !== origin.workspaceId || projection.mode !== origin.mode ||
      !validSelection(projection.selection, true) || !samePartialSelection(projection.selection, origin.selection) ||
      typeof projection.scope !== "object" || projection.scope === null ||
      projection.scope.kind !== (origin.selection.scopeKind ?? "workspace") ||
      projection.scope.resourceId !== (origin.selection.scopeId ?? origin.workspaceId) ||
      Object.keys(projection.scope).some((key) => key !== "kind" && key !== "resourceId")) return false;
  const choice = (entry: unknown, resource: boolean): boolean => {
    if (typeof entry !== "object" || entry === null || Array.isArray(entry)) return false;
    const item = entry as Record<string, unknown>;
    return canonical(item.id) && typeof item.name === "string" &&
      (item.revision === null || (typeof item.revision === "number" && Number.isSafeInteger(item.revision) && item.revision >= 0)) &&
      (!resource || canonical(item.resourceKind)) &&
      Object.keys(item).every((key) => ["id", "name", "revision", ...(resource ? ["resourceKind"] : [])].includes(key));
  };
  const validScope = (entry: unknown): entry is InspectionCandidatesProjection["scope"] => {
    if (typeof entry !== "object" || entry === null || Array.isArray(entry)) return false;
    const item = entry as Record<string, unknown>;
    return ["workspace", "project", "team", "item"].includes(String(item.kind)) && canonical(item.resourceId) &&
      (item.kind !== "workspace" || item.resourceId === origin.workspaceId) &&
      Object.keys(item).every((key) => key === "kind" || key === "resourceId");
  };
  return Array.isArray(projection.principals) && projection.principals.every((item) => choice(item, false)) &&
    new Set(projection.principals.map((item) => item.id)).size === projection.principals.length &&
    Array.isArray(projection.resources) && projection.resources.every((item) => choice(item, true)) &&
    new Set(projection.resources.map((item) => JSON.stringify([item.resourceKind, item.id]))).size === projection.resources.length &&
    Array.isArray(projection.actions) && projection.actions.every(canonical) &&
    new Set(projection.actions).size === projection.actions.length &&
    Array.isArray(projection.scopes) && projection.scopes.every(validScope) &&
    new Set(projection.scopes.map((item) => JSON.stringify([item.kind, item.resourceId]))).size === projection.scopes.length;
}

function sameSelection(left: InspectionSelection, right: InspectionSelection): boolean {
  return selectionKeys.every((key) => left[key] === right[key]);
}

function sameInspectionOrigin(left: BoundInspectionOrigin, right: InspectionOrigin): boolean {
  return left.actorId === right.actorId && left.workspaceId === right.workspaceId &&
    (!("sessionId" in right) || right.sessionId === left.sessionId) &&
    left.mode === right.mode && sameSelection(left.selection, right.selection);
}

function validBoundOrigin(value: unknown): value is BoundInspectionOrigin {
  if (typeof value !== "object" || value === null) return false;
  const origin = value as BoundInspectionOrigin;
  if (Array.isArray(value) || Object.keys(value).length !== 5 ||
      !["actorId", "sessionId", "workspaceId", "mode", "selection"].every((key) => Object.hasOwn(value, key))) return false;
  return validOrigin(origin) && (origin.mode === "inspect" || origin.mode === "simulate") &&
    validSelection(origin.selection, false);
}

function validJson(value: unknown, ancestors = new Set<object>()): value is BrowserJsonValue {
  if (value === null || typeof value === "string" || typeof value === "boolean") return true;
  if (typeof value === "number") return Number.isFinite(value);
  if (typeof value !== "object" || ancestors.has(value)) return false;
  if (!Array.isArray(value) && Object.getPrototypeOf(value) !== Object.prototype && Object.getPrototypeOf(value) !== null) return false;
  ancestors.add(value);
  const valid = (Array.isArray(value) ? value : Object.values(value)).every((entry) => validJson(entry, ancestors));
  ancestors.delete(value);
  return valid;
}

function validDecision(value: unknown, scope: BoundInspectionOrigin): value is InspectionDecisionProjection {
  if (typeof value !== "object" || value === null) return false;
  if (Array.isArray(value) || Object.keys(value).length !== 4 ||
      !["origin", "decision", "origins", "restrictions"].every((key) => Object.hasOwn(value, key))) return false;
  const projection = value as InspectionDecisionProjection;
  return validBoundOrigin(projection.origin) && sameInspectionOrigin(projection.origin, scope) &&
    (projection.decision === "allowed" || projection.decision === "denied" || projection.decision === "unavailable") &&
    Array.isArray(projection.origins) && projection.origins.every((entry) => validJson(entry)) &&
    Array.isArray(projection.restrictions) && projection.restrictions.every((entry) => typeof entry === "string");
}

function failure<Scope>(
  scope: Scope,
  kind: InspectionFailureKind,
  status?: number,
  error?: unknown,
): InspectionBoundaryOutcome<Scope, never> {
  return { kind, scope, ...(status === undefined ? {} : { status }),
    ...(error === undefined ? {} : { error }) };
}

function responseFailure<Scope>(
  scope: Scope,
  outcome: RequestOutcome,
): InspectionBoundaryOutcome<Scope, never> {
  if (outcome.kind === "transport-error") return failure(scope, "transportFailure", undefined, outcome.error);
  if (outcome.classification === "denied") return failure(scope, "denied", outcome.status);
  if (outcome.classification === "invalid") return failure(scope, "invalid", outcome.status);
  if (outcome.classification === "unavailable" || outcome.status >= 500) {
    return failure(scope, "unavailable", outcome.status);
  }
  return failure(scope, "httpFailure", outcome.status);
}

const candidateGuard = new RemoteCallCoordinationGuard();

export class SecurityInspectionInterface implements ISecurityInspectionInterface {
  constructor(
    private readonly client = new SharedApiClient(),
    private readonly view: IAdministrationRolesAndPoliciesView | null = null,
    private readonly guard = candidateGuard,
  ) {}

  async candidates(scope: InspectionCandidateScope, signal?: AbortSignal): Promise<InspectionBoundaryOutcome<InspectionCandidateScope, InspectionCandidatesProjection>> {
    if (typeof scope !== "object" || scope === null) return failure(scope, "invalid");
    const captured: InspectionCandidateScope = { ...scope, selection: { ...scope.selection } };
    if (!validOrigin(captured) || (captured.mode !== "inspect" && captured.mode !== "simulate") ||
        !validSelection(scope.selection, true) || !validSelection(captured.selection, true) ||
        (Object.hasOwn(captured.selection, "scopeKind") !== Object.hasOwn(captured.selection, "scopeId")) ||
        (captured.selection.scopeKind === "workspace" && captured.selection.scopeId !== captured.workspaceId)) return failure(captured, "invalid");
    if (!this.client.isCurrentConfirmedContext(captured)) return failure(captured, "stale");

    const release = this.guard.tryBeginAutomatic(
      JSON.stringify([captured.actorId, captured.sessionId, captured.workspaceId]),
      JSON.stringify(["inspection-candidates", captured.mode,
        ...selectionKeys.map((key) => [key in captured.selection, captured.selection[key]])]),
    );
    if (release === null) return failure(captured, "suppressed");
    const onAbort = () => release();
    signal?.addEventListener("abort", onAbort, { once: true });
    if (signal?.aborted) {
      release();
      signal.removeEventListener("abort", onAbort);
      return failure(captured, "stale");
    }

    try {
      const url = new URL(`/api/workspaces/${encodeURIComponent(captured.workspaceId)}/security/inspection-candidates`, window.location.origin);
      // Preserve every present selection key, including explicit nulls.
      url.searchParams.set("mode", captured.mode);
      for (const key of selectionKeys) {
        const value = captured.selection[key];
        if (value !== undefined && value !== null) url.searchParams.set(key, value);
        else if (value === null && (key === "field" || key === "relationship")) {
          url.searchParams.set(`${key}Null`, "1");
        }
      }
      const outcome = await this.client.request(new Request(url, {
        method: "GET", headers: { Accept: "application/json" }, signal,
      }));
      if (!this.client.isCurrentConfirmedContext(captured)) return failure(captured, "stale");
      if (outcome.kind === "transport-error" || !outcome.response.ok) return responseFailure(captured, outcome);

      const decoded = await new ApiResponseOutcomeInterpreter().decodeJson(outcome,
        (body) => validCandidateProjection(body, captured) ? body : undefined);
      if (!this.client.isCurrentConfirmedContext(captured)) return failure(captured, "stale");
      if (decoded.kind === "confirmed") return { kind: "confirmed", scope: captured, value: decoded.value, status: outcome.status };
      if (decoded.kind === "transport-error") return failure(captured, "transportFailure", outcome.status, decoded.error);
      return failure(captured, "invalid", outcome.status);
    } catch (error) {
      return this.client.isCurrentConfirmedContext(captured)
        ? failure(captured, "clientFailure", undefined, error)
        : failure(captured, "stale");
    } finally {
      signal?.removeEventListener("abort", onAbort);
      release();
    }
  }

  inspect(origin: InspectionRequestOrigin, selection: InspectionSelection): Promise<InspectionBoundaryOutcome<BoundInspectionOrigin, InspectionDecisionProjection>> {
    return this.requestInspection(origin, selection, "inspect");
  }

  simulate(origin: InspectionRequestOrigin, selection: InspectionSelection): Promise<InspectionBoundaryOutcome<BoundInspectionOrigin, InspectionDecisionProjection>> {
    return this.requestInspection(origin, selection, "simulate");
  }

  private async requestInspection(
    origin: InspectionRequestOrigin,
    selection: InspectionSelection,
    mode: InspectionOrigin["mode"],
  ): Promise<InspectionBoundaryOutcome<BoundInspectionOrigin, InspectionDecisionProjection>> {
    const captured: BoundInspectionOrigin = { ...origin, mode, selection: { ...selection } };
    let result: InspectionBoundaryOutcome<BoundInspectionOrigin, InspectionDecisionProjection>;
    if (!validOrigin(captured) || !validSelection(captured.selection, false) ||
        (captured.selection.scopeKind === "workspace" && captured.selection.scopeId !== captured.workspaceId)) {
      result = failure(captured, "invalid");
    } else if (!this.client.isCurrentConfirmedContext(captured)) {
      result = failure(captured, "stale");
    } else {
      try {
        const url = new URL(`/api/workspaces/${encodeURIComponent(captured.workspaceId)}/security/inspections`, window.location.origin);
        const outcome = await this.client.request(new Request(url, {
          method: "POST",
          headers: { Accept: "application/json", "Content-Type": "application/json" },
          body: JSON.stringify({ mode, selection: captured.selection }),
        }), { kind: "explicit" });
        if (!this.client.isCurrentConfirmedContext(captured)) result = failure(captured, "stale");
        else if (outcome.kind === "transport-error" || !outcome.response.ok) result = responseFailure(captured, outcome);
        else {
          const decoded = await new ApiResponseOutcomeInterpreter().decodeJson(outcome,
            (body) => validDecision(body, captured) ? body : undefined);
          if (!this.client.isCurrentConfirmedContext(captured)) result = failure(captured, "stale");
          else if (decoded.kind === "confirmed") result = { kind: "confirmed", scope: captured,
            value: decoded.value, status: outcome.status };
          else result = failure(captured, decoded.kind === "transport-error" ? "transportFailure" : "invalid",
            outcome.status);
        }
      } catch (error) {
        result = this.client.isCurrentConfirmedContext(captured)
          ? failure(captured, "clientFailure", undefined, error)
          : failure(captured, "stale");
      }
    }
    this.handleInspectionResponse(result, captured);
    return result;
  }

  handleInspectionResponse(outcome: unknown, origin: InspectionOrigin): void {
    if (this.view === null || typeof outcome !== "object" || outcome === null ||
        typeof origin !== "object" || origin === null) return;
    const result = outcome as Partial<InspectionBoundaryOutcome<BoundInspectionOrigin, InspectionDecisionProjection>>;
    const scope = result.scope;
    if (!validBoundOrigin(scope) ||
        !validSelection(origin.selection, false) || !sameInspectionOrigin(scope, origin) ||
        !this.client.isCurrentConfirmedContext(scope) || !this.view.isCurrentInspection(scope)) return;

    if (result.kind === "confirmed") {
      if (typeof result.status !== "number" || !Number.isInteger(result.status) || result.status < 200 ||
          result.status >= 300 || !validDecision(result.value, scope)) return;
    } else {
      const failureKinds: readonly InspectionFailureKind[] = ["denied", "unavailable", "invalid",
        "stale", "suppressed", "clientFailure", "httpFailure", "transportFailure"];
      if (result.kind === undefined || !failureKinds.includes(result.kind)) return;
    }
    this.view.displayInspection(result, scope);
  }
}
