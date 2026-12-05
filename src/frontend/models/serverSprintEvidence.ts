import type {
  SprintLifecycleServerCategory,
  TaskWorkflowServerCategory,
} from "./serverCategories";

export class SprintLifecycleServerStateMachine {
  static readonly LEGAL_TRANSITIONS = [
    ["draft", "planned"],
    ["planned", "active"],
    ["active", "completed"],
    ["draft", "cancelled"],
    ["planned", "cancelled"],
    ["active", "cancelled"],
  ] as const;

  constructor(public readonly state: SprintLifecycleServerCategory) {}
}

export interface SprintStoryMembershipServerRecord {
  readonly sprint_id: string;
  readonly story_id: string;
  readonly admitted_at_utc: string;
  readonly removed_at_utc: string | null;
  readonly revision: number;
}

export interface FrozenTaskCommitmentServerValue {
  readonly task_id: string;
  readonly story_points: number;
  readonly owner_id: string;
}

export interface FrozenSprintBaselineServerRecord {
  readonly id: string;
  readonly sprint_id: string;
  readonly captured_at_utc: string;
  readonly tasks: readonly FrozenTaskCommitmentServerValue[];
}

export type SprintScopeEventKind =
  | "story_admitted"
  | "story_removed"
  | "task_admitted"
  | "task_removed"
  | "task_estimate_changed";

// Browser evidence represents persisted events. Server-side drafts can omit
// an ID, but persistence assigns one before returning a recorded event.
// The report's eventId names this ID and recordedAtUtc names its timestamp;
// only the server's authorized evidence snapshot can resolve that identity.
export interface RecordedEventIdentity {
  readonly id: string;
  readonly recorded_at_utc: string;
}

export interface SprintScopeChangeEvidenceServerRecord extends RecordedEventIdentity {
  readonly sprint_id: string;
  readonly event_kind: SprintScopeEventKind;
  readonly story_id: string | null;
  readonly task_id: string | null;
  readonly previous_points: number | null;
  readonly new_points: number | null;
  readonly actor_id: string;
}

export interface CurrentStoryProposalServerRecord {
  readonly proposal_id: string;
  readonly story_id: string;
  readonly sprint_id: string;
  readonly proposed_by: string;
  readonly proposed_at_utc: string;
  readonly revision: number;
}

export interface TaskExecutionEvidenceServerRecord extends RecordedEventIdentity {
  readonly sprint_id: string;
  readonly task_id: string;
  readonly previous_workflow_status: TaskWorkflowServerCategory | null;
  readonly new_workflow_status: TaskWorkflowServerCategory | null;
  readonly previous_percentage: number | null;
  readonly new_percentage: number | null;
  readonly previous_completed: boolean | null;
  readonly new_completed: boolean | null;
  readonly actor_id: string;
}

export interface SprintLifecycleEvidenceServerRecord extends RecordedEventIdentity {
  readonly sprint_id: string;
  readonly previous_state: SprintLifecycleServerCategory;
  readonly new_state: SprintLifecycleServerCategory;
  readonly actor_id: string;
}

export interface SprintTaskMembershipServerRecord {
  readonly sprint_id: string;
  readonly task_id: string;
  readonly story_id: string;
  readonly admitted_at_utc: string;
  readonly removed_at_utc: string | null;
  readonly revision: number;
}

export interface SprintPlanningLifecycleServerRecord {
  readonly id: string;
  readonly workspace_id: string;
  readonly project_id: string;
  readonly team_id: string;
  readonly name: string;
  readonly goal: string;
  readonly start_date: string;
  readonly end_date: string;
  readonly story_point_capacity: number;
  readonly lifecycle: SprintLifecycleServerStateMachine;
  readonly revision: number;
}
