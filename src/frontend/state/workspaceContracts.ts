import type { PersonalArrangementTransportResponse } from "../api/personalArrangementSchemas";
import type {
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  PersonalBoardArrangementBrowserProjection,
} from "../models/browserProjections";
import type { TaskWorkflowBrowserCategory } from "../models/browserCategories";
import type {
  PersonalArrangementSaveBrowserLedger,
  ProductPlacementQueueBrowserLedger,
  SprintEditCoordinationBrowserLedger,
  StoryProposalCoordinationBrowserLedger,
  StorySprintMembershipCoordinationBrowserLedger,
  TaskCollaborationGuardsBrowserLedger,
  TaskExecutionCoordinationBrowserLedger,
} from "./operationCoordination";

export interface WorkspaceNavigationRuntimeStore {
  acceptContext(
    context: AcceptedWorkspaceDeliveryContextBrowserProjection,
  ): void;

  acceptDeliveryContext(
    context: AcceptedWorkspaceDeliveryContextBrowserProjection,
  ): void;

  applyDiscovery(result: unknown): void;

  acceptPersonalArrangement(response: PersonalArrangementTransportResponse): void;

  confirmPersonalArrangement(response: PersonalArrangementTransportResponse): void;

  clearSession(): void;

  acceptWorkspace(
    context: AcceptedWorkspaceDeliveryContextBrowserProjection,
  ): void;

  acceptProject(
    context: AcceptedWorkspaceDeliveryContextBrowserProjection,
  ): void;

  acceptPerspective(
    perspective:
      | "For You"
      | "Product Backlog"
      | "Plan"
      | "Outline"
      | "Board"
      | "People"
      | "Timeline"
      | "Pulse"
      | "Administration"
      | "Account",
    context: AcceptedWorkspaceDeliveryContextBrowserProjection,
  ): void;

  acceptSprint(
    context: AcceptedWorkspaceDeliveryContextBrowserProjection,
  ): void;

  applyResolvedContext(
    context: AcceptedWorkspaceDeliveryContextBrowserProjection,
  ): void;

  applyDeliveryContext(
    context: AcceptedWorkspaceDeliveryContextBrowserProjection,
  ): void;

  toggleColumn(
    context: Pick<
      PersonalBoardArrangementBrowserProjection,
      "workspaceId" | "accountId" | "personalContext"
    >,
    column: TaskWorkflowBrowserCategory,
  ): void;
}

export interface AcceptedContextRuntimePreconditions {
  discovery: "confirmed-and-matching-actor-session-workspace";
  projectSelection: "confirmed-and-matching-requested-project";
  deliverySprint: "confirmed-matching-started-sprint-resolution";
  deniedUnavailableOrObsolete: "retain-previous-accepted-context";
}

export interface SharedOperationRuntimePreconditions {
  proposal: StoryProposalCoordinationBrowserLedger;
  sprintEdit: SprintEditCoordinationBrowserLedger;
  membership: StorySprintMembershipCoordinationBrowserLedger;
  taskExecution: TaskExecutionCoordinationBrowserLedger;
  productPlacement: ProductPlacementQueueBrowserLedger;
  collaboration: TaskCollaborationGuardsBrowserLedger;
  personalArrangement: PersonalArrangementSaveBrowserLedger;
}
