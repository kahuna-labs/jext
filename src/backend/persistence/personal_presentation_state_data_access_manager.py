from __future__ import annotations

import json
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.domain.categories import TaskWorkflowServerCategory
from backend.domain.personal_arrangement import PERSONAL_ARRANGEMENT_ABSENT_REVISION

__all__ = [
    "PersonalArrangementKey",
    "PersonalArrangementServerValue",
    "PersonalArrangementConflictError",
    "PersonalPresentationStateDataAccessManager",
]


@dataclass(frozen=True)
class PersonalArrangementKey:
    workspace_id: str
    account_id: str
    personal_context: str


@dataclass(frozen=True)
class PersonalArrangementServerValue:
    key: PersonalArrangementKey
    collapsed_columns: tuple[TaskWorkflowServerCategory, ...]
    revision: int


class PersonalArrangementConflictError(RuntimeError):
    """The creation or revision precondition did not match the stored state."""


_READ_ARRANGEMENT = text(
    """
    SELECT collapsed_columns, revision
    FROM personal_workspace_arrangements
    WHERE workspace_id = :workspace_id
      AND account_id = :account_id
      AND personal_context = :personal_context
    """
)

_UPDATE_ARRANGEMENT = text(
    """
    UPDATE personal_workspace_arrangements
    SET collapsed_columns = :collapsed_columns,
        revision = revision + 1
    WHERE workspace_id = :workspace_id
      AND account_id = :account_id
      AND personal_context = :personal_context
      AND revision = :expected_revision
    RETURNING revision
    """
)

_CREATE_ARRANGEMENT = text(
    """
    INSERT INTO personal_workspace_arrangements
        (workspace_id, account_id, personal_context, collapsed_columns, revision)
    VALUES
        (:workspace_id, :account_id, :personal_context, :collapsed_columns, 0)
    ON CONFLICT (workspace_id, account_id, personal_context) DO NOTHING
    RETURNING revision
    """
)


def _decode_columns(value: str) -> tuple[TaskWorkflowServerCategory, ...]:
    decoded: object = json.loads(value)
    if not isinstance(decoded, list):
        raise ValueError("Persisted collapsed columns must be a JSON array")

    items: list[object] = decoded
    columns: list[TaskWorkflowServerCategory] = []
    for item in items:
        if not isinstance(item, str):
            raise ValueError("Persisted collapsed column must be a string")
        columns.append(TaskWorkflowServerCategory(item))
    return tuple(columns)


class PersonalPresentationStateDataAccessManager:
    """Persist personal arrangements within caller-supplied sessions."""

    def readArrangement(
        self, session: Session, key: PersonalArrangementKey
    ) -> PersonalArrangementServerValue | None:
        # 
        row = session.execute(
            _READ_ARRANGEMENT,
            {
                "workspace_id": key.workspace_id,
                "account_id": key.account_id,
                "personal_context": key.personal_context,
            },
        ).one_or_none()
        if row is None:
            return None

        serialized_columns: str = row[0]
        revision: int = row[1]
        return PersonalArrangementServerValue(
            key=key,
            collapsed_columns=_decode_columns(serialized_columns),
            revision=revision,
        )

    def saveArrangement(
        self,
        session: Session,
        key: PersonalArrangementKey,
        collapsed_columns: tuple[TaskWorkflowServerCategory, ...],
        expected_revision: int,
    ) -> PersonalArrangementServerValue:
        serialized_columns = json.dumps(
            [column.value for column in collapsed_columns],
            separators=(",", ":"),
        )
        row = session.execute(
            _CREATE_ARRANGEMENT
            if expected_revision == PERSONAL_ARRANGEMENT_ABSENT_REVISION
            else _UPDATE_ARRANGEMENT,
            {
                "workspace_id": key.workspace_id,
                "account_id": key.account_id,
                "personal_context": key.personal_context,
                "collapsed_columns": serialized_columns,
                "expected_revision": expected_revision,
            },
        ).one_or_none()
        if row is None:
            raise PersonalArrangementConflictError(
                "Personal arrangement creation or revision precondition failed"
            )

        revision: int = row[0]
        return PersonalArrangementServerValue(
            key=key,
            collapsed_columns=collapsed_columns,
            revision=revision,
        )

    def save(
        self,
        session: Session,
        key: PersonalArrangementKey,
        collapsed_columns: tuple[TaskWorkflowServerCategory, ...],
        expected_revision: int,
    ) -> PersonalArrangementServerValue:
        # 
        return self.saveArrangement(
            session, key, collapsed_columns, expected_revision
        )
