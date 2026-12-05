from __future__ import annotations

import json
import math
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, NoReturn, TypeVar

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.params import Depends as DependsParameter
from fastapi.routing import APIRoute

from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
)
from backend.contracts.json_values import JsonValue

if TYPE_CHECKING:
    from backend.api.account_administration_controller import AccountAdministrationController
    from backend.api.account_session_controller import AccountSessionController
    from backend.api.administration_discovery_controller import AdministrationDiscoveryController
    from backend.api.authorized_content_retrieval_controller import AuthorizedContentRetrievalController
    from backend.api.capacity_administration_controller import CapacityAdministrationController
    from backend.api.capacity_calculation_controller import CapacityCalculationController
    from backend.api.collaboration_controller import CollaborationController
    from backend.api.delivery_reporting_controller import DeliveryReportingController
    from backend.api.delivery_scope_controller import DeliveryScopeController
    from backend.api.dependencies.fast_api_origin_policy_dependency import FastApiOriginPolicyDependency
    from backend.api.dependencies.fast_api_protected_request_dependency import FastApiProtectedRequestDependency
    from backend.api.global_search_controller import GlobalSearchController
    from backend.api.live_invalidation_controller import LiveInvalidationController
    from backend.api.operation_outcome_controller import OperationOutcomeController
    from backend.api.plan_proposal_controller import PlanProposalController
    from backend.api.product_backlog_controller import ProductBacklogController
    from backend.api.product_organization_controller import ProductOrganizationController
    from backend.api.security_administration_controller import SecurityAdministrationController
    from backend.api.security_inspection_controller import SecurityInspectionController
    from backend.api.sprint_lifecycle_controller import SprintLifecycleController
    from backend.api.task_execution_controller import TaskExecutionController
    from backend.api.timeline_calendar_controller import TimelineCalendarController
    from backend.api.workspace_context_controller import WorkspaceContextController

__all__ = ["BackendApiRouterRegistry"]

_T = TypeVar("_T")


def _participant(value: object, expected: type[_T], name: str) -> _T:
    if not isinstance(value, expected):
        raise RuntimeError(f"Invalid or missing route participant: {name}")
    return value


def _json_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object member")
        result[key] = value
    return result


def _reject_constant(value: str) -> NoReturn:
    raise ValueError(f"Invalid JSON constant: {value}")


def _json_value(value: object) -> JsonValue:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("JSON numbers must be finite")
        return value
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        result: dict[str, JsonValue] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise ValueError("JSON object keys must be strings")
            result[key] = _json_value(item)
        return result
    raise ValueError("Invalid JSON value")


async def _json_object(request: Request) -> dict[str, JsonValue]:
    try:
        raw: object = json.loads(
            (await request.body()).decode("utf-8"),
            object_pairs_hook=_json_pairs,
            parse_constant=_reject_constant,
        )
        value = _json_value(raw)
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Invalid JSON object") from exc
    if not isinstance(value, dict):
        raise HTTPException(status_code=422, detail="Invalid JSON object")
    return value


class BackendApiRouterRegistry:
    """Register the application route graph once, after bootstrap verification."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app
        self._registered = False

    def register_runtime_routes(
        self,
        *,
        account_session: AccountSessionController | None = None,
        workspace_context: WorkspaceContextController | None = None,
        administration_discovery: AdministrationDiscoveryController | None = None,
        authorized_content: AuthorizedContentRetrievalController | None = None,
        account_administration: AccountAdministrationController | None = None,
        security_administration: SecurityAdministrationController | None = None,
        security_inspection: SecurityInspectionController | None = None,
        product_backlog: ProductBacklogController | None = None,
        product_organization: ProductOrganizationController | None = None,
        plan_proposal: PlanProposalController | None = None,
        operation_outcome: OperationOutcomeController | None = None,
        sprint_lifecycle: SprintLifecycleController | None = None,
        delivery_scope: DeliveryScopeController | None = None,
        task_execution: TaskExecutionController | None = None,
        collaboration: CollaborationController | None = None,
        capacity_calculation: CapacityCalculationController | None = None,
        capacity_administration: CapacityAdministrationController | None = None,
        timeline_calendar: TimelineCalendarController | None = None,
        delivery_reporting: DeliveryReportingController | None = None,
        global_search: GlobalSearchController | None = None,
        live_invalidation: LiveInvalidationController | None = None,
        protected_request: FastApiProtectedRequestDependency | None = None,
        origin_policy: FastApiOriginPolicyDependency | None = None,
    ) -> None:
        if self._registered:
            raise RuntimeError("Route registration is frozen")

        from backend.api.account_administration_controller import AccountAdministrationController
        from backend.api.account_session_controller import AccountSessionController
        from backend.api.administration_discovery_controller import AdministrationDiscoveryController
        from backend.api.authorized_content_retrieval_controller import AuthorizedContentRetrievalController
        from backend.api.capacity_administration_controller import CapacityAdministrationController
        from backend.api.capacity_calculation_controller import CapacityCalculationController
        from backend.api.collaboration_controller import CollaborationController
        from backend.api.delivery_reporting_controller import DeliveryReportingController
        from backend.api.delivery_scope_controller import DeliveryScopeController
        from backend.api.dependencies.fast_api_origin_policy_dependency import FastApiOriginPolicyDependency
        from backend.api.dependencies.fast_api_protected_request_dependency import FastApiProtectedRequestDependency
        from backend.api.global_search_controller import GlobalSearchController
        from backend.api.live_invalidation_controller import LiveInvalidationController
        from backend.api.operation_outcome_controller import OperationOutcomeController
        from backend.api.plan_proposal_controller import PlanProposalController
        from backend.api.product_backlog_controller import ProductBacklogController
        from backend.api.product_organization_controller import ProductOrganizationController
        from backend.api.security_administration_controller import SecurityAdministrationController
        from backend.api.security_inspection_controller import SecurityInspectionController
        from backend.api.sprint_lifecycle_controller import SprintLifecycleController
        from backend.api.task_execution_controller import TaskExecutionController
        from backend.api.timeline_calendar_controller import TimelineCalendarController
        from backend.api.workspace_context_controller import WorkspaceContextController

        account = _participant(account_session, AccountSessionController, "account_session")
        workspace = _participant(workspace_context, WorkspaceContextController, "workspace_context")
        administration = _participant(
            administration_discovery, AdministrationDiscoveryController, "administration_discovery"
        )
        content = _participant(
            authorized_content, AuthorizedContentRetrievalController, "authorized_content"
        )
        account_admin = _participant(
            account_administration, AccountAdministrationController, "account_administration"
        )
        security_admin = _participant(
            security_administration, SecurityAdministrationController, "security_administration"
        )
        inspection = _participant(
            security_inspection, SecurityInspectionController, "security_inspection"
        )
        backlog = _participant(product_backlog, ProductBacklogController, "product_backlog")
        organization = _participant(
            product_organization, ProductOrganizationController, "product_organization"
        )
        proposal = _participant(plan_proposal, PlanProposalController, "plan_proposal")
        outcome = _participant(operation_outcome, OperationOutcomeController, "operation_outcome")
        lifecycle = _participant(sprint_lifecycle, SprintLifecycleController, "sprint_lifecycle")
        delivery = _participant(delivery_scope, DeliveryScopeController, "delivery_scope")
        execution = _participant(task_execution, TaskExecutionController, "task_execution")
        collaboration_owner = _participant(
            collaboration, CollaborationController, "collaboration"
        )
        capacity = _participant(
            capacity_calculation, CapacityCalculationController, "capacity_calculation"
        )
        capacity_admin = _participant(
            capacity_administration, CapacityAdministrationController, "capacity_administration"
        )
        timeline = _participant(
            timeline_calendar, TimelineCalendarController, "timeline_calendar"
        )
        reporting = _participant(
            delivery_reporting, DeliveryReportingController, "delivery_reporting"
        )
        search = _participant(global_search, GlobalSearchController, "global_search")
        live = _participant(live_invalidation, LiveInvalidationController, "live_invalidation")
        protected = _participant(
            protected_request, FastApiProtectedRequestDependency, "protected_request"
        )
        origin = _participant(origin_policy, FastApiOriginPolicyDependency, "origin_policy")

        participants = (
            account, workspace, administration, content, account_admin, security_admin,
            inspection, backlog, organization, proposal, outcome, lifecycle, delivery,
            execution, collaboration_owner, capacity, capacity_admin, timeline,
            reporting, search, live, protected, origin,
        )
        if len({id(participant) for participant in participants}) != len(participants):
            raise RuntimeError("Duplicate route participant")

        router = APIRouter()
        protected_dependencies = [Depends(protected.protectedRequest)]
        origin_dependencies = [Depends(origin.check)]

        def add(
            path: str,
            endpoint: Callable[..., Any],
            method: str,
            dependencies: Sequence[DependsParameter],
        ) -> None:
            router.add_api_route(
                path,
                endpoint,
                methods=[method],
                dependencies=list(dependencies),
                response_model=None,
            )

        # 
        add("/api/session/sign-in", account.signIn, "POST", origin_dependencies)
        add(
            "/api/session",
            account.handleSessionAuthentication,
            "GET",
            [*origin_dependencies, *protected_dependencies],
        )

        # 
        add("/api/account/recovery-requests", account.handleRecovery, "POST", [])
        add("/api/account/recovery-redemptions", account.handleRecovery, "POST", [])
        add("/api/account/profile", account.handleAccountProfile, "GET", protected_dependencies)
        add("/api/account/profile", account.handleAccountProfile, "PATCH", protected_dependencies)
        add(
            "/api/account/password-changes",
            account.handleAccountProfile,
            "POST",
            protected_dependencies,
        )
        add("/api/account/sessions", account.handleSessions, "GET", protected_dependencies)
        add(
            "/api/account/sessions/{session_id}",
            account.handleSessions,
            "DELETE",
            protected_dependencies,
        )
        add(
            "/api/workspaces/{workspace_id}/accounts/{account_id}/sessions",
            account.handleSessions,
            "GET",
            protected_dependencies,
        )
        add(
            "/api/workspaces/{workspace_id}/accounts/{account_id}/sessions/{session_id}",
            account.handleSessions,
            "DELETE",
            protected_dependencies,
        )

        # 
        add("/api/workspaces/discovery", workspace.discover, "GET", protected_dependencies)
        add(
            "/api/workspaces/{workspace_id}/discovery",
            workspace.discover,
            "GET",
            protected_dependencies,
        )
        arrangement = "/api/workspaces/{workspace_id}/personal-arrangements/{personal_context}"
        add(arrangement, workspace.personalArrangement, "GET", protected_dependencies)
        add(arrangement, workspace.personalArrangement, "PUT", protected_dependencies)

        # 
        root = "/api/workspaces/{workspace_id}"
        add(root + "/administration/choices", administration.choices, "GET", protected_dependencies)
        add(root + "/planning/project-team", content.readProjectTeam, "GET", protected_dependencies)
        add(root + "/administration/audit-events", administration.readAudit, "GET", protected_dependencies)
        add(
            root + "/administration/audit-events/export",
            administration.exportAuditCsv,
            "GET",
            protected_dependencies,
        )

        # 
        add(
            root + "/administration/changes",
            account_admin.change,
            "POST",
            protected_dependencies,
        )
        add(root + "/administration/invitations", account_admin.inviteAccount, "POST", protected_dependencies)
        add(
            root + "/administration/accounts/{account_id}/deactivation",
            account_admin.deactivateAccount,
            "POST",
            protected_dependencies,
        )

        # 
        add(root + "/account-choices", content.handleAccountChoices, "GET", protected_dependencies)
        add(
            root + "/administration/products/{product_id}/owners",
            content.handleProductOwners,
            "GET",
            protected_dependencies,
        )

        async def security_choices(
            request: Request,
            workspace_id: str,
            context: AdmittedRequestContext = Depends(protected.protectedRequest),
        ) -> Any:
            return await content.readSecurityChoices(workspace_id, request.query_params, context)

        async def inspection_candidates(
            request: Request,
            workspace_id: str,
            context: AdmittedRequestContext = Depends(protected.protectedRequest),
        ) -> Any:
            return await content.readInspectionCandidates(
                workspace_id, request.query_params, context
            )

        # 
        add(root + "/security/choices", security_choices, "GET", protected_dependencies)
        add(
            root + "/security/inspection-candidates",
            inspection_candidates,
            "GET",
            protected_dependencies,
        )
        add(root + "/security/inspections", inspection.inspect, "POST", protected_dependencies)

        # 
        add(root + "/security/reviews", security_admin.createReview, "POST", protected_dependencies)
        add(
            root + "/security/reviews/{review_id}/confirm",
            security_admin.confirmReview,
            "POST",
            protected_dependencies,
        )

        # 
        product = root + "/products/{product_id}"
        objects = product + "/objects/{object_type}"
        object_item = objects + "/{object_id}"
        add(product + "/hierarchy", backlog.readHierarchy, "GET", protected_dependencies)
        add(objects, backlog.saveContent, "POST", protected_dependencies)
        add(object_item, backlog.readObject, "GET", protected_dependencies)
        add(object_item, backlog.saveContent, "PATCH", protected_dependencies)
        add(object_item, backlog.delete, "DELETE", protected_dependencies)
        add(object_item + "/split", backlog.split, "POST", protected_dependencies)
        add(product + "/personas", backlog.persona, "GET", protected_dependencies)
        add(product + "/personas", backlog.persona, "POST", protected_dependencies)
        add(product + "/personas/{persona_id}", backlog.persona, "GET", protected_dependencies)
        add(product + "/personas/{persona_id}", backlog.persona, "PATCH", protected_dependencies)

        # 
        add(product + "/moves", organization.move, "POST", protected_dependencies)
        add(
            product + "/initiatives/{initiative_id}/lane-order",
            organization.orderLane,
            "POST",
            protected_dependencies,
        )

        async def inspection_detail(
            request: Request,
            workspace_id: str,
            object_type: str,
            object_id: str,
            context: AdmittedRequestContext = Depends(protected.protectedRequest),
        ) -> Any:
            return await content.readInspectionDetail(
                request, workspace_id, object_type, object_id, request.query_params, context
            )

        # 
        work_object = root + "/work/{object_type}/{object_id}"
        add(work_object + "/activity", inspection_detail, "GET", protected_dependencies)
        add(work_object + "/attachments", inspection_detail, "GET", protected_dependencies)

        async def available_work(
            request: Request,
            workspace_id: str,
            context: AdmittedRequestContext = Depends(protected.protectedRequest),
        ) -> Any:
            return await content.readAvailableWork(workspace_id, request.query_params, context)

        # 
        add(root + "/planning/available-work", available_work, "GET", protected_dependencies)

        # 
        project = root + "/projects/{project_id}"
        add(project + "/handoff-sprints", proposal.readHandoffSprints, "GET", protected_dependencies)
        add(root + "/planning/proposal-commands", proposal.submitProposal, "POST", protected_dependencies)
        add(
            root + "/operation-outcomes/{operation_kind}/{operation_id}",
            outcome.readOutcome,
            "GET",
            protected_dependencies,
        )

        # 
        sprints = project + "/sprints"
        sprint = sprints + "/{sprint_id}"
        add(root + "/planning/calendar", lifecycle.readCalendar, "GET", protected_dependencies)
        add(sprint + "/planning-details", lifecycle.readPlanningDetails, "GET", protected_dependencies)
        add(sprint + "/planning-history", lifecycle.readPlanningHistory, "GET", protected_dependencies)
        add(sprints, lifecycle.createSprint, "POST", protected_dependencies)
        add(sprint, lifecycle.editSprint, "PATCH", protected_dependencies)
        add(sprint + "/transitions", lifecycle.transition, "POST", protected_dependencies)
        add(sprint + "/point-capacity", lifecycle.savePointCapacity, "PUT", protected_dependencies)

        def delivery_discovery(
            request: Request,
            workspace_id: str,
            project_id: str,
            search: str | None = None,
            continuation: str | None = None,
            access: AdmittedRequestContext = Depends(protected.protectedRequest),
        ) -> object:
            return delivery.handleSprintDiscovery(
                workspace_id, project_id, request, access, search, continuation
            )

        def delivery_read(
            request: Request,
            workspace_id: str,
            project_id: str,
            sprint_id: str,
            continuation: str | None = None,
            access: AdmittedRequestContext = Depends(protected.protectedRequest),
        ) -> object:
            return delivery.readDeliveryWork(
                workspace_id, project_id, sprint_id, request, access, continuation
            )

        async def delivery_task_write(
            request: Request,
            workspace_id: str,
            project_id: str,
            sprint_id: str,
            access: AdmittedRequestContext = Depends(protected.protectedRequest),
        ) -> object:
            body = await _json_object(request)
            return await run_in_threadpool(
                delivery.handleTaskWrite,
                workspace_id,
                project_id,
                sprint_id,
                request,
                body,
                access,
            )

        async def story_membership(
            request: Request,
            workspace_id: str,
            project_id: str,
            sprint_id: str,
            access: AdmittedRequestContext = Depends(protected.protectedRequest),
        ) -> object:
            body = await _json_object(request)
            return await run_in_threadpool(
                delivery.handleStoryMembership,
                request,
                workspace_id,
                project_id,
                sprint_id,
                body,
            )

        # 
        discovery = project + "/delivery-sprints"
        add(discovery, delivery_discovery, "GET", protected_dependencies)
        add(discovery + "/{sprint_id}/context", delivery_discovery, "GET", protected_dependencies)
        add(sprint + "/work", delivery_read, "GET", protected_dependencies)
        add(
            sprint + "/objects/{object_type}/{object_id}",
            delivery_read,
            "GET",
            protected_dependencies,
        )
        add(sprint + "/proposed-work", delivery_read, "GET", protected_dependencies)
        add(root + "/for-you", delivery.readForYou, "GET", protected_dependencies)
        task = sprint + "/tasks/{task_id}"
        add(task + "/content", delivery_task_write, "PATCH", protected_dependencies)
        add(
            sprint + "/stories/{story_id}/tasks",
            delivery_task_write,
            "POST",
            protected_dependencies,
        )
        add(task + "/estimate", delivery_task_write, "PUT", protected_dependencies)
        add(sprint + "/story-admissions", story_membership, "POST", protected_dependencies)
        add(sprint + "/story-removals", story_membership, "POST", protected_dependencies)

        async def execute_task(
            request: Request,
            workspace_id: str,
            project_id: str,
            sprint_id: str,
            task_id: str,
        ) -> object:
            body = await _json_object(request)
            return await run_in_threadpool(
                execution.execute,
                request,
                workspace_id,
                project_id,
                sprint_id,
                task_id,
                body,
            )

        # 
        add(task + "/execution", execute_task, "POST", protected_dependencies)
        add(
            task + "/execution-outcomes/{operation_id}",
            execution.readExecutionOutcome,
            "GET",
            protected_dependencies,
        )

        # 
        add(work_object + "/discussion", collaboration_owner.readDiscussion, "GET", protected_dependencies)
        add(work_object + "/discussion", collaboration_owner.createComment, "POST", protected_dependencies)
        add(task + "/blocker", collaboration_owner.setBlocker, "POST", protected_dependencies)
        add(task + "/blocker", collaboration_owner.resolveBlocker, "DELETE", protected_dependencies)
        add(task + "/handoffs", collaboration_owner.handoff, "POST", protected_dependencies)
        add(
            task + "/handoff-responses",
            collaboration_owner.respondToHandoff,
            "POST",
            protected_dependencies,
        )
        add(task + "/managed-owner", collaboration_owner.changeManagedOwner, "PUT", protected_dependencies)

        async def project_shares(
            request: Request,
            workspace_id: str,
            team_id: str,
            context: AdmittedRequestContext = Depends(protected.protectedRequest),
        ) -> Any:
            return await content.readProjectShares(
                workspace_id, team_id, request.query_params, context
            )

        async def availability_periods(
            request: Request,
            workspace_id: str,
            account_id: str,
            context: AdmittedRequestContext = Depends(protected.protectedRequest),
        ) -> Any:
            return await content.readAvailabilityPeriods(
                workspace_id, account_id, request.query_params, context
            )

        async def allocation_detail(
            request: Request,
            workspace_id: str,
            team_id: str,
            allocation_id: str,
            context: AdmittedRequestContext = Depends(protected.protectedRequest),
        ) -> Any:
            from backend.api.authorized_content_retrieval_controller import DateRangeQuery

            interval = DateRangeQuery.from_query(request.query_params)
            return await content.readAllocation(
                workspace_id, team_id, allocation_id, interval=interval, context=context
            )

        # 
        team = root + "/teams/{team_id}"
        shares = team + "/project-shares"
        availability = root + "/accounts/{account_id}/availability-periods"
        allocations = team + "/allocations"
        allocation_choices_path = team + "/allocation-choices"
        add(shares, project_shares, "GET", protected_dependencies)
        add(availability, availability_periods, "GET", protected_dependencies)
        add(root + "/working-week", content.readWorkingWeek, "GET", protected_dependencies)
        add(allocations + "/{allocation_id}", allocation_detail, "GET", protected_dependencies)
        add(allocation_choices_path, content.readAllocationChoices, "GET", protected_dependencies)

        # 
        add(team + "/scheduled-capacity", capacity.readScheduledCapacity, "GET", protected_dependencies)
        add(sprint + "/scheduled-capacity", capacity.readScheduledCapacity, "GET", protected_dependencies)

        # 
        add(shares, capacity_admin.changeProjectShares, "PUT", protected_dependencies)
        add(availability, capacity_admin.changeAvailability, "POST", protected_dependencies)
        add(availability + "/{period_id}", capacity_admin.changeAvailability, "PATCH", protected_dependencies)
        add(availability + "/{period_id}", capacity_admin.changeAvailability, "DELETE", protected_dependencies)
        add(root + "/working-week", capacity_admin.changeWorkingWeek, "PUT", protected_dependencies)
        add(allocations, capacity_admin.changeAllocation, "POST", protected_dependencies)
        add(allocations + "/{allocation_id}", capacity_admin.changeAllocation, "PATCH", protected_dependencies)
        add(allocations + "/{allocation_id}", capacity_admin.changeAllocation, "DELETE", protected_dependencies)

        # 
        timeline_root = root + "/timeline"
        add(timeline_root + "/calendar", timeline.readCalendar, "GET", protected_dependencies)
        add(
            timeline_root + "/projects/{project_id}/sprints/{sprint_id}",
            timeline.readSprintDetails,
            "GET",
            protected_dependencies,
        )

        # 
        report = root + "/reports/delivery"
        add(report + "/query", reporting.readReport, "POST", protected_dependencies)
        add(report + "/export", reporting.exportReport, "POST", protected_dependencies)

        # 
        add(root + "/search", search.search, "GET", protected_dependencies)

        # 
        add(root + "/live/invalidations", live.subscribe, "GET", protected_dependencies)

        product_handoff_projects_path = product + "/handoff-projects"
        add(product_handoff_projects_path, content.readHandoffProjects, "GET", protected_dependencies)

        for new_route in router.routes:
            if not isinstance(new_route, APIRoute):
                continue
            for existing in self._app.routes:
                if (
                    isinstance(existing, APIRoute)
                    and existing.path_format == new_route.path_format
                    and existing.methods.intersection(new_route.methods)
                ):
                    raise RuntimeError(
                        f"Duplicate route: {new_route.path_format}"
                    )

        previous_count = len(self._app.router.routes)
        try:
            self._app.include_router(router)
        except Exception:
            del self._app.router.routes[previous_count:]
            raise
        self._app.openapi_schema = None
        self._registered = True


# 
