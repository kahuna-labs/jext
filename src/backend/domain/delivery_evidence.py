from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal, TypeAlias, get_args

from .categories import SprintLifecycleServerCategory, TaskWorkflowServerCategory


@dataclass(frozen=True)
class FrozenTaskCommitmentServerValue:
    task_id: str
    story_points: float
    owner_id: str


@dataclass(frozen=True)
class FrozenSprintBaselineServerRecord:
    id: str
    sprint_id: str
    captured_at_utc: datetime
    tasks: tuple[FrozenTaskCommitmentServerValue, ...]


@dataclass(frozen=True)
class SprintLifecycleEvidenceServerRecord:
    """A draft may omit its ID; persistence returns the stored ID."""

    sprint_id: str
    previous_state: SprintLifecycleServerCategory
    new_state: SprintLifecycleServerCategory
    actor_id: str
    recorded_at_utc: datetime
    id: str | None = None


SprintScopeEventKind: TypeAlias = Literal[
    "story_admitted",
    "story_removed",
    "task_admitted",
    "task_removed",
    "task_estimate_changed",
]


@dataclass(frozen=True)
class SprintScopeChangeEvidenceServerRecord:
    """One affected work item, with points distinct from membership.

    Story events change only Story membership. Task admission/removal changes
    Task membership and uses new/previous points respectively. An estimate
    change leaves membership unchanged and uses both point fields. A null
    estimate is unknown, not zero; no event changes the frozen baseline.
    Task events can also carry their parent Story ID as context.
    """

    sprint_id: str
    event_kind: SprintScopeEventKind
    story_id: str | None
    task_id: str | None
    previous_points: float | None
    new_points: float | None
    actor_id: str
    recorded_at_utc: datetime
    id: str | None = None

    def __post_init__(self) -> None:
        if self.event_kind not in get_args(SprintScopeEventKind):
            raise ValueError("Unknown Sprint scope event kind")
        if self.event_kind in ("story_admitted", "story_removed"):
            if not self.story_id:
                raise ValueError("Story scope evidence requires a Story ID")
        elif not self.task_id:
            raise ValueError("Task scope evidence requires a Task ID")


@dataclass(frozen=True)
class TaskExecutionEvidenceServerRecord:
    """A draft may omit its ID; persistence returns the stored ID."""

    sprint_id: str
    task_id: str
    previous_workflow_status: TaskWorkflowServerCategory | None
    new_workflow_status: TaskWorkflowServerCategory | None
    previous_percentage: float | None
    new_percentage: float | None
    previous_completed: bool | None
    new_completed: bool | None
    actor_id: str
    recorded_at_utc: datetime
    id: str | None = None


DeliveryEvidenceEvent: TypeAlias = (
    SprintLifecycleEvidenceServerRecord
    | SprintScopeChangeEvidenceServerRecord
    | TaskExecutionEvidenceServerRecord
)


def evidence_event_order_key(event: DeliveryEvidenceEvent) -> tuple[datetime, str]:
    """Use UTC time then stored ID as the common, inclusive cutoff order.

    ID ordering resolves timestamp ties deterministically; it does not claim
    that equal-time events occurred in the order of their UUIDs.
    """

    if event.id is None or not event.id:
        raise ValueError("Recorded evidence requires a stored event ID")
    if event.recorded_at_utc.utcoffset() is None:
        raise ValueError("Recorded evidence time must be timezone-aware")
    return event.recorded_at_utc.astimezone(timezone.utc), event.id


@dataclass(frozen=True)
class SprintReportingEvidence:
    sprint_id: str
    baseline: FrozenSprintBaselineServerRecord | None
    lifecycle_events: tuple[SprintLifecycleEvidenceServerRecord, ...]
    scope_events: tuple[SprintScopeChangeEvidenceServerRecord, ...]
    execution_events: tuple[TaskExecutionEvidenceServerRecord, ...]
    baseline_complete: bool
    events_complete: bool

    def events(self) -> tuple[DeliveryEvidenceEvent, ...]:
        return (*self.lifecycle_events, *self.scope_events, *self.execution_events)


@dataclass(frozen=True)
class ReportingEvidenceSnapshot:
    """Per-Sprint authorized evidence; missing data stays explicitly incomplete.

    Readers must apply current disclosure before constructing this snapshot.
    Stored event IDs must be unique across all three event tables in the
    snapshot, otherwise a recorded-event cutoff would be ambiguous.
    """

    sprints: tuple[SprintReportingEvidence, ...]

    def __post_init__(self) -> None:
        sprint_ids: set[str] = set()
        event_ids: set[str] = set()
        for sprint in self.sprints:
            if sprint.sprint_id in sprint_ids:
                raise ValueError("Duplicate Sprint evidence")
            sprint_ids.add(sprint.sprint_id)
            if (
                sprint.baseline is not None
                and sprint.baseline.sprint_id != sprint.sprint_id
            ):
                raise ValueError("Baseline belongs to a different Sprint")
            for event in sprint.events():
                if event.sprint_id != sprint.sprint_id:
                    raise ValueError("Event belongs to a different Sprint")
                _, event_id = evidence_event_order_key(event)
                if event_id in event_ids:
                    raise ValueError("Ambiguous recorded event ID")
                event_ids.add(event_id)

    def ordered_events(self) -> tuple[DeliveryEvidenceEvent, ...]:
        events = (event for sprint in self.sprints for event in sprint.events())
        return tuple(sorted(events, key=evidence_event_order_key))

    def events_through_recorded_event(
        self, event_id: str
    ) -> tuple[DeliveryEvidenceEvent, ...]:
        """Include the selected authorized event and all preceding events."""

        events = self.ordered_events()
        for index, event in enumerate(events):
            if event.id == event_id:
                return events[: index + 1]
        raise ValueError("Recorded event is absent from authorized evidence")


ReportEvidenceRead: TypeAlias = ReportingEvidenceSnapshot
