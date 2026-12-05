from __future__ import annotations

import json
import math
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.contracts.json_values import JsonValue
from backend.domain.invalidation import CommittedInvalidationCueServerRecord

__all__ = ["InvalidationCueInput", "LiveInvalidationOutboxDataAccessManager"]


@dataclass(frozen=True)
class InvalidationCueInput:
    workspace_id: str
    scope: dict[str, JsonValue]
    kind: str


def _json_value(value: object) -> JsonValue:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("JSON numbers must be finite")
        return value
    if isinstance(value, list):
        result: list[JsonValue] = []
        for item in value:
            item_value: object = item
            result.append(_json_value(item_value))
        return result
    if isinstance(value, dict):
        return _json_object(value)
    raise TypeError("Invalid JSON value in invalidation scope")


def _json_object(value: object) -> dict[str, JsonValue]:
    if not isinstance(value, dict):
        raise TypeError("Invalidation scope must be a JSON object")

    result: dict[str, JsonValue] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise TypeError("Invalidation scope keys must be strings")
        item_value: object = item
        result[key] = _json_value(item_value)
    return result


def _record_from_values(
    sequence: object,
    workspace_id: object,
    scope_json: object,
    kind: object,
) -> CommittedInvalidationCueServerRecord:
    if not isinstance(sequence, int):
        raise TypeError("Invalid outbox sequence")
    if not isinstance(workspace_id, str):
        raise TypeError("Invalid outbox workspace")
    if not isinstance(scope_json, str):
        raise TypeError("Invalid outbox scope")
    if not isinstance(kind, str):
        raise TypeError("Invalid outbox kind")

    decoded_scope: object = json.loads(scope_json)
    scope = _json_object(decoded_scope)
    return CommittedInvalidationCueServerRecord(
        sequence=sequence,
        workspace_id=workspace_id,
        scope=scope,
        kind=kind,
    )


class LiveInvalidationOutboxDataAccessManager:
    """Persist cues in caller-owned transactions and read them in read scopes."""

    def recordCue(
        self, session: Session, cue: InvalidationCueInput
    ) -> CommittedInvalidationCueServerRecord:
        # 
        scope = _json_object(cue.scope)
        scope_json = json.dumps(
            scope, ensure_ascii=False, allow_nan=False, separators=(",", ":")
        )
        # Flush pending ORM effects before issuing the transaction-scoped insert.
        session.flush()
        row = session.execute(
            text(
                """
                INSERT INTO workspace_invalidation_outbox
                    (workspace_id, scope, kind)
                VALUES
                    (:workspace_id, :scope, :kind)
                RETURNING sequence, workspace_id, scope, kind
                """
            ),
            {
                "workspace_id": cue.workspace_id,
                "scope": scope_json,
                "kind": cue.kind,
            },
        ).one()
        return _record_from_values(row[0], row[1], row[2], row[3])

    def addCue(
        self, session: Session, cue: InvalidationCueInput
    ) -> CommittedInvalidationCueServerRecord:
        # 
        return self.recordCue(session, cue)

    def writeRequiredCues(
        self, session: Session, cues: tuple[InvalidationCueInput, ...]
    ) -> tuple[CommittedInvalidationCueServerRecord, ...]:
        # 
        # Failures propagate to the owner of the transaction.
        return tuple(self.recordCue(session, cue) for cue in cues)

    def writeCue(
        self, session: Session, cue: InvalidationCueInput
    ) -> CommittedInvalidationCueServerRecord:
        # 
        return self.recordCue(session, cue)

    def readCommitted(
        self, session: Session, workspace_id: str
    ) -> tuple[CommittedInvalidationCueServerRecord, ...]:
        # 
        # The caller supplies a separate read session over committed storage.
        rows = session.execute(
            text(
                """
                SELECT sequence, workspace_id, scope, kind
                FROM workspace_invalidation_outbox
                WHERE workspace_id = :workspace_id
                ORDER BY sequence
                """
            ),
            {"workspace_id": workspace_id},
        ).all()
        return tuple(
            _record_from_values(row[0], row[1], row[2], row[3]) for row in rows
        )

    def readCommittedCues(
        self, session: Session, workspace_id: str
    ) -> tuple[CommittedInvalidationCueServerRecord, ...]:
        # 
        return self.readCommitted(session, workspace_id)


# 
