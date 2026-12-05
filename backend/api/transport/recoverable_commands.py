from __future__ import annotations

from typing import (
    TYPE_CHECKING,
    Annotated,
    Literal,
    Mapping,
    Sequence,
    TypeAlias,
    get_args,
    get_origin,
    get_type_hints,
)

from pydantic import Field
from typing_extensions import ReadOnly, TypedDict

from backend.contracts.coordination_values import RecoverableCommandBrowserValue
from backend.contracts.json_values import BrowserJsonValue
from backend.domain.categories import (
    SprintLifecycleBrowserCategory,
    TaskWorkflowBrowserCategory,
)
from backend.domain.security import SecurityReviewedChange, SecurityReviewedChangeResult

if TYPE_CHECKING:
    class _ExpectedRevision(TypedDict):
        resourceType: ReadOnly[str]
        resourceId: ReadOnly[str]
        revision: ReadOnly[float]

    class _RecoverableCommandEnvelope(TypedDict):
        version: ReadOnly[Literal[1]]
        operationKind: ReadOnly[str]
        scope: ReadOnly[Mapping[str, BrowserJsonValue]]
        intent: ReadOnly[Mapping[str, BrowserJsonValue]]
        expectedRevisions: ReadOnly[Sequence[_ExpectedRevision]]

else:
    # Python has no indexed-access type expression; retain the canonical field type.
    _envelope_annotation = get_type_hints(RecoverableCommandBrowserValue)["envelope"]
    if get_origin(_envelope_annotation) is ReadOnly:
        _envelope_annotation = get_args(_envelope_annotation)[0]
    _RecoverableCommandEnvelope = _envelope_annotation


RecoverableMutationTransportHeaders = TypedDict(
    "RecoverableMutationTransportHeaders",
    {
        "X-CSRF-Token": str,
        "Idempotency-Key": str,
    },
)

OperationRecoveryTransportHeaders = TypedDict(
    "OperationRecoveryTransportHeaders",
    {
        "X-Operation-Intent-Digest": Annotated[
            str, Field(pattern=r"^sha256=[0-9a-f]{64}$")
        ],
    },
)


class _ProposalReceiptStory(TypedDict):
    storyId: ReadOnly[str]
    proposalId: ReadOnly[str | None]
    sprintId: ReadOnly[str | None]
    formerSprintId: ReadOnly[str | None]
    revision: ReadOnly[int]


class ProposalCommandTransportReceipt(TypedDict):
    operationId: str
    stories: Sequence[_ProposalReceiptStory]


class _SprintReceiptBase(TypedDict):
    operationId: str
    sprintId: str
    projectId: str
    revision: int
    state: SprintLifecycleBrowserCategory


class _SprintDateInterval(TypedDict):
    startDate: str
    endDate: str


class _SprintChangedFields(TypedDict, total=False):
    name: str
    goal: str
    startDate: str
    endDate: str


class _SprintLifecycleEvent(TypedDict):
    actorId: str
    recordedAtUtc: str


class _SprintBaseline(TypedDict):
    baselineId: str
    capturedAtUtc: str


class SprintCreateTransportReceipt(_SprintReceiptBase):
    kind: Literal["create"]
    teamId: str
    startDate: str
    endDate: str


class SprintEditTransportReceipt(_SprintReceiptBase):
    kind: Literal["edit"]
    changedFields: _SprintChangedFields
    previousInterval: _SprintDateInterval
    currentInterval: _SprintDateInterval


class SprintTransitionTransportReceipt(_SprintReceiptBase):
    kind: Literal["transition"]
    previousState: SprintLifecycleBrowserCategory
    lifecycleEvent: _SprintLifecycleEvent
    baseline: _SprintBaseline | None


class SprintCapacityTransportReceipt(_SprintReceiptBase):
    kind: Literal["capacity"]
    pointCapacity: float


SprintCommandTransportReceipt: TypeAlias = (
    SprintCreateTransportReceipt
    | SprintEditTransportReceipt
    | SprintTransitionTransportReceipt
    | SprintCapacityTransportReceipt
)


class _TaskMembershipRevision(TypedDict):
    taskId: str
    revision: int


class _MembershipProposalEffect(TypedDict):
    proposalId: str
    formerSprintId: str | None
    sprintId: str | None
    revision: int


class _ClearedTaskAssignment(TypedDict):
    taskId: str
    previousOwnerId: str
    taskRevision: int


class StoryMembershipTransportReceipt(TypedDict):
    operationId: str
    sprintId: str
    storyId: str
    taskIds: Sequence[str]
    storyMembershipRevision: int
    taskMemberships: Sequence[_TaskMembershipRevision]
    proposalEffect: _MembershipProposalEffect | None
    clearedAssignments: Sequence[_ClearedTaskAssignment]
    scopeEventIds: Sequence[str]


class TaskExecutionTransportReceipt(TypedDict):
    operationId: str
    projectId: str
    sprintId: str
    taskId: str
    workflowStatus: TaskWorkflowBrowserCategory
    completionPercentage: float
    completed: bool
    revision: int


class SecurityReviewTransportResponse(TypedDict):
    reviewId: str
    actorId: str
    workspaceId: str
    intent: SecurityReviewedChange
    impact: Mapping[str, BrowserJsonValue]
    basisRevisions: Sequence[Mapping[str, BrowserJsonValue]]
    validUntilUtc: str


class SecurityReviewCreationHttpTransportContract(TypedDict):
    method: Literal["POST"]
    path: Literal["/api/workspaces/{workspace_id}/security/reviews"]
    requestBody: SecurityReviewedChange
    responseBody: SecurityReviewTransportResponse


class SecurityConfirmationTransportReceipt(TypedDict):
    operationId: str
    reviewId: str
    change: SecurityReviewedChangeResult
    auditEventId: str


class OperationOutcomeTransportResponse(TypedDict):
    operationKind: str
    operationId: str
    intentDigest: str
    state: Literal["confirmed", "rejected"]
    receipt: (
        ProposalCommandTransportReceipt
        | SprintCommandTransportReceipt
        | StoryMembershipTransportReceipt
        | TaskExecutionTransportReceipt
        | SecurityConfirmationTransportReceipt
        | None
    )


class _EmptyObject(TypedDict):
    pass


class _WorkspacePathParams(TypedDict):
    workspace_id: str


class _ProjectPathParams(_WorkspacePathParams):
    project_id: str


class _SprintPathParams(_ProjectPathParams):
    sprint_id: str


class _TaskPathParams(_SprintPathParams):
    task_id: str


class _TaskOutcomePathParams(_TaskPathParams):
    operation_id: str


class _GenericOutcomePathParams(_WorkspacePathParams):
    operation_kind: str
    operation_id: str


class _SecurityReviewPathParams(_WorkspacePathParams):
    review_id: str


class _SecurityConfirmationScope(TypedDict):
    actorId: ReadOnly[str]
    workspaceId: ReadOnly[str]
    reviewId: ReadOnly[str]


class _SecurityConfirmationRevision(TypedDict):
    resourceType: ReadOnly[str]
    resourceId: ReadOnly[str]
    revision: ReadOnly[int]


class SecurityConfirmationTransportEnvelope(TypedDict):
    version: ReadOnly[Literal[1]]
    operationKind: ReadOnly[Literal["security.review.confirm"]]
    scope: ReadOnly[_SecurityConfirmationScope]
    intent: ReadOnly[Mapping[str, BrowserJsonValue]]
    expectedRevisions: ReadOnly[Sequence[_SecurityConfirmationRevision]]


class SecurityConfirmationHttpTransportContract(TypedDict):
    method: Literal["POST"]
    path: Literal["/api/workspaces/{workspace_id}/security/reviews/{review_id}/confirm"]
    pathParams: _SecurityReviewPathParams
    queryParams: _EmptyObject
    headers: RecoverableMutationTransportHeaders
    requestBody: SecurityConfirmationTransportEnvelope
    responseBody: SecurityConfirmationTransportReceipt


class ProposalCommandHttpTransportContract(TypedDict):
    method: Literal["POST"]
    path: Literal["/api/workspaces/{workspace_id}/planning/proposal-commands"]
    pathParams: _WorkspacePathParams
    queryParams: _EmptyObject
    headers: RecoverableMutationTransportHeaders
    requestBody: _RecoverableCommandEnvelope
    responseBody: ProposalCommandTransportReceipt


class GenericOperationRecoveryHttpTransportContract(TypedDict):
    method: Literal["GET"]
    path: Literal[
        "/api/workspaces/{workspace_id}/operation-outcomes/{operation_kind}/{operation_id}"
    ]
    pathParams: _GenericOutcomePathParams
    queryParams: _EmptyObject
    headers: OperationRecoveryTransportHeaders
    requestBody: None
    responseBody: OperationOutcomeTransportResponse


class _CreateSprintTransportContract(TypedDict):
    method: Literal["POST"]
    path: Literal["/api/workspaces/{workspace_id}/projects/{project_id}/sprints"]
    pathParams: _ProjectPathParams
    queryParams: _EmptyObject
    headers: RecoverableMutationTransportHeaders
    requestBody: _RecoverableCommandEnvelope
    responseBody: SprintCreateTransportReceipt


class _EditSprintTransportContract(TypedDict):
    method: Literal["PATCH"]
    path: Literal[
        "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}"
    ]
    pathParams: _SprintPathParams
    queryParams: _EmptyObject
    headers: RecoverableMutationTransportHeaders
    requestBody: _RecoverableCommandEnvelope
    responseBody: SprintEditTransportReceipt


class _SprintTransitionTransportContract(TypedDict):
    method: Literal["POST"]
    path: Literal[
        "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/transitions"
    ]
    pathParams: _SprintPathParams
    queryParams: _EmptyObject
    headers: RecoverableMutationTransportHeaders
    requestBody: _RecoverableCommandEnvelope
    responseBody: SprintTransitionTransportReceipt


class _SprintPointCapacityTransportContract(TypedDict):
    method: Literal["PUT"]
    path: Literal[
        "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/point-capacity"
    ]
    pathParams: _SprintPathParams
    queryParams: _EmptyObject
    headers: RecoverableMutationTransportHeaders
    requestBody: _RecoverableCommandEnvelope
    responseBody: SprintCapacityTransportReceipt


SprintCommandHttpTransportContract: TypeAlias = (
    _CreateSprintTransportContract
    | _EditSprintTransportContract
    | _SprintTransitionTransportContract
    | _SprintPointCapacityTransportContract
)


class _StoryAdmissionTransportContract(TypedDict):
    method: Literal["POST"]
    path: Literal[
        "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/story-admissions"
    ]
    pathParams: _SprintPathParams
    queryParams: _EmptyObject
    headers: RecoverableMutationTransportHeaders
    requestBody: _RecoverableCommandEnvelope
    responseBody: StoryMembershipTransportReceipt


class _StoryRemovalTransportContract(TypedDict):
    method: Literal["POST"]
    path: Literal[
        "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/story-removals"
    ]
    pathParams: _SprintPathParams
    queryParams: _EmptyObject
    headers: RecoverableMutationTransportHeaders
    requestBody: _RecoverableCommandEnvelope
    responseBody: StoryMembershipTransportReceipt


StoryMembershipHttpTransportContract: TypeAlias = (
    _StoryAdmissionTransportContract | _StoryRemovalTransportContract
)


class _TaskExecutionCommandTransportContract(TypedDict):
    method: Literal["POST"]
    path: Literal[
        "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/tasks/{task_id}/execution"
    ]
    pathParams: _TaskPathParams
    queryParams: _EmptyObject
    headers: RecoverableMutationTransportHeaders
    requestBody: _RecoverableCommandEnvelope
    responseBody: TaskExecutionTransportReceipt


class _TaskExecutionOutcomeTransportContract(TypedDict):
    method: Literal["GET"]
    path: Literal[
        "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/tasks/{task_id}/execution-outcomes/{operation_id}"
    ]
    pathParams: _TaskOutcomePathParams
    queryParams: _EmptyObject
    headers: OperationRecoveryTransportHeaders
    requestBody: None
    responseBody: OperationOutcomeTransportResponse


TaskExecutionHttpTransportContract: TypeAlias = (
    _TaskExecutionCommandTransportContract | _TaskExecutionOutcomeTransportContract
)

__all__ = [
    "SprintCommandTransportReceipt",
    "SprintCreateTransportReceipt",
    "SprintEditTransportReceipt",
    "SprintTransitionTransportReceipt",
    "SprintCapacityTransportReceipt",
    "ProposalCommandHttpTransportContract",
    "StoryMembershipTransportReceipt",
    "SprintCommandHttpTransportContract",
    "TaskExecutionTransportReceipt",
    "OperationOutcomeTransportResponse",
    "OperationRecoveryTransportHeaders",
    "TaskExecutionHttpTransportContract",
    "RecoverableMutationTransportHeaders",
    "ProposalCommandTransportReceipt",
    "GenericOperationRecoveryHttpTransportContract",
    "StoryMembershipHttpTransportContract",
    "SecurityReviewTransportResponse",
    "SecurityReviewCreationHttpTransportContract",
    "SecurityConfirmationTransportReceipt",
    "SecurityConfirmationTransportEnvelope",
    "SecurityConfirmationHttpTransportContract",
]
