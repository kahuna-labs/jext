from __future__ import annotations

from dataclasses import dataclass

from .delivery_evidence import (
    FrozenSprintBaselineServerRecord,
    SprintLifecycleEvidenceServerRecord,
    SprintScopeChangeEvidenceServerRecord,
    TaskExecutionEvidenceServerRecord,
)
from .invalidation import CommittedInvalidationCueServerRecord
from .operations import RecoverableOperationOutcomeServerRecord
from .product import TaskDeliveryExecutionServerRecord
from .sprint import (
    CurrentStoryProposalServerRecord,
    SprintPlanningLifecycleServerRecord,
    SprintStoryMembershipServerRecord,
    SprintTaskMembershipServerRecord,
)
from .work_activity import (
    CanonicalWorkActivityServerRecord,
    EpicOrTaskDiscussionServerRecord,
)


@dataclass(frozen=True)
class CommittedSprintStartServerAggregate:
    sprint: SprintPlanningLifecycleServerRecord
    baseline: FrozenSprintBaselineServerRecord
    lifecycle_event: SprintLifecycleEvidenceServerRecord
    outcome: RecoverableOperationOutcomeServerRecord


@dataclass(frozen=True)
class MembershipProposalEffectServerValue:
    proposal_id: str
    former_sprint_id: str | None
    sprint_id: str | None
    revision: int


@dataclass(frozen=True)
class ClearedTaskAssignmentServerValue:
    task_id: str
    previous_owner_id: str
    task_revision: int


@dataclass(frozen=True)
class CommittedStoryMembershipChangeServerAggregate:
    story_membership: SprintStoryMembershipServerRecord
    task_memberships: tuple[SprintTaskMembershipServerRecord, ...]
    affected_proposal: CurrentStoryProposalServerRecord | None
    proposal_effect: MembershipProposalEffectServerValue | None
    cleared_assignments: tuple[ClearedTaskAssignmentServerValue, ...]
    scope_events: tuple[SprintScopeChangeEvidenceServerRecord, ...]
    cue: CommittedInvalidationCueServerRecord
    outcome: RecoverableOperationOutcomeServerRecord


@dataclass(frozen=True)
class CommittedTaskExecutionServerAggregate:
    task: TaskDeliveryExecutionServerRecord
    execution_event: TaskExecutionEvidenceServerRecord
    cue: CommittedInvalidationCueServerRecord
    outcome: RecoverableOperationOutcomeServerRecord


@dataclass(frozen=True)
class CommittedTaskBlockerServerAggregate:
    task: TaskDeliveryExecutionServerRecord
    blocker_message: EpicOrTaskDiscussionServerRecord
    activity: CanonicalWorkActivityServerRecord


@dataclass(frozen=True)
class CommittedTaskHandoffServerAggregate:
    task: TaskDeliveryExecutionServerRecord
    reassignment_message: EpicOrTaskDiscussionServerRecord
    activity: CanonicalWorkActivityServerRecord
    cue: CommittedInvalidationCueServerRecord
