"""Startup and transaction checks using disposable, real SQLite databases."""

from contextlib import closing
import base64
import hashlib
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import OperationalError

import backend.app as application
from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS
from backend.persistence.initialize_storage import initialize_storage
from backend.persistence.sql_alchemy_persistence_boundary import SqlAlchemyPersistenceBoundary

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_DIR = ROOT / "backend/persistence"


def settings(path):
    return {
        "JEXT_DATABASE_PATH": str(path), "JEXT_TRUSTED_ORIGINS": "https://testserver",
        "JEXT_SESSION_COOKIE_NAME": "jext_session",
        "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"s" * 32).decode().rstrip("="),
        "JEXT_SESSION_LIFETIME_SECONDS": "3600", "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
        "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices",
    }


class StorageBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="jext-storage-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.database = self.root / "db.sqlite3"
        initialize_storage(self.database)

    def startup(self, path):
        with patch.dict(os.environ, settings(path)):
            with TestClient(create_app()):
                pass

    def test_startup_rejects_missing_corrupt_or_inconsistent_storage(self):
        self.startup(self.database)
        missing = self.root / "missing.sqlite3"
        with self.assertRaises(RuntimeError):
            self.startup(missing)
        self.assertFalse(missing.exists())
        with self.assertRaises(RuntimeError):
            SqlAlchemyPersistenceBoundary(create_engine("sqlite:///:memory:"))
        with self.assertRaises(RuntimeError):
            SqlAlchemyPersistenceBoundary(create_engine("sqlite:///file://otherhost/db?uri=true"))

        alterations = {
            "missing migration": "DELETE FROM schema_migrations WHERE version='baseline-schema-v1'",
            "wrong checksum": "UPDATE schema_migrations SET checksum='wrong' WHERE version='baseline-schema-v1'",
            "extra schema": "CREATE TABLE unexpected (id TEXT)",
            "foreign key": "INSERT INTO workspace_memberships VALUES ('absent', 'absent', 1, 40)",
        }
        for name, sql in alterations.items():
            with self.subTest(name=name):
                path = self.root / (name.replace(" ", "-") + ".sqlite3")
                shutil.copyfile(self.database, path)
                with closing(sqlite3.connect(path)) as connection, connection:
                    connection.execute("PRAGMA foreign_keys = OFF")
                    connection.execute(sql)
                before = path.read_bytes()
                with self.assertRaises(RuntimeError):
                    self.startup(path)
                self.assertEqual(path.read_bytes(), before)

        corrupt = self.root / "corrupt.sqlite3"
        shutil.copyfile(self.database, corrupt)
        with corrupt.open("r+b") as f:
            f.write(b"not a sqlite database")
        before = corrupt.read_bytes()
        with self.assertRaises(Exception):
            self.startup(corrupt)
        self.assertEqual(corrupt.read_bytes(), before)

    def test_read_only_session_cannot_write(self):
        engine = create_engine(URL.create("sqlite", database=str(self.database)))
        try:
            boundary = SqlAlchemyPersistenceBoundary(engine)
            with self.assertRaises(OperationalError):
                boundary.runReadOnly(lambda session: session.execute(
                    text("INSERT INTO workspaces VALUES ('w', 'Write', 40, 0)")))
            self.assertEqual(boundary.runReadOnly(
                lambda session: session.execute(text("SELECT count(*) FROM workspaces")).scalar_one()), 0)
        finally:
            engine.dispose()

    def test_reader_snapshot_does_not_block_confirmed_write(self):
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO workspaces VALUES ('w', 'Before', 40, 0)")
        with patch.dict(os.environ, settings(self.database)):
            app = create_app()
        engine = create_engine(URL.create("sqlite", database=str(self.database)), connect_args={"timeout": 0.5})
        boundary = SqlAlchemyPersistenceBoundary(engine)
        entered, release = threading.Event(), threading.Event()
        observed, errors = [], []

        def read_snapshot():
            try:
                def read(session):
                    observed.append(session.execute(text("SELECT name FROM workspaces WHERE id='w'")).scalar_one())
                    entered.set()
                    if not release.wait(5):
                        raise TimeoutError("reader was not released")
                    observed.append(session.execute(text("SELECT name FROM workspaces WHERE id='w'")).scalar_one())
                boundary.runReadOnly(read)
            except BaseException as exc:
                errors.append(exc)

        try:
            with TestClient(app):
                reader = threading.Thread(target=read_snapshot)
                reader.start()
                self.assertTrue(entered.wait(3))
                try:
                    boundary.runTransaction(lambda session: session.execute(
                        text("UPDATE workspaces SET name='After', revision=revision+1 WHERE id='w'")))
                finally:
                    release.set()
                    reader.join(5)
                self.assertFalse(reader.is_alive())
                self.assertEqual(errors, [])
                self.assertEqual(observed, ["Before", "Before"])
                self.assertEqual(boundary.runReadOnly(lambda session: session.execute(
                    text("SELECT name, revision FROM workspaces WHERE id='w'")).one()), ("After", 1))
        finally:
            release.set()
            engine.dispose()

    def test_writers_validate_after_the_preceding_commit(self):
        with sqlite3.connect(self.database) as db:
            db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
        with patch.dict(os.environ, settings(self.database)):
            app = create_app()
        engine = create_engine(URL.create("sqlite", database=str(self.database)))
        boundary = SqlAlchemyPersistenceBoundary(engine)
        first_entered, release_first, second_entered = threading.Event(), threading.Event(), threading.Event()
        revisions, errors = [], []

        def writer(first):
            try:
                def change(session):
                    revision = session.execute(text("SELECT revision FROM workspaces WHERE id='w'")).scalar_one()
                    revisions.append(revision)
                    if first:
                        first_entered.set()
                        if not release_first.wait(5):
                            raise TimeoutError("writer was not released")
                    else:
                        second_entered.set()
                    session.execute(text("UPDATE workspaces SET revision=revision+1 WHERE id='w'"))
                boundary.runTransaction(change)
            except BaseException as exc:
                errors.append(exc)

        try:
            with TestClient(app):
                first = threading.Thread(target=writer, args=(True,))
                second = threading.Thread(target=writer, args=(False,))
                first.start()
                self.assertTrue(first_entered.wait(3))
                second.start()
                try:
                    self.assertFalse(second_entered.wait(0.25))
                finally:
                    release_first.set()
                    first.join(5)
                    second.join(5)
                self.assertFalse(first.is_alive() or second.is_alive())
                self.assertEqual(errors, [])
                self.assertEqual(revisions, [0, 1])
                self.assertEqual(boundary.runReadOnly(lambda session: session.execute(
                    text("SELECT revision FROM workspaces WHERE id='w'")).scalar_one()), 2)
        finally:
            release_first.set()
            engine.dispose()

    def test_registration_is_complete_distinct_and_frozen(self):
        engine = create_engine(URL.create("sqlite", database=str(self.database)))
        participants = {
            "identity": application.IdentityAndWorkspaceMembershipDataAccessManager(),
            "security": application.SecurityConfigurationAndAuditDataAccessManager(),
            "product": application.ProductHierarchyAndOwnershipDataAccessManager(),
            "participation": application.ProjectAndTeamParticipationDataAccessManager(),
            "sprint": application.SprintPlanningAndDeliveryExecutionDataAccessManager(),
            "evidence": application.DeliveryEvidenceAndReportingDataAccessManager(),
            "work_activity": application.WorkMessagesAndActivityDataAccessManager(),
            "capacity": application.CapacityAndAllocationStateDataAccessManager(),
            "personal": application.PersonalPresentationStateDataAccessManager(),
            "outbox": application.LiveInvalidationOutboxDataAccessManager(),
            "outcomes": application.OperationOutcomeService(),
        }
        class Duplicate(application.IdentityAndWorkspaceMembershipDataAccessManager,
                        application.SecurityConfigurationAndAuditDataAccessManager):
            pass
        try:
            boundary = SqlAlchemyPersistenceBoundary(engine)
            with self.assertRaises(RuntimeError):
                _ = boundary.participants
            with self.assertRaises(RuntimeError):
                boundary.register_persistence_participants(**{**participants, "identity": None})
            duplicate = Duplicate()
            with self.assertRaisesRegex(RuntimeError, "Duplicate"):
                boundary.register_persistence_participants(**{**participants, "identity": duplicate, "security": duplicate})
            boundary.register_persistence_participants(**participants)
            self.assertEqual(dict(boundary.participants), participants)
            with self.assertRaises(TypeError):
                boundary.participants["identity"] = None
            with self.assertRaises(RuntimeError):
                boundary.register_persistence_participants(**participants)
        finally:
            engine.dispose()

    def test_old_sqlite_rejects_startup_without_modifying_database(self):
        env = dict(os.environ, **settings(self.database))
        env.pop("LD_LIBRARY_PATH", None)
        version = subprocess.check_output(
            [sys.executable, "-c", "import sqlite3; print(sqlite3.sqlite_version)"], env=env, text=True, timeout=10,
        ).strip()
        if tuple(int(part) for part in version.split(".")) >= (3, 51, 3):
            self.skipTest("unmodified interpreter already has a supported SQLite")
        before = self.database.read_bytes()
        result = subprocess.run([sys.executable, "-c", "from backend.app import create_app; create_app()"],
                                env=env, capture_output=True, text=True, timeout=20)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SQLite version is below the required minimum", result.stderr)
        self.assertEqual(self.database.read_bytes(), before)

    def test_documented_working_day_upgrade_and_unknown_history(self):
        current = (SCHEMA_DIR / "sqlite_schema.sql").read_text()
        start = current.index("-- A missing row means the workspace has not established a daily distribution.\n")
        end = current.index("CREATE TABLE workspace_memberships", start)
        old_schema = current[:start] + current[end:]
        old_checksum = "17ed5329553c3b32a63e09f92ff0bd359ae890f336695ed8822cf420c2c34494"
        self.assertEqual(hashlib.sha256(old_schema.encode()).hexdigest(), old_checksum)
        old = self.root / "preceding.sqlite3"
        with closing(sqlite3.connect(old)) as connection, connection:
            connection.executescript(old_schema)
            connection.executescript((SCHEMA_DIR / "sqlite_project_workflow_rules_schema.sql").read_text())
            connection.executemany("INSERT INTO schema_migrations VALUES (?, ?)", [
                ("baseline-schema-v1", old_checksum),
                ("baseline-workflow-v1", SQLITE_MIGRATION_CHECKSUMS["baseline-workflow-v1"]),
            ])
            connection.execute("INSERT INTO workspaces VALUES ('w', 'Retained', 37.5, 3)")
        with self.assertRaises(RuntimeError):
            self.startup(old)
        unknown = self.root / "unknown.sqlite3"
        shutil.copyfile(old, unknown)
        script = (SCHEMA_DIR / "sqlite_upgrade_working_day_weights_v1.sql").read_text()
        with closing(sqlite3.connect(unknown)) as connection, connection:
            connection.execute("UPDATE schema_migrations SET checksum='unknown' WHERE version='baseline-schema-v1'")
        with self.assertRaises(sqlite3.IntegrityError):
            with closing(sqlite3.connect(unknown)) as connection, connection:
                connection.executescript(script)
        with closing(sqlite3.connect(unknown)) as connection:
            self.assertEqual(connection.execute("SELECT name, revision FROM workspaces").fetchone(), ("Retained", 3))
            self.assertIsNone(connection.execute(
                "SELECT name FROM sqlite_schema WHERE name='workspace_working_day_weights'").fetchone())
            self.assertEqual(connection.execute(
                "SELECT checksum FROM schema_migrations WHERE version='baseline-schema-v1'").fetchone(), ("unknown",))
        with closing(sqlite3.connect(old)) as connection:
            connection.executescript(script)
            self.assertEqual(connection.execute("SELECT name, standard_week_hours, revision FROM workspaces").fetchone(),
                             ("Retained", 37.5, 3))
            self.assertEqual(dict(connection.execute("SELECT version, checksum FROM schema_migrations")),
                             dict(SQLITE_MIGRATION_CHECKSUMS))
        self.startup(old)

    def test_legacy_upgrade_chain_preserves_work_and_rejects_invalid_rows(self):
        # Reconstruct the older table shapes specified by the upgrade scripts;
        # the exact historical schema files are not present in this checkout.
        old = self.root / "legacy.sqlite3"
        shutil.copyfile(self.database, old)
        with closing(sqlite3.connect(old)) as db, db:
            db.executescript('''
                PRAGMA foreign_keys=OFF;
                DROP TABLE workspace_working_day_weights;
                DROP TRIGGER work_activity_initiative_identity_insert;
                DROP TRIGGER work_activity_epic_identity_insert;
                DROP TRIGGER work_activity_story_identity_insert;
                DROP TRIGGER work_activity_task_identity_insert;
                DROP TABLE work_activity_events;
                DROP TABLE work_activity_objects;
                DROP TABLE product_owners;
                DROP TABLE operation_outcomes;
                DROP TRIGGER project_workflow_transitions_insert;
                DROP TRIGGER project_workflow_transitions_update;
                DROP TRIGGER project_workflow_revision_update;
                CREATE TABLE product_owners (product_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
                    account_id TEXT NOT NULL, PRIMARY KEY (product_id, workspace_id, account_id)) STRICT;
                CREATE TABLE work_activity_events (id TEXT PRIMARY KEY NOT NULL, initiative_id TEXT,
                    epic_id TEXT, story_id TEXT, task_id TEXT, actor_id TEXT NOT NULL, action TEXT NOT NULL,
                    before_values TEXT, after_values TEXT, recorded_at_utc TEXT NOT NULL) STRICT;
                CREATE TABLE operation_outcomes (workspace_id TEXT NOT NULL, actor_id TEXT NOT NULL,
                    operation_kind TEXT NOT NULL, operation_id TEXT NOT NULL, intent_digest TEXT NOT NULL,
                    state TEXT NOT NULL, receipt TEXT, revision INTEGER NOT NULL,
                    PRIMARY KEY (workspace_id, actor_id, operation_kind, operation_id)) STRICT;
            ''')
            db.execute("UPDATE schema_migrations SET checksum=? WHERE version='baseline-schema-v1'",
                       ("5cd5f61f61086a23ebea819e4d649fba04540eeda18e5819f14613376ff90b58",))
            db.execute("UPDATE schema_migrations SET checksum=? WHERE version='baseline-workflow-v1'",
                       ("63a77fad365130482dee02578456eb845ad478eab7bfcb7f73ce78629af39bbb",))
            db.execute("INSERT INTO workspaces VALUES ('w', 'Retained', 40, 2)")
            db.execute("INSERT INTO accounts VALUES ('a', 'Actor', 'a@example.test', 'hash', 1, 0)")
            db.execute("INSERT INTO workspace_memberships VALUES ('w', 'a', 1, 40)")
            db.execute("INSERT INTO products VALUES ('p', 'w', 'Product', '', '', 0, 0)")
            db.execute("INSERT INTO product_owners VALUES ('p', 'w', 'a')")
            db.execute("INSERT INTO initiatives VALUES ('i', 'p', 'Initiative', '', '', NULL, 0)")
            db.execute("INSERT INTO work_activity_events VALUES ('event', 'i', NULL, NULL, NULL, 'a', 'changed', '{}', '{}', '2026-01-01')")
            db.execute("INSERT INTO operation_outcomes VALUES ('w', 'a', 'task.execution', 'op', ?, 'confirmed', '{}', 1)",
                       ("sha256=" + "a" * 64,))
            db.execute("INSERT INTO teams VALUES ('team', 'w', 'Team', 0)")
            db.execute("INSERT INTO projects VALUES ('project', 'w', 'p', 'PR', 'Project', 0)")
            db.execute("INSERT INTO project_team_associations VALUES ('project', 'w', 'team')")
            db.execute("INSERT INTO project_workflow_rules VALUES ('project', '[\"backlog\",\"done\"]', '[{\"from\":\"backlog\",\"to\":\"done\"}]', 2)")
        baseline = (SCHEMA_DIR / "sqlite_upgrade_baseline_v1.sql").read_text()
        recovery = (SCHEMA_DIR / "sqlite_upgrade_recovery_scope_v1.sql").read_text()
        working_day = (SCHEMA_DIR / "sqlite_upgrade_working_day_weights_v1.sql").read_text()
        # Each failed upgrade closes and rolls back its own transaction.
        for label, modification in (
            ("history", "UPDATE schema_migrations SET checksum='unknown' WHERE version='baseline-schema-v1'"),
            ("outcome", "UPDATE operation_outcomes SET intent_digest='invalid'"),
            ("workflow", "UPDATE project_workflow_rules SET transitions='[{\"from\":\"backlog\",\"to\":\"review\"}]'"),
        ):
            with self.subTest(label=label):
                invalid = self.root / f"legacy-{label}.sqlite3"
                shutil.copyfile(old, invalid)
                with closing(sqlite3.connect(invalid)) as db, db:
                    db.execute(modification)
                with self.assertRaises(sqlite3.IntegrityError):
                    with closing(sqlite3.connect(invalid)) as db, db:
                        db.executescript(baseline)
                with closing(sqlite3.connect(invalid)) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM pragma_table_xinfo('product_owners')").fetchone(), (3,))
                    self.assertIsNone(db.execute("SELECT name FROM sqlite_schema WHERE name='work_activity_objects'").fetchone())
                    self.assertEqual(db.execute("SELECT count(*) FROM work_activity_events").fetchone(), (1,))

        with closing(sqlite3.connect(old)) as db:
            db.executescript(baseline)
            self.assertEqual(db.execute("SELECT product_id, workspace_id, account_id, revision FROM product_owners").fetchone(),
                             ("p", "w", "a", 0))
            self.assertEqual(db.execute("SELECT id, initiative_id, actor_id, action FROM work_activity_events").fetchone(),
                             ("event", "i", "a", "changed"))
            self.assertEqual(db.execute("SELECT task_project_id, task_sprint_id, task_id FROM operation_outcomes").fetchone(),
                             (None, None, None))
            unknown_recovery = self.root / "unknown-recovery.sqlite3"
            shutil.copyfile(old, unknown_recovery)
            with closing(sqlite3.connect(unknown_recovery)) as invalid, invalid:
                invalid.execute("UPDATE schema_migrations SET checksum='unknown' WHERE version='baseline-schema-v1'")
            with self.assertRaises(sqlite3.IntegrityError):
                with closing(sqlite3.connect(unknown_recovery)) as invalid, invalid:
                    invalid.executescript(recovery)
            with closing(sqlite3.connect(unknown_recovery)) as invalid:
                self.assertEqual(invalid.execute("SELECT count(*) FROM pragma_table_xinfo('operation_outcomes')").fetchone(), (11,))
                self.assertEqual(invalid.execute("SELECT receipt FROM operation_outcomes").fetchone(), ("{}",))
            db.executescript(recovery)
            self.assertEqual(db.execute("SELECT receipt, recovery_scope FROM operation_outcomes").fetchone(), ("{}", None))
            db.executescript(working_day)
            self.assertEqual(dict(db.execute("SELECT version, checksum FROM schema_migrations")),
                             dict(SQLITE_MIGRATION_CHECKSUMS))
        self.startup(old)


if __name__ == "__main__":
    unittest.main()
