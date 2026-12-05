from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Literal

from backend.contracts.json_values import JsonValue


RecoverableOperationOutcomeState = Literal["confirmed", "rejected"]

SPRINT_STORY_MEMBERSHIP_RESOURCE_TYPE = "sprint_story_membership"
SPRINT_TASK_MEMBERSHIP_RESOURCE_TYPE = "sprint_task_membership"


def membership_revision_resource_id(sprint_id: str, work_id: str) -> str:
    """Encode a Sprint/Story or Sprint/Task pair as a compact JSON array.

    IDs are valid Unicode strings. This matches JSON.stringify([sprintId,
    workId]) in the browser and avoids delimiter collisions in composite keys.
    """
    sprint_id.encode("utf-8")
    work_id.encode("utf-8")
    return json.dumps([sprint_id, work_id], ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class ExpectedResourceRevisionServerValue:
    """A revision of one uniquely identified resource.

    The two membership resource types above identify the corresponding
    sprint_stories or sprint_tasks row with membership_revision_resource_id.
    Other resource types retain their own identity mappings.
    """

    resource_type: str
    resource_id: str
    revision: int


@dataclass(frozen=True)
class RecoverableCommandEnvelopeServerValue:
    # Preserve array order and omitted versus null values. Duplicate revision
    # resources and reuse of an operation identity for different intent are invalid.
    version: Literal[1]
    operation_kind: str
    scope: dict[str, JsonValue]
    intent: dict[str, JsonValue]
    expected_revisions: tuple[ExpectedResourceRevisionServerValue, ...]


@dataclass(frozen=True)
class RecoverableOperationOutcomeServerRecord:
    """A terminal outcome, keyed by workspace, actor, kind and operation ID.

    Confirmation carries the original receipt; rejection has no receipt.
    After current authority and the original digest are checked, a retry may
    replay that terminal outcome without applying the command again. Absence
    or an unavailable outcome does not establish failure.
    """

    workspace_id: str
    actor_id: str
    operation_kind: str
    operation_id: str
    intent_digest: str
    state: RecoverableOperationOutcomeState
    receipt: dict[str, JsonValue] | None
    revision: int
    # New Task execution outcomes retain all three fields independently of the
    # receipt. A legacy outcome without scope cannot establish Task recovery.
    task_project_id: str | None
    task_sprint_id: str | None
    task_id: str | None
    # Versioned, operation-specific original authorization scope. It is stored
    # independently of the receipt; legacy rows retain None and fail closed.
    recovery_scope: dict[str, JsonValue] | None
