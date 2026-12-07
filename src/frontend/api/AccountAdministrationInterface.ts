import { MissingSessionCsrfError, SharedApiClient } from "./SharedApiClient";
import type { RequestOutcome } from "./ApiResponseOutcomeInterpreter";
import type { AcceptedWorkspaceDeliveryContextBrowserProjection } from "../models/browserProjections";
import type { ProductOwnerCandidateRuntimeReadModel } from "../models/browserProjections";
import type { BrowserJsonValue } from "../models/browserCategories";

export type RequestOrigin = Readonly<Pick<
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  "actorId" | "sessionId" | "workspaceId"
>>;

type FailureKind = "denied" | "unavailable" | "rejected" | "stale" | "uncertain";
type BoundaryFailure = {
  [K in FailureKind]: RequestOrigin & Readonly<{ kind: K; state: K; status?: number }>;
}[FailureKind];
export type BoundaryOutcome<T> = (RequestOrigin & Readonly<{ kind: "confirmed"; state: "confirmed"; value: T; status: number }>) | BoundaryFailure;
export type ProductOwnerSummaryProjection = RequestOrigin & Readonly<{
  productId: string;
  owners: readonly Readonly<{
    associationId: string;
    associationRevision: number;
    accountId: string;
    name: string;
    accountRevision: number;
  }>[];
  candidates: ProductOwnerCandidateRuntimeReadModel["candidates"];
}>;
export type AdministrationChangeIntent =
  | Readonly<{ operation: "product_create"; name: string; goal: string; summary: string }>
  | Readonly<{ operation: "product_edit"; productId: string; revision: number; fields: Readonly<{ name?: string; goal?: string; summary?: string }> }>
  | Readonly<{ operation: "product_archive"; productId: string; revision: number }>
  | Readonly<{ operation: "product_owner_add"; productId: string; accountId: string; revision: number; candidateRevision: number }>
  | Readonly<{ operation: "product_owner_remove"; productId: string; accountId: string; revision: number; associationId: string; associationRevision: number }>
  | Readonly<{ operation: "project_create"; name: string; projectKey: string; productId: string; teamId: string }>
  | Readonly<{ operation: "project_edit"; projectId: string; revision: number; fields: Readonly<{ name?: string; projectKey?: string; productId?: string }> }>
  | Readonly<{ operation: "project_team_replace"; project: Readonly<{ id: string; revision: number }>; team: Readonly<{ id: string; revision: number }> }>
  | Readonly<{ operation: "team_create"; name: string }>
  | Readonly<{ operation: "team_edit"; teamId: string; revision: number; name: string }>
  | Readonly<{ operation: "team_member_add"; teamId: string; accountId: string; revision: number; candidateRevision: number }>
  | Readonly<{ operation: "team_member_remove"; teamId: string; accountId: string; revision: number }>;

export type AdministrationChangeReceipt = Readonly<{
  operation: AdministrationChangeIntent["operation"];
  intent: AdministrationChangeIntent;
  changeKind: "product" | "ownership" | "project" | "team" | "membership";
  affectedProductIds: readonly string[];
  affectedProjectIds: readonly string[];
  affectedTeamIds: readonly string[];
  affectedAccountIds: readonly string[];
  revisions: readonly Readonly<{ resourceType: string; resourceId: string; revision: number }>[];
  ownerAssociationId: string | null;
  previousProductId: string | null;
  previousTeamId: string | null;
  replacementTeamId: string | null;
  changedFields: Readonly<Record<string, string | boolean>>;
  confirmedFields: Readonly<Record<string, string | boolean>>;
  auditEventId: string;
}>;

export type AdministrationChangeConfirmation = RequestOrigin & AdministrationChangeReceipt &
  Readonly<{ kind: "confirmed"; state: "confirmed"; value: AdministrationChangeReceipt; status: number }>;
export type AccountDeactivationTransportRequest = Readonly<{ revision: number }>;
export type AccountDeactivationReceipt = Readonly<{
  accountId: string;
  active: false;
  revision: number;
}>;
export type AdministrationDeactivationConfirmation = RequestOrigin & AccountDeactivationReceipt & Readonly<{
  kind: "confirmed";
  state: "confirmed";
  value: AccountDeactivationReceipt;
  status: number;
  operation: "account_deactivate";
  intent: Readonly<{ operation: "account_deactivate"; accountId: string; revision: number }>;
  changeKind: "deactivation";
  affectedProductIds: readonly string[];
  affectedProjectIds: readonly string[];
  affectedTeamIds: readonly string[];
  affectedAccountIds: readonly string[];
  revisions: readonly Readonly<{ resourceType: "account"; resourceId: string; revision: number }>[];
}>;
export type AdministrationChangeOutcome = AdministrationChangeConfirmation | AdministrationDeactivationConfirmation | BoundaryFailure;
export type AccountDeactivationOutcome = AdministrationDeactivationConfirmation | BoundaryFailure;

const pendingDeactivations = new Set<string>();
const pendingChanges = new Set<string>();
const pendingInvitations = new Set<string>();

function failure(origin: RequestOrigin, kind: FailureKind, status?: number): BoundaryFailure {
  return { ...origin, kind, state: kind, ...(status === undefined ? {} : { status }) } as BoundaryFailure;
}

function validId(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value.trim() === value;
}

function validRevision(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function validOrigin(origin: RequestOrigin): boolean {
  return validId(origin.actorId) && validId(origin.sessionId) && validId(origin.workspaceId);
}

function record(value: unknown): Record<string, unknown> | undefined {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown> : undefined;
}

function keys(value: Record<string, unknown>, required: readonly string[], optional: readonly string[] = []): boolean {
  return required.every((key) => Object.hasOwn(value, key)) &&
    Object.keys(value).every((key) => required.includes(key) || optional.includes(key));
}

function nonblank(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function changeIntent(value: unknown): value is AdministrationChangeIntent {
  const v = record(value);
  if (!v || typeof v.operation !== "string") return false;
  const has = (...names: string[]) => keys(v, ["operation", ...names]);
  const product = () => validId(v.productId) && validRevision(v.revision);
  const project = () => validId(v.projectId) && validRevision(v.revision);
  const team = () => validId(v.teamId) && validRevision(v.revision);
  const editFields = (allowed: readonly string[]) => {
    const fields = record(v.fields);
    return fields !== undefined && Object.keys(fields).length > 0 &&
      keys(fields, [], allowed) && Object.entries(fields).every(([key, entry]) =>
        key === "goal" || key === "summary" ? typeof entry === "string" : nonblank(entry));
  };
  switch (v.operation) {
    case "product_create": return has("name", "goal", "summary") && nonblank(v.name) && typeof v.goal === "string" && typeof v.summary === "string";
    case "product_edit": return has("productId", "revision", "fields") && product() && editFields(["name", "goal", "summary"]);
    case "product_archive": return has("productId", "revision") && product();
    case "product_owner_add": return has("productId", "accountId", "revision", "candidateRevision") && product() && validId(v.accountId) && validRevision(v.candidateRevision);
    case "product_owner_remove": return has("productId", "accountId", "revision", "associationId", "associationRevision") && product() && validId(v.accountId) && validId(v.associationId) && validRevision(v.associationRevision);
    case "project_create": return has("name", "projectKey", "productId", "teamId") && nonblank(v.name) && nonblank(v.projectKey) && validId(v.productId) && validId(v.teamId);
    case "project_edit": return has("projectId", "revision", "fields") && project() && editFields(["name", "projectKey", "productId"]);
    case "project_team_replace": {
      const selectedProject = record(v.project);
      const selectedTeam = record(v.team);
      return has("project", "team") && selectedProject !== undefined && selectedTeam !== undefined &&
        keys(selectedProject, ["id", "revision"]) && keys(selectedTeam, ["id", "revision"]) &&
        validId(selectedProject.id) && validRevision(selectedProject.revision) &&
        validId(selectedTeam.id) && validRevision(selectedTeam.revision);
    }
    case "team_create": return has("name") && nonblank(v.name);
    case "team_edit": return has("teamId", "revision", "name") && team() && nonblank(v.name);
    case "team_member_add": return has("teamId", "accountId", "revision", "candidateRevision") && team() && validId(v.accountId) && validRevision(v.candidateRevision);
    case "team_member_remove": return has("teamId", "accountId", "revision") && team() && validId(v.accountId);
    default: return false;
  }
}

function changeReceipt(value: unknown, origin: RequestOrigin, intent: AdministrationChangeIntent): AdministrationChangeReceipt | undefined {
  const v = record(value);
  const fields = record(v?.changedFields);
  const confirmedFields = record(v?.confirmedFields);
  if (!v || !fields || !confirmedFields || v.workspaceId !== origin.workspaceId || v.operation !== intent.operation ||
      !validId(v.auditEventId) || Object.values(fields).some((entry) =>
        typeof entry !== "string" && typeof entry !== "boolean") || Object.values(confirmedFields).some((entry) =>
        typeof entry !== "string" && typeof entry !== "boolean")) return undefined;

  const resource = (idKey: string, revisionKey: string): boolean =>
    (v[idKey] === null || validId(v[idKey])) &&
    (v[revisionKey] === null || validRevision(v[revisionKey])) &&
    (v[idKey] !== null || v[revisionKey] === null);
  if (!resource("productId", "productRevision") || !resource("projectId", "projectRevision") ||
      !resource("teamId", "teamRevision") || !resource("accountId", "accountRevision") ||
      !resource("ownerAssociationId", "ownerAssociationRevision") ||
      !(v.previousProductId === null || validId(v.previousProductId)) ||
      !(v.previousTeamId === null || validId(v.previousTeamId)) ||
      !(v.replacementTeamId === null || validId(v.replacementTeamId))) return undefined;

  const ownership = intent.operation === "product_owner_add" || intent.operation === "product_owner_remove";
  const membership = intent.operation === "team_member_add" || intent.operation === "team_member_remove";
  const project = intent.operation.startsWith("project_");
  const team = intent.operation.startsWith("team_");
  if ((!ownership && v.ownerAssociationId !== null) ||
      (!ownership && !membership && v.accountId !== null) ||
      (!project && v.projectId !== null) ||
      (!project && !team && v.teamId !== null) ||
      (team && v.productId !== null) ||
      (v.previousProductId !== null && (intent.operation !== "project_edit" ||
        intent.fields.productId === undefined || v.previousProductId === v.productId)) ||
      (intent.operation !== "project_team_replace" && (v.previousTeamId !== null || v.replacementTeamId !== null))) return undefined;

  const sameFields = (expected: Readonly<Record<string, unknown>>) =>
    Object.entries(expected).every(([key, entry]) => fields[key] === entry);
  const sameConfirmedFields = (expected: Readonly<Record<string, unknown>>) =>
    Object.keys(confirmedFields).length === Object.keys(expected).length &&
    Object.entries(expected).every(([key, entry]) => confirmedFields[key] === entry);
  const changedOnly = (expected: Readonly<Record<string, unknown>>) =>
    Object.entries(fields).every(([key, entry]) => Object.hasOwn(expected, key) && expected[key] === entry);
  if (!["product_edit", "project_edit", "team_edit", "project_team_replace"].includes(intent.operation) &&
      Object.keys(confirmedFields).length !== 0) return undefined;
  let changeKind: AdministrationChangeReceipt["changeKind"];
  switch (intent.operation) {
    case "product_create":
      if (!validId(v.productId) || v.productRevision !== 0 ||
          !sameFields({ name: intent.name, goal: intent.goal, summary: intent.summary }) ||
          !changedOnly({ name: intent.name, goal: intent.goal, summary: intent.summary })) return undefined;
      changeKind = "product"; break;
    case "product_edit":
      if (v.productId !== intent.productId || v.productRevision !== intent.revision + 1 ||
          !sameConfirmedFields(intent.fields) || !changedOnly(intent.fields)) return undefined;
      changeKind = "product"; break;
    case "product_archive":
      if (v.productId !== intent.productId || v.productRevision !== intent.revision + 1 ||
          fields.archived !== true || !changedOnly({ archived: true })) return undefined;
      changeKind = "product"; break;
    case "product_owner_add":
    case "product_owner_remove":
      if (v.productId !== intent.productId || v.productRevision !== intent.revision + 1 ||
          v.accountId !== intent.accountId || !validRevision(v.accountRevision) ||
          !validId(v.ownerAssociationId) || !validRevision(v.ownerAssociationRevision) ||
          fields.ownerAdded !== (intent.operation === "product_owner_add") ||
          !changedOnly({ ownerAdded: intent.operation === "product_owner_add" }) ||
          (intent.operation === "product_owner_add" && v.accountRevision !== intent.candidateRevision) ||
          (intent.operation === "product_owner_remove" && (v.ownerAssociationId !== intent.associationId ||
            v.ownerAssociationRevision !== intent.associationRevision))) return undefined;
      changeKind = "ownership"; break;
    case "project_create":
      if (!validId(v.projectId) || v.projectRevision !== 0 || v.productId !== intent.productId ||
          v.teamId !== intent.teamId || !sameFields({ name: intent.name, projectKey: intent.projectKey, productId: intent.productId, teamId: intent.teamId }) ||
          !changedOnly({ name: intent.name, projectKey: intent.projectKey, productId: intent.productId, teamId: intent.teamId })) return undefined;
      changeKind = "project"; break;
    case "project_edit":
      if (v.projectId !== intent.projectId || v.projectRevision !== intent.revision + 1 ||
          !validId(v.productId) || !validId(v.teamId) || !sameConfirmedFields(intent.fields) || !changedOnly(intent.fields) ||
          (Object.hasOwn(fields, "productId") !== (v.previousProductId !== null))) return undefined;
      changeKind = "project"; break;
    case "project_team_replace":
      if (v.projectId !== intent.project.id || v.projectRevision !== intent.project.revision + 1 ||
          !validId(v.productId) || v.teamId !== intent.team.id || v.replacementTeamId !== intent.team.id ||
          v.teamRevision !== intent.team.revision || !validId(v.previousTeamId) ||
          !sameConfirmedFields({ teamId: intent.team.id }) || !changedOnly({ teamId: intent.team.id })) return undefined;
      changeKind = "project"; break;
    case "team_create":
      if (!validId(v.teamId) || v.teamRevision !== 0 || fields.name !== intent.name || !changedOnly({ name: intent.name })) return undefined;
      changeKind = "team"; break;
    case "team_edit":
      if (v.teamId !== intent.teamId || v.teamRevision !== intent.revision + 1 ||
          !sameConfirmedFields({ name: intent.name }) || !changedOnly({ name: intent.name })) return undefined;
      changeKind = "team"; break;
    case "team_member_add":
    case "team_member_remove":
      if (v.teamId !== intent.teamId || v.teamRevision !== intent.revision + 1 ||
          v.accountId !== intent.accountId || !validRevision(v.accountRevision) ||
          (intent.operation === "team_member_add" && v.accountRevision !== intent.candidateRevision) ||
          fields.memberAdded !== (intent.operation === "team_member_add") ||
          !changedOnly({ memberAdded: intent.operation === "team_member_add" })) return undefined;
      changeKind = "membership"; break;
  }

  const ids = (...values: unknown[]): string[] => [...new Set(values.filter(validId))];
  const revisions: { resourceType: string; resourceId: string; revision: number }[] = [];
  for (const [type, id, revision] of [
    ["product", v.productId, v.productRevision], ["project", v.projectId, v.projectRevision],
    ["team", v.teamId, v.teamRevision], ["account", v.accountId, v.accountRevision],
    ["product_owner", v.ownerAssociationId, v.ownerAssociationRevision],
  ] as const) {
    if (validId(id) && validRevision(revision)) revisions.push({ resourceType: type, resourceId: id, revision });
  }
  return {
    operation: intent.operation, intent, changeKind,
    affectedProductIds: ids(v.productId, v.previousProductId), affectedProjectIds: ids(v.projectId),
    affectedTeamIds: ids(v.teamId, v.previousTeamId, v.replacementTeamId),
    affectedAccountIds: ids(v.accountId), revisions,
    ownerAssociationId: v.ownerAssociationId as string | null,
    previousProductId: v.previousProductId as string | null,
    previousTeamId: v.previousTeamId as string | null,
    replacementTeamId: v.replacementTeamId as string | null,
    changedFields: fields as Record<string, string | boolean>,
    confirmedFields: confirmedFields as Record<string, string | boolean>, auditEventId: v.auditEventId,
  };
}

function ownersProjection(value: unknown, origin: RequestOrigin, productId: string): ProductOwnerSummaryProjection | undefined {
  const v = record(value);
  if (!v || v.actorId !== origin.actorId || v.workspaceId !== origin.workspaceId ||
      v.productId !== productId || !Array.isArray(v.owners) || !Array.isArray(v.candidates)) return undefined;
  const owners: ProductOwnerSummaryProjection["owners"][number][] = [];
  const candidates: ProductOwnerCandidateRuntimeReadModel["candidates"][number][] = [];
  const ownerIds = new Set<string>();
  const associationIds = new Set<string>();
  for (const entry of v.owners) {
    const owner = record(entry);
    if (!owner || !validId(owner.associationId) || !validRevision(owner.associationRevision) ||
        !validId(owner.accountId) || typeof owner.name !== "string" || !validRevision(owner.accountRevision) ||
        ownerIds.has(owner.accountId) || associationIds.has(owner.associationId)) return undefined;
    ownerIds.add(owner.accountId);
    associationIds.add(owner.associationId);
    owners.push({ associationId: owner.associationId, associationRevision: owner.associationRevision,
      accountId: owner.accountId, name: owner.name, accountRevision: owner.accountRevision });
  }
  const candidateIds = new Set<string>();
  for (const entry of v.candidates) {
    const candidate = record(entry);
    if (!candidate || !validId(candidate.accountId) || typeof candidate.name !== "string" ||
        !validRevision(candidate.revision) || candidateIds.has(candidate.accountId)) return undefined;
    candidateIds.add(candidate.accountId);
    candidates.push({ accountId: candidate.accountId, name: candidate.name, revision: candidate.revision });
  }
  return { ...origin, productId, owners, candidates };
}

function responseFailure(origin: RequestOrigin, status: number, mutation: boolean): BoundaryOutcome<never> {
  if (status === 401 || status === 403) return failure(origin, "denied", status);
  if (status === 409) return failure(origin, "stale", status);
  if (status === 503) return failure(origin, "unavailable", status);
  if (status >= 500) return failure(origin, mutation ? "uncertain" : "unavailable", status);
  return failure(origin, "rejected", status);
}

async function decode<T>(
  origin: RequestOrigin,
  outcome: RequestOutcome,
  mutation: boolean,
  project: (body: unknown) => T | undefined,
): Promise<BoundaryOutcome<T>> {
  if (outcome.kind === "transport-error") {
    return failure(origin, mutation ? "uncertain" : "unavailable");
  }
  if (!outcome.response.ok) return responseFailure(origin, outcome.status, mutation);
  try {
    const value = project(await outcome.response.clone().json());
    return value === undefined
      ? failure(origin, mutation ? "uncertain" : "unavailable", outcome.status)
      : { ...origin, kind: "confirmed", state: "confirmed", value, status: outcome.status };
  } catch {
    return failure(origin, mutation ? "uncertain" : "unavailable", outcome.status);
  }
}

export class AccountAdministrationInterface {
  constructor(private readonly client = new SharedApiClient()) {}

  async invite(origin: RequestOrigin, email: string): Promise<BoundaryOutcome<{ outcome: "confirmed" }>> {
    const scope = { ...origin };
    if (!validOrigin(scope) || !/^[^\s@]+@[^\s@]+$/.test(email)) return failure(scope, "rejected");
    if (!this.client.isCurrentConfirmedContext(scope)) return failure(scope, "unavailable");
    const key = JSON.stringify([scope.actorId, scope.sessionId, scope.workspaceId]);
    if (pendingInvitations.has(key)) return failure(scope, "rejected");
    pendingInvitations.add(key);
    try {
      const path = `/api/workspaces/${encodeURIComponent(scope.workspaceId)}/administration/invitations`;
      const response = await this.client.request(new Request(new URL(path, window.location.origin), {
        method: "POST",
        headers: { Accept: "application/json", "Content-Type": "application/json" },
        body: JSON.stringify({ email }),
      }));
      return await decode(scope, response, true, (value) => {
        const body = record(value);
        return body !== undefined && keys(body, ["outcome"]) && body.outcome === "confirmed"
          ? { outcome: "confirmed" as const } : undefined;
      });
    } catch (error) {
      return failure(scope, error instanceof MissingSessionCsrfError ? "unavailable" : "uncertain");
    } finally {
      pendingInvitations.delete(key);
    }
  }

  async readOwners(
    origin: RequestOrigin,
    productId: string,
  ): Promise<BoundaryOutcome<ProductOwnerSummaryProjection>> {
    const scope = { ...origin };
    if (!validOrigin(scope) || !validId(productId)) return failure(scope, "rejected");
    if (!this.client.isCurrentConfirmedContext(scope)) return failure(scope, "unavailable");
    try {
      const path = `/api/workspaces/${encodeURIComponent(scope.workspaceId)}` +
        `/administration/products/${encodeURIComponent(productId)}/owners`;
      const request = new Request(new URL(path, window.location.origin), {
        method: "GET", headers: { Accept: "application/json" },
      });
      const result = this.client.request(request, {
        kind: "automatic",
        contextId: JSON.stringify([scope.actorId, scope.sessionId, scope.workspaceId]),
        requestIdentity: JSON.stringify(["product-owners", productId]),
      });
      if (result === null) return failure(scope, "rejected");
      return await decode(scope, await result, false, (value) => ownersProjection(value, scope, productId));
    } catch {
      return failure(scope, "unavailable");
    }
  }

  async change(
    origin: RequestOrigin,
    input: AdministrationChangeIntent | Readonly<Record<string, BrowserJsonValue>>,
  ): Promise<AdministrationChangeOutcome> {
    const scope = { ...origin };
    if (!validOrigin(scope) || !changeIntent(input)) return failure(scope, "rejected");
    let body: string;
    let intent: AdministrationChangeIntent;
    try {
      const snapshot: unknown = JSON.parse(JSON.stringify(input));
      if (!changeIntent(snapshot)) return failure(scope, "rejected");
      intent = snapshot;
      body = JSON.stringify(intent.operation === "project_team_replace"
        ? { operation: intent.operation, projectId: intent.project.id, revision: intent.project.revision,
            teamId: intent.team.id, teamRevision: intent.team.revision }
        : intent);
    } catch {
      return failure(scope, "rejected");
    }
    if (!this.client.isCurrentConfirmedContext(scope)) return failure(scope, "unavailable");
    const target = intent.operation === "project_team_replace" ? ["project", intent.project.id]
      : "projectId" in intent ? ["project", intent.projectId]
      : "productId" in intent && intent.operation !== "project_create" ? ["product", intent.productId]
      : "teamId" in intent && intent.operation !== "project_create" ? ["team", intent.teamId]
      : null;
    const key = target === null ? null : JSON.stringify([scope.actorId, scope.sessionId, scope.workspaceId, ...target]);
    if (key !== null && pendingChanges.has(key)) return failure(scope, "rejected");
    if (key !== null) pendingChanges.add(key);
    try {
      const path = `/api/workspaces/${encodeURIComponent(scope.workspaceId)}/administration/changes`;
      const result = await this.client.request(new Request(new URL(path, window.location.origin), {
        method: "POST", headers: { Accept: "application/json", "Content-Type": "application/json" }, body,
      }));
      const outcome = await decode(scope, result, true, (value) => changeReceipt(value, scope, intent));
      return outcome.kind === "confirmed" ? { ...outcome, ...outcome.value } : outcome;
    } catch (error) {
      return failure(scope, error instanceof MissingSessionCsrfError ? "unavailable" : "uncertain");
    } finally {
      if (key !== null) pendingChanges.delete(key);
    }
  }

  async deactivate(
    origin: RequestOrigin,
    accountId: string,
    revision: number,
  ): Promise<AccountDeactivationOutcome> {
    const scope = { ...origin };
    if (!validOrigin(scope) || !validId(accountId) || !validRevision(revision)) {
      return failure(scope, "rejected");
    }
    if (!this.client.isCurrentConfirmedContext(scope)) return failure(scope, "unavailable");
    const key = JSON.stringify([scope.actorId, scope.sessionId, scope.workspaceId, accountId]);
    if (pendingDeactivations.has(key)) return failure(scope, "rejected");
    pendingDeactivations.add(key);
    try {
      const path = `/api/workspaces/${encodeURIComponent(scope.workspaceId)}` +
        `/administration/accounts/${encodeURIComponent(accountId)}/deactivation`;
      const body: AccountDeactivationTransportRequest = { revision };
      const result = await this.client.request(new Request(new URL(path, window.location.origin), {
        method: "POST",
        headers: { Accept: "application/json", "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }));
      const outcome = await decode(scope, result, true, (value): AccountDeactivationReceipt | undefined => {
        if (typeof value !== "object" || value === null || Array.isArray(value)) return undefined;
        const receipt = value as Record<string, unknown>;
        return receipt.accountId === accountId && receipt.active === false &&
          validRevision(receipt.revision) && receipt.revision === revision + 1
          ? { accountId, active: false, revision: receipt.revision }
          : undefined;
      });
      if (outcome.kind !== "confirmed") return outcome;
      return {
        ...outcome, ...outcome.value, operation: "account_deactivate",
        intent: { operation: "account_deactivate", accountId, revision }, changeKind: "deactivation",
        affectedProductIds: [], affectedProjectIds: [], affectedTeamIds: [], affectedAccountIds: [accountId],
        revisions: [{ resourceType: "account", resourceId: accountId, revision: outcome.value.revision }],
      };
    } catch (error) {
      return failure(scope, error instanceof MissingSessionCsrfError ? "unavailable" : "uncertain");
    } finally {
      pendingDeactivations.delete(key);
    }
  }
}

// 
