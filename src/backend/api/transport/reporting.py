from collections.abc import Mapping, Sequence
from typing import Annotated, Literal, TypeAlias

from pydantic import Field
from typing_extensions import NotRequired, ReadOnly, TypedDict

from backend.contracts.coordination_values import AcceptedDeliveryReportSelectionBrowserValue
from backend.contracts.json_values import BrowserJsonValue
from backend.contracts.projections import (
    ProductOwnerCandidateRuntimeReadModel,
    ScopedControlAccessBrowserProjection,
)


class _DeliveryReportDateRange(TypedDict):
    startUtcDate: ReadOnly[str]
    endUtcDate: ReadOnly[str]


class _DeliveryReportUtcTimeCutoff(TypedDict):
    kind: ReadOnly[Literal["utcTime"]]
    utcTime: ReadOnly[str]


class _DeliveryReportRecordedEventCutoff(TypedDict):
    kind: ReadOnly[Literal["recordedEvent"]]
    eventId: ReadOnly[str]


class _CommitmentContributorSelection(TypedDict):
    kind: ReadOnly[Literal["commitment"]]
    metric: ReadOnly[Literal["commitment"]]
    sprintId: ReadOnly[str]
    value: ReadOnly[float]


class _PointContributorSelection(TypedDict):
    kind: ReadOnly[Literal["point"]]
    metric: ReadOnly[Literal["burnup", "burndown", "progressBurndown", "velocity"]]
    sprintId: ReadOnly[str]
    utcTime: ReadOnly[str]
    value: ReadOnly[float]


class _ThroughputContributorSelection(TypedDict):
    kind: ReadOnly[Literal["throughputBucket"]]
    metric: ReadOnly[Literal["throughput"]]
    sprintId: ReadOnly[str]
    startUtcTime: ReadOnly[str]
    endUtcTime: ReadOnly[str]
    value: ReadOnly[float]


class _TaskCompletionContributorSelection(TypedDict):
    kind: ReadOnly[Literal["taskCompletion"]]
    metric: ReadOnly[Literal["taskCompletion"]]
    sprintId: ReadOnly[str]


ContributorSelection: TypeAlias = (
    _CommitmentContributorSelection
    | _PointContributorSelection
    | _ThroughputContributorSelection
    | _TaskCompletionContributorSelection
)


class DeliveryReportSelectionTransportRequest(TypedDict):
    """Selected fields of AcceptedDeliveryReportSelectionBrowserValue."""

    projectId: ReadOnly[str | None]
    teamId: ReadOnly[str | None]
    fieldFilters: ReadOnly[Mapping[str, BrowserJsonValue]]
    dateRange: ReadOnly[_DeliveryReportDateRange | None]
    sprintIds: ReadOnly[Sequence[str]]
    comparisonSprintIds: ReadOnly[
        Annotated[Sequence[str], Field(min_length=2, max_length=2)] | None
    ]
    cutoff: ReadOnly[
        _DeliveryReportUtcTimeCutoff | _DeliveryReportRecordedEventCutoff | None
    ]
    contributor: NotRequired[ReadOnly[ContributorSelection | None]]


class ReportMetricSample(TypedDict):
    sprintId: str
    utcTime: str | None
    value: float | None
    available: bool
    complete: bool
    # Current Task-completion counts are per Sprint, not report-wide.
    doneCount: NotRequired[int | None]
    totalCount: NotRequired[int | None]
    # Throughput buckets identify their interval and grouping.
    startUtcTime: NotRequired[str]
    endUtcTime: NotRequired[str]
    grouping: NotRequired[Literal["daily", "weekly", "sprint"]]


class ReportMetric(TypedDict):
    unit: str
    value: float | None
    available: bool
    complete: bool
    samples: Sequence[ReportMetricSample]
    evidenceTime: NotRequired[str | None]
    doneCount: NotRequired[int | None]
    totalCount: NotRequired[int | None]


class ReportComparisonValue(TypedDict):
    firstSprintId: str
    secondSprintId: str
    unit: str
    firstValue: float | None
    secondValue: float | None
    firstComplete: bool
    secondComplete: bool
    difference: float | None
    available: bool
    complete: bool


class _ReportProductContext(TypedDict):
    kind: Literal["product"]
    productId: str


class _ReportDeliveryContext(TypedDict):
    kind: Literal["delivery"]
    projectId: str
    sprintId: str


class ReportContributor(TypedDict):
    id: str
    objectType: Literal["story", "task"]
    revision: int
    parentId: NotRequired[str]
    context: _ReportProductContext | _ReportDeliveryContext
    label: NotRequired[str | None]
    points: NotRequired[float | None]
    percentage: NotRequired[float | None]
    evidenceTime: NotRequired[str | None]
    complete: bool


class ReportExportDecision(TypedDict):
    selection: "_ReportExportSelection"
    access: ScopedControlAccessBrowserProjection
    revisionBasis: Mapping[str, int]


class _ReportExportSelection(AcceptedDeliveryReportSelectionBrowserValue):
    contributor: NotRequired[ContributorSelection | None]


class _ReportRecordedEvent(TypedDict):
    eventId: str
    recordedAtUtc: str


class ReportCurrentRevisionBasis(TypedDict):
    selection: AcceptedDeliveryReportSelectionBrowserValue
    revisions: Mapping[str, int]


class DeliveryReportTransportResponse(TypedDict):
    # The full accepted selection binds both the report and its export decision.
    selection: AcceptedDeliveryReportSelectionBrowserValue
    sprintIds: Sequence[str]
    metrics: Mapping[str, ReportMetric]
    comparisonValues: Mapping[str, ReportComparisonValue] | None
    contributorSelection: ContributorSelection | None
    contributors: Sequence[ReportContributor] | None
    contributorAvailable: bool | None
    contributorComplete: bool | None
    contributorEvidenceTime: str | None
    recordedEvents: Sequence[_ReportRecordedEvent]
    exportDecision: ReportExportDecision | None
    currentRevisionBasis: ReportCurrentRevisionBasis | None


class AuditFilterTransportQuery(TypedDict):
    actorId: NotRequired[str]
    action: NotRequired[str]
    resource: NotRequired[str]


class AuditListTransportQuery(AuditFilterTransportQuery):
    # actorId above filters recorded actors; authentication comes from admission.
    continuation: NotRequired[str]


class _RequestOrigin(TypedDict):
    actorId: str
    workspaceId: str


class AdministrationChoicesTransportQuery(TypedDict):
    resourceType: NotRequired[Literal["account", "product", "project", "team"]]
    resourceId: NotRequired[str]
    productId: NotRequired[str]


class AdministrationChoicesScope(_RequestOrigin, AdministrationChoicesTransportQuery):
    pass


class _AccountChoice(TypedDict):
    accountId: str
    name: str
    revision: int | float
    deactivationDecision: NotRequired[ScopedControlAccessBrowserProjection]


class _NamedChoice(TypedDict):
    id: str
    name: str
    revision: int | float


class _ProjectChoice(_NamedChoice):
    productId: str
    teamId: str
    projectKey: str


class _ProductChoice(_NamedChoice):
    goal: NotRequired[str]
    summary: NotRequired[str]


class _ProjectTeamChoice(TypedDict):
    id: str
    name: str


class _ProjectControls(TypedDict):
    create: NotRequired[ScopedControlAccessBrowserProjection]
    createFields: NotRequired[Sequence[ScopedControlAccessBrowserProjection]]
    createTeam: NotRequired[ScopedControlAccessBrowserProjection]
    edit: Sequence[ScopedControlAccessBrowserProjection]
    replaceTeam: Sequence[ScopedControlAccessBrowserProjection]


class _TeamControls(TypedDict):
    create: NotRequired[ScopedControlAccessBrowserProjection]
    createName: NotRequired[ScopedControlAccessBrowserProjection]
    edit: Sequence[ScopedControlAccessBrowserProjection]
    addMember: Sequence[ScopedControlAccessBrowserProjection]
    removeMember: Sequence[ScopedControlAccessBrowserProjection]


class _WorkspaceMembershipChoice(TypedDict):
    accountId: str


class _TeamMembershipChoice(TypedDict):
    teamId: str
    accountId: str


class _OwnershipChoice(TypedDict):
    id: str
    productId: str
    accountId: str
    revision: int | float


class AdministrationChoicesTransportResponse(TypedDict):
    # Omitted collections were not disclosed; an empty array is authorized empty.
    scope: AdministrationChoicesScope
    accounts: NotRequired[Sequence[_AccountChoice]]
    products: NotRequired[Sequence[_ProductChoice]]
    projects: NotRequired[Sequence[_ProjectChoice]]
    teams: NotRequired[Sequence[_NamedChoice]]
    team: NotRequired[_ProjectTeamChoice | None]
    workspaceMemberships: NotRequired[Sequence[_WorkspaceMembershipChoice]]
    teamMemberships: NotRequired[Sequence[_TeamMembershipChoice]]
    ownerships: NotRequired[Sequence[_OwnershipChoice]]
    productOwnerCandidates: NotRequired[ProductOwnerCandidateRuntimeReadModel]
    controls: NotRequired[Sequence[ScopedControlAccessBrowserProjection]]
    projectControls: NotRequired[_ProjectControls]
    teamControls: NotRequired[_TeamControls]


class AuditEventTransportProjection(TypedDict):
    # All fields except the canonical ID are independently disclosed.
    id: str
    actorId: NotRequired[str]
    action: NotRequired[str]
    resource: NotRequired[str]
    scope: NotRequired[Mapping[str, BrowserJsonValue]]
    recordedAtUtc: NotRequired[str]
    result: NotRequired[str]
    changedValues: NotRequired[Mapping[str, BrowserJsonValue]]
    reason: NotRequired[str | None]


class AuditListTransportPage(TypedDict):
    origin: _RequestOrigin
    filters: AuditFilterTransportQuery
    requestedContinuation: NotRequired[str]
    events: Sequence[AuditEventTransportProjection]
    continuation: str | None


class DeliveryReportArtifactTransportResponse(TypedDict):
    contentType: Literal["application/json"]
    filename: Literal["delivery-report.json"]


class AuditCsvArtifactTransportResponse(TypedDict):
    contentType: Literal["text/csv; charset=utf-8"]
    filename: Literal["audit-events.csv"]


class _WorkspacePathParams(TypedDict):
    workspace_id: str


class _EmptyParams(TypedDict):
    pass


class _DeliveryReportQueryHttpTransportContract(TypedDict):
    method: Literal["POST"]
    path: Literal["/api/workspaces/{workspace_id}/reports/delivery/query"]
    pathParams: _WorkspacePathParams
    queryParams: _EmptyParams
    requestBody: DeliveryReportSelectionTransportRequest
    responseBody: DeliveryReportTransportResponse


class _DeliveryReportExportHttpTransportContract(TypedDict):
    method: Literal["POST"]
    path: Literal["/api/workspaces/{workspace_id}/reports/delivery/export"]
    pathParams: _WorkspacePathParams
    queryParams: _EmptyParams
    requestBody: DeliveryReportSelectionTransportRequest
    # Attachment bytes; content type and filename are response metadata.
    responseBody: bytes


DeliveryReportHttpTransportContract: TypeAlias = (
    _DeliveryReportQueryHttpTransportContract
    | _DeliveryReportExportHttpTransportContract
)


class AuditCsvExportHttpTransportContract(TypedDict):
    method: Literal["GET"]
    path: Literal["/api/workspaces/{workspace_id}/administration/audit-events/export"]
    pathParams: _WorkspacePathParams
    queryParams: AuditFilterTransportQuery
    requestBody: None
    responseBody: bytes


class AuditListHttpTransportContract(TypedDict):
    method: Literal["GET"]
    path: Literal["/api/workspaces/{workspace_id}/administration/audit-events"]
    pathParams: _WorkspacePathParams
    queryParams: AuditListTransportQuery
    requestBody: None
    responseBody: AuditListTransportPage


class AdministrationChoicesHttpTransportContract(TypedDict):
    method: Literal["GET"]
    path: Literal["/api/workspaces/{workspace_id}/administration/choices"]
    pathParams: _WorkspacePathParams
    queryParams: AdministrationChoicesTransportQuery
    requestBody: None
    responseBody: AdministrationChoicesTransportResponse


__all__ = [
    "DeliveryReportTransportResponse",
    "DeliveryReportArtifactTransportResponse",
    "AuditCsvArtifactTransportResponse",
    "AuditCsvExportHttpTransportContract",
    "DeliveryReportHttpTransportContract",
    "AuditFilterTransportQuery",
    "AuditListTransportQuery",
    "AuditEventTransportProjection",
    "AuditListTransportPage",
    "AuditListHttpTransportContract",
    "AdministrationChoicesTransportQuery",
    "AdministrationChoicesScope",
    "AdministrationChoicesTransportResponse",
    "AdministrationChoicesHttpTransportContract",
    "DeliveryReportSelectionTransportRequest",
    "ContributorSelection",
    "ReportMetricSample",
    "ReportMetric",
    "ReportComparisonValue",
    "ReportContributor",
    "ReportExportDecision",
]
