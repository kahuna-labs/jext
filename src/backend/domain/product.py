from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace

from ..contracts.json_values import JsonValue
from .categories import ProductHorizonServerCategory, TaskWorkflowServerCategory
from .state_machines import TaskCompletionServerStateMachine


@dataclass(frozen=True)
class OwnedProductPlanningServerRecord:
    id: str
    workspace_id: str
    name: str
    goal: str
    summary: str
    archived: bool
    owner_account_ids: tuple[str, ...]
    revision: int
    # Owners must be eligible active members with the recognized responsibility.


@dataclass(frozen=True)
class InitiativePlanningLaneServerRecord:
    id: str
    product_id: str
    title: str
    description: str
    notes: str
    rank: str | int | float | None
    revision: int


@dataclass(frozen=True)
class EpicPriorityPlacementServerRecord:
    id: str
    product_id: str
    initiative_id: str
    default_project_id: str | None
    work_key: str
    title: str
    description: str
    business_value: str
    horizon: ProductHorizonServerCategory
    rank: str | int | float | None
    revision: int


@dataclass(frozen=True)
class ProductPersonaSelectionServerRecord:
    id: str
    product_id: str
    name: str
    description: str
    attributes: dict[str, JsonValue]
    revision: int


@dataclass(frozen=True)
class StoryPlanningIntentServerRecord:
    id: str
    product_id: str
    epic_id: str
    default_project_id: str | None
    persona_id: str | None
    work_key: str
    title: str
    narrative: str
    description: str
    acceptance_criteria: str
    horizon: ProductHorizonServerCategory
    rank: str | int | float | None
    product_complete: bool
    provisional_points: float | None
    revision: int
    # Provisional points and product completion are not Task execution evidence.


@dataclass(frozen=True)
class TaskDeliveryExecutionServerRecord:
    id: str
    story_id: str
    work_key: str
    title: str
    description: str
    completion_criteria: str
    story_points: float | None
    execution: TaskCompletionServerStateMachine
    owner_id: str | None
    blocked: bool
    reassignment_pending: bool
    reassignment_original_owner_id: str | None
    revision: int
    # A Task has one Story parent and no shared priority rank.
    # Creation takes work_key from validated content; a new Task is unestimated,
    # unassigned, in backlog at zero completion, unblocked, and not pending.
    # During reassignment, owner_id is the recipient and the original owner is
    # retained until acceptance, refusal, or a managed-owner change clears it.

    @staticmethod
    def validate_initial_state(fields: Mapping[str, JsonValue]) -> None:
        """Require the initial state for a newly created Task, not a later edit."""
        state_fields = {
            "story_points",
            "workflow_status",
            "completion_percentage",
            "completed",
            "owner_id",
            "blocked",
            "reassignment_pending",
            "reassignment_original_owner_id",
        }
        if not state_fields.issubset(fields):
            raise ValueError("Task creation requires complete initial state")
        percentage = fields.get("completion_percentage")
        if (
            fields.get("story_points") is not None
            or fields.get("workflow_status") != TaskWorkflowServerCategory.BACKLOG.value
            or isinstance(percentage, bool)
            or not isinstance(percentage, (int, float))
            or percentage != 0
            or fields.get("completed") is not False
            or fields.get("owner_id") is not None
            or fields.get("blocked") is not False
            or fields.get("reassignment_pending") is not False
            or fields.get("reassignment_original_owner_id") is not None
        ):
            raise ValueError("Task creation requires the initial execution and ownership state")

    def with_managed_owner(
        self, recipient_id: str
    ) -> TaskDeliveryExecutionServerRecord:
        """Apply an already authorized manager assignment, superseding a handoff."""
        return replace(
            self,
            owner_id=recipient_id,
            reassignment_pending=False,
            reassignment_original_owner_id=None,
        )
