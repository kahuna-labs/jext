from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from typing import Literal, TypeAlias

from sqlalchemy import bindparam, text
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

from backend.contracts.coordination_values import (
    AcceptedDeliveryReportSelectionBrowserValue,
    ReportingEvidenceReadScope,
)
from backend.domain.categories import (
    ProductHorizonServerCategory,
    SprintLifecycleServerCategory,
    TaskWorkflowServerCategory,
)
from backend.domain.committed_aggregates import (
    ClearedTaskAssignmentServerValue, MembershipProposalEffectServerValue,
)
from backend.domain.operations import (
    ExpectedResourceRevisionServerValue, SPRINT_STORY_MEMBERSHIP_RESOURCE_TYPE,
    SPRINT_TASK_MEMBERSHIP_RESOURCE_TYPE, membership_revision_resource_id,
)
from backend.domain.participation import (
    DeliveryTeamParticipationServerRecord,
    ProjectDeliveryAssociationServerRecord,
)
from backend.domain.product import (
    StoryPlanningIntentServerRecord,
    TaskDeliveryExecutionServerRecord,
)
from backend.domain.sprint import (
    CurrentStoryProposalServerRecord,
    SprintPlanningLifecycleServerRecord,
    SprintStoryMembershipServerRecord,
    SprintTaskMembershipServerRecord,
)
from backend.domain.state_machines import (
    SprintLifecycleServerStateMachine,
    TaskCompletionServerStateMachine,
)

__all__ = ["SprintPlanningAndDeliveryExecutionDataAccessManager"]


@dataclass(frozen=True)
class AdmittedTaskPointInput:
    task_id: str
    story_id: str
    story_points: float | None


@dataclass(frozen=True)
class AdmittedWorkPage:
    stories: tuple[StoryPlanningIntentServerRecord, ...]
    tasks: tuple[TaskDeliveryExecutionServerRecord, ...]
    story_memberships: tuple[SprintStoryMembershipServerRecord, ...]
    task_memberships: tuple[SprintTaskMembershipServerRecord, ...]
    point_inputs: tuple[AdmittedTaskPointInput, ...]
    continuation: str | None


@dataclass(frozen=True)
class SprintDetailPage:
    sprint: SprintPlanningLifecycleServerRecord
    story_memberships: tuple[SprintStoryMembershipServerRecord, ...]
    task_memberships: tuple[SprintTaskMembershipServerRecord, ...]
    point_inputs: tuple[AdmittedTaskPointInput, ...]
    continuation: str | None


@dataclass(frozen=True)
class StoryMembershipChangeResult:
    story_membership: SprintStoryMembershipServerRecord
    task_memberships: tuple[SprintTaskMembershipServerRecord, ...]
    affected_proposal: CurrentStoryProposalServerRecord | None
    proposal_effect: MembershipProposalEffectServerValue | None = None
    cleared_assignments: tuple[ClearedTaskAssignmentServerValue, ...] = ()
    current_proposal: CurrentStoryProposalServerRecord | None = None


@dataclass(frozen=True)
class StoryMembershipBasis:
    story: StoryPlanningIntentServerRecord
    tasks: tuple[TaskDeliveryExecutionServerRecord, ...]
    story_membership: SprintStoryMembershipServerRecord | None
    task_memberships: tuple[SprintTaskMembershipServerRecord, ...]
    other_open_sprint_ids: tuple[str, ...]


@dataclass(frozen=True)
class ForYouAssignedTaskFact:
    sprint: SprintPlanningLifecycleServerRecord
    task: TaskDeliveryExecutionServerRecord
    membership: SprintTaskMembershipServerRecord


@dataclass(frozen=True)
class AdmissionProposalEffect:
    action: Literal["retain", "delete", "replace"]
    expected_proposal_id: str | None
    expected_revision: int | None
    resulting_proposal: CurrentStoryProposalServerRecord | None = None


@dataclass(frozen=True)
class StoryMembershipChange:
    action: Literal["admit", "remove"]
    story_membership: SprintStoryMembershipServerRecord
    task_memberships: tuple[SprintTaskMembershipServerRecord, ...]
    expected_revisions: tuple[ExpectedResourceRevisionServerValue, ...]
    proposal_effect: AdmissionProposalEffect
    actor_id: str
    recorded_at_utc: datetime


@dataclass(frozen=True)
class PlanningContextPage:
    projects: tuple[ProjectDeliveryAssociationServerRecord, ...]
    teams: tuple[DeliveryTeamParticipationServerRecord, ...]
    sprints: tuple[SprintPlanningLifecycleServerRecord, ...]
    story_memberships: tuple[SprintStoryMembershipServerRecord, ...]
    task_memberships: tuple[SprintTaskMembershipServerRecord, ...]
    continuation: str | None
    proposals: tuple[CurrentStoryProposalServerRecord, ...] = ()


@dataclass(frozen=True)
class TimelinePage:
    projects: tuple[ProjectDeliveryAssociationServerRecord, ...]
    sprints: tuple[SprintPlanningLifecycleServerRecord, ...]
    continuation: str | None


ReportSelection: TypeAlias = AcceptedDeliveryReportSelectionBrowserValue


@dataclass(frozen=True)
class ReportMembershipRead:
    sprints: tuple[SprintPlanningLifecycleServerRecord, ...]
    story_memberships: tuple[SprintStoryMembershipServerRecord, ...]
    task_memberships: tuple[SprintTaskMembershipServerRecord, ...]
    stories: tuple[StoryPlanningIntentServerRecord, ...]
    tasks: tuple[TaskDeliveryExecutionServerRecord, ...]
    current_tasks: tuple[TaskDeliveryExecutionServerRecord, ...] = ()
    current_task_keys: tuple[tuple[str, str], ...] = ()
    current_tasks_complete: bool = False
    cutoff_resolved: bool = True
    requested_sprints_complete: bool = True


@dataclass(frozen=True)
class ProductBranchRecordedWorkProtection:
    has_current_membership: bool
    has_recorded_work: bool

    @property
    def protected(self) -> bool:
        return self.has_current_membership or self.has_recorded_work


@dataclass(frozen=True)
class ProposedStoryCandidate:
    story: StoryPlanningIntentServerRecord
    proposal: CurrentStoryProposalServerRecord
    admitted_in_destination: bool
    admitted_in_other_open_sprint: bool


@dataclass(frozen=True)
class HandoffAffectedStory:
    story: StoryPlanningIntentServerRecord
    proposal: CurrentStoryProposalServerRecord | None
    active_memberships: tuple[SprintStoryMembershipServerRecord, ...]


@dataclass(frozen=True)
class HandoffAffectedStoryPage:
    epic_revision: int
    destination: SprintPlanningLifecycleServerRecord
    stories: tuple[HandoffAffectedStory, ...]
    continuation: str | None


@dataclass(frozen=True)
class HandoffSprintChoicePage:
    source_revision: int
    sprints: tuple[SprintPlanningLifecycleServerRecord, ...]
    continuation: str | None


@dataclass(frozen=True)
class SearchSprintCandidates:
    sprints: tuple[SprintPlanningLifecycleServerRecord, ...]
    story_memberships: tuple[SprintStoryMembershipServerRecord, ...]
    task_memberships: tuple[SprintTaskMembershipServerRecord, ...]


def _sprint(row: RowMapping) -> SprintPlanningLifecycleServerRecord:
    return SprintPlanningLifecycleServerRecord(
        id=row["id"],
        workspace_id=row["workspace_id"],
        project_id=row["project_id"],
        team_id=row["team_id"],
        name=row["name"],
        goal=row["goal"],
        start_date=date.fromisoformat(row["start_date"]),
        end_date=date.fromisoformat(row["end_date"]),
        story_point_capacity=float(row["story_point_capacity"]),
        lifecycle=SprintLifecycleServerStateMachine(
            state=SprintLifecycleServerCategory(row["state"])
        ),
        revision=row["revision"],
    )


def _story(row: RowMapping) -> StoryPlanningIntentServerRecord:
    return StoryPlanningIntentServerRecord(
        id=row["id"],
        product_id=row["product_id"],
        epic_id=row["epic_id"],
        default_project_id=row["default_project_id"],
        persona_id=row["persona_id"],
        work_key=row["work_key"],
        title=row["title"],
        narrative=row["narrative"],
        description=row["description"],
        acceptance_criteria=row["acceptance_criteria"],
        horizon=ProductHorizonServerCategory(row["horizon"]),
        rank=row["rank"],
        product_complete=bool(row["product_complete"]),
        provisional_points=(
            None
            if row["provisional_points"] is None
            else float(row["provisional_points"])
        ),
        revision=row["revision"],
    )


def _task(row: RowMapping) -> TaskDeliveryExecutionServerRecord:
    return TaskDeliveryExecutionServerRecord(
        id=row["id"],
        story_id=row["story_id"],
        work_key=row["work_key"],
        title=row["title"],
        description=row["description"],
        completion_criteria=row["completion_criteria"],
        story_points=(
            None if row["story_points"] is None else float(row["story_points"])
        ),
        execution=TaskCompletionServerStateMachine(
            workflow_status=TaskWorkflowServerCategory(row["workflow_status"]),
            completion_percentage=float(row["completion_percentage"]),
            completed=bool(row["completed"]),
        ),
        owner_id=row["owner_id"],
        blocked=bool(row["blocked"]),
        reassignment_pending=bool(row["reassignment_pending"]),
        reassignment_original_owner_id=row["reassignment_original_owner_id"],
        revision=row["revision"],
    )


def _story_membership(row: RowMapping) -> SprintStoryMembershipServerRecord:
    removed = row["membership_removed_at_utc"]
    return SprintStoryMembershipServerRecord(
        sprint_id=row["membership_sprint_id"],
        story_id=row["membership_story_id"],
        admitted_at_utc=datetime.fromisoformat(row["membership_admitted_at_utc"]),
        removed_at_utc=None if removed is None else datetime.fromisoformat(removed),
        revision=row["membership_revision"],
    )


def _task_membership(row: RowMapping) -> SprintTaskMembershipServerRecord:
    removed = row["membership_removed_at_utc"]
    return SprintTaskMembershipServerRecord(
        sprint_id=row["membership_sprint_id"],
        task_id=row["membership_task_id"],
        story_id=row["membership_story_id"],
        admitted_at_utc=datetime.fromisoformat(row["membership_admitted_at_utc"]),
        removed_at_utc=None if removed is None else datetime.fromisoformat(removed),
        revision=row["membership_revision"],
    )


def _proposal(row: RowMapping) -> CurrentStoryProposalServerRecord:
    return CurrentStoryProposalServerRecord(
        proposal_id=row["id"],
        story_id=row["story_id"],
        sprint_id=row["sprint_id"],
        proposed_by=row["proposed_by"],
        proposed_at_utc=datetime.fromisoformat(row["proposed_at_utc"]),
        revision=row["revision"],
    )


def _positive_page_size(page_size: int) -> None:
    if page_size <= 0:
        raise ValueError("page_size must be positive")


def _sprint_by_id(
    db: Session, sprint_id: str
) -> SprintPlanningLifecycleServerRecord:
    row = db.execute(
        text(
            """
            SELECT s.*, st.team_id
            FROM sprints AS s
            JOIN sprint_teams AS st ON st.sprint_id = s.id
            WHERE s.id = :sprint_id
            """
        ),
        {"sprint_id": sprint_id},
    ).mappings().one()
    return _sprint(row)


def _scoped_sprint(
    db: Session, workspace_id: str, project_id: str, sprint_id: str
) -> SprintPlanningLifecycleServerRecord:
    row = db.execute(
        text(
            """
            SELECT s.*, st.team_id
            FROM sprints AS s
            JOIN sprint_teams AS st ON st.sprint_id = s.id
            WHERE s.id = :sprint_id
              AND s.workspace_id = :workspace_id
              AND s.project_id = :project_id
            """
        ),
        {
            "workspace_id": workspace_id,
            "project_id": project_id,
            "sprint_id": sprint_id,
        },
    ).mappings().one()
    return _sprint(row)


def _story_rows(
    db: Session, sprint_id: str, story_ids: Sequence[str]
) -> tuple[
    tuple[StoryPlanningIntentServerRecord, ...],
    tuple[SprintStoryMembershipServerRecord, ...],
]:
    if not story_ids:
        return (), ()
    statement = text(
        """
        SELECT s.*,
               ss.sprint_id AS membership_sprint_id,
               ss.story_id AS membership_story_id,
               ss.admitted_at_utc AS membership_admitted_at_utc,
               ss.removed_at_utc AS membership_removed_at_utc,
               ss.revision AS membership_revision
        FROM sprint_stories AS ss
        JOIN stories AS s ON s.id = ss.story_id
        WHERE ss.sprint_id = :sprint_id
          AND ss.removed_at_utc IS NULL
          AND ss.story_id IN :story_ids
        ORDER BY ss.story_id
        """
    ).bindparams(bindparam("story_ids", expanding=True))
    rows = db.execute(
        statement, {"sprint_id": sprint_id, "story_ids": list(story_ids)}
    ).mappings().all()
    return tuple(_story(row) for row in rows), tuple(
        _story_membership(row) for row in rows
    )


def _task_rows(
    db: Session,
    sprint_id: str,
    *,
    task_ids: Sequence[str] | None = None,
    story_ids: Sequence[str] | None = None,
) -> tuple[
    tuple[TaskDeliveryExecutionServerRecord, ...],
    tuple[SprintTaskMembershipServerRecord, ...],
]:
    if (task_ids is None) == (story_ids is None):
        raise ValueError("Exactly one task or story selection is required")
    selected = task_ids if task_ids is not None else story_ids
    if selected is None:
        raise ValueError("A task or story selection is required")
    if not selected:
        return (), ()
    predicate = (
        "st.task_id IN :selected_ids"
        if task_ids is not None
        else "st.story_id IN :selected_ids"
    )
    statement = text(
        f"""
        SELECT t.*,
               st.sprint_id AS membership_sprint_id,
               st.task_id AS membership_task_id,
               st.story_id AS membership_story_id,
               st.admitted_at_utc AS membership_admitted_at_utc,
               st.removed_at_utc AS membership_removed_at_utc,
               st.revision AS membership_revision
        FROM sprint_tasks AS st
        JOIN sprint_stories AS ss
          ON ss.sprint_id = st.sprint_id AND ss.story_id = st.story_id
        JOIN tasks AS t ON t.id = st.task_id AND t.story_id = st.story_id
        WHERE st.sprint_id = :sprint_id
          AND st.removed_at_utc IS NULL
          AND ss.removed_at_utc IS NULL
          AND {predicate}
        ORDER BY st.story_id, st.task_id
        """
    ).bindparams(bindparam("selected_ids", expanding=True))
    rows = db.execute(
        statement, {"sprint_id": sprint_id, "selected_ids": list(selected)}
    ).mappings().all()
    return tuple(_task(row) for row in rows), tuple(
        _task_membership(row) for row in rows
    )


def _point_inputs(db: Session, sprint_id: str) -> tuple[AdmittedTaskPointInput, ...]:
    rows = db.execute(
        text(
            """
            SELECT st.task_id, st.story_id, t.story_points
            FROM sprint_tasks AS st
            JOIN sprint_stories AS ss
              ON ss.sprint_id = st.sprint_id AND ss.story_id = st.story_id
            JOIN tasks AS t ON t.id = st.task_id AND t.story_id = st.story_id
            WHERE st.sprint_id = :sprint_id
              AND st.removed_at_utc IS NULL
              AND ss.removed_at_utc IS NULL
            ORDER BY st.story_id, st.task_id
            """
        ),
        {"sprint_id": sprint_id},
    ).mappings().all()
    return tuple(
        AdmittedTaskPointInput(
            task_id=row["task_id"],
            story_id=row["story_id"],
            story_points=(
                None if row["story_points"] is None else float(row["story_points"])
            ),
        )
        for row in rows
    )


class SprintPlanningAndDeliveryExecutionDataAccessManager:
    """Persistence operations in the caller's SQLAlchemy session."""

    def __init__(self) -> None:
        self._cursor_key = secrets.token_bytes(32)

    def hasAdmittedTask(
        self, db: Session, *, workspace_id: str, project_id: str,
        sprint_id: str, task_id: str,
    ) -> bool:
        """Check the complete current Sprint/Story/Task relationship."""
        return db.execute(text("""
            SELECT 1 FROM sprints AS s
            JOIN sprint_tasks AS t ON t.sprint_id=s.id
            JOIN sprint_stories AS st ON st.sprint_id=t.sprint_id AND st.story_id=t.story_id
            JOIN tasks AS task ON task.id=t.task_id AND task.story_id=t.story_id
            WHERE s.workspace_id=:workspace_id AND s.project_id=:project_id
              AND s.id=:sprint_id AND t.task_id=:task_id
              AND t.removed_at_utc IS NULL AND st.removed_at_utc IS NULL
        """), {"workspace_id": workspace_id, "project_id": project_id,
                 "sprint_id": sprint_id, "task_id": task_id}).scalar_one_or_none() is not None

    def readCurrentTaskMembership(self, db: Session, *, workspace_id: str, project_id: str,
                                  sprint_id: str, task_id: str) -> SprintTaskMembershipServerRecord | None:
        if not self.hasAdmittedTask(db, workspace_id=workspace_id, project_id=project_id,
                                    sprint_id=sprint_id, task_id=task_id):
            return None
        _, memberships = _task_rows(db, sprint_id, task_ids=(task_id,))
        return memberships[0] if len(memberships) == 1 else None

    def readStoryMembershipBasis(self, db: Session, *, workspace_id: str, project_id: str,
                                 sprint_id: str, story_id: str) -> StoryMembershipBasis:
        _scoped_sprint(db, workspace_id, project_id, sprint_id)
        row = db.execute(text("""
            SELECT st.* FROM stories st JOIN products p ON p.id=st.product_id
            JOIN projects pr ON pr.product_id=p.id AND pr.workspace_id=p.workspace_id
            WHERE p.workspace_id=:workspace_id AND pr.id=:project_id AND st.id=:story_id
        """), {"workspace_id": workspace_id, "project_id": project_id, "story_id": story_id}).mappings().one()
        task_rows = db.execute(text("SELECT * FROM tasks WHERE story_id=:story_id ORDER BY id"),
                               {"story_id": story_id}).mappings()
        story_row = db.execute(text("""
            SELECT sprint_id AS membership_sprint_id, story_id AS membership_story_id,
                   admitted_at_utc AS membership_admitted_at_utc, removed_at_utc AS membership_removed_at_utc,
                   revision AS membership_revision FROM sprint_stories WHERE sprint_id=:sprint_id AND story_id=:story_id
        """), {"sprint_id": sprint_id, "story_id": story_id}).mappings().one_or_none()
        membership_rows = db.execute(text("""
            SELECT sprint_id AS membership_sprint_id, task_id AS membership_task_id, story_id AS membership_story_id,
                   admitted_at_utc AS membership_admitted_at_utc, removed_at_utc AS membership_removed_at_utc,
                   revision AS membership_revision FROM sprint_tasks WHERE sprint_id=:sprint_id AND story_id=:story_id
            ORDER BY task_id
        """), {"sprint_id": sprint_id, "story_id": story_id}).mappings()
        other = db.execute(text("""
            SELECT ss.sprint_id FROM sprint_stories ss JOIN sprints s ON s.id=ss.sprint_id
            WHERE s.workspace_id=:workspace_id AND ss.story_id=:story_id AND ss.sprint_id<>:sprint_id
              AND ss.removed_at_utc IS NULL AND s.state IN ('draft','planned','active') ORDER BY ss.sprint_id
        """), {"workspace_id": workspace_id, "story_id": story_id, "sprint_id": sprint_id}).scalars()
        return StoryMembershipBasis(_story(row), tuple(_task(task) for task in task_rows),
            None if story_row is None else _story_membership(story_row),
            tuple(_task_membership(membership) for membership in membership_rows), tuple(other))

    def readForYouAssignedTasks(self, db: Session, *, workspace_id: str, actor_id: str,
                                project_id: str | None, sprint_id: str | None) -> tuple[ForYouAssignedTaskFact, ...]:
        if sprint_id is not None and project_id is None:
            raise ValueError("A Sprint selection requires a Project")
        rows = db.execute(text("""
            SELECT st.sprint_id, s.project_id, st.task_id
            FROM sprint_tasks st JOIN sprint_stories ss ON ss.sprint_id=st.sprint_id AND ss.story_id=st.story_id
            JOIN sprints s ON s.id=st.sprint_id
            JOIN tasks t ON t.id=st.task_id AND t.story_id=st.story_id
            WHERE s.workspace_id=:workspace_id AND t.owner_id=:actor_id
              AND st.removed_at_utc IS NULL AND ss.removed_at_utc IS NULL
              AND s.state IN ('draft','planned','active')
              AND (:project_id IS NULL OR s.project_id=:project_id)
              AND (:sprint_id IS NULL OR s.id=:sprint_id)
            ORDER BY s.project_id, s.id, t.id
        """), {"workspace_id": workspace_id, "actor_id": actor_id,
                "project_id": project_id, "sprint_id": sprint_id}).mappings().all()
        result: list[ForYouAssignedTaskFact] = []
        for row in rows:
            sprint = _scoped_sprint(db, workspace_id, row["project_id"], row["sprint_id"])
            tasks, memberships = _task_rows(db, sprint.id, task_ids=(row["task_id"],))
            if len(tasks) != 1 or len(memberships) != 1 or tasks[0].owner_id != actor_id:
                raise ValueError("For You assignment is inconsistent")
            result.append(ForYouAssignedTaskFact(sprint, tasks[0], memberships[0]))
        return tuple(result)

    def readStoryActiveMembershipScopes(self, db: Session, *, workspace_id: str,
                                        product_id: str, story_id: str) -> tuple[tuple[str, SprintStoryMembershipServerRecord], ...]:
        """Return current, Product-consistent associations for independent disclosure checks."""
        rows = db.execute(text("""
            SELECT s.project_id, ss.sprint_id AS membership_sprint_id,
                   ss.story_id AS membership_story_id, ss.admitted_at_utc AS membership_admitted_at_utc,
                   ss.removed_at_utc AS membership_removed_at_utc, ss.revision AS membership_revision
            FROM sprint_stories ss JOIN sprints s ON s.id=ss.sprint_id
            JOIN projects p ON p.id=s.project_id AND p.workspace_id=s.workspace_id
            JOIN stories story ON story.id=ss.story_id AND story.product_id=p.product_id
            WHERE s.workspace_id=:workspace_id AND p.product_id=:product_id
              AND ss.story_id=:story_id AND ss.removed_at_utc IS NULL
            ORDER BY s.project_id, ss.sprint_id
        """), {"workspace_id": workspace_id, "product_id": product_id, "story_id": story_id}).mappings()
        return tuple((row["project_id"], _story_membership(row)) for row in rows)

    def readTaskActiveMembershipScopes(self, db: Session, *, workspace_id: str,
                                       task_id: str) -> tuple[tuple[str, SprintTaskMembershipServerRecord], ...]:
        rows = db.execute(text("""
            SELECT s.project_id, st.sprint_id AS membership_sprint_id,
                   st.task_id AS membership_task_id, st.story_id AS membership_story_id,
                   st.admitted_at_utc AS membership_admitted_at_utc,
                   st.removed_at_utc AS membership_removed_at_utc, st.revision AS membership_revision
            FROM sprint_tasks st JOIN sprint_stories ss ON ss.sprint_id=st.sprint_id AND ss.story_id=st.story_id
            JOIN sprints s ON s.id=st.sprint_id
            JOIN tasks t ON t.id=st.task_id AND t.story_id=st.story_id
            WHERE s.workspace_id=:workspace_id AND st.task_id=:task_id
              AND st.removed_at_utc IS NULL AND ss.removed_at_utc IS NULL
            ORDER BY s.project_id, st.sprint_id
        """), {"workspace_id": workspace_id, "task_id": task_id}).mappings()
        return tuple((row["project_id"], _task_membership(row)) for row in rows)

    def readSprintProjectId(self, db: Session, *, workspace_id: str, sprint_id: str) -> str | None:
        """Read the Sprint's persisted Project in the caller's transaction."""
        value = db.execute(text(
            "SELECT project_id FROM sprints WHERE workspace_id=:workspace_id AND id=:sprint_id"
        ), {"workspace_id": workspace_id, "sprint_id": sprint_id}).scalar_one_or_none()
        if value is not None and not isinstance(value, str):
            raise ValueError("Invalid Sprint Project identity")
        return value

    def readSprintAuthorizationFacts(
        self,
        db: Session,
        *,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
    ) -> tuple[
        SprintPlanningLifecycleServerRecord | None,
        SprintTaskMembershipServerRecord | None,
    ]:
        """Return scoped facts, including an absent Sprint or membership.

        These are inputs to an authorization decision, not an authorization.
        """
        sprint_row = db.execute(
            text("""
                SELECT s.*, st.team_id FROM sprints AS s
                JOIN sprint_teams AS st ON st.sprint_id = s.id
                WHERE s.workspace_id = :workspace_id AND s.project_id = :project_id
                  AND s.id = :sprint_id
            """),
            {"workspace_id": workspace_id, "project_id": project_id, "sprint_id": sprint_id},
        ).mappings().one_or_none()
        if sprint_row is None:
            return None, None
        row = db.execute(
            text("""
                SELECT sprint_id AS membership_sprint_id, task_id AS membership_task_id,
                       story_id AS membership_story_id, admitted_at_utc AS membership_admitted_at_utc,
                       removed_at_utc AS membership_removed_at_utc, revision AS membership_revision
                FROM sprint_tasks WHERE sprint_id = :sprint_id AND task_id = :task_id
            """),
            {"sprint_id": sprint_id, "task_id": task_id},
        ).mappings().one_or_none()
        return _sprint(sprint_row), None if row is None else _task_membership(row)

    def readAssignedOpenSprintTasks(
        self, db: Session, *, workspace_id: str, actor_id: str,
    ) -> tuple[tuple[SprintPlanningLifecycleServerRecord, SprintTaskMembershipServerRecord, TaskDeliveryExecutionServerRecord], ...]:
        rows = db.execute(text("""
            SELECT s.id AS sprint_id, s.workspace_id AS sprint_workspace_id,
                   s.project_id AS sprint_project_id, s.name AS sprint_name,
                   s.goal AS sprint_goal, s.start_date AS sprint_start_date,
                   s.end_date AS sprint_end_date, s.story_point_capacity AS sprint_capacity,
                   s.state AS sprint_state, s.revision AS sprint_revision, teams.team_id,
                   t.*, m.sprint_id AS membership_sprint_id, m.task_id AS membership_task_id,
                   m.story_id AS membership_story_id, m.admitted_at_utc AS membership_admitted_at_utc,
                   m.removed_at_utc AS membership_removed_at_utc, m.revision AS membership_revision
            FROM sprints s JOIN sprint_teams teams ON teams.sprint_id = s.id
            JOIN sprint_tasks m ON m.sprint_id = s.id AND m.removed_at_utc IS NULL
            JOIN sprint_stories ss ON ss.sprint_id = m.sprint_id AND ss.story_id = m.story_id AND ss.removed_at_utc IS NULL
            JOIN tasks t ON t.id = m.task_id AND t.story_id = m.story_id
            WHERE s.workspace_id = :workspace_id AND s.state IN ('draft', 'planned', 'active')
              AND t.owner_id = :actor_id
            ORDER BY s.project_id, s.start_date, s.end_date, s.id, t.id
        """), {"workspace_id": workspace_id, "actor_id": actor_id}).mappings()
        return tuple((SprintPlanningLifecycleServerRecord(
            id=row["sprint_id"], workspace_id=row["sprint_workspace_id"], project_id=row["sprint_project_id"],
            team_id=row["team_id"], name=row["sprint_name"], goal=row["sprint_goal"],
            start_date=date.fromisoformat(row["sprint_start_date"]), end_date=date.fromisoformat(row["sprint_end_date"]),
            story_point_capacity=float(row["sprint_capacity"]),
            lifecycle=SprintLifecycleServerStateMachine(state=SprintLifecycleServerCategory(row["sprint_state"])),
            revision=row["sprint_revision"]), _task_membership(row), _task(row)) for row in rows)

    def readSearchCandidates(self, db: Session, *, workspace_id: str) -> SearchSprintCandidates:
        """Read workspace candidates; search disclosure is decided by the caller."""
        params = {"workspace_id": workspace_id}
        sprints = db.execute(text("""
            SELECT s.*, st.team_id FROM sprints s JOIN sprint_teams st ON st.sprint_id = s.id
            WHERE s.workspace_id = :workspace_id ORDER BY s.id
        """), params).mappings()
        story_rows = db.execute(text("""
            SELECT ss.sprint_id AS membership_sprint_id, ss.story_id AS membership_story_id,
                   ss.admitted_at_utc AS membership_admitted_at_utc,
                   ss.removed_at_utc AS membership_removed_at_utc, ss.revision AS membership_revision
            FROM sprint_stories ss JOIN sprints s ON s.id = ss.sprint_id
            WHERE s.workspace_id = :workspace_id ORDER BY ss.sprint_id, ss.story_id
        """), params).mappings()
        task_rows = db.execute(text("""
            SELECT st.sprint_id AS membership_sprint_id, st.task_id AS membership_task_id,
                   st.story_id AS membership_story_id, st.admitted_at_utc AS membership_admitted_at_utc,
                   st.removed_at_utc AS membership_removed_at_utc, st.revision AS membership_revision
            FROM sprint_tasks st JOIN sprints s ON s.id = st.sprint_id
            WHERE s.workspace_id = :workspace_id ORDER BY st.sprint_id, st.task_id
        """), params).mappings()
        return SearchSprintCandidates(tuple(_sprint(row) for row in sprints),
                                      tuple(_story_membership(row) for row in story_rows),
                                      tuple(_task_membership(row) for row in task_rows))

    def readProductBranchRecordedWorkProtection(
        self, db: Session, *, workspace_id: str, product_id: str,
        object_type: Literal["initiative", "epic", "story", "task"], object_id: str,
    ) -> ProductBranchRecordedWorkProtection:
        """Inspect this Product branch in the same transaction as split/delete."""
        sources = {
            "initiative": "SELECT i.id FROM initiatives i JOIN products p ON p.id = i.product_id WHERE i.id = :object_id AND p.id = :product_id AND p.workspace_id = :workspace_id",
            "epic": "SELECT e.id FROM epics e JOIN products p ON p.id = e.product_id WHERE e.id = :object_id AND p.id = :product_id AND p.workspace_id = :workspace_id",
            "story": "SELECT s.id FROM stories s JOIN products p ON p.id = s.product_id WHERE s.id = :object_id AND p.id = :product_id AND p.workspace_id = :workspace_id",
            "task": "SELECT t.id FROM tasks t JOIN stories s ON s.id = t.story_id JOIN products p ON p.id = s.product_id WHERE t.id = :object_id AND p.id = :product_id AND p.workspace_id = :workspace_id",
        }
        if object_type not in sources:
            raise ValueError("Invalid Product object type")
        params = {"object_id": object_id, "product_id": product_id, "workspace_id": workspace_id}
        if db.execute(text(sources[object_type]), params).scalar_one_or_none() is None:
            raise LookupError("Product object does not match workspace and Product")
        predicates = {
            "initiative": "s.epic_id IN (SELECT id FROM epics WHERE initiative_id = :object_id AND product_id = :product_id)",
            "epic": "s.epic_id = :object_id",
            "story": "s.id = :object_id",
            "task": "0",
        }
        task_predicate = "t.id = :object_id" if object_type == "task" else "t.story_id IN (SELECT id FROM branch_stories)"
        row = db.execute(text(f"""
            WITH branch_stories AS (
                SELECT s.id FROM stories s WHERE s.product_id = :product_id AND {predicates[object_type]}
            ), branch_tasks AS (
                SELECT t.id FROM tasks t JOIN stories s ON s.id = t.story_id
                WHERE s.product_id = :product_id AND {task_predicate}
            )
            SELECT
              EXISTS (SELECT 1 FROM sprint_stories WHERE story_id IN (SELECT id FROM branch_stories) AND removed_at_utc IS NULL)
              OR EXISTS (SELECT 1 FROM sprint_tasks WHERE task_id IN (SELECT id FROM branch_tasks) AND removed_at_utc IS NULL) AS current_membership,
              EXISTS (SELECT 1 FROM sprint_stories WHERE story_id IN (SELECT id FROM branch_stories) AND removed_at_utc IS NOT NULL)
              OR EXISTS (SELECT 1 FROM sprint_tasks WHERE task_id IN (SELECT id FROM branch_tasks) AND removed_at_utc IS NOT NULL)
              OR EXISTS (SELECT 1 FROM sprint_baseline_tasks WHERE task_id IN (SELECT id FROM branch_tasks))
              OR EXISTS (SELECT 1 FROM task_execution_events WHERE task_id IN (SELECT id FROM branch_tasks))
              OR EXISTS (SELECT 1 FROM sprint_scope_events WHERE story_id IN (SELECT id FROM branch_stories) OR task_id IN (SELECT id FROM branch_tasks)) AS recorded_work
        """), params).mappings().one()
        return ProductBranchRecordedWorkProtection(bool(row["current_membership"]), bool(row["recorded_work"]))

    def _encode_cursor(
        self, scope: tuple[str | None, ...], position: tuple[str, ...]
    ) -> str:
        scope_bytes = json.dumps(scope, separators=(",", ":")).encode("utf-8")
        payload = json.dumps(
            {
                "scope": hashlib.sha256(scope_bytes).hexdigest(),
                "position": position,
            },
            separators=(",", ":"),
        ).encode("utf-8")
        signature = hmac.digest(self._cursor_key, payload, "sha256")
        return (
            base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
            + "."
            + base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")
        )

    def _decode_cursor(
        self, cursor: str, scope: tuple[str | None, ...], size: int
    ) -> tuple[str, ...]:
        payload_part, signature_part = cursor.split(".", 1)
        payload = base64.b64decode(
            payload_part + "=" * (-len(payload_part) % 4),
            altchars=b"-_",
            validate=True,
        )
        signature = base64.b64decode(
            signature_part + "=" * (-len(signature_part) % 4),
            altchars=b"-_",
            validate=True,
        )
        expected = hmac.digest(self._cursor_key, payload, "sha256")
        if not hmac.compare_digest(signature, expected):
            raise ValueError("Invalid continuation signature")
        decoded: object = json.loads(payload)
        if not isinstance(decoded, dict):
            raise ValueError("Invalid continuation")
        scope_bytes = json.dumps(scope, separators=(",", ":")).encode("utf-8")
        expected_scope = hashlib.sha256(scope_bytes).hexdigest()
        if decoded.get("scope") != expected_scope:
            raise ValueError("Continuation does not match the requested scope")
        position = decoded.get("position")
        if (
            not isinstance(position, list)
            or len(position) != size
            or not all(isinstance(value, str) for value in position)
        ):
            raise ValueError("Invalid continuation position")
        return tuple(position)

    # 
    def readDeliverySprints(
        self,
        db: Session,
        *,
        actor_id: str,
        session_id: str,
        workspace_id: str,
        project_id: str,
        calendar_date: date,
        search: str | None = None,
        continuation: str | None = None,
        page_size: int = 50,
    ) -> tuple[tuple[SprintPlanningLifecycleServerRecord, ...], str | None]:
        _positive_page_size(page_size)
        scope = (
            "delivery-sprints",
            actor_id,
            session_id,
            workspace_id,
            project_id,
            calendar_date.isoformat(),
            search,
        )
        params: dict[str, object] = {
            "workspace_id": workspace_id,
            "project_id": project_id,
            "calendar_date": calendar_date.isoformat(),
            "search": search,
            "limit": page_size + 1,
        }
        cursor_filter = ""
        if continuation is not None:
            group_text, start_text, end_text, sprint_id = self._decode_cursor(
                continuation, scope, 4
            )
            if group_text not in ("0", "1"):
                raise ValueError("Invalid continuation group")
            date.fromisoformat(start_text)
            date.fromisoformat(end_text)
            params.update(
                {
                    "cursor_group": int(group_text),
                    "cursor_start": start_text,
                    "cursor_end": end_text,
                    "cursor_id": sprint_id,
                }
            )
            cursor_filter = """
                AND (
                    CASE WHEN s.end_date >= :calendar_date THEN 0 ELSE 1 END
                        > :cursor_group
                    OR (
                        CASE WHEN s.end_date >= :calendar_date THEN 0 ELSE 1 END
                            = :cursor_group
                        AND (
                            s.start_date < :cursor_start
                            OR (s.start_date = :cursor_start
                                AND s.end_date < :cursor_end)
                            OR (s.start_date = :cursor_start
                                AND s.end_date = :cursor_end
                                AND s.id > :cursor_id)
                        )
                    )
                )
            """
        rows = db.execute(
            text(
                f"""
                SELECT s.*, st.team_id
                FROM sprints AS s
                JOIN sprint_teams AS st ON st.sprint_id = s.id
                WHERE s.workspace_id = :workspace_id
                  AND s.project_id = :project_id
                  AND s.start_date <= :calendar_date
                  AND (:search IS NULL OR instr(lower(s.name), lower(:search)) > 0)
                  {cursor_filter}
                ORDER BY CASE WHEN s.end_date >= :calendar_date THEN 0 ELSE 1 END,
                         s.start_date DESC, s.end_date DESC, s.id ASC
                LIMIT :limit
                """
            ),
            params,
        ).mappings().all()
        page_rows = rows[:page_size]
        records = tuple(_sprint(row) for row in page_rows)
        next_cursor: str | None = None
        if len(rows) > page_size:
            last = records[-1]
            group = "0" if last.end_date >= calendar_date else "1"
            next_cursor = self._encode_cursor(
                scope,
                (
                    group,
                    last.start_date.isoformat(),
                    last.end_date.isoformat(),
                    last.id,
                ),
            )
        return records, next_cursor

    # 
    def readAdmittedWork(
        self,
        db: Session,
        *,
        actor_id: str,
        session_id: str,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        collection: Literal["board_tasks", "outline_stories"],
        continuation: str | None = None,
        page_size: int = 50,
    ) -> AdmittedWorkPage:
        _positive_page_size(page_size)
        if not actor_id or not session_id:
            raise ValueError("Admitted work requires actor and session")
        _scoped_sprint(db, workspace_id, project_id, sprint_id)
        if collection not in ("board_tasks", "outline_stories"):
            raise ValueError("Unsupported admitted-work collection")
        scope = ("admitted-work", actor_id, session_id, workspace_id, project_id, sprint_id, collection)
        after: str | None = None
        if continuation is not None:
            (after,) = self._decode_cursor(continuation, scope, 1)

        if collection == "board_tasks":
            statement = text(
                """
                SELECT st.task_id
                FROM sprint_tasks AS st
                JOIN sprint_stories AS ss
                  ON ss.sprint_id = st.sprint_id AND ss.story_id = st.story_id
                JOIN tasks AS t ON t.id = st.task_id AND t.story_id = st.story_id
                WHERE st.sprint_id = :sprint_id
                  AND st.removed_at_utc IS NULL
                  AND ss.removed_at_utc IS NULL
                  AND (:after IS NULL OR st.task_id > :after)
                ORDER BY st.task_id
                LIMIT :limit
                """
            )
        else:
            statement = text(
                """
                SELECT ss.story_id
                FROM sprint_stories AS ss
                JOIN stories AS s ON s.id = ss.story_id
                WHERE ss.sprint_id = :sprint_id
                  AND ss.removed_at_utc IS NULL
                  AND (:after IS NULL OR ss.story_id > :after)
                ORDER BY ss.story_id
                LIMIT :limit
                """
            )
        ids: list[str] = list(
            db.execute(
                statement,
                {"sprint_id": sprint_id, "after": after, "limit": page_size + 1},
            ).scalars()
        )
        page_ids = ids[:page_size]
        next_cursor = (
            self._encode_cursor(scope, (page_ids[-1],))
            if len(ids) > page_size
            else None
        )

        if collection == "board_tasks":
            tasks, task_memberships = _task_rows(
                db, sprint_id, task_ids=page_ids
            )
            story_ids = tuple(sorted({task.story_id for task in tasks}))
            stories, story_memberships = _story_rows(db, sprint_id, story_ids)
        else:
            stories, story_memberships = _story_rows(db, sprint_id, page_ids)
            tasks, task_memberships = _task_rows(
                db, sprint_id, story_ids=page_ids
            )

        # The controller must authorize each total input before aggregation.
        return AdmittedWorkPage(
            stories=stories,
            tasks=tasks,
            story_memberships=story_memberships,
            task_memberships=task_memberships,
            point_inputs=_point_inputs(db, sprint_id),
            continuation=next_cursor,
        )

    # 
    def readAdmittedSprintDetails(
        self,
        db: Session,
        *,
        actor_id: str,
        session_id: str,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        continuation: str | None = None,
        page_size: int = 50,
    ) -> SprintDetailPage:
        sprint = _scoped_sprint(db, workspace_id, project_id, sprint_id)
        page = self.readAdmittedWork(
            db,
            actor_id=actor_id,
            session_id=session_id,
            workspace_id=workspace_id,
            project_id=project_id,
            sprint_id=sprint_id,
            collection="outline_stories",
            continuation=continuation,
            page_size=page_size,
        )
        return SprintDetailPage(
            sprint=sprint,
            story_memberships=page.story_memberships,
            task_memberships=page.task_memberships,
            point_inputs=page.point_inputs,
            continuation=page.continuation,
        )

    # 
    def saveAdmission(
        self,
        db: Session,
        *,
        story_membership: SprintStoryMembershipServerRecord,
        task_memberships: tuple[SprintTaskMembershipServerRecord, ...],
        proposal_effect: AdmissionProposalEffect,
    ) -> StoryMembershipChangeResult:
        if story_membership.removed_at_utc is not None or story_membership.admitted_at_utc.utcoffset() != timedelta(0):
            raise ValueError("Admission requires an active Story membership")
        seen: set[str] = set()
        for membership in task_memberships:
            if (
                membership.sprint_id != story_membership.sprint_id
                or membership.story_id != story_membership.story_id
                or membership.removed_at_utc is not None
                or membership.admitted_at_utc.utcoffset() != timedelta(0)
                or membership.task_id in seen
            ):
                raise ValueError("Invalid admission Task membership")
            seen.add(membership.task_id)

        with db.begin_nested():
            child_ids = set(db.execute(text("SELECT id FROM tasks WHERE story_id = :story_id"),
                                       {"story_id": story_membership.story_id}).scalars())
            if child_ids != seen:
                raise RuntimeError("Admission requires the complete current Task set")
            existing = db.execute(text("SELECT revision, removed_at_utc FROM sprint_stories WHERE sprint_id = :sprint_id AND story_id = :story_id"),
                                  {"sprint_id": story_membership.sprint_id, "story_id": story_membership.story_id}).mappings().one_or_none()
            if existing is None:
                if story_membership.revision != 0:
                    raise ValueError("A new Story membership starts at revision zero")
            elif existing["removed_at_utc"] is None or story_membership.revision != existing["revision"] + 1:
                raise RuntimeError("Story membership is active or its revision is stale")
            saved_story_id = db.execute(
                text(
                    """
                    INSERT INTO sprint_stories
                        (sprint_id, story_id, admitted_at_utc, removed_at_utc, revision)
                    VALUES (:sprint_id, :story_id, :admitted_at, NULL, :revision)
                    ON CONFLICT (sprint_id, story_id) DO UPDATE SET
                        admitted_at_utc = excluded.admitted_at_utc,
                        removed_at_utc = NULL,
                        revision = excluded.revision
                    WHERE sprint_stories.removed_at_utc IS NOT NULL
                      AND excluded.revision = sprint_stories.revision + 1
                    RETURNING story_id
                    """
                ),
                {
                    "sprint_id": story_membership.sprint_id,
                    "story_id": story_membership.story_id,
                    "admitted_at": story_membership.admitted_at_utc.isoformat(),
                    "revision": story_membership.revision,
                },
            ).scalar_one_or_none()
            if saved_story_id is None:
                raise RuntimeError("Story membership is active or its revision is stale")

            for membership in task_memberships:
                self._save_task_admission(db, membership)
            proposal, effect = self._apply_proposal_effect(db, story_membership.story_id, proposal_effect)

        return StoryMembershipChangeResult(
            story_membership=story_membership,
            task_memberships=task_memberships,
            affected_proposal=proposal if effect is not None else None,
            proposal_effect=effect,
            current_proposal=proposal,
        )

    def _apply_proposal_effect(
        self, db: Session, story_id: str, effect: AdmissionProposalEffect,
    ) -> tuple[CurrentStoryProposalServerRecord | None, MembershipProposalEffectServerValue | None]:
        current = self.readProposal(db, story_id=story_id)
        if (effect.expected_proposal_id is None) != (effect.expected_revision is None):
            raise ValueError("Proposal identity and revision must be supplied together")
        if current is None:
            if effect.expected_proposal_id is not None:
                raise RuntimeError("Proposal is missing or stale")
        elif current.proposal_id != effect.expected_proposal_id or current.revision != effect.expected_revision:
            raise RuntimeError("Proposal identity or revision is stale")
        if effect.action == "retain":
            if effect.resulting_proposal is not None:
                raise ValueError("A retained proposal cannot have a replacement")
            return current, None
        if effect.action == "delete":
            if current is None or effect.resulting_proposal is not None:
                raise ValueError("Proposal deletion requires an existing proposal")
            self.deleteProposal(db, story_id=story_id, proposal_id=current.proposal_id, expected_revision=current.revision)
            return None, MembershipProposalEffectServerValue(current.proposal_id, current.sprint_id, None, current.revision)
        if effect.action != "replace" or effect.resulting_proposal is None:
            raise ValueError("A proposal replacement is required")
        result = effect.resulting_proposal
        if result.story_id != story_id:
            raise ValueError("Proposal Story does not match membership")
        if current is not None and current.proposal_id == result.proposal_id:
            self.saveProposal(db, proposal=result, expected_revision=current.revision)
        else:
            if result.revision != 0:
                raise ValueError("A new proposal starts at revision zero")
            if current is not None:
                self.deleteProposal(db, story_id=story_id, proposal_id=current.proposal_id, expected_revision=current.revision)
            self.saveProposal(db, proposal=result, expected_revision=None)
        return result, MembershipProposalEffectServerValue(
            result.proposal_id, None if current is None else current.sprint_id, result.sprint_id, result.revision)

    @staticmethod
    def _save_task_admission(
        db: Session, membership: SprintTaskMembershipServerRecord
    ) -> None:
        existing = db.execute(text("SELECT revision, removed_at_utc FROM sprint_tasks WHERE sprint_id = :sprint_id AND task_id = :task_id"),
                              {"sprint_id": membership.sprint_id, "task_id": membership.task_id}).mappings().one_or_none()
        if existing is None:
            if membership.revision != 0:
                raise ValueError("A new Task membership starts at revision zero")
        elif existing["removed_at_utc"] is None or membership.revision != existing["revision"] + 1:
            raise RuntimeError("Task membership is active or its revision is stale")
        saved_task_id = db.execute(
            text(
                """
                INSERT INTO sprint_tasks
                    (sprint_id, task_id, story_id, admitted_at_utc,
                     removed_at_utc, revision)
                VALUES (:sprint_id, :task_id, :story_id, :admitted_at, NULL, :revision)
                ON CONFLICT (sprint_id, task_id) DO UPDATE SET
                    story_id = excluded.story_id,
                    admitted_at_utc = excluded.admitted_at_utc,
                    removed_at_utc = NULL,
                    revision = excluded.revision
                WHERE sprint_tasks.removed_at_utc IS NOT NULL
                  AND sprint_tasks.story_id = excluded.story_id
                  AND excluded.revision = sprint_tasks.revision + 1
                RETURNING task_id
                """
            ),
            {
                "sprint_id": membership.sprint_id,
                "task_id": membership.task_id,
                "story_id": membership.story_id,
                "admitted_at": membership.admitted_at_utc.isoformat(),
                "revision": membership.revision,
            },
        ).scalar_one_or_none()
        if saved_task_id is None:
            raise RuntimeError("Task membership is active or its revision is stale")

    def saveTaskMembership(
        self, db: Session, *, membership: SprintTaskMembershipServerRecord
    ) -> SprintTaskMembershipServerRecord:
        if membership.removed_at_utc is not None or membership.admitted_at_utc.utcoffset() != timedelta(0):
            raise ValueError("Task admission requires an active membership")
        with db.begin_nested():
            parent = db.execute(
                text(
                    """
                    SELECT story_id FROM sprint_stories
                    WHERE sprint_id = :sprint_id AND story_id = :story_id
                      AND removed_at_utc IS NULL
                    """
                ),
                {"sprint_id": membership.sprint_id, "story_id": membership.story_id},
            ).scalar_one()
            if parent != membership.story_id:
                raise RuntimeError("Task membership parent does not match")
            self._save_task_admission(db, membership)
        return membership

    def readCapacitySprint(
        self, db: Session, *, workspace_id: str, project_id: str, sprint_id: str
    ) -> SprintPlanningLifecycleServerRecord:
        """Read one Sprint in the caller's separately authorized capacity transaction."""
        return _scoped_sprint(db, workspace_id, project_id, sprint_id)

    def readPlanningContext(
        self, db: Session, *, actor_id: str, session_id: str,
        workspace_id: str, project_id: str | None, sprint_id: str | None,
        start_date: date | None, end_date: date | None,
        continuation: str | None = None, page_size: int = 50,
    ) -> PlanningContextPage:
        _positive_page_size(page_size)
        if not actor_id or not session_id:
            raise ValueError("Planning context requires actor and session")
        if sprint_id is not None and project_id is None:
            raise ValueError("A selected Sprint requires its Project")
        if start_date is not None and end_date is not None and start_date > end_date:
            raise ValueError("Planning start date is after its end date")
        scope = ("planning-context", actor_id, session_id, workspace_id, project_id,
                 sprint_id, start_date.isoformat() if start_date else None,
                 end_date.isoformat() if end_date else None)
        after = self._decode_cursor(continuation, scope, 4) if continuation else None
        rows = db.execute(text("""
            SELECT p.id AS lane_project_id, p.workspace_id AS project_workspace_id,
                   p.product_id, p.project_key, p.name AS project_name,
                   p.revision AS project_revision, a.team_id AS project_team_id,
                   s.*, st.team_id
            FROM projects AS p
            JOIN project_team_associations AS a
              ON a.project_id = p.id AND a.workspace_id = p.workspace_id
            LEFT JOIN sprints AS s ON s.project_id = p.id AND s.workspace_id = p.workspace_id
              AND (:sprint_id IS NULL OR s.id = :sprint_id)
              AND (:start_date IS NULL OR s.end_date >= :start_date)
              AND (:end_date IS NULL OR s.start_date <= :end_date)
            LEFT JOIN sprint_teams AS st ON st.sprint_id = s.id
            WHERE p.workspace_id = :workspace_id
              AND (:project_id IS NULL OR p.id = :project_id)
              AND (:sprint_id IS NULL OR s.id IS NOT NULL)
              AND (:after_project IS NULL OR
                   (p.id, coalesce(s.start_date, ''), coalesce(s.end_date, ''), coalesce(s.id, ''))
                    > (:after_project, :after_start, :after_end, :after_id))
            ORDER BY p.id, coalesce(s.start_date, ''), coalesce(s.end_date, ''), coalesce(s.id, '')
            LIMIT :limit
        """), {"workspace_id": workspace_id, "project_id": project_id, "sprint_id": sprint_id,
               "start_date": start_date.isoformat() if start_date else None,
               "end_date": end_date.isoformat() if end_date else None,
               "after_project": after[0] if after else None, "after_start": after[1] if after else None,
               "after_end": after[2] if after else None, "after_id": after[3] if after else None,
               "limit": page_size + 1}).mappings().all()
        page = rows[:page_size]
        projects_by_id = {
            row["lane_project_id"]: ProjectDeliveryAssociationServerRecord(
                id=row["lane_project_id"], workspace_id=row["project_workspace_id"],
                product_id=row["product_id"], team_id=row["project_team_id"],
                project_key=row["project_key"], name=row["project_name"], revision=row["project_revision"])
            for row in page
        }
        sprints = tuple(_sprint(row) for row in page if row["id"] is not None)
        team_ids = sorted({p.team_id for p in projects_by_id.values()} | {s.team_id for s in sprints})
        teams: tuple[DeliveryTeamParticipationServerRecord, ...] = ()
        if team_ids:
            team_rows = db.execute(text("""
                SELECT id, workspace_id, name, revision FROM teams
                WHERE workspace_id = :workspace_id AND id IN :ids ORDER BY id
            """).bindparams(bindparam("ids", expanding=True)),
                {"workspace_id": workspace_id, "ids": team_ids}).mappings().all()
            member_rows = db.execute(text("""
                SELECT team_id, account_id FROM team_memberships
                WHERE workspace_id = :workspace_id AND team_id IN :ids ORDER BY team_id, account_id
            """).bindparams(bindparam("ids", expanding=True)),
                {"workspace_id": workspace_id, "ids": team_ids}).mappings().all()
            teams = tuple(DeliveryTeamParticipationServerRecord(
                id=row["id"], workspace_id=row["workspace_id"], name=row["name"], revision=row["revision"],
                member_account_ids=tuple(m["account_id"] for m in member_rows if m["team_id"] == row["id"]))
                for row in team_rows)
        story_memberships: list[SprintStoryMembershipServerRecord] = []
        task_memberships: list[SprintTaskMembershipServerRecord] = []
        proposals: list[CurrentStoryProposalServerRecord] = []
        for sprint in sprints:
            ids = list(db.execute(text("SELECT story_id FROM sprint_stories WHERE sprint_id = :id AND removed_at_utc IS NULL ORDER BY story_id"), {"id": sprint.id}).scalars())
            _, story_page = _story_rows(db, sprint.id, ids)
            _, task_page = _task_rows(db, sprint.id, story_ids=ids)
            story_memberships.extend(story_page)
            task_memberships.extend(task_page)
            proposal_rows = db.execute(text("SELECT * FROM story_proposals WHERE sprint_id = :id ORDER BY story_id"), {"id": sprint.id}).mappings()
            proposals.extend(_proposal(row) for row in proposal_rows)
        cursor = None
        if len(rows) > page_size:
            last = page[-1]
            cursor = self._encode_cursor(scope, (last["lane_project_id"], last["start_date"] or "", last["end_date"] or "", last["id"] or ""))
        return PlanningContextPage(tuple(projects_by_id.values()), teams, sprints,
                                   tuple(story_memberships), tuple(task_memberships), cursor, tuple(proposals))

    # 
    def createSprint(
        self,
        db: Session,
        *,
        sprint: SprintPlanningLifecycleServerRecord,
        project: ProjectDeliveryAssociationServerRecord,
    ) -> SprintPlanningLifecycleServerRecord:
        if (
            sprint.lifecycle.state != SprintLifecycleServerCategory.DRAFT
            or sprint.workspace_id != project.workspace_id
            or sprint.project_id != project.id
            or sprint.team_id != project.team_id
        ):
            raise ValueError("Sprint does not match the Draft Project association")
        with db.begin_nested():
            inserted = db.execute(
                text(
                    """
                    INSERT INTO sprints
                        (id, workspace_id, project_id, name, goal, start_date,
                         end_date, story_point_capacity, state, revision)
                    SELECT :id, :workspace_id, :project_id, :name, :goal,
                           :start_date, :end_date, :capacity, :state, :revision
                    FROM projects AS p
                    JOIN project_team_associations AS a
                      ON a.project_id = p.id AND a.workspace_id = p.workspace_id
                    WHERE p.id = :project_id AND p.workspace_id = :workspace_id
                      AND p.product_id = :product_id AND p.revision = :project_revision
                      AND a.team_id = :team_id
                    RETURNING id
                    """
                ),
                {
                    "id": sprint.id,
                    "workspace_id": sprint.workspace_id,
                    "project_id": sprint.project_id,
                    "name": sprint.name,
                    "goal": sprint.goal,
                    "start_date": sprint.start_date.isoformat(),
                    "end_date": sprint.end_date.isoformat(),
                    "capacity": sprint.story_point_capacity,
                    "state": sprint.lifecycle.state.value,
                    "revision": sprint.revision,
                    "product_id": project.product_id,
                    "project_revision": project.revision,
                    "team_id": sprint.team_id,
                },
            ).scalar_one_or_none()
            if inserted is None:
                raise RuntimeError("Project association is missing or stale")
            db.execute(
                text(
                    "INSERT INTO sprint_teams (sprint_id, team_id) "
                    "VALUES (:sprint_id, :team_id)"
                ),
                {"sprint_id": sprint.id, "team_id": sprint.team_id},
            )
            staged = _sprint_by_id(db, sprint.id)
        return staged

    def saveSprint(
        self,
        db: Session,
        *,
        sprint: SprintPlanningLifecycleServerRecord,
        expected_revision: int,
    ) -> SprintPlanningLifecycleServerRecord:
        if sprint.revision != expected_revision:
            raise ValueError("Sprint record and expected revision differ")
        with db.begin_nested():
            updated = db.execute(
                text(
                    """
                    UPDATE sprints
                    SET name = :name, goal = :goal,
                        start_date = :start_date, end_date = :end_date,
                        revision = revision + 1
                    WHERE id = :id AND workspace_id = :workspace_id
                      AND project_id = :project_id AND revision = :revision
                      AND state = :state AND state IN ('draft', 'planned')
                      AND EXISTS (
                          SELECT 1 FROM sprint_teams
                          WHERE sprint_id = sprints.id AND team_id = :team_id
                      )
                    RETURNING id
                    """
                ),
                {
                    "id": sprint.id,
                    "workspace_id": sprint.workspace_id,
                    "project_id": sprint.project_id,
                    "team_id": sprint.team_id,
                    "name": sprint.name,
                    "goal": sprint.goal,
                    "start_date": sprint.start_date.isoformat(),
                    "end_date": sprint.end_date.isoformat(),
                    "revision": expected_revision,
                    "state": sprint.lifecycle.state.value,
                },
            ).scalar_one_or_none()
            if updated is None:
                raise RuntimeError("Sprint is missing, ineligible, or stale")
            staged = _sprint_by_id(db, sprint.id)
        return staged

    # 
    def transition(
        self,
        db: Session,
        *,
        sprint_id: str,
        expected_revision: int,
        previous_state: SprintLifecycleServerCategory,
        new_state: SprintLifecycleServerCategory,
    ) -> SprintPlanningLifecycleServerRecord:
        if (
            previous_state,
            new_state,
        ) not in SprintLifecycleServerStateMachine.LEGAL_TRANSITIONS:
            raise ValueError("Illegal Sprint lifecycle transition")
        with db.begin_nested():
            updated = db.execute(
                text(
                    """
                    UPDATE sprints SET state = :new_state, revision = revision + 1
                    WHERE id = :sprint_id AND revision = :revision
                      AND state = :previous_state
                    RETURNING id
                    """
                ),
                {
                    "sprint_id": sprint_id,
                    "revision": expected_revision,
                    "previous_state": previous_state.value,
                    "new_state": new_state.value,
                },
            ).scalar_one_or_none()
            if updated is None:
                raise RuntimeError("Sprint state or revision is stale")
            staged = _sprint_by_id(db, sprint_id)
        return staged

    # 
    def savePointCapacity(
        self,
        db: Session,
        *,
        sprint_id: str,
        capacity: float,
        expected_revision: int,
    ) -> SprintPlanningLifecycleServerRecord:
        with db.begin_nested():
            updated = db.execute(
                text(
                    """
                    UPDATE sprints
                    SET story_point_capacity = :capacity, revision = revision + 1
                    WHERE id = :sprint_id AND revision = :revision
                    RETURNING id
                    """
                ),
                {
                    "sprint_id": sprint_id,
                    "capacity": capacity,
                    "revision": expected_revision,
                },
            ).scalar_one_or_none()
            if updated is None:
                raise RuntimeError("Sprint is missing or its revision is stale")
            staged = _sprint_by_id(db, sprint_id)
        return staged

    def readProposal(
        self, db: Session, *, story_id: str
    ) -> CurrentStoryProposalServerRecord | None:
        row = db.execute(
            text("SELECT * FROM story_proposals WHERE story_id = :story_id"),
            {"story_id": story_id},
        ).mappings().one_or_none()
        return None if row is None else _proposal(row)

    def readProposedStories(
        self, db: Session, *, workspace_id: str, project_id: str, sprint_id: str, product_id: str,
    ) -> tuple[ProposedStoryCandidate, ...]:
        """Read all current proposals for the exact Sprint, before disclosure or paging."""
        _scoped_sprint(db, workspace_id, project_id, sprint_id)
        rows = db.execute(text("""
            SELECT s.*, EXISTS(SELECT 1 FROM sprint_stories AS m
                               WHERE m.sprint_id=:sprint_id AND m.story_id=s.id
                                 AND m.removed_at_utc IS NULL) AS admitted_in_destination,
                   EXISTS(SELECT 1 FROM sprint_stories AS m
                          JOIN sprints AS other ON other.id=m.sprint_id
                          WHERE m.story_id=s.id AND m.sprint_id<>:sprint_id
                            AND m.removed_at_utc IS NULL AND other.workspace_id=:workspace_id
                            AND other.state IN ('draft', 'planned', 'active')) AS admitted_in_other_open_sprint
            FROM story_proposals AS p JOIN stories AS s ON s.id=p.story_id
            WHERE p.sprint_id=:sprint_id ORDER BY s.id
        """), {"sprint_id": sprint_id, "workspace_id": workspace_id}).mappings()
        result: list[ProposedStoryCandidate] = []
        for row in rows:
            story = _story(row)
            proposal = self.readProposal(db, story_id=story.id)
            if (story.product_id != product_id or proposal is None or proposal.sprint_id != sprint_id
                    or proposal.story_id != story.id):
                raise ValueError("Proposed Story or destination relationship is inconsistent")
            result.append(ProposedStoryCandidate(story, proposal, bool(row["admitted_in_destination"]),
                                                 bool(row["admitted_in_other_open_sprint"])))
        return tuple(result)

    def saveProposal(
        self,
        db: Session,
        *,
        proposal: CurrentStoryProposalServerRecord,
        expected_revision: int | None,
    ) -> CurrentStoryProposalServerRecord:
        params = {
            "id": proposal.proposal_id,
            "story_id": proposal.story_id,
            "sprint_id": proposal.sprint_id,
            "proposed_by": proposal.proposed_by,
            "proposed_at": proposal.proposed_at_utc.isoformat(),
            "revision": proposal.revision,
            "expected_revision": expected_revision,
        }
        with db.begin_nested():
            if expected_revision is None:
                db.execute(
                    text(
                        """
                        INSERT INTO story_proposals
                            (id, story_id, sprint_id, proposed_by,
                             proposed_at_utc, revision)
                        VALUES (:id, :story_id, :sprint_id, :proposed_by,
                                :proposed_at, :revision)
                        """
                    ),
                    params,
                )
            else:
                if proposal.revision != expected_revision + 1:
                    raise ValueError("Proposal revision must advance by one")
                updated = db.execute(
                    text(
                        """
                        UPDATE story_proposals
                        SET sprint_id = :sprint_id, proposed_by = :proposed_by,
                            proposed_at_utc = :proposed_at, revision = :revision
                        WHERE story_id = :story_id AND id = :id
                          AND revision = :expected_revision
                        RETURNING story_id
                        """
                    ),
                    params,
                ).scalar_one_or_none()
                if updated is None:
                    raise RuntimeError("Proposal is missing or its revision is stale")
        return proposal

    def saveProposals(
        self,
        db: Session,
        *,
        proposals: tuple[CurrentStoryProposalServerRecord, ...],
        expected_revisions: Mapping[str, int | None],
    ) -> tuple[CurrentStoryProposalServerRecord, ...]:
        story_ids = tuple(proposal.story_id for proposal in proposals)
        if len(set(story_ids)) != len(story_ids) or set(story_ids) != set(
            expected_revisions
        ):
            raise ValueError("Proposal revision set does not match the Stories")
        with db.begin_nested():
            saved = tuple(
                self.saveProposal(
                    db,
                    proposal=proposal,
                    expected_revision=expected_revisions[proposal.story_id],
                )
                for proposal in proposals
            )
        return saved

    def deleteProposal(
        self,
        db: Session,
        *,
        story_id: str,
        proposal_id: str,
        expected_revision: int,
    ) -> CurrentStoryProposalServerRecord:
        with db.begin_nested():
            row = db.execute(
                text(
                    """
                    DELETE FROM story_proposals
                    WHERE story_id = :story_id AND id = :proposal_id
                      AND revision = :revision
                    RETURNING *
                    """
                ),
                {
                    "story_id": story_id,
                    "proposal_id": proposal_id,
                    "revision": expected_revision,
                },
            ).mappings().one_or_none()
            if row is None:
                raise RuntimeError("Proposal is missing or its revision is stale")
            deleted = _proposal(row)
        return deleted

    def readTimeline(
        self,
        db: Session,
        *,
        workspace_id: str,
        start_date: date,
        end_date: date,
        project_id: str | None = None,
        continuation: str | None = None,
        page_size: int = 50,
    ) -> TimelinePage:
        _positive_page_size(page_size)
        if start_date > end_date:
            raise ValueError("Timeline start date is after its end date")
        scope = (
            "timeline",
            workspace_id,
            project_id,
            start_date.isoformat(),
            end_date.isoformat(),
        )
        after: str | None = None
        if continuation is not None:
            (after,) = self._decode_cursor(continuation, scope, 1)
        project_rows = db.execute(
            text(
                """
                SELECT p.id, p.workspace_id, p.product_id, a.team_id,
                       p.project_key, p.name, p.revision
                FROM projects AS p
                JOIN project_team_associations AS a
                  ON a.project_id = p.id AND a.workspace_id = p.workspace_id
                WHERE p.workspace_id = :workspace_id
                  AND (:project_id IS NULL OR p.id = :project_id)
                  AND (:after IS NULL OR p.id > :after)
                ORDER BY p.id
                LIMIT :limit
                """
            ),
            {
                "workspace_id": workspace_id,
                "project_id": project_id,
                "after": after,
                "limit": page_size + 1,
            },
        ).mappings().all()
        page_rows = project_rows[:page_size]
        projects = tuple(
            ProjectDeliveryAssociationServerRecord(
                id=row["id"],
                workspace_id=row["workspace_id"],
                product_id=row["product_id"],
                team_id=row["team_id"],
                project_key=row["project_key"],
                name=row["name"],
                revision=row["revision"],
            )
            for row in page_rows
        )
        next_cursor = (
            self._encode_cursor(scope, (projects[-1].id,))
            if len(project_rows) > page_size
            else None
        )
        sprints: tuple[SprintPlanningLifecycleServerRecord, ...] = ()
        if projects:
            statement = text(
                """
                SELECT s.*, st.team_id
                FROM sprints AS s
                JOIN sprint_teams AS st ON st.sprint_id = s.id
                WHERE s.workspace_id = :workspace_id
                  AND s.project_id IN :project_ids
                  AND s.start_date <= :end_date AND s.end_date >= :start_date
                ORDER BY s.project_id, s.start_date, s.end_date, s.id
                """
            ).bindparams(bindparam("project_ids", expanding=True))
            rows = db.execute(
                statement,
                {
                    "workspace_id": workspace_id,
                    "project_ids": [project.id for project in projects],
                    "start_date": start_date.isoformat(),
                    "end_date": end_date.isoformat(),
                },
            ).mappings().all()
            sprints = tuple(_sprint(row) for row in rows)
        return TimelinePage(
            projects=projects, sprints=sprints, continuation=next_cursor
        )

    def readHandoffChoices(
        self, db: Session, *, workspace_id: str, project_id: str
    ) -> tuple[SprintPlanningLifecycleServerRecord, ...]:
        rows = db.execute(text("""
            SELECT s.*, st.team_id FROM sprints s
            JOIN sprint_teams st ON st.sprint_id = s.id
            WHERE s.workspace_id = :workspace_id AND s.project_id = :project_id
              AND s.state IN ('draft', 'planned', 'active')
            ORDER BY s.start_date, s.end_date, s.id
        """), {"workspace_id": workspace_id, "project_id": project_id}).mappings()
        # The controller rechecks eligibility, source and disclosure decisions.
        return tuple(_sprint(row) for row in rows)

    def readHandoffSprintChoicePage(
        self, db: Session, *, actor_id: str, session_id: str, workspace_id: str,
        product_id: str, source_type: Literal["epic", "story", "task"], source_id: str,
        project_id: str, selected_sprint_id: str | None = None,
        continuation: str | None = None, page_size: int = 50,
    ) -> HandoffSprintChoicePage:
        _positive_page_size(page_size)
        if not actor_id or not session_id:
            raise ValueError("Handoff requires actor and session")
        sources = {
            "epic": "SELECT e.revision FROM epics e WHERE e.id = :source_id AND e.product_id = :product_id",
            "story": "SELECT s.revision FROM stories s WHERE s.id = :source_id AND s.product_id = :product_id",
            "task": "SELECT t.revision FROM tasks t JOIN stories s ON s.id = t.story_id WHERE t.id = :source_id AND s.product_id = :product_id",
        }
        if source_type not in sources:
            raise ValueError("Invalid handoff source type")
        params = {"workspace_id": workspace_id, "product_id": product_id,
                  "source_id": source_id, "project_id": project_id}
        project = db.execute(text("""
            SELECT id FROM projects WHERE id = :project_id AND product_id = :product_id
              AND workspace_id = :workspace_id
        """), params).scalar_one_or_none()
        source_revision = db.execute(text(sources[source_type]), params).scalar_one_or_none()
        if project is None or source_revision is None:
            raise LookupError("Handoff source or destination Project does not match")
        if selected_sprint_id is not None:
            _scoped_sprint(db, workspace_id, project_id, selected_sprint_id)
        candidates = self.readHandoffChoices(db, workspace_id=workspace_id, project_id=project_id)
        basis = hashlib.sha256(json.dumps([
            (item.id, item.revision, item.start_date.isoformat(), item.end_date.isoformat(), item.team_id, item.lifecycle.state.value)
            for item in candidates
        ], ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
        scope = ("handoff-sprints", actor_id, session_id, workspace_id, product_id,
                 source_type, source_id, str(source_revision), project_id, selected_sprint_id, basis)
        after = self._decode_cursor(continuation, scope, 3) if continuation else None
        rows = db.execute(text("""
            SELECT s.*, st.team_id FROM sprints s JOIN sprint_teams st ON st.sprint_id = s.id
            WHERE s.workspace_id = :workspace_id AND s.project_id = :project_id
              AND s.state IN ('draft', 'planned', 'active')
              AND (:after_start IS NULL OR (s.start_date, s.end_date, s.id) > (:after_start, :after_end, :after_id))
            ORDER BY s.start_date, s.end_date, s.id LIMIT :limit
        """), {"workspace_id": workspace_id, "project_id": project_id,
               "after_start": after[0] if after else None, "after_end": after[1] if after else None,
               "after_id": after[2] if after else None, "limit": page_size + 1}).mappings().all()
        sprints = tuple(_sprint(row) for row in rows[:page_size])
        cursor = None
        if len(rows) > page_size:
            last = sprints[-1]
            cursor = self._encode_cursor(scope, (last.start_date.isoformat(), last.end_date.isoformat(), last.id))
        return HandoffSprintChoicePage(source_revision, sprints, cursor)

    def readHandoffAffectedStories(
        self, db: Session, *, actor_id: str, session_id: str,
        workspace_id: str, product_id: str, epic_id: str, project_id: str,
        sprint_id: str, continuation: str | None = None, page_size: int | None = 50,
    ) -> HandoffAffectedStoryPage:
        """Return source-bound candidates; caller determines current eligibility.

        page_size=None reads the complete set in the command transaction for
        revalidation; paged reads bind their cursor to the Epic revision.
        """
        if not actor_id or not session_id:
            raise ValueError("Handoff requires actor and session")
        if page_size is not None:
            _positive_page_size(page_size)
        elif continuation is not None:
            raise ValueError("A complete read cannot continue a page")
        epic = db.execute(text("""
            SELECT e.revision FROM epics e JOIN products p ON p.id = e.product_id
            JOIN projects pr ON pr.product_id = p.id AND pr.workspace_id = p.workspace_id
            WHERE p.workspace_id = :workspace_id AND p.id = :product_id
              AND e.id = :epic_id AND pr.id = :project_id
        """), {"workspace_id": workspace_id, "product_id": product_id,
                "epic_id": epic_id, "project_id": project_id}).scalar_one()
        destination = _scoped_sprint(db, workspace_id, project_id, sprint_id)
        basis_rows = db.execute(text("""
            SELECT s.id, s.revision, p.id AS proposal_id, p.sprint_id, p.revision AS proposal_revision
            FROM stories s LEFT JOIN story_proposals p ON p.story_id=s.id
            WHERE s.product_id=:product_id AND s.epic_id=:epic_id ORDER BY s.id
        """), {"product_id": product_id, "epic_id": epic_id}).mappings()
        membership_rows = db.execute(text("""
            SELECT m.story_id, m.sprint_id, m.revision FROM sprint_stories m
            JOIN stories s ON s.id=m.story_id
            WHERE s.product_id=:product_id AND s.epic_id=:epic_id AND m.removed_at_utc IS NULL
            ORDER BY m.story_id, m.sprint_id
        """), {"product_id": product_id, "epic_id": epic_id}).mappings()
        basis = hashlib.sha256(json.dumps({
            "stories": [dict(row) for row in basis_rows], "memberships": [dict(row) for row in membership_rows],
        }, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
        scope = ("handoff-epic-stories", actor_id, session_id, workspace_id,
                 product_id, epic_id, str(epic), project_id, sprint_id, str(destination.revision), basis)
        after = self._decode_cursor(continuation, scope, 1)[0] if continuation else None
        sql = """
            SELECT s.* FROM stories s WHERE s.product_id = :product_id AND s.epic_id = :epic_id
              AND (:after IS NULL OR s.id > :after) ORDER BY s.id
        """
        if page_size is not None:
            sql += " LIMIT :limit"
        rows = db.execute(text(sql), {"product_id": product_id, "epic_id": epic_id,
                                    "after": after, "limit": None if page_size is None else page_size + 1}).mappings().all()
        page = rows if page_size is None else rows[:page_size]
        stories = []
        for row in page:
            story = _story(row)
            proposal = self.readProposal(db, story_id=story.id)
            memberships = db.execute(text("""
                SELECT sprint_id AS membership_sprint_id, story_id AS membership_story_id,
                       admitted_at_utc AS membership_admitted_at_utc,
                       removed_at_utc AS membership_removed_at_utc, revision AS membership_revision
                FROM sprint_stories WHERE story_id = :story_id AND removed_at_utc IS NULL
                ORDER BY sprint_id
            """), {"story_id": story.id}).mappings()
            stories.append(HandoffAffectedStory(story, proposal, tuple(_story_membership(m) for m in memberships)))
        cursor = self._encode_cursor(scope, (stories[-1].story.id,)) if page_size is not None and len(rows) > page_size else None
        return HandoffAffectedStoryPage(epic, destination, tuple(stories), cursor)

    def endStoryAndTaskMemberships(
        self,
        db: Session,
        *,
        sprint_id: str,
        story_id: str,
        expected_revisions: tuple[ExpectedResourceRevisionServerValue, ...],
        actor_id: str,
        recorded_at_utc: datetime,
        proposal_effect: AdmissionProposalEffect,
    ) -> StoryMembershipChangeResult:
        _, stories = _story_rows(db, sprint_id, (story_id,))
        if len(stories) != 1:
            raise RuntimeError("Active Story membership is missing")
        _, tasks = _task_rows(db, sprint_id, story_ids=(story_id,))
        return self.saveMembership(db, change=StoryMembershipChange(
            action="remove", story_membership=stories[0], task_memberships=tasks,
            expected_revisions=expected_revisions, proposal_effect=proposal_effect,
            actor_id=actor_id, recorded_at_utc=recorded_at_utc))

    def saveMembership(
        self, db: Session, *, change: StoryMembershipChange
    ) -> StoryMembershipChangeResult:
        if not change.actor_id or change.recorded_at_utc.utcoffset() != timedelta(0):
            raise ValueError("Membership change requires an actor and UTC timestamp")
        if change.action not in ("admit", "remove"):
            raise ValueError("Invalid membership action")
        story = change.story_membership
        tasks = change.task_memberships
        task_ids = [m.task_id for m in tasks]
        if len(set(task_ids)) != len(task_ids) or any(
            m.sprint_id != story.sprint_id or m.story_id != story.story_id for m in tasks
        ):
            raise ValueError("Membership Task identities do not match Story and Sprint")
        revisions = {(r.resource_type, r.resource_id): r.revision for r in change.expected_revisions}
        if len(revisions) != len(change.expected_revisions):
            raise ValueError("Duplicate revision resource")
        effect = change.proposal_effect
        if effect.expected_proposal_id is not None and revisions.get(("story_proposal", effect.expected_proposal_id)) != effect.expected_revision:
            raise RuntimeError("Proposal expected revision is missing or stale")

        def check_revision(kind: str, work_id: str, actual: int | None) -> None:
            key = (kind, membership_revision_resource_id(story.sprint_id, work_id))
            if actual is None:
                if key in revisions:
                    raise RuntimeError("Membership unexpectedly absent")
            elif revisions.get(key) != actual:
                raise RuntimeError("Membership expected revision is missing or stale")

        with db.begin_nested():
            if change.action == "admit":
                previous_story = db.execute(text("SELECT revision FROM sprint_stories WHERE sprint_id = :sprint AND story_id = :story"),
                                            {"sprint": story.sprint_id, "story": story.story_id}).scalar_one_or_none()
                check_revision(SPRINT_STORY_MEMBERSHIP_RESOURCE_TYPE, story.story_id, previous_story)
                for membership in tasks:
                    previous_task = db.execute(text("SELECT revision FROM sprint_tasks WHERE sprint_id = :sprint AND task_id = :task"),
                                               {"sprint": story.sprint_id, "task": membership.task_id}).scalar_one_or_none()
                    check_revision(SPRINT_TASK_MEMBERSHIP_RESOURCE_TYPE, membership.task_id, previous_task)
                return self.saveAdmission(db, story_membership=story, task_memberships=tasks, proposal_effect=effect)

            if story.removed_at_utc is not None or any(m.removed_at_utc is not None for m in tasks):
                raise ValueError("Removal requires active membership snapshots")
            _, current_stories = _story_rows(db, story.sprint_id, (story.story_id,))
            current_tasks, current_memberships = _task_rows(db, story.sprint_id, story_ids=(story.story_id,))
            if current_stories != (story,) or {m.task_id: m for m in current_memberships} != {m.task_id: m for m in tasks}:
                raise RuntimeError("Story or complete child membership set is stale")
            check_revision(SPRINT_STORY_MEMBERSHIP_RESOURCE_TYPE, story.story_id, story.revision)
            for membership in tasks:
                check_revision(SPRINT_TASK_MEMBERSHIP_RESOURCE_TYPE, membership.task_id, membership.revision)
                if change.recorded_at_utc < membership.admitted_at_utc:
                    raise ValueError("Removal precedes Task admission")
            if change.recorded_at_utc < story.admitted_at_utc:
                raise ValueError("Removal precedes Story admission")

            # Canonical Task writes remain delegated to the Product data owner.
            from backend.persistence.product_hierarchy_and_ownership_data_access_manager import ProductHierarchyAndOwnershipDataAccessManager
            product = ProductHierarchyAndOwnershipDataAccessManager()
            cleared: list[ClearedTaskAssignmentServerValue] = []
            for task in current_tasks:
                if task.owner_id is not None:
                    if revisions.get(("task", task.id)) != task.revision:
                        raise RuntimeError("Assigned Task revision is missing or stale")
                    updated = product.saveTask(db, task=replace(task, owner_id=None,
                        reassignment_pending=False, reassignment_original_owner_id=None), expected_revision=task.revision)
                    cleared.append(ClearedTaskAssignmentServerValue(task.id, task.owner_id, updated.revision))
            ended_tasks = []
            for membership in tasks:
                updated_membership_revision = db.execute(text("""
                    UPDATE sprint_tasks SET removed_at_utc = :removed, revision = revision + 1
                    WHERE sprint_id = :sprint AND task_id = :task AND story_id = :story
                      AND removed_at_utc IS NULL AND revision = :revision RETURNING revision
                """), {"removed": change.recorded_at_utc.isoformat(), "sprint": story.sprint_id,
                       "task": membership.task_id, "story": story.story_id, "revision": membership.revision}).scalar_one_or_none()
                if updated_membership_revision is None:
                    raise RuntimeError("Task membership changed during removal")
                ended_tasks.append(replace(membership, removed_at_utc=change.recorded_at_utc, revision=updated_membership_revision))
            updated_story = db.execute(text("""
                UPDATE sprint_stories SET removed_at_utc = :removed, revision = revision + 1
                WHERE sprint_id = :sprint AND story_id = :story
                  AND removed_at_utc IS NULL AND revision = :revision RETURNING revision
            """), {"removed": change.recorded_at_utc.isoformat(), "sprint": story.sprint_id,
                   "story": story.story_id, "revision": story.revision}).scalar_one_or_none()
            if updated_story is None:
                raise RuntimeError("Story membership changed during removal")
            proposal, proposal_result = self._apply_proposal_effect(db, story.story_id, effect)
            return StoryMembershipChangeResult(
                replace(story, removed_at_utc=change.recorded_at_utc, revision=updated_story),
                tuple(ended_tasks), proposal if proposal_result is not None else None,
                proposal_result, tuple(cleared), proposal)

    def readReportingMemberships(
        self, db: Session, *, selection: ReportSelection,
        cutoff_scope: ReportingEvidenceReadScope | None = None,
        authorized_current_task_keys: Sequence[tuple[str, str]] | None = None,
    ) -> ReportMembershipRead:
        """Read selection-scoped candidates; disclosure remains the caller's duty.

        Historical membership intervals must be reconstructed from authorized
        evidence, not from the latest (possibly restored) membership row.
        """
        if not selection["actorId"] or not selection["workspaceId"]:
            raise ValueError("Report actor and workspace are required")
        if selection["fieldFilters"]:
            raise ValueError("Report field-filter semantics are unavailable")
        date_range = selection["dateRange"]
        start = date.fromisoformat(date_range["startUtcDate"]) if date_range else None
        end = date.fromisoformat(date_range["endUtcDate"]) if date_range else None
        if start is not None and end is not None and start > end:
            raise ValueError("Report start date is after its end date")
        selected_ids = set(selection["sprintIds"])
        if selection["comparisonSprintIds"] is not None:
            selected_ids.update(selection["comparisonSprintIds"])
        if any(not item for item in selected_ids):
            raise ValueError("Invalid selected Sprint")
        today = datetime.now(timezone.utc).date()
        cutoff = selection["cutoff"]
        cutoff_time: datetime | None = None
        cutoff_resolved = True
        if cutoff is not None and cutoff["kind"] == "utcTime":
            cutoff_time = datetime.fromisoformat(cutoff["utcTime"].replace("Z", "+00:00"))
            if cutoff_time.utcoffset() != timedelta(0):
                raise ValueError("Report cutoff must be UTC")
        elif cutoff is not None and cutoff["kind"] == "recordedEvent":
            if cutoff_scope is None:
                # Discovery must precede authorization of evidence. Do not
                # mistake this broad candidate read for a resolved snapshot.
                cutoff_resolved = False
            else:
                if cutoff_scope.selection != selection:
                    raise ValueError("Report cutoff scope does not match selection")
                allowed_ids: set[str] = set()
                for allowed in cutoff_scope.authorized_sprints:
                    if allowed.sprint_id in allowed_ids:
                        raise ValueError("Duplicate authorized Sprint evidence")
                    allowed_ids.add(allowed.sprint_id)
                    candidate = _scoped_sprint(db, selection["workspaceId"], allowed.project_id, allowed.sprint_id)
                    if ((selected_ids and candidate.id not in selected_ids)
                        or (selection["projectId"] is not None and candidate.project_id != selection["projectId"])
                        or (selection["teamId"] is not None and candidate.team_id != selection["teamId"])
                        or candidate.team_id != allowed.team_id or candidate.start_date > today
                        or (start is not None and candidate.end_date < start)
                        or (end is not None and candidate.start_date > end)):
                        raise ValueError("Authorized event is outside the report selection")
                from backend.persistence.delivery_evidence_and_reporting_data_access_manager import DeliveryEvidenceAndReportingDataAccessManager
                cutoff_time = DeliveryEvidenceAndReportingDataAccessManager().resolveRecordedEventCutoff(
                    db, selection=selection, authorized_sprints=cutoff_scope.authorized_sprints)
                if cutoff_scope.cutoff_utc != cutoff_time:
                    raise ValueError("Report cutoff does not match authorized evidence")
        elif cutoff is not None:
            raise ValueError("Invalid report cutoff")
        latest_start = min(today, cutoff_time.date()) if cutoff_time else today
        sql = """
            SELECT s.*, st.team_id FROM sprints s JOIN sprint_teams st ON st.sprint_id = s.id
            WHERE s.workspace_id = :workspace_id
              AND (:project_id IS NULL OR s.project_id = :project_id)
              AND (:team_id IS NULL OR st.team_id = :team_id)
              AND s.start_date <= :latest_start
              AND (:start IS NULL OR s.end_date >= :start)
              AND (:end IS NULL OR s.start_date <= :end)
        """
        if selected_ids:
            sql += " AND s.id IN :selected_ids"
        sql += " ORDER BY s.project_id, s.start_date, s.end_date, s.id"
        statement = text(sql)
        if selected_ids:
            statement = statement.bindparams(bindparam("selected_ids", expanding=True))
        sprint_rows = db.execute(statement, {"workspace_id": selection["workspaceId"],
            "project_id": selection["projectId"], "team_id": selection["teamId"],
            "latest_start": latest_start.isoformat(), "start": start.isoformat() if start else None,
            "end": end.isoformat() if end else None, "selected_ids": sorted(selected_ids)}).mappings().all()
        sprints = tuple(_sprint(row) for row in sprint_rows)
        sprint_ids = [sprint.id for sprint in sprints]
        story_memberships: tuple[SprintStoryMembershipServerRecord, ...] = ()
        task_memberships: tuple[SprintTaskMembershipServerRecord, ...] = ()
        stories: tuple[StoryPlanningIntentServerRecord, ...] = ()
        tasks: tuple[TaskDeliveryExecutionServerRecord, ...] = ()
        if sprint_ids:
            params = {"ids": sprint_ids}
            story_rows = db.execute(text("""
                SELECT s.*, ss.sprint_id AS membership_sprint_id, ss.story_id AS membership_story_id,
                       ss.admitted_at_utc AS membership_admitted_at_utc, ss.removed_at_utc AS membership_removed_at_utc,
                       ss.revision AS membership_revision
                FROM sprint_stories ss JOIN stories s ON s.id = ss.story_id
                WHERE ss.sprint_id IN :ids ORDER BY ss.sprint_id, ss.story_id
            """).bindparams(bindparam("ids", expanding=True)), params).mappings().all()
            task_rows = db.execute(text("""
                SELECT t.*, st.sprint_id AS membership_sprint_id, st.task_id AS membership_task_id,
                       st.story_id AS membership_story_id, st.admitted_at_utc AS membership_admitted_at_utc,
                       st.removed_at_utc AS membership_removed_at_utc, st.revision AS membership_revision
                FROM sprint_tasks st JOIN tasks t ON t.id = st.task_id AND t.story_id = st.story_id
                WHERE st.sprint_id IN :ids ORDER BY st.sprint_id, st.task_id
            """).bindparams(bindparam("ids", expanding=True)), params).mappings().all()
            story_memberships = tuple(_story_membership(row) for row in story_rows)
            task_memberships = tuple(_task_membership(row) for row in task_rows)
            stories = tuple({row["id"]: _story(row) for row in story_rows}.values())
            tasks = tuple({row["id"]: _task(row) for row in task_rows}.values())
        active_stories = {(m.sprint_id, m.story_id) for m in story_memberships if m.removed_at_utc is None}
        current_keys = tuple((m.sprint_id, m.task_id) for m in task_memberships
                             if m.removed_at_utc is None and (m.sprint_id, m.story_id) in active_stories)
        current_ids = {task_id for _, task_id in current_keys}
        current_tasks = tuple(task for task in tasks if task.id in current_ids)
        sprints_complete = not selected_ids or selected_ids == set(sprint_ids)
        complete = (selection["projectId"] is not None and bool(sprints) and cutoff is None
                    and sprints_complete
                    and authorized_current_task_keys is not None
                    and len(set(authorized_current_task_keys)) == len(authorized_current_task_keys)
                    and set(authorized_current_task_keys) == set(current_keys))
        return ReportMembershipRead(sprints, story_memberships, task_memberships, stories, tasks,
                                    current_tasks, current_keys, complete, cutoff_resolved, sprints_complete)

    def readReportMembership(
        self, db: Session, *, selection: ReportSelection,
        cutoff_scope: ReportingEvidenceReadScope | None = None,
        authorized_current_task_keys: Sequence[tuple[str, str]] | None = None,
    ) -> ReportMembershipRead:
        return self.readReportingMemberships(db, selection=selection, cutoff_scope=cutoff_scope,
                                             authorized_current_task_keys=authorized_current_task_keys)


# 
