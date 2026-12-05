from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from backend.domain.categories import (
    SprintLifecycleServerCategory,
    TaskWorkflowServerCategory,
)


@dataclass(frozen=True)
class SprintLifecycleServerStateMachine:
    state: SprintLifecycleServerCategory

    LEGAL_TRANSITIONS: ClassVar[
        tuple[
            tuple[SprintLifecycleServerCategory, SprintLifecycleServerCategory],
            ...,
        ]
    ] = (
        (SprintLifecycleServerCategory.DRAFT, SprintLifecycleServerCategory.PLANNED),
        (SprintLifecycleServerCategory.PLANNED, SprintLifecycleServerCategory.ACTIVE),
        (SprintLifecycleServerCategory.ACTIVE, SprintLifecycleServerCategory.COMPLETED),
        (SprintLifecycleServerCategory.DRAFT, SprintLifecycleServerCategory.CANCELLED),
        (SprintLifecycleServerCategory.PLANNED, SprintLifecycleServerCategory.CANCELLED),
        (SprintLifecycleServerCategory.ACTIVE, SprintLifecycleServerCategory.CANCELLED),
    )
    # Each transition also requires its current capability and revision.
    # Start additionally requires admitted estimated Tasks with eligible owners.


@dataclass(frozen=True)
class TaskCompletionServerStateMachine:
    workflow_status: TaskWorkflowServerCategory
    completion_percentage: float
    completed: bool

    # 0 <= percentage <= 100.
    # DONE, percentage == 100, and completed are equivalent.
    # Reopening requires percentage < 100. Below 100, status and percentage
    # are independent, subject to current authorization and workflow rules.
