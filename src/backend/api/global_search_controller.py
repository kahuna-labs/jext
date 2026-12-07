from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Literal, TypeGuard, cast

from fastapi import HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from backend.api.dependencies.fast_api_protected_request_dependency import (
    FastApiProtectedRequestDependency,
)
from backend.api.transport.search_and_live import validate_search_destination_context
from backend.config.runtime_contracts import DeliveryCalendarUnavailableError, delivery_calendar_date
from backend.domain.categories import AccessDecisionServerCategory
from backend.domain.product import (InitiativePlanningLaneServerRecord, EpicPriorityPlacementServerRecord,
                                    StoryPlanningIntentServerRecord, TaskDeliveryExecutionServerRecord)
from backend.domain.security import SecurityResourceScopeServerValue
from backend.persistence.product_hierarchy_and_ownership_data_access_manager import ProductHierarchyAndOwnershipDataAccessManager
from backend.persistence.project_and_team_participation_data_access_manager import ProjectAndTeamParticipationDataAccessManager
from backend.persistence.sprint_planning_and_delivery_execution_data_access_manager import SprintPlanningAndDeliveryExecutionDataAccessManager
from backend.persistence.identity_and_workspace_membership_data_access_manager import IdentityAndWorkspaceMembershipDataAccessManager
from backend.services.authorization_decision_producer import AuthorizationDecisionProducer
from backend.contracts.json_values import JsonValue
from backend.contracts.projections import AuthorizedSearchDestinationBrowserProjection
from backend.persistence.sql_alchemy_persistence_boundary import (
    SqlAlchemyPersistenceBoundary,
)

__all__ = ["GlobalSearchController"]

_GROUP_ORDER = {
    "product": 0,
    "initiative": 1,
    "epic": 2,
    "story": 3,
    "task": 4,
    "project": 5,
    "sprint": 6,
    "user": 7,
}


def _is_json_value(value: object) -> TypeGuard[JsonValue]:
    if value is None or isinstance(value, (bool, int, str)):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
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


def _wire_projection(
    projection: AuthorizedSearchDestinationBrowserProjection,
) -> dict[str, JsonValue]:
    if not projection.id.strip():
        raise ValueError("Search destination requires a canonical ID")
    validate_search_destination_context(projection.objectType, projection.context)
    result: object = {
        "objectType": projection.objectType,
        "id": projection.id,
        "label": projection.label,
        "preview": projection.preview,
        "context": dict(projection.context),
    }
    if not _is_json_object(result):
        raise ValueError("Search projection contains an invalid JSON value")
    return result


class GlobalSearchController:
    """Produce workspace-scoped search projections without granting access."""

    def __init__(
        self,
        persistence: SqlAlchemyPersistenceBoundary,
        protected_request: FastApiProtectedRequestDependency,
        authorization: AuthorizationDecisionProducer,
    ) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._authorization = authorization

    async def search(
        self, request: Request, workspace_id: str, term: str
    ) -> list[dict[str, JsonValue]]:
        # 
        context = await self._protected_request.protectedRequest(request)
        if context.workspace_id != workspace_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Workspace context does not match",
            )

        if request.method != "GET" or request.path_params.get("workspace_id") != workspace_id:
            raise HTTPException(400, "Invalid search scope")
        if set(request.query_params.keys()) != {"term"} or len(request.query_params.getlist("term")) != 1 or request.query_params.get("term") != term:
            raise HTTPException(422, "Invalid search query")
        trimmed_term = term.strip()
        if not trimmed_term:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Search term must not be blank",
            )

        def read_candidates(session: Session) -> list[dict[str, JsonValue]]:
            state = self._authorization._current_workspace_session(session, context, workspace_id)
            if state != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(403 if state == AccessDecisionServerCategory.DENIED else 503, "Search session unavailable")
            workspace = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            def decision(scope: SecurityResourceScopeServerValue, action: str, kind: str, target: str,
                         field: str | None = None, relationship: str | None = None) -> bool:
                value = self._authorization.evaluate(scope, action, session=session, principal_id=context.account_id,
                    resource_kind=kind, resource_id=target, field=field, relationship=relationship)
                if (value.principal_id != context.account_id or value.workspace_id != workspace_id or value.action != action
                    or value.resource_kind != kind or value.resource_id != target or value.field != field
                    or value.relationship != relationship or value.restrictions
                    or value.decision == AccessDecisionServerCategory.UNAVAILABLE):
                    raise HTTPException(503, "Search disclosure unavailable")
                return value.decision == AccessDecisionServerCategory.ALLOWED
            if not decision(workspace, "workspace_discover", "workspace", workspace_id):
                raise HTTPException(403, "Search access denied")
            product_store = self._persistence.participants["product"]
            participation = self._persistence.participants["participation"]
            sprint_store = self._persistence.participants["sprint"]
            identity = self._persistence.participants["identity"]
            if not (isinstance(product_store, ProductHierarchyAndOwnershipDataAccessManager)
                and isinstance(participation, ProjectAndTeamParticipationDataAccessManager)
                and isinstance(sprint_store, SprintPlanningAndDeliveryExecutionDataAccessManager)
                and isinstance(identity, IdentityAndWorkspaceMembershipDataAccessManager)):
                raise RuntimeError("Search persistence unavailable")
            try:
                today = delivery_calendar_date()
            except DeliveryCalendarUnavailableError as exc:
                raise HTTPException(503, "Delivery calendar unavailable") from exc
            products = product_store.readSearchCandidates(session, workspace_id=workspace_id)
            participation_facts = participation.reads(session, workspace_id=workspace_id)
            if participation_facts.unassociated_projects:
                raise HTTPException(503, "Search Project association unavailable")
            sprint_facts = sprint_store.readSearchCandidates(session, workspace_id=workspace_id)
            accounts, memberships = identity.facts(session, workspace_id=workspace_id, account_id=None)
            membership_ids = {member.account_id for member in memberships}
            if len(accounts) != len(memberships) or {account.id for account in accounts} != membership_ids:
                raise HTTPException(503, "Search directory unavailable")
            query = trimmed_term.casefold()
            result: list[dict[str, JsonValue]] = []
            def add(kind: str, target: str, label: str | None, preview: str | None,
                    destination: dict[str, JsonValue], extra: str | None = None) -> None:
                searchable = (label, preview, extra)
                if not any(isinstance(value, str) and query in value.casefold() for value in searchable):
                    return
                if extra is not None and query in extra.casefold() and not any(
                    isinstance(value, str) and query in value.casefold() for value in (label, preview)):
                    preview = extra
                result.append({"objectType": kind, "id": target, "label": label, "preview": preview, "context": destination})
            def checks(scope: SecurityResourceScopeServerValue, action: str, kind: str, target: str,
                       fields: tuple[str | None, ...], relationship: str | None = None) -> bool:
                return all(decision(scope, action, kind, target, field, relationship) for field in fields)
            accessible_products: set[str] = set()
            for product in products.products:
                if not checks(workspace, "product_read", "product", product.id, (None, "id")):
                    continue
                accessible_products.add(product.id)
                label = product.name if decision(workspace, "product_read", "product", product.id, "name") else None
                preview = product.summary if decision(workspace, "product_read", "product", product.id, "summary") else None
                add("product", product.id, label, preview, {})
            project_by_id = {item.id: item for item in participation_facts.projects}
            team_by_id = {item.id: item for item in participation_facts.teams}
            readable_projects: set[str] = set()
            for project in participation_facts.projects:
                scope = SecurityResourceScopeServerValue(workspace_id, "project", project.id)
                # Project discovery itself requires these fields; Team context
                # is checked separately when resolving a delivery Sprint.
                if not checks(scope, "project_read", "project", project.id, (None, "id", "name", "revision")):
                    continue
                readable_projects.add(project.id)
                label = project.name
                key = project.project_key if decision(scope, "project_read", "project", project.id, "projectKey") else None
                add("project", project.id, label, key, {})
            readable_sprints: dict[str, object] = {}
            for sprint in sprint_facts.sprints:
                selected_project = project_by_id.get(sprint.project_id)
                if (selected_project is None or selected_project.id not in readable_projects or selected_project.team_id != sprint.team_id
                    or sprint.start_date > today):
                    continue
                scope = SecurityResourceScopeServerValue(workspace_id, "project", selected_project.id)
                team = team_by_id.get(sprint.team_id)
                if team is None:
                    raise HTTPException(503, "Search Sprint Team unavailable")
                team_scope = SecurityResourceScopeServerValue(workspace_id, "team", team.id)
                if not decision(scope, "project_read", "project", selected_project.id, relationship="team"):
                    continue
                if not checks(team_scope, "team_read", "team", team.id, (None, "id")):
                    continue
                if not checks(scope, "sprint_read", "sprint", sprint.id, (None, "id", "name", "state", "startDate", "endDate")):
                    continue
                if not decision(scope, "sprint_read", "sprint", sprint.id, relationship="project"):
                    continue
                readable_sprints[sprint.id] = sprint
                goal = sprint.goal if decision(scope, "sprint_read", "sprint", sprint.id, "goal") else None
                add("sprint", sprint.id, sprint.name, goal, {"projectId": selected_project.id})
            story_product = {story.id: story.product_id for story in products.stories}
            story_links: dict[str, list[str]] = {}
            active_stories = {(item.sprint_id, item.story_id) for item in sprint_facts.story_memberships if item.removed_at_utc is None}
            for sprint_id, story_id in active_stories:
                if sprint_id in readable_sprints:
                    story_links.setdefault(story_id, []).append(sprint_id)
            for story in products.stories:
                proposal = sprint_store.readProposal(session, story_id=story.id)
                if proposal is not None and proposal.sprint_id in readable_sprints:
                    story_links.setdefault(story.id, []).append(proposal.sprint_id)
            task_links: dict[str, list[str]] = {}
            for membership in sprint_facts.task_memberships:
                if membership.removed_at_utc is None and (membership.sprint_id, membership.story_id) in active_stories and membership.sprint_id in readable_sprints:
                    task_links.setdefault(membership.task_id, []).append(membership.sprint_id)
            groups = (("initiative", products.initiatives), ("epic", products.epics),
                      ("story", products.stories), ("task", products.tasks))
            for kind, records in groups:
                for item in records:
                    product_id = story_product.get(item.story_id) if isinstance(item, TaskDeliveryExecutionServerRecord) else item.product_id
                    if product_id is None:
                        raise HTTPException(503, "Search work ancestry unavailable")
                    parent_kind, parent_id = (("product", product_id) if isinstance(item, InitiativePlanningLaneServerRecord)
                        else ("initiative", item.initiative_id) if isinstance(item, EpicPriorityPlacementServerRecord)
                        else ("epic", item.epic_id) if isinstance(item, StoryPlanningIntentServerRecord)
                        else ("story", item.story_id))
                    context_value: dict[str, JsonValue] | None = None
                    access_scope = workspace
                    action = "product_read"
                    if (product_id in accessible_products
                        and checks(workspace, action, kind, item.id, (None, "id", "revision"))
                        and decision(workspace, action, kind, item.id, relationship="product")
                        and decision(workspace, action, kind, item.id, relationship="parent")
                        and checks(workspace, "product_read", parent_kind, parent_id, (None, "id"))):
                        context_value = {"productId": product_id}
                    if context_value is None and kind in ("story", "task"):
                        links = story_links.get(item.id, []) if kind == "story" else task_links.get(item.id, [])
                        for sprint_id in sorted(links):
                            selected = next((value for value in sprint_facts.sprints if value.id == sprint_id), None)
                            if selected is None:
                                continue
                            selected_project = project_by_id.get(selected.project_id)
                            if selected_project is None or selected_project.product_id != product_id:
                                continue
                            inspected = product_store.readInspectionObject(session, workspace_id=workspace_id,
                                object_type=cast(Literal["story", "task"], kind), object_id=item.id, product_id=None,
                                project_id=selected.project_id, sprint_id=selected.id)
                            delivery_action = "delivery_work_read"
                            if inspected is None and kind == "story":
                                proposal = sprint_store.readProposal(session, story_id=item.id)
                                if proposal is not None and proposal.sprint_id == selected.id:
                                    inspected = product_store.readObject(session, workspace_id=workspace_id, object_type="story",
                                        object_id=item.id, product_id=None, project_id=selected.project_id, sprint_id=selected.id)
                                    delivery_action = "proposal_inspection_read"
                            if inspected is None:
                                continue
                            delivery_scope = SecurityResourceScopeServerValue(workspace_id, "project", selected.project_id)
                            if (checks(delivery_scope, delivery_action, kind, item.id, (None, "id", "revision"))
                                and decision(delivery_scope, delivery_action, kind, item.id, relationship="sprint")
                                and (kind != "task" or (checks(delivery_scope, "delivery_work_read", "story", parent_id, (None, "id"))
                                     and decision(delivery_scope, "delivery_work_read", "story", parent_id, relationship="sprint")))):
                                access_scope, action = delivery_scope, delivery_action
                                context_value = {"projectId": selected.project_id, "sprintId": selected.id}
                                break
                    if context_value is None:
                        continue
                    label = item.title if decision(access_scope, action, kind, item.id, "title") else None
                    preview = item.description if decision(access_scope, action, kind, item.id, "description") else None
                    key = item.work_key if not isinstance(item, InitiativePlanningLaneServerRecord) and decision(access_scope, action, kind, item.id, "workKey") else None
                    add(kind, item.id, label, preview, context_value, key)
            directory_allowed = decision(workspace, "administration_choices_read", "workspace", workspace_id)
            if directory_allowed:
                for account in accounts:
                    if not checks(workspace, "workspace_account_read", "account", account.id, (None, "id", "name", "revision")):
                        continue
                    add("user", account.id, account.username, None, {})
            return result

        candidates = await run_in_threadpool(
            self._persistence.runReadOnly, read_candidates
        )
        return self.buildResults(
            principal_id=context.account_id,
            workspace_id=workspace_id,
            term=trimmed_term,
            permitted_candidates=candidates,
        )

    def buildResults(
        self,
        *,
        principal_id: str,
        workspace_id: str,
        term: str,
        permitted_candidates: Sequence[dict[str, JsonValue]],
    ) -> list[dict[str, JsonValue]]:
        if not principal_id or not workspace_id:
            raise ValueError("Search requires an authenticated workspace scope")
        if not term or term != term.strip():
            raise ValueError("Search requires a nonblank trimmed term")

        results: list[dict[str, JsonValue]] = []
        for candidate in permitted_candidates:
            projection = AuthorizedSearchDestinationBrowserProjection.model_validate(
                {
                    "objectType": candidate["objectType"],
                    "id": candidate["id"],
                    "label": candidate["label"],
                    "preview": candidate["preview"],
                    "context": candidate["context"],
                }
            )
            results.append(_wire_projection(projection))
        return self.orderResults(results)

    def orderResults(
        self, results: Sequence[dict[str, JsonValue]]
    ) -> list[dict[str, JsonValue]]:
        # 
        projections = [
            AuthorizedSearchDestinationBrowserProjection.model_validate(result)
            for result in results
        ]

        def sort_key(
            projection: AuthorizedSearchDestinationBrowserProjection,
        ) -> tuple[int, bool, str, str]:
            label = projection.label
            return (
                _GROUP_ORDER[projection.objectType],
                label is None,
                label.casefold() if label is not None else "",
                projection.id,
            )

        projections.sort(key=sort_key)
        return [_wire_projection(projection) for projection in projections]


# 
