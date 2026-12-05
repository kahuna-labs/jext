import type {
  CanonicalWorkActivityServerRecord,
  EpicOrTaskDiscussionServerRecord,
  TaskDeliveryExecutionServerRecord,
} from "./serverProductWork";
import type {
  CurrentStoryProposalServerRecord,
  FrozenSprintBaselineServerRecord,
  SprintLifecycleEvidenceServerRecord,
  SprintPlanningLifecycleServerRecord,
  SprintScopeChangeEvidenceServerRecord,
  SprintStoryMembershipServerRecord,
  SprintTaskMembershipServerRecord,
} from "./serverSprintEvidence";
import type {
  CommittedInvalidationCueServerRecord,
  RecoverableOperationOutcomeServerRecord,
} from "./serverOperations";

// State, event, baseline and outcome commit or roll back together.
export type CommittedSprintStartServerAggregate = Readonly<{
  sprint: SprintPlanningLifecycleServerRecord;
  baseline: FrozenSprintBaselineServerRecord;
  lifecycle_event: SprintLifecycleEvidenceServerRecord;
  outcome: RecoverableOperationOutcomeServerRecord;
}>;

// Membership effects, evidence, cue and outcome are transactional;
// the existing frozen baseline is not rewritten.
export type CommittedStoryMembershipChangeServerAggregate = Readonly<{
  story_membership: SprintStoryMembershipServerRecord;
  task_memberships: readonly SprintTaskMembershipServerRecord[];
  affected_proposal: CurrentStoryProposalServerRecord | null;
  scope_events: readonly SprintScopeChangeEvidenceServerRecord[];
  cue: CommittedInvalidationCueServerRecord;
  outcome: RecoverableOperationOutcomeServerRecord;
}>;

// The Task is blocked and the Task-owned message is flagged blocker.
// Resolving later preserves the historical message.
export type CommittedTaskBlockerServerAggregate = Readonly<{
  task: TaskDeliveryExecutionServerRecord;
  blocker_message: EpicOrTaskDiscussionServerRecord;
  activity: CanonicalWorkActivityServerRecord;
}>;

// Ownership, pending fields, reason message, activity and cue commit together.
export type CommittedTaskHandoffServerAggregate = Readonly<{
  task: TaskDeliveryExecutionServerRecord;
  reassignment_message: EpicOrTaskDiscussionServerRecord;
  activity: CanonicalWorkActivityServerRecord;
  cue: CommittedInvalidationCueServerRecord;
}>;
