import type {
  AccessDecisionBrowserCategory,
  ProductHorizonBrowserCategory,
  SprintLifecycleBrowserCategory,
  TaskWorkflowBrowserCategory,
} from "./browserTypes";

export type ScopedControlAccessBrowserProjection = Readonly<{
  actorId: string;
  workspaceId: string;
  resourceId: string;
  action: string;
  field: string | null;
  relationship: string | null;
  decision: AccessDecisionBrowserCategory;
  resourceRevision: number | null;
  workflowRevision: number | null;
  permittedWorkflowDestinations: readonly TaskWorkflowBrowserCategory[];
}>;

export type CurrentStoryProposalBrowserProjection = Readonly<{
  workspaceId: string;
  proposalId: string;
  storyId: string;
  projectId: string;
  sprintId: string;
  revision: number;
}>;

export type AcceptedWorkspaceDeliveryContextBrowserProjection = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  perspective: string;
  projectId: string | null;
  projectName?: string | null;
  sprint: Readonly<{
    id: string;
    projectId: string;
    teamId: string;
    name: string;
    goal?: string | null;
    state: SprintLifecycleBrowserCategory;
    startDate: string;
    endDate: string;
  }> | null;
  interval: Readonly<{ startDate: string; endDate: string }> | null;
}>;

export type DerivedTaskPointTotalBrowserValue = Readonly<{
  points: number | null;
  unestimatedTaskCount: number;
  complete: boolean;
}>;

export type CanonicalWorkItemBrowserProjection = Readonly<{
  actorId: string;
  workspaceId: string;
  objectType: "initiative" | "epic" | "story" | "task";
  id: string;
  revision: number;
  parentId?: string;
  workKey?: string;
  title?: string;
  horizon?: ProductHorizonBrowserCategory;
  ownerId?: string | null;
  workflowStatus?: TaskWorkflowBrowserCategory;
  completionPercentage?: number;
  completed?: boolean;
  blocked?: boolean;
  reassignmentPending?: boolean;
  taskPoints?: number | null;
  provisionalStoryPoints?: number | null;
  derivedTaskPoints?: DerivedTaskPointTotalBrowserValue;
  controls: readonly ScopedControlAccessBrowserProjection[];
}>;
