import type { LiveInvalidationTransportPayload } from "./liveInvalidationSchema";

export interface LiveInvalidationSseTransportContract {
  method: "GET";
  path: "/api/workspaces/{workspace_id}/live/invalidations";
  pathParams: { workspace_id: string };
  queryParams: {};
  requestBody: null;
  event: "message";
  eventPayload: LiveInvalidationTransportPayload;
}
