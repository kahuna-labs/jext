from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal, TypeVar, cast
from uuid import uuid4

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.orm import Session

from backend.api.authorized_content_retrieval_controller import AuthorizedContentRetrievalController
from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.api.transport.product_organization import (
    InitiativeLaneOrderTransportRequest,
    InitiativeLaneOrderTransportResponse,
    ProductPlacementTransportRequest,
    ProductPlacementTransportResponse,
)
from backend.contracts.json_values import JsonValue
from backend.domain.categories import AccessDecisionServerCategory, ProductHorizonServerCategory
from backend.domain.invalidation import product_branch_invalidation
from backend.domain.product import (
    EpicPriorityPlacementServerRecord,
    InitiativePlanningLaneServerRecord,
    StoryPlanningIntentServerRecord,
)
from backend.domain.security import SecurityResourceScopeServerValue
from backend.domain.work_activity import CanonicalWorkActivityServerRecord, ProductOrganizationPlacementSnapshot, product_organization_activity
from backend.persistence.live_invalidation_outbox_data_access_manager import InvalidationCueInput, LiveInvalidationOutboxDataAccessManager
from backend.persistence.product_hierarchy_and_ownership_data_access_manager import ProductHierarchyAndOwnershipDataAccessManager
from backend.persistence.sql_alchemy_persistence_boundary import (
    SqlAlchemyPersistenceBoundary,
)
from backend.persistence.work_messages_and_activity_data_access_manager import WorkMessagesAndActivityDataAccessManager
from backend.services.authorization_decision_producer import AuthorizationDecisionProducer

__all__ = [
    "PlacementChange",
    "PlacementResult",
    "PlacementResultGroup",
    "ProductOrganizationController",
]


@dataclass(frozen=True)
class PlacementChange:
    """Product-scoped placement command after resolving its canonical type."""

    workspace_id: str
    product_id: str
    object_type: Literal["epic", "story"]
    object_ids: tuple[str, ...]
    destination_parent_id: str
    horizon: ProductHorizonServerCategory
    before_object_id: str | None
    expected_revisions: Mapping[str, int]


@dataclass(frozen=True)
class PlacementResultGroup:
    parent_id: str
    horizon: ProductHorizonServerCategory
    role: Literal["source", "destination", "source_and_destination"]


@dataclass(frozen=True)
class PlacementResult:
    records: tuple[
        EpicPriorityPlacementServerRecord | StoryPlanningIntentServerRecord, ...
    ]
    groups: tuple[PlacementResultGroup, ...]


_T = TypeVar("_T")

_MOVE_REQUEST = TypeAdapter(ProductPlacementTransportRequest)
_LANE_REQUEST = TypeAdapter(InitiativeLaneOrderTransportRequest)
_MOVE_RESPONSE = TypeAdapter(ProductPlacementTransportResponse)
_LANE_RESPONSE = TypeAdapter(InitiativeLaneOrderTransportResponse)


async def _parse_request(request: Request, adapter: TypeAdapter[_T]) -> _T:
    try:
        return adapter.validate_json(await request.body(), strict=True)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="Invalid organization command") from exc


def _path_id(request: Request, name: str) -> str:
    value = request.path_params[name]
    if not isinstance(value, str) or not value or value != value.strip():
        raise HTTPException(status_code=400, detail="Invalid route context")
    return value


def _validate_move(body: ProductPlacementTransportRequest) -> None:
    object_ids = body["objectIds"]
    if not object_ids or any(not object_id or object_id != object_id.strip() for object_id in object_ids):
        raise HTTPException(status_code=422, detail="Move requires object IDs")
    if len(set(object_ids)) != len(object_ids):
        raise HTTPException(status_code=422, detail="Duplicate move object ID")
    if not body["destinationParentId"] or body["destinationParentId"] != body["destinationParentId"].strip():
        raise HTTPException(status_code=422, detail="Move requires a destination parent")

    before_id = body["beforeObjectId"]
    if before_id is not None and (not before_id or before_id != before_id.strip()):
        raise HTTPException(status_code=422, detail="Invalid insertion reference")
    if before_id in object_ids:
        raise HTTPException(status_code=422, detail="Insertion reference cannot be moved")

    revisions = body["expectedRevisions"]
    revision_ids = [entry["objectId"] for entry in revisions]
    if (
        any(not entry["objectId"] or entry["objectId"] != entry["objectId"].strip()
            or not 0 <= entry["revision"] <= (1 << 53) - 1 for entry in revisions)
        or len(set(revision_ids)) != len(revision_ids)
        or not set(object_ids).issubset(revision_ids)
        or body["destinationParentId"] not in revision_ids
        or (before_id is not None and before_id not in revision_ids)
    ):
        raise HTTPException(status_code=422, detail="Invalid expected revisions")


def _placement_change(
    workspace_id: str,
    product_id: str,
    object_type: Literal["epic", "story"],
    body: ProductPlacementTransportRequest,
) -> PlacementChange:
    """Attach the route scope and resolved source type to a move request."""
    _validate_move(body)
    return PlacementChange(
        workspace_id=workspace_id,
        product_id=product_id,
        object_type=object_type,
        object_ids=tuple(body["objectIds"]),
        destination_parent_id=body["destinationParentId"],
        horizon=ProductHorizonServerCategory(body["horizon"]),
        before_object_id=body["beforeObjectId"],
        expected_revisions={
            entry["objectId"]: entry["revision"]
            for entry in body["expectedRevisions"] if entry["objectId"] != body["destinationParentId"]
        },
    )


def _validate_lane(body: InitiativeLaneOrderTransportRequest) -> None:
    if (
        not 0 <= body["revision"] <= (1 << 53) - 1
        or not body["expectedSibling"]["objectId"]
        or body["expectedSibling"]["objectId"] != body["expectedSibling"]["objectId"].strip()
        or not 0 <= body["expectedSibling"]["revision"] <= (1 << 53) - 1
    ):
        raise HTTPException(status_code=422, detail="Invalid Initiative revision")


def _move_command(body: ProductPlacementTransportRequest) -> dict[str, JsonValue]:
    object_ids: list[JsonValue] = [object_id for object_id in body["objectIds"]]
    revisions: list[JsonValue] = [
        {"objectId": entry["objectId"], "revision": entry["revision"]}
        for entry in body["expectedRevisions"]
    ]
    return {
        "objectIds": object_ids,
        "destinationParentId": body["destinationParentId"],
        "horizon": body["horizon"],
        "beforeObjectId": body["beforeObjectId"],
        "expectedRevisions": revisions,
    }


def _lane_command(
    initiative_id: str, body: InitiativeLaneOrderTransportRequest
) -> dict[str, JsonValue]:
    return {
        "initiativeId": initiative_id,
        "direction": body["direction"],
        "revision": body["revision"],
        "expectedSibling": {
            "objectId": body["expectedSibling"]["objectId"],
            "revision": body["expectedSibling"]["revision"],
        },
    }


def _validate_activity_result(
    activity: CanonicalWorkActivityServerRecord,
    object_type: Literal["initiative", "epic", "story"],
    affected_ids: Sequence[str],
    after_placements: list[JsonValue],
) -> None:
    """Keep the receipt aligned with the one staged organization activity."""
    action = (
        "Initiative lane reordered"
        if object_type == "initiative"
        else "Product placement changed"
    )
    if (
        not activity.id
        or activity.object_type != object_type
        or activity.object_id not in affected_ids
        or activity.action != action
        or activity.before is None
        or activity.after is None
        or activity.before.get("affectedObjectIds") != list(affected_ids)
        or activity.after.get("affectedObjectIds") != list(affected_ids)
        or activity.after.get("placements") != after_placements
    ):
        raise ValueError("Organization result does not match its activity")


class ProductOrganizationController:
    """Handle protected Product organization commands."""

    def __init__(
        self,
        persistence: SqlAlchemyPersistenceBoundary,
        protected_request: FastApiProtectedRequestDependency,
        authorization: AuthorizationDecisionProducer,
        product: ProductHierarchyAndOwnershipDataAccessManager,
        work_activity: WorkMessagesAndActivityDataAccessManager,
        outbox: LiveInvalidationOutboxDataAccessManager,
        authorized_content: AuthorizedContentRetrievalController,
    ) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._authorization = authorization
        self._product = product
        self._work_activity = work_activity
        self._outbox = outbox
        self._authorized_content = authorized_content

    async def _handle(self, request: Request, *, lane: bool) -> Response:
        if request.method != "POST" or request.query_params:
            raise HTTPException(422, "Invalid organization request")
        context = await self._protected_request.protectedRequest(request)
        workspace_id = _path_id(request, "workspace_id")
        product_id = _path_id(request, "product_id")
        if context.workspace_id != workspace_id:
            raise HTTPException(status_code=400, detail="Conflicting workspace context")

        if lane:
            # 
            initiative_id = _path_id(request, "initiative_id")
            lane_body: InitiativeLaneOrderTransportRequest = await _parse_request(
                request, _LANE_REQUEST
            )
            _validate_lane(lane_body)
            command = _lane_command(initiative_id, lane_body)
        else:
            # 
            move_body: ProductPlacementTransportRequest = await _parse_request(
                request, _MOVE_REQUEST
            )
            _validate_move(move_body)
            command = _move_command(move_body)

        def transaction(session: Session) -> dict[str, JsonValue]:
            return self.commitPlacement(
                session, context, workspace_id, product_id, command
            )

        result = await run_in_threadpool(self._persistence.runTransaction, transaction)
        return JSONResponse(content=result)

    async def move(self, request: Request) -> Response:
        return await self._handle(request, lane=False)

    async def orderLane(self, request: Request) -> Response:
        return await self._handle(request, lane=True)

    async def orderInitiativeLane(self, request: Request) -> Response:
        return await self.orderLane(request)

    async def organize(self, request: Request) -> Response:
        return await self._handle(request, lane="initiative_id" in request.path_params)

    def commitPlacement(
        self,
        session: Session,
        context: AdmittedRequestContext,
        workspace_id: str,
        product_id: str,
        command: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        lane_body: InitiativeLaneOrderTransportRequest | None = None
        move_body: ProductPlacementTransportRequest | None = None
        try:
            if "initiativeId" in command:
                if set(command) != {
                    "initiativeId", "direction", "revision", "expectedSibling"
                }:
                    raise HTTPException(status_code=422, detail="Invalid lane command")
                initiative_id = command["initiativeId"]
                if not isinstance(initiative_id, str) or not initiative_id:
                    raise HTTPException(status_code=422, detail="Invalid Initiative ID")
                lane_body = _LANE_REQUEST.validate_python(
                    {
                        "direction": command["direction"],
                        "revision": command["revision"],
                        "expectedSibling": command["expectedSibling"],
                    },
                    strict=True,
                )
                _validate_lane(lane_body)
                if lane_body["expectedSibling"]["objectId"] == initiative_id:
                    raise HTTPException(status_code=422, detail="Invalid Initiative sibling")
            else:
                if set(command) != {
                    "objectIds",
                    "destinationParentId",
                    "horizon",
                    "beforeObjectId",
                    "expectedRevisions",
                }:
                    raise HTTPException(status_code=422, detail="Invalid move command")
                move_body = _MOVE_REQUEST.validate_python(command, strict=True)
                _validate_move(move_body)
        except ValidationError as exc:
            raise HTTPException(
                status_code=422, detail="Invalid organization command"
            ) from exc

        if context.workspace_id != workspace_id:
            raise HTTPException(403, "Workspace context mismatch")
        session_state = self._authorization._current_workspace_session(session, context, workspace_id)
        if session_state == AccessDecisionServerCategory.DENIED:
            raise HTTPException(403, "Workspace session denied")
        if session_state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(503, "Workspace session unavailable")
        scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)

        def check(action: str, kind: str, target: str, *, field: str | None = None,
                  relationship: str | None = None) -> None:
            decision = self._authorization.evaluate(scope, action, session=session, principal_id=context.account_id,
                resource_kind=kind, resource_id=target, field=field, relationship=relationship)
            if (decision.principal_id != context.account_id or decision.workspace_id != workspace_id
                    or decision.action != action or decision.resource_kind != kind or decision.resource_id != target
                    or decision.field != field or decision.relationship != relationship or decision.restrictions):
                raise HTTPException(503, "Organization decision unavailable")
            if decision.decision == AccessDecisionServerCategory.DENIED:
                raise HTTPException(403, "Organization action denied")
            if decision.decision != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(503, "Organization decision unavailable")

        scoped_records: set[tuple[str, str]] = set()

        def readable(kind: str, target: str) -> None:
            for field in (None, "id", "revision"):
                check("product_read", kind, target, field=field)
            if (kind, target) not in scoped_records:
                if kind not in ("initiative", "epic", "story"):
                    raise HTTPException(503, "Invalid Product organization scope")
                item = self._authorized_content.readObjectInSession(session, context, workspace_id=workspace_id,
                    object_type=cast(Literal["initiative", "epic", "story"], kind), object_id=target, product_id=product_id)
                if item is None:
                    raise HTTPException(404, "Product organization object not found")
                scoped_records.add((kind, target))

        def readable_placement(kind: str, target: str) -> None:
            readable(kind, target)
            for field in ("parentId", "horizon", "rank"):
                check("product_read", kind, target, field=field)
            check("product_read", kind, target, relationship="parent")

        def placement(record: InitiativePlanningLaneServerRecord | EpicPriorityPlacementServerRecord | StoryPlanningIntentServerRecord) -> ProductOrganizationPlacementSnapshot:
            if isinstance(record, InitiativePlanningLaneServerRecord):
                return ProductOrganizationPlacementSnapshot(record.id, record.product_id, None, record.rank)
            parent = record.initiative_id if isinstance(record, EpicPriorityPlacementServerRecord) else record.epic_id
            return ProductOrganizationPlacementSnapshot(record.id, parent, record.horizon, record.rank)

        for field in (None, "id"):
            check("product_read", "product", product_id, field=field)
        product = self._product.readProduct(session, workspace_id=workspace_id, product_id=product_id)
        if product is None:
            raise HTTPException(404, "Product not found")
        try:
            if lane_body is not None:
                initiative_id = cast(str, command["initiativeId"])
                before = self._product.readInitiativeOrder(session, workspace_id=workspace_id, product_id=product_id)
                before_by_id = {item.id: item for item in before}
                ids = [item.id for item in before]
                if initiative_id not in before_by_id or lane_body["expectedSibling"]["objectId"] not in before_by_id:
                    raise HTTPException(404, "Initiative or sibling not found")
                index = ids.index(initiative_id)
                neighbor = index - 1 if lane_body["direction"] == "up" else index + 1
                if neighbor < 0 or neighbor >= len(ids) or ids[neighbor] != lane_body["expectedSibling"]["objectId"]:
                    raise HTTPException(409, "Initiative sibling changed")
                if (before_by_id[initiative_id].revision != lane_body["revision"]
                        or before_by_id[ids[neighbor]].revision != lane_body["expectedSibling"]["revision"]):
                    raise HTTPException(409, "Initiative revision conflict")
                ordered = list(before)
                ordered[index], ordered[neighbor] = ordered[neighbor], ordered[index]
                for lane_item in before:
                    readable("initiative", lane_item.id)
                    check("product_read", "initiative", lane_item.id, field="rank")
                    if type(lane_item.revision) is not int or not 0 <= lane_item.revision <= (1 << 53) - 1:
                        raise HTTPException(503, "Initiative revision unavailable")
                for rank, lane_item in enumerate(ordered):
                    if lane_item.rank != rank or lane_item.id in (initiative_id, ids[neighbor]):
                        check("initiative_rank", "initiative", lane_item.id)
                        check("initiative_rank", "initiative", lane_item.id, field="rank")
                        if lane_item.rank != rank and lane_item.revision >= (1 << 53) - 1:
                            raise HTTPException(409, "Initiative revision cannot advance")
                saved = self._product.saveInitiativeOrder(session, product_id=product_id, initiative_id=initiative_id,
                    direction=lane_body["direction"], expected_revision=lane_body["revision"],
                    expected_sibling_id=lane_body["expectedSibling"]["objectId"],
                    expected_sibling_revision=lane_body["expectedSibling"]["revision"])
                after = self._product.readInitiativeOrder(session, workspace_id=workspace_id, product_id=product_id)
                after_by_id = {lane_item.id: lane_item for lane_item in after}
                affected = saved["affectedObjectIds"]
                if [lane_item.id for lane_item in after] != [lane_item.id for lane_item in ordered] or any(lane_item not in after_by_id for lane_item in affected):
                    raise HTTPException(503, "Committed Initiative order is inconsistent")
                activity = product_organization_activity(activity_id=str(uuid4()), actor_id=context.account_id,
                    object_type="initiative", requested_object_ids=(initiative_id,), affected_object_ids=affected,
                    before=[placement(before_by_id[lane_item]) for lane_item in affected],
                    after=[placement(after_by_id[lane_item]) for lane_item in affected], recorded_at_utc=datetime.now(timezone.utc))
                self._work_activity.recordActivity(session, activity)
                cue_kind, cue_scope = product_branch_invalidation(product_id, "initiative", product_id)
                self._outbox.recordCue(session, InvalidationCueInput(workspace_id, cue_scope, cue_kind))
                return self.buildLaneOrderResult(lane_body["direction"], after, activity, affected)

            if move_body is None:
                raise HTTPException(422, "Invalid move command")
            snapshot = self._product.readPlacement(session, workspace_id=workspace_id, product_id=product_id,
                object_ids=move_body["objectIds"], destination_parent_id=move_body["destinationParentId"],
                before_object_id=move_body["beforeObjectId"])
            kind = snapshot.object_type
            parent_kind = "initiative" if kind == "epic" else "epic"
            readable(parent_kind, snapshot.destination.id)
            check("product_move_destination", parent_kind, snapshot.destination.id)
            by_id = {record.id: record for group in snapshot.groups for record in group.records}
            revisions = {entry["objectId"]: entry["revision"] for entry in move_body["expectedRevisions"]}
            for target, revision in revisions.items():
                if target == snapshot.destination.id:
                    if snapshot.destination.revision != revision:
                        raise HTTPException(409, "Placement destination revision conflict")
                    continue
                expected_record = by_id.get(target)
                if expected_record is None or expected_record.revision != revision:
                    raise HTTPException(409, "Placement revision conflict")
                readable(kind, target)
            for source in snapshot.sources:
                readable_placement(kind, source.id)
                check("product_move_source", kind, source.id)
            if snapshot.before is not None:
                readable_placement(kind, snapshot.before.id)
                if snapshot.before.horizon.value != move_body["horizon"]:
                    raise HTTPException(409, "Insertion reference moved to another horizon")
            source_groups = {(item.initiative_id if isinstance(item, EpicPriorityPlacementServerRecord) else item.epic_id,
                              item.horizon) for item in snapshot.sources}
            destination_key = (snapshot.destination.id, ProductHorizonServerCategory(move_body["horizon"]))
            grouped = {(group.parent_id, group.horizon): list(group.records) for group in snapshot.groups}
            affected_groups = source_groups | {destination_key}
            source_ids = {item.id for item in snapshot.sources}
            for key in affected_groups:
                grouped[key] = [item for item in grouped.get(key, []) if item.id not in source_ids]
            destination_items = grouped.setdefault(destination_key, [])
            insert_at = len(destination_items)
            if snapshot.before is not None:
                insert_at = next((i for i, item in enumerate(destination_items) if item.id == snapshot.before.id), -1)
                if insert_at < 0:
                    raise HTTPException(409, "Insertion reference changed")
            destination_items[insert_at:insert_at] = list(snapshot.sources)
            intended: dict[str, tuple[str, ProductHorizonServerCategory, int]] = {}
            for parent_id, horizon in affected_groups:
                check("product_read", parent_kind, parent_id, field="id")
                for rank, move_record in enumerate(grouped[(parent_id, horizon)]):
                    old_parent = move_record.initiative_id if isinstance(move_record, EpicPriorityPlacementServerRecord) else move_record.epic_id
                    if (old_parent, move_record.horizon, move_record.rank) != (parent_id, horizon, rank) or move_record.id in source_ids:
                        readable_placement(kind, move_record.id)
                        check("product_move_source", kind, move_record.id)
                        if move_record.rank != rank:
                            check("product_move_source", kind, move_record.id, field="rank")
                        if move_record.horizon != horizon:
                            check("product_move_source", kind, move_record.id, field="horizon")
                        if old_parent != parent_id:
                            check("product_move_source", kind, move_record.id, field="initiativeId" if kind == "epic" else "epicId")
                        if (old_parent, move_record.horizon, move_record.rank) != (parent_id, horizon, rank) and move_record.revision >= (1 << 53) - 1:
                            raise HTTPException(409, "Placement revision cannot advance")
                        intended[move_record.id] = (parent_id, horizon, rank)
            change = _placement_change(workspace_id, product_id, kind, move_body)
            source_relations = {record.id: self._product.readSecurityItemRelationships(session, workspace_id=workspace_id,
                item_id=record.id) for record in snapshot.sources}
            saved_move = self._product.savePlacement(session, change=change)
            if set(intended) != {record.id for record in saved_move.records}:
                raise HTTPException(503, "Committed placement is inconsistent")
            for record in saved_move.records:
                parent = record.initiative_id if isinstance(record, EpicPriorityPlacementServerRecord) else record.epic_id
                if (parent, record.horizon, record.rank) != intended[record.id]:
                    raise HTTPException(503, "Committed placement does not match the validated move")
            for source in snapshot.sources:
                before_links = source_relations[source.id]
                after_links = self._product.readSecurityItemRelationships(session, workspace_id=workspace_id, item_id=source.id)
                if (before_links.proposal_project_ids != after_links.proposal_project_ids
                        or before_links.admitted_project_ids != after_links.admitted_project_ids
                        or before_links.sprint_team_ids != after_links.sprint_team_ids):
                    raise HTTPException(503, "Placement changed delivery relationships")
            affected_ids = [record.id for record in saved_move.records]
            activity = product_organization_activity(activity_id=str(uuid4()), actor_id=context.account_id,
                object_type=kind, requested_object_ids=move_body["objectIds"], affected_object_ids=affected_ids,
                before=[placement(by_id[item]) for item in affected_ids],
                after=[placement(record) for record in saved_move.records], recorded_at_utc=datetime.now(timezone.utc))
            self._work_activity.recordActivity(session, activity)
            for parent_id in sorted({group.parent_id for group in saved_move.groups}):
                cue_kind, cue_scope = product_branch_invalidation(product_id, kind, parent_id)
                self._outbox.recordCue(session, InvalidationCueInput(workspace_id, cue_scope, cue_kind))
            changes: list[dict[str, JsonValue]] = []
            for record in saved_move.records:
                parent = record.initiative_id if isinstance(record, EpicPriorityPlacementServerRecord) else record.epic_id
                wire_item: dict[str, JsonValue] = {"id": record.id, "parentId": parent, "horizon": record.horizon.value,
                                             "rank": record.rank, "revision": record.revision}
                decision = self._authorization.evaluate(scope, "product_read", session=session, principal_id=context.account_id,
                    resource_kind=kind, resource_id=record.id, field="defaultProjectId")
                if (decision.principal_id == context.account_id and decision.workspace_id == workspace_id
                        and decision.action == "product_read" and decision.resource_kind == kind and decision.resource_id == record.id
                        and decision.field == "defaultProjectId" and decision.relationship is None and not decision.restrictions
                        and decision.decision == AccessDecisionServerCategory.ALLOWED):
                    wire_item["defaultProjectId"] = record.default_project_id
                changes.append(wire_item)
            groups: list[dict[str, JsonValue]] = [{"parentId": group.parent_id, "horizon": group.horizon.value,
                                                   "role": group.role} for group in saved_move.groups]
            return self.buildMoveResult(changes, groups, activity)
        except LookupError as exc:
            raise HTTPException(409, "Product placement changed") from exc
        except ValueError as exc:
            raise HTTPException(422, "Invalid Product placement") from exc

    def buildMoveResult(
        self,
        changes: Sequence[dict[str, JsonValue]],
        groups: Sequence[dict[str, JsonValue]],
        activity: CanonicalWorkActivityServerRecord,
    ) -> dict[str, JsonValue]:
        validated = _MOVE_RESPONSE.validate_python(
            {
                "items": changes,
                "groups": groups,
                "activityId": activity.id,
                "affectedObjectIds": [change["id"] for change in changes],
            },
            strict=True,
        )
        affected_ids = [item["id"] for item in validated["items"]]
        if not affected_ids or len(set(affected_ids)) != len(affected_ids):
            raise ValueError("Invalid affected placement IDs")
        if activity.object_type not in ("epic", "story"):
            raise ValueError("Invalid placement activity type")
        after_placements: list[JsonValue] = [
            {
                "objectId": item["id"],
                "parentId": item["parentId"],
                "horizon": item["horizon"],
                "rank": item["rank"],
            }
            for item in validated["items"]
        ]
        _validate_activity_result(
            activity, activity.object_type, affected_ids, after_placements
        )
        items: list[JsonValue] = [
            {
                "id": item["id"],
                "parentId": item["parentId"],
                "horizon": item["horizon"],
                "rank": item["rank"],
                "revision": item["revision"],
                **(
                    {"defaultProjectId": item["defaultProjectId"]}
                    if "defaultProjectId" in item
                    else {}
                ),
            }
            for item in validated["items"]
        ]
        group_values: list[JsonValue] = [
            {
                "parentId": group["parentId"],
                "horizon": group["horizon"],
                "role": group["role"],
            }
            for group in validated["groups"]
        ]
        return {
            "items": items,
            "groups": group_values,
            "activityId": validated["activityId"],
            "affectedObjectIds": list(affected_ids),
        }

    def buildLaneOrderResult(
        self,
        direction: str,
        initiatives: Sequence[InitiativePlanningLaneServerRecord],
        activity: CanonicalWorkActivityServerRecord,
        affected_object_ids: Sequence[str],
    ) -> dict[str, JsonValue]:
        if direction not in ("up", "down"):
            raise ValueError("Invalid Initiative ordering direction")
        initiative_ids = {initiative.id for initiative in initiatives}
        if (
            len(initiative_ids) != len(initiatives)
            or not affected_object_ids
            or len(set(affected_object_ids)) != len(affected_object_ids)
            or not set(affected_object_ids).issubset(initiative_ids)
        ):
            raise ValueError("Invalid affected Initiative IDs")
        by_id = {initiative.id: initiative for initiative in initiatives}
        after_placements: list[JsonValue] = [
            {
                "objectId": object_id,
                "parentId": by_id[object_id].product_id,
                "horizon": None,
                "rank": by_id[object_id].rank,
            }
            for object_id in affected_object_ids
        ]
        _validate_activity_result(
            activity, "initiative", affected_object_ids, after_placements
        )
        ordered: list[JsonValue] = [
            {"id": initiative.id, "revision": initiative.revision}
            for initiative in initiatives
        ]
        result: dict[str, JsonValue] = {
            "direction": direction,
            "initiatives": ordered,
            "activityId": activity.id,
            "affectedObjectIds": list(affected_object_ids),
        }
        _LANE_RESPONSE.validate_python(result, strict=True)
        return result


# 
