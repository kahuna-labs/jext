from __future__ import annotations

from datetime import date, timedelta
from typing import Literal, cast

from sqlalchemy import text
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

from backend.domain.capacity import (
    AllocationChange,
    AllocationChangeResult,
    AllocationChoiceReadScope,
    AllocationChoices,
    AllocationMemberChoice,
    AllocationProjectChoice,
    AllocationReadScope,
    AllocationWorkChoice,
    AvailabilityChange,
    AvailabilityChangeResult,
    AvailabilityReadScope,
    CapacityInputReadScope,
    CapacityInputs,
    EffectiveTeamProjectSharesServerAggregate,
    EffectiveTeamProjectShareServerValue,
    MemberAvailabilityOverrideServerRecord,
    PersonWorkAllocationServerRecord,
    TeamProjectSharesReplacement,
    TeamShareReadScope,
)
from backend.domain.participation import ProjectDeliveryAssociationServerRecord

__all__ = ["CapacityAndAllocationStateDataAccessManager"]


def _share_from_row(row: RowMapping) -> EffectiveTeamProjectShareServerValue:
    valid_to = row["valid_to"]
    return EffectiveTeamProjectShareServerValue(
        project_id=row["project_id"],
        percentage=row["percentage"],
        valid_from=date.fromisoformat(row["valid_from"]),
        valid_to=date.fromisoformat(valid_to) if valid_to is not None else None,
        revision=row["revision"],
    )


def _allocation_from_row(row: RowMapping) -> PersonWorkAllocationServerRecord:
    work = [(kind, row[f"{kind}_id"]) for kind in ("epic", "story", "task")]
    selected = [(kind, work_id) for kind, work_id in work if work_id is not None]
    if len(selected) > 1:
        raise RuntimeError("Allocation has inconsistent work references")
    work_type, work_id = selected[0] if selected else (None, None)
    return PersonWorkAllocationServerRecord(
        id=row["id"],
        workspace_id=row["workspace_id"],
        account_id=row["account_id"],
        project_id=row["project_id"],
        start_date=date.fromisoformat(row["start_date"]),
        end_date=date.fromisoformat(row["end_date"]),
        weekly_rate_unit=row["weekly_rate_unit"],
        weekly_rate_value=row["weekly_rate_value"],
        work_type=cast(Literal["epic", "story", "task"] | None, work_type),
        work_id=work_id,
        revision=row["revision"],
    )


def _availability_from_row(row: RowMapping) -> MemberAvailabilityOverrideServerRecord:
    return MemberAvailabilityOverrideServerRecord(
        id=row["id"],
        workspace_id=row["workspace_id"],
        account_id=row["account_id"],
        start_date=date.fromisoformat(row["start_date"]),
        end_date=date.fromisoformat(row["end_date"]),
        availability_percentage=row["availability_percentage"],
        revision=row["revision"],
    )


class CapacityAndAllocationStateDataAccessManager:
    """Persist capacity inputs within the caller's SQLAlchemy session."""

    def readProjectShares(
        self, session: Session, scope: TeamShareReadScope
    ) -> tuple[
        EffectiveTeamProjectSharesServerAggregate,
        tuple[ProjectDeliveryAssociationServerRecord, ...],
    ]:
        team_exists = session.execute(
            text(
                "SELECT 1 FROM teams WHERE id = :team_id AND workspace_id = :workspace_id"
            ),
            {"team_id": scope.team_id, "workspace_id": scope.workspace_id},
        ).scalar_one_or_none()
        if team_exists is None:
            raise ValueError("Team is outside the workspace")
        project_rows = (
            session.execute(
                text(
                    """
                SELECT p.id, p.workspace_id, p.product_id, p.project_key,
                       p.name, p.revision, a.team_id
                FROM project_team_associations AS a
                JOIN projects AS p ON p.id = a.project_id AND p.workspace_id = a.workspace_id
                WHERE a.workspace_id = :workspace_id AND a.team_id = :team_id
                ORDER BY p.id
                """
                ),
                {"team_id": scope.team_id, "workspace_id": scope.workspace_id},
            )
            .mappings()
            .all()
        )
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
            for row in project_rows
        )
        if scope.project_id is not None and not any(
            project.id == scope.project_id for project in projects
        ):
            raise ValueError("Project is not associated with the Team")
        rows = (
            session.execute(
                text(
                    """
                SELECT project_id, percentage, valid_from, valid_to, revision
                FROM team_project_allocation_defaults
                WHERE team_id = :team_id
                  AND (:valid_to IS NULL OR valid_from <= :valid_to)
                  AND (valid_to IS NULL OR valid_to >= :valid_from)
                ORDER BY valid_from, project_id
                """
                ),
                {
                    "team_id": scope.team_id,
                    "valid_from": scope.valid_from.isoformat(),
                    "valid_to": scope.valid_to.isoformat() if scope.valid_to else None,
                },
            )
            .mappings()
            .all()
        )
        # The complete set is needed for validation and revision preconditions;
        # the authorized-content owner filters it before disclosure.
        return EffectiveTeamProjectSharesServerAggregate(
            team_id=scope.team_id, shares=tuple(_share_from_row(row) for row in rows)
        ), projects

    def saveProjectShares(
        self, session: Session, change: TeamProjectSharesReplacement
    ) -> EffectiveTeamProjectSharesServerAggregate:
        rows = (
            session.execute(
                text(
                    """
                SELECT project_id, percentage, valid_from, valid_to, revision
                FROM team_project_allocation_defaults
                WHERE team_id = :team_id
                  AND (:valid_to IS NULL OR valid_from <= :valid_to)
                  AND (valid_to IS NULL OR valid_to >= :valid_from)
                """
                ),
                {
                    "team_id": change.team_id,
                    "valid_from": change.valid_from.isoformat(),
                    "valid_to": change.valid_to.isoformat()
                    if change.valid_to
                    else None,
                },
            )
            .mappings()
            .all()
        )
        existing = [_share_from_row(row) for row in rows]
        actual_revisions = {
            (share.project_id, share.valid_from): share.revision for share in existing
        }
        expected_revisions = {
            (item.project_id, item.valid_from): item.revision
            for item in change.expected_revisions
        }
        if actual_revisions != expected_revisions:
            raise RuntimeError("Team share set is stale")

        # Each replacement leaves a nonempty share set, so a Team-wide high
        # water mark survives removed identities. Reusing a former start date
        # cannot accidentally make an old expected revision current again.
        next_revision: int = session.execute(
            text(
                "SELECT COALESCE(MAX(revision), -1) + 1 "
                "FROM team_project_allocation_defaults WHERE team_id = :team_id"
            ),
            {"team_id": change.team_id},
        ).scalar_one()

        # Remove only intersecting identities, with a revision predicate. The
        # caller's transaction rolls back the entire replacement on any failure.
        for share in existing:
            deleted = session.execute(
                text(
                    """
                    DELETE FROM team_project_allocation_defaults
                    WHERE team_id = :team_id AND project_id = :project_id
                      AND valid_from = :valid_from AND revision = :revision
                    RETURNING project_id
                    """
                ),
                {
                    "team_id": change.team_id,
                    "project_id": share.project_id,
                    "valid_from": share.valid_from.isoformat(),
                    "revision": share.revision,
                },
            ).scalar_one_or_none()
            if deleted is None:
                raise RuntimeError("Team share set is stale")

        replacement: list[EffectiveTeamProjectShareServerValue] = []
        for share in existing:
            if share.valid_from < change.valid_from:
                replacement.append(
                    EffectiveTeamProjectShareServerValue(
                        share.project_id,
                        share.percentage,
                        share.valid_from,
                        change.valid_from - timedelta(days=1),
                        next_revision,
                    )
                )
            if (
                change.valid_to is not None
                and change.valid_to < date.max
                and (share.valid_to is None or share.valid_to > change.valid_to)
            ):
                replacement.append(
                    EffectiveTeamProjectShareServerValue(
                        share.project_id,
                        share.percentage,
                        change.valid_to + timedelta(days=1),
                        share.valid_to,
                        next_revision,
                    )
                )

        for desired in change.shares:
            replacement.append(
                EffectiveTeamProjectShareServerValue(
                    desired.project_id,
                    desired.percentage,
                    change.valid_from,
                    change.valid_to,
                    next_revision,
                )
            )

        persisted: list[EffectiveTeamProjectShareServerValue] = []
        for share in replacement:
            row = (
                session.execute(
                    text(
                        """
                    INSERT INTO team_project_allocation_defaults
                        (team_id, project_id, percentage, valid_from, valid_to, revision)
                    VALUES
                        (:team_id, :project_id, :percentage, :valid_from, :valid_to, :revision)
                    RETURNING project_id, percentage, valid_from, valid_to, revision
                    """
                    ),
                    {
                        "team_id": change.team_id,
                        "project_id": share.project_id,
                        "percentage": share.percentage,
                        "valid_from": share.valid_from.isoformat(),
                        "valid_to": (
                            share.valid_to.isoformat()
                            if share.valid_to is not None
                            else None
                        ),
                        "revision": share.revision,
                    },
                )
                .mappings()
                .one()
            )
            persisted.append(_share_from_row(row))

        return EffectiveTeamProjectSharesServerAggregate(
            team_id=change.team_id,
            shares=tuple(
                sorted(persisted, key=lambda item: (item.valid_from, item.project_id))
            ),
        )

    def inputs(self, session: Session, scope: CapacityInputReadScope) -> CapacityInputs:
        selected_shares, _ = self.readProjectShares(
            session,
            TeamShareReadScope(
                workspace_id=scope.workspace_id,
                team_id=scope.team_id,
                valid_from=scope.start_date,
                valid_to=scope.end_date,
                project_id=scope.project_id,
            ),
        )
        parameters = {
            "workspace_id": scope.workspace_id,
            "team_id": scope.team_id,
            "start_date": scope.start_date.isoformat(),
            "end_date": scope.end_date.isoformat(),
        }
        # Include every other Team of the selected Team's people; otherwise a
        # scoped Team read could falsely make a competing claim look unique.
        team_rows = (
            session.execute(
                text(
                    """
                SELECT DISTINCT other.team_id FROM team_memberships AS selected
                JOIN team_memberships AS other
                  ON other.workspace_id = selected.workspace_id
                 AND other.account_id = selected.account_id
                WHERE selected.workspace_id = :workspace_id AND selected.team_id = :team_id
                  AND other.team_id <> :team_id
                ORDER BY other.team_id
                """
                ),
                parameters,
            )
            .scalars()
            .all()
        )
        all_shares = [selected_shares]
        for team_id in team_rows:
            aggregate, _ = self.readProjectShares(
                session,
                TeamShareReadScope(
                    workspace_id=scope.workspace_id,
                    team_id=team_id,
                    valid_from=scope.start_date,
                    valid_to=scope.end_date,
                ),
            )
            all_shares.append(aggregate)
        override_rows = (
            session.execute(
                text(
                    """
                SELECT a.* FROM member_availability_periods AS a
                JOIN team_memberships AS m
                  ON m.workspace_id = a.workspace_id AND m.account_id = a.account_id
                WHERE m.workspace_id = :workspace_id AND m.team_id = :team_id
                  AND a.start_date <= :end_date AND a.end_date >= :start_date
                ORDER BY a.account_id, a.start_date, a.id
                """
                ),
                parameters,
            )
            .mappings()
            .all()
        )
        allocation_rows = (
            session.execute(
                text(
                    """
                SELECT a.* FROM work_allocations AS a
                JOIN team_memberships AS m
                  ON m.workspace_id = a.workspace_id AND m.account_id = a.account_id
                WHERE m.workspace_id = :workspace_id AND m.team_id = :team_id
                  AND a.start_date <= :end_date AND a.end_date >= :start_date
                ORDER BY a.account_id, a.project_id, a.start_date, a.id
                """
                ),
                parameters,
            )
            .mappings()
            .all()
        )
        return CapacityInputs(
            shares=tuple(all_shares),
            overrides=tuple(_availability_from_row(row) for row in override_rows),
            allocations=tuple(_allocation_from_row(row) for row in allocation_rows),
        )

    def readAvailabilityPeriods(
        self, session: Session, scope: AvailabilityReadScope
    ) -> tuple[MemberAvailabilityOverrideServerRecord, ...]:
        rows = (
            session.execute(
                text(
                    """
                SELECT * FROM member_availability_periods
                WHERE workspace_id = :workspace_id AND account_id = :account_id
                  AND start_date <= :end_date AND end_date >= :start_date
                ORDER BY start_date, id
                """
                ),
                {
                    "workspace_id": scope.workspace_id,
                    "account_id": scope.account_id,
                    "start_date": scope.start_date.isoformat(),
                    "end_date": scope.end_date.isoformat(),
                },
            )
            .mappings()
            .all()
        )
        return tuple(_availability_from_row(row) for row in rows)

    def readAvailabilityPeriod(
        self, session: Session, *, workspace_id: str, period_id: str,
    ) -> MemberAvailabilityOverrideServerRecord | None:
        row = session.execute(text("""
            SELECT * FROM member_availability_periods
            WHERE workspace_id=:workspace_id AND id=:period_id
        """), {"workspace_id": workspace_id, "period_id": period_id}).mappings().one_or_none()
        return None if row is None else _availability_from_row(row)

    def readWorkspaceAvailabilityPeriods(
        self, session: Session, *, workspace_id: str,
    ) -> tuple[MemberAvailabilityOverrideServerRecord, ...]:
        rows = session.execute(text("""
            SELECT * FROM member_availability_periods WHERE workspace_id=:workspace_id ORDER BY id
        """), {"workspace_id": workspace_id}).mappings()
        return tuple(_availability_from_row(row) for row in rows)

    def changeAvailability(
        self, session: Session, change: AvailabilityChange
    ) -> AvailabilityChangeResult:
        previous: MemberAvailabilityOverrideServerRecord | None = None
        parameters = {
            "id": change.period_id,
            "workspace_id": change.workspace_id,
            "account_id": change.account_id,
            "expected_revision": change.expected_revision,
        }
        if change.kind != "create":
            row = session.execute(
                text(
                    """
                    SELECT * FROM member_availability_periods
                    WHERE id = :id AND workspace_id = :workspace_id
                      AND account_id = :account_id AND revision = :expected_revision
                    """
                ),
                parameters,
            ).mappings().one_or_none()
            if row is None:
                raise RuntimeError(
                    "Availability period is missing or its revision is stale"
                )
            previous = _availability_from_row(row)

        if change.kind == "delete":
            deleted = session.execute(
                text(
                    """
                    DELETE FROM member_availability_periods
                    WHERE id = :id AND workspace_id = :workspace_id
                      AND account_id = :account_id AND revision = :expected_revision
                    RETURNING *
                    """
                ),
                parameters,
            ).mappings().one_or_none()
            if deleted is None:
                raise RuntimeError(
                    "Availability period is missing or its revision is stale"
                )
            snapshot = _availability_from_row(deleted)
            return AvailabilityChangeResult(snapshot, True, snapshot)

        record = change.record
        if record is None:
            raise ValueError("Availability write requires an intended record")
        values = {
            **parameters,
            "start_date": record.start_date.isoformat(),
            "end_date": record.end_date.isoformat(),
            "availability_percentage": record.availability_percentage,
        }
        if change.kind == "create":
            statement = """
                INSERT INTO member_availability_periods
                    (id, workspace_id, account_id, start_date, end_date,
                     availability_percentage, revision)
                VALUES (:id, :workspace_id, :account_id, :start_date, :end_date,
                        :availability_percentage, 0)
                RETURNING *
            """
        else:
            statement = """
                UPDATE member_availability_periods
                SET start_date = :start_date, end_date = :end_date,
                    availability_percentage = :availability_percentage,
                    revision = revision + 1
                WHERE id = :id AND workspace_id = :workspace_id
                  AND account_id = :account_id AND revision = :expected_revision
                RETURNING *
            """
        saved = session.execute(text(statement), values).mappings().one_or_none()
        if saved is None:
            raise RuntimeError("Availability period is missing or its revision is stale")
        return AvailabilityChangeResult(_availability_from_row(saved), False, previous)

    def readAllocation(
        self, session: Session, scope: AllocationReadScope
    ) -> PersonWorkAllocationServerRecord | None:
        row = (
            session.execute(
                text(
                    """
                SELECT a.* FROM work_allocations AS a
                JOIN project_team_associations AS p
                  ON p.workspace_id = a.workspace_id AND p.project_id = a.project_id
                WHERE a.id = :allocation_id AND a.workspace_id = :workspace_id
                  AND p.team_id = :team_id
                  AND a.start_date <= :end_date AND a.end_date >= :start_date
                """
                ),
                {
                    "allocation_id": scope.allocation_id,
                    "workspace_id": scope.workspace_id,
                    "team_id": scope.team_id,
                    "start_date": scope.start_date.isoformat(),
                    "end_date": scope.end_date.isoformat(),
                },
            )
            .mappings()
            .one_or_none()
        )
        return None if row is None else _allocation_from_row(row)

    def readTeamAllocations(
        self, session: Session, *, workspace_id: str, team_id: str,
    ) -> tuple[PersonWorkAllocationServerRecord, ...]:
        """Read Team-associated allocation candidates for separately authorized inspection."""
        rows = session.execute(text("""
            SELECT a.* FROM work_allocations AS a
            JOIN project_team_associations AS p
              ON p.workspace_id=a.workspace_id AND p.project_id=a.project_id
            WHERE a.workspace_id=:workspace_id AND p.team_id=:team_id ORDER BY a.id
        """), {"workspace_id": workspace_id, "team_id": team_id}).mappings()
        return tuple(_allocation_from_row(row) for row in rows)

    def readAllocationChoices(
        self, session: Session, scope: AllocationChoiceReadScope
    ) -> AllocationChoices:
        team_exists = session.execute(
            text(
                "SELECT 1 FROM teams WHERE workspace_id = :workspace_id AND id = :team_id"
            ),
            {"workspace_id": scope.workspace_id, "team_id": scope.team_id},
        ).scalar_one_or_none()
        if team_exists is None:
            raise ValueError("Team is outside the workspace")

        selected = None
        if scope.allocation_id is not None:
            selected = self.readAllocation(
                session,
                AllocationReadScope(
                    workspace_id=scope.workspace_id,
                    team_id=scope.team_id,
                    allocation_id=scope.allocation_id,
                    start_date=scope.start_date,
                    end_date=scope.end_date,
                ),
            )
            if selected is None:
                raise ValueError("Selected allocation is outside the Team interval")

        parameters = {
            "workspace_id": scope.workspace_id,
            "team_id": scope.team_id,
            "selected_account": selected.account_id if selected else None,
        }
        members = session.execute(
            text(
                """
                SELECT a.id, a.username FROM team_memberships AS m
                JOIN workspace_memberships AS w
                  ON w.workspace_id = m.workspace_id AND w.account_id = m.account_id
                JOIN accounts AS a ON a.id = m.account_id
                WHERE m.workspace_id = :workspace_id AND m.team_id = :team_id
                  AND w.active = 1 AND a.active = 1
                  AND (:selected_account IS NULL OR a.id = :selected_account)
                ORDER BY a.username, a.id
                """
            ),
            parameters,
        ).mappings().all()
        projects = session.execute(
            text(
                """
                SELECT p.id, p.name, p.product_id
                FROM project_team_associations AS a
                JOIN projects AS p ON p.id = a.project_id AND p.workspace_id = a.workspace_id
                WHERE a.workspace_id = :workspace_id AND a.team_id = :team_id
                ORDER BY p.name, p.id
                """
            ),
            parameters,
        ).mappings().all()
        work_rows = session.execute(
            text(
                """
                WITH scoped_projects AS (
                    SELECT p.id, p.product_id
                    FROM project_team_associations AS a
                    JOIN projects AS p ON p.id = a.project_id AND p.workspace_id = a.workspace_id
                    WHERE a.workspace_id = :workspace_id AND a.team_id = :team_id
                )
                SELECT 'epic' AS type, e.id, e.title AS label, e.product_id, p.id AS project_id
                FROM epics AS e JOIN scoped_projects AS p ON p.product_id = e.product_id
                UNION ALL
                SELECT 'story', s.id, s.title, s.product_id, p.id
                FROM stories AS s JOIN scoped_projects AS p ON p.product_id = s.product_id
                UNION ALL
                SELECT 'task', t.id, t.title, s.product_id, p.id
                FROM tasks AS t JOIN stories AS s ON s.id = t.story_id
                JOIN scoped_projects AS p ON p.product_id = s.product_id
                ORDER BY 1, 2, 5
                """
            ),
            parameters,
        ).mappings().all()
        work: dict[tuple[str, str], AllocationWorkChoice] = {}
        for row in work_rows:
            key = (row["type"], row["id"])
            current = work.get(key)
            work[key] = AllocationWorkChoice(
                type=cast(Literal["epic", "story", "task"], row["type"]),
                id=row["id"],
                label=row["label"],
                product_id=row["product_id"],
                project_ids=(current.project_ids if current else ()) + (row["project_id"],),
            )
        return AllocationChoices(
            members=tuple(
                AllocationMemberChoice(row["id"], row["username"]) for row in members
            ),
            projects=tuple(
                AllocationProjectChoice(row["id"], row["name"], row["product_id"])
                for row in projects
            ),
            work=tuple(work.values()),
            selected_allocation=selected,
        )

    def changeAllocation(
        self, session: Session, change: AllocationChange
    ) -> AllocationChangeResult:
        previous: PersonWorkAllocationServerRecord | None = None
        if change.kind != "create":
            row = (
                session.execute(
                    text(
                        """
                    SELECT a.* FROM work_allocations AS a
                    JOIN project_team_associations AS p
                      ON p.workspace_id = a.workspace_id AND p.project_id = a.project_id
                    WHERE a.id = :allocation_id AND a.workspace_id = :workspace_id
                      AND p.team_id = :team_id
                    """
                    ),
                    {
                        "allocation_id": change.allocation_id,
                        "workspace_id": change.workspace_id,
                        "team_id": change.team_id,
                    },
                )
                .mappings()
                .one_or_none()
            )
            if row is None or row["revision"] != change.expected_revision:
                raise RuntimeError("Allocation is missing or its revision is stale")
            previous = _allocation_from_row(row)

        if change.kind == "delete":
            if previous is None:
                raise RuntimeError("Allocation is missing")
            deleted = session.execute(
                text(
                    """
                    DELETE FROM work_allocations
                    WHERE id = :allocation_id AND workspace_id = :workspace_id
                      AND revision = :revision
                    RETURNING id
                    """
                ),
                {
                    "allocation_id": change.allocation_id,
                    "workspace_id": change.workspace_id,
                    "revision": change.expected_revision,
                },
            ).scalar_one_or_none()
            if deleted is None:
                raise RuntimeError("Allocation is missing or its revision is stale")
            # Team defaults live in team_project_allocation_defaults and are not
            # modified by deleting a person-specific work_allocations row.
            return AllocationChangeResult(previous, True, previous)

        record = change.record
        if record is None:
            raise ValueError("Allocation write requires an intended record")
        if previous is not None and previous.account_id != record.account_id:
            raise ValueError("An allocation edit cannot change the member")
        if (record.work_type is None) != (record.work_id is None):
            raise ValueError("Allocation work type and identity must be paired")
        if record.work_type not in (None, "epic", "story", "task"):
            raise ValueError("Invalid allocation work type")

        related = session.execute(
            text(
                """
                SELECT EXISTS(
                    SELECT 1 FROM project_team_associations AS p
                    JOIN team_memberships AS m
                      ON m.workspace_id = p.workspace_id AND m.team_id = p.team_id
                    JOIN workspace_memberships AS w
                      ON w.workspace_id = m.workspace_id AND w.account_id = m.account_id
                    JOIN accounts AS a ON a.id = m.account_id
                    WHERE p.workspace_id = :workspace_id AND p.team_id = :team_id
                      AND p.project_id = :project_id AND m.account_id = :account_id
                      AND w.active = 1 AND a.active = 1
                )
                """
            ),
            {
                "workspace_id": change.workspace_id,
                "team_id": change.team_id,
                "project_id": record.project_id,
                "account_id": record.account_id,
            },
        ).scalar_one()
        if not related:
            raise ValueError("Allocation member or Project is outside the Team")

        if record.work_type is not None:
            work_source = {
                "epic": "SELECT product_id FROM epics WHERE id = :work_id",
                "story": "SELECT product_id FROM stories WHERE id = :work_id",
                "task": (
                    "SELECT s.product_id FROM tasks AS t "
                    "JOIN stories AS s ON s.id = t.story_id WHERE t.id = :work_id"
                ),
            }[record.work_type]
            work_matches = session.execute(
                text(
                    "SELECT EXISTS(SELECT 1 FROM projects AS p "
                    "WHERE p.workspace_id = :workspace_id AND p.id = :project_id "
                    f"AND p.product_id = ({work_source}))"
                ),
                {
                    "workspace_id": change.workspace_id,
                    "project_id": record.project_id,
                    "work_id": record.work_id,
                },
            ).scalar_one()
            if not work_matches:
                raise ValueError("Allocation work is outside the Project's Product")

        values = {
            "id": record.id,
            "workspace_id": record.workspace_id,
            "account_id": record.account_id,
            "project_id": record.project_id,
            "start_date": record.start_date.isoformat(),
            "end_date": record.end_date.isoformat(),
            "weekly_rate_unit": record.weekly_rate_unit,
            "weekly_rate_value": record.weekly_rate_value,
            "epic_id": record.work_id if record.work_type == "epic" else None,
            "story_id": record.work_id if record.work_type == "story" else None,
            "task_id": record.work_id if record.work_type == "task" else None,
            "expected_revision": change.expected_revision,
        }
        if change.kind == "create":
            statement = """
                INSERT INTO work_allocations
                    (id, workspace_id, account_id, project_id, start_date, end_date,
                     weekly_rate_unit, weekly_rate_value, epic_id, story_id, task_id, revision)
                VALUES
                    (:id, :workspace_id, :account_id, :project_id, :start_date, :end_date,
                     :weekly_rate_unit, :weekly_rate_value, :epic_id, :story_id, :task_id, 0)
                RETURNING *
            """
        else:
            statement = """
                UPDATE work_allocations
                SET project_id = :project_id, start_date = :start_date, end_date = :end_date,
                    weekly_rate_unit = :weekly_rate_unit, weekly_rate_value = :weekly_rate_value,
                    epic_id = :epic_id, story_id = :story_id, task_id = :task_id,
                    revision = revision + 1
                WHERE id = :id AND workspace_id = :workspace_id AND revision = :expected_revision
                RETURNING *
            """
        saved = session.execute(text(statement), values).mappings().one_or_none()
        if saved is None:
            raise RuntimeError("Allocation is missing or its revision is stale")
        return AllocationChangeResult(_allocation_from_row(saved), False, previous)

    def saveAvailability(
        self, session: Session, change: AvailabilityChange
    ) -> AvailabilityChangeResult:
        return self.changeAvailability(session, change)

    def saveAllocation(
        self, session: Session, change: AllocationChange
    ) -> AllocationChangeResult:
        return self.changeAllocation(session, change)


#
