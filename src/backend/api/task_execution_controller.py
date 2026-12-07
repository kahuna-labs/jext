from __future__ import annotations

import hmac
import json
import math
import re
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timezone
from typing import NoReturn, TypeGuard

import rfc8785
from anyio import from_thread
from fastapi import HTTPException, Request
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.api.transport.recoverable_commands import (
    OperationOutcomeTransportResponse,
    TaskExecutionTransportReceipt,
)
from backend.config.runtime_contracts import (
    DeliveryCalendarUnavailableError,
    delivery_calendar_date,
)
from backend.contracts.json_values import JsonValue
from backend.domain.categories import (
    AccessDecisionServerCategory,
    SprintLifecycleServerCategory,
    TaskWorkflowBrowserCategory,
    TaskWorkflowServerCategory,
)
from backend.domain.committed_aggregates import CommittedTaskExecutionServerAggregate
from backend.domain.delivery_evidence import (
    SprintScopeChangeEvidenceServerRecord,
    TaskExecutionEvidenceServerRecord,
)
from backend.domain.operations import (
    ExpectedResourceRevisionServerValue,
    RecoverableCommandEnvelopeServerValue,
    RecoverableOperationOutcomeServerRecord,
)
from backend.domain.product import TaskDeliveryExecutionServerRecord
from backend.domain.security import (
    ScopedAccessDecisionServerValue,
    SecurityResourceScopeServerValue,
)
from backend.domain.state_machines import TaskCompletionServerStateMachine
from backend.persistence.delivery_evidence_and_reporting_data_access_manager import (
    DeliveryEvidenceAndReportingDataAccessManager,
)
from backend.persistence.live_invalidation_outbox_data_access_manager import (
    InvalidationCueInput,
    LiveInvalidationOutboxDataAccessManager,
)
from backend.persistence.project_and_team_participation_data_access_manager import (
    ProjectAndTeamParticipationDataAccessManager,
)
from backend.persistence.sprint_planning_and_delivery_execution_data_access_manager import (
    SprintPlanningAndDeliveryExecutionDataAccessManager,
)
from backend.persistence.product_hierarchy_and_ownership_data_access_manager import (
    ProductHierarchyAndOwnershipDataAccessManager,
)
from backend.persistence.sql_alchemy_persistence_boundary import (
    SqlAlchemyPersistenceBoundary,
)
from backend.services.operation_outcome_service import OperationOutcomeService
from backend.services.authorization_decision_producer import (
    AuthorizationDecisionProducer,
)

__all__ = ["TaskExecutionController"]

_DIGEST = re.compile(r"sha256=[0-9a-f]{64}\Z")
_EXECUTION_KIND = "task.execution"
# These decision requests must be mapped by the authorization producer to the
# documented Task execution and recovery policies; unavailable fails closed.
_EXECUTION_ACTION = "task_execution"
_RECOVERY_ACTION = "task_execution_recovery"
_TASK_RECEIPT_ADAPTER: TypeAdapter[TaskExecutionTransportReceipt] = TypeAdapter(
    TaskExecutionTransportReceipt
)
_BROWSER_WORKFLOW: dict[TaskWorkflowServerCategory, TaskWorkflowBrowserCategory] = {
    TaskWorkflowServerCategory.BACKLOG: "backlog",
    TaskWorkflowServerCategory.IN_PROGRESS: "in_progress",
    TaskWorkflowServerCategory.REVIEW: "review",
    TaskWorkflowServerCategory.DONE: "done",
}


def _json_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON object member")
        result[key] = value
    return result


def _reject_constant(value: str) -> NoReturn:
    raise ValueError(f"Invalid JSON constant: {value}")


def _is_json_value(value: object) -> TypeGuard[JsonValue]:
    if value is None or isinstance(value, (bool, int, str)):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(_is_json_value(item) for item in value)
    if isinstance(value, dict):
        return all(
            isinstance(key, str) and _is_json_value(item) for key, item in value.items()
        )
    return False


def _is_json_object(value: object) -> TypeGuard[dict[str, JsonValue]]:
    return isinstance(value, dict) and all(
        isinstance(key, str) and _is_json_value(item) for key, item in value.items()
    )


def _wire_body(request: Request) -> dict[str, JsonValue]:
    raw = from_thread.run(request.body)
    try:
        decoded: object = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_json_pairs,
            parse_constant=_reject_constant,
        )
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="Invalid JSON object") from exc
    if not _is_json_object(decoded):
        raise HTTPException(status_code=422, detail="Invalid JSON object")
    return decoded


def _canonical_body(body: dict[str, JsonValue]) -> bytes:
    try:
        return rfc8785.dumps(body)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=422, detail="Envelope cannot be canonicalized"
        ) from exc


def _single_header(request: Request, name: str) -> str:
    values = request.headers.getlist(name)
    if len(values) != 1 or not values[0] or values[0] != values[0].strip():
        raise HTTPException(status_code=400, detail=f"Invalid {name} header")
    return values[0]


def _receipt(
    task: TaskDeliveryExecutionServerRecord,
    operation_id: str,
    project_id: str,
    sprint_id: str,
) -> TaskExecutionTransportReceipt:
    return {
        "operationId": operation_id,
        "projectId": project_id,
        "sprintId": sprint_id,
        "taskId": task.id,
        "workflowStatus": _BROWSER_WORKFLOW[task.execution.workflow_status],
        "completionPercentage": task.execution.completion_percentage,
        "completed": task.execution.completed,
        "revision": task.revision,
    }


class TaskExecutionController:
    """Own protected execution commands, recovery and estimate evidence."""

    def __init__(
        self,
        persistence: SqlAlchemyPersistenceBoundary,
        protected_request: FastApiProtectedRequestDependency,
    ) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._product = ProductHierarchyAndOwnershipDataAccessManager()
        self._evidence = DeliveryEvidenceAndReportingDataAccessManager()
        self._outbox = LiveInvalidationOutboxDataAccessManager()
        self._participation = ProjectAndTeamParticipationDataAccessManager()
        self._sprints = SprintPlanningAndDeliveryExecutionDataAccessManager()
        self._authorization = AuthorizationDecisionProducer()
        self._outcomes = OperationOutcomeService()

    def _admit(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
    ) -> AdmittedRequestContext:
        context = from_thread.run(self._protected_request.protectedRequest, request)
        if context.workspace_id != workspace_id:
            raise HTTPException(status_code=403, detail="Workspace context mismatch")
        expected = {
            "workspace_id": workspace_id,
            "project_id": project_id,
            "sprint_id": sprint_id,
            "task_id": task_id,
        }
        if any(
            request.path_params.get(key) != value for key, value in expected.items()
        ):
            raise HTTPException(status_code=400, detail="Request path scope mismatch")
        return context

    def _require_participation(
        self,
        session: Session,
        context: AdmittedRequestContext,
        workspace_id: str,
        project_id: str,
    ) -> None:
        facts = self._participation.reads(
            session, workspace_id=workspace_id, project_id=project_id
        )
        if facts.unassociated_projects or len(facts.projects) != 1:
            raise HTTPException(
                status_code=503, detail="Project participation is unavailable"
            )
        team_id = facts.projects[0].team_id
        teams = [team for team in facts.teams if team.id == team_id]
        if len(teams) != 1:
            raise HTTPException(status_code=503, detail="Project Team is unavailable")
        if context.account_id not in teams[0].member_account_ids:
            raise HTTPException(status_code=403, detail="Project participation denied")

    def _decision(
        self,
        session: Session,
        context: AdmittedRequestContext,
        workspace_id: str,
        project_id: str,
        task_id: str,
        action: str,
        field: str | None = None,
    ) -> ScopedAccessDecisionServerValue:
        decision = self._authorization.evaluate(
            SecurityResourceScopeServerValue(workspace_id, "project", project_id),
            action,
            session=session,
            principal_id=context.account_id,
            resource_kind="task",
            resource_id=task_id,
            field=field,
        )
        if (
            decision.principal_id != context.account_id
            or decision.workspace_id != workspace_id
            or decision.resource_kind != "task"
            or decision.resource_id != task_id
            or decision.action != action
            or decision.field != field
            or decision.relationship is not None
            or decision.restrictions
        ):
            raise HTTPException(
                status_code=503, detail="Task authorization is unavailable"
            )
        if decision.decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(status_code=403, detail="Task action denied")
        if decision.decision != AccessDecisionServerCategory.ALLOWED:
            raise HTTPException(
                status_code=503, detail="Task authorization is unavailable"
            )
        return decision

    def _require_recovery_authority(
        self,
        session: Session,
        context: AdmittedRequestContext,
        workspace_id: str,
        project_id: str,
        task_id: str,
    ) -> None:
        self._require_participation(session, context, workspace_id, project_id)
        self._decision(
            session, context, workspace_id, project_id, task_id, _RECOVERY_ACTION
        )

    @staticmethod
    def _outcome_receipt(
        outcome: RecoverableOperationOutcomeServerRecord,
    ) -> TaskExecutionTransportReceipt | None:
        if outcome.state == "rejected" and outcome.receipt is None:
            return None
        if outcome.state != "confirmed" or outcome.receipt is None:
            raise HTTPException(status_code=503, detail="Task outcome is unavailable")
        try:
            receipt = _TASK_RECEIPT_ADAPTER.validate_python(
                outcome.receipt, strict=True
            )
        except ValidationError as exc:
            raise HTTPException(
                status_code=503, detail="Task outcome is unavailable"
            ) from exc
        if (
            receipt != outcome.receipt
            or not math.isfinite(receipt["completionPercentage"])
            or not 0 <= receipt["completionPercentage"] <= 100
            or receipt["completed"] != (receipt["completionPercentage"] == 100)
            or (receipt["workflowStatus"] == "done") != receipt["completed"]
            or receipt["revision"] < 0
        ):
            raise HTTPException(status_code=503, detail="Task outcome is unavailable")
        return receipt

    def execute(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        body: dict[str, JsonValue],
    ) -> TaskExecutionTransportReceipt:
        if request.method != "POST":
            raise HTTPException(status_code=405, detail="Method not allowed")
        self._admit(request, workspace_id, project_id, sprint_id, task_id)
        operation_id = _single_header(request, "Idempotency-Key")
        wire_body = _wire_body(request)
        if _canonical_body(body) != _canonical_body(wire_body):
            raise HTTPException(status_code=422, detail="Envelope body mismatch")

        envelope, digest, _ = self._persistence.runReadOnly(
            lambda session: self._outcomes.validateEnvelope(
                session, request, operation_id, wire_body
            )
        )
        result = self.commitExecution(
            request,
            workspace_id,
            project_id,
            sprint_id,
            task_id,
            envelope,
            operation_id,
            digest,
        )
        if isinstance(result, CommittedTaskExecutionServerAggregate):
            return _receipt(result.task, operation_id, project_id, sprint_id)
        return result

    def validateExecution(
        self,
        task: TaskDeliveryExecutionServerRecord,
        intent: dict[str, JsonValue],
        decisions: Sequence[ScopedAccessDecisionServerValue],
        permitted_destinations: Sequence[TaskWorkflowServerCategory],
        expected_revisions: Sequence[ExpectedResourceRevisionServerValue],
        workflow_revision: int,
    ) -> TaskCompletionServerStateMachine:
        if not intent or set(intent) - {"workflowStatus", "completionPercentage"}:
            raise HTTPException(status_code=422, detail="Invalid execution intent")
        if len(expected_revisions) != 2:
            raise HTTPException(
                status_code=422, detail="Task and workflow revisions are required"
            )
        resources = [
            (revision.resource_type, revision.resource_id)
            for revision in expected_revisions
        ]
        if len(set(resources)) != len(resources):
            raise HTTPException(status_code=422, detail="Duplicate revision resource")
        task_revisions = [
            r
            for r in expected_revisions
            if r.resource_type == "task" and r.resource_id == task.id
        ]
        workflow_revisions = [
            r for r in expected_revisions if r.resource_type == "project_workflow"
        ]
        if (
            len(task_revisions) != 1
            or len(workflow_revisions) != 1
            or not workflow_revisions[0].resource_id
        ):
            raise HTTPException(
                status_code=422, detail="Invalid execution revision resources"
            )
        if any(
            type(r.revision) is not int or r.revision < 0 for r in expected_revisions
        ):
            raise HTTPException(status_code=422, detail="Invalid execution revision")
        if workflow_revision < 0:
            raise HTTPException(status_code=503, detail="Invalid workflow revision")
        if (
            task_revisions[0].revision != task.revision
            or workflow_revisions[0].revision != workflow_revision
        ):
            raise HTTPException(
                status_code=409, detail="Task or workflow revision conflict"
            )

        current = task.execution
        percentage = current.completion_percentage
        if (
            not math.isfinite(percentage)
            or not 0 <= percentage <= 100
            or (current.workflow_status == TaskWorkflowServerCategory.DONE)
            != (percentage == 100)
            or current.completed != (percentage == 100)
        ):
            raise HTTPException(
                status_code=503, detail="Invalid stored execution state"
            )

        status = current.workflow_status
        if "workflowStatus" in intent:
            value = intent["workflowStatus"]
            if not isinstance(value, str):
                raise HTTPException(status_code=422, detail="Invalid workflow status")
            try:
                status = TaskWorkflowServerCategory(value)
            except ValueError as exc:
                raise HTTPException(
                    status_code=422, detail="Invalid workflow status"
                ) from exc
            if (
                status != current.workflow_status
                and status not in permitted_destinations
            ):
                raise HTTPException(
                    status_code=422, detail="Workflow transition is not permitted"
                )

        if "completionPercentage" in intent:
            value = intent["completionPercentage"]
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or not 0 <= value <= 100
            ):
                raise HTTPException(
                    status_code=422, detail="Invalid completion percentage"
                )
            percentage = float(value)
        if (status == TaskWorkflowServerCategory.DONE) != (percentage == 100):
            raise HTTPException(
                status_code=422, detail="Workflow and completion do not agree"
            )

        required_fields = {None, *intent.keys()}
        if (
            len(decisions) != len(required_fields)
            or {d.field for d in decisions} != required_fields
        ):
            raise HTTPException(
                status_code=503, detail="Execution decisions are unavailable"
            )
        actor = decisions[0].principal_id
        workspace = decisions[0].workspace_id
        if not actor or not workspace:
            raise HTTPException(
                status_code=503, detail="Execution decisions are unavailable"
            )
        for decision in decisions:
            if (
                decision.principal_id != actor
                or decision.workspace_id != workspace
                or decision.resource_kind != "task"
                or decision.resource_id != task.id
                or decision.action != _EXECUTION_ACTION
                or decision.relationship is not None
                or decision.restrictions
            ):
                raise HTTPException(
                    status_code=503, detail="Execution decisions are unavailable"
                )
            if decision.decision == AccessDecisionServerCategory.DENIED:
                raise HTTPException(status_code=403, detail="Task action denied")
            if decision.decision != AccessDecisionServerCategory.ALLOWED:
                raise HTTPException(
                    status_code=503, detail="Execution decisions are unavailable"
                )
        return TaskCompletionServerStateMachine(status, percentage, percentage == 100)

    def commitExecution(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        envelope: RecoverableCommandEnvelopeServerValue,
        operation_id: str,
        intent_digest: str,
    ) -> CommittedTaskExecutionServerAggregate | TaskExecutionTransportReceipt:
        context = self._admit(request, workspace_id, project_id, sprint_id, task_id)
        if _single_header(request, "Idempotency-Key") != operation_id:
            raise HTTPException(status_code=400, detail="Operation identity mismatch")
        if _DIGEST.fullmatch(intent_digest) is None:
            raise HTTPException(status_code=400, detail="Invalid operation digest")
        wire_body = _wire_body(request)

        def commit(
            session: Session,
        ) -> CommittedTaskExecutionServerAggregate | TaskExecutionTransportReceipt:
            current_envelope, current_digest, existing = (
                self._outcomes.validateEnvelope(
                    session, request, operation_id, wire_body
                )
            )
            if current_envelope != envelope or not hmac.compare_digest(
                current_digest, intent_digest
            ):
                raise HTTPException(
                    status_code=409, detail="Operation intent does not match"
                )
            if current_envelope.operation_kind != _EXECUTION_KIND:
                raise HTTPException(
                    status_code=422, detail="Invalid Task operation kind"
                )
            if existing is not None:
                self._require_recovery_authority(
                    session, context, workspace_id, project_id, task_id
                )
                matching = self._outcomes.readMatchingOutcome(
                    session,
                    context.account_id,
                    workspace_id,
                    project_id,
                    sprint_id,
                    task_id,
                    _EXECUTION_KIND,
                    operation_id,
                    current_digest,
                )
                if matching is None:
                    raise HTTPException(
                        status_code=503, detail="Task outcome is unavailable"
                    )
                receipt = self._outcome_receipt(matching)
                if receipt is None:
                    raise HTTPException(
                        status_code=409, detail="Task execution was rejected"
                    )
                return receipt

            self._require_participation(session, context, workspace_id, project_id)
            action_decision = self._decision(
                session, context, workspace_id, project_id, task_id, _EXECUTION_ACTION
            )
            task = self._product.readObject(
                session,
                workspace_id=workspace_id,
                object_type="task",
                object_id=task_id,
                product_id=None,
                project_id=project_id,
                sprint_id=sprint_id,
            )
            if not isinstance(task, TaskDeliveryExecutionServerRecord):
                raise HTTPException(
                    status_code=404, detail="Task execution context not found"
                )
            sprint, membership = self._sprints.readSprintAuthorizationFacts(
                session,
                workspace_id=workspace_id,
                project_id=project_id,
                sprint_id=sprint_id,
                task_id=task_id,
            )
            if (
                sprint is None
                or membership is None
                or membership.removed_at_utc is not None
                or membership.story_id != task.story_id
            ):
                raise HTTPException(
                    status_code=404, detail="Task is not admitted to this Sprint"
                )
            story_is_open = session.execute(
                text("""
                SELECT 1 FROM sprint_stories
                WHERE sprint_id = :sprint_id AND story_id = :story_id
                  AND removed_at_utc IS NULL
            """),
                {"sprint_id": sprint_id, "story_id": task.story_id},
            ).scalar_one_or_none()
            if story_is_open is None:
                raise HTTPException(
                    status_code=404, detail="Story is not admitted to this Sprint"
                )
            if sprint.lifecycle.state not in (
                SprintLifecycleServerCategory.DRAFT,
                SprintLifecycleServerCategory.PLANNED,
                SprintLifecycleServerCategory.ACTIVE,
            ):
                raise HTTPException(status_code=409, detail="Sprint is closed")
            try:
                delivery_date = delivery_calendar_date()
            except DeliveryCalendarUnavailableError as exc:
                raise HTTPException(
                    status_code=503, detail="Delivery calendar-date basis unavailable"
                ) from exc
            if sprint.start_date > delivery_date:
                raise HTTPException(status_code=409, detail="Sprint has not started")

            try:
                rules = self._participation.readWorkflowRules(
                    session, workspace_id=workspace_id, project_id=project_id
                )
            except ValueError as exc:
                raise HTTPException(
                    status_code=503, detail="Workflow rules are unavailable"
                ) from exc
            if rules is None or task.execution.workflow_status not in rules.statuses:
                raise HTTPException(
                    status_code=503, detail="Workflow rules are unavailable"
                )
            revisions = current_envelope.expected_revisions
            if not any(
                r.resource_type == "project_workflow" and r.resource_id == project_id
                for r in revisions
            ):
                raise HTTPException(
                    status_code=422, detail="Workflow revision does not match Project"
                )
            intent = current_envelope.intent
            if not intent or set(intent) - {"workflowStatus", "completionPercentage"}:
                raise HTTPException(status_code=422, detail="Invalid execution intent")
            decisions = [action_decision]
            decisions.extend(
                self._decision(
                    session,
                    context,
                    workspace_id,
                    project_id,
                    task_id,
                    _EXECUTION_ACTION,
                    field,
                )
                for field in intent
            )
            destinations = tuple(
                destination
                for source, destination in rules.transitions
                if source == task.execution.workflow_status
            )
            execution = self.validateExecution(
                task, intent, decisions, destinations, revisions, rules.revision
            )
            try:
                saved = self._product.saveTask(
                    session,
                    task=replace(task, execution=execution),
                    expected_revision=task.revision,
                )
            except LookupError as exc:
                raise HTTPException(
                    status_code=409, detail="Task revision conflict"
                ) from exc
            event = self._evidence.recordExecutionEvent(
                session,
                TaskExecutionEvidenceServerRecord(
                    sprint_id=sprint_id,
                    task_id=task_id,
                    previous_workflow_status=task.execution.workflow_status,
                    new_workflow_status=saved.execution.workflow_status,
                    previous_percentage=task.execution.completion_percentage,
                    new_percentage=saved.execution.completion_percentage,
                    previous_completed=task.execution.completed,
                    new_completed=saved.execution.completed,
                    actor_id=context.account_id,
                    recorded_at_utc=datetime.now(timezone.utc),
                ),
            )
            cue = self._outbox.recordCue(
                session,
                InvalidationCueInput(
                    workspace_id=workspace_id,
                    kind="task.execution.changed",
                    scope={
                        "projectId": project_id,
                        "sprintId": sprint_id,
                        "taskId": task_id,
                    },
                ),
            )
            receipt = _receipt(saved, operation_id, project_id, sprint_id)
            receipt_json: dict[str, JsonValue] = {
                "operationId": receipt["operationId"],
                "projectId": receipt["projectId"],
                "sprintId": receipt["sprintId"],
                "taskId": receipt["taskId"],
                "workflowStatus": receipt["workflowStatus"],
                "completionPercentage": receipt["completionPercentage"],
                "completed": receipt["completed"],
                "revision": receipt["revision"],
            }
            outcome = self._outcomes.storeReceipt(
                session, request, operation_id, wire_body, "confirmed", receipt_json
            )
            return CommittedTaskExecutionServerAggregate(saved, event, cue, outcome)

        return self._persistence.runTransaction(commit)

    def readExecutionOutcome(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        operation_id: str,
    ) -> OperationOutcomeTransportResponse:
        if request.method != "GET":
            raise HTTPException(status_code=405, detail="Method not allowed")
        context = self._admit(request, workspace_id, project_id, sprint_id, task_id)
        if from_thread.run(request.body):
            raise HTTPException(
                status_code=422, detail="Recovery does not accept a body"
            )
        if (
            not operation_id
            or operation_id != operation_id.strip()
            or request.path_params.get("operation_id") != operation_id
        ):
            raise HTTPException(status_code=400, detail="Operation identity mismatch")
        digest = _single_header(request, "X-Operation-Intent-Digest")
        if _DIGEST.fullmatch(digest) is None:
            raise HTTPException(status_code=400, detail="Invalid operation digest")

        def read(session: Session) -> OperationOutcomeTransportResponse:
            self._require_recovery_authority(
                session, context, workspace_id, project_id, task_id
            )
            outcome = self._outcomes.readMatchingOutcome(
                session,
                context.account_id,
                workspace_id,
                project_id,
                sprint_id,
                task_id,
                _EXECUTION_KIND,
                operation_id,
                digest,
            )
            if outcome is None:
                raise HTTPException(
                    status_code=503, detail="Task outcome is unavailable"
                )
            return {
                "operationKind": outcome.operation_kind,
                "operationId": outcome.operation_id,
                "intentDigest": outcome.intent_digest,
                "state": outcome.state,
                "receipt": self._outcome_receipt(outcome),
            }

        return self._persistence.runReadOnly(read)

    #
    def recordEstimateScopeEvidence(
        self,
        session: Session,
        event: SprintScopeChangeEvidenceServerRecord,
    ) -> None:
        if event.event_kind != "task_estimate_changed":
            raise ValueError("Estimate evidence requires a Task estimate-change event")
        if not event.sprint_id or not event.task_id or not event.actor_id:
            raise ValueError(
                "Sprint, Task and actor are required for estimate evidence"
            )
        if event.recorded_at_utc.utcoffset() is None:
            raise ValueError("Estimate evidence time must be timezone-aware")
        for points in (event.previous_points, event.new_points):
            if points is not None and (not math.isfinite(points) or points < 0):
                raise ValueError(
                    "Estimate evidence points must be nonnegative and finite"
                )
        self._evidence.recordScopeEvent(session, event=event)

    def handleExecutionRequest(
        self,
        request: Request,
        workspace_id: str,
        project_id: str,
        sprint_id: str,
        task_id: str,
        body: dict[str, JsonValue] | None = None,
    ) -> TaskExecutionTransportReceipt | OperationOutcomeTransportResponse:
        if request.method == "POST":
            if body is None:
                raise HTTPException(
                    status_code=422, detail="Execution envelope required"
                )
            return self.execute(
                request, workspace_id, project_id, sprint_id, task_id, body
            )
        if request.method == "GET":
            if body is not None or from_thread.run(request.body):
                raise HTTPException(
                    status_code=422, detail="Recovery does not accept a body"
                )
            operation_id = request.path_params.get("operation_id")
            if not isinstance(operation_id, str) or not operation_id:
                raise HTTPException(
                    status_code=400, detail="Operation identity required"
                )
            return self.readExecutionOutcome(
                request, workspace_id, project_id, sprint_id, task_id, operation_id
            )
        raise HTTPException(status_code=405, detail="Method not allowed")


#
#
#
