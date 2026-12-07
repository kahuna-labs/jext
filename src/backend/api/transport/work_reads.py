from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Literal, TypeAlias, cast

from typing_extensions import NotRequired, TypedDict

from backend.contracts.json_values import JsonValue
from backend.contracts.projections import (
    DerivedTaskPointTotalBrowserValue,
    ScopedControlAccessBrowserProjection,
)
from backend.domain.categories import (
    ProductHorizonBrowserCategory,
    TaskWorkflowBrowserCategory,
)

__all__ = [
    "ProductContentReadHttpTransportContract",
    "ProductHierarchyTransportQuery",
    "DeliveryWorkTransportQuery",
    "DeliveryWorkReadHttpTransportContract",
    "WorkItemTransportProjection",
    "ProductHierarchyTransportPage",
    "DeliveryWorkTransportPage",
    "PlanningAvailableWorkQuery",
    "PlanningAvailableWorkTransportPage",
    "PlanningAvailableWorkHttpTransportContract",
    "InspectionContextQuery",
    "InspectionDetailSelection",
    "ActivityTransportResponse",
    "AttachmentMetadataTransportResponse",
    "InspectionDetailsTransportResponse",
    "InspectionDetailHttpTransportContract",
    "ProductHierarchyFilters",
    "ProductPersonaTransportProjection",
    "ProductContentCreateTransportRequest",
    "ProductContentUpdateTransportRequest",
    "ProductContentTransportResponse",
    "ProductContentMutationTransportContract",
    "ProductSplitTransportRequest",
    "ProductSplitTransportResponse",
    "ProductSplitTransportContract",
    "ProductDeleteTransportRequest",
    "ProductDeleteTransportResponse",
    "ProductDeleteTransportContract",
    "ProductPersonaTransportFields",
    "ProductPersonaCreateTransportRequest",
    "ProductPersonaUpdateTransportRequest",
    "ProductPersonaReadTransportResponse",
    "ProductPersonaSaveTransportResponse",
    "ProductPersonaTransportContract",
    "ProposedWorkTransportQuery",
    "ProposedWorkTransportResponse",
    "TaskContentTransportRequest",
    "TaskContentTransportResponse",
    "TaskCreateTransportRequest",
    "TaskCreateTransportResponse",
    "TaskEstimateTransportRequest",
    "TaskEstimateTransportResponse",
    "DeliveryTaskWriteHttpTransportContract",
    "task_content_persistence_fields",
    "task_create_persistence_fields",
    "parse_product_hierarchy_query",
]


class ProductHierarchyFilters(TypedDict):
    # Combined with AND. Horizon applies to Epic/Story matches. Search matches
    # disclosed title, workKey or canonical ID after trim and Unicode casefold.
    # Return matches and their in-branch ancestors in hierarchy order. Before
    # filtering, the caller must authorize the fields used for matching.
    horizon: NotRequired[ProductHorizonBrowserCategory]
    search: NotRequired[str]


class ProductHierarchyTransportQuery(TypedDict):
    # No branch selects the Product root. branchType requires branchId; a
    # branchId without type is accepted only when it is unambiguous.
    branchType: NotRequired[Literal["product", "initiative", "epic", "story", "task"]]
    branchId: NotRequired[str]
    # JSON-serialized ProductHierarchyFilters; unknown keys are rejected.
    filters: NotRequired[str]
    pageSize: NotRequired[int]  # Positive; defaults to 50.
    continuation: NotRequired[str]


class DeliveryWorkTransportQuery(TypedDict):
    # Continuations are scoped to this collection and the delivery origin.
    collection: Literal["board_tasks", "outline_stories"]
    continuation: NotRequired[str]


class _EpicContext(TypedDict):
    id: str
    workKey: NotRequired[str]
    title: NotRequired[str]


class _WorkControlRestriction(TypedDict):
    action: str
    field: str | None
    relationship: str | None
    restrictions: Sequence[str]


class _StoryAdmission(TypedDict):
    storyId: str
    projectId: NotRequired[str]
    sprintId: NotRequired[str]


class _MembershipRevision(TypedDict):
    resourceType: Literal["story", "sprint", "task", "story_proposal", "sprint_story_membership", "sprint_task_membership"]
    resourceId: str
    revision: int


class WorkItemTransportProjection(TypedDict):
    productId: NotRequired[str]
    objectType: Literal["initiative", "epic", "story", "task"]
    id: str
    revision: float
    parentId: NotRequired[str]
    workKey: NotRequired[str]
    title: NotRequired[str]
    description: NotRequired[str]
    notes: NotRequired[str]
    businessValue: NotRequired[str]
    narrative: NotRequired[str]
    acceptanceCriteria: NotRequired[str]
    completionCriteria: NotRequired[str]
    personaId: NotRequired[str | None]
    personaChoicesControl: NotRequired[ScopedControlAccessBrowserProjection]
    defaultProjectId: NotRequired[str | None]
    productComplete: NotRequired[bool]
    epic: NotRequired[_EpicContext]
    rank: NotRequired[str | int | float | None]
    horizon: NotRequired[ProductHorizonBrowserCategory]
    ownerId: NotRequired[str | None]
    workflowStatus: NotRequired[TaskWorkflowBrowserCategory]
    completionPercentage: NotRequired[float]
    completed: NotRequired[bool]
    blocked: NotRequired[bool]
    reassignmentPending: NotRequired[bool]
    taskPoints: NotRequired[float | None]
    provisionalStoryPoints: NotRequired[float | None]
    derivedTaskPoints: NotRequired[DerivedTaskPointTotalBrowserValue]
    # Omitted if undisclosed; null is a disclosed absence of a proposal.
    proposal: NotRequired[_DisclosedProposal | None]
    admissions: NotRequired[Sequence[_StoryAdmission]]
    # Complete authorized revision basis for the applicable membership command.
    membershipRevisions: NotRequired[Sequence[_MembershipRevision]]
    controls: Sequence[ScopedControlAccessBrowserProjection]
    # Only separately disclosed restrictions; never a substitute for controls.
    restrictions: NotRequired[Sequence[_WorkControlRestriction]]


class ProductPersonaTransportProjection(TypedDict):
    id: str
    revision: int
    name: NotRequired[str]
    description: NotRequired[str]
    attributes: NotRequired[dict[str, JsonValue]]
    controls: Sequence[ScopedControlAccessBrowserProjection]


class _ProductHierarchySelection(TypedDict):
    # Echo the parsed request (null for omitted branch selectors), not a
    # server-inferred branch type or a casefolded search string.
    branchType: Literal["product", "initiative", "epic", "story", "task"] | None
    branchId: str | None
    filters: ProductHierarchyFilters
    pageSize: int


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate hierarchy filter")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


def parse_product_hierarchy_query(
    query: Mapping[str, str], *, product_id: str
) -> tuple[_ProductHierarchySelection, str | None]:
    """Validate serialized hierarchy scope; the HTTP caller rejects duplicates."""
    if set(query) - {"branchType", "branchId", "filters", "pageSize", "continuation"}:
        raise ValueError("Unsupported hierarchy query parameter")
    branch_type = query.get("branchType")
    branch_id = query.get("branchId")
    if branch_type is not None and branch_type not in {"product", "initiative", "epic", "story", "task"}:
        raise ValueError("Invalid hierarchy branch type")
    if branch_id is not None and (not branch_id or branch_id != branch_id.strip()):
        raise ValueError("Invalid hierarchy branch identity")
    if branch_type is not None and branch_id is None:
        raise ValueError("A branch type requires a branch identity")
    if branch_type == "product" and branch_id != product_id:
        raise ValueError("Product branch does not match the selected Product")
    raw_size = query.get("pageSize")
    if raw_size is not None and (not raw_size.isascii() or not raw_size.isdigit() or not 0 < int(raw_size) <= (1 << 53) - 1):
        raise ValueError("Invalid hierarchy page size")
    page_size = int(raw_size) if raw_size is not None else 50
    filters: ProductHierarchyFilters = {}
    if "filters" in query:
        try:
            raw_filters: object = json.loads(
                query["filters"], object_pairs_hook=_unique_json_object,
                parse_constant=_reject_json_constant,
            )
        except (ValueError, TypeError) as exc:
            raise ValueError("Invalid hierarchy filters") from exc
        if not isinstance(raw_filters, dict) or set(raw_filters) - {"horizon", "search"}:
            raise ValueError("Unsupported hierarchy filter")
        if "horizon" in raw_filters:
            horizon = raw_filters["horizon"]
            if horizon not in ("now", "next", "later", "done"):
                raise ValueError("Invalid hierarchy horizon filter")
            filters["horizon"] = cast(ProductHorizonBrowserCategory, horizon)
        if "search" in raw_filters:
            search = raw_filters["search"]
            if not isinstance(search, str):
                raise ValueError("Invalid hierarchy search filter")
            filters["search"] = search
    continuation = query.get("continuation")
    if continuation is not None and (not continuation or continuation != continuation.strip()):
        raise ValueError("Invalid hierarchy continuation")
    return {
        "branchType": cast(Literal["product", "initiative", "epic", "story", "task"] | None, branch_type),
        "branchId": branch_id,
        "filters": filters,
        "pageSize": page_size,
    }, continuation


class _ProductHierarchyProduct(TypedDict, total=False):
    revision: int
    controls: Sequence[ScopedControlAccessBrowserProjection]
    name: str
    goal: str
    summary: str


class ProductHierarchyTransportPage(TypedDict):
    actorId: str
    workspaceId: str
    productId: str
    selection: _ProductHierarchySelection
    # Product fields are independently disclosed for the selected Product.
    product: NotRequired[_ProductHierarchyProduct]
    items: Sequence[WorkItemTransportProjection]
    # Omitted if Persona disclosure is not available, not an empty collection.
    personas: NotRequired[Sequence[ProductPersonaTransportProjection]]
    derivedTaskPoints: DerivedTaskPointTotalBrowserValue
    complete: bool
    continuation: str | None


class ProductContentCreateTransportRequest(TypedDict):
    parentId: str
    fields: dict[str, JsonValue]
    operationId: NotRequired[str]


class ProductContentUpdateTransportRequest(TypedDict):
    fields: dict[str, JsonValue]
    expectedRevision: int
    operationId: NotRequired[str]


class ProductContentTransportResponse(TypedDict):
    objectType: Literal["initiative", "epic", "story", "task"]
    objectId: str
    productId: str
    parentId: str | None
    changedFields: Sequence[str]
    revision: int
    created: bool
    affectedScopes: Sequence[dict[str, JsonValue]]
    activityId: str | None


class _SplitReplacement(TypedDict):
    title: str
    fields: dict[str, JsonValue]


class ProductSplitTransportRequest(TypedDict):
    expectedRevision: int
    # Two to 50 ordered, nonempty named replacements.
    results: Sequence[_SplitReplacement]


class _SplitResponseBase(TypedDict):
    sourceId: str
    parentId: str
    replacementIds: Sequence[str]


class _StorySplitResponse(_SplitResponseBase):
    sourceType: Literal["story"]
    parentType: Literal["epic"]
    # Existing Tasks are retained under the first replacement Story.
    taskIds: Sequence[str]


class _TaskSplitResponse(_SplitResponseBase):
    sourceType: Literal["task"]
    parentType: Literal["story"]


ProductSplitTransportResponse: TypeAlias = _StorySplitResponse | _TaskSplitResponse


class ProductDeleteTransportRequest(TypedDict):
    expectedRevision: int


class _DeleteResponseBase(TypedDict):
    sourceId: str
    parentId: str
    productId: str


class _InitiativeDeleteResponse(_DeleteResponseBase):
    sourceType: Literal["initiative"]
    parentType: Literal["product"]


class _EpicDeleteResponse(_DeleteResponseBase):
    sourceType: Literal["epic"]
    parentType: Literal["initiative"]


class _StoryDeleteResponse(_DeleteResponseBase):
    sourceType: Literal["story"]
    parentType: Literal["epic"]


class _TaskDeleteResponse(_DeleteResponseBase):
    sourceType: Literal["task"]
    parentType: Literal["story"]


ProductDeleteTransportResponse: TypeAlias = (
    _InitiativeDeleteResponse | _EpicDeleteResponse | _StoryDeleteResponse | _TaskDeleteResponse
)


class ProductPersonaTransportFields(TypedDict):
    name: str
    description: str
    attributes: dict[str, JsonValue]


class _ProductPersonaPartialFields(TypedDict, total=False):
    name: str
    description: str
    attributes: dict[str, JsonValue]


class ProductPersonaCreateTransportRequest(TypedDict):
    fields: ProductPersonaTransportFields


class ProductPersonaUpdateTransportRequest(TypedDict):
    fields: _ProductPersonaPartialFields
    expectedRevision: int


class ProductPersonaReadTransportResponse(TypedDict):
    personas: Sequence[ProductPersonaTransportProjection]


class ProductPersonaSaveTransportResponse(TypedDict):
    id: str
    productId: str
    changedFields: Sequence[Literal["name", "description", "attributes"]]
    revision: int


class DeliveryWorkTransportPage(TypedDict):
    items: Sequence[WorkItemTransportProjection]
    continuation: str | None
    # Null is a failed/unavailable totals read, distinct from an empty total.
    derivedTaskPoints: DerivedTaskPointTotalBrowserValue | None


class ProposedWorkTransportQuery(TypedDict):
    continuation: NotRequired[str]


class _ProposalRemovalDecision(TypedDict):
    productId: str
    sourceControl: ScopedControlAccessBrowserProjection
    projectControl: ScopedControlAccessBrowserProjection


class _ProposedWorkItem(TypedDict):
    proposalId: str
    proposalRevision: int
    storyId: str
    storyRevision: int
    projectId: str
    sprintId: str
    projectRevision: NotRequired[int]
    sprintRevision: NotRequired[int]
    # Null means eligibility is currently unavailable, not ineligible.
    eligible: bool | None
    story: WorkItemTransportProjection
    # Omitted if undisclosed; null is a disclosed unestimated value.
    provisionalPoints: NotRequired[float | None]
    controls: Sequence[ScopedControlAccessBrowserProjection]
    proposalRemoval: NotRequired[_ProposalRemovalDecision]


class ProposedWorkTransportResponse(TypedDict):
    actorId: str
    workspaceId: str
    projectId: str
    sprintId: str
    items: Sequence[_ProposedWorkItem]
    # Null means the aggregate/count cannot be established, not zero.
    provisionalPoints: float | None
    unestimatedStoryCount: int | None
    provisionalTotalComplete: bool
    complete: bool
    continuation: str | None


class _TaskContentFields(TypedDict, total=False):
    title: str
    description: str
    completionCriteria: str


# Map completionCriteria to the repository's completion_criteria key; title
# and description retain their names. At least one approved field is required.
class TaskContentTransportRequest(TypedDict):
    fields: _TaskContentFields
    expectedRevision: int


class TaskContentTransportResponse(TypedDict):
    taskId: str
    projectId: str
    sprintId: str
    changedFields: _TaskContentFields
    revision: int
    activityId: str


class _TaskCreateFields(TypedDict):
    workKey: str
    title: str
    description: str
    completionCriteria: str


class TaskCreateTransportRequest(TypedDict):
    fields: _TaskCreateFields
    expectedStoryRevision: int


def task_content_persistence_fields(fields: _TaskContentFields) -> dict[str, JsonValue]:
    """Map validated, authorized content fields to saveTaskContent keys."""
    names = {"title": "title", "description": "description", "completionCriteria": "completion_criteria"}
    if not fields:
        raise ValueError("Invalid Task content fields")
    result: dict[str, JsonValue] = {}
    for key, value in fields.items():
        if key not in names or not isinstance(value, str):
            raise ValueError("Invalid Task content fields")
        result[names[key]] = value
    return result


def task_create_persistence_fields(request: TaskCreateTransportRequest) -> dict[str, JsonValue]:
    """Map authorized content to createTask's complete, initial Task fields."""
    fields = request["fields"]
    if set(fields) != {"workKey", "title", "description", "completionCriteria"} or not all(
        isinstance(value, str) for value in fields.values()
    ):
        raise ValueError("Invalid Task creation fields")
    return {
        "work_key": fields["workKey"],
        "title": fields["title"],
        "description": fields["description"],
        "completion_criteria": fields["completionCriteria"],
        "story_points": None,
        "workflow_status": "backlog",
        "completion_percentage": 0,
        "completed": False,
        "owner_id": None,
        "blocked": False,
        "reassignment_pending": False,
        "reassignment_original_owner_id": None,
    }


# Creation does not grant separate estimate, owner or workflow authority.
class _CreatedTaskMembership(TypedDict):
    taskId: str
    storyId: str
    sprintId: str
    revision: int


class TaskCreateTransportResponse(TypedDict):
    taskId: str
    storyId: str
    projectId: str
    sprintId: str
    revision: int
    # Null means no membership was created; a proposal is not admission.
    membership: _CreatedTaskMembership | None


class TaskEstimateTransportRequest(TypedDict):
    points: float | None
    expectedRevision: int


class TaskEstimateTransportResponse(TypedDict):
    taskId: str
    projectId: str
    sprintId: str
    points: float | None
    revision: int


# Query values are URL parameters. `filters`, when supplied, is a JSON object;
# an omitted projectId selects all authorized Projects. The cursor is bound to
# the authenticated actor, workspace and the complete normalized selection.
class PlanningAvailableWorkQuery(TypedDict):
    projectId: NotRequired[str]
    initiativeId: NotRequired[str]
    epicId: NotRequired[str]
    filters: NotRequired[str]
    search: NotRequired[str]
    collection: NotRequired[str]
    pageSize: NotRequired[int]
    continuation: NotRequired[str]


class _PlanningSelection(TypedDict):
    projectId: str | None
    initiativeId: str | None
    epicId: str | None
    filters: dict[str, JsonValue]
    search: str
    collection: str | None
    pageSize: int


class _DisclosedProposal(TypedDict):
    proposalId: str
    storyId: str
    projectId: str
    sprintId: str
    revision: int
    projectRevision: NotRequired[int]
    sprintRevision: NotRequired[int]
    eligible: bool | None


class _PlanningProposalSource(TypedDict):
    projectId: str
    control: ScopedControlAccessBrowserProjection
    projectControl: ScopedControlAccessBrowserProjection


class _PlanningWorkEntry(TypedDict):
    item: WorkItemTransportProjection
    proposalSources: NotRequired[Sequence[_PlanningProposalSource]]
    # Rank is omitted when undisclosed; null means an authorized unranked item.
    rank: NotRequired[str | int | float | None]
    proposal: NotRequired[_DisclosedProposal | None]


class PlanningAvailableWorkTransportPage(TypedDict):
    actorId: str
    workspaceId: str
    selection: _PlanningSelection
    entries: Sequence[_PlanningWorkEntry]
    complete: bool
    continuation: str | None


class _ProductInspectionContext(TypedDict):
    context: Literal["product"]
    productId: str


class _DeliveryInspectionContext(TypedDict):
    context: Literal["delivery"]
    projectId: str
    sprintId: str


InspectionContextQuery: TypeAlias = _ProductInspectionContext | _DeliveryInspectionContext


class _InspectionIdentity(TypedDict):
    actorId: str
    workspaceId: str
    objectId: str


class _ProductInspectionSelection(_InspectionIdentity, _ProductInspectionContext):
    objectType: Literal["initiative", "epic", "story", "task"]


class _DeliveryInspectionSelection(_InspectionIdentity, _DeliveryInspectionContext):
    objectType: Literal["story", "task"]


InspectionDetailSelection: TypeAlias = _ProductInspectionSelection | _DeliveryInspectionSelection


class _WorkActivity(TypedDict):
    id: str
    actorId: str
    action: str
    recordedAtUtc: str
    # Omission means values were not disclosed; null is a disclosed absent value.
    before: NotRequired[dict[str, JsonValue] | None]
    after: NotRequired[dict[str, JsonValue] | None]


class _AllowedActivity(TypedDict):
    outcome: Literal["allowed"]
    selection: InspectionDetailSelection
    activities: Sequence[_WorkActivity]


class _InspectionNotAllowed(TypedDict):
    outcome: Literal["denied", "unavailable"]
    selection: InspectionDetailSelection


ActivityTransportResponse: TypeAlias = _AllowedActivity | _InspectionNotAllowed


class _AttachmentMetadata(TypedDict):
    id: str
    # Only metadata supplied and permitted by the authorized integration.
    metadata: dict[str, JsonValue]


class _AllowedAttachments(TypedDict):
    outcome: Literal["allowed"]
    selection: InspectionDetailSelection
    attachments: Sequence[_AttachmentMetadata]


AttachmentMetadataTransportResponse: TypeAlias = _AllowedAttachments | _InspectionNotAllowed


class InspectionDetailsTransportResponse(TypedDict):
    # Omission means that panel was not requested; results remain independent.
    activity: NotRequired[ActivityTransportResponse]
    attachments: NotRequired[AttachmentMetadataTransportResponse]


class _EmptyTransportParams(TypedDict):
    pass


class _WorkspacePathParams(TypedDict):
    workspace_id: str


class _InspectionPathParams(_WorkspacePathParams):
    object_type: Literal["initiative", "epic", "story", "task"]
    object_id: str


class PlanningAvailableWorkHttpTransportContract(TypedDict):
    method: Literal["GET"]
    path: Literal["/api/workspaces/{workspace_id}/planning/available-work"]
    pathParams: _WorkspacePathParams
    queryParams: PlanningAvailableWorkQuery
    requestBody: None
    responseBody: PlanningAvailableWorkTransportPage


class _ActivityReadContract(TypedDict):
    method: Literal["GET"]
    path: Literal["/api/workspaces/{workspace_id}/work/{object_type}/{object_id}/activity"]
    pathParams: _InspectionPathParams
    queryParams: InspectionContextQuery
    requestBody: None
    responseBody: ActivityTransportResponse


class _AttachmentReadContract(TypedDict):
    method: Literal["GET"]
    path: Literal["/api/workspaces/{workspace_id}/work/{object_type}/{object_id}/attachments"]
    pathParams: _InspectionPathParams
    queryParams: InspectionContextQuery
    requestBody: None
    responseBody: AttachmentMetadataTransportResponse


InspectionDetailHttpTransportContract: TypeAlias = _ActivityReadContract | _AttachmentReadContract


class _ProductPathParams(TypedDict):
    workspace_id: str
    product_id: str


class _ProductObjectPathParams(_ProductPathParams):
    object_type: Literal["initiative", "epic", "story", "task"]
    object_id: str


class _ProductCreateObjectPathParams(_ProductPathParams):
    object_type: Literal["initiative", "epic", "story", "task"]


class _ProductContentCreateContract(TypedDict):
    method: Literal["POST"]
    path: Literal["/api/workspaces/{workspace_id}/products/{product_id}/objects/{object_type}"]
    pathParams: _ProductCreateObjectPathParams
    queryParams: _EmptyTransportParams
    requestBody: ProductContentCreateTransportRequest
    responseBody: ProductContentTransportResponse


class _ProductContentUpdateContract(TypedDict):
    method: Literal["PATCH"]
    path: Literal["/api/workspaces/{workspace_id}/products/{product_id}/objects/{object_type}/{object_id}"]
    pathParams: _ProductObjectPathParams
    queryParams: _EmptyTransportParams
    requestBody: ProductContentUpdateTransportRequest
    responseBody: ProductContentTransportResponse


ProductContentMutationTransportContract: TypeAlias = _ProductContentCreateContract | _ProductContentUpdateContract


class _ProductSplitPathParams(_ProductPathParams):
    object_type: Literal["story", "task"]
    object_id: str


class ProductSplitTransportContract(TypedDict):
    method: Literal["POST"]
    path: Literal["/api/workspaces/{workspace_id}/products/{product_id}/objects/{object_type}/{object_id}/split"]
    pathParams: _ProductSplitPathParams
    queryParams: _EmptyTransportParams
    requestBody: ProductSplitTransportRequest
    responseBody: ProductSplitTransportResponse


class ProductDeleteTransportContract(TypedDict):
    method: Literal["DELETE"]
    path: Literal["/api/workspaces/{workspace_id}/products/{product_id}/objects/{object_type}/{object_id}"]
    pathParams: _ProductObjectPathParams
    queryParams: _EmptyTransportParams
    requestBody: ProductDeleteTransportRequest
    responseBody: ProductDeleteTransportResponse


class _ProductPersonaPathParams(_ProductPathParams):
    persona_id: str


class _PersonaCollectionReadContract(TypedDict):
    method: Literal["GET"]
    path: Literal["/api/workspaces/{workspace_id}/products/{product_id}/personas"]
    pathParams: _ProductPathParams
    queryParams: _EmptyTransportParams
    requestBody: None
    responseBody: ProductPersonaReadTransportResponse


class _PersonaItemReadContract(TypedDict):
    method: Literal["GET"]
    path: Literal["/api/workspaces/{workspace_id}/products/{product_id}/personas/{persona_id}"]
    pathParams: _ProductPersonaPathParams
    queryParams: _EmptyTransportParams
    requestBody: None
    responseBody: ProductPersonaReadTransportResponse


class _PersonaCreateContract(TypedDict):
    method: Literal["POST"]
    path: Literal["/api/workspaces/{workspace_id}/products/{product_id}/personas"]
    pathParams: _ProductPathParams
    queryParams: _EmptyTransportParams
    requestBody: ProductPersonaCreateTransportRequest
    responseBody: ProductPersonaSaveTransportResponse


class _PersonaUpdateContract(TypedDict):
    method: Literal["PATCH"]
    path: Literal["/api/workspaces/{workspace_id}/products/{product_id}/personas/{persona_id}"]
    pathParams: _ProductPersonaPathParams
    queryParams: _EmptyTransportParams
    requestBody: ProductPersonaUpdateTransportRequest
    responseBody: ProductPersonaSaveTransportResponse


ProductPersonaTransportContract: TypeAlias = (
    _PersonaCollectionReadContract | _PersonaItemReadContract | _PersonaCreateContract | _PersonaUpdateContract
)


class _ProductHierarchyReadContract(TypedDict):
    method: Literal["GET"]
    path: Literal["/api/workspaces/{workspace_id}/products/{product_id}/hierarchy"]
    pathParams: _ProductPathParams
    queryParams: ProductHierarchyTransportQuery
    requestBody: None
    responseBody: ProductHierarchyTransportPage


class _ProductObjectReadContract(TypedDict):
    method: Literal["GET"]
    path: Literal[
        "/api/workspaces/{workspace_id}/products/{product_id}/objects/{object_type}/{object_id}"
    ]
    pathParams: _ProductObjectPathParams
    queryParams: _EmptyTransportParams
    requestBody: None
    responseBody: WorkItemTransportProjection


ProductContentReadHttpTransportContract: TypeAlias = (
    _ProductHierarchyReadContract | _ProductObjectReadContract
)


class _DeliverySprintPathParams(TypedDict):
    workspace_id: str
    project_id: str
    sprint_id: str


class _DeliveryObjectPathParams(_DeliverySprintPathParams):
    object_type: Literal["story", "task"]
    object_id: str


class _DeliveryTaskPathParams(_DeliverySprintPathParams):
    task_id: str


class _DeliveryStoryPathParams(_DeliverySprintPathParams):
    story_id: str


class _TaskContentWriteContract(TypedDict):
    method: Literal["PATCH"]
    path: Literal["/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/tasks/{task_id}/content"]
    pathParams: _DeliveryTaskPathParams
    queryParams: _EmptyTransportParams
    requestBody: TaskContentTransportRequest
    responseBody: TaskContentTransportResponse


class _TaskCreateContract(TypedDict):
    method: Literal["POST"]
    path: Literal["/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/stories/{story_id}/tasks"]
    pathParams: _DeliveryStoryPathParams
    queryParams: _EmptyTransportParams
    requestBody: TaskCreateTransportRequest
    responseBody: TaskCreateTransportResponse


class _TaskEstimateWriteContract(TypedDict):
    method: Literal["PUT"]
    path: Literal["/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/tasks/{task_id}/estimate"]
    pathParams: _DeliveryTaskPathParams
    queryParams: _EmptyTransportParams
    requestBody: TaskEstimateTransportRequest
    responseBody: TaskEstimateTransportResponse


DeliveryTaskWriteHttpTransportContract: TypeAlias = (
    _TaskContentWriteContract | _TaskCreateContract | _TaskEstimateWriteContract
)


class _DeliveryWorkReadContract(TypedDict):
    method: Literal["GET"]
    path: Literal[
        "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/work"
    ]
    pathParams: _DeliverySprintPathParams
    queryParams: DeliveryWorkTransportQuery
    requestBody: None
    responseBody: DeliveryWorkTransportPage


class _DeliveryObjectReadContract(TypedDict):
    method: Literal["GET"]
    path: Literal[
        "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/objects/{object_type}/{object_id}"
    ]
    pathParams: _DeliveryObjectPathParams
    queryParams: _EmptyTransportParams
    requestBody: None
    responseBody: WorkItemTransportProjection


class _DeliveryProposedWorkReadContract(TypedDict):
    method: Literal["GET"]
    path: Literal["/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/proposed-work"]
    pathParams: _DeliverySprintPathParams
    queryParams: ProposedWorkTransportQuery
    requestBody: None
    responseBody: ProposedWorkTransportResponse


DeliveryWorkReadHttpTransportContract: TypeAlias = (
    _DeliveryWorkReadContract | _DeliveryObjectReadContract | _DeliveryProposedWorkReadContract
)
