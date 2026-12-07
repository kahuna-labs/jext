import type {
  AcceptedDeliveryReportSelectionBrowserValue,
} from "../models/browserProjections";
import type { BrowserJsonValue } from "../models/browserCategories";
import { isSupportedHistoricalReportFilters } from "./reportingSchemas";
import type { ContributorSelection, DeliveryReportSelectionTransportRequest, DeliveryReportTransportResponse, ReportExportDecision } from "./reportingSchemas";
import { ApiResponseOutcomeInterpreter, type ClientResult } from "./ApiResponseOutcomeInterpreter";
import { SharedApiClient, type DispatchOrigin } from "./SharedApiClient";

export type ReportRequestContext = Readonly<{
  sessionId: string;
  selection: AcceptedDeliveryReportSelectionBrowserValue;
}>;

export type ReportExportContext = Readonly<{
  sessionId: string;
  selection: AcceptedDeliveryReportSelectionBrowserValue;
  exportDecision: ReportExportDecision;
  // Independently obtained current revisions for this complete selection.
  // Missing evidence leaves export unavailable; the decision is not its own
  // evidence of currency.
  currentRevisionBasis?: Readonly<{
    selection: AcceptedDeliveryReportSelectionBrowserValue;
    revisions: Readonly<Record<string, number>>;
  }> | null;
}>;

export type ReportContributorSelection = ContributorSelection;
export type ReportDispatchOrigin = Extract<DispatchOrigin, { kind: "automatic" | "explicit" }>;
export type SuppressedReportRead = Readonly<{ kind: "suppressed" }>;

type RequestOutcome = ReturnType<ApiResponseOutcomeInterpreter["interpret"]>;

function validateDate(value: string): void {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) {
    throw new TypeError("Report dates must be UTC calendar dates");
  }

  const date = new Date(`${value}T00:00:00.000Z`);
  if (
    Number.isNaN(date.getTime()) ||
    date.toISOString().slice(0, 10) !== value
  ) {
    throw new TypeError("Report dates must be real UTC calendar dates");
  }
}

function validateJsonValue(value: BrowserJsonValue): void {
  if (typeof value === "number" && !Number.isFinite(value)) {
    throw new TypeError("Report filters must contain finite JSON numbers");
  }

  if (typeof value === "object" && value !== null) {
    for (const child of Object.values(value)) {
      validateJsonValue(child);
    }
  }
}

export function validateReportSelection(
  selection: AcceptedDeliveryReportSelectionBrowserValue,
): void {
  if (selection.dateRange !== null) {
    const { startUtcDate, endUtcDate } = selection.dateRange;
    validateDate(startUtcDate);
    validateDate(endUtcDate);
    if (startUtcDate > endUtcDate) {
      throw new TypeError("Report start date must not follow its end date");
    }
  }

  validateJsonValue(selection.fieldFilters);

  if (selection.cutoff?.kind === "utcTime" && !utcTimestamp(selection.cutoff.utcTime)) {
    throw new TypeError("Report cutoff must be a real UTC timestamp");
  }

  if (
    selection.cutoff !== null &&
    !isSupportedHistoricalReportFilters(selection.fieldFilters)
  ) {
    throw new Error("Historical reports do not support these field filters");
  }
}

function selectionBody(
  selection: AcceptedDeliveryReportSelectionBrowserValue,
): DeliveryReportSelectionTransportRequest {
  return {
    projectId: selection.projectId,
    teamId: selection.teamId,
    fieldFilters: selection.fieldFilters,
    dateRange: selection.dateRange,
    sprintIds: selection.sprintIds,
    comparisonSprintIds: selection.comparisonSprintIds,
    cutoff: selection.cutoff,
  };
}

function reportRequest(
  selection: AcceptedDeliveryReportSelectionBrowserValue,
  operation: "query" | "export",
  contributor?: ReportContributorSelection,
): Request {
  const workspaceId = encodeURIComponent(selection.workspaceId);
  const url = new URL(
    `/api/workspaces/${workspaceId}/reports/delivery/${operation}`,
    window.location.origin,
  );

  return new Request(url, {
    method: "POST",
    headers: {
      Accept: "application/json",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      ...selectionBody(selection),
      ...(contributor === undefined ? {} : { contributor }),
    }),
  });
}

function canonical(value: unknown): string {
  return JSON.stringify(value, (_key, item: unknown) =>
    item !== null && typeof item === "object" && !Array.isArray(item)
      ? Object.fromEntries(Object.entries(item).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0))
      : item,
  );
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
function revisionBasis(value: unknown): value is Readonly<Record<string, number>> {
  return record(value) && Object.values(value).every((revision) =>
    typeof revision === "number" && Number.isSafeInteger(revision) && revision >= 0,
  );
}
function nullableNumber(value: unknown): boolean {
  return value === null || (typeof value === "number" && Number.isFinite(value));
}
function nullableRevision(value: unknown): boolean {
  return value === null || (typeof value === "number" && Number.isSafeInteger(value) && value >= 0);
}
function optionalNumber(value: unknown): boolean {
  return value === undefined || nullableNumber(value);
}
function optionalString(value: unknown): boolean {
  return value === undefined || value === null || typeof value === "string";
}
function utcTimestamp(value: unknown): value is string {
  if (typeof value !== "string") return false;
  const match = /^(\d{4}-\d{2}-\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d{1,6})?(?:Z|\+00:00)$/.exec(value);
  if (match === null) return false;
  const parsed = new Date(value);
  return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 19) === `${match[1]}T${match[2]}:${match[3]}:${match[4]}`;
}
function optionalTime(value: unknown): boolean {
  return value === undefined || value === null || utcTimestamp(value);
}
function utcOrder(value: string): string {
  const match = /^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,6}))?(?:Z|\+00:00)$/.exec(value);
  return match === null ? "" : `${match[1]}.${(match[2] ?? "").padEnd(6, "0")}Z`;
}
function validateContributor(
  contributor: ContributorSelection,
  selection: AcceptedDeliveryReportSelectionBrowserValue,
): void {
  if (typeof contributor.sprintId !== "string" || !contributor.sprintId ||
      contributor.sprintId.trim() !== contributor.sprintId) {
    throw new TypeError("A contributor selection requires a Sprint ID");
  }
  switch (contributor.kind) {
    case "commitment":
      if (contributor.metric !== "commitment" || !Number.isFinite(contributor.value)) {
        throw new TypeError("Invalid commitment contributor selection");
      }
      break;
    case "point":
      if (!(["burnup", "burndown", "progressBurndown", "velocity"] as readonly string[]).includes(contributor.metric) ||
          !Number.isFinite(contributor.value) || !utcTimestamp(contributor.utcTime)) {
        throw new TypeError("Invalid point contributor selection");
      }
      break;
    case "throughputBucket":
      if (contributor.metric !== "throughput" || !Number.isFinite(contributor.value) ||
          !utcTimestamp(contributor.startUtcTime) || !utcTimestamp(contributor.endUtcTime) ||
          utcOrder(contributor.startUtcTime) >= utcOrder(contributor.endUtcTime)) {
        throw new TypeError("Invalid throughput contributor selection");
      }
      break;
    case "taskCompletion":
      if (contributor.metric !== "taskCompletion" || selection.projectId === null || selection.cutoff !== null) {
        throw new TypeError("Current Task completion requires a Project and live report");
      }
      break;
    default:
      throw new TypeError("Unsupported contributor selection");
  }
}
function metric(value: unknown, sprints: readonly string[]): boolean {
  return record(value) && typeof value.unit === "string" && nullableNumber(value.value) &&
    typeof value.available === "boolean" && typeof value.complete === "boolean" &&
    optionalTime(value.evidenceTime) && optionalNumber(value.doneCount) && optionalNumber(value.totalCount) &&
    Array.isArray(value.samples) && value.samples.every((sample: unknown) =>
      record(sample) && typeof sample.sprintId === "string" && sprints.includes(sample.sprintId) &&
      (sample.utcTime === null || utcTimestamp(sample.utcTime)) && nullableNumber(sample.value) &&
      typeof sample.available === "boolean" && typeof sample.complete === "boolean" &&
      optionalNumber(sample.doneCount) && optionalNumber(sample.totalCount) &&
      (sample.startUtcTime === undefined || utcTimestamp(sample.startUtcTime)) &&
      (sample.endUtcTime === undefined || utcTimestamp(sample.endUtcTime)) &&
      (sample.startUtcTime === undefined || sample.endUtcTime === undefined || utcOrder(sample.startUtcTime as string) < utcOrder(sample.endUtcTime as string)) &&
      (sample.grouping === undefined || sample.grouping === "daily" || sample.grouping === "weekly" || sample.grouping === "sprint"));
}
function isReport(value: unknown, selection: AcceptedDeliveryReportSelectionBrowserValue, contributor: ContributorSelection | null): value is DeliveryReportTransportResponse {
  if (!record(value) || canonical(value.selection) !== canonical(selection) ||
      canonical(value.contributorSelection) !== canonical(contributor) ||
      !Array.isArray(value.sprintIds) || !value.sprintIds.every((id: unknown) => typeof id === "string" && id.length > 0) || new Set(value.sprintIds).size !== value.sprintIds.length ||
      !record(value.metrics) || !Object.values(value.metrics).every((item) => metric(item, value.sprintIds as string[])) ||
      !Array.isArray(value.recordedEvents) || !value.recordedEvents.every((event: unknown) => record(event) && typeof event.eventId === "string" && event.eventId.length > 0 && utcTimestamp(event.recordedAtUtc)) ||
      !(value.contributorAvailable === null || typeof value.contributorAvailable === "boolean") ||
      !(value.contributorComplete === null || typeof value.contributorComplete === "boolean") ||
      !(value.contributorEvidenceTime === null || utcTimestamp(value.contributorEvidenceTime))) return false;
  if (value.comparisonValues !== null && (!record(value.comparisonValues) || !Object.values(value.comparisonValues).every((item) =>
    record(item) && typeof item.firstSprintId === "string" && typeof item.secondSprintId === "string" &&
    typeof item.unit === "string" && nullableNumber(item.firstValue) && nullableNumber(item.secondValue) && nullableNumber(item.difference) &&
    typeof item.available === "boolean" && typeof item.complete === "boolean" && typeof item.firstComplete === "boolean" && typeof item.secondComplete === "boolean"))) return false;
  if (value.contributors !== null && (!Array.isArray(value.contributors) || !value.contributors.every((item: unknown) =>
    record(item) && typeof item.id === "string" && (item.objectType === "story" || item.objectType === "task") &&
    typeof item.revision === "number" && Number.isSafeInteger(item.revision) && item.revision >= 0 &&
    (item.parentId === undefined || typeof item.parentId === "string") && record(item.context) &&
    ((item.context.kind === "product" && typeof item.context.productId === "string") ||
     (item.context.kind === "delivery" && typeof item.context.projectId === "string" && typeof item.context.sprintId === "string")) &&
    optionalString(item.label) && optionalTime(item.evidenceTime) && optionalNumber(item.points) && optionalNumber(item.percentage) && typeof item.complete === "boolean"))) return false;
  if (value.exportDecision !== null) {
    if (!record(value.exportDecision) || !record(value.exportDecision.selection) || !record(value.exportDecision.access) || !record(value.exportDecision.revisionBasis)) return false;
    const decisionSelection = { ...value.exportDecision.selection };
    const decisionContributor = decisionSelection.contributor;
    delete decisionSelection.contributor;
    const access = value.exportDecision.access;
    if (canonical(decisionSelection) !== canonical(selection) || canonical(decisionContributor ?? null) !== canonical(contributor) ||
        access.actorId !== selection.actorId || access.workspaceId !== selection.workspaceId || access.action !== "report_export" ||
        typeof access.resourceId !== "string" || !(access.field === null || typeof access.field === "string") ||
        !(access.relationship === null || typeof access.relationship === "string") ||
        !(access.decision === "allowed" || access.decision === "denied" || access.decision === "unavailable") ||
        !nullableRevision(access.resourceRevision) || !nullableRevision(access.workflowRevision) ||
        !Array.isArray(access.permittedWorkflowDestinations) || !access.permittedWorkflowDestinations.every((status: unknown) => status === "backlog" || status === "in_progress" || status === "review" || status === "done") ||
        !revisionBasis(value.exportDecision.revisionBasis)) return false;
  }
  if (value.currentRevisionBasis !== null &&
      (!record(value.currentRevisionBasis) || canonical(value.currentRevisionBasis.selection) !== canonical(selection) ||
       !revisionBasis(value.currentRevisionBasis.revisions))) return false;
  return true;
}

export class DeliveryReportingInterface {
  constructor(private readonly client = new SharedApiClient()) {}

  readReport(
    context: ReportRequestContext,
    contributor?: ReportContributorSelection,
    dispatch?: Extract<ReportDispatchOrigin, { kind: "explicit" }>,
  ): Promise<ClientResult<DeliveryReportTransportResponse>>;
  readReport(
    context: ReportRequestContext,
    contributor: ReportContributorSelection | undefined,
    dispatch: ReportDispatchOrigin,
  ): Promise<ClientResult<DeliveryReportTransportResponse>> | SuppressedReportRead;
  readReport(
    context: ReportRequestContext,
    contributor?: ReportContributorSelection,
    dispatch: ReportDispatchOrigin = { kind: "explicit" },
  ): Promise<ClientResult<DeliveryReportTransportResponse>> | SuppressedReportRead {
    try {
      const origin = structuredClone(context);
      const constraint = contributor === undefined ? null : structuredClone(contributor);
      validateReportSelection(origin.selection);
      if (constraint !== null) validateContributor(constraint, origin.selection);
      if (!this.client.isCurrentConfirmedContext({ ...origin.selection, sessionId: origin.sessionId })) {
        throw new Error("The report session is no longer current");
      }
      const pending = this.client.request(reportRequest(origin.selection, "query", constraint ?? undefined), dispatch);
      if (pending === null) return { kind: "suppressed" };
      return pending.then((outcome) => this.finishReport(origin, constraint, outcome));
    } catch (error) {
      return Promise.reject(error);
    }
  }

  async export(context: ReportExportContext): Promise<ClientResult<Response>> {
    const origin = structuredClone(context);
    validateReportSelection(origin.selection);

    const decision = origin.exportDecision.access;
    if (
      decision.actorId !== origin.selection.actorId ||
      decision.workspaceId !== origin.selection.workspaceId ||
      decision.action !== "report_export" ||
      decision.decision !== "allowed" ||
      !nullableRevision(decision.resourceRevision) ||
      !nullableRevision(decision.workflowRevision)
    ) {
      throw new Error("Report export is not permitted for this context");
    }

    this.requireSelectionBoundDecision(origin);
    const request = reportRequest(origin.selection, "export");
    const outcome = await this.client.request(request);
    return this.finishExport(origin, outcome);
  }

  private requireSelectionBoundDecision(origin: ReportExportContext): void {
    const { contributor, ...decisionSelection } = origin.exportDecision.selection;
    const current = origin.currentRevisionBasis;
    const access = origin.exportDecision.access;
    if (contributor != null || canonical(decisionSelection) !== canonical(origin.selection) ||
        current == null || canonical(current.selection) !== canonical(origin.selection) ||
        !revisionBasis(current.revisions) || !revisionBasis(origin.exportDecision.revisionBasis) ||
        canonical(current.revisions) !== canonical(origin.exportDecision.revisionBasis) ||
        (origin.selection.projectId !== null && access.resourceId !== origin.selection.projectId) ||
        access.resourceRevision === null || current.revisions[`project:${access.resourceId}`] !== access.resourceRevision ||
        access.field !== null || access.relationship !== null ||
        !this.client.isCurrentConfirmedContext({ ...origin.selection, sessionId: origin.sessionId })) {
      throw new Error("Report export decision does not match the current selection");
    }
  }

  private async finishReport(
    origin: ReportRequestContext,
    contributor: ContributorSelection | null,
    outcome: RequestOutcome,
  ): Promise<ClientResult<DeliveryReportTransportResponse>> {
    if (outcome.kind === "http" && outcome.response.ok &&
        outcome.response.headers.get("Content-Type")?.split(";")[0].trim().toLowerCase() !== "application/json") {
      return { kind: "invalid-response", response: outcome.response, error: new Error("Report response is not JSON") };
    }
    const result = await new ApiResponseOutcomeInterpreter().decodeJson(outcome, (body) => {
      // A malformed or obsolete export decision does not revoke report reading.
      if (isReport(body, origin.selection, contributor)) return body;
      const withoutDecision = record(body) ? { ...body, exportDecision: null, currentRevisionBasis: null } : body;
      return isReport(withoutDecision, origin.selection, contributor) ? withoutDecision : undefined;
    });
    if (result.kind === "confirmed" && !this.client.isCurrentConfirmedContext({ ...origin.selection, sessionId: origin.sessionId })) {
      return { kind: "invalid-response", response: result.response, error: new Error("Report session is no longer current") };
    }
    return result;
  }

  private finishExport(
    origin: ReportExportContext,
    outcome: RequestOutcome,
  ): ClientResult<Response> {
    if (outcome.kind === "transport-error") return outcome;
    if (!this.client.isCurrentConfirmedContext({ ...origin.selection, sessionId: origin.sessionId })) {
      return { kind: "invalid-response", response: outcome.response, error: new Error("Report export session is no longer current") };
    }
    if (!outcome.response.ok) return { kind: "http-error", response: outcome.response, status: outcome.status, classification: outcome.classification };
    return { kind: "confirmed", value: outcome.response, response: outcome.response };
  }
}

// 
