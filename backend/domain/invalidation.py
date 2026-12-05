from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal, TypeAlias

from backend.contracts.json_values import JsonValue


WorkKind: TypeAlias = Literal["initiative", "epic", "story", "task"]
BranchKind: TypeAlias = Literal["product", "initiative", "epic", "story"]
InvalidationMapping: TypeAlias = tuple[str, dict[str, JsonValue]]

_PARENT_KIND: dict[WorkKind, BranchKind] = {
    "initiative": "product",
    "epic": "initiative",
    "story": "epic",
    "task": "story",
}


def _id(value: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("Invalid invalidation identity")
    return value


def _product_branch(
    product_id: str, source_type: WorkKind, parent_id: str
) -> dict[str, JsonValue]:
    _id(product_id)
    _id(parent_id)
    try:
        parent_type = _PARENT_KIND[source_type]
    except KeyError as exc:
        raise ValueError("Invalid Product work type") from exc
    if parent_type == "product" and parent_id != product_id:
        raise ValueError("Product branch does not match its Product")
    return {"productId": product_id, "branchType": parent_type, "branchId": parent_id}


def product_content_invalidation(
    product_id: str, object_type: WorkKind, object_id: str, parent_id: str
) -> InvalidationMapping:
    """Identify the saved object and its affected parent branch, without content."""
    scope = _product_branch(product_id, object_type, parent_id)
    scope.update({"objectType": object_type, "objectId": _id(object_id)})
    return "product.content.changed", scope


def product_persona_invalidation(
    product_id: str, persona_id: str
) -> InvalidationMapping:
    return "product.persona.changed", {
        "productId": _id(product_id),
        "personaId": _id(persona_id),
    }


def product_branch_invalidation(
    product_id: str, source_type: WorkKind, parent_id: str
) -> InvalidationMapping:
    """Identify the surviving parent after a split or deletion."""
    return "product.branch.changed", _product_branch(product_id, source_type, parent_id)


def proposal_invalidations(
    product_id: str,
    story_id: str,
    former_destination: tuple[str, str] | None,
    new_destination: tuple[str, str] | None,
) -> tuple[InvalidationMapping, ...]:
    """Describe Product and independently disclosable former/new Sprint hints.

    Destinations are (Project ID, Sprint ID); the caller supplies committed
    before and after facts for each affected Story in the same transaction.
    """
    if former_destination is None and new_destination is None:
        raise ValueError("A proposal change needs a former or new destination")
    cues: list[InvalidationMapping] = [
        (
            "proposal.product.changed",
            {"productId": _id(product_id), "storyId": _id(story_id)},
        )
    ]
    seen: set[tuple[str, str]] = set()
    for destination in (former_destination, new_destination):
        if destination is None:
            continue
        project_id, sprint_id = destination
        _id(project_id)
        _id(sprint_id)
        if destination not in seen:
            seen.add(destination)
            cues.append(
                (
                    "proposal.sprint.changed",
                    {"projectId": project_id, "sprintId": sprint_id},
                )
            )
    return tuple(cues)


def handoff_invalidation(
    workspace_id: str, project_id: str, sprint_id: str, task_id: str
) -> InvalidationMapping:
    """Identify the affected Task without disclosing handoff details."""
    _id(workspace_id)
    return "task.handoff.changed", {
        "projectId": _id(project_id),
        "sprintId": _id(sprint_id),
        "taskId": _id(task_id),
    }


def task_collaboration_invalidation(project_id: str, sprint_id: str, task_id: str) -> InvalidationMapping:
    return "task.collaboration.changed", {
        "projectId": _id(project_id), "sprintId": _id(sprint_id), "taskId": _id(task_id),
    }


def sprint_invalidation(project_id: str, sprint_id: str) -> InvalidationMapping:
    """Identify a changed Sprint without exposing its lifecycle values."""
    return "sprint.changed", {"projectId": _id(project_id), "sprintId": _id(sprint_id)}


def sprint_membership_invalidation(project_id: str, sprint_id: str) -> InvalidationMapping:
    """Refresh Sprint membership without exposing a removed work-item identity."""
    return "sprint.membership.changed", {"projectId": _id(project_id), "sprintId": _id(sprint_id)}


def _interval(
    start: date, end: date | None, *, open_end: bool = False
) -> dict[str, JsonValue]:
    if not isinstance(start, date) or isinstance(start, datetime):
        raise ValueError("Invalid invalidation start date")
    if end is None:
        if not open_end:
            raise ValueError("Invalid invalidation end date")
    elif not isinstance(end, date) or isinstance(end, datetime) or end < start:
        raise ValueError("Invalid invalidation end date")
    return {"startDate": start.isoformat(), "endDate": end.isoformat() if end else None}


def capacity_share_invalidation(
    team_id: str, project_id: str, start: date, end: date | None
) -> InvalidationMapping:
    scope = {"teamId": _id(team_id), "projectId": _id(project_id)}
    return "capacity.share.changed", {**scope, **_interval(start, end, open_end=True)}


def capacity_availability_invalidation(
    account_id: str, start: date, end: date
) -> InvalidationMapping:
    return "capacity.availability.changed", {
        "accountId": _id(account_id),
        **_interval(start, end),
    }


def capacity_working_week_invalidation() -> InvalidationMapping:
    return "capacity.working_week.changed", {}


def capacity_allocation_invalidation(
    team_id: str, account_id: str, project_id: str, start: date, end: date
) -> InvalidationMapping:
    return "capacity.allocation.changed", {
        "teamId": _id(team_id),
        "accountId": _id(account_id),
        "projectId": _id(project_id),
        **_interval(start, end),
    }


@dataclass(frozen=True)
class CommittedInvalidationCueServerRecord:
    sequence: int
    workspace_id: str
    scope: dict[str, JsonValue]
    kind: str
    # An authorized invalidation hint, not a domain record or receipt.


# Only these scope fields may be projected for the listed kinds.  The generic
# outbox remains compatible with other producers, but an unknown kind must not
# be disclosed until its scope and authorization mapping are defined.
_SCOPE_KEYS: dict[str, frozenset[str]] = {
    "product.content.changed": frozenset(
        {"productId", "branchType", "branchId", "objectType", "objectId"}
    ),
    "product.persona.changed": frozenset({"productId", "personaId"}),
    "product.branch.changed": frozenset({"productId", "branchType", "branchId"}),
    "proposal.product.changed": frozenset({"productId", "storyId"}),
    "proposal.sprint.changed": frozenset({"projectId", "sprintId"}),
    "sprint.changed": frozenset({"projectId", "sprintId"}),
    "sprint.membership.changed": frozenset({"projectId", "sprintId"}),
    "task.handoff.changed": frozenset({"projectId", "sprintId", "taskId"}),
    "task.collaboration.changed": frozenset({"projectId", "sprintId", "taskId"}),
    "task.execution.changed": frozenset({"projectId", "sprintId", "taskId"}),
    "capacity.share.changed": frozenset(
        {"teamId", "projectId", "startDate", "endDate"}
    ),
    "capacity.availability.changed": frozenset({"accountId", "startDate", "endDate"}),
    "capacity.working_week.changed": frozenset(),
    "capacity.allocation.changed": frozenset(
        {"teamId", "accountId", "projectId", "startDate", "endDate"}
    ),
    "administration.product.changed": frozenset({"productId"}),
    "administration.project.changed": frozenset({"projectId"}),
    "administration.team.changed": frozenset({"teamId"}),
    "administration.account.changed": frozenset({"accountId"}),
    "administration.workspace.changed": frozenset(),
    "administration.audit.changed": frozenset(),
}


def validated_cue_scope(
    cue: CommittedInvalidationCueServerRecord,
) -> dict[str, JsonValue]:
    """Validate the exact public shape; this does not authorize a recipient."""
    _id(cue.workspace_id)
    if not isinstance(cue.kind, str) or not isinstance(cue.scope, dict):
        raise ValueError("Invalid invalidation kind or scope")
    keys = _SCOPE_KEYS.get(cue.kind)
    if keys is None or set(cue.scope) != keys:
        raise ValueError("Unknown invalidation kind or invalid scope keys")
    for key, value in cue.scope.items():
        if key in {"branchType", "objectType", "startDate", "endDate"}:
            continue
        if not isinstance(value, str):
            raise ValueError("Invalid invalidation identity")
        _id(value)

    if "branchType" in cue.scope:
        branch_type = cue.scope["branchType"]
        if branch_type not in ("product", "initiative", "epic", "story"):
            raise ValueError("Invalid invalidation branch type")
        if branch_type == "product" and cue.scope["branchId"] != cue.scope["productId"]:
            raise ValueError("Product branch does not match its Product")
    if "objectType" in cue.scope:
        object_type = cue.scope["objectType"]
        if not isinstance(object_type, str) or object_type not in _PARENT_KIND:
            raise ValueError("Invalid invalidation object type")
        if _PARENT_KIND[object_type] != cue.scope["branchType"]:
            raise ValueError("Invalid invalidation parent type")
    if "startDate" in cue.scope:
        start = cue.scope["startDate"]
        end = cue.scope["endDate"]
        if not isinstance(start, str) or (not isinstance(end, str) and end is not None):
            raise ValueError("Invalid invalidation interval")
        try:
            start_date = date.fromisoformat(start)
            end_date = date.fromisoformat(end) if end is not None else None
        except ValueError as exc:
            raise ValueError("Invalid invalidation interval") from exc
        if start != start_date.isoformat() or (
            end is not None and end_date is not None and end != end_date.isoformat()
        ):
            raise ValueError("Invalid invalidation interval")
        if end_date is None and cue.kind != "capacity.share.changed":
            raise ValueError("Invalid invalidation interval")
        if end_date is not None and end_date < start_date:
            raise ValueError("Invalid invalidation interval")
    return dict(cue.scope)


def cue_disclosure_targets(
    cue: CommittedInvalidationCueServerRecord,
) -> tuple[tuple[str, str], ...]:
    """List identities whose current disclosure must be authorized, not grants.

    The recipient owner must also check the cue-specific read, relationships,
    fields and interval, in the originating workspace, before sending a scope.
    """
    scope = validated_cue_scope(cue)
    targets: list[tuple[str, str]] = []

    def add(kind: str, key: str) -> None:
        value = scope[key]
        if not isinstance(value, str):
            raise ValueError("Invalid invalidation identity")
        target = (kind, value)
        if target not in targets:
            targets.append(target)

    for key, kind in (
        ("productId", "product"),
        ("projectId", "project"),
        ("sprintId", "sprint"),
        ("teamId", "team"),
        ("accountId", "account"),
        ("storyId", "story"),
        ("taskId", "task"),
        ("personaId", "persona"),
    ):
        if key in scope:
            add(kind, key)
    if "branchType" in scope:
        branch_type = scope["branchType"]
        if not isinstance(branch_type, str):
            raise ValueError("Invalid invalidation branch type")
        add(branch_type, "branchId")
    if "objectType" in scope:
        object_type = scope["objectType"]
        if not isinstance(object_type, str):
            raise ValueError("Invalid invalidation object type")
        add(object_type, "objectId")
    if not targets:
        targets.append(
            (
                "audit" if cue.kind == "administration.audit.changed" else "workspace",
                cue.workspace_id,
            )
        )
    return tuple(targets)
