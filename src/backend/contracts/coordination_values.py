from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Mapping, Sequence, TypeAlias

from typing_extensions import NotRequired, ReadOnly, TypedDict

from backend.contracts.json_values import BrowserJsonValue
from backend.domain.categories import TaskWorkflowBrowserCategory


class _ExpectedRevision(TypedDict):
    resourceType: ReadOnly[str]
    resourceId: ReadOnly[str]
    revision: ReadOnly[float]


class RecoverableCommandScope(TypedDict):
    """Wire identity: actor comes from admission and workspace from the path.

    Project, Sprint, Task and security-review IDs are present exactly when
    their respective path parameters are present. The proposal route has only
    actor/workspace in scope; its source and destination belong in intent and
    must be independently authorized by the proposal controller.
    """

    actorId: ReadOnly[str]
    workspaceId: ReadOnly[str]
    projectId: NotRequired[ReadOnly[str]]
    sprintId: NotRequired[ReadOnly[str]]
    taskId: NotRequired[ReadOnly[str]]
    reviewId: NotRequired[ReadOnly[str]]


class TaskExecutionScope(TypedDict):
    actorId: ReadOnly[str]
    workspaceId: ReadOnly[str]
    projectId: ReadOnly[str]
    sprintId: ReadOnly[str]
    taskId: ReadOnly[str]


class TaskExecutionIntent(TypedDict, total=False):
    """At least one field is required; omission preserves its current value.

    Neither field accepts null. The controller checks the two fields together
    against the completion state machine and independent field decisions.
    """

    workflowStatus: ReadOnly[TaskWorkflowBrowserCategory]
    completionPercentage: ReadOnly[float]


class TaskExecutionExpectedRevision(TypedDict):
    # ``task`` uses scope.taskId; ``project_workflow`` uses scope.projectId.
    resourceType: ReadOnly[Literal["task", "project_workflow"]]
    resourceId: ReadOnly[str]
    revision: ReadOnly[int]


class TaskExecutionCommandEnvelope(TypedDict):
    """Exactly one Task and one Project-workflow revision are required."""

    version: ReadOnly[Literal[1]]
    operationKind: ReadOnly[Literal["task.execution"]]
    scope: ReadOnly[TaskExecutionScope]
    intent: ReadOnly[TaskExecutionIntent]
    expectedRevisions: ReadOnly[Sequence[TaskExecutionExpectedRevision]]


class WorkspaceCommandScope(TypedDict):
    actorId: ReadOnly[str]
    workspaceId: ReadOnly[str]


class ProposalExpectedRevision(TypedDict):
    """Expected revisions for the records identified by intent.

    Create requires the Story and destination Sprint. Move also requires the
    former proposal; removal requires the Story and former proposal. Epic
    handoff requires the Epic, destination Sprint, every affected Story and
    each non-null former proposal. ``story_proposal`` uses the proposal ID,
    not its Story ID. Revisions must agree with affectedStories snapshots.
    """

    resourceType: ReadOnly[Literal["story", "epic", "story_proposal", "sprint"]]
    resourceId: ReadOnly[str]
    revision: ReadOnly[int]


class ProposalStoryCreateIntent(TypedDict):
    productId: ReadOnly[str]
    storyId: ReadOnly[str]
    destinationProjectId: ReadOnly[str]
    destinationSprintId: ReadOnly[str]


class ProposalStoryMoveIntent(ProposalStoryCreateIntent):
    formerProposalId: ReadOnly[str]
    formerSprintId: ReadOnly[str]


class ProposalStoryRemovalIntent(TypedDict):
    productId: ReadOnly[str]
    storyId: ReadOnly[str]
    formerProposalId: ReadOnly[str]
    formerSprintId: ReadOnly[str]


class ProposalAffectedStory(TypedDict):
    storyId: ReadOnly[str]
    storyRevision: ReadOnly[int]
    # These three are all null when the Story has no current proposal.
    formerProposalId: ReadOnly[str | None]
    formerProposalRevision: ReadOnly[int | None]
    formerSprintId: ReadOnly[str | None]


class ProposalEpicHandoffIntent(TypedDict):
    productId: ReadOnly[str]
    epicId: ReadOnly[str]
    destinationProjectId: ReadOnly[str]
    destinationSprintId: ReadOnly[str]
    # Complete, nonempty, ordered set; revisions must match expectedRevisions.
    affectedStories: ReadOnly[Sequence[ProposalAffectedStory]]


class ProposalStoryCreateEnvelope(TypedDict):
    version: ReadOnly[Literal[1]]
    operationKind: ReadOnly[Literal["proposal.story.create"]]
    scope: ReadOnly[WorkspaceCommandScope]
    intent: ReadOnly[ProposalStoryCreateIntent]
    expectedRevisions: ReadOnly[Sequence[ProposalExpectedRevision]]


class ProposalStoryMoveEnvelope(TypedDict):
    version: ReadOnly[Literal[1]]
    operationKind: ReadOnly[Literal["proposal.story.move"]]
    scope: ReadOnly[WorkspaceCommandScope]
    intent: ReadOnly[ProposalStoryMoveIntent]
    expectedRevisions: ReadOnly[Sequence[ProposalExpectedRevision]]


class ProposalStoryRemovalEnvelope(TypedDict):
    version: ReadOnly[Literal[1]]
    operationKind: ReadOnly[Literal["proposal.story.remove"]]
    scope: ReadOnly[WorkspaceCommandScope]
    intent: ReadOnly[ProposalStoryRemovalIntent]
    expectedRevisions: ReadOnly[Sequence[ProposalExpectedRevision]]


class ProposalEpicHandoffEnvelope(TypedDict):
    version: ReadOnly[Literal[1]]
    operationKind: ReadOnly[Literal["proposal.epic.handoff"]]
    scope: ReadOnly[WorkspaceCommandScope]
    intent: ReadOnly[ProposalEpicHandoffIntent]
    expectedRevisions: ReadOnly[Sequence[ProposalExpectedRevision]]


ProposalCommandEnvelope: TypeAlias = (
    ProposalStoryCreateEnvelope
    | ProposalStoryMoveEnvelope
    | ProposalStoryRemovalEnvelope
    | ProposalEpicHandoffEnvelope
)


class ProjectCommandScope(WorkspaceCommandScope):
    projectId: ReadOnly[str]


class SprintCommandScope(ProjectCommandScope):
    sprintId: ReadOnly[str]


class SprintCreationExpectedRevision(TypedDict):
    # The ID and revision are those of the path Project association.
    resourceType: ReadOnly[Literal["project"]]
    resourceId: ReadOnly[str]
    revision: ReadOnly[int]


class SprintExistingExpectedRevision(TypedDict):
    # The ID and revision are those of the path Sprint.
    resourceType: ReadOnly[Literal["sprint"]]
    resourceId: ReadOnly[str]
    revision: ReadOnly[int]


SprintExpectedRevision: TypeAlias = (
    SprintCreationExpectedRevision | SprintExistingExpectedRevision
)


class SprintCreateIntent(TypedDict):
    # Team is the captured association, not authority to assign another Team.
    teamId: ReadOnly[str]
    name: ReadOnly[str]
    goal: ReadOnly[str]
    startDate: ReadOnly[str]
    endDate: ReadOnly[str]


class SprintEditIntent(TypedDict, total=False):
    # At least one permitted field is required. Omitted fields are unchanged;
    # null is not a field value.
    name: ReadOnly[str]
    goal: ReadOnly[str]
    startDate: ReadOnly[str]
    endDate: ReadOnly[str]


class SprintTransitionIntent(TypedDict):
    targetState: ReadOnly[Literal["planned", "active", "completed", "cancelled"]]


class SprintCapacityIntent(TypedDict):
    pointCapacity: ReadOnly[float]


class SprintCreateEnvelope(TypedDict):
    version: ReadOnly[Literal[1]]
    operationKind: ReadOnly[Literal["sprint.create"]]
    scope: ReadOnly[ProjectCommandScope]
    intent: ReadOnly[SprintCreateIntent]
    expectedRevisions: ReadOnly[Sequence[SprintCreationExpectedRevision]]


class SprintEditEnvelope(TypedDict):
    version: ReadOnly[Literal[1]]
    operationKind: ReadOnly[Literal["sprint.edit"]]
    scope: ReadOnly[SprintCommandScope]
    intent: ReadOnly[SprintEditIntent]
    expectedRevisions: ReadOnly[Sequence[SprintExistingExpectedRevision]]


class SprintTransitionEnvelope(TypedDict):
    version: ReadOnly[Literal[1]]
    operationKind: ReadOnly[Literal["sprint.transition"]]
    scope: ReadOnly[SprintCommandScope]
    intent: ReadOnly[SprintTransitionIntent]
    expectedRevisions: ReadOnly[Sequence[SprintExistingExpectedRevision]]


class SprintCapacityEnvelope(TypedDict):
    version: ReadOnly[Literal[1]]
    operationKind: ReadOnly[Literal["sprint.capacity"]]
    scope: ReadOnly[SprintCommandScope]
    intent: ReadOnly[SprintCapacityIntent]
    expectedRevisions: ReadOnly[Sequence[SprintExistingExpectedRevision]]


SprintCommandEnvelope: TypeAlias = (
    SprintCreateEnvelope
    | SprintEditEnvelope
    | SprintTransitionEnvelope
    | SprintCapacityEnvelope
)


class _GenericRecoverableCommandEnvelope(TypedDict):
    """Other recoverable families retain their existing generic intent."""

    version: ReadOnly[Literal[1]]
    operationKind: ReadOnly[str]
    scope: ReadOnly[RecoverableCommandScope]
    intent: ReadOnly[Mapping[str, BrowserJsonValue]]
    expectedRevisions: ReadOnly[Sequence[_ExpectedRevision]]


RecoverableCommandBrowserValueEnvelope: TypeAlias = (
    _GenericRecoverableCommandEnvelope
    | TaskExecutionCommandEnvelope
    | ProposalCommandEnvelope
    | SprintCommandEnvelope
)


class RecoverableCommandBrowserValue(TypedDict):
    actorId: ReadOnly[str]
    workspaceId: ReadOnly[str]
    operationKind: ReadOnly[str]
    operationId: ReadOnly[str]
    envelope: ReadOnly[RecoverableCommandBrowserValueEnvelope]
    intentDigest: ReadOnly[str]


class _ReportDateRange(TypedDict):
    startUtcDate: ReadOnly[str]
    endUtcDate: ReadOnly[str]


class _UtcTimeCutoff(TypedDict):
    kind: ReadOnly[Literal["utcTime"]]
    utcTime: ReadOnly[str]


class _RecordedEventCutoff(TypedDict):
    kind: ReadOnly[Literal["recordedEvent"]]
    eventId: ReadOnly[str]


def historical_report_filters_supported(
    field_filters: Mapping[str, BrowserJsonValue],
) -> bool:
    """No nonempty field filter has a defined historical evidence mapping.

    Project, Team, date, Sprint and comparison selection are separate fields,
    not entries in this mapping. Preserve live filters without interpreting
    them as authorized or applying them to historical evidence.
    """

    return not field_filters


class AcceptedDeliveryReportSelectionBrowserValue(TypedDict):
    actorId: ReadOnly[str]
    workspaceId: ReadOnly[str]
    projectId: ReadOnly[str | None]
    teamId: ReadOnly[str | None]
    fieldFilters: ReadOnly[Mapping[str, BrowserJsonValue]]
    dateRange: ReadOnly[_ReportDateRange | None]
    sprintIds: ReadOnly[Sequence[str]]
    comparisonSprintIds: ReadOnly[tuple[str, str] | None]
    cutoff: ReadOnly[_UtcTimeCutoff | _RecordedEventCutoff | None]


@dataclass(frozen=True)
class AuthorizedReportingSprintEvidence:
    """Evidence identities permitted for one currently authorized Sprint.

    These are positive allowlists, never unrestricted selectors. A missing
    baseline or an empty list must not be replaced with current Task data.
    The controller resolves field disclosure before producing this scope.
    """

    sprint_id: str
    project_id: str
    team_id: str
    baseline_id: str | None
    baseline_task_ids: tuple[str, ...]
    baseline_complete: bool
    lifecycle_event_ids: tuple[str, ...]
    scope_event_ids: tuple[str, ...]
    task_execution_event_ids: tuple[str, ...]
    events_complete: bool


@dataclass(frozen=True)
class ReportingEvidenceReadScope:
    """A selection and evidence allowlists derived in the same read transaction.

    The controller binds selection.actorId/workspaceId to the admitted
    request and intersects the requested Project, Team and Sprint selection
    with current report, history, membership and field decisions. It resolves
    a selected recorded-event ID only within that permitted evidence and puts
    its UTC time in cutoff_utc. A UTC-time cutoff is mapped to the same field;
    it is None only for a live selection. Range start does not discard earlier
    permitted events needed for cumulative state. These values do not grant
    authority and cannot be constructed from browser selection alone.
    """

    selection: AcceptedDeliveryReportSelectionBrowserValue
    authorized_sprints: tuple[AuthorizedReportingSprintEvidence, ...]
    cutoff_utc: datetime | None


# Export and report evidence reads use the same server-authorized scope.
ReportSelection: TypeAlias = ReportingEvidenceReadScope


__all__ = [
    "RecoverableCommandBrowserValue",
    "RecoverableCommandBrowserValueEnvelope",
    "RecoverableCommandScope",
    "TaskExecutionScope",
    "TaskExecutionIntent",
    "TaskExecutionExpectedRevision",
    "TaskExecutionCommandEnvelope",
    "WorkspaceCommandScope",
    "ProposalExpectedRevision",
    "ProposalStoryCreateIntent",
    "ProposalStoryMoveIntent",
    "ProposalStoryRemovalIntent",
    "ProposalAffectedStory",
    "ProposalEpicHandoffIntent",
    "ProposalStoryCreateEnvelope",
    "ProposalStoryMoveEnvelope",
    "ProposalStoryRemovalEnvelope",
    "ProposalEpicHandoffEnvelope",
    "ProposalCommandEnvelope",
    "ProjectCommandScope",
    "SprintCommandScope",
    "SprintCreationExpectedRevision",
    "SprintExistingExpectedRevision",
    "SprintExpectedRevision",
    "SprintCreateIntent",
    "SprintEditIntent",
    "SprintTransitionIntent",
    "SprintCapacityIntent",
    "SprintCreateEnvelope",
    "SprintEditEnvelope",
    "SprintTransitionEnvelope",
    "SprintCapacityEnvelope",
    "SprintCommandEnvelope",
    "historical_report_filters_supported",
    "AuthorizedReportingSprintEvidence",
    "ReportingEvidenceReadScope",
    "ReportSelection",
    "AcceptedDeliveryReportSelectionBrowserValue",
]
