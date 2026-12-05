from collections.abc import Mapping, Sequence
from typing import Literal, TypeAlias, TypedDict

from backend.contracts.json_values import BrowserJsonValue


class _GeneralLiveInvalidationTransportPayload(TypedDict):
    workspaceId: str
    scope: Mapping[str, BrowserJsonValue]
    kind: str


class TaskExecutionInvalidationScope(TypedDict):
    projectId: str
    sprintId: str
    taskId: str


class TaskExecutionInvalidationTransportPayload(TypedDict):
    workspaceId: str
    scope: TaskExecutionInvalidationScope
    kind: Literal["task.execution.changed"]


LiveInvalidationTransportPayload: TypeAlias = (
    TaskExecutionInvalidationTransportPayload | _GeneralLiveInvalidationTransportPayload
)


def validate_live_invalidation_payload(payload: LiveInvalidationTransportPayload) -> None:
    """Check the defined Task execution variant without restricting other cues."""
    if payload["kind"] != "task.execution.changed":
        return
    scope = payload["scope"]
    if set(scope) != {"projectId", "sprintId", "taskId"} or any(
        not isinstance(value, str) or not value or value != value.strip() for value in scope.values()
    ):
        raise ValueError("Invalid Task execution invalidation scope")


class _WorkspacePathParams(TypedDict):
    workspace_id: str


class _GlobalSearchQueryParams(TypedDict):
    term: str


class _EmptyQueryParams(TypedDict):
    pass


class SearchDirectContext(TypedDict):
    pass


class SearchProductContext(TypedDict):
    productId: str


class SearchDeliveryContext(TypedDict):
    projectId: str
    sprintId: str


class SearchSprintContext(TypedDict):
    projectId: str


class _SearchResultFields(TypedDict):
    id: str
    label: str | None
    preview: str | None


class _SearchDirectDestination(_SearchResultFields):
    objectType: Literal["product", "project", "user"]
    context: SearchDirectContext


class _SearchProductWorkDestination(_SearchResultFields):
    objectType: Literal["initiative", "epic", "story", "task"]
    context: SearchProductContext


class _SearchDeliveryWorkDestination(_SearchResultFields):
    objectType: Literal["story", "task"]
    context: SearchDeliveryContext


class _SearchSprintDestination(_SearchResultFields):
    objectType: Literal["sprint"]
    context: SearchSprintContext


SearchDestinationTransportProjection: TypeAlias = (
    _SearchDirectDestination
    | _SearchProductWorkDestination
    | _SearchDeliveryWorkDestination
    | _SearchSprintDestination
)


def validate_search_destination_context(
    object_type: str, context: Mapping[str, object]
) -> None:
    """Require one permitted, independently resolvable destination path."""
    keys = frozenset(context)
    allowed_keys: set[frozenset[str]]
    if object_type in {"product", "project", "user"}:
        allowed_keys = {frozenset()}
    elif object_type in {"initiative", "epic"}:
        allowed_keys = {frozenset({"productId"})}
    elif object_type in {"story", "task"}:
        allowed_keys = {
            frozenset({"productId"}), frozenset({"projectId", "sprintId"})
        }
    elif object_type == "sprint":
        allowed_keys = {frozenset({"projectId"})}
    else:
        raise ValueError("Unknown search destination type")
    if keys not in allowed_keys or any(
        not isinstance(value, str) or not value.strip() for value in context.values()
    ):
        raise ValueError("Invalid search destination context")


class GlobalSearchHttpTransportContract(TypedDict):
    method: Literal["GET"]
    path: Literal["/api/workspaces/{workspace_id}/search"]
    pathParams: _WorkspacePathParams
    queryParams: _GlobalSearchQueryParams
    requestBody: None
    responseBody: Sequence[SearchDestinationTransportProjection]


class LiveInvalidationSseTransportContract(TypedDict):
    method: Literal["GET"]
    path: Literal["/api/workspaces/{workspace_id}/live/invalidations"]
    pathParams: _WorkspacePathParams
    queryParams: _EmptyQueryParams
    requestBody: None
    event: Literal["message"]
    eventPayload: LiveInvalidationTransportPayload


class _LiveInvalidationWireFormat(TypedDict):
    boundary: Literal["live-invalidations"]
    contentType: Literal["text/event-stream"]
    event: Literal["message"]
    payload: LiveInvalidationTransportPayload


class _DeliveryReportExportWireFormat(TypedDict):
    boundary: Literal["delivery-report-export"]
    contentType: Literal["application/json"]
    filename: Literal["delivery-report.json"]


class _AuditExportWireFormat(TypedDict):
    boundary: Literal["audit-export"]
    contentType: Literal["text/csv; charset=utf-8"]
    filename: Literal["audit-events.csv"]


PublishedWireFormat: TypeAlias = (
    _LiveInvalidationWireFormat
    | _DeliveryReportExportWireFormat
    | _AuditExportWireFormat
)

__all__ = [
    "LiveInvalidationTransportPayload",
    "TaskExecutionInvalidationScope",
    "TaskExecutionInvalidationTransportPayload",
    "validate_live_invalidation_payload",
    "LiveInvalidationSseTransportContract",
    "GlobalSearchHttpTransportContract",
    "SearchDirectContext",
    "SearchProductContext",
    "SearchDeliveryContext",
    "SearchSprintContext",
    "SearchDestinationTransportProjection",
    "validate_search_destination_context",
    "PublishedWireFormat",
]
