from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Literal, TypeAlias

from pydantic import BaseModel, ConfigDict, Field, JsonValue
from typing_extensions import NotRequired, TypedDict

from backend.domain.categories import (
    AccessDecisionBrowserCategory,
    SprintLifecycleBrowserCategory,
    SurfacePostureBrowserCategory,
    TaskWorkflowBrowserCategory,
)


class _ProjectionModel(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")


class AuthenticatedSessionIdentityBrowserProjection(_ProjectionModel):
    accountId: str
    sessionId: str
    originatingAttemptId: str


class WorkspaceDiscoveryTransportQuery(TypedDict):
    # Only valid on the selected-workspace discovery route.
    projectId: NotRequired[str]


class _WorkspaceDiscoveryChoice(_ProjectionModel):
    id: str
    name: str
    revision: int


class _WorkspaceDiscoveryTeam(_ProjectionModel):
    id: str
    name: str
    revision: int
    actorIsMember: bool | None


class _WorkspaceDiscoveryProject(_ProjectionModel):
    id: str
    name: str
    revision: int
    # Null means the associated Team is not disclosed, not that it is absent.
    associatedTeam: _WorkspaceDiscoveryTeam | None


class _WorkspaceDiscoveryAllowedPerspective(_ProjectionModel):
    perspective: str
    decision: Literal["allowed"]
    posture: SurfacePostureBrowserCategory


class _WorkspaceDiscoveryUnavailablePerspective(_ProjectionModel):
    perspective: str
    decision: Literal["denied", "unavailable"]
    posture: None


class _WorkspaceProductChoice(TypedDict):
    id: str
    name: NotRequired[str]
    goal: NotRequired[str]
    summary: NotRequired[str]


class _WorkspaceProductDirectoryAllowed(_ProjectionModel):
    decision: Literal["allowed"]
    products: Sequence[_WorkspaceProductChoice]


class _WorkspaceProductDirectoryUnavailable(_ProjectionModel):
    decision: Literal["denied", "unavailable"]
    products: None


class _WorkspaceDiscoveryAllowed(_ProjectionModel):
    outcome: Literal["allowed"]
    actorId: str
    sessionId: str
    requestedWorkspaceId: str | None
    requestedProjectId: str | None
    workspaces: Sequence[_WorkspaceDiscoveryChoice]
    projects: Sequence[_WorkspaceDiscoveryProject]
    productDirectory: _WorkspaceProductDirectoryAllowed | _WorkspaceProductDirectoryUnavailable | None
    perspectives: Sequence[
        _WorkspaceDiscoveryAllowedPerspective | _WorkspaceDiscoveryUnavailablePerspective
    ]


class _WorkspaceDiscoveryNotAllowed(_ProjectionModel):
    outcome: Literal["denied", "unavailable"]
    actorId: str
    sessionId: str
    requestedWorkspaceId: str | None
    requestedProjectId: str | None


# Denied/unavailable responses contain no choices, relationships or postures.
WorkspaceDiscoveryTransportResponse: TypeAlias = (
    _WorkspaceDiscoveryAllowed | _WorkspaceDiscoveryNotAllowed
)


class DerivedTaskPointTotalBrowserValue(_ProjectionModel):
    points: int | float | None
    unestimatedTaskCount: int | float
    complete: bool


class TimelineProgressBrowserValue(_ProjectionModel):
    # Current admitted, non-removed Tasks across the full Sprint or Story;
    # each Task contributes equally, irrespective of its point estimate.
    # percentage = completionPercentageSum / taskCount, in percent (0..100);
    # doneTaskCount counts Tasks whose current completed flag is true.
    # Empty scope: complete=True, counts and sum zero, percentage=None.
    # Missing/undisclosed membership or completion: complete=False and
    # percentage=None; a count or sum that is not known is also None.
    completionPercentageSum: int | float | None
    taskCount: int | None
    doneTaskCount: int | None
    percentage: int | float | None
    complete: bool


class ScopedControlAccessBrowserProjection(_ProjectionModel):
    actorId: str
    workspaceId: str
    resourceId: str
    action: str
    field: str | None
    relationship: str | None
    decision: AccessDecisionBrowserCategory
    resourceRevision: int | float | None
    workflowRevision: int | float | None
    permittedWorkflowDestinations: Sequence[TaskWorkflowBrowserCategory]


class SprintPlanningSummaryBrowserProjection(_ProjectionModel):
    actorId: str
    workspaceId: str
    projectId: str
    sprintId: str
    teamId: str
    name: str
    startDate: str
    endDate: str
    state: SprintLifecycleBrowserCategory
    revision: int | float
    pointCapacity: int | float | None
    admittedTaskPoints: DerivedTaskPointTotalBrowserValue
    provisionalPoints: int | float | None
    unestimatedStoryCount: int | float
    provisionalTotalComplete: bool


class _CanonicalDiscussionMessage(_ProjectionModel):
    id: str
    authorId: str
    # Null means the author's username is not disclosed or unavailable.
    authorUsername: str | None
    body: str
    flag: Literal["blocker", "reassignment", "review"] | None
    createdAtUtc: str


class CanonicalDiscussionBrowserProjection(_ProjectionModel):
    actorId: str
    workspaceId: str
    ownerType: Literal["epic", "task"]
    ownerId: str
    messages: Sequence[_CanonicalDiscussionMessage]
    # Evaluated separately from disclosure; null means no current decision.
    postingControl: ScopedControlAccessBrowserProjection | None


class AuthorizedSearchDestinationBrowserProjection(_ProjectionModel):
    objectType: Literal[
        "product", "initiative", "epic", "story",
        "task", "project", "sprint", "user",
    ]
    id: str
    label: str | None
    preview: str | None
    context: Mapping[str, JsonValue]


class _ForYouAttentionMessage(_ProjectionModel):
    # One ordered stream of task attention, discussion messages and activity.
    type: Literal["task", "message", "activity"]
    taskId: str
    sourceId: str
    recordedAtUtc: str | None
    flag: Literal["blocker", "reassignment", "review"] | None
    body: str | None


class _ForYouAssignedTask(_ProjectionModel):
    id: str
    projectId: str
    sprintId: str
    sprintName: str | None
    revision: int
    workKey: str | None
    title: str | None
    workflowStatus: TaskWorkflowBrowserCategory | None
    completionPercentage: int | float | None
    blocked: bool | None
    reassignmentPending: bool | None


class _ForYouBurndownSample(_ProjectionModel):
    recordedAtUtc: str
    # Incomplete Tasks, not points; null indicates a gap in the evidence.
    remainingTasks: int | None


class _ForYouBurndownChart(_ProjectionModel):
    projectId: str
    sprintId: str
    sprintName: str | None
    available: bool
    samples: Sequence[_ForYouBurndownSample]


class ForYouDeliveryAttentionTransportQuery(TypedDict):
    projectId: NotRequired[str]
    sprintId: NotRequired[str]


class ForYouDeliveryAttentionBrowserProjection(_ProjectionModel):
    actorId: str
    workspaceId: str
    projectId: str | None
    sprintId: str | None
    assignedTaskIds: Sequence[str]
    assignedTasks: Sequence[_ForYouAssignedTask]
    messages: Sequence[_ForYouAttentionMessage] = Field(max_length=50)
    messagesAvailable: bool
    burndownCharts: Sequence[_ForYouBurndownChart]
    burndownChartsAvailable: bool


class PersonalBoardArrangementBrowserProjection(_ProjectionModel):
    workspaceId: str
    accountId: str
    personalContext: str
    collapsedColumns: Sequence[TaskWorkflowBrowserCategory]
    confirmedRevision: int | float | None


class _ProductOwnerCandidate(_ProjectionModel):
    accountId: str
    name: str
    revision: int | float


class ProductOwnerCandidateRuntimeReadModel(_ProjectionModel):
    actorId: str
    workspaceId: str
    productId: str
    candidates: Sequence[_ProductOwnerCandidate]
