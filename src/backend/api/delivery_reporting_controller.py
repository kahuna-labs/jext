from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import NoReturn, TypeGuard, cast

from fastapi import HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.contracts.coordination_values import (
    AcceptedDeliveryReportSelectionBrowserValue,
    AuthorizedReportingSprintEvidence,
    ReportingEvidenceReadScope,
    _RecordedEventCutoff,
    _ReportDateRange,
    _UtcTimeCutoff,
    historical_report_filters_supported,
)
from backend.contracts.json_values import JsonValue
from backend.domain.categories import (
    AccessDecisionServerCategory,
    SprintLifecycleServerCategory,
    TaskWorkflowServerCategory,
)
from backend.domain.delivery_evidence import (
    ReportingEvidenceSnapshot, SprintReportingEvidence, SprintScopeChangeEvidenceServerRecord,
    TaskExecutionEvidenceServerRecord, evidence_event_order_key,
)
from backend.domain.sprint import SprintPlanningLifecycleServerRecord
from backend.domain.product import TaskDeliveryExecutionServerRecord
from backend.domain.security import (
    ScopedAccessDecisionServerValue,
    SecurityResourceScopeServerValue,
)
from backend.persistence.delivery_evidence_and_reporting_data_access_manager import (
    DeliveryEvidenceAndReportingDataAccessManager,
)
from backend.persistence.sprint_planning_and_delivery_execution_data_access_manager import (
    ReportMembershipRead,
    SprintPlanningAndDeliveryExecutionDataAccessManager,
)
from backend.persistence.project_and_team_participation_data_access_manager import ProjectAndTeamParticipationDataAccessManager
from backend.persistence.product_hierarchy_and_ownership_data_access_manager import ProductHierarchyAndOwnershipDataAccessManager
from backend.persistence.sql_alchemy_persistence_boundary import (
    SqlAlchemyPersistenceBoundary,
)
from backend.services.authorization_decision_producer import (
    AuthorizationDecisionProducer,
)

__all__ = ["DeliveryReportingController"]

@dataclass(frozen=True)
class _TaskContribution:
    task_id: str
    points: float | None
    percentage: float | None
    evidence_time: datetime | None


@dataclass(frozen=True)
class _ContributionTrace:
    metric: str
    sprint_id: str
    value: float | None
    timestamp: datetime | None
    interval: tuple[datetime, datetime] | None
    tasks: tuple[_TaskContribution, ...]
    complete: bool


@dataclass
class _ReportTaskState:
    points: float | None
    completed: bool | None = None
    percentage: float | None = None
    started_at: datetime | None = None
    changed_at: datetime | None = None


def _utc_text(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("Report evidence timestamp is not timezone-aware")
    return value.astimezone(timezone.utc).isoformat()


def _report_sample(sprint_id: str, when: datetime | None, value: float | int | None,
                   complete: bool) -> dict[str, JsonValue]:
    return {"sprintId": sprint_id, "utcTime": _utc_text(when) if when else None,
            "value": value, "available": value is not None, "complete": complete and value is not None}


_SELECTION_FIELDS = frozenset(
    {
        "projectId",
        "teamId",
        "fieldFilters",
        "dateRange",
        "sprintIds",
        "comparisonSprintIds",
        "cutoff",
    }
)


def _invalid_selection() -> HTTPException:
    return HTTPException(status_code=422, detail="Invalid report selection")


def _json_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object member")
        result[key] = value
    return result


def _reject_constant(value: str) -> NoReturn:
    raise ValueError(f"Invalid JSON constant: {value}")


def _finite_number(value: object) -> TypeGuard[int | float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _is_json_value(value: object) -> TypeGuard[JsonValue]:
    if value is None or isinstance(value, (bool, str)):
        return True
    if isinstance(value, (int, float)):
        return _finite_number(value)
    if isinstance(value, list):
        return all(_is_json_value(item) for item in value)
    if isinstance(value, dict):
        return all(
            isinstance(key, str) and _is_json_value(item)
            for key, item in value.items()
        )
    return False


def _is_json_object(value: object) -> TypeGuard[dict[str, JsonValue]]:
    return isinstance(value, dict) and all(
        isinstance(key, str) and _is_json_value(item)
        for key, item in value.items()
    )


async def _request_object(request: Request) -> dict[str, JsonValue]:
    try:
        raw: object = json.loads(
            (await request.body()).decode("utf-8"),
            object_pairs_hook=_json_pairs,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, ValueError) as exc:
        raise _invalid_selection() from exc
    if not _is_json_object(raw):
        raise _invalid_selection()
    return raw


def _object(value: JsonValue) -> dict[str, JsonValue]:
    if not isinstance(value, dict):
        raise _invalid_selection()
    return value


def _string(value: JsonValue) -> str:
    if not isinstance(value, str):
        raise _invalid_selection()
    return value


def _identifier(value: JsonValue) -> str:
    identifier = _string(value)
    if not identifier or identifier != identifier.strip():
        raise _invalid_selection()
    return identifier


def _date(value: JsonValue) -> str:
    text = _string(value)
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise _invalid_selection() from exc
    if parsed.isoformat() != text:
        raise _invalid_selection()
    return text


def _utc_time(value: JsonValue) -> str:
    text = _string(value)
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise _invalid_selection() from exc
    if parsed.utcoffset() != timedelta(0):
        raise _invalid_selection()
    return text


# 
def _bind_selection(
    raw: Mapping[str, JsonValue],
    actor_id: str,
    workspace_id: str,
) -> AcceptedDeliveryReportSelectionBrowserValue:
    keys = set(raw) - {"contributor"}
    if keys == _SELECTION_FIELDS | {"actorId", "workspaceId"}:
        if raw["actorId"] != actor_id or raw["workspaceId"] != workspace_id:
            raise _invalid_selection()
    elif keys != _SELECTION_FIELDS:
        raise _invalid_selection()

    project_id = None if raw["projectId"] is None else _identifier(raw["projectId"])
    team_id = None if raw["teamId"] is None else _identifier(raw["teamId"])
    filters = _object(raw["fieldFilters"])

    date_range: _ReportDateRange | None = None
    raw_range = raw["dateRange"]
    if raw_range is not None:
        range_object = _object(raw_range)
        if set(range_object) != {"startUtcDate", "endUtcDate"}:
            raise _invalid_selection()
        start = _date(range_object["startUtcDate"])
        end = _date(range_object["endUtcDate"])
        if start > end:
            raise _invalid_selection()
        date_range = _ReportDateRange(startUtcDate=start, endUtcDate=end)

    raw_sprints = raw["sprintIds"]
    if not isinstance(raw_sprints, list):
        raise _invalid_selection()
    sprint_ids = [_identifier(item) for item in raw_sprints]

    comparison: tuple[str, str] | None = None
    raw_comparison = raw["comparisonSprintIds"]
    if raw_comparison is not None:
        if not isinstance(raw_comparison, list) or len(raw_comparison) != 2:
            raise _invalid_selection()
        comparison = (_identifier(raw_comparison[0]), _identifier(raw_comparison[1]))

    cutoff: _UtcTimeCutoff | _RecordedEventCutoff | None = None
    raw_cutoff = raw["cutoff"]
    if raw_cutoff is not None:
        cutoff_object = _object(raw_cutoff)
        kind = cutoff_object.get("kind")
        if kind == "utcTime" and set(cutoff_object) == {"kind", "utcTime"}:
            cutoff = _UtcTimeCutoff(
                kind="utcTime", utcTime=_utc_time(cutoff_object["utcTime"])
            )
        elif kind == "recordedEvent" and set(cutoff_object) == {"kind", "eventId"}:
            event_id = _identifier(cutoff_object["eventId"])
            cutoff = _RecordedEventCutoff(kind="recordedEvent", eventId=event_id)
        else:
            raise _invalid_selection()

    if cutoff is not None and not historical_report_filters_supported(filters):
        raise _invalid_selection()

    return AcceptedDeliveryReportSelectionBrowserValue(
        actorId=actor_id,
        workspaceId=workspace_id,
        projectId=project_id,
        teamId=team_id,
        fieldFilters=filters,
        dateRange=date_range,
        sprintIds=sprint_ids,
        comparisonSprintIds=comparison,
        cutoff=cutoff,
    )


def _bind_contributor(
    raw: Mapping[str, JsonValue],
    selection: AcceptedDeliveryReportSelectionBrowserValue,
) -> dict[str, JsonValue] | None:
    value = raw.get("contributor")
    if value is None:
        return None
    contributor = _object(value)
    kind = contributor.get("kind")
    metric = contributor.get("metric")
    if "sprintId" not in contributor:
        raise _invalid_selection()
    _identifier(contributor["sprintId"])

    if kind == "commitment":
        expected = {"kind", "metric", "sprintId", "value"}
        valid_metric = metric == "commitment"
    elif kind == "point":
        expected = {"kind", "metric", "sprintId", "utcTime", "value"}
        valid_metric = metric in ("burnup", "burndown", "progressBurndown", "velocity")
        if "utcTime" in contributor:
            _utc_time(contributor["utcTime"])
    elif kind == "throughputBucket":
        expected = {"kind", "metric", "sprintId", "startUtcTime", "endUtcTime", "value"}
        valid_metric = metric == "throughput"
        if "startUtcTime" in contributor and "endUtcTime" in contributor:
            start = datetime.fromisoformat(_utc_time(contributor["startUtcTime"]))
            end = datetime.fromisoformat(_utc_time(contributor["endUtcTime"]))
            if start >= end:
                raise _invalid_selection()
    elif kind == "taskCompletion":
        expected = {"kind", "metric", "sprintId"}
        valid_metric = (
            metric == "taskCompletion"
            and selection["projectId"] is not None
            and selection["cutoff"] is None
        )
    else:
        raise _invalid_selection()

    if set(contributor) != expected or not valid_metric:
        raise _invalid_selection()
    if kind != "taskCompletion":
        selected_value = contributor["value"]
        if not _finite_number(selected_value):
            raise _invalid_selection()
    return contributor


def _require_decisions(
    decisions: Sequence[ScopedAccessDecisionServerValue],
    actor_id: str,
    workspace_id: str,
) -> None:
    if not decisions:
        raise HTTPException(status_code=503, detail="Report authorization unavailable")
    for decision in decisions:
        if decision.principal_id != actor_id or decision.workspace_id != workspace_id:
            raise HTTPException(status_code=503, detail="Inconsistent report authorization")
        if decision.decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(status_code=403, detail="Report access denied")
        if (
            decision.decision != AccessDecisionServerCategory.ALLOWED
            or decision.restrictions
        ):
            raise HTTPException(status_code=503, detail="Report authorization unavailable")


class DeliveryReportingController:
    """Reconstruct reports from authorized reads and recorded delivery evidence."""

    def __init__(
        self,
        persistence: SqlAlchemyPersistenceBoundary,
        protected_request: FastApiProtectedRequestDependency,
        authorization: AuthorizationDecisionProducer,
        sprint_planning: SprintPlanningAndDeliveryExecutionDataAccessManager,
        delivery_evidence: DeliveryEvidenceAndReportingDataAccessManager,
    ) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._authorization = authorization
        self._sprint_planning = sprint_planning
        self._delivery_evidence = delivery_evidence

    # 
    async def _prepare(
        self, request: Request
    ) -> tuple[
        AdmittedRequestContext,
        str,
        dict[str, JsonValue],
        AcceptedDeliveryReportSelectionBrowserValue,
        dict[str, JsonValue] | None,
    ]:
        context = await self._protected_request.protectedRequest(request)
        workspace_id = request.path_params["workspace_id"]
        if not isinstance(workspace_id, str) or context.workspace_id != workspace_id:
            raise HTTPException(status_code=403, detail="Invalid workspace context")
        raw = await _request_object(request)
        selection = _bind_selection(raw, context.account_id, workspace_id)
        contributor = _bind_contributor(raw, selection)
        return context, workspace_id, raw, selection, contributor

    def _report_decisions(
        self,
        session: Session,
        actor_id: str,
        workspace_id: str,
        selection: AcceptedDeliveryReportSelectionBrowserValue,
        *,
        export: bool,
    ) -> tuple[ScopedAccessDecisionServerValue, ...]:
        if selection["actorId"] != actor_id or selection["workspaceId"] != workspace_id:
            raise HTTPException(status_code=403, detail="Invalid report context")
        decisions: list[ScopedAccessDecisionServerValue] = []
        def collect(scope: SecurityResourceScopeServerValue, action: str, kind: str, target: str,
                    fields: tuple[str | None, ...] = (None,), relationship: str | None = None) -> None:
            for field in fields:
                decision = self._authorization.evaluate(scope, action, session=session, principal_id=actor_id,
                    resource_kind=kind, resource_id=target, field=field, relationship=relationship)
                if (decision.principal_id != actor_id or decision.workspace_id != workspace_id
                    or decision.resource_kind != kind or decision.resource_id != target or decision.action != action
                    or decision.field != field or decision.relationship != relationship):
                    raise HTTPException(503, "Report authorization scope unavailable")
                decisions.append(decision)
        workspace_scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
        collect(workspace_scope, "workspace_discover", "workspace", workspace_id)
        _require_decisions(decisions, actor_id, workspace_id)
        try:
            candidates = self._sprint_planning.readReportingMemberships(session, selection=selection)
        except ValueError as exc:
            raise HTTPException(503, "Report membership unavailable") from exc
        project_ids = {sprint.project_id for sprint in candidates.sprints}
        if selection["projectId"] is not None:
            project_ids.add(selection["projectId"])
        team_ids = {sprint.team_id for sprint in candidates.sprints}
        if selection["teamId"] is not None:
            team_ids.add(selection["teamId"])
        permitted_team_ids: set[str] = set()
        for team_id in sorted(team_ids):
            scope = SecurityResourceScopeServerValue(workspace_id, "team", team_id)
            first = len(decisions)
            collect(scope, "team_read", "team", team_id, (None, "id"))
            team_decisions = decisions[first:]
            if team_id == selection["teamId"]:
                _require_decisions(team_decisions, actor_id, workspace_id)
            if all(d.decision == AccessDecisionServerCategory.ALLOWED and not d.restrictions for d in team_decisions):
                permitted_team_ids.add(team_id)
        if export and not project_ids:
            raise HTTPException(503, "Report export scope unavailable")
        export_checked = False
        for project_id in sorted(project_ids):
            scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
            first = len(decisions)
            collect(scope, "project_read", "project", project_id, (None, "id"))
            collect(scope, "project_read", "project", project_id, relationship="team")
            collect(scope, "report_read", "project", project_id)
            read_decisions = decisions[first:]
            if project_id == selection["projectId"]:
                _require_decisions(read_decisions, actor_id, workspace_id)
            eligible_project = (project_id == selection["projectId"] or any(
                sprint.project_id == project_id and sprint.team_id in permitted_team_ids for sprint in candidates.sprints))
            if export and eligible_project and all(d.decision == AccessDecisionServerCategory.ALLOWED and not d.restrictions for d in read_decisions):
                first_export = len(decisions)
                collect(scope, "report_export", "project", project_id)
                _require_decisions(decisions[first_export:], actor_id, workspace_id)
                export_checked = True
        if export and not export_checked:
            raise HTTPException(503, "Report export scope unavailable")
        if selection["projectId"] is not None and selection["teamId"] is not None:
            participant = self._persistence.participants["participation"]
            if not isinstance(participant, ProjectAndTeamParticipationDataAccessManager):
                raise HTTPException(503, "Report Project association unavailable")
            participation = participant.reads(session, workspace_id=workspace_id, project_id=selection["projectId"])
            if len(participation.projects) != 1:
                raise HTTPException(503, "Report Project association unavailable")
            current_team = participation.projects[0].team_id
            recorded_team = any(sprint.project_id == selection["projectId"] and sprint.team_id == selection["teamId"]
                                for sprint in candidates.sprints)
            if current_team != selection["teamId"] and not recorded_team:
                raise HTTPException(422, "Report Project and Team do not match")
        by_sprint = {sprint.id: sprint for sprint in candidates.sprints}
        for sprint in candidates.sprints:
            scope = SecurityResourceScopeServerValue(workspace_id, "project", sprint.project_id)
            collect(scope, "sprint_read", "sprint", sprint.id, (None, "id", "startDate", "endDate", "state"))
            collect(scope, "sprint_read", "sprint", sprint.id, relationship="project")
            collect(scope, "sprint_history_read", "sprint", sprint.id,
                    (None, "baselineId", "capturedAtUtc", "taskCount", "points", "lifecycleEvents", "scopeEvents", "executionEvents"))
        story_scopes = {(item.sprint_id, item.story_id) for item in candidates.story_memberships}
        task_scopes = {(item.sprint_id, item.task_id) for item in candidates.task_memberships}
        for sprint in candidates.sprints:
            facts = self._delivery_evidence.readForYouEvidenceCandidates(session, workspace_id=workspace_id,
                project_id=sprint.project_id, sprint_id=sprint.id)
            if facts.baseline is not None:
                task_scopes.update((sprint.id, item.task_id) for item in facts.baseline.tasks)
                for owner_id in {item.owner_id for item in facts.baseline.tasks}:
                    collect(workspace_scope, "workspace_account_read", "account", owner_id, (None, "id"))
            actor_ids = ({event.actor_id for event in facts.lifecycle_events}
                         | {event.actor_id for event in facts.scope_events}
                         | {event.actor_id for event in facts.execution_events})
            for actor in actor_ids:
                collect(workspace_scope, "workspace_account_read", "account", actor, (None, "id"))
            for event in facts.scope_events:
                if event.story_id is not None:
                    story_scopes.add((sprint.id, event.story_id))
                if event.task_id is not None:
                    task_scopes.add((sprint.id, event.task_id))
            task_scopes.update((sprint.id, event.task_id) for event in facts.execution_events)
        for sprint_id, story_id in sorted(story_scopes):
            story_sprint = by_sprint.get(sprint_id)
            if story_sprint is None:
                raise HTTPException(503, "Report Story scope unavailable")
            scope = SecurityResourceScopeServerValue(workspace_id, "project", story_sprint.project_id)
            collect(scope, "delivery_work_read", "story", story_id, (None, "id", "title"))
            collect(scope, "delivery_work_read", "story", story_id, relationship="sprint")
            item_scope = SecurityResourceScopeServerValue(workspace_id, "item", story_id)
            collect(item_scope, "product_read", "story", story_id, (None, "id", "title"))
            collect(item_scope, "product_read", "story", story_id, relationship="product")
        for sprint_id, task_id in sorted(task_scopes):
            task_sprint = by_sprint.get(sprint_id)
            if task_sprint is None:
                raise HTTPException(503, "Report Task scope unavailable")
            scope = SecurityResourceScopeServerValue(workspace_id, "project", task_sprint.project_id)
            collect(scope, "delivery_work_read", "task", task_id,
                    (None, "id", "taskPoints", "ownerId", "completed", "completionPercentage", "workflowStatus", "title"))
            collect(scope, "delivery_work_read", "task", task_id, relationship="sprint")
            item_scope = SecurityResourceScopeServerValue(workspace_id, "item", task_id)
            collect(item_scope, "product_read", "task", task_id,
                    (None, "id", "taskPoints", "ownerId", "completed", "completionPercentage", "workflowStatus", "title"))
            collect(item_scope, "product_read", "task", task_id, relationship="product")
        return tuple(decisions)

    def _report_evidence_allowlists(
        self, session: Session, selection: AcceptedDeliveryReportSelectionBrowserValue,
    ) -> tuple[tuple[AuthorizedReportingSprintEvidence, ...], bool]:
        """Bind evidence to current decisions in the selected Project context.

        Decisions are evaluated with their actual resource scope here: a work
        item's decision in one Project must not authorize it in another.
        The boolean records incomplete candidate coverage without exposing
        hidden identities or treating a denied value as an empty result.
        """
        actor_id, workspace_id = selection["actorId"], selection["workspaceId"]
        workspace = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
        def permitted(scope: SecurityResourceScopeServerValue, action: str, kind: str, target: str,
                      fields: tuple[str | None, ...] = (None,), relationship: str | None = None) -> bool:
            for field in fields:
                d = self._authorization.evaluate(scope, action, session=session, principal_id=actor_id,
                    resource_kind=kind, resource_id=target, field=field, relationship=relationship)
                if (d.principal_id != actor_id or d.workspace_id != workspace_id or d.action != action
                    or d.resource_kind != kind or d.resource_id != target or d.field != field
                    or d.relationship != relationship or d.restrictions
                    or d.decision != AccessDecisionServerCategory.ALLOWED):
                    return False
            return True
        def account_visible(account_id: str) -> bool:
            return permitted(workspace, "workspace_account_read", "account", account_id, (None, "id"))
        candidates = self._sprint_planning.readReportingMemberships(session, selection=selection)
        complete = candidates.requested_sprints_complete
        authorized: list[AuthorizedReportingSprintEvidence] = []
        for sprint in candidates.sprints:
            project = SecurityResourceScopeServerValue(workspace_id, "project", sprint.project_id)
            team = SecurityResourceScopeServerValue(workspace_id, "team", sprint.team_id)
            root = (permitted(project, "project_read", "project", sprint.project_id, (None, "id"))
                and permitted(project, "project_read", "project", sprint.project_id, relationship="team")
                and permitted(project, "report_read", "project", sprint.project_id)
                and permitted(team, "team_read", "team", sprint.team_id, (None, "id"))
                and permitted(project, "sprint_read", "sprint", sprint.id, (None, "id", "startDate", "endDate", "state"))
                and permitted(project, "sprint_read", "sprint", sprint.id, relationship="project"))
            if not root:
                complete = False
                continue
            history = permitted(project, "sprint_history_read", "sprint", sprint.id)
            facts = self._delivery_evidence.readForYouEvidenceCandidates(session, workspace_id=workspace_id,
                project_id=sprint.project_id, sprint_id=sprint.id)
            def work(kind: str, target: str, fields: tuple[str | None, ...]) -> bool:
                if (permitted(project, "delivery_work_read", kind, target, (None, "id", *fields))
                    and permitted(project, "delivery_work_read", kind, target, relationship="sprint")):
                    return True
                # A removed Task can still be inspected through its Product,
                # but Product ownership and each field are separate decisions.
                product_store = self._persistence.participants["product"]
                participation = self._persistence.participants["participation"]
                if not isinstance(product_store, ProductHierarchyAndOwnershipDataAccessManager) or not isinstance(participation, ProjectAndTeamParticipationDataAccessManager):
                    return False
                try:
                    item = product_store.readSecurityItemRelationships(session, workspace_id=workspace_id, item_id=target)
                    project_facts = participation.reads(session, workspace_id=workspace_id, project_id=sprint.project_id)
                except ValueError:
                    return False
                if item.kind != kind or len(project_facts.projects) != 1 or project_facts.projects[0].product_id != item.product_id:
                    return False
                item_scope = SecurityResourceScopeServerValue(workspace_id, "item", target)
                return (permitted(item_scope, "product_read", kind, target, (None, "id", *fields))
                        and permitted(item_scope, "product_read", kind, target, relationship="product"))
            baseline_visible = history and permitted(project, "sprint_history_read", "sprint", sprint.id,
                ("baselineId", "capturedAtUtc", "taskCount", "points"))
            baseline_id: str | None = None
            baseline_ids: tuple[str, ...] = ()
            baseline_complete = False
            if baseline_visible and facts.baseline is not None:
                baseline_id = facts.baseline.id
                baseline_ids = tuple(item.task_id for item in facts.baseline.tasks
                    if work("task", item.task_id, ("taskPoints", "ownerId")) and account_visible(item.owner_id))
                baseline_complete = len(baseline_ids) == len(facts.baseline.tasks)
            lifecycle_visible = history and permitted(project, "sprint_history_read", "sprint", sprint.id, ("lifecycleEvents",))
            scope_visible = history and permitted(project, "sprint_history_read", "sprint", sprint.id, ("scopeEvents",))
            execution_visible = history and permitted(project, "sprint_history_read", "sprint", sprint.id, ("executionEvents",))
            lifecycle = tuple(event.id for event in facts.lifecycle_events if lifecycle_visible and event.id is not None
                              and account_visible(event.actor_id))
            scope_events = tuple(event.id for event in facts.scope_events if scope_visible and event.id is not None
                and account_visible(event.actor_id)
                and (event.story_id is None or work("story", event.story_id, ()))
                and (event.task_id is None or work("task", event.task_id, ("taskPoints",))))
            executions = tuple(event.id for event in facts.execution_events if execution_visible and event.id is not None
                and account_visible(event.actor_id)
                and work("task", event.task_id, ("completed", "completionPercentage", "workflowStatus")))
            events_complete = (lifecycle_visible and scope_visible and execution_visible
                and len(lifecycle) == len(facts.lifecycle_events) and len(scope_events) == len(facts.scope_events)
                and len(executions) == len(facts.execution_events))
            if not baseline_complete or not events_complete:
                complete = False
            authorized.append(AuthorizedReportingSprintEvidence(
                sprint_id=sprint.id, project_id=sprint.project_id, team_id=sprint.team_id,
                baseline_id=baseline_id, baseline_task_ids=baseline_ids, baseline_complete=baseline_complete,
                lifecycle_event_ids=lifecycle, scope_event_ids=scope_events,
                task_execution_event_ids=executions, events_complete=events_complete))
        return tuple(authorized), complete

    def _read_authorized_evidence(
        self,
        session: Session,
        selection: AcceptedDeliveryReportSelectionBrowserValue,
        authorized_sprints: tuple[AuthorizedReportingSprintEvidence, ...],
    ) -> tuple[ReportingEvidenceReadScope, ReportingEvidenceSnapshot]:
        """Read only same-transaction allowlists established by the caller.

        Candidate membership is not disclosure authority. The caller must first
        authorize each Sprint, baseline, Task and event in these allowlists.
        """
        try:
            candidates = self._sprint_planning.readReportingMemberships(
                session, selection=selection
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=503, detail="Report membership unavailable"
            ) from exc
        candidate_sprints = {sprint.id: sprint for sprint in candidates.sprints}
        seen: set[str] = set()
        for allowed in authorized_sprints:
            sprint = candidate_sprints.get(allowed.sprint_id)
            if (
                allowed.sprint_id in seen
                or sprint is None
                or sprint.project_id != allowed.project_id
                or sprint.team_id != allowed.team_id
            ):
                raise HTTPException(
                    status_code=503, detail="Invalid report evidence scope"
                )
            seen.add(allowed.sprint_id)

        cutoff = selection["cutoff"]
        cutoff_utc: datetime | None = None
        if cutoff is not None and cutoff["kind"] == "utcTime":
            cutoff_utc = datetime.fromisoformat(_utc_time(cutoff["utcTime"]))
            cutoff_utc = cutoff_utc.astimezone(timezone.utc)
        elif cutoff is not None and cutoff["kind"] == "recordedEvent":
            try:
                cutoff_utc = self._delivery_evidence.resolveRecordedEventCutoff(
                    session, selection=selection, authorized_sprints=authorized_sprints
                )
            except ValueError as exc:
                if str(exc) in (
                    "Recorded event is absent from authorized evidence",
                    "Ambiguous recorded event ID",
                ):
                    raise _invalid_selection() from exc
                raise HTTPException(
                    status_code=503, detail="Report evidence unavailable"
                ) from exc
            preliminary_scope = ReportingEvidenceReadScope(
                selection=selection,
                authorized_sprints=authorized_sprints,
                cutoff_utc=cutoff_utc,
            )
            try:
                bounded_candidates = self._sprint_planning.readReportingMemberships(
                    session, selection=selection, cutoff_scope=preliminary_scope
                )
            except ValueError as exc:
                raise HTTPException(
                    status_code=503, detail="Report membership unavailable"
                ) from exc
            bounded_ids = {sprint.id for sprint in bounded_candidates.sprints}
            authorized_sprints = tuple(
                sprint for sprint in authorized_sprints if sprint.sprint_id in bounded_ids
            )

        scope = ReportingEvidenceReadScope(
            selection=selection,
            authorized_sprints=authorized_sprints,
            cutoff_utc=cutoff_utc,
        )
        try:
            snapshot = self._delivery_evidence.readReportingEvidence(session, scope)
        except ValueError as exc:
            if str(exc) in (
                "Recorded event is absent from authorized evidence",
                "Ambiguous recorded event ID",
            ):
                raise _invalid_selection() from exc
            raise HTTPException(
                status_code=503, detail="Report evidence unavailable"
            ) from exc
        return scope, snapshot

    def _export_projection(
        self, session: Session, selection: AcceptedDeliveryReportSelectionBrowserValue,
        candidates: ReportMembershipRead, decisions: Sequence[ScopedAccessDecisionServerValue],
    ) -> tuple[dict[str, JsonValue] | None, dict[str, JsonValue] | None]:
        """Project export authority separately from the readable report.

        The revision evidence comes from Project records, independently of the
        control projections. Both are read in the report's transaction.
        """
        actor, workspace = selection["actorId"], selection["workspaceId"]

        def allowed(action: str, kind: str, target: str, fields: tuple[str | None, ...],
                    relationship: str | None = None) -> bool:
            return all(any(d.action == action and d.resource_kind == kind and d.resource_id == target
                           and d.field == field and d.relationship == relationship
                           and d.decision == AccessDecisionServerCategory.ALLOWED and not d.restrictions
                           for d in decisions) for field in fields)

        sprints = candidates.sprints
        project_ids = {s.project_id for s in sprints
                       if allowed("team_read", "team", s.team_id, (None, "id"))}
        if selection["projectId"] is not None:
            project_ids.add(selection["projectId"])
        project_ids = {project_id for project_id in project_ids
                       if allowed("project_read", "project", project_id, (None, "id"))
                       and allowed("project_read", "project", project_id, (None,), "team")
                       and allowed("report_read", "project", project_id, (None,))}
        if not project_ids:
            return None, None

        participation = self._persistence.participants["participation"]
        if not isinstance(participation, ProjectAndTeamParticipationDataAccessManager):
            return None, None
        revisions: dict[str, int] = {}
        controls = []
        try:
            for project_id in sorted(project_ids):
                facts = participation.reads(session, workspace_id=workspace, project_id=project_id)
                projects = (*facts.projects, *facts.unassociated_projects)
                if len(projects) != 1 or type(projects[0].revision) is not int or not 0 <= projects[0].revision <= (1 << 53) - 1:
                    return None, None
                revisions[f"project:{project_id}"] = projects[0].revision
                controls.append(self._authorization.projectControl(
                    session, scope=SecurityResourceScopeServerValue(workspace, "project", project_id),
                    principal_id=actor, action="report_export", resource_kind="project",
                    resource_id=project_id, resource_revision=projects[0].revision,
                ).model_dump())
        except ValueError:
            return None, None

        # A workspace-wide artifact requires export authority for every Project
        # contributing to the selection. Keep an actual Project control as the
        # representative while reflecting any denied or unavailable decision.
        access = dict(controls[0])
        states = {control["decision"] for control in controls}
        access["decision"] = "denied" if "denied" in states else "unavailable" if "unavailable" in states else "allowed"
        decision_revisions = {f"project:{control['resourceId']}": control["resourceRevision"] for control in controls}
        return (
            {"selection": cast(JsonValue, dict(selection)), "access": cast(JsonValue, access),
             "revisionBasis": cast(JsonValue, decision_revisions)},
            {"selection": cast(JsonValue, dict(selection)), "revisions": cast(JsonValue, revisions)},
        )

    async def _read_dataset(
        self,
        context: AdmittedRequestContext,
        workspace_id: str,
        raw: dict[str, JsonValue],
        selection: AcceptedDeliveryReportSelectionBrowserValue,
        contributor: dict[str, JsonValue] | None,
        *,
        export: bool,
    ) -> dict[str, JsonValue]:
        def read(session: Session) -> dict[str, JsonValue]:
            state = self._authorization._current_workspace_session(session, context, workspace_id)
            if state != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(403 if state == AccessDecisionServerCategory.DENIED else 503, "Report session unavailable")
            decisions = self._report_decisions(
                session,
                context.account_id,
                workspace_id,
                selection,
                export=export,
            )
            return self.buildReport(
                session,
                context.account_id,
                workspace_id,
                raw,
                contributor,
                decisions,
            )

        return await run_in_threadpool(self._persistence.runReadOnly, read)

    async def query(self, request: Request) -> JSONResponse:
        return await self.readReport(request)

    async def readReport(self, request: Request) -> JSONResponse:
        context, workspace_id, raw, selection, contributor = await self._prepare(request)
        dataset = await self._read_dataset(
            context, workspace_id, raw, selection, contributor, export=False
        )
        return JSONResponse(content=dataset)

    def reconstructMetrics(
        self,
        selection: Mapping[str, JsonValue],
        evidence: Mapping[str, object],
    ) -> dict[str, JsonValue]:
        report, traces = self._reconstruct_report(selection, evidence)
        sink = evidence.get("_contribution_traces")
        if isinstance(sink, list):
            sink.extend(traces)
        return report

    def _reconstruct_report(
        self,
        selection: Mapping[str, JsonValue],
        evidence: Mapping[str, object],
    ) -> tuple[dict[str, JsonValue], tuple[_ContributionTrace, ...]]:
        """Reconstruct scoped series and retain the facts behind each point."""
        snapshot, scope, sprint_values = evidence.get("snapshot"), evidence.get("scope"), evidence.get("sprints")
        if not isinstance(snapshot, ReportingEvidenceSnapshot) or not isinstance(scope, ReportingEvidenceReadScope):
            raise HTTPException(503, "Report evidence unavailable")
        if not isinstance(sprint_values, (tuple, list)) or not all(isinstance(item, SprintPlanningLifecycleServerRecord) for item in sprint_values):
            raise HTTPException(503, "Report Sprint evidence unavailable")
        sprints = {item.id: item for item in sprint_values if isinstance(item, SprintPlanningLifecycleServerRecord)}
        if len(sprints) != len(sprint_values) or any(item.sprint_id not in sprints for item in snapshot.sprints):
            raise HTTPException(503, "Report Sprint scope unavailable")
        accepted = scope.selection
        if dict(selection) != dict(accepted):
            raise HTTPException(503, "Report evidence selection mismatch")
        selection_complete = evidence.get("selectionComplete") is True
        filters_supported = historical_report_filters_supported(accepted["fieldFilters"])
        requested_range = accepted["dateRange"]
        range_start = datetime.combine(date.fromisoformat(requested_range["startUtcDate"]), time.min, timezone.utc) if requested_range else None
        range_end_date = date.fromisoformat(requested_range["endUtcDate"]) if requested_range else None
        range_end = (datetime.combine(range_end_date + timedelta(days=1), time.min, timezone.utc)
                     if range_end_date is not None and range_end_date < date.max else datetime.max.replace(tzinfo=timezone.utc))
        now = datetime.now(timezone.utc)
        cutoff = scope.cutoff_utc.astimezone(timezone.utc) if scope.cutoff_utc is not None else now
        cutoff = min(cutoff, now)
        names = ("commitment", "completed", "velocity", "burnup", "burndown", "progressBurndown", "throughput", "cycleTime")
        units = {"commitment": "points", "completed": "points", "velocity": "points", "burnup": "points",
                 "burndown": "tasks", "progressBurndown": "%", "throughput": "tasks", "cycleTime": "days"}
        series: dict[str, list[dict[str, JsonValue]]] = {name: [] for name in names}
        traces: list[_ContributionTrace] = []
        comparison_values: dict[str, dict[str, float | None]] = {name: {} for name in (*names, "scopeEvents", "scopeAdded", "scopeRemoved")}
        recorded: list[tuple[datetime, str]] = []
        for history in snapshot.sprints:
            sprint = sprints[history.sprint_id]
            baseline = history.baseline
            starts = [item for item in history.lifecycle_events if item.previous_state == SprintLifecycleServerCategory.PLANNED
                      and item.new_state == SprintLifecycleServerCategory.ACTIVE]
            valid_start = (baseline is not None and len(starts) == 1 and starts[0].recorded_at_utc <= baseline.captured_at_utc)
            end_of_sprint = (datetime.combine(sprint.end_date + timedelta(days=1), time.min, timezone.utc)
                             if sprint.end_date < date.max else datetime.max.replace(tzinfo=timezone.utc))
            ends = [item.recorded_at_utc.astimezone(timezone.utc) for item in history.lifecycle_events
                    if item.new_state in (SprintLifecycleServerCategory.COMPLETED, SprintLifecycleServerCategory.CANCELLED)]
            report_end = min(cutoff, range_end, end_of_sprint, min(ends) if ends else cutoff)
            scheduled_start = datetime.combine(sprint.start_date, time.min, timezone.utc)
            history_start = baseline.captured_at_utc.astimezone(timezone.utc) if baseline is not None else scheduled_start
            visible_start = max(scheduled_start, history_start, range_start or scheduled_start)
            filtered = filters_supported and valid_start and history.baseline_complete
            baseline_good = filtered and baseline is not None and all(_finite_number(task.story_points) and task.story_points >= 0 for task in baseline.tasks)
            if baseline_good and baseline is not None:
                amount = sum(task.story_points for task in baseline.tasks)
                baseline_sum: float | None = amount if math.isfinite(amount) else None
            else:
                baseline_sum = None
            commitment_sample = _report_sample(sprint.id, visible_start if visible_start <= report_end else None,
                                               baseline_sum if visible_start <= report_end else None,
                                               baseline_good)
            series["commitment"].append(commitment_sample)
            if baseline_sum is not None and baseline is not None and commitment_sample["available"] is True:
                traces.append(_ContributionTrace("commitment", sprint.id, baseline_sum,
                    visible_start, None, tuple(_TaskContribution(task.task_id, float(task.story_points), None,
                        baseline.captured_at_utc) for task in baseline.tasks), baseline_good))
            comparison_values["commitment"][sprint.id] = baseline_sum if visible_start <= report_end else None
            for event in history.events():
                stamp = event.recorded_at_utc.astimezone(timezone.utc)
                if (filters_supported and event.id is not None and stamp <= report_end and stamp < range_end and stamp < end_of_sprint
                    and (range_start is None or stamp >= range_start)):
                    recorded.append((stamp, event.id))
            state: dict[str, _ReportTaskState] = {}
            if baseline is not None:
                state = {task.task_id: _ReportTaskState(task.story_points, changed_at=baseline.captured_at_utc)
                         for task in baseline.tasks}
            consistent = bool(baseline_good and baseline is not None and len(state) == len(baseline.tasks) and history.events_complete)
            if baseline is not None:
                # Earlier recorded execution is a valid input to the baseline state;
                # a missing initial state is never presumed to be zero or incomplete.
                previous_time: dict[str, datetime] = {}
                for event in sorted(history.execution_events, key=evidence_event_order_key):
                    if event.recorded_at_utc >= baseline.captured_at_utc:
                        continue
                    task = state.get(event.task_id)
                    if task is None:
                        continue
                    recorded_at = event.recorded_at_utc.astimezone(timezone.utc)
                    if previous_time.get(event.task_id) == recorded_at:
                        task.completed, task.percentage, task.started_at = None, None, None
                        continue
                    previous_time[event.task_id] = recorded_at
                    task.completed, task.percentage = event.new_completed, event.new_percentage
                    task.changed_at = event.recorded_at_utc
                    if event.new_workflow_status == TaskWorkflowServerCategory.IN_PROGRESS and event.previous_workflow_status != TaskWorkflowServerCategory.IN_PROGRESS:
                        task.started_at = event.recorded_at_utc.astimezone(timezone.utc)
                    elif event.new_workflow_status == TaskWorkflowServerCategory.DONE:
                        task.started_at = None
                # When no earlier state was recorded, the first subsequent
                # execution event's previous values establish the unchanged
                # state back to Start, unless membership ended first.
                for baseline_task_id, task in state.items():
                    if task.completed is not None and task.percentage is not None:
                        continue
                    later = sorted((event for event in history.execution_events
                        if event.task_id == baseline_task_id and event.recorded_at_utc > baseline.captured_at_utc
                        and event.recorded_at_utc <= report_end and event.recorded_at_utc < end_of_sprint), key=evidence_event_order_key)
                    removals = [event.recorded_at_utc for event in history.scope_events
                        if event.task_id == baseline_task_id and event.event_kind == "task_removed"
                        and event.recorded_at_utc > baseline.captured_at_utc]
                    if later and (not removals or later[0].recorded_at_utc < min(removals)):
                        first_execution = later[0]
                        task.changed_at = None
                        if task.completed is None:
                            task.completed = first_execution.previous_completed
                        if task.percentage is None:
                            task.percentage = first_execution.previous_percentage
            if any(task.percentage is not None and (not _finite_number(task.percentage) or not 0 <= task.percentage <= 100
                    or (task.completed is not None and task.completed != (task.percentage == 100))) for task in state.values()):
                consistent = False
            event_candidates: list[SprintScopeChangeEvidenceServerRecord | TaskExecutionEvidenceServerRecord] = [*history.scope_events, *history.execution_events]
            events = sorted(event_candidates, key=evidence_event_order_key)
            if baseline is None:
                events = []
            else:
                events = [event for event in events if event.recorded_at_utc >= baseline.captured_at_utc
                          and event.recorded_at_utc <= report_end and event.recorded_at_utc < range_end
                          and event.recorded_at_utc < end_of_sprint]
                if any(event.recorded_at_utc == baseline.captured_at_utc for event in events):
                    consistent = False
            completed_once: set[str] = set()
            completion_events: list[tuple[datetime, str, float | None]] = []
            velocity_tasks: dict[str, _TaskContribution] = {}
            velocity = 0.0
            velocity_known = True
            cycles: list[float] = []
            cycle_unknown = False
            scope_count = 0
            scope_added = 0
            scope_removed = 0
            curve_names = ("completed", "velocity", "burnup", "burndown", "progressBurndown", "cycleTime")
            def emit(stamp: datetime) -> None:
                completion_known = consistent and all(task.completed is not None for task in state.values())
                completed_points_known = completion_known and all(task.points is not None and _finite_number(task.points)
                    and task.points >= 0 for task in state.values() if task.completed)
                percentage_ok = consistent and all(task.percentage is not None and _finite_number(task.percentage) and 0 <= task.percentage <= 100 for task in state.values())
                done_points = sum(cast(float, task.points) for task in state.values() if task.completed) if completed_points_known else None
                remaining = float(sum(task.completed is False for task in state.values())) if completion_known else None
                progress = (sum(100 - cast(float, task.percentage) for task in state.values()) / len(state)
                            if percentage_ok and state else None)
                values: dict[str, float | None] = {"completed": done_points, "burnup": done_points,
                    "burndown": remaining, "progressBurndown": progress,
                    "velocity": velocity if consistent and velocity_known else None,
                    "cycleTime": sum(cycles) / len(cycles) if consistent and cycles and not cycle_unknown else None}
                for name in curve_names:
                    value = values[name]
                    if value is not None and not math.isfinite(value):
                        value = None
                    sample = _report_sample(sprint.id, stamp, value, consistent and (name != "cycleTime" or not cycle_unknown))
                    series[name].append(sample)
                    comparison_values[name][sprint.id] = value
                    if value is not None and name in ("burnup", "burndown", "progressBurndown", "velocity"):
                        if name == "velocity":
                            contributions = tuple(velocity_tasks.values())
                        else:
                            contributions = tuple(_TaskContribution(task_id, task.points, task.percentage, task.changed_at)
                                for task_id, task in state.items()
                                if name == "progressBurndown" or (name == "burnup" and task.completed is True)
                                or (name == "burndown" and task.completed is False))
                        traces.append(_ContributionTrace(name, sprint.id, value, stamp, None, contributions,
                                                         sample["complete"] is True))
            emitted_start = False
            if baseline is not None and visible_start <= report_end and visible_start <= baseline.captured_at_utc:
                emit(visible_start)
                emitted_start = True
            for index, recorded_event in enumerate(events):
                stamp = recorded_event.recorded_at_utc.astimezone(timezone.utc)
                if not emitted_start and stamp >= visible_start:
                    if stamp > visible_start:
                        emit(visible_start)
                    emitted_start = True
                if isinstance(recorded_event, SprintScopeChangeEvidenceServerRecord):
                    if stamp >= visible_start:
                        scope_count += 1
                        if recorded_event.event_kind in ("story_admitted", "task_admitted"):
                            scope_added += 1
                        elif recorded_event.event_kind in ("story_removed", "task_removed"):
                            scope_removed += 1
                    task_id = recorded_event.task_id
                    if recorded_event.event_kind == "task_admitted" and task_id is not None:
                        if task_id in state:
                            consistent = False
                        state[task_id] = _ReportTaskState(recorded_event.new_points, changed_at=stamp)
                    elif recorded_event.event_kind == "task_removed" and task_id is not None:
                        if task_id not in state:
                            consistent = False
                        state.pop(task_id, None)
                    elif recorded_event.event_kind == "task_estimate_changed" and task_id is not None:
                        task = state.get(task_id)
                        if task is None:
                            consistent = False
                        else:
                            if task.points != recorded_event.previous_points:
                                consistent = False
                            task.points = recorded_event.new_points
                            task.changed_at = stamp
                elif isinstance(recorded_event, TaskExecutionEvidenceServerRecord):
                    task = state.get(recorded_event.task_id)
                    if task is None:
                        consistent = False
                    else:
                        if ((task.completed is not None and recorded_event.previous_completed is not None and task.completed != recorded_event.previous_completed)
                            or (task.percentage is not None and recorded_event.previous_percentage is not None and task.percentage != recorded_event.previous_percentage)):
                            consistent = False
                        if recorded_event.new_workflow_status == TaskWorkflowServerCategory.IN_PROGRESS and recorded_event.previous_workflow_status != TaskWorkflowServerCategory.IN_PROGRESS:
                            task.started_at = stamp
                        prior_done = (recorded_event.previous_completed if recorded_event.previous_completed is not None
                                      else task.completed)
                        if recorded_event.new_completed is True and prior_done is None:
                            consistent = False
                        is_completion = prior_done is False and recorded_event.new_completed is True
                        if is_completion:
                            completion_events.append((stamp, recorded_event.task_id, task.points))
                            if stamp >= visible_start:
                                if task.started_at is None or stamp < task.started_at:
                                    cycle_unknown = True
                                else:
                                    cycles.append((stamp - task.started_at).total_seconds() / 86400)
                            task.started_at = None
                            if recorded_event.task_id not in completed_once:
                                completed_once.add(recorded_event.task_id)
                                velocity_tasks[recorded_event.task_id] = _TaskContribution(recorded_event.task_id, task.points,
                                    recorded_event.new_percentage, stamp)
                                if task.points is None or not _finite_number(task.points) or task.points < 0:
                                    velocity_known = False
                                else:
                                    velocity += task.points
                        if (recorded_event.new_completed is not None and recorded_event.new_percentage is not None
                                and recorded_event.new_completed != (recorded_event.new_percentage == 100)):
                            consistent = False
                        if (recorded_event.new_completed is not None and recorded_event.new_workflow_status is not None
                                and recorded_event.new_completed != (recorded_event.new_workflow_status == TaskWorkflowServerCategory.DONE)):
                            consistent = False
                        task.completed, task.percentage = recorded_event.new_completed, recorded_event.new_percentage
                        task.changed_at = stamp
                last_at_time = index + 1 == len(events) or events[index + 1].recorded_at_utc != recorded_event.recorded_at_utc
                if stamp >= visible_start and last_at_time:
                    emit(stamp)
            if not emitted_start and visible_start <= report_end:
                emit(visible_start)
            for name in curve_names:
                comparison_values[name].setdefault(sprint.id, None)
            comparison_values["scopeEvents"][sprint.id] = float(scope_count) if consistent else None
            comparison_values["scopeAdded"][sprint.id] = float(scope_added) if consistent else None
            comparison_values["scopeRemoved"][sprint.id] = float(scope_removed) if consistent else None
            # Bucket boundaries are clipped to the selected dates, the Sprint,
            # and the resolved cutoff; no bucket extends into the future.
            # A selected event or UTC cutoff is inclusive. The exclusive end
            # of its final bucket is one representable tick later, while the
            # plotted sample time remains at the cutoff itself.
            exclusive_end = report_end
            if scope.cutoff_utc is not None and report_end == cutoff and cutoff < now and cutoff < range_end and cutoff < end_of_sprint:
                exclusive_end = cutoff + timedelta(microseconds=1)
            if visible_start < exclusive_end:
                for grouping in ("daily", "weekly", "sprint"):
                    cursor = visible_start
                    while cursor < exclusive_end:
                        if grouping == "sprint":
                            end = exclusive_end
                        elif grouping == "daily":
                            end = min(exclusive_end, datetime.combine(cursor.date() + timedelta(days=1), time.min, timezone.utc))
                        else:
                            end = min(exclusive_end, datetime.combine(cursor.date() + timedelta(days=7 - cursor.weekday()), time.min, timezone.utc))
                        bucket_tasks: dict[str, _TaskContribution] = {}
                        for recorded_at, completed_id, completed_points in completion_events:
                            if cursor <= recorded_at < end:
                                bucket_tasks.setdefault(completed_id, _TaskContribution(completed_id, completed_points, 100.0, recorded_at))
                        count = len(bucket_tasks)
                        sample_time = min(end - timedelta(microseconds=1), report_end)
                        sample = _report_sample(sprint.id, sample_time, count if consistent else None, consistent)
                        sample.update({"startUtcTime": _utc_text(cursor), "endUtcTime": _utc_text(end), "grouping": grouping})
                        series["throughput"].append(sample)
                        if sample["available"] is True:
                            traces.append(_ContributionTrace("throughput", sprint.id, float(count), sample_time,
                                (cursor, end), tuple(bucket_tasks.values()), sample["complete"] is True))
                        cursor = end
            comparison_values["throughput"][sprint.id] = float(len({task_id for stamp, task_id, _points in completion_events
                if visible_start <= stamp <= report_end})) if consistent and visible_start <= report_end else None
        metrics: dict[str, JsonValue] = {}
        for name in names:
            samples = series[name]
            values = [sample.get("value") for sample in samples if sample.get("available") is True]
            last = samples[-1].get("value") if len(sprints) == 1 and samples else None
            metrics[name] = {"unit": units[name], "value": last, "available": bool(values),
                             "complete": selection_complete and bool(samples) and all(sample["complete"] is True for sample in samples),
                             "samples": cast(list[JsonValue], samples)}
        metrics["taskCompletion"] = {"unit": "%", "value": None, "available": False, "complete": False, "samples": []}
        comparison: JsonValue = None
        pair = accepted["comparisonSprintIds"]
        if pair is not None:
            comparison_rows: dict[str, JsonValue] = {}
            for name in ("commitment", "completed", "scopeEvents", "scopeAdded", "scopeRemoved", "throughput", "cycleTime"):
                first, second = comparison_values[name].get(pair[0]), comparison_values[name].get(pair[1])
                comparison_rows[name] = {"firstSprintId": pair[0], "secondSprintId": pair[1],
                    "unit": units.get(name, "events"), "firstValue": first, "secondValue": second,
                    "firstComplete": first is not None, "secondComplete": second is not None,
                    "difference": second - first if first is not None and second is not None else None,
                    "available": first is not None and second is not None, "complete": first is not None and second is not None}
            comparison = comparison_rows
        report: dict[str, JsonValue] = {"selection": cast(JsonValue, dict(accepted)), "sprintIds": [item.sprint_id for item in snapshot.sprints],
                "metrics": metrics, "comparisonValues": comparison, "contributorSelection": None,
                "contributors": None, "contributorAvailable": None, "contributorComplete": None,
                "contributorEvidenceTime": None,
                "recordedEvents": [{"eventId": event_id, "recordedAtUtc": _utc_text(stamp)} for stamp, event_id in sorted(recorded)],
                "exportDecision": None, "currentRevisionBasis": None}
        return report, tuple(traces)

    # 
    def readCurrentTaskCompletion(
        self,
        project_id: str | None,
        sprint_id: str | None,
        cutoff: Mapping[str, JsonValue] | None,
        tasks: Sequence[TaskDeliveryExecutionServerRecord] | None,
        decisions: Sequence[ScopedAccessDecisionServerValue],
        *,
        tasks_complete: bool = False,
    ) -> dict[str, JsonValue]:
        # The caller must supply a same-transaction independently authorized
        # current read, including proof that it covers the entire membership.
        if (
            project_id is None
            or sprint_id is None
            or cutoff is not None
            or tasks is None
            or not tasks_complete
        ):
            return {
                "available": False,
                "percentage": None,
                "doneCount": None,
                "totalCount": None,
                "complete": False,
            }

        if not decisions:
            raise HTTPException(status_code=503, detail="Task disclosure unavailable")
        principal_id = decisions[0].principal_id
        workspace_id = decisions[0].workspace_id
        for decision in decisions:
            if (
                decision.principal_id != principal_id
                or decision.workspace_id != workspace_id
            ):
                raise HTTPException(status_code=503, detail="Inconsistent task disclosure")
            if decision.decision == AccessDecisionServerCategory.DENIED:
                raise HTTPException(status_code=403, detail="Task disclosure denied")
            if (
                decision.decision != AccessDecisionServerCategory.ALLOWED
                or decision.restrictions
            ):
                raise HTTPException(status_code=503, detail="Task disclosure unavailable")

        def decision_allowed(kind: str, target: str, field: str | None = None,
                             relationship: str | None = None) -> bool:
            action = "sprint_read" if kind == "sprint" else "delivery_work_read"
            matches = [d for d in decisions if d.action == action and d.resource_kind == kind
                       and d.resource_id == target and d.field == field and d.relationship == relationship]
            return bool(matches) and all(d.decision == AccessDecisionServerCategory.ALLOWED and not d.restrictions for d in matches)
        if not all(decision_allowed("sprint", sprint_id, field) for field in (None, "id")):
            raise HTTPException(503, "Sprint disclosure unavailable")
        for task in tasks:
            if not all(decision_allowed("task", task.id, field) for field in
                       (None, "id", "completionPercentage", "completed", "workflowStatus")) or not decision_allowed("task", task.id, relationship="sprint"):
                raise HTTPException(503, "Task disclosure unavailable")
        if len({task.id for task in tasks}) != len(tasks):
            raise HTTPException(status_code=503, detail="Task coverage unavailable")
        percentages = [task.execution.completion_percentage for task in tasks]
        if any(
            not _finite_number(value) or value < 0 or value > 100
            for value in percentages
        ):
            raise HTTPException(status_code=503, detail="Task completion unavailable")
        if any(
            not isinstance(task.execution.completed, bool)
            or task.execution.completed
            != (task.execution.completion_percentage == 100)
            or (task.execution.workflow_status == TaskWorkflowServerCategory.DONE)
            != task.execution.completed
            for task in tasks
        ):
            raise HTTPException(status_code=503, detail="Task completion unavailable")
        return {
            "available": True,
            "percentage": sum(percentages) / len(percentages) if percentages else None,
            "doneCount": sum(task.execution.completed for task in tasks),
            "totalCount": len(tasks),
            "complete": True,
        }

    def _current_completion_metric(
        self, session: Session, selection: AcceptedDeliveryReportSelectionBrowserValue,
        sprints: Sequence[SprintPlanningLifecycleServerRecord], *, coverage_complete: bool,
    ) -> tuple[dict[str, JsonValue], tuple[_ContributionTrace, ...]]:
        """Read current, independently authorized Task state for each Sprint."""
        unavailable: dict[str, JsonValue] = {"unit": "%", "value": None, "available": False,
                                             "complete": False, "samples": []}
        if selection["projectId"] is None or selection["cutoff"] is not None or selection["fieldFilters"]:
            return unavailable, ()
        workspace_id, actor_id = selection["workspaceId"], selection["actorId"]
        samples: list[JsonValue] = []
        traces: list[_ContributionTrace] = []
        now = datetime.now(timezone.utc)
        for sprint in sprints:
            if sprint.project_id != selection["projectId"]:
                continue
            isolated = AcceptedDeliveryReportSelectionBrowserValue(
                actorId=actor_id, workspaceId=workspace_id, projectId=sprint.project_id,
                teamId=selection["teamId"], fieldFilters=selection["fieldFilters"], dateRange=selection["dateRange"],
                sprintIds=[sprint.id], comparisonSprintIds=None, cutoff=None)
            try:
                candidates = self._sprint_planning.readReportingMemberships(session, selection=isolated)
            except ValueError:
                samples.append({"sprintId": sprint.id, "utcTime": None, "value": None,
                                "available": False, "complete": False, "doneCount": None, "totalCount": None})
                continue
            scope = SecurityResourceScopeServerValue(workspace_id, "project", sprint.project_id)
            checked: list[ScopedAccessDecisionServerValue] = []
            def check(action: str, kind: str, target: str, field: str | None = None,
                      relationship: str | None = None) -> bool:
                d = self._authorization.evaluate(scope, action, session=session, principal_id=actor_id,
                    resource_kind=kind, resource_id=target, field=field, relationship=relationship)
                if (d.principal_id != actor_id or d.workspace_id != workspace_id or d.action != action
                    or d.resource_kind != kind or d.resource_id != target or d.field != field
                    or d.relationship != relationship or d.restrictions or d.decision != AccessDecisionServerCategory.ALLOWED):
                    return False
                checked.append(d)
                return True
            sprint_allowed = all(check("sprint_read", "sprint", sprint.id, field) for field in (None, "id"))
            authorized_keys: list[tuple[str, str]] = []
            for sprint_id, task_id in candidates.current_task_keys:
                if sprint_id != sprint.id:
                    continue
                allowed = all(check("delivery_work_read", "task", task_id, field)
                    for field in (None, "id", "completionPercentage", "completed", "workflowStatus"))
                allowed = check("delivery_work_read", "task", task_id, relationship="sprint") and allowed
                if allowed and sprint_allowed:
                    authorized_keys.append((sprint_id, task_id))
            proof = self._sprint_planning.readReportingMemberships(session, selection=isolated,
                authorized_current_task_keys=authorized_keys)
            task_ids = {task_id for _, task_id in proof.current_task_keys}
            current = tuple(task for task in proof.current_tasks if task.id in task_ids)
            complete = (sprint_allowed and proof.current_tasks_complete and len(current) == len(task_ids))
            result = self.readCurrentTaskCompletion(sprint.project_id, sprint.id, None,
                current if complete else None, checked, tasks_complete=complete)
            percentage, done, total = result["percentage"], result["doneCount"], result["totalCount"]
            sample: dict[str, JsonValue] = {"sprintId": sprint.id, "utcTime": _utc_text(now) if complete else None,
                "value": percentage, "available": result["available"], "complete": result["complete"],
                "doneCount": done, "totalCount": total}
            samples.append(sample)
            if complete:
                contributions = tuple(_TaskContribution(task.id, task.story_points,
                    task.execution.completion_percentage, now) for task in current)
                traces.append(_ContributionTrace("taskCompletion", sprint.id,
                    float(percentage) if isinstance(percentage, (int, float)) and not isinstance(percentage, bool) else None,
                    now, None, contributions, True))
        available = any(isinstance(sample, dict) and sample.get("available") is True for sample in samples)
        value: JsonValue = (samples[0].get("value") if len(samples) == 1 and isinstance(samples[0], dict) else None)
        return {"unit": "%", "value": value, "available": available,
                "complete": coverage_complete and bool(samples) and all(isinstance(sample, dict) and sample.get("complete") is True for sample in samples),
                "samples": samples}, tuple(traces)

    @staticmethod
    def _matching_contribution_trace(
        contributor: Mapping[str, JsonValue], traces: Sequence[_ContributionTrace],
    ) -> _ContributionTrace:
        kind, metric, sprint_id = contributor.get("kind"), contributor.get("metric"), contributor.get("sprintId")
        def stamp(value: JsonValue) -> datetime:
            return datetime.fromisoformat(_utc_time(value)).astimezone(timezone.utc)
        matches: list[_ContributionTrace] = []
        for trace in traces:
            if trace.metric != metric or trace.sprint_id != sprint_id:
                continue
            if kind == "taskCompletion":
                matches.append(trace)
            elif kind == "commitment" and _finite_number(contributor.get("value")) and trace.value == contributor.get("value"):
                matches.append(trace)
            elif kind == "point" and trace.timestamp is not None and _finite_number(contributor.get("value")):
                if trace.value == contributor.get("value") and trace.timestamp == stamp(contributor.get("utcTime")):
                    matches.append(trace)
            elif kind == "throughputBucket" and trace.interval is not None and _finite_number(contributor.get("value")):
                requested_start = stamp(contributor.get("startUtcTime"))
                requested_end = stamp(contributor.get("endUtcTime"))
                if requested_start == trace.interval[0] and requested_start < requested_end <= trace.interval[1]:
                    # A live bucket may have grown since the chart was read.
                    # Re-evaluate the exact original interval from the same
                    # authorized completion evidence, without widening it.
                    tasks = tuple(item for item in trace.tasks if item.evidence_time is not None
                                  and requested_start <= item.evidence_time < requested_end)
                    if float(len(tasks)) == contributor.get("value"):
                        matches.append(_ContributionTrace(trace.metric, trace.sprint_id, float(len(tasks)),
                            requested_end - timedelta(microseconds=1), (requested_start, requested_end), tasks, trace.complete))
        if not matches:
            raise HTTPException(409, "Report point or bucket no longer matches")
        # Different grouping labels can describe the same interval. They must
        # identify the same contributing evidence, not just the same count.
        first = matches[0]
        if any(item.tasks != first.tasks or item.complete != first.complete for item in matches[1:]):
            raise HTTPException(503, "Report contributor evidence is ambiguous")
        return first

    def _project_contributor_tasks(
        self, session: Session, selection: AcceptedDeliveryReportSelectionBrowserValue,
        sprint: SprintPlanningLifecycleServerRecord, trace: _ContributionTrace,
    ) -> tuple[list[dict[str, JsonValue]], tuple[ScopedAccessDecisionServerValue, ...],
               tuple[TaskDeliveryExecutionServerRecord, ...], bool, str]:
        actor_id, workspace_id = selection["actorId"], selection["workspaceId"]
        project_scope = SecurityResourceScopeServerValue(workspace_id, "project", sprint.project_id)
        workspace_scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
        product = self._persistence.participants["product"]
        participation = self._persistence.participants["participation"]
        if not isinstance(product, ProductHierarchyAndOwnershipDataAccessManager) or not isinstance(participation, ProjectAndTeamParticipationDataAccessManager):
            raise HTTPException(503, "Contributor persistence unavailable")
        facts = participation.reads(session, workspace_id=workspace_id, project_id=sprint.project_id)
        if len(facts.projects) != 1:
            raise HTTPException(503, "Contributor Product association unavailable")
        product_id = facts.projects[0].product_id
        rows: list[dict[str, JsonValue]] = []
        proofs: list[ScopedAccessDecisionServerValue] = []
        current: list[TaskDeliveryExecutionServerRecord] = []
        def permitted(scope: SecurityResourceScopeServerValue, action: str, kind: str, target: str,
                      field: str | None = None, relationship: str | None = None) -> bool:
            d = self._authorization.evaluate(scope, action, session=session, principal_id=actor_id,
                resource_kind=kind, resource_id=target, field=field, relationship=relationship)
            if (d.principal_id != actor_id or d.workspace_id != workspace_id or d.action != action
                or d.resource_kind != kind or d.resource_id != target or d.field != field
                or d.relationship != relationship or d.restrictions or d.decision != AccessDecisionServerCategory.ALLOWED):
                return False
            proofs.append(d)
            return True
        for item in sorted(trace.tasks, key=lambda value: value.task_id):
            task: TaskDeliveryExecutionServerRecord | None = None
            access_scope = project_scope
            action, relation = "delivery_work_read", "sprint"
            delivery_allowed = all(permitted(project_scope, action, "task", item.task_id, field) for field in (None, "id", "revision"))
            delivery_allowed = permitted(project_scope, action, "task", item.task_id, relationship="sprint") and delivery_allowed
            if delivery_allowed:
                delivery_task = product.readInspectionObject(session, workspace_id=workspace_id, object_type="task",
                    object_id=item.task_id, product_id=None, project_id=sprint.project_id, sprint_id=sprint.id)
                if isinstance(delivery_task, TaskDeliveryExecutionServerRecord):
                    task = delivery_task
            if task is None:
                access_scope = SecurityResourceScopeServerValue(workspace_id, "item", item.task_id)
                action, relation = "product_read", "product"
                try:
                    item_facts = product.readSecurityItemRelationships(session, workspace_id=workspace_id, item_id=item.task_id)
                except ValueError:
                    continue
                if item_facts.kind != "task" or item_facts.product_id != product_id:
                    continue
                product_allowed = all(permitted(workspace_scope, "product_read", "product", product_id, field) for field in (None, "id"))
                product_allowed = all(permitted(access_scope, action, "task", item.task_id, field)
                                      for field in (None, "id", "revision")) and product_allowed
                product_allowed = permitted(access_scope, action, "task", item.task_id, relationship="product") and product_allowed
                if not product_allowed:
                    continue
                product_task = product.readInspectionObject(session, workspace_id=workspace_id, object_type="task",
                    object_id=item.task_id, product_id=product_id, project_id=None, sprint_id=None)
                if not isinstance(product_task, TaskDeliveryExecutionServerRecord):
                    continue
                task = product_task
            if type(task.revision) is not int or not 0 <= task.revision <= (1 << 53) - 1:
                continue
            points_allowed = permitted(access_scope, action, "task", item.task_id, "taskPoints")
            percentage_allowed = permitted(access_scope, action, "task", item.task_id, "completionPercentage")
            if trace.metric in ("commitment", "burnup", "velocity") and not points_allowed:
                continue
            if trace.metric in ("progressBurndown", "taskCompletion") and not percentage_allowed:
                continue
            context: dict[str, JsonValue] = ({"kind": "delivery", "projectId": sprint.project_id, "sprintId": sprint.id}
                if relation == "sprint" else {"kind": "product", "productId": product_id})
            row: dict[str, JsonValue] = {"id": task.id, "objectType": "task", "revision": task.revision,
                                        "context": context, "complete": True}
            if permitted(access_scope, action, "task", task.id, "title"):
                row["label"] = task.title
            if points_allowed and _finite_number(item.points) and item.points >= 0:
                row["points"] = item.points
            if percentage_allowed and _finite_number(item.percentage) and 0 <= item.percentage <= 100:
                row["percentage"] = item.percentage
            if item.evidence_time is not None:
                row["evidenceTime"] = _utc_text(item.evidence_time)
            rows.append(row)
            current.append(task)
        return rows, tuple(proofs), tuple(current), trace.complete and len(rows) == len(trace.tasks), product_id

    def buildContributors(
        self,
        selection: Mapping[str, JsonValue],
        contributor: Mapping[str, JsonValue],
        evidence: Mapping[str, object],
        current_tasks: Sequence[TaskDeliveryExecutionServerRecord] | None,
        decisions: Sequence[ScopedAccessDecisionServerValue],
    ) -> dict[str, JsonValue]:
        scope, report, traces = evidence.get("scope"), evidence.get("report"), evidence.get("traces")
        rows, projected_complete = evidence.get("rows"), evidence.get("projectedComplete")
        if not isinstance(scope, ReportingEvidenceReadScope) or dict(selection) != dict(scope.selection):
            raise HTTPException(503, "Contributor selection scope unavailable")
        bound = _bind_contributor({"contributor": dict(contributor)}, scope.selection)
        if bound is None or bound != dict(contributor):
            raise _invalid_selection()
        if not isinstance(report, dict) or not isinstance(traces, tuple) or not all(isinstance(t, _ContributionTrace) for t in traces):
            raise HTTPException(503, "Contributor evidence unavailable")
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows) or not isinstance(projected_complete, bool):
            raise HTTPException(503, "Contributor projection unavailable")
        trace = self._matching_contribution_trace(contributor, cast(tuple[_ContributionTrace, ...], traces))
        sprint = evidence.get("sprint")
        report_sprints, report_metrics = report.get("sprintIds"), report.get("metrics")
        if (report.get("selection") != dict(scope.selection) or not isinstance(sprint, SprintPlanningLifecycleServerRecord)
                or sprint.id != trace.sprint_id or sprint.workspace_id != scope.selection["workspaceId"]
                or (scope.selection["projectId"] is not None and sprint.project_id != scope.selection["projectId"])
                or not isinstance(report_sprints, list) or trace.sprint_id not in report_sprints
                or not isinstance(report_metrics, dict)):
            raise HTTPException(409, "Contributor Sprint no longer matches")
        metric = report_metrics.get(trace.metric)
        if not isinstance(metric, dict) or not isinstance(metric.get("samples"), list):
            raise HTTPException(409, "Contributor metric no longer matches")
        def sample_matches(sample: object) -> bool:
            if not isinstance(sample, dict) or sample.get("sprintId") != trace.sprint_id or sample.get("available") is not True:
                return False
            if contributor.get("kind") == "throughputBucket":
                end_value = sample.get("endUtcTime")
                return (trace.interval is not None and sample.get("startUtcTime") == _utc_text(trace.interval[0])
                        and isinstance(end_value, str) and datetime.fromisoformat(_utc_time(end_value)).astimezone(timezone.utc) >= trace.interval[1])
            if sample.get("value") != trace.value:
                return False
            if contributor.get("kind") == "point":
                return trace.timestamp is not None and sample.get("utcTime") == _utc_text(trace.timestamp)
            return True
        if not any(sample_matches(sample) for sample in metric["samples"]):
            raise HTTPException(409, "Contributor point or bucket no longer matches")
        if contributor.get("kind") == "taskCompletion" and (scope.selection["projectId"] is None or scope.selection["cutoff"] is not None):
            raise HTTPException(422, "Current Task completion requires a live Project")
        if any(d.principal_id != scope.selection["actorId"] or d.workspace_id != scope.selection["workspaceId"]
               or d.decision != AccessDecisionServerCategory.ALLOWED or d.restrictions for d in decisions):
            raise HTTPException(503, "Contributor disclosure unavailable")
        source_tasks = {item.task_id: item for item in trace.tasks}
        permitted_ids = set(source_tasks)
        canonical_tasks = {item.id: item for item in current_tasks or ()}
        ids: set[str] = set()
        for row in rows:
            task_id = row.get("id")
            if not isinstance(task_id, str) or task_id not in permitted_ids or task_id in ids:
                raise HTTPException(503, "Contributor identity unavailable")
            context = row.get("context")
            if row.get("objectType") != "task" or row.get("complete") is not True or not isinstance(context, dict):
                raise HTTPException(503, "Contributor context unavailable")
            if context.get("kind") == "delivery" and context.get("projectId") == sprint.project_id and context.get("sprintId") == sprint.id:
                action, relationship = "delivery_work_read", "sprint"
            elif context.get("kind") == "product" and isinstance(evidence.get("productId"), str) and context.get("productId") == evidence.get("productId"):
                action, relationship = "product_read", "product"
                if not all(any(d.action == "product_read" and d.resource_kind == "product"
                    and d.resource_id == context.get("productId") and d.field == field and d.relationship is None
                    for d in decisions) for field in (None, "id")):
                    raise HTTPException(503, "Contributor Product disclosure unavailable")
            else:
                raise HTTPException(503, "Contributor context unavailable")
            for field in (None, "id", "revision"):
                if not any(d.action == action and d.resource_kind == "task" and d.resource_id == task_id
                           and d.field == field and d.relationship is None for d in decisions):
                    raise HTTPException(503, "Contributor field disclosure unavailable")
            if not any(d.action == action and d.resource_kind == "task" and d.resource_id == task_id
                       and d.field is None and d.relationship == relationship for d in decisions):
                raise HTTPException(503, "Contributor relationship unavailable")
            for key, field in (("label", "title"), ("points", "taskPoints"), ("percentage", "completionPercentage")):
                if key in row and not any(d.action == action and d.resource_kind == "task"
                        and d.resource_id == task_id and d.field == field and d.relationship is None for d in decisions):
                    raise HTTPException(503, "Contributor field disclosure unavailable")
            canonical, source = canonical_tasks.get(task_id), source_tasks[task_id]
            if (canonical is None or row.get("revision") != canonical.revision
                    or ("label" in row and row["label"] != canonical.title)
                    or ("points" in row and row["points"] != source.points)
                    or ("percentage" in row and row["percentage"] != source.percentage)
                    or ("evidenceTime" in row and (source.evidence_time is None
                        or row["evidenceTime"] != _utc_text(source.evidence_time)))):
                raise HTTPException(503, "Contributor values do not match their evidence")
            ids.add(task_id)
        if contributor.get("kind") == "taskCompletion" and (
                current_tasks is None or {task.id for task in current_tasks} != ids):
            raise HTTPException(503, "Current contributor coverage unavailable")
        return {"contributorSelection": dict(contributor), "contributors": cast(list[JsonValue], rows),
                "contributorAvailable": True,
                "contributorComplete": trace.complete and projected_complete and len(ids) == len(permitted_ids),
                "contributorEvidenceTime": _utc_text(trace.timestamp) if trace.timestamp is not None else None}

    async def export(self, request: Request) -> Response:
        return await self.exportReport(request)

    async def exportReport(self, request: Request) -> Response:
        context, workspace_id, raw, selection, contributor = await self._prepare(request)
        dataset = await self._read_dataset(
            context, workspace_id, raw, selection, contributor, export=True
        )
        return self.serializeReport(dataset)

    def buildReportDataset(
        self,
        session: Session,
        actor_id: str,
        workspace_id: str,
        selection: Mapping[str, JsonValue],
        decisions: Sequence[ScopedAccessDecisionServerValue],
    ) -> dict[str, JsonValue]:
        return self.buildReport(
            session, actor_id, workspace_id, selection, None, decisions
        )

    # 
    def serializeReport(self, dataset: Mapping[str, JsonValue]) -> Response:
        content = json.dumps(
            dict(dataset), ensure_ascii=False, allow_nan=False
        ).encode("utf-8")
        return Response(
            content=content,
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="delivery-report.json"'},
        )

    async def handleReport(self, request: Request) -> Response:
        if request.url.path.endswith("/reports/delivery/query"):
            return await self.readReport(request)
        if request.url.path.endswith("/reports/delivery/export"):
            return await self.exportReport(request)
        raise HTTPException(status_code=404, detail="Report route not found")

    def buildReport(
        self,
        session: Session,
        actor_id: str,
        workspace_id: str,
        selection: Mapping[str, JsonValue],
        contributor: Mapping[str, JsonValue] | None,
        decisions: Sequence[ScopedAccessDecisionServerValue],
    ) -> dict[str, JsonValue]:
        accepted = _bind_selection(selection, actor_id, workspace_id)
        roots = tuple(d for d in decisions if d.action == "workspace_discover" and d.resource_kind == "workspace"
                      and d.resource_id == workspace_id and d.field is None and d.relationship is None)
        _require_decisions(roots, actor_id, workspace_id)
        if any(d.principal_id != actor_id or d.workspace_id != workspace_id for d in decisions):
            raise HTTPException(503, "Inconsistent report authorization")
        current_decisions = self._report_decisions(session, actor_id, workspace_id, accepted, export=False)
        allowed, selection_complete = self._report_evidence_allowlists(session, accepted)
        scope, snapshot = self._read_authorized_evidence(session, accepted, allowed)
        candidates = self._sprint_planning.readReportingMemberships(
            session, selection=accepted, cutoff_scope=scope if accepted["cutoff"] is not None
            and accepted["cutoff"]["kind"] == "recordedEvent" else None)
        selection_complete = selection_complete and candidates.requested_sprints_complete
        permitted_ids = {item.sprint_id for item in snapshot.sprints}
        sprints = tuple(item for item in candidates.sprints if item.id in permitted_ids)
        traces: list[_ContributionTrace] = []
        report = self.reconstructMetrics(cast(Mapping[str, JsonValue], accepted), {"scope": scope, "snapshot": snapshot,
            "sprints": sprints, "selectionComplete": selection_complete, "decisions": current_decisions,
            "_contribution_traces": traces})
        coverage_complete = candidates.requested_sprints_complete and {item.id for item in candidates.sprints} == permitted_ids
        current_metric, current_traces = self._current_completion_metric(session, accepted, sprints,
                                                                        coverage_complete=coverage_complete)
        metric_values = report["metrics"]
        if not isinstance(metric_values, dict):
            raise HTTPException(503, "Report metric projection unavailable")
        metric_values["taskCompletion"] = current_metric
        all_traces = (*traces, *current_traces)
        if contributor is not None:
            trace = self._matching_contribution_trace(contributor, all_traces)
            sprint = next((item for item in sprints if item.id == trace.sprint_id), None)
            if sprint is None:
                raise HTTPException(409, "Contributor Sprint no longer matches")
            rows, proofs, current_tasks, complete, product_id = self._project_contributor_tasks(session, accepted, sprint, trace)
            result = self.buildContributors(cast(Mapping[str, JsonValue], accepted), contributor,
                {"scope": scope, "report": report, "traces": all_traces, "rows": rows,
                 "projectedComplete": complete, "sprint": sprint, "productId": product_id},
                current_tasks, proofs)
            report.update(result)
        else:
            # Recorded-event resolution can narrow evidence after the initial
            # discovery. Export checks authority against that original scope.
            export_candidates = (self._sprint_planning.readReportingMemberships(session, selection=accepted)
                                 if accepted["cutoff"] is not None and accepted["cutoff"]["kind"] == "recordedEvent"
                                 else candidates)
            decision, revision_basis = self._export_projection(session, accepted, export_candidates, current_decisions)
            report["exportDecision"] = decision
            report["currentRevisionBasis"] = revision_basis
        return report

    async def buildArtifactResponse(self, request: Request) -> Response:
        return await self.exportReport(request)


# 
