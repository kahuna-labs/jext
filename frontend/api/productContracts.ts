import type {
  InitiativeLaneOrderTransportRequest,
  InitiativeLaneOrderTransportResponse,
  ProductHierarchyTransportPage,
  ProductHierarchyTransportQuery,
  ProductPlacementTransportRequest,
  ProductPlacementTransportResponse,
  WorkItemTransportProjection,
} from "./workSchemas";
import type { BrowserJsonValue } from "../models/browserCategories";
import type { ScopedControlAccessBrowserProjection } from "../models/browserProjections";

/** Action IDs projected by ProductBacklogController for organization commands. */
export const productOrganizationActions = {
  moveSource: "product_move_source",
  moveDestination: "product_move_destination",
  rankInitiative: "initiative_rank",
} as const;

type ProductObjectType = WorkItemTransportProjection["objectType"];
type ProductObjectPath = {
  workspace_id: string;
  product_id: string;
  object_type: ProductObjectType;
  object_id: string;
};

/** Ordered replacement drafts; the server requires two to 50 nonempty titles. */
export type ProductSplitTransportRequest = Readonly<{
  expectedRevision: number;
  results: readonly Readonly<{
    title: string;
    fields: Readonly<Record<string, BrowserJsonValue>>;
  }>[];
}>;

/** taskIds are the existing Tasks retained by the first replacement Story. */
export type ProductSplitTransportResponse = Readonly<{
  sourceId: string;
  parentId: string;
  replacementIds: readonly string[];
}> & (
  | Readonly<{ sourceType: "story"; parentType: "epic"; taskIds: readonly string[] }>
  | Readonly<{ sourceType: "task"; parentType: "story" }>
);

export type ProductSplitHttpTransportContract = {
  method: "POST";
  path: "/api/workspaces/{workspace_id}/products/{product_id}/objects/{object_type}/{object_id}/split";
  pathParams: Omit<ProductObjectPath, "object_type"> & { object_type: "story" | "task" };
  queryParams: {};
  requestBody: ProductSplitTransportRequest;
  responseBody: ProductSplitTransportResponse;
};

export type ProductDeleteTransportRequest = Readonly<{
  expectedRevision: number;
}>;

export type ProductDeleteTransportResponse = Readonly<{
  sourceId: string;
  productId: string;
  parentId: string;
}> & (
  | Readonly<{ sourceType: "initiative"; parentType: "product" }>
  | Readonly<{ sourceType: "epic"; parentType: "initiative" }>
  | Readonly<{ sourceType: "story"; parentType: "epic" }>
  | Readonly<{ sourceType: "task"; parentType: "story" }>
);

export type ProductDeleteHttpTransportContract = {
  method: "DELETE";
  path: "/api/workspaces/{workspace_id}/products/{product_id}/objects/{object_type}/{object_id}";
  pathParams: ProductObjectPath;
  queryParams: {};
  requestBody: ProductDeleteTransportRequest;
  responseBody: ProductDeleteTransportResponse;
};

export type ProductPersonaTransportProjection = Readonly<{
  id: string;
  name?: string;
  description?: string;
  attributes?: Readonly<Record<string, BrowserJsonValue>>;
  revision: number;
  controls: readonly ScopedControlAccessBrowserProjection[];
}>;

export type ProductPersonaTransportFields = Readonly<{
  name: string;
  description: string;
  attributes: Readonly<Record<string, BrowserJsonValue>>;
}>;

export type ProductPersonaCreateTransportRequest = Readonly<{
  fields: ProductPersonaTransportFields;
}>;

export type ProductPersonaUpdateTransportRequest = Readonly<{
  fields: Partial<ProductPersonaTransportFields>;
  expectedRevision: number;
}>;

export type ProductPersonaReadTransportResponse = Readonly<{
  personas: readonly ProductPersonaTransportProjection[];
}>;

export type ProductPersonaSaveTransportResponse = Readonly<{
  id: string;
  productId: string;
  changedFields: readonly (keyof ProductPersonaTransportFields)[];
  revision: number;
}>;

type ProductPath = { workspace_id: string; product_id: string };
type ProductPersonaPath = ProductPath & { persona_id: string };

export type ProductPersonaHttpTransportContract =
  | {
      method: "GET";
      path: "/api/workspaces/{workspace_id}/products/{product_id}/personas";
      pathParams: ProductPath;
      queryParams: {};
      requestBody: null;
      responseBody: ProductPersonaReadTransportResponse;
    }
  | {
      method: "GET";
      path: "/api/workspaces/{workspace_id}/products/{product_id}/personas/{persona_id}";
      pathParams: ProductPersonaPath;
      queryParams: {};
      requestBody: null;
      responseBody: ProductPersonaReadTransportResponse;
    }
  | {
      method: "POST";
      path: "/api/workspaces/{workspace_id}/products/{product_id}/personas";
      pathParams: ProductPath;
      queryParams: {};
      requestBody: ProductPersonaCreateTransportRequest;
      responseBody: ProductPersonaSaveTransportResponse;
    }
  | {
      method: "PATCH";
      path: "/api/workspaces/{workspace_id}/products/{product_id}/personas/{persona_id}";
      pathParams: ProductPersonaPath;
      queryParams: {};
      requestBody: ProductPersonaUpdateTransportRequest;
      responseBody: ProductPersonaSaveTransportResponse;
    };

export type HandoffProjectsTransportQuery = Readonly<{
  sourceType: "epic" | "story" | "task";
  sourceId: string;
}>;

export type HandoffProjectsTransportResponse = Readonly<{
  actorId: string;
  workspaceId: string;
  productId: string;
  sourceType: HandoffProjectsTransportQuery["sourceType"];
  sourceId: string;
  projects: readonly Readonly<{
    projectId: string;
    name?: string;
    revision: number;
    eligible: boolean;
    proposalInfo?: BrowserJsonValue;
  }>[];
  complete: boolean;
}>;

export type ProductHandoffProjectsHttpTransportContract = {
  method: "GET";
  path: "/api/workspaces/{workspace_id}/products/{product_id}/handoff-projects";
  pathParams: ProductPath;
  queryParams: HandoffProjectsTransportQuery;
  requestBody: null;
  responseBody: HandoffProjectsTransportResponse;
};

type ProductContentFields = Readonly<Record<string, BrowserJsonValue>>;

export type ProductContentCreateTransportRequest = Readonly<{
  parentId: string;
  fields: ProductContentFields;
  operationId?: string;
}>;

export type ProductContentUpdateTransportRequest = Readonly<{
  fields: ProductContentFields;
  expectedRevision: number;
  operationId?: string;
}>;

export type ProductContentTransportResponse = Readonly<{
  objectType: ProductObjectType;
  objectId: string;
  productId: string;
  parentId: string | null;
  changedFields: readonly string[];
  revision: number;
  created: boolean;
  affectedScopes: readonly Readonly<Record<string, BrowserJsonValue>>[];
  activityId: string | null;
}>;

export type ProductContentWriteHttpTransportContract =
  | {
      method: "POST";
      path: "/api/workspaces/{workspace_id}/products/{product_id}/objects/{object_type}";
      pathParams: Omit<ProductObjectPath, "object_id">;
      queryParams: {};
      requestBody: ProductContentCreateTransportRequest;
      responseBody: ProductContentTransportResponse;
    }
  | {
      method: "PATCH";
      path: "/api/workspaces/{workspace_id}/products/{product_id}/objects/{object_type}/{object_id}";
      pathParams: ProductObjectPath;
      queryParams: {};
      requestBody: ProductContentUpdateTransportRequest;
      responseBody: ProductContentTransportResponse;
    };

export type ProductContentReadHttpTransportContract =
  | {
      method: "GET";
      path: "/api/workspaces/{workspace_id}/products/{product_id}/hierarchy";
      pathParams: { workspace_id: string; product_id: string };
      queryParams: ProductHierarchyTransportQuery;
      requestBody: null;
      responseBody: ProductHierarchyTransportPage;
    }
  | {
      method: "GET";
      path: "/api/workspaces/{workspace_id}/products/{product_id}/objects/{object_type}/{object_id}";
      pathParams: {
        workspace_id: string;
        product_id: string;
        object_type: "initiative" | "epic" | "story" | "task";
        object_id: string;
      };
      queryParams: {};
      requestBody: null;
      responseBody: WorkItemTransportProjection;
    };

export type ProductOrganizationHttpTransportContract =
  | {
      method: "POST";
      path: "/api/workspaces/{workspace_id}/products/{product_id}/moves";
      pathParams: { workspace_id: string; product_id: string };
      queryParams: {};
      requestBody: ProductPlacementTransportRequest;
      responseBody: ProductPlacementTransportResponse;
    }
  | {
      method: "POST";
      path: "/api/workspaces/{workspace_id}/products/{product_id}/initiatives/{initiative_id}/lane-order";
      pathParams: {
        workspace_id: string;
        product_id: string;
        initiative_id: string;
      };
      queryParams: {};
      requestBody: InitiativeLaneOrderTransportRequest;
      responseBody: InitiativeLaneOrderTransportResponse;
    };
