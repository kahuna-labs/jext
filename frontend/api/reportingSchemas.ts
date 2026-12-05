import type {
  AcceptedDeliveryReportSelectionBrowserValue,
  ProductOwnerCandidateRuntimeReadModel,
  ScopedControlAccessBrowserProjection,
} from "../models/browserProjections";
import type { BrowserJsonValue } from "../models/browserCategories";

// No field filter has a defined mapping to historical evidence. Project,
// Team, dates, Sprints and comparison are separate selection fields.
export function isSupportedHistoricalReportFilters(
  filters: Readonly<Record<string, BrowserJsonValue>>,
): boolean {
  return Object.keys(filters).length === 0;
}

export type ContributorSelection =
  | Readonly<{ kind: "commitment"; metric: "commitment"; sprintId: string; value: number }>
  | Readonly<{
      kind: "point";
      metric: "burnup" | "burndown" | "progressBurndown" | "velocity";
      sprintId: string;
      utcTime: string;
      value: number;
    }>
  | Readonly<{
      kind: "throughputBucket";
      metric: "throughput";
      sprintId: string;
      startUtcTime: string;
      endUtcTime: string;
      value: number;
    }>
  | Readonly<{ kind: "taskCompletion"; metric: "taskCompletion"; sprintId: string }>;

export type DeliveryReportSelectionTransportRequest = Pick<
  AcceptedDeliveryReportSelectionBrowserValue,
  | "projectId"
  | "teamId"
  | "fieldFilters"
  | "dateRange"
  | "sprintIds"
  | "comparisonSprintIds"
  | "cutoff"
> & Readonly<{ contributor?: ContributorSelection | null }>;

export interface ReportMetricSample {
  sprintId: string;
  utcTime: string | null;
  value: number | null;
  available: boolean;
  complete: boolean;
  doneCount?: number | null;
  totalCount?: number | null;
  startUtcTime?: string;
  endUtcTime?: string;
  grouping?: "daily" | "weekly" | "sprint";
}

export interface ReportMetric {
  unit: string;
  value: number | null;
  available: boolean;
  complete: boolean;
  samples: readonly ReportMetricSample[];
  evidenceTime?: string | null;
  doneCount?: number | null;
  totalCount?: number | null;
}

export interface ReportComparisonValue {
  firstSprintId: string;
  secondSprintId: string;
  unit: string;
  firstValue: number | null;
  secondValue: number | null;
  firstComplete: boolean;
  secondComplete: boolean;
  difference: number | null;
  available: boolean;
  complete: boolean;
}

export interface ReportContributor {
  id: string;
  objectType: "story" | "task";
  revision: number;
  parentId?: string;
  context:
    | Readonly<{ kind: "product"; productId: string }>
    | Readonly<{ kind: "delivery"; projectId: string; sprintId: string }>;
  label?: string | null;
  points?: number | null;
  percentage?: number | null;
  evidenceTime?: string | null;
  complete: boolean;
}

// Usable only when access is an allowed report_export decision for the actor
// and workspace, the complete selection matches, and every applicable basis
// revision is known and current. The server independently reauthorizes export.
export type ReportExportDecision = Readonly<{
  selection: AcceptedDeliveryReportSelectionBrowserValue &
    Readonly<{ contributor?: ContributorSelection | null }>;
  access: ScopedControlAccessBrowserProjection;
  revisionBasis: Readonly<Record<string, number>>;
}>;

export interface DeliveryReportTransportResponse {
  selection: AcceptedDeliveryReportSelectionBrowserValue;
  sprintIds: readonly string[];
  metrics: Readonly<Record<string, ReportMetric>>;
  comparisonValues: Readonly<Record<string, ReportComparisonValue>> | null;
  contributorSelection: ContributorSelection | null;
  contributors: readonly ReportContributor[] | null;
  contributorAvailable: boolean | null;
  contributorComplete: boolean | null;
  contributorEvidenceTime: string | null;
  recordedEvents: readonly Readonly<{ eventId: string; recordedAtUtc: string }>[];
  exportDecision: ReportExportDecision | null;
  currentRevisionBasis: Readonly<{
    selection: AcceptedDeliveryReportSelectionBrowserValue;
    revisions: Readonly<Record<string, number>>;
  }> | null;
}

export interface AuditFilterTransportQuery {
  actorId?: string;
  action?: string;
  resource?: string;
}

export interface AuditListTransportQuery extends AuditFilterTransportQuery {
  continuation?: string;
}

export type AdministrationChoicesTransportQuery = Readonly<{
  resourceType?: "account" | "product" | "project" | "team";
  resourceId?: string;
  productId?: string;
}>;

export type AdministrationChoicesScope = AdministrationChoicesTransportQuery &
  Readonly<{ actorId: string; workspaceId: string }>;

export type AdministrationChoicesTransportResponse = Readonly<{
  scope: AdministrationChoicesScope;
  invitationDecision?: ScopedControlAccessBrowserProjection;
  accounts?: readonly Readonly<{
    accountId: string; name: string; revision: number;
    deactivationDecision?: ScopedControlAccessBrowserProjection;
  }>[];
  products?: readonly Readonly<{
    id: string; name: string; revision: number; goal?: string; summary?: string; archived?: boolean;
  }>[];
  projects?: readonly Readonly<{
    id: string; name: string; revision: number; productId: string; teamId: string; projectKey: string;
  }>[];
  teams?: readonly Readonly<{ id: string; name: string; revision: number }>[];
  // Omitted means undisclosed; null is a disclosed missing Project association.
  team?: Readonly<{ id: string; name: string }> | null;
  workspaceMemberships?: readonly Readonly<{ accountId: string }>[];
  teamMemberships?: readonly Readonly<{ teamId: string; accountId: string }>[];
  ownerships?: readonly Readonly<{
    id: string; productId: string; accountId: string; revision: number;
  }>[];
  productOwnerCandidates?: ProductOwnerCandidateRuntimeReadModel;
  controls?: readonly ScopedControlAccessBrowserProjection[];
  projectControls?: Readonly<{
    create?: ScopedControlAccessBrowserProjection;
    createFields?: readonly ScopedControlAccessBrowserProjection[];
    createTeam?: ScopedControlAccessBrowserProjection;
    edit: readonly ScopedControlAccessBrowserProjection[];
    replaceTeam: readonly ScopedControlAccessBrowserProjection[];
  }>;
  teamControls?: Readonly<{
    create?: ScopedControlAccessBrowserProjection;
    createName?: ScopedControlAccessBrowserProjection;
    edit: readonly ScopedControlAccessBrowserProjection[];
    addMember: readonly ScopedControlAccessBrowserProjection[];
    removeMember: readonly ScopedControlAccessBrowserProjection[];
  }>;
}>;

export type AuditEventTransportProjection = Readonly<{
  id: string;
  actorId?: string;
  action?: string;
  resource?: string;
  scope?: Readonly<Record<string, BrowserJsonValue>>;
  recordedAtUtc?: string;
  result?: string;
  changedValues?: Readonly<Record<string, BrowserJsonValue>>;
  reason?: string | null;
}>;

export type AuditListTransportPage = Readonly<{
  origin: Readonly<{ actorId: string; workspaceId: string }>;
  filters: Readonly<AuditFilterTransportQuery>;
  requestedContinuation?: string;
  events: readonly AuditEventTransportProjection[];
  continuation: string | null;
}>;

/**
 * Expected attachment headers, not a JSON response body. The export HTTP
 * response body is the server-generated JSON bytes, consumed as a Blob.
 * Content-Disposition is attachment; filename="delivery-report.json".
 */
export interface DeliveryReportArtifactTransportResponse {
  contentType: "application/json";
  filename: "delivery-report.json";
}

/**
 * Expected attachment headers, not a JSON response body. The export HTTP
 * response body is the server-generated CSV bytes, consumed as a Blob.
 * Content-Disposition is attachment; filename="audit-events.csv".
 */
export interface AuditCsvArtifactTransportResponse {
  contentType: "text/csv; charset=utf-8";
  filename: "audit-events.csv";
}
