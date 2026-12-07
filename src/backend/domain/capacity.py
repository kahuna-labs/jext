from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from math import isfinite
from typing import Literal

from backend.domain.participation import ProjectDeliveryAssociationServerRecord


def weekly_available_hours(
    default_weekly_hours: float | None, override_percentage: float | None
) -> float | None:
    """Apply a dated availability percentage to the member's weekly default.

    An absent override uses that default; an absent or invalid default cannot
    establish a weekly pool. This says nothing about its distribution over days.
    """
    if (
        default_weekly_hours is None
        or not isfinite(default_weekly_hours)
        or default_weekly_hours < 0
    ):
        return None
    if override_percentage is None:
        return default_weekly_hours
    if not isfinite(override_percentage) or not 0 <= override_percentage <= 100:
        return None
    return default_weekly_hours * (override_percentage / 100)


@dataclass(frozen=True)
class MemberAvailabilityOverrideServerRecord:
    id: str
    workspace_id: str
    account_id: str
    start_date: date
    end_date: date
    availability_percentage: float
    revision: int
    # Inclusive periods for the same member do not overlap; percentage is 0–100.


@dataclass(frozen=True)
class AvailabilityChange:
    kind: Literal["create", "update", "delete"]
    workspace_id: str
    account_id: str
    period_id: str
    expected_revision: int | None
    record: MemberAvailabilityOverrideServerRecord | None

    def __post_init__(self) -> None:
        if self.kind not in ("create", "update", "delete"):
            raise ValueError("Unknown availability change")
        if (self.kind == "create") != (self.expected_revision is None):
            raise ValueError("Only availability creation omits the expected revision")
        if self.expected_revision is not None and self.expected_revision < 0:
            raise ValueError("Expected availability revision must be nonnegative")
        if (self.kind == "delete") != (self.record is None):
            raise ValueError("Only availability deletion omits the intended record")
        if self.record is not None and (
            self.record.id != self.period_id
            or self.record.workspace_id != self.workspace_id
            or self.record.account_id != self.account_id
        ):
            raise ValueError("Availability identity does not match its change scope")


@dataclass(frozen=True)
class AvailabilityChangeResult:
    # Deletion returns its snapshot; update retains the old interval too.
    record: MemberAvailabilityOverrideServerRecord
    deleted: bool
    previous: MemberAvailabilityOverrideServerRecord | None

    @property
    def old_interval(self) -> tuple[date, date] | None:
        if self.previous is None:
            return None
        return self.previous.start_date, self.previous.end_date

    @property
    def new_interval(self) -> tuple[date, date] | None:
        if self.deleted:
            return None
        return self.record.start_date, self.record.end_date

    @property
    def affected_start(self) -> date:
        return min(
            interval[0]
            for interval in (self.old_interval, self.new_interval)
            if interval is not None
        )

    @property
    def affected_end(self) -> date:
        return max(
            interval[1]
            for interval in (self.old_interval, self.new_interval)
            if interval is not None
        )


@dataclass(frozen=True)
class TeamProjectDefaultScope:
    workspace_id: str
    team_id: str
    project_id: str
    start_date: date
    end_date: date


@dataclass(frozen=True)
class PersonWorkAllocationServerRecord:
    id: str
    workspace_id: str
    account_id: str
    project_id: str
    start_date: date
    end_date: date
    weekly_rate_unit: Literal["hours_per_week", "percentage"]
    weekly_rate_value: float
    work_type: Literal["epic", "story", "task"] | None
    work_id: str | None
    revision: int
    # Writes cover whole Monday–Sunday weeks; same-person/Project intervals
    # do not overlap. Ordinary edits retain the member.
    # A person allocation replaces the Team–Project default for that person,
    # Project and interval; it is not added to that default. Attribution between
    # competing Team claims remains unresolved rather than multiplying the pool.

    @property
    def is_override(self) -> Literal[True]:
        # Only person-specific overrides are stored in work_allocations.
        return True

    def default_scope(
        self, association: ProjectDeliveryAssociationServerRecord
    ) -> TeamProjectDefaultScope | None:
        """Identify the effective defaults without pinning a historical row."""
        if (
            association.workspace_id != self.workspace_id
            or association.id != self.project_id
        ):
            return None
        return TeamProjectDefaultScope(
            workspace_id=self.workspace_id,
            team_id=association.team_id,
            project_id=self.project_id,
            start_date=self.start_date,
            end_date=self.end_date,
        )


@dataclass(frozen=True)
class AllocationChange:
    kind: Literal["create", "update", "delete"]
    workspace_id: str
    team_id: str
    allocation_id: str
    expected_revision: int | None
    record: PersonWorkAllocationServerRecord | None

    def __post_init__(self) -> None:
        if self.kind not in ("create", "update", "delete"):
            raise ValueError("Unknown allocation change")
        if (self.kind == "create") != (self.expected_revision is None):
            raise ValueError("Only allocation creation omits the expected revision")
        if self.expected_revision is not None and self.expected_revision < 0:
            raise ValueError("Expected allocation revision must be nonnegative")
        if (self.kind == "delete") != (self.record is None):
            raise ValueError("Only allocation deletion omits the intended record")
        if self.record is not None and (
            self.record.id != self.allocation_id
            or self.record.workspace_id != self.workspace_id
        ):
            raise ValueError("Allocation identity does not match its change scope")


@dataclass(frozen=True)
class AllocationChangeResult:
    # For deletion, record is the deleted snapshot; for writes it is the saved
    # record. Previous supplies the old affected scope for update/deletion.
    record: PersonWorkAllocationServerRecord
    deleted: bool
    previous: PersonWorkAllocationServerRecord | None


@dataclass(frozen=True)
class AllocationReadScope:
    workspace_id: str
    team_id: str
    allocation_id: str
    start_date: date
    end_date: date

    def __post_init__(self) -> None:
        if self.end_date < self.start_date:
            raise ValueError("Allocation read interval is invalid")


@dataclass(frozen=True)
class AllocationChoiceReadScope:
    # The actor is carried for correlation; disclosure is decided by the caller.
    actor_id: str
    workspace_id: str
    team_id: str
    start_date: date
    end_date: date
    allocation_id: str | None = None

    def __post_init__(self) -> None:
        identifiers = (self.actor_id, self.workspace_id, self.team_id)
        if any(not value or value != value.strip() for value in identifiers):
            raise ValueError("Invalid allocation choice scope")
        if self.allocation_id is not None and (
            not self.allocation_id or self.allocation_id != self.allocation_id.strip()
        ):
            raise ValueError("Invalid selected allocation")
        if self.end_date < self.start_date:
            raise ValueError("Allocation choice interval is invalid")


@dataclass(frozen=True)
class AllocationMemberChoice:
    account_id: str
    name: str


@dataclass(frozen=True)
class AllocationProjectChoice:
    project_id: str
    name: str
    product_id: str


@dataclass(frozen=True)
class AllocationWorkChoice:
    type: Literal["epic", "story", "task"]
    id: str
    label: str
    product_id: str
    project_ids: tuple[str, ...]


@dataclass(frozen=True)
class AllocationChoices:
    members: tuple[AllocationMemberChoice, ...]
    projects: tuple[AllocationProjectChoice, ...]
    work: tuple[AllocationWorkChoice, ...]
    selected_allocation: PersonWorkAllocationServerRecord | None


@dataclass(frozen=True)
class AvailabilityReadScope:
    workspace_id: str
    account_id: str
    start_date: date
    end_date: date

    def __post_init__(self) -> None:
        if self.end_date < self.start_date:
            raise ValueError("Availability read interval is invalid")


@dataclass(frozen=True)
class CapacityInputReadScope:
    workspace_id: str
    team_id: str
    start_date: date
    end_date: date
    project_id: str | None = None

    def __post_init__(self) -> None:
        if self.end_date < self.start_date:
            raise ValueError("Capacity input interval is invalid")


@dataclass(frozen=True)
class EffectiveTeamProjectSharesServerAggregate:
    team_id: str
    shares: tuple[EffectiveTeamProjectShareServerValue, ...]
    # For each applicable effective period the Team's share set totals 100%.


@dataclass(frozen=True)
class TeamShareReadScope:
    workspace_id: str
    team_id: str
    valid_from: date
    valid_to: date | None
    project_id: str | None = None

    def __post_init__(self) -> None:
        if self.valid_to is not None and self.valid_to < self.valid_from:
            raise ValueError("Share read interval is invalid")


@dataclass(frozen=True)
class EffectiveTeamProjectShareServerValue:
    project_id: str
    percentage: float
    valid_from: date
    valid_to: date | None
    revision: int


@dataclass(frozen=True)
class CapacityInputs:
    shares: tuple[EffectiveTeamProjectSharesServerAggregate, ...]
    overrides: tuple[MemberAvailabilityOverrideServerRecord, ...]
    allocations: tuple[PersonWorkAllocationServerRecord, ...]


def select_effective_project_allocation(
    *,
    effective_date: date,
    team_claim_count: int,
    default: EffectiveTeamProjectShareServerValue | None,
    override: PersonWorkAllocationServerRecord | None,
) -> EffectiveTeamProjectShareServerValue | PersonWorkAllocationServerRecord | None:
    """Select a scoped rate without assigning an ambiguous person's pool.

    The caller supplies the associated Team's confirmed default, validates the
    complete share set, and supplies the member's applicable Project override.
    A missing default or competing Team claims remains unresolved.
    """
    if team_claim_count != 1 or default is None:
        return None
    if (
        default.valid_from > effective_date
        or (default.valid_to is not None and default.valid_to < effective_date)
        or not isfinite(default.percentage)
        or not 0 <= default.percentage <= 100
    ):
        return None
    if override is None:
        return default
    if (
        override.project_id != default.project_id
        or not override.start_date <= effective_date <= override.end_date
        or override.weekly_rate_unit not in ("hours_per_week", "percentage")
        or not isfinite(override.weekly_rate_value)
        or override.weekly_rate_value < 0
    ):
        return None
    return override


@dataclass(frozen=True)
class ExpectedTeamProjectShareRevision:
    # The Team is supplied by the replacement command; this is the rest of
    # the existing row's (team_id, project_id, valid_from) identity.
    project_id: str
    valid_from: date
    revision: int


@dataclass(frozen=True)
class TeamProjectShareInput:
    project_id: str
    percentage: float


@dataclass(frozen=True)
class TeamProjectSharesReplacement:
    """Replace the complete Team share set over one inclusive interval.

    expected_revisions covers every existing row intersecting the interval,
    including removed Projects and rows beginning before the interval. The
    persisted aggregate is a read/result value, not a mutation precondition.
    """

    team_id: str
    valid_from: date
    valid_to: date | None
    shares: tuple[TeamProjectShareInput, ...]
    expected_revisions: tuple[ExpectedTeamProjectShareRevision, ...]

    def __post_init__(self) -> None:
        if self.valid_to is not None and self.valid_to < self.valid_from:
            raise ValueError("Share replacement interval is invalid")
        project_ids = [share.project_id for share in self.shares]
        if not project_ids or len(set(project_ids)) != len(project_ids):
            raise ValueError("A replacement requires one share per Project")
        percentages = [Decimal(str(share.percentage)) for share in self.shares]
        if any(not value.is_finite() or not 0 <= value <= 100 for value in percentages):
            raise ValueError("Share percentages must be between 0 and 100")
        if sum(percentages, Decimal(0)) != Decimal(100):
            raise ValueError("The replacement share set must total 100 percent")
        identities = [
            (item.project_id, item.valid_from) for item in self.expected_revisions
        ]
        if len(set(identities)) != len(identities) or any(
            item.revision < 0 for item in self.expected_revisions
        ):
            raise ValueError(
                "Expected share revisions must identify distinct existing rows"
            )
