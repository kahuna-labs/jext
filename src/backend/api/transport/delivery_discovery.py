from __future__ import annotations

from typing import Literal, Sequence, TypeAlias

from typing_extensions import NotRequired, TypedDict

from backend.domain.categories import SprintLifecycleBrowserCategory


class DeliverySprintChoicesTransportQuery(TypedDict):
    search: NotRequired[str]
    continuation: NotRequired[str]


class _AdmittedTaskPoints(TypedDict):
    points: float | None
    unestimatedTaskCount: int
    complete: bool


class DeliverySprintContextTransportResponse(TypedDict):
    projectId: str
    # Omitted when undisclosed; None when the value is unavailable.
    projectName: NotRequired[str | None]
    sprintId: str
    teamId: str
    name: str
    goal: NotRequired[str | None]
    state: SprintLifecycleBrowserCategory
    startDate: str
    endDate: str
    admittedTaskPoints: NotRequired[_AdmittedTaskPoints]


class DeliverySprintChoicesTransportPage(TypedDict):
    sprints: Sequence[DeliverySprintContextTransportResponse]
    continuation: str | None


class _EmptyParams(TypedDict):
    pass


class _SprintChoicesPathParams(TypedDict):
    workspace_id: str
    project_id: str


class _SprintContextPathParams(_SprintChoicesPathParams):
    sprint_id: str


class _SprintChoicesTransportContract(TypedDict):
    method: Literal["GET"]
    path: Literal["/api/workspaces/{workspace_id}/projects/{project_id}/delivery-sprints"]
    pathParams: _SprintChoicesPathParams
    queryParams: DeliverySprintChoicesTransportQuery
    requestBody: None
    responseBody: DeliverySprintChoicesTransportPage


class _SprintContextTransportContract(TypedDict):
    method: Literal["GET"]
    path: Literal[
        "/api/workspaces/{workspace_id}/projects/{project_id}/delivery-sprints/{sprint_id}/context"
    ]
    pathParams: _SprintContextPathParams
    queryParams: _EmptyParams
    requestBody: None
    responseBody: DeliverySprintContextTransportResponse


DeliverySprintDiscoveryHttpTransportContract: TypeAlias = (
    _SprintChoicesTransportContract | _SprintContextTransportContract
)
