from __future__ import annotations

import asyncio
import math
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Literal, cast
from uuid import uuid4

from fastapi import HTTPException, Request
from fastapi.routing import APIRoute
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.api.authorized_content_retrieval_controller import (
    AuthorizedContentRetrievalController,
    TaskRecipientSelection,
)
from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.api.transport.collaboration import (
    ContributorHandoffTransportRequest,
    HandoffResponseTransportRequest,
    ManagedTaskOwnerTransportRequest,
    TaskBlockerTransportRequest,
    TaskBlockerTransportResponse,
    TaskBlockerSetTransportResponse,
    TaskActivityTransportResponse,
    TaskHandoffTransportResponse,
    TaskOwnershipTransportResponse,
    TaskRevisionTransportRequest,
    WorkCommentProductContext,
    WorkCommentTransportRequest,
    WorkDiscussionTransportQuery,
    WorkMessageTransportResponse,
)
from backend.contracts.json_values import JsonValue
from backend.domain.invalidation import handoff_invalidation, task_collaboration_invalidation
from backend.contracts.projections import CanonicalDiscussionBrowserProjection, ScopedControlAccessBrowserProjection
from backend.domain.categories import (
    AccessDecisionServerCategory,
    SprintLifecycleServerCategory,
    TaskWorkflowServerCategory,
    WorkMessageFlagServerCategory,
)
from backend.domain.committed_aggregates import (
    CommittedTaskBlockerServerAggregate,
    CommittedTaskHandoffServerAggregate,
)
from backend.domain.product import TaskDeliveryExecutionServerRecord
from backend.domain.security import ScopedAccessDecisionServerValue, SecurityResourceScopeServerValue
from backend.domain.work_activity import (
    CanonicalWorkActivityServerRecord,
    DiscussionReadScope,
    EpicOrTaskDiscussionServerRecord,
)
from backend.persistence.live_invalidation_outbox_data_access_manager import (
    InvalidationCueInput,
    LiveInvalidationOutboxDataAccessManager,
)
from backend.persistence.product_hierarchy_and_ownership_data_access_manager import (
    ProductHierarchyAndOwnershipDataAccessManager,
)
from backend.persistence.sql_alchemy_persistence_boundary import (
    SqlAlchemyPersistenceBoundary,
)
from backend.persistence.work_messages_and_activity_data_access_manager import (
    WorkMessagesAndActivityDataAccessManager,
)
from backend.services.authorization_decision_producer import AuthorizationDecisionProducer

__all__ = ["CollaborationController"]

_ObjectType = Literal["epic", "task"]
_TaskAction = Literal[
    "set_blocker",
    "resolve_blocker",
    "handoff",
    "accept_handoff",
    "refuse_handoff",
    "managed_owner",
]
_OwnershipBody = (
    ContributorHandoffTransportRequest
    | HandoffResponseTransportRequest
    | ManagedTaskOwnerTransportRequest
)

_NO_BLOCKER_REASON = "Task marked blocked; no reason provided."
_DISCUSSION_ROUTE = "/api/workspaces/{workspace_id}/work/{object_type}/{object_id}/discussion"
_TASK_ROUTE = "/api/workspaces/{workspace_id}/projects/{project_id}/sprints/{sprint_id}/tasks/{task_id}"
_HANDOFF_RESPONSE_ADAPTER: TypeAdapter[HandoffResponseTransportRequest] = TypeAdapter(
    cast(Any, HandoffResponseTransportRequest)
)


def _revision(value: int | float) -> int:
    if isinstance(value, bool) or value < 0 or value > (1 << 53) - 1 or not math.isfinite(value):
        raise HTTPException(422, "Invalid revision")
    revision = int(value)
    if revision != value:
        raise HTTPException(422, "Invalid revision")
    return revision


def _require_method(request: Request, method: str) -> None:
    if request.method != method:
        raise HTTPException(405, "Method not allowed")


def _require_bound_route(request: Request, route: str, method: str, **scope: str) -> None:
    _require_method(request, method)
    registered = request.scope.get("route")
    if not isinstance(registered, APIRoute) or registered.path != route:
        raise HTTPException(404, "Collaboration route not found")
    for key, value in scope.items():
        if not value or value != value.strip() or request.path_params.get(key) != value:
            raise HTTPException(400, "Collaboration route scope mismatch")


def _discussion_query(
    request: Request,
    product_id: str | None,
    project_id: str | None,
    sprint_id: str | None,
) -> WorkDiscussionTransportQuery:
    query = request.query_params
    names = ("productId", "projectId", "sprintId")
    if set(query.keys()) - set(names) or any(len(query.getlist(name)) > 1 for name in names):
        raise HTTPException(422, "Discussion context parameters must not repeat")
    if product_id and product_id == product_id.strip() and project_id is None and sprint_id is None:
        return {"productId": product_id}
    if (
        product_id is None
        and project_id and project_id == project_id.strip()
        and sprint_id and sprint_id == sprint_id.strip()
    ):
        return {"projectId": project_id, "sprintId": sprint_id}
    raise HTTPException(422, "Provide a Product or Project/Sprint discussion context")


def _message_response(
    message: EpicOrTaskDiscussionServerRecord,
) -> WorkMessageTransportResponse:
    flag: Literal["blocker", "reassignment", "review"] | None
    if message.flag is None:
        flag = None
    elif message.flag is WorkMessageFlagServerCategory.BLOCKER:
        flag = "blocker"
    elif message.flag is WorkMessageFlagServerCategory.REASSIGNMENT:
        flag = "reassignment"
    elif message.flag is WorkMessageFlagServerCategory.REVIEW:
        flag = "review"
    else:
        raise ValueError("Unsupported work message flag")

    created = message.created_at_utc
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return WorkMessageTransportResponse(
        id=message.id,
        ownerType=message.owner_type,
        ownerId=message.owner_id,
        authorId=message.author_id,
        body=message.body,
        flag=flag,
        createdAtUtc=created.astimezone(timezone.utc).isoformat(),
    )


def _blocker_response(
    task: TaskDeliveryExecutionServerRecord,
) -> TaskBlockerTransportResponse:
    return TaskBlockerTransportResponse(
        taskId=task.id,
        blocked=task.blocked,
        revision=task.revision,
    )


def _activity_response(
    activity: CanonicalWorkActivityServerRecord,
) -> TaskActivityTransportResponse:
    if activity.object_type != "task":
        raise ValueError("Collaboration activity must belong to a Task")
    recorded = activity.recorded_at_utc
    if recorded.tzinfo is None:
        recorded = recorded.replace(tzinfo=timezone.utc)
    return TaskActivityTransportResponse(
        id=activity.id,
        objectType="task",
        objectId=activity.object_id,
        actorId=activity.actor_id,
        action=activity.action,
        before=activity.before,
        after=activity.after,
        recordedAtUtc=recorded.astimezone(timezone.utc).isoformat(),
    )


def _ownership_response(
    task: TaskDeliveryExecutionServerRecord,
) -> TaskOwnershipTransportResponse:
    return TaskOwnershipTransportResponse(
        taskId=task.id,
        ownerId=task.owner_id,
        reassignmentPending=task.reassignment_pending,
        reassignmentOriginalOwnerId=task.reassignment_original_owner_id,
        revision=task.revision,
    )


def _ownership_values(task: TaskDeliveryExecutionServerRecord) -> dict[str, JsonValue]:
    return {
        "owner_id": task.owner_id,
        "reassignment_pending": task.reassignment_pending,
        "reassignment_original_owner_id": task.reassignment_original_owner_id,
    }


class CollaborationController:
    """Own protected discussion and transaction-scoped Task collaboration."""

    def __init__(
        self,
        persistence: SqlAlchemyPersistenceBoundary,
        protected_request: FastApiProtectedRequestDependency,
        authorization: AuthorizationDecisionProducer,
        authorized_content: AuthorizedContentRetrievalController,
    ) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._authorization = authorization
        self._authorized_content = authorized_content
        self._product = ProductHierarchyAndOwnershipDataAccessManager()
        self._work = WorkMessagesAndActivityDataAccessManager()
        self._outbox = LiveInvalidationOutboxDataAccessManager()

    def _admit(self, request: Request, workspace_id: str) -> AdmittedRequestContext:
        #  FastAPI runs these synchronous handlers in its worker pool.
        context = asyncio.run(self._protected_request.protectedRequest(request))
        if context.workspace_id != workspace_id:
            raise HTTPException(403, "Workspace context does not match")
        return context

    def _discussion_decision(
        self,
        session: Session,
        context: AdmittedRequestContext,
        workspace_id: str,
        object_type: _ObjectType,
        object_id: str,
        *,
        posting: bool,
        selection: WorkDiscussionTransportQuery | None = None,
    ) -> ScopedAccessDecisionServerValue:
        if context.workspace_id != workspace_id:
            raise HTTPException(403, "Workspace context mismatch")
        if not object_id or object_id != object_id.strip() or selection is None:
            raise HTTPException(422, "Invalid discussion scope")
        state = self._authorization._current_workspace_session(session, context, workspace_id)
        if state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(403 if state == AccessDecisionServerCategory.DENIED else 503,
                                "Workspace session unavailable")
        sprint_state: str | None = None
        if "productId" in selection:
            product_id = cast(dict[str, str], selection)["productId"]
            if not product_id or product_id != product_id.strip() or set(selection) != {"productId"}:
                raise HTTPException(422, "Invalid Product discussion scope")
            scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            owner = self._product.readInspectionObject(session, workspace_id=workspace_id,
                object_type=object_type, object_id=object_id, product_id=product_id, project_id=None, sprint_id=None)
            checks = [("product_read", "product", product_id, None),
                      ("product_read", "product", product_id, "id")]
            object_action = "product_read"
        else:
            project_id, sprint_id = selection.get("projectId"), selection.get("sprintId")
            if (object_type != "task" or set(selection) != {"projectId", "sprintId"}
                    or not isinstance(project_id, str) or not project_id or project_id != project_id.strip()
                    or not isinstance(sprint_id, str) or not sprint_id or sprint_id != sprint_id.strip()):
                raise HTTPException(422, "Invalid delivery discussion scope")
            scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
            owner = self._product.readInspectionObject(session, workspace_id=workspace_id,
                object_type="task", object_id=object_id, product_id=None, project_id=project_id, sprint_id=sprint_id)
            sprint_state = session.execute(text("""
                SELECT s.state FROM sprints s JOIN sprint_teams st ON st.sprint_id=s.id
                JOIN project_team_associations a ON a.workspace_id=s.workspace_id AND a.project_id=s.project_id
                  AND a.team_id=st.team_id
                WHERE s.workspace_id=:workspace_id AND s.project_id=:project_id AND s.id=:sprint_id
            """), {"workspace_id": workspace_id, "project_id": project_id, "sprint_id": sprint_id}).scalar_one_or_none()
            checks = [("project_read", "project", project_id, None), ("project_read", "project", project_id, "id"),
                      ("sprint_read", "sprint", sprint_id, None), ("sprint_read", "sprint", sprint_id, "id")]
            object_action = "delivery_work_read"
        checks.extend((object_action, object_type, object_id, field) for field in (None, "id", "revision"))
        for action, kind, target, field in checks:
            self._require_discussion_disclosure(self._checked_discussion_decision(
                session, context, scope, action, kind, target, field=field))
        if owner is None:
            raise HTTPException(404, "Discussion owner not found in context")
        if scope.kind == "project":
            self._require_discussion_disclosure(self._checked_discussion_decision(
                session, context, scope, "delivery_work_read", "task", object_id, relationship="sprint"))
            if sprint_state is None:
                raise HTTPException(404, "Sprint context not found")
        action = "comment_create" if posting else "discussion_read"
        decision = self._checked_discussion_decision(session, context, scope, action, object_type, object_id)
        if posting and sprint_state is not None and sprint_state not in ("draft", "planned", "active"):
            return replace(decision, decision=AccessDecisionServerCategory.DENIED)
        if not posting:
            self._require_discussion_disclosure(decision)
        return decision

    def _checked_discussion_decision(
        self, session: Session, context: AdmittedRequestContext, scope: SecurityResourceScopeServerValue,
        action: str, kind: str, target: str, *, field: str | None = None, relationship: str | None = None,
    ) -> ScopedAccessDecisionServerValue:
        decision = self._authorization.evaluate(scope, action, session=session, principal_id=context.account_id,
            resource_kind=kind, resource_id=target, field=field, relationship=relationship)
        if (decision.principal_id != context.account_id or decision.workspace_id != scope.workspace_id
                or decision.action != action or decision.resource_kind != kind or decision.resource_id != target
                or decision.field != field or decision.relationship != relationship or decision.restrictions):
            raise HTTPException(503, "Discussion authorization scope unavailable")
        return decision

    @staticmethod
    def _require_discussion_disclosure(decision: ScopedAccessDecisionServerValue) -> None:
        if decision.decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(403, "Discussion disclosure denied")
        if decision.decision != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(503, "Discussion disclosure unavailable")

    def _task_decision(
        self,
        session: Session,
        context: AdmittedRequestContext,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        action: _TaskAction,
    ) -> None:
        if context.workspace_id != workspace_id:
            raise HTTPException(403, "Workspace context mismatch")
        state = self._authorization._current_workspace_session(session, context, workspace_id)
        if state == AccessDecisionServerCategory.DENIED:
            raise HTTPException(403, "Workspace session denied")
        if state != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(503, "Workspace session unavailable")
        scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
        disclosure = [("project_read", "project", project_id, None), ("project_read", "project", project_id, "id"),
                      ("sprint_read", "sprint", sprint_id, None), ("sprint_read", "sprint", sprint_id, "id"),
                      ("sprint_read", "sprint", sprint_id, "state")]
        fields = (None, "id", "revision", "blocked") if action in ("set_blocker", "resolve_blocker") else (
            None, "id", "revision", "ownerId", "reassignmentPending", "reassignmentOriginalOwnerId")
        disclosure.extend(("delivery_work_read", "task", task_id, field) for field in fields)
        for read_action, kind, target, field in disclosure:
            self._require_discussion_disclosure(self._checked_discussion_decision(
                session, context, scope, read_action, kind, target, field=field))
        self._require_discussion_disclosure(self._checked_discussion_decision(
            session, context, scope, "delivery_work_read", "task", task_id, relationship="sprint"))
        task = self._product.readInspectionObject(session, workspace_id=workspace_id, object_type="task",
            object_id=task_id, product_id=None, project_id=project_id, sprint_id=sprint_id)
        if not isinstance(task, TaskDeliveryExecutionServerRecord):
            raise HTTPException(404, "Task is not admitted to the selected Sprint")
        sprint_state = session.execute(text(
            "SELECT s.state FROM sprints s JOIN sprint_teams st ON st.sprint_id=s.id "
            "JOIN project_team_associations a ON a.workspace_id=s.workspace_id AND a.project_id=s.project_id "
            "AND a.team_id=st.team_id WHERE s.workspace_id=:workspace_id AND s.project_id=:project_id AND s.id=:sprint_id"
        ), {"workspace_id": workspace_id, "project_id": project_id, "sprint_id": sprint_id}).scalar_one_or_none()
        if sprint_state not in ("draft", "planned", "active"):
            raise HTTPException(409, "Sprint is not open for Task collaboration")
        decision = self._authorization.evaluate(scope, action, session=session, principal_id=context.account_id,
            resource_kind="task", resource_id=task_id)
        if (decision.principal_id != context.account_id or decision.workspace_id != workspace_id
                or decision.action != action or decision.resource_kind != "task" or decision.resource_id != task_id
                or decision.field is not None or decision.relationship is not None or decision.restrictions):
            raise HTTPException(503, "Task collaboration decision unavailable")
        if decision.decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(403, "Task collaboration denied")
        if decision.decision != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(503, "Task collaboration decision unavailable")

    def _require_comment_action(
        self, decision: ScopedAccessDecisionServerValue
    ) -> None:
        if (decision.action != "comment_create" or decision.field is not None
                or decision.relationship is not None or decision.restrictions):
            raise HTTPException(503, "Comment action decision unavailable")
        if decision.decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(403, "Comment denied")
        if decision.decision != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(503, "Comment authorization unavailable")

    def _require_recipient(
        self,
        session: Session,
        context: AdmittedRequestContext,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        recipient_id: str,
        action: Literal["handoff", "managed_owner"],
    ) -> None:
        selection = TaskRecipientSelection(workspace_id, project_id, sprint_id, task_id)
        choices = self._authorized_content.readTaskRecipientsInTransaction(
            session, context, selection, required_action=action, selected_recipient_id=recipient_id,
        )
        if not any(choice["accountId"] == recipient_id for choice in choices["recipients"]):
            raise HTTPException(403, "Recipient is not eligible in the selected Task scope")

    @staticmethod
    def _handoff_cue(
        workspace_id: str, project_id: str, sprint_id: str, task_id: str
    ) -> InvalidationCueInput:
        kind, scope = handoff_invalidation(workspace_id, project_id, sprint_id, task_id)
        return InvalidationCueInput(workspace_id=workspace_id, kind=kind, scope=scope)

    @staticmethod
    def _collaboration_cue(workspace_id: str, project_id: str, sprint_id: str, task_id: str) -> InvalidationCueInput:
        kind, scope = task_collaboration_invalidation(project_id, sprint_id, task_id)
        return InvalidationCueInput(workspace_id=workspace_id, kind=kind, scope=scope)

    def _delivery_task(
        self,
        session: Session,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        expected_revision: int,
    ) -> tuple[TaskDeliveryExecutionServerRecord, SprintLifecycleServerCategory]:
        record = self._product.readObject(
            session,
            workspace_id=workspace_id,
            object_type="task",
            object_id=task_id,
            product_id=None,
            project_id=project_id,
            sprint_id=sprint_id,
        )
        if not isinstance(record, TaskDeliveryExecutionServerRecord):
            raise HTTPException(404, "Task not found in delivery context")

        state = session.execute(
            text(
                """
                SELECT s.state
                FROM sprints AS s
                JOIN sprint_tasks AS st ON st.sprint_id = s.id
                JOIN sprint_stories AS ss
                  ON ss.sprint_id = st.sprint_id AND ss.story_id = st.story_id
                WHERE s.workspace_id = :workspace_id
                  AND s.project_id = :project_id
                  AND s.id = :sprint_id
                  AND st.task_id = :task_id
                  AND st.story_id = :story_id
                  AND st.removed_at_utc IS NULL
                  AND ss.removed_at_utc IS NULL
                """
            ),
            {
                "workspace_id": workspace_id,
                "project_id": project_id,
                "sprint_id": sprint_id,
                "task_id": task_id,
                "story_id": record.story_id,
            },
        ).scalar_one_or_none()
        if state is None:
            raise HTTPException(404, "Task not admitted to Sprint")
        if record.revision != expected_revision:
            raise HTTPException(409, "Task revision conflict")
        return record, SprintLifecycleServerCategory(state)

    def readDiscussion(
        self,
        request: Request,
        workspace_id: str,
        object_type: _ObjectType,
        object_id: str,
        productId: str | None = None,
        projectId: str | None = None,
        sprintId: str | None = None,
    ) -> CanonicalDiscussionBrowserProjection:
        _require_bound_route(request, _DISCUSSION_ROUTE, "GET", workspace_id=workspace_id,
                             object_type=object_type, object_id=object_id)
        context = self._admit(request, workspace_id)
        if object_type not in ("epic", "task"):
            raise HTTPException(422, "Discussion requires an Epic or Task")
        selection = _discussion_query(request, productId, projectId, sprintId)
        if object_type == "epic" and "projectId" in selection:
            raise HTTPException(422, "Delivery discussion requires a Task")

        def read(session: Session) -> CanonicalDiscussionBrowserProjection:
            self._discussion_decision(
                session, context, workspace_id, object_type, object_id,
                posting=False, selection=selection,
            )
            if "productId" in selection:
                product_id = cast(dict[str, str], selection)["productId"]
                project_id = sprint_id = None
                scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
            else:
                product_id = None
                project_id = cast(dict[str, str], selection)["projectId"]
                sprint_id = cast(dict[str, str], selection)["sprintId"]
                scope = SecurityResourceScopeServerValue(workspace_id, "project", project_id)
            for field in ("id", "authorId", "body", "flag", "recordedAtUtc"):
                self._require_discussion_disclosure(self._checked_discussion_decision(
                    session, context, scope, "discussion_read", object_type, object_id, field=field))
            owner = self._product.readInspectionObject(session, workspace_id=workspace_id, object_type=object_type,
                object_id=object_id, product_id=product_id, project_id=project_id, sprint_id=sprint_id)
            if owner is None:
                raise HTTPException(404, "Discussion owner not found")
            if type(owner.revision) is not int or not 0 <= owner.revision <= (1 << 53) - 1:
                raise HTTPException(503, "Discussion owner revision unavailable")

            def author_disclosure(author_id: str) -> AccessDecisionServerCategory:
                workspace = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
                try:
                    values = [self._checked_discussion_decision(session, context, workspace,
                        "workspace_account_read", "account", author_id, field=field).decision
                        for field in (None, "id", "name")]
                except HTTPException:
                    return AccessDecisionServerCategory.UNAVAILABLE
                if AccessDecisionServerCategory.DENIED in values:
                    return AccessDecisionServerCategory.DENIED
                if AccessDecisionServerCategory.UNAVAILABLE in values:
                    return AccessDecisionServerCategory.UNAVAILABLE
                return AccessDecisionServerCategory.ALLOWED

            read_scope = DiscussionReadScope(actor_id=context.account_id, workspace_id=workspace_id,
                owner_type=object_type, owner_id=object_id, product_id=product_id,
                project_id=project_id, sprint_id=sprint_id, author_disclosure=author_disclosure)
            try:
                rows = self._work.readDiscussion(session, read_scope)
            except LookupError as exc:
                raise HTTPException(404, "Discussion owner changed") from exc
            except ValueError as exc:
                raise HTTPException(503, "Discussion records unavailable") from exc
            messages = [{"id": row.message.id, "authorId": row.message.author_id,
                         "authorUsername": row.author_username, "body": row.message.body,
                         "flag": None if row.message.flag is None else row.message.flag.value,
                         "createdAtUtc": row.message.created_at_utc.isoformat()} for row in rows]
            posting = self._discussion_decision(session, context, workspace_id, object_type, object_id,
                                                 posting=True, selection=selection)
            if posting.decision == AccessDecisionServerCategory.ALLOWED:
                body_decision = self._checked_discussion_decision(session, context, scope,
                    "comment_create", object_type, object_id, field="body")
                if body_decision.decision != AccessDecisionServerCategory.ALLOWED:
                    posting = replace(posting, decision=body_decision.decision)
            posting_control = ScopedControlAccessBrowserProjection(actorId=context.account_id, workspaceId=workspace_id,
                resourceId=object_id, action="comment_create", field=None, relationship=None,
                decision=cast(Literal["allowed", "denied", "unavailable"], posting.decision.value),
                resourceRevision=owner.revision, workflowRevision=None, permittedWorkflowDestinations=[])
            return CanonicalDiscussionBrowserProjection.model_validate({"actorId": context.account_id,
                "workspaceId": workspace_id, "ownerType": object_type, "ownerId": object_id,
                "messages": messages, "postingControl": posting_control})

        return self._persistence.runReadOnly(read)

    def createComment(
        self,
        request: Request,
        workspace_id: str,
        object_type: _ObjectType,
        object_id: str,
        body: WorkCommentTransportRequest,
    ) -> WorkMessageTransportResponse:
        _require_bound_route(request, _DISCUSSION_ROUTE, "POST", workspace_id=workspace_id,
                             object_type=object_type, object_id=object_id)
        context = self._admit(request, workspace_id)
        if object_type not in ("epic", "task"):
            raise HTTPException(422, "Comments require an Epic or Task")
        if not body.body.strip():
            raise HTTPException(422, "Comment body must not be blank")
        if body.flag == "review" and object_type != "task":
            raise HTTPException(422, "Review messages require a Task")
        expected_revision = _revision(body.revision)
        comment_context = body.context
        if isinstance(comment_context, WorkCommentProductContext):
            if not comment_context.productId or comment_context.productId != comment_context.productId.strip():
                raise HTTPException(422, "Product context is required")
            selection: WorkDiscussionTransportQuery = {"productId": comment_context.productId}
        else:
            if object_type != "task":
                raise HTTPException(422, "Delivery comments require a Task")
            if (not comment_context.projectId or comment_context.projectId != comment_context.projectId.strip()
                    or not comment_context.sprintId or comment_context.sprintId != comment_context.sprintId.strip()):
                raise HTTPException(422, "Project and Sprint context are required")
            selection = {
                "projectId": comment_context.projectId,
                "sprintId": comment_context.sprintId,
            }

        def write(session: Session) -> WorkMessageTransportResponse:
            decision = self._discussion_decision(
                session, context, workspace_id, object_type, object_id,
                posting=True, selection=selection,
            )
            if decision.workspace_id != workspace_id:
                raise HTTPException(403, "Comment decision workspace does not match")
            self._require_comment_action(decision)
            if isinstance(comment_context, WorkCommentProductContext):
                scope = SecurityResourceScopeServerValue(workspace_id, "workspace", workspace_id)
                object_action = "product_read"
            else:
                scope = SecurityResourceScopeServerValue(workspace_id, "project", comment_context.projectId)
                object_action = "delivery_work_read"
            for field in (("body", "flag") if body.flag is not None else ("body",)):
                self._require_discussion_disclosure(self._checked_discussion_decision(
                    session, context, scope, "comment_create", object_type, object_id, field=field))
            if body.flag == "review":
                self._require_discussion_disclosure(self._checked_discussion_decision(
                    session, context, scope, object_action, "task", object_id, field="workflowStatus"))
            if isinstance(comment_context, WorkCommentProductContext):
                owner = self._product.readObject(
                    session, workspace_id=workspace_id, object_type=object_type,
                    object_id=object_id, product_id=comment_context.productId,
                    project_id=None, sprint_id=None,
                )
                if owner is None:
                    raise HTTPException(404, "Comment owner not found in Product")
                if owner.revision != expected_revision:
                    raise HTTPException(409, "Comment owner revision conflict")
            else:
                self._delivery_task(
                    session, workspace_id, comment_context.projectId,
                    comment_context.sprintId, object_id, expected_revision,
                )
            message = EpicOrTaskDiscussionServerRecord(
                id=str(uuid4()),
                owner_type=object_type,
                owner_id=object_id,
                author_id=context.account_id,
                body=body.body,
                flag=(
                    WorkMessageFlagServerCategory.REVIEW
                    if body.flag == "review"
                    else None
                ),
                created_at_utc=datetime.now(timezone.utc),
            )
            return self.saveComment(session, message, decision)

        return self._persistence.runTransaction(write)

    def handleDiscussion(
        self,
        request: Request,
        workspace_id: str,
        object_type: _ObjectType,
        object_id: str,
        body: WorkCommentTransportRequest | None = None,
    ) -> CanonicalDiscussionBrowserProjection | WorkMessageTransportResponse:
        if request.method == "GET":
            if body is not None:
                raise HTTPException(422, "Discussion GET must not have a body")
            return self.readDiscussion(
                request, workspace_id, object_type, object_id,
                request.query_params.get("productId"),
                request.query_params.get("projectId"),
                request.query_params.get("sprintId"),
            )
        if request.method == "POST":
            if body is None:
                raise HTTPException(422, "Comment body is required")
            return self.createComment(
                request, workspace_id, object_type, object_id, body
            )
        raise HTTPException(405, "Method not allowed")

    def saveComment(
        self,
        session: Session,
        message: EpicOrTaskDiscussionServerRecord,
        decision: ScopedAccessDecisionServerValue,
    ) -> WorkMessageTransportResponse:
        if message.owner_type not in ("epic", "task"):
            raise HTTPException(422, "Comments require an Epic or Task")
        if not message.body.strip():
            raise HTTPException(422, "Comment body must not be blank")
        if (not message.id or message.id != message.id.strip() or not message.owner_id
                or message.owner_id != message.owner_id.strip() or not message.author_id
                or message.author_id != message.author_id.strip() or message.created_at_utc.utcoffset() is None):
            raise HTTPException(422, "Invalid comment identity or timestamp")
        if message.flag not in (None, WorkMessageFlagServerCategory.REVIEW):
            raise HTTPException(422, "Invalid comment flag")
        if message.flag is WorkMessageFlagServerCategory.REVIEW and message.owner_type != "task":
            raise HTTPException(422, "Review messages require a Task")
        if (
            decision.principal_id != message.author_id
            or decision.workspace_id is None
            or decision.resource_kind != message.owner_type
            or decision.resource_id != message.owner_id
        ):
            raise HTTPException(403, "Comment decision does not match")
        if decision.decision is AccessDecisionServerCategory.DENIED:
            raise HTTPException(403, "Comment denied")
        if decision.decision is not AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(503, "Comment authorization unavailable")

        self._require_comment_action(decision)
        record = self._product.readObject(
            session,
            workspace_id=decision.workspace_id,
            object_type=message.owner_type,
            object_id=message.owner_id,
            product_id=None,
            project_id=None,
            sprint_id=None,
        )
        if record is None:
            raise HTTPException(404, "Comment owner not found")
        if message.flag is WorkMessageFlagServerCategory.REVIEW:
            if not isinstance(record, TaskDeliveryExecutionServerRecord):
                raise HTTPException(422, "Review messages require a Task")
            if record.execution.workflow_status is not TaskWorkflowServerCategory.REVIEW:
                raise HTTPException(422, "Task is not in Review")
        return _message_response(self._work.createMessage(session, message))

    def setBlocker(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        body: TaskBlockerTransportRequest,
    ) -> TaskBlockerSetTransportResponse:
        result = self.commitBlocker(
            request,
            workspace_id,
            project_id,
            sprint_id,
            task_id,
            _revision(body.revision),
            body.reason,
        )
        return TaskBlockerSetTransportResponse(
            **_blocker_response(result.task).model_dump(),
            blockerMessage=_message_response(result.blocker_message),
            activity=_activity_response(result.activity),
        )

    def commitBlocker(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        revision: int,
        reason: str | None,
    ) -> CommittedTaskBlockerServerAggregate:
        _require_bound_route(request, _TASK_ROUTE + "/blocker", "POST", workspace_id=workspace_id,
                             project_id=project_id, sprint_id=sprint_id, task_id=task_id)
        context = self._admit(request, workspace_id)
        expected_revision = _revision(revision)
        if expected_revision >= (1 << 53) - 1:
            raise HTTPException(409, "Task revision cannot advance")
        normalized_reason = reason if reason is not None and reason.strip() else _NO_BLOCKER_REASON

        def write(session: Session) -> CommittedTaskBlockerServerAggregate:
            self._task_decision(
                session, context, workspace_id, project_id, sprint_id, task_id,
                "set_blocker",
            )
            before, _state = self._delivery_task(
                session, workspace_id, project_id, sprint_id, task_id,
                expected_revision,
            )
            if before.blocked:
                raise HTTPException(409, "Task is already blocked")
            after = self._product.saveTask(
                session,
                task=replace(before, blocked=True),
                expected_revision=expected_revision,
            )
            message, activity = self._work.recordBlockerMessageAndActivity(
                session,
                before,
                after,
                context.account_id,
                normalized_reason,
                datetime.now(timezone.utc),
            )
            self._outbox.recordCue(session, self._collaboration_cue(workspace_id, project_id, sprint_id, task_id))
            return CommittedTaskBlockerServerAggregate(
                task=after, blocker_message=message, activity=activity
            )

        return self._persistence.runTransaction(write)

    def resolveBlocker(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        body: TaskRevisionTransportRequest,
    ) -> TaskBlockerTransportResponse:
        _require_bound_route(request, _TASK_ROUTE + "/blocker", "DELETE", workspace_id=workspace_id,
                             project_id=project_id, sprint_id=sprint_id, task_id=task_id)
        context = self._admit(request, workspace_id)
        expected_revision = _revision(body.revision)
        if expected_revision >= (1 << 53) - 1:
            raise HTTPException(409, "Task revision cannot advance")

        def write(session: Session) -> TaskDeliveryExecutionServerRecord:
            self._task_decision(
                session, context, workspace_id, project_id, sprint_id, task_id,
                "resolve_blocker",
            )
            before, _state = self._delivery_task(
                session, workspace_id, project_id, sprint_id, task_id,
                expected_revision,
            )
            if not before.blocked:
                raise HTTPException(409, "Task is not blocked")
            after = self._product.clearBlocker(
                session, task_id=task_id, expected_revision=expected_revision
            )
            self._outbox.recordCue(session, self._collaboration_cue(workspace_id, project_id, sprint_id, task_id))
            return after

        return _blocker_response(self._persistence.runTransaction(write))

    def handleBlocker(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        body: dict[str, JsonValue],
    ) -> TaskBlockerTransportResponse:
        try:
            if request.method == "POST":
                set_body = TaskBlockerTransportRequest.model_validate(body)
                return self.setBlocker(
                    request, workspace_id, project_id, sprint_id, task_id, set_body
                )
            if request.method == "DELETE":
                resolve_body = TaskRevisionTransportRequest.model_validate(body)
                return self.resolveBlocker(
                    request, workspace_id, project_id, sprint_id, task_id, resolve_body
                )
        except ValidationError as exc:
            raise HTTPException(422, "Invalid blocker request") from exc
        raise HTTPException(405, "Method not allowed")

    def handoff(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        body: ContributorHandoffTransportRequest,
    ) -> TaskHandoffTransportResponse:
        result = self.commitOwnershipChange(
            request, workspace_id, project_id, sprint_id, task_id, body
        )
        if not isinstance(result, CommittedTaskHandoffServerAggregate):
            raise RuntimeError("Handoff returned an incompatible result")
        return TaskHandoffTransportResponse(
            **_ownership_response(result.task).model_dump(),
            reassignmentMessage=_message_response(result.reassignment_message),
            activity=_activity_response(result.activity),
        )

    def respondToHandoff(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        body: HandoffResponseTransportRequest,
    ) -> TaskOwnershipTransportResponse:
        result = self.commitOwnershipChange(
            request, workspace_id, project_id, sprint_id, task_id, body
        )
        if not isinstance(result, TaskDeliveryExecutionServerRecord):
            raise RuntimeError("Handoff response returned an incompatible result")
        return _ownership_response(result)

    def changeManagedOwner(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        body: ManagedTaskOwnerTransportRequest,
    ) -> TaskOwnershipTransportResponse:
        result = self.commitOwnershipChange(
            request, workspace_id, project_id, sprint_id, task_id, body
        )
        if not isinstance(result, TaskDeliveryExecutionServerRecord):
            raise RuntimeError("Managed-owner change returned an incompatible result")
        return _ownership_response(result)

    def handleOwnershipChange(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        body: dict[str, JsonValue],
    ) -> TaskOwnershipTransportResponse:
        route = request.scope.get("route")
        path = route.path if isinstance(route, APIRoute) else ""
        try:
            if request.method == "POST" and path == _TASK_ROUTE + "/handoffs":
                handoff_body = ContributorHandoffTransportRequest.model_validate(body)
                return self.handoff(
                    request, workspace_id, project_id, sprint_id, task_id, handoff_body
                )
            if request.method == "POST" and path == _TASK_ROUTE + "/handoff-responses":
                response_body = _HANDOFF_RESPONSE_ADAPTER.validate_python(body)
                return self.respondToHandoff(
                    request, workspace_id, project_id, sprint_id, task_id, response_body
                )
            if request.method == "PUT" and path == _TASK_ROUTE + "/managed-owner":
                owner_body = ManagedTaskOwnerTransportRequest.model_validate(body)
                return self.changeManagedOwner(
                    request, workspace_id, project_id, sprint_id, task_id, owner_body
                )
        except ValidationError as exc:
            raise HTTPException(422, "Invalid ownership request") from exc
        raise HTTPException(405, "Method or ownership route not allowed")

    def commitOwnershipChange(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        body: _OwnershipBody,
    ) -> CommittedTaskHandoffServerAggregate | TaskDeliveryExecutionServerRecord:
        if isinstance(body, ContributorHandoffTransportRequest):
            _require_bound_route(request, _TASK_ROUTE + "/handoffs", "POST", workspace_id=workspace_id,
                                 project_id=project_id, sprint_id=sprint_id, task_id=task_id)
            if not body.reason.strip():
                raise HTTPException(422, "Handoff reason must not be blank")
            action: _TaskAction = "handoff"
        elif isinstance(body, ManagedTaskOwnerTransportRequest):
            _require_bound_route(request, _TASK_ROUTE + "/managed-owner", "PUT", workspace_id=workspace_id,
                                 project_id=project_id, sprint_id=sprint_id, task_id=task_id)
            action = "managed_owner"
        else:
            _require_bound_route(request, _TASK_ROUTE + "/handoff-responses", "POST", workspace_id=workspace_id,
                                 project_id=project_id, sprint_id=sprint_id, task_id=task_id)
            action = "accept_handoff" if body.response == "accept" else "refuse_handoff"

        context = self._admit(request, workspace_id)
        expected_revision = _revision(body.revision)
        if expected_revision >= (1 << 53) - 1:
            raise HTTPException(409, "Task revision cannot advance")

        def write(
            session: Session,
        ) -> CommittedTaskHandoffServerAggregate | TaskDeliveryExecutionServerRecord:
            self._task_decision(
                session, context, workspace_id, project_id, sprint_id, task_id, action
            )
            before, _state = self._delivery_task(
                session, workspace_id, project_id, sprint_id, task_id,
                expected_revision,
            )

            if isinstance(body, ContributorHandoffTransportRequest):
                if (
                    before.owner_id != context.account_id
                    or before.reassignment_pending
                    or before.owner_id is None
                ):
                    raise HTTPException(409, "Task is not eligible for handoff")
                self._require_recipient(
                    session, context, workspace_id, project_id, sprint_id,
                    task_id, body.recipientId, "handoff",
                )
                cue_input = self._handoff_cue(
                    workspace_id, project_id, sprint_id, task_id
                )
                after = self._product.saveTask(
                    session,
                    task=replace(
                        before,
                        owner_id=body.recipientId,
                        reassignment_pending=True,
                        reassignment_original_owner_id=before.owner_id,
                    ),
                    expected_revision=expected_revision,
                )
                message, activity = self._work.recordHandoff(
                    session,
                    before,
                    after,
                    context.account_id,
                    body.reason,
                    datetime.now(timezone.utc),
                )
                cue = self._outbox.recordCue(session, cue_input)
                return CommittedTaskHandoffServerAggregate(
                    task=after,
                    reassignment_message=message,
                    activity=activity,
                    cue=cue,
                )

            if isinstance(body, ManagedTaskOwnerTransportRequest):
                self._require_recipient(
                    session, context, workspace_id, project_id, sprint_id,
                    task_id, body.recipientId, "managed_owner",
                )
                after = self._product.saveTask(
                    session,
                    task=before.with_managed_owner(body.recipientId),
                    expected_revision=expected_revision,
                )
                self._work.recordActivity(
                    session,
                    CanonicalWorkActivityServerRecord(
                        id=str(uuid4()),
                        object_type="task",
                        object_id=after.id,
                        actor_id=context.account_id,
                        action="Task owner changed",
                        before=_ownership_values(before),
                        after=_ownership_values(after),
                        recorded_at_utc=datetime.now(timezone.utc),
                    ),
                )
                self._outbox.recordCue(session, self._collaboration_cue(workspace_id, project_id, sprint_id, task_id))
                return after

            if (
                not before.reassignment_pending
                or before.owner_id != context.account_id
                or before.reassignment_original_owner_id is None
            ):
                raise HTTPException(409, "No matching pending handoff")
            owner_id = (
                before.owner_id
                if body.response == "accept"
                else before.reassignment_original_owner_id
            )
            after = self._product.saveTask(
                session,
                task=replace(
                    before,
                    owner_id=owner_id,
                    reassignment_pending=False,
                    reassignment_original_owner_id=None,
                ),
                expected_revision=expected_revision,
            )
            self._outbox.recordCue(session, self._collaboration_cue(workspace_id, project_id, sprint_id, task_id))
            return after

        return self._persistence.runTransaction(write)


# 
