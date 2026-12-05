from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from backend.contracts.json_values import JsonValue
from backend.domain.categories import (
    AccessDecisionServerCategory,
    ProductHorizonServerCategory,
    WorkMessageFlagServerCategory,
)


@dataclass(frozen=True)
class ActivityReadScope:
    # The controller independently authorizes the object, activity and each
    # changed field in this same read transaction before supplying this scope.
    actor_id: str
    workspace_id: str
    object_type: Literal["initiative", "epic", "story", "task"]
    object_id: str
    product_id: str | None
    project_id: str | None
    sprint_id: str | None
    # None means changed values are undisclosed; an empty set discloses no keys.
    # For a grouped value, permission includes all nested objects and fields.
    permitted_changed_fields: frozenset[str] | None
    group_disclosure: Callable[[str, JsonValue], bool] | None = None


@dataclass(frozen=True)
class DiscussionReadScope:
    # The controller independently authorizes the object and discussion in the
    # same read transaction; this scope is neither a decision nor a post grant.
    actor_id: str
    workspace_id: str
    owner_type: Literal["epic", "task"]
    owner_id: str
    product_id: str | None
    project_id: str | None
    sprint_id: str | None
    # Evaluated for each author in the same session and originating context;
    # the caller verifies the decision's actor, context, author and revisions.
    # Denied or unavailable identity disclosure must not expose a username.
    author_disclosure: Callable[[str], AccessDecisionServerCategory]


@dataclass(frozen=True)
class EpicOrTaskDiscussionServerRecord:
    id: str
    owner_type: Literal["epic", "task"]
    owner_id: str
    author_id: str
    body: str
    flag: WorkMessageFlagServerCategory | None
    created_at_utc: datetime
    # Stories have no messages. A Review flag requires current Review state.
    # A blocker reason is optional; a handoff reason is nonblank.


@dataclass(frozen=True)
class DiscussionMessageRead:
    message: EpicOrTaskDiscussionServerRecord
    # None means undisclosed, unavailable, or no longer resolvable.
    author_username: str | None


@dataclass(frozen=True)
class CanonicalWorkActivityServerRecord:
    id: str
    object_type: Literal["initiative", "epic", "story", "task"]
    object_id: str
    actor_id: str
    action: str
    before: dict[str, JsonValue] | None
    after: dict[str, JsonValue] | None
    recorded_at_utc: datetime


@dataclass(frozen=True)
class ProductOrganizationPlacementSnapshot:
    object_id: str
    parent_id: str
    horizon: ProductHorizonServerCategory | None
    rank: str | int | float | None


def product_organization_activity(
    *,
    activity_id: str,
    actor_id: str,
    object_type: Literal["initiative", "epic", "story"],
    requested_object_ids: Sequence[str],
    affected_object_ids: Sequence[str],
    before: Sequence[ProductOrganizationPlacementSnapshot],
    after: Sequence[ProductOrganizationPlacementSnapshot],
    recorded_at_utc: datetime,
) -> CanonicalWorkActivityServerRecord:
    """Map one organization command to one object-owned activity record.

    The owner is the requested Initiative for a lane move or the first
    submitted Epic/Story for a card move. The ordered affected IDs and their
    placement snapshots include every changed or reranked object.
    """
    requested_ids = tuple(requested_object_ids)
    ids = tuple(affected_object_ids)
    if (
        not activity_id or not actor_id or not requested_ids
        or any(not object_id for object_id in requested_ids)
        or len(set(requested_ids)) != len(requested_ids)
        or (object_type == "initiative" and len(requested_ids) != 1)
        or any(not object_id for object_id in ids)
        or len(set(ids)) != len(ids)
        or object_type not in ("initiative", "epic", "story")
    ):
        raise ValueError("Invalid Product organization activity scope")

    def values(
        snapshots: Sequence[ProductOrganizationPlacementSnapshot],
    ) -> dict[str, JsonValue]:
        by_id = {snapshot.object_id: snapshot for snapshot in snapshots}
        if len(by_id) != len(snapshots) or set(by_id) != set(ids):
            raise ValueError("Placement snapshots must cover the affected objects")
        placements: list[JsonValue] = []
        for object_id in ids:
            snapshot = by_id[object_id]
            if not snapshot.parent_id or (
                (object_type == "initiative") != (snapshot.horizon is None)
            ):
                raise ValueError("Invalid Product organization placement snapshot")
            placements.append({
                "objectId": object_id,
                "parentId": snapshot.parent_id,
                "horizon": snapshot.horizon.value if snapshot.horizon is not None else None,
                "rank": snapshot.rank,
            })
        return {"affectedObjectIds": list(ids), "placements": placements}

    return CanonicalWorkActivityServerRecord(
        id=activity_id,
        object_type=object_type,
        object_id=requested_ids[0],
        actor_id=actor_id,
        action=(
            "Initiative lane reordered"
            if object_type == "initiative"
            else "Product placement changed"
        ),
        before=values(before),
        after=values(after),
        recorded_at_utc=recorded_at_utc,
    )
