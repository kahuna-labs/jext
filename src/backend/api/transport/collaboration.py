from __future__ import annotations

from typing import Annotated, Any, Literal, TypeAlias, Union

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
)
from pydantic.json_schema import SkipJsonSchema
from typing_extensions import NotRequired, TypedDict

from backend.contracts.projections import CanonicalDiscussionBrowserProjection


class _TransportModel(BaseModel):
    model_config = ConfigDict(strict=True, validate_assignment=True)


class TaskDeliveryTransportPathParams(TypedDict):
    workspace_id: str
    project_id: str
    sprint_id: str
    task_id: str


class WorkCommentProductContext(_TransportModel):
    model_config = ConfigDict(strict=True, validate_assignment=True, extra="forbid")
    productId: str


class WorkCommentDeliveryContext(_TransportModel):
    model_config = ConfigDict(strict=True, validate_assignment=True, extra="forbid")
    projectId: str
    sprintId: str


class WorkCommentTransportRequest(_TransportModel):
    body: str
    flag: Literal["review"] | None
    revision: int | float
    context: WorkCommentProductContext | WorkCommentDeliveryContext


class WorkMessageTransportResponse(_TransportModel):
    id: str
    ownerType: Literal["epic", "task"]
    ownerId: str
    authorId: str
    body: str
    flag: Literal["blocker", "reassignment", "review"] | None
    createdAtUtc: str


class TaskActivityTransportResponse(_TransportModel):
    id: str
    objectType: Literal["task"]
    objectId: str
    actorId: str
    action: str
    before: dict[str, JsonValue] | None
    after: dict[str, JsonValue] | None
    recordedAtUtc: str


class TaskRevisionTransportRequest(_TransportModel):
    revision: int | float


class _SerializedTaskBlockerTransportRequest(TypedDict):
    revision: int | float
    reason: NotRequired[str]


def _remove_reason_default(schema: dict[str, Any]) -> None:
    schema.pop("default", None)


class TaskBlockerTransportRequest(_TransportModel):
    revision: int | float
    reason: str | SkipJsonSchema[None] = Field(
        default=None,
        json_schema_extra=_remove_reason_default,
    )

    @field_validator("reason", mode="before")
    @classmethod
    def _reject_null_reason(cls, value: object) -> object:
        if value is None:
            raise ValueError("reason must be a string when provided")
        return value

    @model_serializer(mode="wrap", return_type=_SerializedTaskBlockerTransportRequest)
    def _serialize(self, handler: SerializerFunctionWrapHandler) -> dict[str, object]:
        result: dict[str, object] = handler(self)
        if "reason" not in self.model_fields_set and "reason" in result:
            del result["reason"]
        return result


class TaskBlockerTransportResponse(_TransportModel):
    taskId: str
    blocked: bool
    revision: int | float


class TaskBlockerSetTransportResponse(TaskBlockerTransportResponse):
    blockerMessage: WorkMessageTransportResponse
    activity: TaskActivityTransportResponse


class ContributorHandoffTransportRequest(_TransportModel):
    recipientId: str
    reason: str
    revision: int | float


class _AcceptHandoffTransportRequest(_TransportModel):
    response: Literal["accept"]
    revision: int | float


class _RefuseHandoffTransportRequest(_TransportModel):
    response: Literal["refuse"]
    revision: int | float


HandoffResponseTransportRequest: TypeAlias = Annotated[
    Union[_AcceptHandoffTransportRequest, _RefuseHandoffTransportRequest],
    Field(discriminator="response"),
]


class ManagedTaskOwnerTransportRequest(_TransportModel):
    recipientId: str
    revision: int | float


class TaskOwnershipTransportResponse(_TransportModel):
    taskId: str
    ownerId: str | None
    reassignmentPending: bool
    reassignmentOriginalOwnerId: str | None
    revision: int | float


class TaskHandoffTransportResponse(TaskOwnershipTransportResponse):
    reassignmentMessage: WorkMessageTransportResponse
    activity: TaskActivityTransportResponse


class _EmptyTransportParams(TypedDict):
    pass


class _WorkDiscussionTransportPathParams(TypedDict):
    workspace_id: str
    object_type: Literal["epic", "task"]
    object_id: str


class _ProductDiscussionTransportQuery(TypedDict):
    productId: str


class _DeliveryDiscussionTransportQuery(TypedDict):
    projectId: str
    sprintId: str


WorkDiscussionTransportQuery: TypeAlias = (
    _ProductDiscussionTransportQuery | _DeliveryDiscussionTransportQuery
)


class _WorkDiscussionGetHttpTransportContract(TypedDict):
    method: Literal["GET"]
    path: Literal["/api/workspaces/{workspace_id}/work/{object_type}/{object_id}/discussion"]
    pathParams: _WorkDiscussionTransportPathParams
    queryParams: WorkDiscussionTransportQuery
    requestBody: None
    responseBody: CanonicalDiscussionBrowserProjection


class _WorkDiscussionPostHttpTransportContract(TypedDict):
    method: Literal["POST"]
    path: Literal["/api/workspaces/{workspace_id}/work/{object_type}/{object_id}/discussion"]
    pathParams: _WorkDiscussionTransportPathParams
    queryParams: _EmptyTransportParams
    requestBody: WorkCommentTransportRequest
    responseBody: WorkMessageTransportResponse


WorkDiscussionHttpTransportContract: TypeAlias = Union[
    _WorkDiscussionGetHttpTransportContract,
    _WorkDiscussionPostHttpTransportContract,
]


class _TaskBlockerPostHttpTransportContract(TypedDict):
    method: Literal["POST"]
    path: Literal[
        "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/tasks/{task_id}/blocker"
    ]
    pathParams: TaskDeliveryTransportPathParams
    queryParams: _EmptyTransportParams
    requestBody: TaskBlockerTransportRequest
    responseBody: TaskBlockerSetTransportResponse


class _TaskBlockerDeleteHttpTransportContract(TypedDict):
    method: Literal["DELETE"]
    path: Literal[
        "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/tasks/{task_id}/blocker"
    ]
    pathParams: TaskDeliveryTransportPathParams
    queryParams: _EmptyTransportParams
    requestBody: TaskRevisionTransportRequest
    responseBody: TaskBlockerTransportResponse


TaskBlockerHttpTransportContract: TypeAlias = Union[
    _TaskBlockerPostHttpTransportContract,
    _TaskBlockerDeleteHttpTransportContract,
]


class _TaskHandoffHttpTransportContract(TypedDict):
    method: Literal["POST"]
    path: Literal[
        "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/tasks/{task_id}/handoffs"
    ]
    pathParams: TaskDeliveryTransportPathParams
    queryParams: _EmptyTransportParams
    requestBody: ContributorHandoffTransportRequest
    responseBody: TaskHandoffTransportResponse


class _TaskHandoffResponseHttpTransportContract(TypedDict):
    method: Literal["POST"]
    path: Literal[
        "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/tasks/{task_id}/handoff-responses"
    ]
    pathParams: TaskDeliveryTransportPathParams
    queryParams: _EmptyTransportParams
    requestBody: HandoffResponseTransportRequest
    responseBody: TaskOwnershipTransportResponse


class _ManagedTaskOwnerHttpTransportContract(TypedDict):
    method: Literal["PUT"]
    path: Literal[
        "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/tasks/{task_id}/managed-owner"
    ]
    pathParams: TaskDeliveryTransportPathParams
    queryParams: _EmptyTransportParams
    requestBody: ManagedTaskOwnerTransportRequest
    responseBody: TaskOwnershipTransportResponse


TaskOwnershipHttpTransportContract: TypeAlias = Union[
    _TaskHandoffHttpTransportContract,
    _TaskHandoffResponseHttpTransportContract,
    _ManagedTaskOwnerHttpTransportContract,
]
