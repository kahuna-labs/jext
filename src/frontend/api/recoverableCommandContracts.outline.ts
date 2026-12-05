import type {
  ProposalCommandEnvelope,
  StoryAdmissionEnvelope,
  StoryRemovalEnvelope,
} from "./recoverableCommandContracts";
import type {
  OperationOutcomeTransportResponse,
  OperationRecoveryTransportHeaders,
  ProposalCommandTransportReceipt,
  RecoverableMutationTransportHeaders,
  StoryMembershipTransportReceipt,
} from "./operationSchemas.outline";

export interface ProposalCommandHttpTransportContract {
  method: "POST";
  path: "/api/workspaces/{workspace_id}/planning/proposal-commands";
  pathParams: { workspace_id: string };
  queryParams: {};
  headers: RecoverableMutationTransportHeaders;
  requestBody: ProposalCommandEnvelope;
  responseBody: ProposalCommandTransportReceipt;
}

export interface GenericOperationRecoveryHttpTransportContract {
  method: "GET";
  path: "/api/workspaces/{workspace_id}/operation-outcomes/{operation_kind}/{operation_id}";
  pathParams: {
    workspace_id: string;
    operation_kind: string;
    operation_id: string;
  };
  queryParams: {};
  headers: OperationRecoveryTransportHeaders;
  requestBody: null;
  responseBody: OperationOutcomeTransportResponse;
}

export type StoryMembershipHttpTransportContract =
  | {
      method: "POST";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/story-admissions";
      pathParams: {
        workspace_id: string;
        project_id: string;
        sprint_id: string;
      };
      queryParams: {};
      headers: RecoverableMutationTransportHeaders;
      requestBody: StoryAdmissionEnvelope;
      responseBody: StoryMembershipTransportReceipt;
    }
  | {
      method: "POST";
      path: "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/story-removals";
      pathParams: {
        workspace_id: string;
        project_id: string;
        sprint_id: string;
      };
      queryParams: {};
      headers: RecoverableMutationTransportHeaders;
      requestBody: StoryRemovalEnvelope;
      responseBody: StoryMembershipTransportReceipt;
    };
