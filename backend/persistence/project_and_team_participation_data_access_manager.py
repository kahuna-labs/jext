from __future__ import annotations

from dataclasses import dataclass
from itertools import groupby
import json
from typing import TYPE_CHECKING, Literal

from sqlalchemy import text
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

from backend.domain.participation import (
    DeliveryTeamParticipationServerRecord,
    ProjectDeliveryAssociationServerRecord,
)
from backend.domain.categories import TaskWorkflowServerCategory

if TYPE_CHECKING:
    from backend.api.account_administration_controller import (
        ParticipationChange,
        ParticipationChangeResult,
    )

__all__ = ["ProjectAndTeamParticipationDataAccessManager", "ParticipationFacts", "WorkflowRulesSnapshot"]


@dataclass(frozen=True)
class _UnassociatedProject:
    id: str
    workspace_id: str
    product_id: str
    project_key: str
    name: str
    revision: int


@dataclass(frozen=True)
class ParticipationFacts:
    projects: tuple[ProjectDeliveryAssociationServerRecord, ...]
    teams: tuple[DeliveryTeamParticipationServerRecord, ...]
    unassociated_projects: tuple[_UnassociatedProject, ...]


@dataclass(frozen=True)
class WorkflowRulesSnapshot:
    project_id: str
    revision: int
    statuses: tuple[TaskWorkflowServerCategory, ...]
    transitions: tuple[tuple[TaskWorkflowServerCategory, TaskWorkflowServerCategory], ...]


def _associated_project(
    row: RowMapping, team_id: str
) -> ProjectDeliveryAssociationServerRecord:
    return ProjectDeliveryAssociationServerRecord(
        id=row["id"],
        workspace_id=row["workspace_id"],
        product_id=row["product_id"],
        team_id=team_id,
        project_key=row["project_key"],
        name=row["name"],
        revision=row["revision"],
    )


def _unassociated_project(row: RowMapping) -> _UnassociatedProject:
    return _UnassociatedProject(
        id=row["id"],
        workspace_id=row["workspace_id"],
        product_id=row["product_id"],
        project_key=row["project_key"],
        name=row["name"],
        revision=row["revision"],
    )


class ProjectAndTeamParticipationDataAccessManager:
    """Persistence operations using a session owned by the caller."""

    def readWorkflowRules(
        self, db: Session, *, workspace_id: str, project_id: str
    ) -> WorkflowRulesSnapshot | None:
        row = db.execute(text("""
            SELECT r.statuses, r.transitions, r.revision
            FROM project_workflow_rules AS r
            JOIN projects AS p ON p.id = r.project_id
            WHERE p.workspace_id = :workspace_id AND p.id = :project_id
        """), {"workspace_id": workspace_id, "project_id": project_id}).mappings().one_or_none()
        if row is None:
            return None
        try:
            raw_statuses = json.loads(row["statuses"])
            raw_transitions = json.loads(row["transitions"])
            revision = row["revision"]
            if not isinstance(raw_statuses, list) or not isinstance(raw_transitions, list):
                raise ValueError("Invalid workflow rules")
            if type(revision) is not int or revision < 0:
                raise ValueError("Invalid workflow revision")
            statuses = tuple(TaskWorkflowServerCategory(value) for value in raw_statuses)
            transitions = []
            for edge in raw_transitions:
                if not isinstance(edge, dict) or set(edge) != {"from", "to"}:
                    raise ValueError("Invalid workflow transition")
                source = TaskWorkflowServerCategory(edge["from"])
                destination = TaskWorkflowServerCategory(edge["to"])
                if source not in statuses or destination not in statuses:
                    raise ValueError("Workflow transition references an unknown status")
                transitions.append((source, destination))
        except (TypeError, ValueError, KeyError) as exc:
            raise ValueError("Invalid stored workflow rules") from exc
        return WorkflowRulesSnapshot(project_id, revision, statuses, tuple(transitions))

    def reads(
        self,
        db: Session,
        *,
        workspace_id: str,
        project_id: str | None = None,
        team_id: str | None = None,
    ) -> ParticipationFacts:
        # 
        parameters = {
            "workspace_id": workspace_id,
            "project_id": project_id,
            "team_id": team_id,
        }
        project_rows = db.execute(
            text(
                """
                SELECT p.id, p.workspace_id, p.product_id, p.project_key,
                       p.name, p.revision, a.team_id
                FROM projects AS p
                LEFT JOIN project_team_associations AS a
                  ON a.project_id = p.id AND a.workspace_id = p.workspace_id
                WHERE p.workspace_id = :workspace_id
                  AND (:project_id IS NULL OR p.id = :project_id)
                  AND (:team_id IS NULL OR a.team_id = :team_id)
                ORDER BY p.id
                """
            ),
            parameters,
        ).mappings()

        projects: list[ProjectDeliveryAssociationServerRecord] = []
        unassociated_projects: list[_UnassociatedProject] = []
        for row in project_rows:
            associated_team_id: str | None = row["team_id"]
            if associated_team_id is None:
                unassociated_projects.append(_unassociated_project(row))
            else:
                projects.append(_associated_project(row, associated_team_id))

        team_rows = db.execute(
            text(
                """
                SELECT t.id, t.workspace_id, t.name, t.revision, m.account_id
                FROM teams AS t
                LEFT JOIN team_memberships AS m
                  ON m.workspace_id = t.workspace_id AND m.team_id = t.id
                WHERE t.workspace_id = :workspace_id
                  AND (:team_id IS NULL OR t.id = :team_id)
                  AND (
                    :project_id IS NULL OR EXISTS (
                        SELECT 1
                        FROM projects AS p
                        JOIN project_team_associations AS a
                          ON a.project_id = p.id
                         AND a.workspace_id = p.workspace_id
                        WHERE p.workspace_id = t.workspace_id
                          AND p.id = :project_id
                          AND a.team_id = t.id
                    )
                  )
                ORDER BY t.id, m.account_id
                """
            ),
            parameters,
        ).mappings()

        teams: list[DeliveryTeamParticipationServerRecord] = []
        for _, group in groupby(team_rows, key=lambda row: row["id"]):
            rows = list(group)
            first = rows[0]
            members: list[str] = []
            for row in rows:
                account_id: str | None = row["account_id"]
                if account_id is not None:
                    members.append(account_id)
            teams.append(
                DeliveryTeamParticipationServerRecord(
                    id=first["id"],
                    workspace_id=first["workspace_id"],
                    name=first["name"],
                    member_account_ids=tuple(members),
                    revision=first["revision"],
                )
            )

        return ParticipationFacts(
            projects=tuple(projects),
            teams=tuple(teams),
            unassociated_projects=tuple(unassociated_projects),
        )

    def applyAdministrationChange(
        self, db: Session, *, change: ParticipationChange
    ) -> ParticipationChangeResult:
        # Import here to keep the request owner and repository free of an
        # import cycle; the caller owns this transaction and authorization.
        from backend.api.account_administration_controller import (
            ParticipationMembershipChange,
            ParticipationProjectChange,
            ParticipationProjectResult,
            ParticipationTeamChange,
            ParticipationTeamResult,
        )

        if isinstance(change, ParticipationProjectChange):
            project = change.project
            if change.operation == "project_team_replace":
                team_revision = db.execute(text(
                    "SELECT revision FROM teams WHERE workspace_id=:workspace_id AND id=:team_id"
                ), {"workspace_id": project.workspace_id, "team_id": project.team_id}).scalar_one_or_none()
                if change.replacement_team_revision is None or team_revision != change.replacement_team_revision:
                    raise LookupError("Replacement Team revision conflict")
            elif change.replacement_team_revision is not None:
                raise ValueError("Unexpected replacement Team revision")
            params = {
                "id": project.id, "workspace_id": project.workspace_id,
                "product_id": project.product_id, "team_id": project.team_id,
                "project_key": project.project_key, "name": project.name,
                "revision": change.expected_revision,
            }
            previous_team_id = None
            current: ProjectDeliveryAssociationServerRecord | None = None
            if change.operation == "project_create":
                if change.expected_revision is not None or project.revision != 0:
                    raise ValueError("Invalid Project creation revision")
                db.execute(text(
                    "INSERT INTO projects (id, workspace_id, product_id, project_key, name, revision) "
                    "VALUES (:id, :workspace_id, :product_id, :project_key, :name, 0)"
                ), params)
                db.execute(text(
                    "INSERT INTO project_team_associations (project_id, workspace_id, team_id) "
                    "VALUES (:id, :workspace_id, :team_id)"
                ), params)
            else:
                facts = self.reads(db, workspace_id=project.workspace_id, project_id=project.id)
                if len(facts.projects) != 1 or facts.unassociated_projects:
                    raise LookupError("Project not found or invalid association")
                current = facts.projects[0]
                if change.expected_revision != current.revision or project.revision != current.revision:
                    raise LookupError("Project revision conflict")
                if change.operation == "project_edit":
                    if project.team_id != current.team_id:
                        raise ValueError("Project edit cannot replace its Team")
                elif change.operation == "project_team_replace":
                    if (project.product_id, project.project_key, project.name) != (
                        current.product_id, current.project_key, current.name
                    ):
                        raise ValueError("Team replacement cannot edit Project fields")
                    previous_team_id = current.team_id
                else:
                    raise ValueError("Invalid Project operation")
                updated = db.execute(text(
                    "UPDATE projects SET product_id=:product_id, project_key=:project_key, "
                    "name=:name, revision=revision+1 WHERE id=:id "
                    "AND workspace_id=:workspace_id AND revision=:revision RETURNING id"
                ), params).scalar_one_or_none()
                if updated is None:
                    raise LookupError("Project revision conflict")
                if change.operation == "project_team_replace":
                    replaced = db.execute(text(
                        "UPDATE project_team_associations SET team_id=:team_id "
                        "WHERE project_id=:id AND workspace_id=:workspace_id RETURNING project_id"
                    ), params).scalar_one_or_none()
                    if replaced is None:
                        raise LookupError("Project Team association not found")
            result = self.reads(db, workspace_id=project.workspace_id, project_id=project.id)
            if len(result.projects) != 1 or result.unassociated_projects:
                raise ValueError("Invalid committed Project association")
            saved_project = result.projects[0]
            project_fields = {
                "name": saved_project.name,
                "projectKey": saved_project.project_key,
                "productId": saved_project.product_id,
                "teamId": saved_project.team_id,
            }
            old_project_fields = None if current is None else {
                "name": current.name,
                "projectKey": current.project_key,
                "productId": current.product_id,
                "teamId": current.team_id,
            }
            project_changes: dict[str, str | bool] = {
                key: value for key, value in project_fields.items()
                if old_project_fields is None or old_project_fields[key] != value
            }
            return ParticipationProjectResult(
                operation=change.operation, project=saved_project,
                previous_team_id=previous_team_id, changed_fields=project_changes,
                previous_product_id=(current.product_id if current is not None
                                     and current.product_id != saved_project.product_id else None),
            )

        if isinstance(change, ParticipationTeamChange):
            team = change.team
            params = {
                "id": team.id, "workspace_id": team.workspace_id, "name": team.name,
                "revision": change.expected_revision,
            }
            current_team: DeliveryTeamParticipationServerRecord | None = None
            if change.operation == "team_create":
                if change.expected_revision is not None or team.revision != 0 or team.member_account_ids:
                    raise ValueError("Invalid Team creation")
                db.execute(text(
                    "INSERT INTO teams (id, workspace_id, name, revision) "
                    "VALUES (:id, :workspace_id, :name, 0)"
                ), params)
            elif change.operation == "team_edit":
                facts = self.reads(db, workspace_id=team.workspace_id, team_id=team.id)
                if len(facts.teams) != 1:
                    raise LookupError("Team not found")
                current_team = facts.teams[0]
                if (team.revision != change.expected_revision
                    or current_team.revision != change.expected_revision
                    or team.member_account_ids != current_team.member_account_ids):
                    raise LookupError("Team revision or membership conflict")
                updated = db.execute(text(
                    "UPDATE teams SET name=:name, revision=revision+1 "
                    "WHERE id=:id AND workspace_id=:workspace_id AND revision=:revision RETURNING id"
                ), params).scalar_one_or_none()
                if updated is None:
                    raise LookupError("Team revision conflict")
            else:
                raise ValueError("Invalid Team operation")
            result = self.reads(db, workspace_id=team.workspace_id, team_id=team.id)
            if len(result.teams) != 1:
                raise ValueError("Invalid committed Team")
            saved_team = result.teams[0]
            team_changes: dict[str, str | bool] = (
                {"name": saved_team.name}
                if current_team is None or current_team.name != saved_team.name else {}
            )
            return ParticipationTeamResult(
                operation=change.operation, team=saved_team, account_id=None,
                changed_fields=team_changes,
            )

        if isinstance(change, ParticipationMembershipChange):
            params = {
                "team_id": change.team_id, "workspace_id": change.workspace_id,
                "account_id": change.account_id, "revision": change.expected_revision,
            }
            facts = self.reads(db, workspace_id=change.workspace_id, team_id=change.team_id)
            if len(facts.teams) != 1:
                raise LookupError("Team not found")
            team = facts.teams[0]
            if team.revision != change.expected_revision:
                raise LookupError("Team revision conflict")
            present = change.account_id in team.member_account_ids
            if (change.operation == "team_member_add" and present) or (
                change.operation == "team_member_remove" and not present
            ):
                raise LookupError("Team membership conflict")
            if change.operation == "team_member_add":
                eligible = db.execute(text(
                    "SELECT a.revision FROM workspace_memberships AS m JOIN accounts AS a "
                    "ON a.id=m.account_id WHERE m.workspace_id=:workspace_id "
                    "AND m.account_id=:account_id AND m.active=1 AND a.active=1"
                ), params).scalar_one_or_none()
                if change.candidate_revision is None or eligible != change.candidate_revision:
                    raise LookupError("Active workspace member not found or stale")
            elif change.operation != "team_member_remove" or change.candidate_revision is not None:
                raise ValueError("Invalid membership operation")
            updated = db.execute(text(
                "UPDATE teams SET revision=revision+1 WHERE id=:team_id "
                "AND workspace_id=:workspace_id AND revision=:revision RETURNING id"
            ), params).scalar_one_or_none()
            if updated is None:
                raise LookupError("Team revision conflict")
            if change.operation == "team_member_add":
                db.execute(text(
                    "INSERT INTO team_memberships (workspace_id, team_id, account_id) "
                    "VALUES (:workspace_id, :team_id, :account_id)"
                ), params)
            else:
                deleted = db.execute(text(
                    "DELETE FROM team_memberships WHERE workspace_id=:workspace_id "
                    "AND team_id=:team_id AND account_id=:account_id RETURNING account_id"
                ), params).scalar_one_or_none()
                if deleted is None:
                    raise LookupError("Team membership not found")
            result = self.reads(db, workspace_id=change.workspace_id, team_id=change.team_id)
            if len(result.teams) != 1:
                raise ValueError("Invalid committed Team")
            saved_team = result.teams[0]
            member_added = change.account_id in saved_team.member_account_ids
            if member_added != (change.operation == "team_member_add"):
                raise ValueError("Invalid committed Team membership")
            return ParticipationTeamResult(
                operation=change.operation, team=saved_team, account_id=change.account_id,
                changed_fields={"memberAdded": member_added},
            )

        raise ValueError("Invalid participation change")

    def readHandoffProjects(
        self,
        db: Session,
        *,
        workspace_id: str,
        product_id: str,
        source_type: Literal["epic", "story", "task"],
        source_id: str,
    ) -> tuple[ProjectDeliveryAssociationServerRecord, ...]:
        #  The controller applies disclosure and eligibility.
        if source_type == "epic":
            source_query = """
                SELECT e.id
                FROM epics AS e
                JOIN products AS p ON p.id = e.product_id
                WHERE p.workspace_id = :workspace_id
                  AND p.id = :product_id AND e.id = :source_id
            """
        elif source_type == "story":
            source_query = """
                SELECT s.id
                FROM stories AS s
                JOIN products AS p ON p.id = s.product_id
                WHERE p.workspace_id = :workspace_id
                  AND p.id = :product_id AND s.id = :source_id
            """
        elif source_type == "task":
            source_query = """
                SELECT t.id
                FROM tasks AS t
                JOIN stories AS s ON s.id = t.story_id
                JOIN products AS p ON p.id = s.product_id
                WHERE p.workspace_id = :workspace_id
                  AND p.id = :product_id AND t.id = :source_id
            """
        else:
            raise ValueError("Unsupported handoff source type")

        parameters = {
            "workspace_id": workspace_id,
            "product_id": product_id,
            "source_id": source_id,
        }
        source = db.execute(text(source_query), parameters).scalar_one_or_none()
        if source is None:
            raise LookupError("Handoff source not found in the requested Product")

        rows = db.execute(
            text(
                """
                SELECT p.id, p.workspace_id, p.product_id, p.project_key,
                       p.name, p.revision, a.team_id
                FROM projects AS p
                LEFT JOIN project_team_associations AS a
                  ON a.project_id = p.id AND a.workspace_id = p.workspace_id
                WHERE p.workspace_id = :workspace_id
                  AND p.product_id = :product_id
                ORDER BY p.id
                """
            ),
            parameters,
        ).mappings()

        projects: list[ProjectDeliveryAssociationServerRecord] = []
        for row in rows:
            associated_team_id: str | None = row["team_id"]
            if associated_team_id is None:
                continue
            projects.append(_associated_project(row, associated_team_id))
        return tuple(projects)


# 
