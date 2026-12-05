import type { AuthorizedSearchDestinationBrowserProjection } from "../models/browserProjections";
import type {
  AuditFilterTransportQuery,
  AuditListTransportQuery,
  AuditListTransportPage,
  AdministrationChoicesTransportQuery,
  AdministrationChoicesTransportResponse,
  AuditCsvArtifactTransportResponse,
  DeliveryReportArtifactTransportResponse,
  DeliveryReportSelectionTransportRequest,
  DeliveryReportTransportResponse,
} from "./reportingSchemas";

export type SearchDestinationTransportProjection =
  Pick<AuthorizedSearchDestinationBrowserProjection, "id" | "label" | "preview"> &
    (
      | Readonly<{
          objectType: "product" | "project" | "user";
          context: Readonly<Record<string, never>>;
        }>
      | Readonly<{
          objectType: "initiative" | "epic" | "story" | "task";
          context: Readonly<{ productId: string }>;
        }>
      | Readonly<{
          objectType: "story" | "task";
          context: Readonly<{ projectId: string; sprintId: string }>;
        }>
      | Readonly<{
          objectType: "sprint";
          context: Readonly<{ projectId: string }>;
        }>
    );

export function hasValidSearchDestinationContext(
  objectType: string,
  context: unknown,
): boolean {
  if (typeof context !== "object" || context === null || Array.isArray(context)) {
    return false;
  }
  const value = context as Record<string, unknown>;
  const keys = Object.keys(value);
  const matches = (expected: readonly string[]): boolean =>
    keys.length === expected.length && expected.every((key) =>
      Object.prototype.hasOwnProperty.call(value, key) &&
      typeof value[key] === "string" && (value[key] as string).trim().length > 0,
    );
  switch (objectType) {
    case "product":
    case "project":
    case "user":
      return matches([]);
    case "initiative":
    case "epic":
      return matches(["productId"]);
    case "story":
    case "task":
      return matches(["productId"]) || matches(["projectId", "sprintId"]);
    case "sprint":
      return matches(["projectId"]);
    default:
      return false;
  }
}

export interface GlobalSearchHttpTransportContract {
  method: "GET";
  path: "/api/workspaces/{workspace_id}/search";
  pathParams: { workspace_id: string };
  queryParams: { term: string };
  requestBody: null;
  responseBody: readonly SearchDestinationTransportProjection[];
}

export type DeliveryReportHttpTransportContract =
  | {
      method: "POST";
      path: "/api/workspaces/{workspace_id}/reports/delivery/query";
      pathParams: { workspace_id: string };
      queryParams: Readonly<Record<string, never>>;
      requestBody: DeliveryReportSelectionTransportRequest;
      responseBody: DeliveryReportTransportResponse;
    }
  | {
      method: "POST";
      path: "/api/workspaces/{workspace_id}/reports/delivery/export";
      pathParams: { workspace_id: string };
      queryParams: Readonly<Record<string, never>>;
      requestBody: DeliveryReportSelectionTransportRequest;
      /** Raw JSON dataset bytes; the metadata is carried in the HTTP headers. */
      responseBody: Blob;
      /** Required on a successful attachment response. */
      responseHeaders: Readonly<{
        "Content-Type": DeliveryReportArtifactTransportResponse["contentType"];
        /** An attachment whose filename is delivery-report.json. */
        "Content-Disposition": string;
      }>;
    };

export interface AuditCsvExportHttpTransportContract {
  method: "GET";
  path: "/api/workspaces/{workspace_id}/administration/audit-events/export";
  pathParams: { workspace_id: string };
  queryParams: AuditFilterTransportQuery;
  requestBody: null;
  /** Raw CSV bytes; the metadata is carried in the HTTP headers. */
  responseBody: Blob;
  /** Required on a successful attachment response. */
  responseHeaders: Readonly<{
    "Content-Type": AuditCsvArtifactTransportResponse["contentType"];
    /** An attachment whose filename is audit-events.csv. */
    "Content-Disposition": string;
  }>;
}

export interface AuditListHttpTransportContract {
  method: "GET";
  path: "/api/workspaces/{workspace_id}/administration/audit-events";
  pathParams: { workspace_id: string };
  queryParams: AuditListTransportQuery;
  requestBody: null;
  responseBody: AuditListTransportPage;
}

export interface AdministrationChoicesHttpTransportContract {
  method: "GET";
  path: "/api/workspaces/{workspace_id}/administration/choices";
  pathParams: { workspace_id: string };
  queryParams: AdministrationChoicesTransportQuery;
  requestBody: null;
  responseBody: AdministrationChoicesTransportResponse;
}
