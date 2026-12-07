import type {
  PersonalArrangementTransportRequest,
  PersonalArrangementTransportResponse,
} from "./personalArrangementSchemas";

export type PersonalArrangementHttpTransportContract =
  | {
      method: "GET";
      path: "/api/workspaces/{workspace_id}/personal-arrangements/{personal_context}";
      pathParams: { workspace_id: string; personal_context: string };
      queryParams: {};
      requestBody: null;
      // An absent record is a virtual empty arrangement with revision -1.
      responseStatus: 200;
      responseBody: PersonalArrangementTransportResponse;
    }
  | {
      method: "PUT";
      path: "/api/workspaces/{workspace_id}/personal-arrangements/{personal_context}";
      pathParams: { workspace_id: string; personal_context: string };
      queryParams: {};
      headers: { "X-CSRF-Token": string };
      requestBody: PersonalArrangementTransportRequest;
      responseStatus: 200;
      responseBody: PersonalArrangementTransportResponse;
    };
