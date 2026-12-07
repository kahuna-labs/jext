from __future__ import annotations

import hashlib
import re
import sqlite3
from collections.abc import Callable, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, TypeVar
from urllib.parse import parse_qs, unquote, urlsplit

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.orm import Session, sessionmaker

from backend.config.runtime_contracts import (
    SQLITE_MIGRATION_ARTIFACTS,
    SQLITE_MIGRATION_CHECKSUMS,
    SQLITE_STORAGE_AND_MIGRATIONS_CONTRACT,
)

if TYPE_CHECKING:
    from backend.persistence.capacity_and_allocation_state_data_access_manager import (
        CapacityAndAllocationStateDataAccessManager,
    )
    from backend.persistence.delivery_evidence_and_reporting_data_access_manager import (
        DeliveryEvidenceAndReportingDataAccessManager,
    )
    from backend.persistence.identity_and_workspace_membership_data_access_manager import (
        IdentityAndWorkspaceMembershipDataAccessManager,
    )
    from backend.persistence.live_invalidation_outbox_data_access_manager import (
        LiveInvalidationOutboxDataAccessManager,
    )
    from backend.persistence.personal_presentation_state_data_access_manager import (
        PersonalPresentationStateDataAccessManager,
    )
    from backend.persistence.product_hierarchy_and_ownership_data_access_manager import (
        ProductHierarchyAndOwnershipDataAccessManager,
    )
    from backend.persistence.project_and_team_participation_data_access_manager import (
        ProjectAndTeamParticipationDataAccessManager,
    )
    from backend.persistence.security_configuration_and_audit_data_access_manager import (
        SecurityConfigurationAndAuditDataAccessManager,
    )
    from backend.persistence.sprint_planning_and_delivery_execution_data_access_manager import (
        SprintPlanningAndDeliveryExecutionDataAccessManager,
    )
    from backend.persistence.work_messages_and_activity_data_access_manager import (
        WorkMessagesAndActivityDataAccessManager,
    )
    from backend.services.operation_outcome_service import OperationOutcomeService

__all__ = ["SqlAlchemyPersistenceBoundary"]

_T = TypeVar("_T")

_SQL_TOKEN = re.compile(
    r"""--[^\r\n]*|/\*[\s\S]*?\*/|'(?:''|[^'])*'|"""
    r""""(?:""|[^"])*"|`(?:``|[^`])*`|\[[^\]]*\]|"""
    r"""[A-Za-z_][A-Za-z0-9_$]*|\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\S"""
)


def _normalized_sql(sql: str) -> tuple[str, ...]:
    tokens: list[str] = []
    for match in _SQL_TOKEN.finditer(sql):
        token = match.group()
        if token.startswith("--") or token.startswith("/*"):
            continue
        if token[0] not in ("'", '"', "`", "["):
            token = token.lower()
        tokens.append(token)
    return tuple(tokens)


def _schema_objects(connection: Connection) -> dict[tuple[str, str, str], tuple[str, ...]]:
    rows = connection.exec_driver_sql(
        """
        SELECT type, name, tbl_name, sql
        FROM sqlite_schema
        WHERE substr(name, 1, 7) <> 'sqlite_'
          AND type IN ('table', 'index', 'trigger', 'view')
          AND sql IS NOT NULL
        ORDER BY type, name
        """
    )
    objects: dict[tuple[str, str, str], tuple[str, ...]] = {}
    for row in rows:
        kind: str = row[0]
        name: str = row[1]
        table: str = row[2]
        sql: str = row[3]
        objects[(kind, name, table)] = _normalized_sql(sql)
    return objects


def _require_existing_database(engine: Engine) -> None:
    if engine.dialect.name != "sqlite":
        raise RuntimeError("Persistence requires SQLite")

    database = engine.url.database
    if database is None or database == "" or database == ":memory:":
        raise RuntimeError("Persistence requires an existing local SQLite file")

    if engine.url.query.get("uri") == "true":
        parsed = urlsplit(database)
        if parsed.scheme != "file" or parsed.netloc not in ("", "localhost"):
            raise RuntimeError("Persistence requires a local SQLite file URI")
        if (
            parsed.path in ("", ":memory:")
            or engine.url.query.get("mode") == "memory"
            or "memory" in parse_qs(parsed.query).get("mode", [])
        ):
            raise RuntimeError("Persistence requires persistent SQLite storage")
        database_path = Path(unquote(parsed.path))
    else:
        database_path = Path(database)

    if not database_path.is_file():
        raise RuntimeError("The configured SQLite database file does not exist")


def _enable_foreign_keys(
    dbapi_connection: sqlite3.Connection,
    connection_record: object,
    connection_proxy: object,
) -> None:
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.execute("PRAGMA foreign_keys")
        result = cursor.fetchone()
        if result is None or result[0] != 1:
            raise RuntimeError("SQLite foreign-key enforcement is unavailable")
    finally:
        cursor.close()


def _reference_schema(engine: Engine) -> dict[tuple[str, str, str], tuple[str, ...]]:
    dbapi = engine.dialect.dbapi
    if dbapi is None:
        raise RuntimeError("SQLite DBAPI is unavailable")

    directory = Path(__file__).resolve().parent
    if SQLITE_MIGRATION_ARTIFACTS.keys() != SQLITE_MIGRATION_CHECKSUMS.keys():
        raise RuntimeError("SQLite migration catalog is inconsistent")
    artifacts: dict[str, str] = {}
    for version, filename in SQLITE_MIGRATION_ARTIFACTS.items():
        contents = (directory / filename).read_bytes()
        if hashlib.sha256(contents).hexdigest() != SQLITE_MIGRATION_CHECKSUMS[version]:
            raise RuntimeError(f"SQLite migration artifact checksum mismatch: {version}")
        artifacts[version] = contents.decode("utf-8")
    schema = artifacts["baseline-schema-v1"]
    workflow = artifacts["baseline-workflow-v1"]

    # The reference database is transient; the application database is never initialized.
    reference_engine = create_engine("sqlite://", module=dbapi)
    try:
        with reference_engine.connect() as connection:
            driver_connection = connection.connection.driver_connection
            driver_connection.executescript(schema)
            driver_connection.executescript(workflow)
            objects = _schema_objects(connection)

            json_features = connection.exec_driver_sql(
                """
                SELECT json_valid('{"items":[1,2]}'),
                       json_type('{"items":[1,2]}', '$.items'),
                       (SELECT count(*) FROM json_each('[1,2]'))
                """
            ).one()
            if tuple(json_features) != (1, "array", 2):
                raise RuntimeError("Required SQLite JSON features are unavailable")

            recursive_total = connection.exec_driver_sql(
                """
                WITH RECURSIVE numbers(n) AS (
                    VALUES (1) UNION ALL SELECT n + 1 FROM numbers WHERE n < 2
                )
                SELECT sum(n) FROM numbers
                """
            ).scalar_one()
            window_count = connection.exec_driver_sql(
                """
                SELECT max(position) FROM (
                    SELECT row_number() OVER (ORDER BY value) AS position
                    FROM json_each('[1,2]')
                )
                """
            ).scalar_one()
            if recursive_total != 3 or window_count != 2:
                raise RuntimeError("Required SQLite query features are unavailable")

            inserted = connection.exec_driver_sql(
                """
                INSERT INTO schema_migrations (version, checksum)
                VALUES ('feature-probe', 'first')
                RETURNING checksum
                """
            ).scalar_one()
            updated = connection.exec_driver_sql(
                """
                INSERT INTO schema_migrations (version, checksum)
                VALUES ('feature-probe', 'second')
                ON CONFLICT (version) DO UPDATE SET checksum = excluded.checksum
                RETURNING checksum
                """
            ).scalar_one()
            if inserted != "first" or updated != "second":
                raise RuntimeError("Required SQLite mutation features are unavailable")
            return objects
    finally:
        reference_engine.dispose()


class SqlAlchemyPersistenceBoundary:
    """Provision caller-owned operations over the configured SQLite engine."""

    def __init__(self, engine: Engine) -> None:
        _require_existing_database(engine)
        self._engine = engine
        self._sessions: sessionmaker[Session] = sessionmaker(
            bind=engine, expire_on_commit=False
        )
        self._participants: Mapping[str, object] | None = None
        event.listen(engine, "checkout", _enable_foreign_keys)

    @property
    def participants(self) -> Mapping[str, object]:
        participants = self._participants
        if participants is None:
            raise RuntimeError("Persistence participants have not been registered")
        return participants

    def register_persistence_participants(
        self,
        *,
        identity: IdentityAndWorkspaceMembershipDataAccessManager | None = None,
        security: SecurityConfigurationAndAuditDataAccessManager | None = None,
        product: ProductHierarchyAndOwnershipDataAccessManager | None = None,
        participation: ProjectAndTeamParticipationDataAccessManager | None = None,
        sprint: SprintPlanningAndDeliveryExecutionDataAccessManager | None = None,
        evidence: DeliveryEvidenceAndReportingDataAccessManager | None = None,
        work_activity: WorkMessagesAndActivityDataAccessManager | None = None,
        capacity: CapacityAndAllocationStateDataAccessManager | None = None,
        personal: PersonalPresentationStateDataAccessManager | None = None,
        outbox: LiveInvalidationOutboxDataAccessManager | None = None,
        outcomes: OperationOutcomeService | None = None,
    ) -> None:
        if self._participants is not None:
            raise RuntimeError("Persistence participant registration is frozen")

        from backend.persistence.capacity_and_allocation_state_data_access_manager import (
            CapacityAndAllocationStateDataAccessManager,
        )
        from backend.persistence.delivery_evidence_and_reporting_data_access_manager import (
            DeliveryEvidenceAndReportingDataAccessManager,
        )
        from backend.persistence.identity_and_workspace_membership_data_access_manager import (
            IdentityAndWorkspaceMembershipDataAccessManager,
        )
        from backend.persistence.live_invalidation_outbox_data_access_manager import (
            LiveInvalidationOutboxDataAccessManager,
        )
        from backend.persistence.personal_presentation_state_data_access_manager import (
            PersonalPresentationStateDataAccessManager,
        )
        from backend.persistence.product_hierarchy_and_ownership_data_access_manager import (
            ProductHierarchyAndOwnershipDataAccessManager,
        )
        from backend.persistence.project_and_team_participation_data_access_manager import (
            ProjectAndTeamParticipationDataAccessManager,
        )
        from backend.persistence.security_configuration_and_audit_data_access_manager import (
            SecurityConfigurationAndAuditDataAccessManager,
        )
        from backend.persistence.sprint_planning_and_delivery_execution_data_access_manager import (
            SprintPlanningAndDeliveryExecutionDataAccessManager,
        )
        from backend.persistence.work_messages_and_activity_data_access_manager import (
            WorkMessagesAndActivityDataAccessManager,
        )
        from backend.services.operation_outcome_service import OperationOutcomeService

        candidates = (
            ("identity", identity, IdentityAndWorkspaceMembershipDataAccessManager),
            ("security", security, SecurityConfigurationAndAuditDataAccessManager),
            ("product", product, ProductHierarchyAndOwnershipDataAccessManager),
            ("participation", participation, ProjectAndTeamParticipationDataAccessManager),
            ("sprint", sprint, SprintPlanningAndDeliveryExecutionDataAccessManager),
            ("evidence", evidence, DeliveryEvidenceAndReportingDataAccessManager),
            ("work_activity", work_activity, WorkMessagesAndActivityDataAccessManager),
            ("capacity", capacity, CapacityAndAllocationStateDataAccessManager),
            ("personal", personal, PersonalPresentationStateDataAccessManager),
            ("outbox", outbox, LiveInvalidationOutboxDataAccessManager),
            ("outcomes", outcomes, OperationOutcomeService),
        )
        registered: dict[str, object] = {}
        identities: set[int] = set()
        for name, participant, expected_type in candidates:
            if not isinstance(participant, expected_type):
                raise RuntimeError(f"Invalid or missing persistence participant: {name}")
            if id(participant) in identities:
                raise RuntimeError(f"Duplicate persistence participant: {name}")
            identities.add(id(participant))
            registered[name] = participant

        self._participants = MappingProxyType(registered)

    def verify_storage(self) -> None:
        reference = _reference_schema(self._engine)

        def verify(session: Session) -> None:
            version_text: str = session.execute(text("SELECT sqlite_version()")).scalar_one()
            version = tuple(int(part) for part in version_text.split("."))
            minimum = SQLITE_STORAGE_AND_MIGRATIONS_CONTRACT.minimum_sqlite_version
            if version < minimum:
                raise RuntimeError("SQLite version is below the required minimum")

            if session.execute(text("PRAGMA foreign_keys")).scalar_one() != 1:
                raise RuntimeError("SQLite foreign-key enforcement is unavailable")

            integrity = session.execute(text("PRAGMA integrity_check")).scalars().all()
            if integrity != ["ok"]:
                raise RuntimeError("SQLite integrity verification failed")
            if session.execute(text("PRAGMA foreign_key_check")).first() is not None:
                raise RuntimeError("SQLite foreign-key verification failed")

            actual_schema = _schema_objects(session.connection())
            if actual_schema != reference:
                raise RuntimeError("SQLite schema does not match the required schema")

            actual_migrations: dict[str, str] = {}
            rows = session.execute(
                text("SELECT version, checksum FROM schema_migrations ORDER BY version")
            )
            for row in rows:
                migration_version: str = row[0]
                checksum: str = row[1]
                actual_migrations[migration_version] = checksum
            if actual_migrations != SQLITE_MIGRATION_CHECKSUMS:
                raise RuntimeError("SQLite migration checksum verification failed")

        self.runReadOnly(verify)

    def prepare_concurrent_access(self) -> None:
        """Allow snapshot readers and a writer to use the verified database together."""
        with self._engine.connect() as connection:
            mode = connection.exec_driver_sql("PRAGMA journal_mode = WAL").scalar_one()
            if mode.lower() != "wal":
                raise RuntimeError("SQLite write-ahead logging is unavailable")
            connection.commit()

    # These flows use this boundary for atomic effects; domain decisions remain
    # with their respective controllers and persistence participants.
    # 
    # 
    # 
    # 
    # 
    # 
    # 
    # 
    # 
    # 
    # 
    # 
    # 
    def runTransaction(self, operation: Callable[[Session], _T]) -> _T:
        with self._sessions() as session:
            with session.begin():
                # Reserve the writer before reading authority or revisions. This
                # keeps those checks and the write in one current transaction and
                # avoids upgrading an obsolete SQLite snapshot to a writer.
                session.connection().exec_driver_sql("BEGIN IMMEDIATE")
                result = operation(session)
            return result

    # 
    def runReadOnly(self, operation: Callable[[Session], _T]) -> _T:
        with self._engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA query_only = ON")
            connection.commit()
            try:
                with self._sessions(bind=connection) as session:
                    with session.begin():
                        session.connection().exec_driver_sql("BEGIN")
                        # Authorization facts can be reused only inside this
                        # immutable SQLite read snapshot, never a write transaction.
                        session.info["jext_read_only_authorization_facts"] = {}
                        result = operation(session)
                    return result
            finally:
                connection.exec_driver_sql("PRAGMA query_only = OFF")
                connection.commit()


# 
