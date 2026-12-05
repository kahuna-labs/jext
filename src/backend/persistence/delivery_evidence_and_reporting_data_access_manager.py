from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from typing import Optional, cast
from uuid import uuid4

from sqlalchemy import bindparam, text
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

from backend.contracts.coordination_values import (
    AcceptedDeliveryReportSelectionBrowserValue,
    AuthorizedReportingSprintEvidence,
    ReportSelection,
    ReportingEvidenceReadScope,
)
from backend.domain.categories import (
    SprintLifecycleServerCategory,
    TaskWorkflowServerCategory,
)
from backend.domain.delivery_evidence import (
    FrozenSprintBaselineServerRecord,
    FrozenTaskCommitmentServerValue,
    ReportEvidenceRead,
    ReportingEvidenceSnapshot,
    SprintLifecycleEvidenceServerRecord,
    SprintReportingEvidence,
    SprintScopeChangeEvidenceServerRecord,
    SprintScopeEventKind,
    TaskExecutionEvidenceServerRecord,
    evidence_event_order_key,
)

__all__ = ["DeliveryEvidenceAndReportingDataAccessManager"]


@dataclass(frozen=True)
class ForYouEvidenceCandidates:
    baseline: FrozenSprintBaselineServerRecord | None
    lifecycle_events: tuple[SprintLifecycleEvidenceServerRecord, ...]
    scope_events: tuple[SprintScopeChangeEvidenceServerRecord, ...]
    execution_events: tuple[TaskExecutionEvidenceServerRecord, ...]


def _utc_text(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("Evidence timestamps must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat()


def _utc_datetime(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() is None:
        raise ValueError("Stored evidence timestamp is not timezone-aware")
    return parsed.astimezone(timezone.utc)


def _event_id() -> str:
    return str(uuid4())


def _event_rows(
    db: Session, table: str, sprint_id: str, event_ids: tuple[str, ...]
) -> tuple[RowMapping, ...]:
    # The table name is internal, never supplied by the request.
    if table not in (
        "sprint_lifecycle_events",
        "sprint_scope_events",
        "task_execution_events",
    ):
        raise ValueError("Unknown evidence table")
    if len(set(event_ids)) != len(event_ids) or any(not item for item in event_ids):
        raise ValueError("Invalid authorized event identities")
    if not event_ids:
        return ()
    statement = text(
        f"SELECT * FROM {table} WHERE sprint_id = :sprint_id AND id IN :event_ids"
    ).bindparams(bindparam("event_ids", expanding=True))
    return tuple(
        db.execute(
            statement, {"sprint_id": sprint_id, "event_ids": event_ids}
        ).mappings()
    )


def _optional_workflow(value: str | None) -> TaskWorkflowServerCategory | None:
    return None if value is None else TaskWorkflowServerCategory(value)


def _optional_bool(value: int | None) -> bool | None:
    if value is None:
        return None
    if value not in (0, 1):
        raise ValueError("Invalid stored execution completion")
    return bool(value)


class DeliveryEvidenceAndReportingDataAccessManager:
    """Persist immutable delivery evidence in caller-owned sessions."""

    #
    def readBaseline(
        self, db: Session, *, sprint_id: str
    ) -> Optional[FrozenSprintBaselineServerRecord]:
        baseline_row = (
            db.execute(
                text(
                    """
                    SELECT id, sprint_id, captured_at_utc
                    FROM sprint_baselines
                    WHERE sprint_id = :sprint_id
                    """
                ),
                {"sprint_id": sprint_id},
            )
            .mappings()
            .one_or_none()
        )
        if baseline_row is None:
            return None

        baseline_id: str = baseline_row["id"]
        task_rows = (
            db.execute(
                text(
                    """
                    SELECT task_id, story_points, owner_id
                    FROM sprint_baseline_tasks
                    WHERE baseline_id = :baseline_id
                    ORDER BY task_id
                    """
                ),
                {"baseline_id": baseline_id},
            )
            .mappings()
            .all()
        )
        tasks = tuple(
            FrozenTaskCommitmentServerValue(
                task_id=row["task_id"],
                story_points=row["story_points"],
                owner_id=row["owner_id"],
            )
            for row in task_rows
        )
        return FrozenSprintBaselineServerRecord(
            id=baseline_id,
            sprint_id=baseline_row["sprint_id"],
            captured_at_utc=_utc_datetime(baseline_row["captured_at_utc"]),
            tasks=tasks,
        )

    def readForYouEvidenceCandidates(
        self, db: Session, *, workspace_id: str, project_id: str, sprint_id: str,
    ) -> ForYouEvidenceCandidates:
        """Read internal recorded facts for one Sprint; the caller applies disclosure."""
        found = db.execute(text("""
            SELECT 1 FROM sprints WHERE id=:sprint_id AND project_id=:project_id AND workspace_id=:workspace_id
        """), {"sprint_id": sprint_id, "project_id": project_id, "workspace_id": workspace_id}).scalar_one_or_none()
        if found is None:
            raise LookupError("Sprint evidence scope not found")
        lifecycle_rows = db.execute(text("""
            SELECT * FROM sprint_lifecycle_events WHERE sprint_id=:sprint_id ORDER BY recorded_at_utc, id
        """), {"sprint_id": sprint_id}).mappings()
        lifecycle = tuple(SprintLifecycleEvidenceServerRecord(
            id=row["id"], sprint_id=row["sprint_id"], previous_state=SprintLifecycleServerCategory(row["previous_state"]),
            new_state=SprintLifecycleServerCategory(row["new_state"]), actor_id=row["actor_id"],
            recorded_at_utc=_utc_datetime(row["recorded_at_utc"]),
        ) for row in lifecycle_rows)
        scope_rows = db.execute(text("""
            SELECT * FROM sprint_scope_events WHERE sprint_id=:sprint_id ORDER BY recorded_at_utc, id
        """), {"sprint_id": sprint_id}).mappings()
        scope_events = tuple(SprintScopeChangeEvidenceServerRecord(
            id=row["id"], sprint_id=row["sprint_id"], event_kind=cast(SprintScopeEventKind, row["event_kind"]),
            story_id=row["story_id"], task_id=row["task_id"], previous_points=row["previous_points"],
            new_points=row["new_points"], actor_id=row["actor_id"], recorded_at_utc=_utc_datetime(row["recorded_at_utc"]),
        ) for row in scope_rows)
        execution_rows = db.execute(text("""
            SELECT * FROM task_execution_events WHERE sprint_id=:sprint_id ORDER BY recorded_at_utc, id
        """), {"sprint_id": sprint_id}).mappings()
        execution = tuple(TaskExecutionEvidenceServerRecord(
            id=row["id"], sprint_id=row["sprint_id"], task_id=row["task_id"],
            previous_workflow_status=_optional_workflow(row["previous_workflow_status"]),
            new_workflow_status=_optional_workflow(row["new_workflow_status"]),
            previous_percentage=row["previous_percentage"], new_percentage=row["new_percentage"],
            previous_completed=_optional_bool(row["previous_completed"]), new_completed=_optional_bool(row["new_completed"]),
            actor_id=row["actor_id"], recorded_at_utc=_utc_datetime(row["recorded_at_utc"]),
        ) for row in execution_rows)
        return ForYouEvidenceCandidates(self.readBaseline(db, sprint_id=sprint_id), lifecycle, scope_events, execution)

    #
    def captureBaseline(
        self, db: Session, *, baseline: FrozenSprintBaselineServerRecord
    ) -> FrozenSprintBaselineServerRecord:
        captured_at = _utc_text(baseline.captured_at_utc)
        db.execute(
            text(
                """
                INSERT INTO sprint_baselines (id, sprint_id, captured_at_utc)
                VALUES (:id, :sprint_id, :captured_at_utc)
                """
            ),
            {
                "id": baseline.id,
                "sprint_id": baseline.sprint_id,
                "captured_at_utc": captured_at,
            },
        )
        if baseline.tasks:
            db.execute(
                text(
                    """
                    INSERT INTO sprint_baseline_tasks
                        (baseline_id, task_id, story_points, owner_id)
                    VALUES (:baseline_id, :task_id, :story_points, :owner_id)
                    """
                ),
                [
                    {
                        "baseline_id": baseline.id,
                        "task_id": task.task_id,
                        "story_points": task.story_points,
                        "owner_id": task.owner_id,
                    }
                    for task in baseline.tasks
                ],
            )
        return baseline

    #
    def recordLifecycleEvent(
        self, db: Session, *, event: SprintLifecycleEvidenceServerRecord
    ) -> SprintLifecycleEvidenceServerRecord:
        recorded_at = _utc_text(event.recorded_at_utc)
        event_id = event.id if event.id is not None else _event_id()
        if not event_id:
            raise ValueError("Lifecycle event identity is required")
        db.execute(
            text(
                """
                INSERT INTO sprint_lifecycle_events
                    (id, sprint_id, previous_state, new_state, actor_id,
                     recorded_at_utc)
                VALUES
                    (:id, :sprint_id, :previous_state, :new_state, :actor_id,
                     :recorded_at_utc)
                """
            ),
            {
                "id": event_id,
                "sprint_id": event.sprint_id,
                "previous_state": event.previous_state.value,
                "new_state": event.new_state.value,
                "actor_id": event.actor_id,
                "recorded_at_utc": recorded_at,
            },
        )
        return replace(event, id=event_id)

    #
    def recordTransition(
        self,
        db: Session,
        *,
        event: SprintLifecycleEvidenceServerRecord,
        baseline: Optional[FrozenSprintBaselineServerRecord],
    ) -> tuple[
        SprintLifecycleEvidenceServerRecord,
        Optional[FrozenSprintBaselineServerRecord],
    ]:
        is_start = (
            event.previous_state == SprintLifecycleServerCategory.PLANNED
            and event.new_state == SprintLifecycleServerCategory.ACTIVE
        )
        if baseline is None:
            if is_start:
                raise ValueError("A Sprint Start requires a frozen baseline")
            return self.recordLifecycleEvent(db, event=event), None

        if not is_start:
            raise ValueError("A baseline is only valid for Sprint Start")
        if baseline.sprint_id != event.sprint_id:
            raise ValueError("Baseline and lifecycle event target different Sprints")

        # Validate both timestamps before issuing either required write.
        _utc_text(event.recorded_at_utc)
        _utc_text(baseline.captured_at_utc)
        recorded_event = self.recordLifecycleEvent(db, event=event)
        recorded_baseline = self.captureBaseline(db, baseline=baseline)
        return recorded_event, recorded_baseline

    #
    def recordScopeEvent(
        self, db: Session, *, event: SprintScopeChangeEvidenceServerRecord
    ) -> SprintScopeChangeEvidenceServerRecord:
        recorded_at = _utc_text(event.recorded_at_utc)
        event_id = event.id if event.id is not None else _event_id()
        if not event_id:
            raise ValueError("Scope event identity is required")
        db.execute(
            text(
                """
                INSERT INTO sprint_scope_events
                    (id, sprint_id, event_kind, story_id, task_id,
                     previous_points, new_points, actor_id, recorded_at_utc)
                VALUES
                    (:id, :sprint_id, :event_kind, :story_id, :task_id,
                     :previous_points, :new_points, :actor_id, :recorded_at_utc)
                """
            ),
            {
                "id": event_id,
                "sprint_id": event.sprint_id,
                "event_kind": event.event_kind,
                "story_id": event.story_id,
                "task_id": event.task_id,
                "previous_points": event.previous_points,
                "new_points": event.new_points,
                "actor_id": event.actor_id,
                "recorded_at_utc": recorded_at,
            },
        )
        return replace(event, id=event_id)

    #
    def recordScopeEvents(
        self, db: Session, *, events: tuple[SprintScopeChangeEvidenceServerRecord, ...]
    ) -> tuple[SprintScopeChangeEvidenceServerRecord, ...]:
        return tuple(self.recordScopeEvent(db, event=event) for event in events)

    #
    def recordRemovalEvents(
        self, db: Session, *, events: tuple[SprintScopeChangeEvidenceServerRecord, ...]
    ) -> tuple[SprintScopeChangeEvidenceServerRecord, ...]:
        return self.recordScopeEvents(db, events=events)

    #
    def recordExecutionEvent(
        self, session: Session, event: TaskExecutionEvidenceServerRecord
    ) -> TaskExecutionEvidenceServerRecord:
        recorded_at = _utc_text(event.recorded_at_utc)
        event_id = event.id if event.id is not None else _event_id()
        if not event_id:
            raise ValueError("Execution event identity is required")
        previous_status = event.previous_workflow_status
        new_status = event.new_workflow_status
        previous_completed = event.previous_completed
        new_completed = event.new_completed
        session.execute(
            text(
                """
                INSERT INTO task_execution_events
                    (id, sprint_id, task_id, previous_workflow_status,
                     new_workflow_status, previous_percentage, new_percentage,
                     previous_completed, new_completed, actor_id, recorded_at_utc)
                VALUES
                    (:id, :sprint_id, :task_id, :previous_workflow_status,
                     :new_workflow_status, :previous_percentage, :new_percentage,
                     :previous_completed, :new_completed, :actor_id, :recorded_at_utc)
                """
            ),
            {
                "id": event_id,
                "sprint_id": event.sprint_id,
                "task_id": event.task_id,
                "previous_workflow_status": (
                    None if previous_status is None else previous_status.value
                ),
                "new_workflow_status": (
                    None if new_status is None else new_status.value
                ),
                "previous_percentage": event.previous_percentage,
                "new_percentage": event.new_percentage,
                "previous_completed": (
                    None if previous_completed is None else int(previous_completed)
                ),
                "new_completed": (
                    None if new_completed is None else int(new_completed)
                ),
                "actor_id": event.actor_id,
                "recorded_at_utc": recorded_at,
            },
        )
        return replace(event, id=event_id)

    def readReportEvidence(
        self, db: Session, *, selection: ReportSelection
    ) -> ReportEvidenceRead:
        return self.readReportingEvidence(db, selection)

    def _read_sprint_evidence(
        self,
        session: Session,
        selection: AcceptedDeliveryReportSelectionBrowserValue,
        allowed: AuthorizedReportingSprintEvidence,
    ) -> SprintReportingEvidence:
        selected_sprints = set(selection["sprintIds"])
        if selection["comparisonSprintIds"] is not None:
            selected_sprints.update(selection["comparisonSprintIds"])
        if (
            not allowed.sprint_id
            or not allowed.project_id
            or not allowed.team_id
            or (selected_sprints and allowed.sprint_id not in selected_sprints)
            or (
                selection["projectId"] is not None
                and selection["projectId"] != allowed.project_id
            )
            or (
                selection["teamId"] is not None
                and selection["teamId"] != allowed.team_id
            )
        ):
            raise ValueError("Inconsistent authorized Sprint evidence scope")
        matching_sprint = session.execute(
            text("""
                SELECT s.id FROM sprints AS s
                JOIN sprint_teams AS st ON st.sprint_id = s.id
                WHERE s.id = :sprint_id AND s.workspace_id = :workspace_id
                  AND s.project_id = :project_id AND st.team_id = :team_id
            """),
            {
                "sprint_id": allowed.sprint_id,
                "workspace_id": selection["workspaceId"],
                "project_id": allowed.project_id,
                "team_id": allowed.team_id,
            },
        ).first()
        if matching_sprint is None:
            raise ValueError("Authorized Sprint evidence scope is no longer valid")

        baseline: FrozenSprintBaselineServerRecord | None = None
        baseline_complete = False
        if len(set(allowed.baseline_task_ids)) != len(allowed.baseline_task_ids) or any(
            not task_id for task_id in allowed.baseline_task_ids
        ):
            raise ValueError("Invalid authorized baseline Task identities")
        if allowed.baseline_id is not None:
            if not allowed.baseline_id:
                raise ValueError("Invalid authorized baseline identity")
            row = (
                session.execute(
                    text("""
                    SELECT id, sprint_id, captured_at_utc FROM sprint_baselines
                    WHERE id = :baseline_id AND sprint_id = :sprint_id
                """),
                    {
                        "baseline_id": allowed.baseline_id,
                        "sprint_id": allowed.sprint_id,
                    },
                )
                .mappings()
                .one_or_none()
            )
            if row is not None:
                task_rows: tuple[RowMapping, ...] = ()
                if allowed.baseline_task_ids:
                    statement = text("""
                        SELECT task_id, story_points, owner_id FROM sprint_baseline_tasks
                        WHERE baseline_id = :baseline_id AND task_id IN :task_ids
                        ORDER BY task_id
                    """).bindparams(bindparam("task_ids", expanding=True))
                    task_rows = tuple(
                        session.execute(
                            statement,
                            {
                                "baseline_id": allowed.baseline_id,
                                "task_ids": allowed.baseline_task_ids,
                            },
                        ).mappings()
                    )
                baseline = FrozenSprintBaselineServerRecord(
                    id=row["id"],
                    sprint_id=row["sprint_id"],
                    captured_at_utc=_utc_datetime(row["captured_at_utc"]),
                    tasks=tuple(
                        FrozenTaskCommitmentServerValue(
                            task_id=task["task_id"],
                            story_points=task["story_points"],
                            owner_id=task["owner_id"],
                        )
                        for task in task_rows
                    ),
                )
                baseline_complete = allowed.baseline_complete and len(task_rows) == len(
                    allowed.baseline_task_ids
                )

        lifecycle_rows = _event_rows(
            session,
            "sprint_lifecycle_events",
            allowed.sprint_id,
            allowed.lifecycle_event_ids,
        )
        scope_rows = _event_rows(
            session, "sprint_scope_events", allowed.sprint_id, allowed.scope_event_ids
        )
        execution_rows = _event_rows(
            session,
            "task_execution_events",
            allowed.sprint_id,
            allowed.task_execution_event_ids,
        )
        lifecycle = tuple(
            SprintLifecycleEvidenceServerRecord(
                id=row["id"],
                sprint_id=row["sprint_id"],
                previous_state=SprintLifecycleServerCategory(row["previous_state"]),
                new_state=SprintLifecycleServerCategory(row["new_state"]),
                actor_id=row["actor_id"],
                recorded_at_utc=_utc_datetime(row["recorded_at_utc"]),
            )
            for row in lifecycle_rows
        )
        scope_events = tuple(
            SprintScopeChangeEvidenceServerRecord(
                id=row["id"],
                sprint_id=row["sprint_id"],
                event_kind=cast(SprintScopeEventKind, row["event_kind"]),
                story_id=row["story_id"],
                task_id=row["task_id"],
                previous_points=row["previous_points"],
                new_points=row["new_points"],
                actor_id=row["actor_id"],
                recorded_at_utc=_utc_datetime(row["recorded_at_utc"]),
            )
            for row in scope_rows
        )
        execution = tuple(
            TaskExecutionEvidenceServerRecord(
                id=row["id"],
                sprint_id=row["sprint_id"],
                task_id=row["task_id"],
                previous_workflow_status=_optional_workflow(
                    row["previous_workflow_status"]
                ),
                new_workflow_status=_optional_workflow(row["new_workflow_status"]),
                previous_percentage=row["previous_percentage"],
                new_percentage=row["new_percentage"],
                previous_completed=_optional_bool(row["previous_completed"]),
                new_completed=_optional_bool(row["new_completed"]),
                actor_id=row["actor_id"],
                recorded_at_utc=_utc_datetime(row["recorded_at_utc"]),
            )
            for row in execution_rows
        )
        return SprintReportingEvidence(
            sprint_id=allowed.sprint_id,
            baseline=baseline,
            lifecycle_events=tuple(sorted(lifecycle, key=evidence_event_order_key)),
            scope_events=tuple(sorted(scope_events, key=evidence_event_order_key)),
            execution_events=tuple(sorted(execution, key=evidence_event_order_key)),
            baseline_complete=baseline_complete,
            events_complete=(
                allowed.events_complete
                and len(lifecycle_rows) == len(allowed.lifecycle_event_ids)
                and len(scope_rows) == len(allowed.scope_event_ids)
                and len(execution_rows) == len(allowed.task_execution_event_ids)
            ),
        )

    def resolveRecordedEventCutoff(
        self,
        session: Session,
        *,
        selection: AcceptedDeliveryReportSelectionBrowserValue,
        authorized_sprints: tuple[AuthorizedReportingSprintEvidence, ...],
    ) -> datetime:
        """Resolve an event only within the caller's same-transaction allowlists."""

        cutoff = selection["cutoff"]
        if cutoff is None or cutoff["kind"] != "recordedEvent":
            raise ValueError("A recorded-event cutoff is required")
        if not selection["actorId"] or not selection["workspaceId"]:
            raise ValueError("Report actor and workspace are required")
        snapshot = ReportingEvidenceSnapshot(
            tuple(
                self._read_sprint_evidence(session, selection, sprint)
                for sprint in authorized_sprints
            )
        )
        events = snapshot.events_through_recorded_event(cutoff["eventId"])
        return evidence_event_order_key(events[-1])[0]

    def readReportingEvidence(
        self, session: Session, scope: ReportingEvidenceReadScope
    ) -> ReportingEvidenceSnapshot:
        selection = scope.selection
        if not selection["actorId"] or not selection["workspaceId"]:
            raise ValueError("Report actor and workspace are required")
        cutoff = selection["cutoff"]
        if (cutoff is None) != (scope.cutoff_utc is None):
            raise ValueError("Report cutoff was not resolved")
        cutoff_utc = None
        if scope.cutoff_utc is not None:
            _utc_text(scope.cutoff_utc)
            cutoff_utc = scope.cutoff_utc.astimezone(timezone.utc)
        if cutoff is not None and cutoff["kind"] == "utcTime":
            if _utc_datetime(cutoff["utcTime"].replace("Z", "+00:00")) != cutoff_utc:
                raise ValueError("Resolved report cutoff does not match the selection")

        snapshot = ReportingEvidenceSnapshot(
            tuple(
                self._read_sprint_evidence(session, selection, sprint)
                for sprint in scope.authorized_sprints
            )
        )
        event_key: tuple[datetime, str] | None = None
        if cutoff is not None and cutoff["kind"] == "recordedEvent":
            selected_events = snapshot.events_through_recorded_event(cutoff["eventId"])
            event_key = evidence_event_order_key(selected_events[-1])
            if event_key[0] != cutoff_utc:
                raise ValueError(
                    "Resolved recorded-event cutoff does not match evidence"
                )

        date_range = selection["dateRange"]
        end_date = (
            None if date_range is None else date.fromisoformat(date_range["endUtcDate"])
        )

        # A UUID tie-break makes a cutoff deterministic, but does not recover
        # the actual order of equal-time events. Expose that evidence gap to
        # reporting instead of presenting the reconstructed sequence as complete.
        times = Counter(
            evidence_event_order_key(event)[0]
            for event in snapshot.ordered_events()
            if (
                end_date is None
                or evidence_event_order_key(event)[0].date() <= end_date
            )
            and (cutoff_utc is None or evidence_event_order_key(event)[0] <= cutoff_utc)
        )

        def within_bounds(
            event: SprintLifecycleEvidenceServerRecord
            | SprintScopeChangeEvidenceServerRecord
            | TaskExecutionEvidenceServerRecord,
        ) -> bool:
            key = evidence_event_order_key(event)
            return (
                (end_date is None or key[0].date() <= end_date)
                and (cutoff_utc is None or key[0] <= cutoff_utc)
                and (event_key is None or key <= event_key)
            )

        bounded: list[SprintReportingEvidence] = []
        for sprint in snapshot.sprints:
            baseline = sprint.baseline
            baseline_complete = sprint.baseline_complete
            if baseline is not None:
                captured_at = baseline.captured_at_utc.astimezone(timezone.utc)
                visible = (end_date is None or captured_at.date() <= end_date) and (
                    cutoff_utc is None or captured_at <= cutoff_utc
                )
                if visible and event_key is not None and captured_at == event_key[0]:
                    starts = [
                        event
                        for event in sprint.lifecycle_events
                        if event.previous_state == SprintLifecycleServerCategory.PLANNED
                        and event.new_state == SprintLifecycleServerCategory.ACTIVE
                    ]
                    preceding_starts = [
                        event
                        for event in starts
                        if evidence_event_order_key(event) <= event_key
                    ]
                    visible = bool(preceding_starts)
                    if visible and not any(
                        evidence_event_order_key(event)[0] < event_key[0]
                        or event.id == event_key[1]
                        for event in preceding_starts
                    ):
                        # The common key includes Start, but a UUID tie-break
                        # cannot prove it preceded a different equal-time event.
                        baseline_complete = False
                if not visible:
                    baseline, baseline_complete = None, False
            # Pre-baseline event ordering cannot change the frozen scope. Only
            # ties at or after the retained baseline affect its later state.
            relevant = tuple(event for event in sprint.events()
                if within_bounds(event) and (baseline is None
                    or evidence_event_order_key(event)[0] >= baseline.captured_at_utc.astimezone(timezone.utc)))
            # Membership changes to different items in one transaction commute;
            # same-item effects and lifecycle transitions at the same time do not.
            task_effects = Counter((evidence_event_order_key(event)[0], event.task_id)
                for event in relevant if isinstance(event, (SprintScopeChangeEvidenceServerRecord, TaskExecutionEvidenceServerRecord))
                and event.task_id is not None)
            story_effects = Counter((evidence_event_order_key(event)[0], event.story_id)
                for event in relevant if isinstance(event, SprintScopeChangeEvidenceServerRecord)
                and event.task_id is None and event.story_id is not None)
            lifecycle_times = Counter(evidence_event_order_key(event)[0]
                for event in relevant if isinstance(event, SprintLifecycleEvidenceServerRecord))
            all_times = Counter(evidence_event_order_key(event)[0] for event in relevant)
            ambiguous = (any(count > 1 for count in task_effects.values())
                or any(count > 1 for count in story_effects.values())
                or any(all_times[stamp] > 1 for stamp in lifecycle_times))
            cutoff_tie = (event_key is not None and times[event_key[0]] > 1
                and any(evidence_event_order_key(event)[0] == event_key[0] for event in sprint.events()))
            bounded.append(
                SprintReportingEvidence(
                    sprint_id=sprint.sprint_id,
                    baseline=baseline,
                    lifecycle_events=tuple(
                        event
                        for event in sprint.lifecycle_events
                        if within_bounds(event)
                    ),
                    scope_events=tuple(
                        event for event in sprint.scope_events if within_bounds(event)
                    ),
                    execution_events=tuple(
                        event
                        for event in sprint.execution_events
                        if within_bounds(event)
                    ),
                    baseline_complete=baseline_complete,
                    events_complete=sprint.events_complete and not cutoff_tie and not ambiguous,
                )
            )
        return ReportingEvidenceSnapshot(tuple(bounded))


#
