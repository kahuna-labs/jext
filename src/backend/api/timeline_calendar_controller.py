from __future__ import annotations

import binascii
import math
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import date

from fastapi import HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.contracts.json_values import JsonValue
from backend.domain.categories import AccessDecisionServerCategory
from backend.domain.participation import ProjectDeliveryAssociationServerRecord
from backend.domain.product import StoryPlanningIntentServerRecord, TaskDeliveryExecutionServerRecord
from backend.persistence.product_hierarchy_and_ownership_data_access_manager import ProductHierarchyAndOwnershipDataAccessManager
from sqlalchemy.exc import NoResultFound
from backend.domain.security import (
    ScopedAccessDecisionServerValue,
    SecurityResourceScopeServerValue,
)
from backend.domain.sprint import SprintPlanningLifecycleServerRecord
from backend.persistence.sql_alchemy_persistence_boundary import (
    SqlAlchemyPersistenceBoundary,
)
from backend.persistence.sprint_planning_and_delivery_execution_data_access_manager import (
    SprintDetailPage,
    SprintPlanningAndDeliveryExecutionDataAccessManager,
    TimelinePage,
)
from backend.services.authorization_decision_producer import (
    AuthorizationDecisionProducer,
)

__all__ = ["TimelineCalendarController"]


def _path_parameter(request: Request, name: str) -> str:
    value = request.path_params.get(name)
    if not isinstance(value, str) or not value or value != value.strip():
        raise HTTPException(status_code=400, detail="Invalid Timeline path")
    return value


def _query_parameters(
    request: Request, *, calendar: bool
) -> tuple[date | None, date | None, int, str | None]:
    query = request.query_params
    allowed = {"pageSize", "continuation"}
    if calendar:
        allowed.update(("startDate", "endDate"))
    if set(query.keys()) - allowed or any(
        len(query.getlist(key)) != 1 for key in query.keys()
    ):
        raise HTTPException(status_code=422, detail="Invalid Timeline query")

    size = query.get("pageSize")
    try:
        if size is not None and (not size.isascii() or not size.isdecimal()):
            raise ValueError
        page_size = 50 if size is None else int(size)
        # The repository requests one additional row in a SQLite LIMIT.
        if page_size < 1 or page_size >= sys.maxsize:
            raise ValueError
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Invalid Timeline page size") from exc

    continuation = query.get("continuation")
    if continuation is not None and (
        not continuation or continuation != continuation.strip()
    ):
        raise HTTPException(status_code=422, detail="Invalid Timeline continuation")

    if not calendar:
        return None, None, page_size, continuation

    try:
        start_text, end_text = query["startDate"], query["endDate"]
        start_date, end_date = date.fromisoformat(start_text), date.fromisoformat(end_text)
        if (
            start_date.isoformat() != start_text
            or end_date.isoformat() != end_text
            or start_date > end_date
        ):
            raise ValueError
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Invalid Timeline interval") from exc
    return start_date, end_date, page_size, continuation


class TimelineCalendarController:
    def __init__(
        self,
        persistence: SqlAlchemyPersistenceBoundary,
        protected_request: FastApiProtectedRequestDependency,
        authorization: AuthorizationDecisionProducer,
    ) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._authorization = authorization
        # Repository cursors and their scoped wrappers must use the same
        # process-lifetime manager on every page of a request sequence.
        self._sprints = SprintPlanningAndDeliveryExecutionDataAccessManager()

    @staticmethod
    def _calendar_cursor_scope(
        context: AdmittedRequestContext,
        workspace_id: str,
        start_date: date,
        end_date: date,
        project_id: str | None,
    ) -> tuple[str | None, ...]:
        if context.workspace_id != workspace_id:
            raise ValueError("Timeline cursor workspace does not match admission")
        return (
            "timeline-calendar", context.account_id, context.session_id,
            workspace_id, start_date.isoformat(), end_date.isoformat(), project_id,
        )

    @staticmethod
    def _detail_cursor_scope(
        context: AdmittedRequestContext, workspace_id: str, project_id: str, sprint_id: str
    ) -> tuple[str | None, ...]:
        if context.workspace_id != workspace_id:
            raise ValueError("Timeline cursor workspace does not match admission")
        return (
            "timeline-detail", context.account_id, context.session_id,
            workspace_id, project_id, sprint_id,
        )

    def _unwrap_continuation(
        self, continuation: str | None, scope: tuple[str | None, ...]
    ) -> str | None:
        if continuation is None:
            return None
        try:
            (repository_cursor,) = self._sprints._decode_cursor(continuation, scope, 1)
        except (ValueError, UnicodeError, binascii.Error) as exc:
            raise HTTPException(status_code=422, detail="Invalid Timeline continuation") from exc
        if not repository_cursor:
            raise HTTPException(status_code=422, detail="Invalid Timeline continuation")
        return repository_cursor

    def _wrap_continuation(
        self, continuation: str | None, scope: tuple[str | None, ...]
    ) -> str | None:
        if continuation is None:
            return None
        return self._sprints._encode_cursor(scope, (continuation,))

    def _read_calendar_page(
        self, session: Session, context: AdmittedRequestContext, workspace_id: str,
        start_date: date, end_date: date, continuation: str | None, page_size: int,
    ) -> TimelinePage:
        # Calendar has no selection inherited from the delivery perspective.
        scope = self._calendar_cursor_scope(context, workspace_id, start_date, end_date, None)
        repository_cursor = self._unwrap_continuation(continuation, scope)
        page = self._sprints.readTimeline(
            session, workspace_id=workspace_id, start_date=start_date,
            end_date=end_date, project_id=None,
            continuation=repository_cursor, page_size=page_size,
        )
        return replace(page, continuation=self._wrap_continuation(page.continuation, scope))

    def _read_detail_page(
        self, session: Session, context: AdmittedRequestContext, workspace_id: str,
        project_id: str, sprint_id: str, continuation: str | None, page_size: int,
    ) -> SprintDetailPage:
        scope = self._detail_cursor_scope(context, workspace_id, project_id, sprint_id)
        repository_cursor = self._unwrap_continuation(continuation, scope)
        page = self._sprints.readAdmittedSprintDetails(
            session, actor_id=context.account_id, session_id=context.session_id,
            workspace_id=workspace_id, project_id=project_id,
            sprint_id=sprint_id, continuation=repository_cursor, page_size=page_size,
        )
        return replace(page, continuation=self._wrap_continuation(page.continuation, scope))

    async def _admit(self, request: Request) -> tuple[AdmittedRequestContext, str]:
        context = await self._protected_request.protectedRequest(request)
        workspace_id = _path_parameter(request, "workspace_id")
        if context.workspace_id != workspace_id:
            raise HTTPException(status_code=503, detail="Timeline context unavailable")
        return context, workspace_id

    def _require_project_read(
        self,
        session: Session,
        context: AdmittedRequestContext,
        workspace_id: str,
        project_id: str,
    ) -> None:
        decision = self._authorization.evaluate(
            SecurityResourceScopeServerValue(
                workspace_id=workspace_id,
                kind="project",
                resource_id=project_id,
            ),
            "project_read",
            session=session,
            principal_id=context.account_id,
            resource_kind="project",
            resource_id=project_id,
        )
        if (
            decision.principal_id != context.account_id
            or decision.workspace_id != workspace_id
            or decision.resource_kind != "project"
            or decision.resource_id != project_id
            or decision.action != "project_read"
            or decision.field is not None
            or decision.relationship is not None
        ):
            raise HTTPException(status_code=503, detail="Project decision unavailable")
        if decision.decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(status_code=403, detail="Timeline access denied")
        if decision.decision != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(status_code=503, detail="Project decision unavailable")

    def _decision(self, session: Session, context: AdmittedRequestContext, scope: SecurityResourceScopeServerValue,
                  action: str, kind: str, target: str, field: str | None = None,
                  relationship: str | None = None) -> ScopedAccessDecisionServerValue:
        value = self._authorization.evaluate(scope, action, session=session, principal_id=context.account_id,
            resource_kind=kind, resource_id=target, field=field, relationship=relationship)
        if (value.principal_id != context.account_id or value.workspace_id != scope.workspace_id
            or value.action != action or value.resource_kind != kind or value.resource_id != target
            or value.field != field or value.relationship != relationship or value.restrictions):
            raise HTTPException(503, "Timeline decision unavailable")
        return value

    def _session(self, session: Session, context: AdmittedRequestContext, workspace_id: str) -> None:
        value = self._authorization._current_workspace_session(session, context, workspace_id)
        if value != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(403 if value == AccessDecisionServerCategory.DENIED else 503, "Timeline session unavailable")

    async def readCalendar(self, request: Request) -> JSONResponse:
        context, workspace_id = await self._admit(request)
        start_date, end_date, page_size, continuation = _query_parameters(request, calendar=True)
        assert start_date is not None and end_date is not None
        self._unwrap_continuation(continuation, self._calendar_cursor_scope(context, workspace_id, start_date, end_date, None))
        def read(session: Session) -> dict[str, JsonValue]:
            self._session(session, context, workspace_id)
            root = self._decision(session, context, SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id),
                                  "timeline_calendar_read", "workspace", workspace_id)
            if root.decision != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(403 if root.decision == AccessDecisionServerCategory.DENIED else 503, "Timeline access unavailable")
            page = self._read_calendar_page(session, context, workspace_id, start_date, end_date, continuation, page_size)
            decisions = [root]
            for project in page.projects:
                scope = SecurityResourceScopeServerValue(workspace_id, "project", project.id)
                for field in (None, "id", "name"):
                    decision = self._decision(session, context, scope, "project_read", "project", project.id, field)
                    if field in (None, "id") and decision.decision == AccessDecisionServerCategory.UNAVAILABLE:
                        raise HTTPException(503, "Timeline Project disclosure unavailable")
                    decisions.append(decision)
                for sprint in (item for item in page.sprints if item.project_id == project.id):
                    for field in (None, "id", "name", "startDate", "endDate", "state"):
                        decisions.append(self._decision(session, context, scope, "sprint_read", "sprint", sprint.id, field))
                    decisions.append(self._decision(session, context, scope, "sprint_read", "sprint", sprint.id, relationship="project"))
            lanes = [(project, tuple(item for item in page.sprints if item.project_id == project.id)) for project in page.projects]
            return self.buildCalendarPage(context.account_id, workspace_id, start_date, end_date, lanes, page.continuation, decisions)
        return JSONResponse(await run_in_threadpool(self._persistence.runReadOnly, read))

    async def readSprintDetails(self, request: Request) -> JSONResponse:
        context, workspace_id = await self._admit(request)
        project_id, sprint_id = _path_parameter(request, "project_id"), _path_parameter(request, "sprint_id")
        _, _, page_size, continuation = _query_parameters(request, calendar=False)
        self._unwrap_continuation(continuation, self._detail_cursor_scope(context, workspace_id, project_id, sprint_id))
        def read(session: Session) -> dict[str, JsonValue]:
            self._session(session, context, workspace_id)
            scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
            def allowed(action: str, kind: str, target: str, field: str | None = None, relationship: str | None = None) -> bool:
                return self._decision(session, context, scope, action, kind, target, field, relationship).decision == AccessDecisionServerCategory.ALLOWED
            for action, kind, target, fields in (("project_read", "project", project_id, (None, "id")),
                                                  ("sprint_read", "sprint", sprint_id, (None, "id", "startDate", "endDate"))):
                for field in fields:
                    verdict = self._decision(session, context, scope, action, kind, target, field)
                    if verdict.decision != AccessDecisionServerCategory.ALLOWED:
                        raise HTTPException(403 if verdict.decision == AccessDecisionServerCategory.DENIED else 503,
                                            "Timeline disclosure unavailable")
            relationship = self._decision(session, context, scope, "sprint_read", "sprint", sprint_id, relationship="project")
            if relationship.decision != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(403 if relationship.decision == AccessDecisionServerCategory.DENIED else 503,
                                    "Timeline disclosure unavailable")
            try:
                page = self._read_detail_page(session, context, workspace_id, project_id, sprint_id, continuation, page_size)
            except NoResultFound as exc:
                raise HTTPException(404, "Sprint not found") from exc
            product = self._persistence.participants["product"]
            if not isinstance(product, ProductHierarchyAndOwnershipDataAccessManager):
                raise RuntimeError("Product persistence unavailable")
            def work_visible(kind: str, target: str, fields: tuple[str | None, ...]) -> bool:
                return (all(allowed("delivery_work_read", kind, target, field) for field in fields)
                        and allowed("delivery_work_read", kind, target, relationship="sprint"))
            total_points = 0.0
            completed_points = 0.0
            unestimated = 0
            completion_sum = 0.0
            done_count = 0
            complete = True
            tasks: dict[str, TaskDeliveryExecutionServerRecord] = {}
            for entry in page.point_inputs:
                if not work_visible("story", entry.story_id, (None, "id")) or not work_visible("task", entry.task_id, (None, "id", "taskPoints", "completed", "completionPercentage")):
                    complete = False
                    continue
                task = product.readObject(session, workspace_id=workspace_id, object_type="task", object_id=entry.task_id,
                                          product_id=None, project_id=project_id, sprint_id=sprint_id)
                if not isinstance(task, TaskDeliveryExecutionServerRecord) or task.story_id != entry.story_id:
                    complete = False
                    continue
                tasks[entry.task_id] = task
                if not math.isfinite(task.execution.completion_percentage) or not 0 <= task.execution.completion_percentage <= 100:
                    complete = False
                    continue
                completion_sum += task.execution.completion_percentage
                if task.execution.completed:
                    done_count += 1
                value = entry.story_points
                if value is None:
                    unestimated += 1
                    continue
                if not math.isfinite(value) or value < 0:
                    complete = False
                    continue
                total_points += value
                if task.execution.completed:
                    completed_points += value
            valid_totals = complete and math.isfinite(total_points) and math.isfinite(completed_points)
            fully_estimated = valid_totals and unestimated == 0
            stories: list[JsonValue] = []
            for membership in page.story_memberships:
                if not work_visible("story", membership.story_id, (None, "id")):
                    complete = False
                    continue
                story = product.readObject(session, workspace_id=workspace_id, object_type="story", object_id=membership.story_id,
                                           product_id=None, project_id=project_id, sprint_id=sprint_id)
                if not isinstance(story, StoryPlanningIntentServerRecord):
                    complete = False
                    continue
                row: dict[str, JsonValue] = {"storyId": story.id}
                if allowed("delivery_work_read", "story", story.id, "title"):
                    row["title"] = story.title
                story_inputs = [item for item in page.point_inputs if item.story_id == story.id]
                if all(item.task_id in tasks for item in story_inputs):
                    row["taskCount"] = len(story_inputs)
                else:
                    row["taskCount"] = None
                stories.append(row)
            result: dict[str, JsonValue] = {"actorId": context.account_id, "workspaceId": workspace_id,
                "projectId": project_id, "sprintId": sprint_id, "startDate": page.sprint.start_date.isoformat(),
                "endDate": page.sprint.end_date.isoformat(), "stories": stories, "continuation": page.continuation,
                "taskCount": len(page.point_inputs) if valid_totals else None,
                "estimatedPoints": total_points if valid_totals and (unestimated < len(page.point_inputs) or not page.point_inputs) else None,
                "unestimatedTaskCount": unestimated if valid_totals else None,
                "completedPoints": completed_points if valid_totals and (unestimated < len(page.point_inputs) or not page.point_inputs) else None,
                "progress": {"completionPercentageSum": completion_sum if valid_totals else None,
                    "taskCount": len(page.point_inputs) if valid_totals else None,
                    "doneTaskCount": done_count if valid_totals else None,
                    "percentage": completion_sum / len(page.point_inputs) if valid_totals and page.point_inputs else None,
                    "complete": valid_totals},
                "complete": fully_estimated and complete,
                "gaps": ([] if fully_estimated and complete else ["admittedTaskEvidence"])}
            if valid_totals:
                result["admittedTaskPoints"] = {"points": total_points if unestimated < len(page.point_inputs) or not page.point_inputs else None,
                    "unestimatedTaskCount": unestimated, "complete": fully_estimated}
            for field, text_value in (("name", page.sprint.name), ("goal", page.sprint.goal), ("state", page.sprint.lifecycle.state.value)):
                if allowed("sprint_read", "sprint", sprint_id, field):
                    result[field] = text_value
            team_scope = SecurityResourceScopeServerValue(workspace_id, "team", page.sprint.team_id)
            if (allowed("project_read", "project", project_id, relationship="team") and
                all(self._decision(session, context, team_scope, "team_read", "team", page.sprint.team_id, field).decision == AccessDecisionServerCategory.ALLOWED for field in (None, "id"))):
                result["teamId"] = page.sprint.team_id
            return result
        return JSONResponse(await run_in_threadpool(self._persistence.runReadOnly, read))

    def buildCalendarPage(
        self,
        actor_id: str,
        workspace_id: str,
        start_date: date,
        end_date: date,
        lanes: Sequence[
            tuple[
                ProjectDeliveryAssociationServerRecord,
                Sequence[SprintPlanningLifecycleServerRecord],
            ]
        ],
        continuation: str | None,
        decisions: Sequence[ScopedAccessDecisionServerValue],
    ) -> dict[str, JsonValue]:
        if start_date > end_date:
            raise ValueError("Timeline start date is after its end date")
        for decision in decisions:
            if decision.principal_id != actor_id or decision.workspace_id != workspace_id:
                raise ValueError("Timeline decision does not match its actor and workspace")
        for project, sprints in lanes:
            if project.workspace_id != workspace_id:
                raise ValueError("Timeline Project does not match its workspace")
            for sprint in sprints:
                if sprint.workspace_id != workspace_id or sprint.project_id != project.id:
                    raise ValueError("Timeline Sprint does not match its Project")

        def allowed(action: str, kind: str, target: str, fields: tuple[str | None, ...]) -> bool:
            return all(any(d.action == action and d.resource_kind == kind and d.resource_id == target
                           and d.field == field and d.relationship is None and not d.restrictions
                           and d.decision == AccessDecisionServerCategory.ALLOWED for d in decisions) for field in fields)
        rows: list[JsonValue] = []
        for project, sprints in lanes:
            if not allowed("project_read", "project", project.id, (None, "id")):
                continue
            visible: list[JsonValue] = []
            complete = True
            for sprint in sorted(sprints, key=lambda item: (item.start_date, item.end_date, item.id)):
                if sprint.start_date > end_date or sprint.end_date < start_date:
                    continue
                if not allowed("sprint_read", "sprint", sprint.id, (None, "id", "startDate", "endDate")):
                    complete = False
                    continue
                if not any(d.action == "sprint_read" and d.resource_kind == "sprint" and d.resource_id == sprint.id
                           and d.field is None and d.relationship == "project" and not d.restrictions
                           and d.decision == AccessDecisionServerCategory.ALLOWED for d in decisions):
                    complete = False
                    continue
                bar: dict[str, JsonValue] = {"sprintId": sprint.id, "startDate": sprint.start_date.isoformat(),
                                             "endDate": sprint.end_date.isoformat()}
                if allowed("sprint_read", "sprint", sprint.id, ("name",)):
                    bar["name"] = sprint.name
                if allowed("sprint_read", "sprint", sprint.id, ("state",)):
                    bar["state"] = sprint.lifecycle.state.value
                visible.append(bar)
            lane: dict[str, JsonValue] = {"projectId": project.id, "sprints": visible,
                                         "intersectingCount": len(visible) if complete else None}
            if allowed("project_read", "project", project.id, ("name",)):
                lane["name"] = project.name
            rows.append(lane)
        return {"actorId": actor_id, "workspaceId": workspace_id,
                "interval": {"startDate": start_date.isoformat(), "endDate": end_date.isoformat()},
                "lanes": rows, "continuation": continuation}

    # 
    async def readTimeline(self, request: Request) -> JSONResponse:
        if request.method != "GET":
            raise HTTPException(status_code=405, detail="Method not allowed")

        workspace_id = _path_parameter(request, "workspace_id")
        prefix = f"/api/workspaces/{workspace_id}/timeline"
        path = request.url.path
        if path == f"{prefix}/calendar":
            return await self.readCalendar(request)

        if "project_id" in request.path_params and "sprint_id" in request.path_params:
            project_id = _path_parameter(request, "project_id")
            sprint_id = _path_parameter(request, "sprint_id")
            if path == f"{prefix}/projects/{project_id}/sprints/{sprint_id}":
                return await self.readSprintDetails(request)

        raise HTTPException(status_code=404, detail="Timeline route not found")


# 
