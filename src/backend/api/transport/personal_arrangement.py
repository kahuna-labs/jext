from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, NoReturn, TypeAlias

from typing_extensions import TypedDict

from backend.domain.categories import TaskWorkflowBrowserCategory
from backend.domain.personal_arrangement import (
    PERSONAL_ARRANGEMENT_ABSENT_REVISION as PERSONAL_ARRANGEMENT_ABSENT_REVISION,
)


class PersonalArrangementTransportRequest(TypedDict):
    collapsedColumns: Sequence[TaskWorkflowBrowserCategory]
    # -1 creates only if absent; otherwise a nonnegative integral revision
    # updates only the matching record. JSON null is not a revision.
    revision: int | float


class PersonalArrangementTransportResponse(TypedDict):
    workspaceId: str
    accountId: str
    personalContext: str
    collapsedColumns: Sequence[TaskWorkflowBrowserCategory]
    revision: int | float


class _PersonalArrangementPathParams(TypedDict):
    workspace_id: str
    personal_context: str


class _PersonalArrangementGetContract(TypedDict):
    method: Literal["GET"]
    path: Literal[
        "/api/workspaces/{workspace_id}/personal-arrangements/{personal_context}"
    ]
    pathParams: _PersonalArrangementPathParams
    queryParams: dict[str, NoReturn]
    requestBody: None
    # An authorized absent arrangement is a virtual empty response with
    # revision -1; GET does not create a persistent record.
    responseStatus: Literal[200]
    responseBody: PersonalArrangementTransportResponse


_PersonalArrangementPutHeaders = TypedDict(
    "_PersonalArrangementPutHeaders", {"X-CSRF-Token": str}
)


class _PersonalArrangementPutContract(TypedDict):
    method: Literal["PUT"]
    path: Literal[
        "/api/workspaces/{workspace_id}/personal-arrangements/{personal_context}"
    ]
    pathParams: _PersonalArrangementPathParams
    queryParams: dict[str, NoReturn]
    headers: _PersonalArrangementPutHeaders
    requestBody: PersonalArrangementTransportRequest
    # Creation stores revision 0; an update returns its incremented revision.
    # A failed creation precondition or stale revision returns HTTP 409.
    responseStatus: Literal[200]
    responseBody: PersonalArrangementTransportResponse


PersonalArrangementHttpTransportContract: TypeAlias = (
    _PersonalArrangementGetContract | _PersonalArrangementPutContract
)
