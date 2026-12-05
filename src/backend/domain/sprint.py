from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from .state_machines import SprintLifecycleServerStateMachine

__all__ = [
    "CurrentStoryProposalServerRecord",
    "SprintTaskMembershipServerRecord",
    "SprintStoryMembershipServerRecord",
    "SprintPlanningLifecycleServerRecord",
]


@dataclass(frozen=True)
class SprintPlanningLifecycleServerRecord:
    id: str
    workspace_id: str
    project_id: str
    team_id: str
    name: str
    goal: str
    start_date: date
    end_date: date
    story_point_capacity: float
    lifecycle: SprintLifecycleServerStateMachine
    revision: int
    # Capacity initially defaults to 30, is advisory, and is not hours.
    # The Team is inherited from the Project association at creation.


@dataclass(frozen=True)
class CurrentStoryProposalServerRecord:
    proposal_id: str
    story_id: str
    sprint_id: str
    proposed_by: str
    proposed_at_utc: datetime
    revision: int
    # At most one current proposal per Story; proposal is not admission.


@dataclass(frozen=True)
class SprintStoryMembershipServerRecord:
    sprint_id: str
    story_id: str
    admitted_at_utc: datetime
    removed_at_utc: datetime | None
    revision: int
    # Identity is (sprint_id, story_id); removal preserves history.


@dataclass(frozen=True)
class SprintTaskMembershipServerRecord:
    sprint_id: str
    task_id: str
    story_id: str
    admitted_at_utc: datetime
    removed_at_utc: datetime | None
    revision: int
    # Identity is (sprint_id, task_id); the Task belongs to the admitted Story.
