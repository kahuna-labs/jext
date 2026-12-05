from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, TypeAlias, TypedDict

from typing_extensions import NotRequired, ReadOnly

from backend.domain.categories import ProductHorizonBrowserCategory


class _ExpectedPlacementRevision(TypedDict):
    objectId: ReadOnly[str]
    revision: ReadOnly[int]


class ProductPlacementTransportRequest(TypedDict):
    objectIds: Sequence[str]
    destinationParentId: str
    horizon: ProductHorizonBrowserCategory
    beforeObjectId: str | None
    # Includes all moved objects, the destination parent and any before target.
    expectedRevisions: Sequence[_ExpectedPlacementRevision]


class _PlacementResponseItem(TypedDict):
    id: ReadOnly[str]
    parentId: ReadOnly[str]
    horizon: ReadOnly[ProductHorizonBrowserCategory]
    rank: ReadOnly[str | int | float | None]
    revision: ReadOnly[int]
    # Omitted when this relationship is not disclosed; null means no default.
    defaultProjectId: NotRequired[ReadOnly[str | None]]


class _PlacementResponseGroup(TypedDict):
    parentId: ReadOnly[str]
    horizon: ReadOnly[ProductHorizonBrowserCategory]
    role: ReadOnly[Literal["source", "destination", "source_and_destination"]]


class ProductPlacementTransportResponse(TypedDict):
    items: Sequence[_PlacementResponseItem]
    groups: Sequence[_PlacementResponseGroup]
    activityId: str
    affectedObjectIds: Sequence[str]


class InitiativeLaneOrderTransportRequest(TypedDict):
    direction: Literal["up", "down"]
    revision: int
    expectedSibling: _ExpectedPlacementRevision


class _InitiativeOrderResponseItem(TypedDict):
    id: ReadOnly[str]
    revision: ReadOnly[int]


class InitiativeLaneOrderTransportResponse(TypedDict):
    direction: Literal["up", "down"]
    initiatives: Sequence[_InitiativeOrderResponseItem]
    activityId: str
    affectedObjectIds: Sequence[str]


class _EmptyQueryParams(TypedDict):
    pass


class _ProductPathParams(TypedDict):
    workspace_id: str
    product_id: str


class _InitiativePathParams(_ProductPathParams):
    initiative_id: str


class _ProductPlacementHttpTransportContract(TypedDict):
    method: Literal["POST"]
    path: Literal["/api/workspaces/{workspace_id}/products/{product_id}/moves"]
    pathParams: _ProductPathParams
    queryParams: _EmptyQueryParams
    requestBody: ProductPlacementTransportRequest
    responseBody: ProductPlacementTransportResponse


class _InitiativeLaneOrderHttpTransportContract(TypedDict):
    method: Literal["POST"]
    path: Literal[
        "/api/workspaces/{workspace_id}/products/{product_id}/initiatives/{initiative_id}/lane-order"
    ]
    pathParams: _InitiativePathParams
    queryParams: _EmptyQueryParams
    requestBody: InitiativeLaneOrderTransportRequest
    responseBody: InitiativeLaneOrderTransportResponse


ProductOrganizationHttpTransportContract: TypeAlias = (
    _ProductPlacementHttpTransportContract | _InitiativeLaneOrderHttpTransportContract
)

__all__ = [
    "ProductPlacementTransportResponse",
    "ProductOrganizationHttpTransportContract",
    "InitiativeLaneOrderTransportResponse",
    "InitiativeLaneOrderTransportRequest",
    "ProductPlacementTransportRequest",
]
