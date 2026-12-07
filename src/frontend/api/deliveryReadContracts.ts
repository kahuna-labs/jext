import type {
  DeliverySprintChoicesTransportPage,
  DeliverySprintChoicesTransportQuery,
  DeliverySprintContextTransportResponse,
} from "./deliverySprintSchemas";
import type { ForYouDeliveryAttentionBrowserProjection } from "../models/browserProjections";
import type { BrowserJsonValue } from "../models/browserCategories";
import type {
  DeliveryWorkTransportPage,
  DeliveryWorkTransportQuery,
  ProposedWorkTransportQuery,
  ProposedWorkTransportResponse,
  TaskContentTransportRequest,
  TaskContentTransportResponse,
  TaskCreateTransportRequest,
  TaskCreateTransportResponse,
  TaskEstimateTransportRequest,
  TaskEstimateTransportResponse,
  WorkItemTransportProjection,
} from "./workSchemas";

export type DeliverySprintDiscoveryHttpTransportContract =
  | {
      method: "GET";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/delivery-sprints";
      pathParams: { workspace_id: string; project_id: string };
      queryParams: DeliverySprintChoicesTransportQuery;
      requestBody: null;
      responseBody: DeliverySprintChoicesTransportPage;
    }
  | {
      method: "GET";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/delivery-sprints/{sprint_id}/context";
      pathParams: {
        workspace_id: string;
        project_id: string;
        sprint_id: string;
      };
      queryParams: {};
      requestBody: null;
      responseBody: DeliverySprintContextTransportResponse;
    };

type DeliverySprintPath = { workspace_id: string; project_id: string; sprint_id: string };
export type DeliveryTaskWriteHttpTransportContract =
  | {
      method: "PATCH";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/tasks/{task_id}/content";
      pathParams: DeliverySprintPath & { task_id: string };
      queryParams: {};
      requestBody: TaskContentTransportRequest;
      responseBody: TaskContentTransportResponse;
    }
  | {
      method: "POST";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/stories/{story_id}/tasks";
      pathParams: DeliverySprintPath & { story_id: string };
      queryParams: {};
      requestBody: TaskCreateTransportRequest;
      responseBody: TaskCreateTransportResponse;
    }
  | {
      method: "PUT";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/tasks/{task_id}/estimate";
      pathParams: DeliverySprintPath & { task_id: string };
      queryParams: {};
      requestBody: TaskEstimateTransportRequest;
      responseBody: TaskEstimateTransportResponse;
    };

export type DeliveryWorkReadHttpTransportContract =
  | {
      // Proposal disclosure is authorized independently of admitted work.
      // Denied or unavailable reads use HTTP errors, not an empty page.
      method: "GET";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/proposed-work";
      pathParams: { workspace_id: string; project_id: string; sprint_id: string };
      queryParams: ProposedWorkTransportQuery;
      requestBody: null;
      responseBody: ProposedWorkTransportResponse;
    }
  | {
      method: "GET";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/work";
      pathParams: {
        workspace_id: string;
        project_id: string;
        sprint_id: string;
      };
      // The required collection selector and continuation share the wire query.
      queryParams: DeliveryWorkTransportQuery;
      requestBody: null;
      responseBody: DeliveryWorkTransportPage;
    }
  | {
      method: "GET";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/objects/{object_type}/{object_id}";
      pathParams: {
        workspace_id: string;
        project_id: string;
        sprint_id: string;
        object_type: "story" | "task";
        object_id: string;
      };
      queryParams: {};
      requestBody: null;
      responseBody: WorkItemTransportProjection;
    };

/** A Sprint filter is valid only with its Project filter. */
export type ForYouDeliveryAttentionTransportQuery = Readonly<{
  projectId?: string;
  sprintId?: string;
}>;

export type ForYouHttpTransportContract = {
  method: "GET";
  path: "/api/workspaces/{workspace_id}/for-you";
  pathParams: { workspace_id: string };
  queryParams: ForYouDeliveryAttentionTransportQuery;
  requestBody: null;
  responseBody: ForYouDeliveryAttentionBrowserProjection;
};

export type DeliveryInspectionSelection = Readonly<{
  actorId: string;
  workspaceId: string;
  objectType: "story" | "task";
  objectId: string;
  context: "delivery";
  projectId: string;
  sprintId: string;
}>;

type InspectionUnavailable = Readonly<{
  outcome: "denied" | "unavailable";
  selection: DeliveryInspectionSelection;
}>;

export type DeliveryActivityResponse = InspectionUnavailable | Readonly<{
  outcome: "allowed";
  selection: DeliveryInspectionSelection;
  activities: readonly Readonly<{
    id: string; actorId: string; action: string; recordedAtUtc: string;
    before?: Readonly<Record<string, BrowserJsonValue>> | null;
    after?: Readonly<Record<string, BrowserJsonValue>> | null;
  }>[];
}>;

export type DeliveryAttachmentMetadataResponse = InspectionUnavailable | Readonly<{
  outcome: "allowed";
  selection: DeliveryInspectionSelection;
  attachments: readonly Readonly<{
    id: string; metadata: Readonly<Record<string, BrowserJsonValue>>;
  }>[];
}>;

export type DeliveryInspectionDetailHttpTransportContract = {
  method: "GET";
  pathParams: { workspace_id: string; object_type: "story" | "task"; object_id: string };
  queryParams: { context: "delivery"; projectId: string; sprintId: string };
  requestBody: null;
} & (
  | { path: "/api/workspaces/{workspace_id}/work/{object_type}/{object_id}/activity";
      responseBody: DeliveryActivityResponse }
  | { path: "/api/workspaces/{workspace_id}/work/{object_type}/{object_id}/attachments";
      responseBody: DeliveryAttachmentMetadataResponse }
);
