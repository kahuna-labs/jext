import { digestRecoverableEnvelope, SharedApiClient } from "./SharedApiClient";
import { RequestTransportError } from "./ApiResponseOutcomeInterpreter";
import type { RecoverableCommandBrowserValue } from "../state/operationCoordination";
import type { BrowserJsonValue } from "../models/browserCategories";
import type { RequestOutcome } from "./ApiResponseOutcomeInterpreter";
import type { AcceptedWorkspaceDeliveryContextBrowserProjection } from "../models/browserProjections";
import type { SecurityConfirmationTransportEnvelope, SecurityConfirmationTransportReceipt } from "./operationSchemas";

export type RequestOrigin = Readonly<Pick<
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  "actorId" | "sessionId" | "workspaceId"
>>;

export type BoundaryFailureKind =
  | "denied"
  | "stale"
  | "unavailable"
  | "invalid"
  | "failed"
  | "uncertain";

export type BoundaryOutcome<T> =
  | Readonly<{ kind: "confirmed"; origin: RequestOrigin; value: T; status: number; command?: RecoverableCommandBrowserValue }>
  | Readonly<{ kind: BoundaryFailureKind; origin: RequestOrigin; status?: number; command?: RecoverableCommandBrowserValue }>;

export type SecurityScope = Readonly<{ kind: "workspace" | "project" | "team" | "item"; resourceId: string }>;
export type SecurityCatalogControl = Readonly<{
  action: "security_role_manage" | "security_binding_manage" | "security_policy_manage";
  resourceType: "scope" | "role" | "binding" | "policy";
  resourceId: string;
  resourceRevision: number | null;
  scope: SecurityScope;
  decision: "allowed" | "denied" | "unavailable";
  principalKind?: "account" | "security_group";
  principalId?: string;
}>;
export type SecurityCatalogProjection = Readonly<{
  actorId: string; sessionId: string; workspaceId: string; scope: SecurityScope;
  capabilityChoices?: readonly string[];
  roles?: readonly Readonly<{ id: string; name: string; businessRoleId: string | null; scope: SecurityScope; revision: number; capabilityIds?: readonly string[] }>[];
  bindings?: readonly Readonly<{ roleId: string; principalKind: "account" | "security_group"; principalId: string; scope: SecurityScope }>[];
  groups?: readonly Readonly<{ id: string }>[];
  policies?: readonly Readonly<{ id: string; scope: SecurityScope; revision: number; settings?: Readonly<Record<string, BrowserJsonValue>> }>[];
  principals: readonly Readonly<{ id: string; name: string; revision: number }>[];
  controls: readonly SecurityCatalogControl[];
}>;

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
function identifier(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value.trim() === value && value !== "." && value !== "..";
}
function revision(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}
function json(value: unknown): value is BrowserJsonValue {
  if (value === null || typeof value === "boolean" || typeof value === "string") return true;
  if (typeof value === "number") return Number.isFinite(value);
  if (Array.isArray(value)) return value.every(json);
  return record(value) && Object.values(value).every(json);
}
function keys(value: Record<string, unknown>, required: readonly string[], optional: readonly string[] = []): boolean {
  return required.every((key) => Object.hasOwn(value, key)) && Object.keys(value).every((key) => required.includes(key) || optional.includes(key));
}
function scope(value: unknown, workspaceId: string): value is SecurityScope {
  return record(value) && keys(value, ["kind", "resourceId"]) &&
    (value.kind === "workspace" || value.kind === "project" || value.kind === "team" || value.kind === "item") &&
    identifier(value.resourceId) && (value.kind !== "workspace" || value.resourceId === workspaceId);
}
function sameScope(left: SecurityScope, right: SecurityScope): boolean {
  return left.kind === right.kind && left.resourceId === right.resourceId;
}
function validCatalog(value: unknown, origin: RequestOrigin, requested: SecurityScope): value is SecurityCatalogProjection {
  if (!record(value) || !keys(value, ["actorId", "sessionId", "workspaceId", "scope", "principals", "controls"], ["roles", "bindings", "groups", "policies", "capabilityChoices"]) ||
      value.actorId !== origin.actorId || value.sessionId !== origin.sessionId || value.workspaceId !== origin.workspaceId ||
      !scope(value.scope, origin.workspaceId) || !sameScope(value.scope, requested)) return false;
  const optionalArray = (item: unknown, validate: (entry: unknown) => boolean): boolean =>
    item === undefined || Array.isArray(item) && item.every(validate);
  const validRole = (entry: unknown): boolean => record(entry) && keys(entry, ["id", "name", "businessRoleId", "scope", "revision"], ["capabilityIds"]) &&
    identifier(entry.id) && typeof entry.name === "string" && (entry.businessRoleId === null || identifier(entry.businessRoleId)) &&
    scope(entry.scope, origin.workspaceId) && revision(entry.revision) &&
    (entry.capabilityIds === undefined || Array.isArray(entry.capabilityIds) && entry.capabilityIds.every(identifier) && new Set(entry.capabilityIds).size === entry.capabilityIds.length);
  const validBinding = (entry: unknown): boolean => record(entry) && keys(entry, ["roleId", "principalKind", "principalId", "scope"]) &&
    identifier(entry.roleId) && (entry.principalKind === "account" || entry.principalKind === "security_group") &&
    identifier(entry.principalId) && scope(entry.scope, origin.workspaceId);
  const validGroup = (entry: unknown): boolean => record(entry) && keys(entry, ["id"]) && identifier(entry.id);
  const validPolicy = (entry: unknown): boolean => record(entry) && keys(entry, ["id", "scope", "revision"], ["settings"]) &&
    identifier(entry.id) && scope(entry.scope, origin.workspaceId) && revision(entry.revision) &&
    (entry.settings === undefined || record(entry.settings) && json(entry.settings));
  const validPrincipal = (entry: unknown): boolean => record(entry) && keys(entry, ["id", "name", "revision"]) &&
    identifier(entry.id) && typeof entry.name === "string" && revision(entry.revision);
  const validControl = (entry: unknown): boolean => {
    if (!record(entry) || !keys(entry, ["action", "resourceType", "resourceId", "resourceRevision", "scope", "decision"], ["principalKind", "principalId"]) ||
        !(entry.action === "security_role_manage" || entry.action === "security_binding_manage" || entry.action === "security_policy_manage") ||
        !(entry.resourceType === "scope" || entry.resourceType === "role" || entry.resourceType === "binding" || entry.resourceType === "policy") ||
        !identifier(entry.resourceId) || !(entry.resourceRevision === null || revision(entry.resourceRevision)) || !scope(entry.scope, origin.workspaceId) ||
        !(entry.decision === "allowed" || entry.decision === "denied" || entry.decision === "unavailable")) return false;
    if (entry.resourceType === "binding") return entry.action === "security_binding_manage" &&
      (entry.principalKind === "account" || entry.principalKind === "security_group") && identifier(entry.principalId) && revision(entry.resourceRevision);
    if (entry.principalKind !== undefined || entry.principalId !== undefined) return false;
    if (entry.resourceType === "scope") return entry.resourceId === entry.scope.resourceId && entry.resourceRevision === null;
    return revision(entry.resourceRevision) && ((entry.resourceType === "role" && entry.action === "security_role_manage") ||
      (entry.resourceType === "policy" && entry.action === "security_policy_manage"));
  };
  if (!(value.capabilityChoices === undefined || Array.isArray(value.capabilityChoices) &&
        value.capabilityChoices.every(identifier) && new Set(value.capabilityChoices).size === value.capabilityChoices.length) ||
      !optionalArray(value.roles, validRole) || !optionalArray(value.bindings, validBinding) ||
      !optionalArray(value.groups, validGroup) || !optionalArray(value.policies, validPolicy) ||
      !Array.isArray(value.principals) || !value.principals.every(validPrincipal) ||
      !Array.isArray(value.controls) || !value.controls.every(validControl)) return false;
  const unique = (items: unknown, selector: (entry: Record<string, unknown>) => string): boolean =>
    items === undefined || Array.isArray(items) && new Set(items.map((item) => selector(item as Record<string, unknown>))).size === items.length;
  return unique(value.roles, (item) => String(item.id)) && unique(value.policies, (item) => String(item.id)) &&
    unique(value.groups, (item) => String(item.id)) && unique(value.principals, (item) => String(item.id)) &&
    unique(value.bindings, (item) => JSON.stringify([item.roleId, item.principalKind, item.principalId, item.scope]));
}

type RoleResponsibility = "workspace_administrator" | "project_administrator" | "product_owner" | "delivery_manager" | "contributor" | "team_lead" | "viewer";
type RoleContent = Readonly<{ name: string; businessRoleId: RoleResponsibility | null; capabilityIds: readonly string[] }>;
export type SecurityReviewedChange =
  | (Readonly<{ kind: "role"; operation: "create"; scope: SecurityScope }> & RoleContent)
  | (Readonly<{ kind: "role"; operation: "update"; scope: SecurityScope; roleId: string; revision: number }> & RoleContent)
  | Readonly<{ kind: "role"; operation: "delete"; scope: SecurityScope; roleId: string; revision: number }>
  | Readonly<{ kind: "binding"; operation: "assign" | "remove"; scope: SecurityScope; roleId: string; principalKind: "account" | "security_group"; principalId: string }>
  | Readonly<{ kind: "policy"; operation: "create"; scope: SecurityScope; settings: Readonly<Record<string, BrowserJsonValue>> }>
  | Readonly<{ kind: "policy"; operation: "update"; scope: SecurityScope; policyId: string; revision: number; settings: Readonly<Record<string, BrowserJsonValue>> }>
  | Readonly<{ kind: "policy"; operation: "delete"; scope: SecurityScope; policyId: string; revision: number }>;
export type SecurityBasisRevision = Readonly<{ resourceType: "role" | "policy"; resourceId: string; revision: number }>;
export type SecurityReviewProjection = Readonly<{
  reviewId: string; actorId: string; sessionId: string; workspaceId: string;
  intent: SecurityReviewedChange; impact: Readonly<{ change: SecurityReviewedChange; currentRevision: number | null }>;
  basisRevisions: readonly SecurityBasisRevision[]; validUntilUtc: string;
}>;
export type SecurityReviewSubmission = Readonly<{
  change: SecurityReviewedChange; catalog: SecurityCatalogProjection; control: SecurityCatalogControl;
}>;
export type SecurityReviewConfirmation = Readonly<{
  review: SecurityReviewProjection; catalog: SecurityCatalogProjection; control: SecurityCatalogControl;
}>;
export type SecurityConfirmationRecovery =
  | Readonly<{ state: "confirmed"; receipt: SecurityConfirmationTransportReceipt }>
  | Readonly<{ state: "rejected"; receipt: null }>;

function equalJson(left: unknown, right: unknown): boolean {
  if (left === right) return true;
  if (Array.isArray(left) || Array.isArray(right)) return Array.isArray(left) && Array.isArray(right) &&
    left.length === right.length && left.every((item, index) => equalJson(item, right[index]));
  if (!record(left) || !record(right)) return false;
  const leftKeys = Object.keys(left), rightKeys = Object.keys(right);
  return leftKeys.length === rightKeys.length && leftKeys.every((key) => Object.hasOwn(right, key) && equalJson(left[key], right[key]));
}
function validPolicySettings(value: unknown): boolean {
  if (!record(value) || !json(value) || !keys(value, [], ["deniedCapabilities", "deniedFields", "deniedRelationships"])) return false;
  if (value.deniedCapabilities !== undefined && (!Array.isArray(value.deniedCapabilities) || !value.deniedCapabilities.every(identifier))) return false;
  for (const [name, property] of [["deniedFields", "field"], ["deniedRelationships", "relationship"]] as const) {
    const entries = value[name];
    if (entries !== undefined && (!Array.isArray(entries) || !entries.every((entry) => record(entry) &&
      keys(entry, ["action", property]) && identifier(entry.action) && identifier(entry[property])))) return false;
  }
  return true;
}
function validChange(value: unknown, workspaceId: string): value is SecurityReviewedChange {
  if (!record(value) || !scope(value.scope, workspaceId)) return false;
  const common = ["kind", "operation", "scope"];
  if (value.kind === "binding") return (value.operation === "assign" || value.operation === "remove") &&
    keys(value, [...common, "roleId", "principalKind", "principalId"]) && identifier(value.roleId) &&
    (value.principalKind === "account" || value.principalKind === "security_group") && identifier(value.principalId);
  if (value.kind !== "role" && value.kind !== "policy") return false;
  if (!(value.operation === "create" || value.operation === "update" || value.operation === "delete")) return false;
  const idField = value.kind === "role" ? "roleId" : "policyId";
  const required = [...common, ...(value.operation === "create" ? [] : [idField, "revision"]),
    ...(value.operation === "delete" ? [] : value.kind === "role" ? ["name", "businessRoleId", "capabilityIds"] : ["settings"])];
  if (!keys(value, required) || (value.operation !== "create" && (!identifier(value[idField]) || !revision(value.revision))) ||
      (value.operation === "update" && value.revision === Number.MAX_SAFE_INTEGER)) return false;
  if (value.operation === "delete") return true;
  if (value.kind === "policy") return validPolicySettings(value.settings);
  const businessRoles: readonly string[] = ["workspace_administrator", "project_administrator", "product_owner", "delivery_manager", "contributor", "team_lead", "viewer"];
  return typeof value.name === "string" && value.name.trim().length > 0 &&
    (value.businessRoleId === null || typeof value.businessRoleId === "string" && businessRoles.includes(value.businessRoleId)) &&
    Array.isArray(value.capabilityIds) && value.capabilityIds.length > 0 && value.capabilityIds.every(identifier) &&
    new Set(value.capabilityIds).size === value.capabilityIds.length;
}
function currentProof(origin: RequestOrigin, change: SecurityReviewedChange, catalog: SecurityCatalogProjection,
                      control: SecurityCatalogControl, requireAllowed = true): boolean {
  if (!validCatalog(catalog, origin, catalog.scope) ||
      !catalog.controls.some((item) => equalJson(item, control)) || (requireAllowed && control.decision !== "allowed") ||
      !sameScope(control.scope, change.scope) || control.action !== `security_${change.kind}_manage`) return false;
  if (change.kind === "role" && change.operation !== "delete" &&
      (catalog.capabilityChoices === undefined || !change.capabilityIds.every((id) => catalog.capabilityChoices?.includes(id)))) return false;
  if (change.kind === "role" && change.operation !== "create") return control.resourceType === "role" &&
    control.resourceId === change.roleId && control.resourceRevision === change.revision &&
    catalog.roles?.some((item) => item.id === change.roleId && item.revision === change.revision && sameScope(item.scope, change.scope)) === true;
  if (change.kind === "policy" && change.operation !== "create") return control.resourceType === "policy" &&
    control.resourceId === change.policyId && control.resourceRevision === change.revision &&
    catalog.policies?.some((item) => item.id === change.policyId && item.revision === change.revision && sameScope(item.scope, change.scope)) === true;
  if (change.kind === "binding") {
    const role = catalog.roles?.find((item) => item.id === change.roleId);
    const principalVisible = change.principalKind === "account"
      ? catalog.principals.some((item) => item.id === change.principalId)
      : catalog.groups?.some((item) => item.id === change.principalId) === true;
    if (role === undefined || !principalVisible) return false;
    return change.operation === "assign"
      ? control.resourceType === "scope" && control.resourceId === change.scope.resourceId && control.resourceRevision === null
      : control.resourceType === "binding" && control.resourceId === change.roleId && control.resourceRevision === role.revision &&
        control.principalKind === change.principalKind && control.principalId === change.principalId &&
        catalog.bindings?.some((item) => item.roleId === change.roleId && item.principalKind === change.principalKind &&
          item.principalId === change.principalId && sameScope(item.scope, change.scope)) === true;
  }
  return control.resourceType === "scope" && control.resourceId === change.scope.resourceId && control.resourceRevision === null;
}
function expectedBasis(change: SecurityReviewedChange, catalog: SecurityCatalogProjection): readonly SecurityBasisRevision[] | null {
  if (change.kind === "binding") {
    const role = catalog.roles?.find((item) => item.id === change.roleId);
    return role === undefined ? null : [{ resourceType: "role", resourceId: role.id, revision: role.revision }];
  }
  if (change.operation === "create") return [];
  return [{ resourceType: change.kind, resourceId: change.kind === "role" ? change.roleId : change.policyId, revision: change.revision }];
}
function utcTime(value: unknown): value is string {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|\+00:00)$/.test(value)) return false;
  return Number.isFinite(Date.parse(value));
}
function validReview(value: unknown, origin: RequestOrigin, change: SecurityReviewedChange,
                     expected: readonly SecurityBasisRevision[]): value is Omit<SecurityReviewProjection, "sessionId"> {
  if (!record(value) || !keys(value, ["reviewId", "actorId", "workspaceId", "intent", "impact", "basisRevisions", "validUntilUtc"]) ||
      !identifier(value.reviewId) || value.actorId !== origin.actorId || value.workspaceId !== origin.workspaceId ||
      !validChange(value.intent, origin.workspaceId) || !equalJson(value.intent, change) ||
      !record(value.impact) || !keys(value.impact, ["change", "currentRevision"]) ||
      !equalJson(value.impact.change, change) || !equalJson(value.basisRevisions, expected) ||
      value.impact.currentRevision !== (expected[0]?.revision ?? null) || !utcTime(value.validUntilUtc)) return false;
  return Date.parse(value.validUntilUtc) > Date.now();
}

export function validConfirmationReceipt(value: unknown, review: SecurityReviewProjection, command: RecoverableCommandBrowserValue): value is SecurityConfirmationTransportReceipt {
  if (!record(value) || !keys(value, ["operationId", "reviewId", "auditEventId", "change"]) ||
      value.operationId !== command.operationId || value.reviewId !== review.reviewId || !identifier(value.auditEventId) ||
      !record(value.change) || value.change.kind !== review.intent.kind || !equalJson(value.change.scope, review.intent.scope)) return false;
  const change = review.intent, receipt = value.change;
  if (change.kind === "binding") return keys(receipt, ["kind", "roleId", "principalKind", "principalId", "scope"]) &&
    receipt.roleId === change.roleId && receipt.principalKind === change.principalKind && receipt.principalId === change.principalId;
  const targetKey = change.kind === "role" ? "roleId" : "policyId";
  if (!keys(receipt, ["kind", targetKey, "scope", "revision"]) || !identifier(receipt[targetKey])) return false;
  if (change.operation !== "create" && receipt[targetKey] !== (change.kind === "role" ? change.roleId : change.policyId)) return false;
  return receipt.revision === (change.operation === "create" ? 0 : change.revision + (change.operation === "update" ? 1 : 0));
}

/** An uncertain failure retains the original command because a commit may have occurred. */
export class SecurityConfirmationFailure extends Error {
  constructor(readonly outcome: BoundaryFailureKind, message: string, readonly command?: RecoverableCommandBrowserValue) {
    super(message);
    this.name = "SecurityConfirmationFailure";
  }
}

function validOrigin(origin: RequestOrigin): boolean {
  return [origin.actorId, origin.sessionId, origin.workspaceId].every(
    (value) => typeof value === "string" && value.length > 0 && value.trim() === value,
  );
}

function failure(origin: RequestOrigin, kind: BoundaryFailureKind, status?: number): BoundaryOutcome<never> {
  return { kind, origin, ...(status === undefined ? {} : { status }) };
}

function readFailure(origin: RequestOrigin, outcome: RequestOutcome): BoundaryOutcome<never> {
  if (outcome.kind === "transport-error") return failure(origin, "unavailable");
  const { status, classification } = outcome;
  if (classification === "denied") return failure(origin, "denied", status);
  if (classification === "invalid") return failure(origin, "invalid", status);
  if (classification === "conflict") return failure(origin, "stale", status);
  if (classification === "unavailable" || status >= 500) return failure(origin, "unavailable", status);
  return failure(origin, "failed", status);
}

const pendingReviewCreations = new Set<string>();
const pendingConfirmations = new Set<string>();
const uncertainConfirmations = new Map<string, RecoverableCommandBrowserValue>();

export class SecurityAdministrationInterface {
  constructor(private readonly client = new SharedApiClient()) {}

  async choices(origin: RequestOrigin, selected: string | SecurityScope | null = null,
    signal?: AbortSignal): Promise<BoundaryOutcome<SecurityCatalogProjection>> {
    const captured = { ...origin };
    const requested: SecurityScope = selected === null ? { kind: "workspace", resourceId: captured.workspaceId }
      : typeof selected === "string" ? { kind: "project", resourceId: selected } : { ...selected };
    if (!validOrigin(captured) || !scope(requested, captured.workspaceId)) return failure(captured, "invalid");
    if (!this.client.isCurrentConfirmedContext(captured)) return failure(captured, "unavailable");

    const path = `/api/workspaces/${encodeURIComponent(captured.workspaceId)}/security/choices`;
    try {
      const url = new URL(path, window.location.origin);
      if (requested.kind === "project") url.searchParams.set("projectId", requested.resourceId);
      else if (requested.kind !== "workspace") {
        url.searchParams.set("scopeKind", requested.kind);
        url.searchParams.set("scopeId", requested.resourceId);
      }
      const outcome = await this.client.request(new Request(url, {
        method: "GET",
        headers: { Accept: "application/json" },
        signal,
      }));
      if (!this.client.isCurrentConfirmedContext(captured)) return failure(captured, "stale");
      if (outcome.kind === "transport-error" || !outcome.response.ok) return readFailure(captured, outcome);

      let body: unknown;
      try { body = await outcome.response.json(); }
      catch { return failure(captured, "unavailable", outcome.status); }
      if (!this.client.isCurrentConfirmedContext(captured)) return failure(captured, "stale");
      return validCatalog(body, captured, requested)
        ? { kind: "confirmed", origin: captured, value: body, status: outcome.status }
        : failure(captured, "unavailable", outcome.status);
    } catch {
      return failure(captured, "unavailable");
    }
  }

  async createReview(
    origin: RequestOrigin,
    submission: SecurityReviewSubmission,
  ): Promise<BoundaryOutcome<SecurityReviewProjection>> {
    const captured = { ...origin };
    let change: SecurityReviewedChange;
    let catalog: SecurityCatalogProjection;
    let control: SecurityCatalogControl;
    try {
      ({ change, catalog, control } = structuredClone(submission));
      if (!validOrigin(captured) || !validChange(change, captured.workspaceId) || !record(catalog) || !scope(catalog.scope, captured.workspaceId) || !validCatalog(catalog, captured, catalog.scope)) {
        return failure(captured, "invalid");
      }
      if (!currentProof(captured, change, catalog, control, false)) return failure(captured, "stale");
      if (control.decision !== "allowed") return failure(captured, control.decision === "denied" ? "denied" : "unavailable");
    } catch { return failure(captured, "invalid"); }
    if (!this.client.isCurrentConfirmedContext(captured)) return failure(captured, "stale");
    const basis = expectedBasis(change, catalog);
    if (basis === null) return failure(captured, "unavailable");
    const key = JSON.stringify([captured.actorId, captured.sessionId, captured.workspaceId, change]);
    if (pendingReviewCreations.has(key)) return failure(captured, "unavailable");
    pendingReviewCreations.add(key);
    try {
      const path = `/api/workspaces/${encodeURIComponent(captured.workspaceId)}/security/reviews`;
      const outcome = await this.client.request(new Request(new URL(path, window.location.origin), {
        method: "POST", headers: { Accept: "application/json", "Content-Type": "application/json" },
        body: JSON.stringify(change),
      }));
      if (outcome.kind === "transport-error") return failure(captured, "uncertain");
      if (!outcome.response.ok) {
        if (outcome.status >= 500) return failure(captured, "uncertain", outcome.status);
        return readFailure(captured, outcome);
      }
      let body: unknown;
      try { body = await outcome.response.json(); }
      catch { return failure(captured, "uncertain", outcome.status); }
      if (!this.client.isCurrentConfirmedContext(captured)) return failure(captured, "stale", outcome.status);
      if (!validReview(body, captured, change, basis)) return failure(captured, "uncertain", outcome.status);
      return { kind: "confirmed", origin: captured, status: outcome.status, value: { ...body, sessionId: captured.sessionId } };
    } catch {
      return failure(captured, "unavailable");
    } finally {
      pendingReviewCreations.delete(key);
    }
  }

  async confirmReview(
    origin: RequestOrigin,
    submission: SecurityReviewConfirmation,
  ): Promise<BoundaryOutcome<SecurityConfirmationTransportReceipt>> {
    const captured = { ...origin };
    let review: SecurityReviewProjection, catalog: SecurityCatalogProjection, control: SecurityCatalogControl;
    try {
      ({ review, catalog, control } = structuredClone(submission));
      if (!validOrigin(captured) || !record(review) || !keys(review, ["reviewId", "actorId", "sessionId", "workspaceId", "intent", "impact", "basisRevisions", "validUntilUtc"]) ||
          review.sessionId !== captured.sessionId || !validChange(review.intent, captured.workspaceId) ||
          !record(catalog) || !scope(catalog.scope, captured.workspaceId) || !validCatalog(catalog, captured, catalog.scope)) return failure(captured, "invalid");
      if (!currentProof(captured, review.intent, catalog, control, false)) return failure(captured, "stale");
      if (control.decision !== "allowed") return failure(captured, control.decision === "denied" ? "denied" : "unavailable");
      const basis = expectedBasis(review.intent, catalog);
      const { sessionId: _sessionId, ...wireReview } = review;
      if (basis === null || !validReview(wireReview, captured, review.intent, basis)) return failure(captured, "stale");
    } catch { return failure(captured, "invalid"); }
    if (!this.client.isCurrentConfirmedContext(captured)) return failure(captured, "stale");
    const key = JSON.stringify([captured.actorId, captured.sessionId, captured.workspaceId, review.reviewId]);
    const retained = uncertainConfirmations.get(key);
    if (retained !== undefined) return { kind: "uncertain", origin: captured, command: retained };
    if (pendingConfirmations.has(key)) return failure(captured, "unavailable");
    pendingConfirmations.add(key);
    try {
      const envelope: SecurityConfirmationTransportEnvelope = {
        version: 1, operationKind: "security.review.confirm",
        scope: { actorId: captured.actorId, workspaceId: captured.workspaceId, reviewId: review.reviewId },
        intent: review.intent as unknown as Readonly<Record<string, BrowserJsonValue>>,
        expectedRevisions: review.basisRevisions,
      };
      const command: RecoverableCommandBrowserValue<SecurityConfirmationTransportEnvelope> = {
        actorId: captured.actorId, workspaceId: captured.workspaceId, operationKind: envelope.operationKind,
        operationId: crypto.randomUUID(), envelope, intentDigest: await digestRecoverableEnvelope(envelope),
      };
      if (!this.client.isCurrentConfirmedContext(captured) || Date.parse(review.validUntilUtc) <= Date.now()) return failure(captured, "stale");
      const uncertain = (status?: number): BoundaryOutcome<never> => {
        uncertainConfirmations.set(key, command);
        return { kind: "uncertain", origin: captured, command, ...(status === undefined ? {} : { status }) };
      };
      let response: Response;
      try {
        response = await this.client.sendRecoverableCommand({ method: "POST", path: `/api/workspaces/${encodeURIComponent(captured.workspaceId)}/security/reviews/${encodeURIComponent(review.reviewId)}/confirm`, command });
      } catch (error) {
        return error instanceof RequestTransportError ? uncertain() : failure(captured, "unavailable");
      }
      if (!this.client.isCurrentConfirmedContext(captured)) return uncertain(response.status);
      if (!response.ok) {
        if (response.status >= 500) return uncertain(response.status);
        const kind = response.status === 403 ? "denied" : response.status === 409 ? "stale" :
          response.status === 400 || response.status === 422 ? "invalid" : "failed";
        return failure(captured, kind, response.status);
      }
      let body: unknown;
      try { body = await response.json(); } catch { return uncertain(response.status); }
      if (!this.client.isCurrentConfirmedContext(captured) || !validConfirmationReceipt(body, review, command)) return uncertain(response.status);
      return { kind: "confirmed", origin: captured, value: body, status: response.status, command };
    } catch { return failure(captured, "unavailable"); }
    finally { pendingConfirmations.delete(key); }
  }

  async recoverConfirmation(origin: RequestOrigin, review: SecurityReviewProjection,
    command: RecoverableCommandBrowserValue): Promise<BoundaryOutcome<SecurityConfirmationRecovery>> {
    const captured = { ...origin };
    const key = JSON.stringify([captured.actorId, captured.sessionId, captured.workspaceId, review.reviewId]);
    const retained = uncertainConfirmations.get(key);
    if (!validOrigin(captured) || review.actorId !== captured.actorId || review.sessionId !== captured.sessionId ||
        review.workspaceId !== captured.workspaceId || retained === undefined || !equalJson(retained, command) ||
        command.actorId !== captured.actorId || command.workspaceId !== captured.workspaceId ||
        command.operationKind !== "security.review.confirm" || command.envelope.operationKind !== command.operationKind ||
        command.envelope.version !== 1 || !equalJson(command.envelope.scope, { actorId: captured.actorId,
          workspaceId: captured.workspaceId, reviewId: review.reviewId }) || !equalJson(command.envelope.intent, review.intent) ||
        !equalJson(command.envelope.expectedRevisions, review.basisRevisions) ||
        await digestRecoverableEnvelope(command.envelope) !== command.intentDigest || !this.client.isCurrentConfirmedContext(captured))
      return failure(captured, "stale");
    try {
      const path = `/api/workspaces/${encodeURIComponent(captured.workspaceId)}/operation-outcomes/${encodeURIComponent(command.operationKind)}/${encodeURIComponent(command.operationId)}`;
      const result = await this.client.request(new Request(new URL(path, window.location.origin), {
        method: "GET", headers: { "X-Operation-Intent-Digest": command.intentDigest },
      }), { kind: "recovery" });
      if (result.kind === "transport-error" || !result.response.ok || !this.client.isCurrentConfirmedContext(captured))
        return failure(captured, "unavailable");
      const body: unknown = await result.response.json();
      if (!this.client.isCurrentConfirmedContext(captured) || !record(body) || body.operationKind !== command.operationKind ||
          body.operationId !== command.operationId || body.intentDigest !== command.intentDigest) return failure(captured, "unavailable");
      const value: SecurityConfirmationRecovery | null = body.state === "rejected" && body.receipt === null
        ? { state: "rejected", receipt: null } : body.state === "confirmed" && validConfirmationReceipt(body.receipt, review, command)
          ? { state: "confirmed", receipt: body.receipt } : null;
      if (value === null) return failure(captured, "unavailable");
      uncertainConfirmations.delete(key);
      return { kind: "confirmed", origin: captured, value, status: result.status, command };
    } catch { return failure(captured, "unavailable"); }
  }
}
