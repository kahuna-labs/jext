import type { CanonicalDiscussionBrowserProjection } from "../models/browserProjections";
import type { BrowserJsonValue } from "../models/browserCategories";
import type {
  ContributorHandoffTransportRequest,
  HandoffResponseTransportRequest,
  ManagedTaskOwnerTransportRequest,
  TaskBlockerTransportRequest,
  TaskBlockerTransportResponse,
  TaskBlockerSetTransportResponse,
  TaskDeliveryTransportPathParams,
  TaskHandoffTransportResponse,
  TaskOwnershipTransportResponse,
  TaskRevisionTransportRequest,
  WorkCommentTransportRequest,
  WorkDiscussionTransportContext,
  WorkMessageTransportResponse,
} from "./collaborationSchemas";

export type WorkDiscussionTransportQuery = WorkDiscussionTransportContext;

export type WorkDiscussionHttpTransportContract =
  | {
      method: "GET";
      path: "/api/workspaces/{workspace_id}/work/{object_type}/{object_id}/discussion";
      pathParams: {
        workspace_id: string;
        object_type: "epic" | "task";
        object_id: string;
      };
      queryParams: WorkDiscussionTransportQuery;
      requestBody: null;
      responseBody: CanonicalDiscussionBrowserProjection;
    }
  | {
      method: "POST";
      path: "/api/workspaces/{workspace_id}/work/{object_type}/{object_id}/discussion";
      pathParams: {
        workspace_id: string;
        object_type: "epic" | "task";
        object_id: string;
      };
      queryParams: {};
      requestBody: WorkCommentTransportRequest;
      responseBody: WorkMessageTransportResponse;
    };

// Only a successful, independently authorized read contains recipients.
// The response is scoped to the authenticated actor and the selected Task;
// a choice is not authority to perform a later ownership change.
export type TaskRecipientChoicesTransportQuery = Readonly<{
  project_id: string;
  sprint_id: string;
  task_id: string;
}>;

export type TaskRecipientChoicesTransportResponse = Readonly<{
  actorId: string;
  workspaceId: string;
  projectId: string;
  sprintId: string;
  taskId: string;
  taskRevision: number;
  recipients: readonly Readonly<{
    accountId: string;
    label: string | null;
    accountRevision: number;
  }>[];
  managerRouting?: Readonly<Record<string, BrowserJsonValue>>;
}>;

export type TaskRecipientChoicesHttpTransportContract = Readonly<{
  method: "GET";
  path: "/api/workspaces/{workspace_id}/account-choices";
  pathParams: Readonly<{ workspace_id: string }>;
  queryParams: TaskRecipientChoicesTransportQuery;
  requestBody: null;
  responseBody: TaskRecipientChoicesTransportResponse;
}>;

export type TaskBlockerHttpTransportContract =
  | {
      method: "POST";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/tasks/{task_id}/blocker";
      pathParams: TaskDeliveryTransportPathParams;
      queryParams: {};
      requestBody: TaskBlockerTransportRequest;
      responseBody: TaskBlockerSetTransportResponse;
    }
  | {
      method: "DELETE";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/tasks/{task_id}/blocker";
      pathParams: TaskDeliveryTransportPathParams;
      queryParams: {};
      requestBody: TaskRevisionTransportRequest;
      responseBody: TaskBlockerTransportResponse;
    };

export type TaskOwnershipHttpTransportContract =
  | {
      method: "POST";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/tasks/{task_id}/handoffs";
      pathParams: TaskDeliveryTransportPathParams;
      queryParams: {};
      requestBody: ContributorHandoffTransportRequest;
      responseBody: TaskHandoffTransportResponse;
    }
  | {
      method: "POST";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/tasks/{task_id}/handoff-responses";
      pathParams: TaskDeliveryTransportPathParams;
      queryParams: {};
      requestBody: HandoffResponseTransportRequest;
      responseBody: TaskOwnershipTransportResponse;
    }
  | {
      method: "PUT";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/tasks/{task_id}/managed-owner";
      pathParams: TaskDeliveryTransportPathParams;
      queryParams: {};
      requestBody: ManagedTaskOwnerTransportRequest;
      responseBody: TaskOwnershipTransportResponse;
    };
