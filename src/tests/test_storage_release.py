"""Checks the explicit release initializer against a real local SQLite file."""

import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from sqlalchemy import create_engine
from sqlalchemy.engine import URL

from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS
from backend.persistence.initialize_storage import initialize_storage
from backend.persistence.sql_alchemy_persistence_boundary import SqlAlchemyPersistenceBoundary


class StorageReleaseTests(unittest.TestCase):
    def test_initialize_and_verify_existing_file_is_never_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "release.sqlite3"
            initialize_storage(path)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
            with sqlite3.connect(path) as db:
                self.assertEqual(dict(db.execute("SELECT version, checksum FROM schema_migrations")),
                                 dict(SQLITE_MIGRATION_CHECKSUMS))
            engine = create_engine(URL.create("sqlite", database=str(path)))
            try:
                SqlAlchemyPersistenceBoundary(engine).verify_storage()
            finally:
                engine.dispose()
            original = path.read_bytes()
            with self.assertRaises(FileExistsError):
                initialize_storage(path)
            self.assertEqual(path.read_bytes(), original)

    def test_requires_absolute_path(self):
        with self.assertRaisesRegex(ValueError, "absolute"):
            initialize_storage(Path("relative.sqlite3"))


if __name__ == "__main__":
    unittest.main()
