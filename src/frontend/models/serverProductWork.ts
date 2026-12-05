import type {
  JsonValue,
  ProductHorizonServerCategory,
  TaskWorkflowServerCategory,
  WorkMessageFlagServerCategory,
} from "./serverCategories";

export type ProjectDeliveryAssociationServerRecord = Readonly<{
  id: string;
  workspace_id: string;
  product_id: string;
  team_id: string;
  project_key: string;
  name: string;
  revision: number;
}>;

export type EpicOrTaskDiscussionServerRecord = Readonly<{
  id: string;
  owner_type: "epic" | "task";
  owner_id: string;
  author_id: string;
  body: string;
  flag: WorkMessageFlagServerCategory | null;
  created_at_utc: string;
}>;
// Stories have no messages. A Review flag requires the current Review state.
// A blocker reason is optional; a handoff reason is nonblank.

export type InitiativePlanningLaneServerRecord = Readonly<{
  id: string;
  product_id: string;
  title: string;
  description: string;
  notes: string;
  rank: string | number | null;
  revision: number;
}>;

export type OwnedProductPlanningServerRecord = Readonly<{
  id: string;
  workspace_id: string;
  name: string;
  goal: string;
  summary: string;
  archived: boolean;
  owner_account_ids: readonly string[];
  revision: number;
}>;
// Owners must be eligible active members with the recognized responsibility.

export type TaskCompletionServerStateMachine = Readonly<{
  workflow_status: TaskWorkflowServerCategory;
  completion_percentage: number;
  completed: boolean;
}>;
// Percentage is between 0 and 100. Done, 100%, and completed are equivalent.
// Reopening requires a percentage below 100. Below 100, status and percentage
// are independent, subject to current authorization and workflow rules.

export type TaskDeliveryExecutionServerRecord = Readonly<{
  id: string;
  story_id: string;
  work_key: string;
  title: string;
  description: string;
  completion_criteria: string;
  story_points: number | null;
  execution: TaskCompletionServerStateMachine;
  owner_id: string | null;
  blocked: boolean;
  reassignment_pending: boolean;
  reassignment_original_owner_id: string | null;
  revision: number;
}>;
// A Task has one Story parent and no shared priority rank. During reassignment,
// owner_id is the recipient and the original owner is retained until response.

export type CanonicalWorkActivityServerRecord = Readonly<{
  id: string;
  object_type: "initiative" | "epic" | "story" | "task";
  object_id: string;
  actor_id: string;
  action: string;
  before: Record<string, JsonValue> | null;
  after: Record<string, JsonValue> | null;
  recorded_at_utc: string;
}>;

export type StoryPlanningIntentServerRecord = Readonly<{
  id: string;
  product_id: string;
  epic_id: string;
  default_project_id: string | null;
  persona_id: string | null;
  work_key: string;
  title: string;
  narrative: string;
  description: string;
  acceptance_criteria: string;
  horizon: ProductHorizonServerCategory;
  rank: string | number | null;
  product_complete: boolean;
  provisional_points: number | null;
  revision: number;
}>;
// Provisional points and product completion are not Task execution evidence.

export type ProductPersonaSelectionServerRecord = Readonly<{
  id: string;
  product_id: string;
  name: string;
  description: string;
  attributes: Record<string, JsonValue>;
  revision: number;
}>;

export type DeliveryTeamParticipationServerRecord = Readonly<{
  id: string;
  workspace_id: string;
  name: string;
  member_account_ids: readonly string[];
  revision: number;
}>;
// A Team may serve multiple Projects. Membership alone supplies no capability.

export type EpicPriorityPlacementServerRecord = Readonly<{
  id: string;
  product_id: string;
  initiative_id: string;
  default_project_id: string | null;
  work_key: string;
  title: string;
  description: string;
  business_value: string;
  horizon: ProductHorizonServerCategory;
  rank: string | number | null;
  revision: number;
}>;
