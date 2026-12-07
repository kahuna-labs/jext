from __future__ import annotations

from enum import Enum
from typing import Literal, TypeAlias


class SprintLifecycleServerCategory(str, Enum):
    DRAFT = "draft"
    PLANNED = "planned"
    ACTIVE = "active"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class TaskWorkflowServerCategory(str, Enum):
    BACKLOG = "backlog"
    IN_PROGRESS = "in_progress"
    REVIEW = "review"
    DONE = "done"


class ProductHorizonServerCategory(str, Enum):
    NOW = "now"
    NEXT = "next"
    LATER = "later"
    DONE = "done"


class WorkMessageFlagServerCategory(str, Enum):
    BLOCKER = "blocker"
    REASSIGNMENT = "reassignment"
    REVIEW = "review"


class AccessDecisionServerCategory(str, Enum):
    ALLOWED = "allowed"
    DENIED = "denied"
    UNAVAILABLE = "unavailable"


SprintLifecycleBrowserCategory: TypeAlias = Literal[
    "draft", "planned", "active", "completed", "cancelled"
]

TaskWorkflowBrowserCategory: TypeAlias = Literal[
    "backlog", "in_progress", "review", "done"
]

ProductHorizonBrowserCategory: TypeAlias = Literal[
    "now", "next", "later", "done"
]

AccessDecisionBrowserCategory: TypeAlias = Literal[
    "allowed", "denied", "unavailable"
]

SurfacePostureBrowserCategory: TypeAlias = Literal[
    "HIDDEN", "READ_ONLY", "FULL_ACCESS"
]
