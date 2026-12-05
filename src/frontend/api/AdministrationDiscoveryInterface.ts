import { SharedApiClient } from "./SharedApiClient";
import { RemoteCallCoordinationGuard } from "./RemoteCallCoordinationGuard";
import type { ScopedControlAccessBrowserProjection } from "../models/browserProjections";
import type {
  AuditCsvArtifactTransportResponse,
  AuditFilterTransportQuery,
  AuditEventTransportProjection,
  AuditListTransportPage,
  AdministrationChoicesScope,
  AdministrationChoicesTransportResponse,
} from "./reportingSchemas";

export type RequestOrigin = Readonly<{
  actorId: string;
  workspaceId: string;
}>;

export type AdministrationChoiceScope = AdministrationChoicesScope & Readonly<{ projectId?: string }>;
export type AdministrationChoicesProjection = Omit<AdministrationChoicesTransportResponse, "scope"> &
  Readonly<{ scope: AdministrationChoiceScope }>;

export type AuditEventProjection = AuditEventTransportProjection;
export type AuditPageProjection = AuditListTransportPage;

export type AuditCsvDownload = Readonly<{
  origin: RequestOrigin;
  filters: Readonly<AuditFilterTransportQuery>;
  response: Response;
  blob: Blob;
  contentType: AuditCsvArtifactTransportResponse["contentType"];
  filename: AuditCsvArtifactTransportResponse["filename"];
}>;

export type BoundaryOutcome<T> =
  | Readonly<{ kind: "confirmed"; value: T; status: number }>
  | Readonly<{ kind: "denied"; status: number }>
  | Readonly<{ kind: "unavailable"; status: number }>
  | Readonly<{ kind: "stale"; status?: number }>
  | Readonly<{
      kind: "rejected";
      reason: "already-pending" | "invalid-artifact" | "invalid-scope" | "invalid-response";
      status?: number;
    }>
  | Readonly<{ kind: "http-failure"; status: number }>
  | Readonly<{ kind: "transport-failure"; error: unknown; status?: number }>
  | Readonly<{ kind: "uncertain" }>;

type BoundaryFailure = Exclude<BoundaryOutcome<never>, { kind: "confirmed" }>;
type ReceivedResponse = Readonly<{ kind: "response"; response: Response }>;

const defaultGuard = new RemoteCallCoordinationGuard();

function contextKey(origin: RequestOrigin): string {
  return JSON.stringify([origin.actorId, origin.workspaceId]);
}

function filterKey(filters: Readonly<AuditFilterTransportQuery>): string {
  return JSON.stringify([filters.actorId, filters.action, filters.resource]);
}

function workspaceUrl(workspaceId: string, suffix: string): URL {
  return new URL(
    `/api/workspaces/${encodeURIComponent(workspaceId)}${suffix}`,
    window.location.origin,
  );
}

function addAuditFilters(
  url: URL,
  filters: Readonly<AuditFilterTransportQuery>,
): void {
  if (filters.actorId !== undefined) {
    url.searchParams.set("actorId", filters.actorId);
  }
  if (filters.action !== undefined) {
    url.searchParams.set("action", filters.action);
  }
  if (filters.resource !== undefined) {
    url.searchParams.set("resource", filters.resource);
  }
}

type FieldCheck = (value: unknown) => boolean;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function fields(
  value: unknown,
  required: Readonly<Record<string, FieldCheck>>,
  optional: Readonly<Record<string, FieldCheck>> = {},
): boolean {
  if (!isRecord(value)) return false;
  for (const [key, check] of Object.entries(required)) {
    if (!Object.hasOwn(value, key) || !check(value[key])) return false;
  }
  for (const [key, entry] of Object.entries(value)) {
    const check = Object.hasOwn(required, key)
      ? required[key]
      : Object.hasOwn(optional, key) ? optional[key] : undefined;
    if (check === undefined || !check(entry)) return false;
  }
  return true;
}

const stringField: FieldCheck = (value) => typeof value === "string";
const numberField: FieldCheck = (value) =>
  typeof value === "number" && Number.isFinite(value);
const nullableString: FieldCheck = (value) => value === null || stringField(value);
const jsonObject: FieldCheck = (value) => isRecord(value) && jsonValue(value);

function jsonValue(value: unknown): boolean {
  if (value === null || typeof value === "string" || typeof value === "boolean") return true;
  if (typeof value === "number") return Number.isFinite(value);
  if (Array.isArray(value)) return value.every(jsonValue);
  return isRecord(value) && Object.values(value).every(jsonValue);
}

function listOf(check: FieldCheck): FieldCheck {
  return (value) => Array.isArray(value) && value.every(check);
}

const originFields = { actorId: stringField, workspaceId: stringField };
const choiceQueryFields = {
  resourceType: (value: unknown) =>
    value === "account" || value === "product" || value === "project" || value === "team",
  resourceId: stringField,
  productId: stringField,
};
const auditFilterFields = { actorId: stringField, action: stringField, resource: stringField };
const namedChoiceFields = { id: stringField, name: stringField, revision: numberField };
const accountChoice: FieldCheck = (value) => fields(value, {
  accountId: stringField, name: stringField, revision: numberField,
});
const nullableNumber: FieldCheck = (value) => value === null || numberField(value);
const control: FieldCheck = (value) => fields(value, {
  ...originFields,
  resourceId: stringField,
  action: stringField,
  field: nullableString,
  relationship: nullableString,
  decision: (entry) => entry === "allowed" || entry === "denied" || entry === "unavailable",
  resourceRevision: nullableNumber,
  workflowRevision: nullableNumber,
  permittedWorkflowDestinations: listOf((entry) =>
    entry === "backlog" || entry === "in_progress" || entry === "review" || entry === "done"),
});
const administrativeAccount: FieldCheck = (value) => fields(value, {
  accountId: stringField, name: stringField, revision: numberField,
}, { deactivationDecision: control });
const auditEvent: FieldCheck = (value) => fields(value, { id: stringField }, {
  actorId: stringField, action: stringField, resource: stringField,
  scope: jsonObject, recordedAtUtc: stringField, result: stringField,
  changedValues: jsonObject, reason: nullableString,
});

function isAuditPage(value: unknown): value is AuditPageProjection {
  return fields(value, {
    origin: (entry) => fields(entry, originFields),
    filters: (entry) => fields(entry, {}, auditFilterFields),
    events: listOf(auditEvent),
    continuation: nullableString,
  }, { requestedContinuation: stringField });
}

function isChoices(value: unknown): value is AdministrationChoicesTransportResponse {
  return fields(value, {
    scope: (entry) => fields(entry, originFields, choiceQueryFields),
  }, {
    invitationDecision: control,
    accounts: listOf(administrativeAccount),
    products: listOf((entry) => fields(entry, namedChoiceFields, {
      goal: stringField, summary: stringField, archived: (value) => typeof value === "boolean",
    })),
    projects: listOf((entry) => fields(entry, {
      ...namedChoiceFields, productId: stringField, teamId: stringField,
      projectKey: stringField,
    })),
    teams: listOf((entry) => fields(entry, namedChoiceFields)),
    team: (entry) => entry === null || fields(entry, { id: stringField, name: stringField }),
    workspaceMemberships: listOf((entry) => fields(entry, { accountId: stringField })),
    teamMemberships: listOf((entry) => fields(entry, {
      teamId: stringField, accountId: stringField,
    })),
    ownerships: listOf((entry) => fields(entry, {
      id: stringField, productId: stringField, accountId: stringField, revision: numberField,
    })),
    productOwnerCandidates: (entry) => fields(entry, {
      ...originFields, productId: stringField, candidates: listOf(accountChoice),
    }),
    controls: listOf(control),
    projectControls: (entry) => fields(entry, {
      edit: listOf(control), replaceTeam: listOf(control),
    }, { create: control, createFields: listOf(control), createTeam: control }),
    teamControls: (entry) => fields(entry, {
      edit: listOf(control), addMember: listOf(control), removeMember: listOf(control),
    }, { create: control, createName: control }),
  });
}

function controlsMatchScope(
  value: AdministrationChoicesTransportResponse,
  origin: RequestOrigin,
): boolean {
  const matches = (
    decision: ScopedControlAccessBrowserProjection,
    action: string,
    records?: readonly Readonly<{ id: string; revision: number }>[],
    create = false,
  ): boolean => {
    if (decision.actorId !== origin.actorId || decision.workspaceId !== origin.workspaceId ||
        decision.action !== action) return false;
    if (create) return decision.resourceId === origin.workspaceId;
    const record = records?.find((entry) => entry.id === decision.resourceId);
    return decision.decision !== "allowed" || record === undefined || decision.resourceRevision === record.revision;
  };
  const productActions = new Set(["product_create", "product_edit", "product_archive", "product_owner_add", "product_owner_remove"]);
  if (value.invitationDecision !== undefined &&
      (!matches(value.invitationDecision, "account_invite", undefined, true) ||
       value.invitationDecision.field !== null || value.invitationDecision.relationship !== null ||
       value.invitationDecision.resourceRevision !== null)) return false;
  if (value.controls?.some((entry) =>
    !productActions.has(entry.action) || !matches(entry, entry.action, value.products, entry.action === "product_create"))) return false;
  const projects = value.projectControls;
  if (projects !== undefined && (
    (projects.create !== undefined && !matches(projects.create, "project_create", undefined, true)) ||
    (projects.createTeam !== undefined && !matches(projects.createTeam, "project_create", undefined, true)) ||
    projects.createFields?.some((entry) => !matches(entry, "project_create", undefined, true)) === true ||
    projects.edit.some((entry) => !matches(entry, "project_edit", value.projects)) ||
    projects.replaceTeam.some((entry) => !matches(entry, "project_team_replace", value.projects))
  )) return false;
  const teams = value.teamControls;
  return teams === undefined || !(
    (teams.create !== undefined && !matches(teams.create, "team_create", undefined, true)) ||
    (teams.createName !== undefined && !matches(teams.createName, "team_create", undefined, true)) ||
    teams.edit.some((entry) => !matches(entry, "team_edit", value.teams)) ||
    teams.addMember.some((entry) => !matches(entry, "team_member_add", value.teams)) ||
    teams.removeMember.some((entry) => !matches(entry, "team_member_remove", value.teams))
  );
}

function isExpectedCsvContentType(value: string | null): boolean {
  return (
    value !== null &&
    /^\s*text\/csv\s*;\s*charset\s*=\s*(?:utf-8|"utf-8")\s*$/i.test(value)
  );
}

function hasExpectedAttachmentFilename(value: string | null): boolean {
  if (value === null || !/^\s*attachment\s*;/i.test(value)) {
    return false;
  }

  const filename = /(?:^|;)\s*filename\s*=\s*(?:"([^"]*)"|([^;\s]*))\s*(?=;|$)/i.exec(
    value,
  );
  if (filename !== null && (filename[1] ?? filename[2]) !== "audit-events.csv") {
    return false;
  }
  const extended = /(?:^|;)\s*filename\*\s*=\s*(?:"([^"]*)"|([^;\s]*))\s*(?=;|$)/i.exec(
    value,
  );
  if (extended !== null) {
    const encoded = extended[1] ?? extended[2];
    if (encoded === undefined) {
      return false;
    }
    const parts = /^utf-8'[^']*'(.*)$/i.exec(encoded);
    if (parts === null || parts[1] === undefined) {
      return false;
    }
    try {
      return decodeURIComponent(parts[1]) === "audit-events.csv";
    } catch {
      return false;
    }
  }

  return filename !== null;
}

export class AdministrationDiscoveryInterface {
  constructor(
    private readonly client = new SharedApiClient(),
    private readonly guard = defaultGuard,
  ) {}

  async projectTeam(scope: RequestOrigin & Readonly<{ projectId: string }>): Promise<BoundaryOutcome<Readonly<{ id: string; name: string }> | null>> {
    const origin = { ...scope };
    if (!origin.projectId || origin.projectId.trim() !== origin.projectId) return { kind: "rejected", reason: "invalid-scope" };
    const release = this.guard.tryBeginAutomatic(contextKey(origin), JSON.stringify(["planning-project-team", origin.projectId]));
    if (release === null) return { kind: "rejected", reason: "already-pending" };
    try {
      const url = workspaceUrl(origin.workspaceId, "/planning/project-team");
      url.searchParams.set("resourceType", "project");
      url.searchParams.set("resourceId", origin.projectId);
      const result = await this.get(url);
      if (result.kind !== "response") return result;
      let value: unknown;
      try { value = await result.response.json(); }
      catch { return { kind: "rejected", reason: "invalid-response", status: result.response.status }; }
      if (!isRecord(value) || value.actorId !== origin.actorId || value.workspaceId !== origin.workspaceId ||
          value.projectId !== origin.projectId) return { kind: "stale", status: result.response.status };
      if (value.team === null) return { kind: "confirmed", value: null, status: result.response.status };
      if (!isRecord(value.team) || typeof value.team.id !== "string" || !value.team.id ||
          value.team.id.trim() !== value.team.id || !Number.isSafeInteger(value.team.revision) ||
          (value.team.revision as number) < 0 ||
          (value.team.name !== undefined && typeof value.team.name !== "string")) {
        return { kind: "rejected", reason: "invalid-response", status: result.response.status };
      }
      return { kind: "confirmed", value: { id: value.team.id, name: (value.team.name as string | undefined) ?? value.team.id }, status: result.response.status };
    } finally { release(); }
  }

  async choices(
    scope: AdministrationChoiceScope,
  ): Promise<BoundaryOutcome<AdministrationChoicesProjection>> {
    const origin = { ...scope };
    if (origin.projectId !== undefined && (
      (origin.resourceType !== undefined && origin.resourceType !== "project") ||
      (origin.resourceId !== undefined && origin.resourceId !== origin.projectId)
    )) return { kind: "rejected", reason: "invalid-scope" };
    if (origin.resourceType === "product" && origin.resourceId !== undefined &&
        origin.productId !== undefined && origin.resourceId !== origin.productId) {
      return { kind: "rejected", reason: "invalid-scope" };
    }
    const wireScope: AdministrationChoicesScope = {
      actorId: origin.actorId,
      workspaceId: origin.workspaceId,
      ...(origin.resourceType !== undefined || origin.projectId !== undefined
        ? { resourceType: origin.resourceType ?? "project" } : {}),
      ...(origin.resourceId !== undefined || origin.projectId !== undefined
        ? { resourceId: origin.resourceId ?? origin.projectId } : {}),
      ...(origin.productId !== undefined ? { productId: origin.productId } : {}),
    };
    const release = this.guard.tryBeginAutomatic(
      contextKey(origin),
      JSON.stringify([
        "administration-choices",
        wireScope.resourceType,
        wireScope.resourceId,
        wireScope.productId,
      ]),
    );
    if (release === null) {
      return { kind: "rejected", reason: "already-pending" };
    }

    try {
      const url = workspaceUrl(origin.workspaceId, "/administration/choices");
      if (wireScope.resourceType !== undefined) {
        url.searchParams.set("resourceType", wireScope.resourceType);
      }
      if (wireScope.resourceId !== undefined) {
        url.searchParams.set("resourceId", wireScope.resourceId);
      }
      if (origin.productId !== undefined) {
        url.searchParams.set("productId", origin.productId);
      }
      const result = await this.get(url);
      if (result.kind !== "response") {
        return result;
      }

      let value: unknown;
      try {
        value = await result.response.json();
      } catch (error) {
        return error instanceof SyntaxError
          ? { kind: "rejected", reason: "invalid-response", status: result.response.status }
          : { kind: "transport-failure", error, status: result.response.status };
      }
      if (!isChoices(value)) return { kind: "rejected", reason: "invalid-response", status: result.response.status };
      const returned = value.scope;
      if (
        returned.actorId !== origin.actorId ||
        returned.workspaceId !== origin.workspaceId ||
        returned.resourceType !== wireScope.resourceType ||
        returned.resourceId !== wireScope.resourceId ||
        returned.productId !== origin.productId ||
        (value.productOwnerCandidates !== undefined && (
          value.productOwnerCandidates.actorId !== origin.actorId ||
          value.productOwnerCandidates.workspaceId !== origin.workspaceId ||
          value.productOwnerCandidates.productId !==
            (origin.productId ?? (wireScope.resourceType === "product" ? wireScope.resourceId : undefined))
        ))
      ) {
        return { kind: "stale", status: result.response.status };
      }
      if (value.accounts?.some((account) => {
        const decision = account.deactivationDecision;
        return decision !== undefined && (
          decision.actorId !== origin.actorId ||
          decision.workspaceId !== origin.workspaceId ||
          decision.resourceId !== account.accountId ||
          decision.action !== "account_deactivate" ||
          decision.field !== null || decision.relationship !== null ||
          (decision.resourceRevision !== account.revision &&
            (decision.decision === "allowed" || decision.resourceRevision !== null))
        );
      })) {
        return { kind: "stale", status: result.response.status };
      }
      if (!controlsMatchScope(value, origin)) return { kind: "stale", status: result.response.status };
      return { kind: "confirmed", value: { ...value, scope: origin }, status: result.response.status };
    } finally {
      release();
    }
  }

  auditEvents(
    origin: RequestOrigin,
    filters: AuditFilterTransportQuery,
    continuation?: string,
  ): Promise<BoundaryOutcome<AuditPageProjection>> {
    return this.readAudit(origin, filters, continuation);
  }

  async readAudit(
    origin: RequestOrigin,
    filters: AuditFilterTransportQuery,
    continuation?: string,
  ): Promise<BoundaryOutcome<AuditPageProjection>> {
    const requestOrigin = { ...origin };
    const requestFilters = { ...filters };
    const release = this.guard.tryBeginAutomatic(
      contextKey(requestOrigin),
      JSON.stringify(["audit-list", filterKey(requestFilters), continuation]),
    );
    if (release === null) {
      return { kind: "rejected", reason: "already-pending" };
    }

    try {
      const url = workspaceUrl(
        requestOrigin.workspaceId,
        "/administration/audit-events",
      );
      addAuditFilters(url, requestFilters);
      if (continuation !== undefined) {
        url.searchParams.set("continuation", continuation);
      }
      const result = await this.get(url);
      if (result.kind !== "response") {
        return result;
      }

      let value: unknown;
      try {
        value = await result.response.json();
      } catch (error) {
        return error instanceof SyntaxError
          ? { kind: "rejected", reason: "invalid-response", status: result.response.status }
          : { kind: "transport-failure", error, status: result.response.status };
      }
      if (!isAuditPage(value)) return { kind: "rejected", reason: "invalid-response", status: result.response.status };
      if (
        value.origin.actorId !== requestOrigin.actorId ||
        value.origin.workspaceId !== requestOrigin.workspaceId ||
        filterKey(value.filters) !== filterKey(requestFilters) ||
        value.requestedContinuation !== continuation
      ) {
        return { kind: "stale", status: result.response.status };
      }
      return { kind: "confirmed", value, status: result.response.status };
    } finally {
      release();
    }
  }

  // 
  async exportAudit(
    origin: RequestOrigin,
    filters: AuditFilterTransportQuery,
  ): Promise<BoundaryOutcome<AuditCsvDownload>> {
    const requestOrigin = { ...origin };
    const requestFilters = { ...filters };
    const release = this.guard.tryBeginAutomatic(
      contextKey(requestOrigin),
      JSON.stringify(["audit-export", filterKey(requestFilters)]),
    );
    if (release === null) {
      return { kind: "rejected", reason: "already-pending" };
    }

    try {
      const url = workspaceUrl(
        requestOrigin.workspaceId,
        "/administration/audit-events/export",
      );
      addAuditFilters(url, requestFilters);

      const result = await this.get(url);
      if (result.kind !== "response") {
        return result;
      }

      const response = result.response;
      if (
        !isExpectedCsvContentType(response.headers.get("Content-Type")) ||
        !hasExpectedAttachmentFilename(response.headers.get("Content-Disposition"))
      ) {
        return {
          kind: "rejected",
          reason: "invalid-artifact",
          status: response.status,
        };
      }

      let blob: Blob;
      let unconsumedResponse: Response;
      try {
        unconsumedResponse = response.clone();
        blob = await response.blob();
      } catch (error) {
        return { kind: "transport-failure", error, status: response.status };
      }

      return {
        kind: "confirmed",
        status: response.status,
        value: {
          origin: requestOrigin,
          filters: requestFilters,
          response: unconsumedResponse,
          blob,
          contentType: "text/csv; charset=utf-8",
          filename: "audit-events.csv",
        },
      };
    } finally {
      release();
    }
  }

  private async get(url: URL): Promise<ReceivedResponse | BoundaryFailure> {
    const outcome = await this.client.request(new Request(url, { method: "GET" }));
    if (outcome.kind === "transport-error") {
      return { kind: "transport-failure", error: outcome.error };
    }

    const response = outcome.response;
    if (response.ok) {
      return { kind: "response", response };
    }
    if (response.status === 403) {
      return { kind: "denied", status: response.status };
    }
    if (response.status === 503) {
      return { kind: "unavailable", status: response.status };
    }
    return { kind: "http-failure", status: response.status };
  }
}

// 
