import type {
  DeliverySprintChoicesTransportPage,
  DeliverySprintChoicesTransportQuery,
  DeliverySprintContextTransportResponse,
} from "./deliverySprintSchemas";
import type {
  DeliveryWorkTransportPage,
  DeliveryWorkTransportQuery,
  ProposedWorkTransportQuery,
  ProposedWorkTransportResponse,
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

export type DeliveryWorkReadHttpTransportContract =
  | {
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
