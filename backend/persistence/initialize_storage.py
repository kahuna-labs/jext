"""Explicitly initialize a new database from this release's schema artifacts."""

from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import os
from pathlib import Path
import sqlite3

from sqlalchemy import create_engine
from sqlalchemy.engine import URL

from backend.config.runtime_contracts import (
    SQLITE_MIGRATION_ARTIFACTS,
    SQLITE_MIGRATION_CHECKSUMS,
    SQLITE_STORAGE_AND_MIGRATIONS_CONTRACT,
)
from backend.persistence.sql_alchemy_persistence_boundary import SqlAlchemyPersistenceBoundary


def initialize_storage(path: Path) -> None:
    """Create and verify a new database; never replace an existing file."""
    if not path.is_absolute():
        raise ValueError("Database path must be absolute")
    if sqlite3.sqlite_version_info < SQLITE_STORAGE_AND_MIGRATIONS_CONTRACT.minimum_sqlite_version:
        raise RuntimeError("SQLite version is below the required minimum")
    if SQLITE_MIGRATION_ARTIFACTS.keys() != SQLITE_MIGRATION_CHECKSUMS.keys():
        raise RuntimeError("SQLite migration catalog is inconsistent")

    artifacts = {}
    for version, filename in SQLITE_MIGRATION_ARTIFACTS.items():
        contents = (Path(__file__).resolve().parent / filename).read_bytes()
        if hashlib.sha256(contents).hexdigest() != SQLITE_MIGRATION_CHECKSUMS[version]:
            raise RuntimeError(f"SQLite migration artifact checksum mismatch: {version}")
        artifacts[version] = contents.decode("utf-8")

    # The baseline contains its own transaction wrapper. Execute its contents
    # and the workflow artifact in one transaction with the migration records.
    baseline = artifacts["baseline-schema-v1"]
    lines = baseline.splitlines(keepends=True)
    wrappers = {"PRAGMA foreign_keys = ON;", "BEGIN;", "COMMIT;"}
    baseline = "".join(line for line in lines if line.strip() not in wrappers)
    if sum(line.strip() in wrappers for line in lines) != len(wrappers):
        raise RuntimeError("Unexpected SQLite baseline transaction wrapper")

    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("PRAGMA foreign_keys = ON")
            connection.executescript("BEGIN;\n" + baseline + "\n" + artifacts["baseline-workflow-v1"])
            connection.executemany(
                "INSERT INTO schema_migrations (version, checksum) VALUES (?, ?)",
                SQLITE_MIGRATION_CHECKSUMS.items(),
            )
            if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise RuntimeError("SQLite foreign-key verification failed")
            if connection.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RuntimeError("SQLite integrity verification failed")
        engine = create_engine(URL.create("sqlite", database=str(path)))
        try:
            SqlAlchemyPersistenceBoundary(engine).verify_storage()
        finally:
            engine.dispose()
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="absolute path to a new database")
    args = parser.parse_args()
    initialize_storage(args.database)
    print(f"Initialized and verified {args.database}")


if __name__ == "__main__":
    main()
