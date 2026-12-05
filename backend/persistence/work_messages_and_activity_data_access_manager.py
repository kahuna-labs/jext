from __future__ import annotations

import json
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.contracts.json_values import JsonValue
from backend.domain.categories import (
    AccessDecisionServerCategory,
    WorkMessageFlagServerCategory,
)
from backend.domain.product import TaskDeliveryExecutionServerRecord
from backend.domain.work_activity import (
    ActivityReadScope,
    CanonicalWorkActivityServerRecord,
    DiscussionMessageRead,
    DiscussionReadScope,
    EpicOrTaskDiscussionServerRecord,
)
from backend.persistence.identity_and_workspace_membership_data_access_manager import (
    IdentityAndWorkspaceMembershipDataAccessManager,
)
from backend.persistence.product_hierarchy_and_ownership_data_access_manager import (
    ProductHierarchyAndOwnershipDataAccessManager,
)

__all__ = ["ForYouTaskReadScope", "WorkMessagesAndActivityDataAccessManager"]


@dataclass(frozen=True)
class ForYouTaskReadScope:
    """A Task and delivery context independently authorized by the caller.

    Message and activity decisions are independent, current decisions in the
    same read transaction. Field disclosure remains the caller's responsibility
    when projecting the returned internal records.
    """

    project_id: str
    sprint_id: str
    task_id: str
    message_read: AccessDecisionServerCategory
    activity_read: AccessDecisionServerCategory
    message_time_disclosed: bool
    activity_time_disclosed: bool
    review_status_disclosed: bool = True


def _stored_utc(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _json_object(value: dict[str, JsonValue] | None) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


def _stored_json_value(value: object) -> JsonValue:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    if isinstance(value, list):
        return [_stored_json_value(item) for item in value]
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        return {key: _stored_json_value(item) for key, item in value.items()}
    raise ValueError("Invalid stored activity value")


def _disclosed_activity_values(
    raw: str | None, permitted_fields: frozenset[str] | None,
    group_disclosure: Callable[[str, JsonValue], bool] | None = None,
) -> dict[str, JsonValue] | None:
    if raw is None or permitted_fields is None:
        return None
    decoded = _stored_json_value(json.loads(raw))
    if not isinstance(decoded, dict):
        raise ValueError("Stored activity values must be an object")
    return {key: value for key, value in decoded.items()
            if (key in permitted_fields and not isinstance(value, (dict, list)))
            or (group_disclosure is not None and group_disclosure(key, value))}


def _ownership_values(task: TaskDeliveryExecutionServerRecord) -> dict[str, JsonValue]:
    return {
        "owner_id": task.owner_id,
        "reassignment_pending": task.reassignment_pending,
        "reassignment_original_owner_id": task.reassignment_original_owner_id,
    }


class WorkMessagesAndActivityDataAccessManager:
    """Persist work messages and activity in caller-supplied sessions."""

    def readActivity(
        self, session: Session, scope: ActivityReadScope
    ) -> tuple[CanonicalWorkActivityServerRecord, ...]:
        if not scope.actor_id or not scope.workspace_id or not scope.object_id:
            raise ValueError("Invalid activity scope")
        product_context = (
            bool(scope.product_id) and scope.project_id is None and scope.sprint_id is None
        )
        delivery_context = (
            scope.product_id is None and bool(scope.project_id) and bool(scope.sprint_id)
        )
        if not product_context and not delivery_context:
            raise ValueError("Activity requires a Product or delivery context")
        if delivery_context and scope.object_type not in ("story", "task"):
            raise ValueError("Invalid delivery activity object type")
        columns = {
            "initiative": "initiative_id", "epic": "epic_id",
            "story": "story_id", "task": "task_id",
        }
        if scope.object_type not in columns:
            raise ValueError("Invalid activity object type")
        # A relationship check is not an authorization decision. The caller
        # must also check current object, activity and changed-field disclosure.
        item = ProductHierarchyAndOwnershipDataAccessManager().readInspectionObject(
            session, workspace_id=scope.workspace_id, object_type=scope.object_type,
            object_id=scope.object_id, product_id=scope.product_id,
            project_id=scope.project_id, sprint_id=scope.sprint_id,
        )
        if item is None:
            raise LookupError("Activity object does not match its context")
        rows = session.execute(
            text(
                "SELECT id, actor_id, action, before_values, after_values, recorded_at_utc "
                f"FROM work_activity_events WHERE {columns[scope.object_type]} = :object_id "
                "ORDER BY recorded_at_utc DESC, id DESC"
            ),
            {"object_id": scope.object_id},
        ).mappings().all()
        records: list[CanonicalWorkActivityServerRecord] = []
        for row in rows:
            recorded_at = datetime.fromisoformat(row["recorded_at_utc"])
            if recorded_at.utcoffset() is None:
                raise ValueError("Stored activity time must include an offset")
            records.append(CanonicalWorkActivityServerRecord(
                id=row["id"], object_type=scope.object_type, object_id=scope.object_id,
                actor_id=row["actor_id"], action=row["action"],
                before=_disclosed_activity_values(row["before_values"], scope.permitted_changed_fields, scope.group_disclosure),
                after=_disclosed_activity_values(row["after_values"], scope.permitted_changed_fields, scope.group_disclosure),
                recorded_at_utc=recorded_at.astimezone(timezone.utc),
            ))
        return tuple(records)

    def readDiscussion(
        self, session: Session, scope: DiscussionReadScope
    ) -> tuple[DiscussionMessageRead, ...]:
        if not scope.actor_id or not scope.workspace_id or not scope.owner_id:
            raise ValueError("Invalid discussion scope")
        if scope.owner_type not in ("epic", "task"):
            raise ValueError("Discussion requires an Epic or Task owner")
        product_context = (
            bool(scope.product_id) and scope.project_id is None and scope.sprint_id is None
        )
        delivery_context = (
            scope.product_id is None and bool(scope.project_id) and bool(scope.sprint_id)
        )
        if not product_context and not delivery_context:
            raise ValueError("Discussion requires a Product or delivery context")
        if delivery_context and scope.owner_type != "task":
            raise ValueError("Delivery discussion requires a Task")

        # This relationship check does not replace the caller's independent
        # object and message disclosure decisions.
        item = ProductHierarchyAndOwnershipDataAccessManager().readObject(
            session, workspace_id=scope.workspace_id, object_type=scope.owner_type,
            object_id=scope.owner_id, product_id=scope.product_id,
            project_id=scope.project_id, sprint_id=scope.sprint_id,
        )
        if item is None:
            raise LookupError("Discussion owner does not match its context")
        if delivery_context:
            if not isinstance(item, TaskDeliveryExecutionServerRecord):
                raise LookupError("Discussion owner is not a Task")
            admitted = session.execute(
                text(
                    "SELECT 1 FROM sprint_tasks AS st "
                    "JOIN sprint_stories AS ss ON ss.sprint_id = st.sprint_id "
                    "AND ss.story_id = st.story_id "
                    "WHERE st.sprint_id = :sprint_id AND st.task_id = :task_id "
                    "AND st.story_id = :story_id AND st.removed_at_utc IS NULL "
                    "AND ss.removed_at_utc IS NULL"
                ),
                {
                    "sprint_id": scope.sprint_id, "task_id": scope.owner_id,
                    "story_id": item.story_id,
                },
            ).scalar_one_or_none()
            if admitted is None:
                raise LookupError("Task is not admitted to the Sprint")

        column = "epic_id" if scope.owner_type == "epic" else "task_id"
        rows = session.execute(
            text(
                "SELECT id, author_id, body, flag, created_at_utc FROM work_messages "
                f"WHERE {column} = :owner_id ORDER BY created_at_utc ASC, id ASC"
            ),
            {"owner_id": scope.owner_id},
        ).mappings().all()
        identities = IdentityAndWorkspaceMembershipDataAccessManager()
        results: list[DiscussionMessageRead] = []
        for row in rows:
            created_at = datetime.fromisoformat(row["created_at_utc"])
            if created_at.utcoffset() is None:
                raise ValueError("Stored discussion time must include an offset")
            author_id: str = row["author_id"]
            username = None
            if scope.author_disclosure(author_id) is AccessDecisionServerCategory.ALLOWED:
                author = identities.readAccount(session, account_id=author_id)
                if author is not None:
                    username = author.username
            results.append(DiscussionMessageRead(
                message=EpicOrTaskDiscussionServerRecord(
                    id=row["id"], owner_type=scope.owner_type, owner_id=scope.owner_id,
                    author_id=author_id, body=row["body"],
                    flag=(
                        WorkMessageFlagServerCategory(row["flag"])
                        if row["flag"] is not None else None
                    ),
                    created_at_utc=created_at.astimezone(timezone.utc),
                ),
                author_username=username,
            ))
        results.sort(key=lambda result: (result.message.created_at_utc, result.message.id))
        return tuple(results)

    def readForYouEntries(
        self,
        session: Session,
        *,
        workspace_id: str,
        actor_id: str,
        task_scopes: Sequence[ForYouTaskReadScope],
    ) -> tuple[
        tuple[EpicOrTaskDiscussionServerRecord, ...],
        tuple[CanonicalWorkActivityServerRecord, ...],
    ]:
        """Read at most 50 combined, independently permitted feed records.

        The caller must authorize each Task, its delivery context and each
        message/activity decision in this session. Assignment and membership
        checks here establish relationships, not disclosure authority. An
        unavailable decision must not be reported as an empty feed. An empty
        scope list represents a confirmed empty authorized selection.
        """
        if not workspace_id or not actor_id:
            raise ValueError("For You requires an actor and workspace")
        if any(
            scope.message_read is AccessDecisionServerCategory.UNAVAILABLE
            or scope.activity_read is AccessDecisionServerCategory.UNAVAILABLE
            for scope in task_scopes
        ):
            raise RuntimeError("For You disclosure unavailable")

        entries: list[
            tuple[str, EpicOrTaskDiscussionServerRecord | CanonicalWorkActivityServerRecord, bool]
        ] = []
        for scope in task_scopes:
            if not scope.project_id or not scope.sprint_id or not scope.task_id:
                raise ValueError("For You requires a Task and delivery context")
            if (
                not isinstance(scope.message_read, AccessDecisionServerCategory)
                or not isinstance(scope.activity_read, AccessDecisionServerCategory)
                or not isinstance(scope.message_time_disclosed, bool)
                or not isinstance(scope.activity_time_disclosed, bool)
                or not isinstance(scope.review_status_disclosed, bool)
            ):
                raise ValueError("Invalid For You disclosure decision")
            params = {
                "workspace_id": workspace_id, "actor_id": actor_id,
                "project_id": scope.project_id, "sprint_id": scope.sprint_id,
                "task_id": scope.task_id,
            }
            task = session.execute(
                text(
                    "SELECT t.workflow_status FROM tasks AS t "
                    "JOIN stories AS story ON story.id = t.story_id "
                    "JOIN sprint_tasks AS st ON st.task_id = t.id AND st.story_id = t.story_id "
                    "JOIN sprint_stories AS ss ON ss.sprint_id = st.sprint_id "
                    "AND ss.story_id = st.story_id "
                    "JOIN sprints AS s ON s.id = st.sprint_id "
                    "JOIN projects AS p ON p.id = s.project_id AND p.workspace_id = s.workspace_id "
                    "AND p.product_id = story.product_id "
                    "WHERE s.workspace_id = :workspace_id AND s.project_id = :project_id "
                    "AND s.id = :sprint_id AND s.state IN ('draft', 'planned', 'active') "
                    "AND t.id = :task_id AND t.owner_id = :actor_id "
                    "AND st.removed_at_utc IS NULL AND ss.removed_at_utc IS NULL"
                ), params,
            ).scalar_one_or_none()
            if task is None:
                raise LookupError("For You Task is not assigned in the delivery context")

            if scope.message_read is AccessDecisionServerCategory.ALLOWED:
                rows = session.execute(
                    text(
                        "SELECT id, author_id, body, flag, created_at_utc FROM work_messages "
                        "WHERE task_id = :task_id AND "
                        "(flag IS NULL OR flag <> 'review' OR (:review_disclosed AND :workflow_status = 'review')) "
                        + ("ORDER BY created_at_utc DESC, id ASC "
                           if scope.message_time_disclosed else "ORDER BY id ASC ")
                        + "LIMIT 50"
                    ), {"task_id": scope.task_id, "workflow_status": task,
                        "review_disclosed": scope.review_status_disclosed},
                ).mappings().all()
                for row in rows:
                    created = datetime.fromisoformat(row["created_at_utc"])
                    if created.utcoffset() is None:
                        raise ValueError("Stored discussion time must include an offset")
                    entries.append(("message", EpicOrTaskDiscussionServerRecord(
                        id=row["id"], owner_type="task", owner_id=scope.task_id,
                        author_id=row["author_id"], body=row["body"],
                        flag=(WorkMessageFlagServerCategory(row["flag"])
                              if row["flag"] is not None else None),
                        created_at_utc=created.astimezone(timezone.utc),
                    ), scope.message_time_disclosed))
            if scope.activity_read is AccessDecisionServerCategory.ALLOWED:
                rows = session.execute(
                    text(
                        "SELECT id, actor_id, action, recorded_at_utc FROM work_activity_events "
                        "WHERE task_id = :task_id "
                        + ("ORDER BY recorded_at_utc DESC, id ASC "
                           if scope.activity_time_disclosed else "ORDER BY id ASC ")
                        + "LIMIT 50"
                    ), {"task_id": scope.task_id},
                ).mappings().all()
                for row in rows:
                    recorded = datetime.fromisoformat(row["recorded_at_utc"])
                    if recorded.utcoffset() is None:
                        raise ValueError("Stored activity time must include an offset")
                    entries.append(("activity", CanonicalWorkActivityServerRecord(
                        id=row["id"], object_type="task", object_id=scope.task_id,
                        actor_id=row["actor_id"], action=row["action"],
                        before=None, after=None, recorded_at_utc=recorded.astimezone(timezone.utc),
                    ), scope.activity_time_disclosed))

            # A Task can be admitted to more than one selected Sprint. Keep a
            # single copy and retain only candidates that can reach the feed.
            unique = {}
            for kind, record, time_disclosed in entries:
                key = (kind, record.id)
                if key not in unique or time_disclosed:
                    unique[key] = (kind, record, time_disclosed)
            entries = list(unique.values())
            # Stable sorts preserve type/ID ties and place hidden times last.
            entries.sort(key=lambda entry: (entry[0], entry[1].id))
            entries.sort(
                key=lambda entry: (
                    entry[2],
                    (entry[1].created_at_utc if isinstance(entry[1], EpicOrTaskDiscussionServerRecord)
                     else entry[1].recorded_at_utc) if entry[2] else datetime.min.replace(tzinfo=timezone.utc),
                ), reverse=True,
            )
            del entries[50:]

        messages = tuple(
            record for kind, record, _ in entries
            if kind == "message" and isinstance(record, EpicOrTaskDiscussionServerRecord)
        )
        activities = tuple(
            record for kind, record, _ in entries
            if kind == "activity" and isinstance(record, CanonicalWorkActivityServerRecord)
        )
        return messages, activities

    # 
    def createMessage(
        self, session: Session, message: EpicOrTaskDiscussionServerRecord
    ) -> EpicOrTaskDiscussionServerRecord:
        if message.owner_type == "epic":
            epic_id, task_id = message.owner_id, None
        elif message.owner_type == "task":
            epic_id, task_id = None, message.owner_id
        else:
            raise ValueError("Discussion messages require an Epic or Task owner")

        flag = message.flag.value if message.flag is not None else None
        session.execute(
            text(
                """
                INSERT INTO work_messages
                    (id, epic_id, task_id, author_id, body, flag, created_at_utc)
                VALUES
                    (:id, :epic_id, :task_id, :author_id, :body, :flag,
                     :created_at_utc)
                """
            ),
            {
                "id": message.id,
                "epic_id": epic_id,
                "task_id": task_id,
                "author_id": message.author_id,
                "body": message.body,
                "flag": flag,
                "created_at_utc": _stored_utc(message.created_at_utc),
            },
        )
        return message

    # 
    def recordActivity(
        self, session: Session, activity: CanonicalWorkActivityServerRecord
    ) -> CanonicalWorkActivityServerRecord:
        columns = {
            "initiative": "initiative_id",
            "epic": "epic_id",
            "story": "story_id",
            "task": "task_id",
        }
        if activity.object_type not in columns:
            raise ValueError("Unsupported work activity object type")

        object_ids: dict[str, str | None] = {
            "initiative_id": None,
            "epic_id": None,
            "story_id": None,
            "task_id": None,
        }
        object_ids[columns[activity.object_type]] = activity.object_id
        session.execute(
            text(
                """
                INSERT INTO work_activity_events
                    (id, initiative_id, epic_id, story_id, task_id, actor_id,
                     action, before_values, after_values, recorded_at_utc)
                VALUES
                    (:id, :initiative_id, :epic_id, :story_id, :task_id,
                     :actor_id, :action, :before_values, :after_values,
                     :recorded_at_utc)
                """
            ),
            {
                "id": activity.id,
                **object_ids,
                "actor_id": activity.actor_id,
                "action": activity.action,
                "before_values": _json_object(activity.before),
                "after_values": _json_object(activity.after),
                "recorded_at_utc": _stored_utc(activity.recorded_at_utc),
            },
        )
        return activity

    # 
    def recordBlocker(
        self,
        session: Session,
        before: TaskDeliveryExecutionServerRecord,
        after: TaskDeliveryExecutionServerRecord,
        actor_id: str,
        reason: Optional[str],
        recorded_at_utc: datetime,
    ) -> tuple[EpicOrTaskDiscussionServerRecord, CanonicalWorkActivityServerRecord]:
        return self.recordBlockerMessageAndActivity(
            session, before, after, actor_id, reason, recorded_at_utc
        )

    # 
    def recordBlockerMessageAndActivity(
        self,
        session: Session,
        before: TaskDeliveryExecutionServerRecord,
        after: TaskDeliveryExecutionServerRecord,
        actor_id: str,
        reason: Optional[str],
        recorded_at_utc: datetime,
    ) -> tuple[EpicOrTaskDiscussionServerRecord, CanonicalWorkActivityServerRecord]:
        if before.id != after.id or not after.blocked:
            raise ValueError("Blocker snapshots must match and result in a blocked Task")

        body = (
            reason
            if reason is not None and reason.strip()
            else "Task marked blocked; no reason provided."
        )
        message = EpicOrTaskDiscussionServerRecord(
            id=str(uuid4()),
            owner_type="task",
            owner_id=after.id,
            author_id=actor_id,
            body=body,
            flag=WorkMessageFlagServerCategory.BLOCKER,
            created_at_utc=recorded_at_utc,
        )
        activity = CanonicalWorkActivityServerRecord(
            id=str(uuid4()),
            object_type="task",
            object_id=after.id,
            actor_id=actor_id,
            action="Task marked blocked",
            before={"blocked": before.blocked},
            after={"blocked": after.blocked},
            recorded_at_utc=recorded_at_utc,
        )
        with session.begin_nested():
            saved_message = self.createMessage(session, message)
            saved_activity = self.recordActivity(session, activity)
        return saved_message, saved_activity

    # 
    def recordHandoff(
        self,
        session: Session,
        before: TaskDeliveryExecutionServerRecord,
        after: TaskDeliveryExecutionServerRecord,
        actor_id: str,
        reason: str,
        recorded_at_utc: datetime,
    ) -> tuple[EpicOrTaskDiscussionServerRecord, CanonicalWorkActivityServerRecord]:
        if before.id != after.id:
            raise ValueError("Handoff snapshots must refer to the same Task")
        if (
            before.owner_id is None
            or after.owner_id is None
            or not after.reassignment_pending
            or after.reassignment_original_owner_id != before.owner_id
        ):
            raise ValueError("Invalid pending Task handoff snapshots")
        if not reason.strip():
            raise ValueError("A handoff reason is required")

        message = EpicOrTaskDiscussionServerRecord(
            id=str(uuid4()),
            owner_type="task",
            owner_id=after.id,
            author_id=actor_id,
            body=reason,
            flag=WorkMessageFlagServerCategory.REASSIGNMENT,
            created_at_utc=recorded_at_utc,
        )
        activity = CanonicalWorkActivityServerRecord(
            id=str(uuid4()),
            object_type="task",
            object_id=after.id,
            actor_id=actor_id,
            action="Task reassignment requested",
            before=_ownership_values(before),
            after=_ownership_values(after),
            recorded_at_utc=recorded_at_utc,
        )
        with session.begin_nested():
            saved_message = self.createMessage(session, message)
            saved_activity = self.recordActivity(session, activity)
        return saved_message, saved_activity


# 
