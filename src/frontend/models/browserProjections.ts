import type {
  AccessDecisionBrowserCategory,
  BrowserJsonValue,
  ProductHorizonBrowserCategory,
  SprintLifecycleBrowserCategory,
  SurfacePostureBrowserCategory,
  TaskWorkflowBrowserCategory,
} from "./browserCategories";

export type AcceptedDeliveryReportSelectionBrowserValue = Readonly<{
  actorId: string;
  workspaceId: string;
  projectId: string | null;
  teamId: string | null;
  fieldFilters: Readonly<Record<string, BrowserJsonValue>>;
  dateRange: Readonly<{ startUtcDate: string; endUtcDate: string }> | null;
  sprintIds: readonly string[];
  comparisonSprintIds: readonly [string, string] | null;
  cutoff:
    | Readonly<{ kind: "utcTime"; utcTime: string }>
    | Readonly<{ kind: "recordedEvent"; eventId: string }>
    | null;
}>;

export type DerivedTaskPointTotalBrowserValue = Readonly<{
  points: number | null;
  unestimatedTaskCount: number;
  complete: boolean;
}>;

export type TimelineProgressBrowserValue = Readonly<{
  completionPercentageSum: number | null;
  taskCount: number | null;
  doneTaskCount: number | null;
  percentage: number | null;
  complete: boolean;
}>;

export type AuthenticatedSessionIdentityBrowserProjection = Readonly<{
  accountId: string;
  sessionId: string;
  originatingAttemptId: string;
}>;

export type WorkspaceDiscoveryTransportQuery = Readonly<{ projectId?: string }>;

export type WorkspaceDiscoveryTransportResponse = Readonly<{
  actorId: string;
  sessionId: string;
  requestedWorkspaceId: string | null;
  requestedProjectId: string | null;
}> & (
  | Readonly<{
      outcome: "allowed";
      workspaces: readonly Readonly<{ id: string; name: string; revision: number }>[];
      projects: readonly Readonly<{
        id: string;
        name: string;
        revision: number;
        associatedTeam: Readonly<{
          id: string;
          name: string;
          revision: number;
          actorIsMember: boolean | null;
        }> | null;
      }>[];
      productDirectory: Readonly<
        | { decision: "allowed"; products: readonly Readonly<{ id: string; name?: string; goal?: string; summary?: string }>[] }
        | { decision: "denied" | "unavailable"; products: null }
      > | null;
      perspectives: readonly (Readonly<{ perspective: string }> & (
        | Readonly<{ decision: "allowed"; posture: SurfacePostureBrowserCategory }>
        | Readonly<{ decision: "denied" | "unavailable"; posture: null }>
      ))[];
    }>
  | Readonly<{ outcome: "denied" | "unavailable" }>
);

export type AcceptedWorkspaceDeliveryContextBrowserProjection = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  perspective: string;
  projectId: string | null;
  // Omitted when undisclosed; null when the name is unavailable.
  projectName?: string | null;
  // People can retain a confirmed Team without a selected Sprint.
  teamId: string | null;
  sprint: Readonly<{
    id: string;
    projectId: string;
    teamId: string;
    name: string;
    // Omitted when undisclosed; null when the goal is unavailable.
    goal?: string | null;
    state: SprintLifecycleBrowserCategory;
    startDate: string;
    endDate: string;
  }> | null;
  interval: Readonly<{ startDate: string; endDate: string }> | null;
}>;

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

export type CanonicalWorkItemBrowserProjection = Readonly<{
  actorId: string;
  workspaceId: string;
  objectType: "initiative" | "epic" | "story" | "task";
  id: string;
  revision: number;
  deliveryScope?: Readonly<{ sessionId: string; projectId: string; sprintId: string }>;
  productId?: string;
  parentId?: string;
  workKey?: string;
  title?: string;
  description?: string;
  notes?: string;
  businessValue?: string;
  narrative?: string;
  acceptanceCriteria?: string;
  completionCriteria?: string;
  personaId?: string | null;
  personaChoicesControl?: ScopedControlAccessBrowserProjection;
  defaultProjectId?: string | null;
  productComplete?: boolean;
  epic?: Readonly<{ id: string; workKey?: string; title?: string }>;
  rank?: string | number | null;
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
  proposal?: Readonly<{
    proposalId: string;
    storyId: string;
    projectId: string;
    sprintId: string;
    revision: number;
    projectRevision?: number;
    sprintRevision?: number;
    eligible: boolean | null;
  }> | null;
  controls: readonly ScopedControlAccessBrowserProjection[];
  restrictions?: readonly Readonly<{
    action: string;
    field: string | null;
    relationship: string | null;
    restrictions: readonly string[];
  }>[];
}>;
// Optional fields remain omitted when undisclosed; a null Persona, Project or
// proposal is a disclosed absence. Content, estimates and execution require
// independent current controls; readable data alone does not authorize edits.

export type CurrentStoryProposalBrowserProjection = Readonly<{
  workspaceId: string;
  proposalId: string;
  storyId: string;
  projectId: string;
  sprintId: string;
  revision: number;
}>;

export type SprintPlanningSummaryBrowserProjection = Readonly<{
  actorId: string;
  workspaceId: string;
  projectId: string;
  sprintId: string;
  teamId: string;
  name: string;
  startDate: string;
  endDate: string;
  state: SprintLifecycleBrowserCategory;
  revision: number;
  pointCapacity: number | null;
  admittedTaskPoints: DerivedTaskPointTotalBrowserValue;
  provisionalPoints: number | null;
  unestimatedStoryCount: number;
  provisionalTotalComplete: boolean;
}>;

export type CanonicalDiscussionBrowserProjection = Readonly<{
  actorId: string;
  workspaceId: string;
  ownerType: "epic" | "task";
  ownerId: string;
  messages: readonly Readonly<{
    id: string;
    authorId: string;
    authorUsername: string | null;
    body: string;
    flag: "blocker" | "reassignment" | "review" | null;
    createdAtUtc: string;
  }>[];
  postingControl: ScopedControlAccessBrowserProjection | null;
}>;

export type AuthorizedSearchDestinationBrowserProjection = Readonly<{
  id: string;
  label: string | null;
  preview: string | null;
}> & (
  | Readonly<{ objectType: "product" | "project" | "user"; context: Readonly<Record<string, never>> }>
  | Readonly<{
      objectType: "initiative" | "epic" | "story" | "task";
      context: Readonly<{ productId: string; projectId?: never; sprintId?: never }>;
    }>
  | Readonly<{
      objectType: "story" | "task";
      context: Readonly<{ projectId: string; sprintId: string; productId?: never }>;
    }>
  | Readonly<{ objectType: "sprint"; context: Readonly<{ projectId: string }> }>
);
// Work context keys select exactly one protected Product or delivery read.
// The Sprint result's projectId identifies its protected Sprint read. Context
// disclosure does not authorize the destination operation.

export type ForYouDeliveryAttentionBrowserProjection = Readonly<{
  actorId: string;
  workspaceId: string;
  projectId: string | null;
  sprintId: string | null;
  assignedTaskIds: readonly string[];
  assignedTasks: readonly Readonly<{
    id: string;
    projectId: string;
    sprintId: string;
    sprintName: string | null;
    revision: number;
    workKey: string | null;
    title: string | null;
    workflowStatus: TaskWorkflowBrowserCategory | null;
    completionPercentage: number | null;
    blocked: boolean | null;
    reassignmentPending: boolean | null;
  }>[];
  messages: readonly Readonly<{
    type: "task" | "message" | "activity";
    taskId: string;
    sourceId: string;
    recordedAtUtc: string | null;
    flag: "blocker" | "reassignment" | "review" | null;
    body: string | null;
  }>[];
  messagesAvailable: boolean;
  burndownCharts: readonly Readonly<{
    projectId: string;
    sprintId: string;
    sprintName: string | null;
    available: boolean;
    samples: readonly Readonly<{
      recordedAtUtc: string;
      remainingTasks: number | null;
    }>[];
  }>[];
  burndownChartsAvailable: boolean;
  // The server returns at most 50 combined entries in recorded order.
}>;
// projectId and sprintId echo the requested filters (null when omitted); a
// Sprint filter requires a Project. assignedTaskIds is the distinct set in
// assignedTasks. Nullable details and message bodies are undisclosed or
// unavailable. False availability and null sample values are evidence gaps,
// not an empty feed, an empty chart set, or zero remaining Tasks.

export type PersonalBoardArrangementBrowserProjection = Readonly<{
  workspaceId: string;
  accountId: string;
  personalContext: string;
  collapsedColumns: readonly TaskWorkflowBrowserCategory[];
  confirmedRevision: number | null;
}>;

export interface ProductOwnerCandidateRuntimeReadModel {
  actorId: string;
  workspaceId: string;
  productId: string;
  candidates: readonly Readonly<{
    accountId: string;
    name: string;
    revision: number;
  }>[];
}
