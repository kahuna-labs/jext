# Dependency and toolchain setup

The checked toolchain is Node 20.20.2, npm 11.4.2 and CPython 3.12.13
(`.tool-versions` and `package.json`). The npm lock was resolved with a
2025-11-01 cutoff to keep transitive packages in the same period as the
source APIs. Install the specified npm version if the selected Node toolchain
provides another version (`npm install --global npm@11.4.2`).

From the repository root:

```sh
npm ci --ignore-scripts
npm run typecheck
npm run build -- --outDir /tmp/jext-frontend-build

JEXT_VENV=${JEXT_VENV:-/tmp/jext-venv}
python3.12 -m venv "$JEXT_VENV"
"$JEXT_VENV/bin/python" -m pip install --no-deps --only-binary=:all: -r backend/requirements.txt
"$JEXT_VENV/bin/python" -m pip check
```

The Python requirements pin the complete dependency set, including transitive
packages; `--no-deps` prevents an unlocked dependency resolution. Binary wheels
are required by the documented install command.

The storage contract requires SQLite 3.51.3 or newer, while the Python standard
library uses the SQLite library linked into the interpreter. On Linux with a
dynamically linked Python sqlite3 extension, build the pinned, checksum-verified
SQLite release outside the repository and put it on the library search path:

```sh
scripts/install-sqlite.sh
JEXT_TOOLCHAIN_HOME=${JEXT_TOOLCHAIN_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}/jext-toolchains}
export LD_LIBRARY_PATH="$JEXT_TOOLCHAIN_HOME/sqlite/3.51.3/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
"$JEXT_VENV/bin/python" -c 'import sqlite3; print(sqlite3.sqlite_version)'
```

The build requires a C compiler, make, curl, tar and sha256sum. If Python is
statically linked or does not use the library search path, use a Python build
linked to SQLite 3.51.3 or newer and confirm the printed version instead.

This release's explicit database initialization must apply the checked-in
`backend/persistence/sqlite_schema.sql` and then
`backend/persistence/sqlite_project_workflow_rules_schema.sql`, and record the
version/checksum pairs in `SQLITE_MIGRATION_CHECKSUMS` in `schema_migrations`.
The checksums are SHA-256 of the exact artifact bytes. Startup verifies the
artifacts, schema and complete migration catalog; it never initializes or
upgrades a database. For the original checked baseline identified by schema
checksum `5cd5f61f61086a23ebea819e4d649fba04540eeda18e5819f14613376ff90b58`,
the explicit upgrade is `backend/persistence/sqlite_upgrade_baseline_v1.sql`.
Stop the application, back up the database, and run the entire script with a
client that stops on its first error and rolls back or closes its connection.
It preserves existing activity, assigns ownership association identities, leaves
old outcome scopes unknown, and validates existing workflow rules; invalid old
outcomes or workflow rules abort the transaction.
The checked snapshot with schema checksum
`d39d3307e270eccce4e49b20c9822cd516570d0b80a55d39f63a062034626ff9` requires
`backend/persistence/sqlite_upgrade_recovery_scope_v1.sql` next. Run it with the
same backup, stopped-writer and stop-on-error precautions; it preserves legacy
outcomes without inventing their original recovery scopes. The original baseline
upgrade must be followed by this upgrade as well.
Other migration histories require a separately verified upgrade. Initialization
and migration are not performed at startup.

For the immediately preceding schema with baseline checksum
`17ed5329553c3b32a63e09f92ff0bd359ae890f336695ed8822cf420c2c34494`,
run `backend/persistence/sqlite_upgrade_working_day_weights_v1.sql` with the
same backup and stopped-writer precautions. Earlier upgrades must be followed
by this one. It leaves distributions unset; it does not invent a work week.
When provisioning a workspace, the database administrator may establish its
seven relative Monday–Sunday weights in `workspace_working_day_weights` using
the workspace's agreed schedule. The values must be nonnegative integers with
a positive sum. No row means that scheduled capacity remains unresolved.

For each applicable upgrade above, after stopping writers and backing up the
database, run the following with the script path for that step. The connection
opens an existing file only and closes on the first error, rolling back an
unfinished transaction:

```sh
"$JEXT_VENV/bin/python" - "$JEXT_DATABASE_PATH" backend/persistence/sqlite_upgrade_working_day_weights_v1.sql <<'PY'
from contextlib import closing
from pathlib import Path
import sqlite3, sys

if sqlite3.sqlite_version_info < (3, 51, 3):
    raise SystemExit('SQLite 3.51.3 or newer is required')
database = Path(sys.argv[1]).resolve(strict=True)
with closing(sqlite3.connect(database.as_uri() + '?mode=rw', uri=True)) as connection:
    connection.executescript(Path(sys.argv[2]).read_text())
PY
```

Use the script shown only for the immediately preceding working-day schema;
run earlier applicable scripts in the order above. After the final step, verify
the current schema and checksums before restarting the application:

```sh
"$JEXT_VENV/bin/python" - "$JEXT_DATABASE_PATH" <<'PY'
from pathlib import Path
import sys
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from backend.persistence.sql_alchemy_persistence_boundary import SqlAlchemyPersistenceBoundary

engine = create_engine(URL.create('sqlite', database=str(Path(sys.argv[1]).resolve(strict=True))))
try:
    SqlAlchemyPersistenceBoundary(engine).verify_storage()
finally:
    engine.dispose()
PY
```

The ASGI factory is `backend.app:create_app`. It requires these environment
settings: `JEXT_DATABASE_PATH` (absolute existing database path),
`JEXT_TRUSTED_ORIGINS` (comma-separated HTTPS origins), `JEXT_SESSION_COOKIE_NAME`,
`JEXT_SESSION_CSRF_SECRET` (persistent, unpadded base64url encoding of at least
32 secret bytes), `JEXT_SESSION_LIFETIME_SECONDS`, and
`JEXT_RECOVERY_LIFETIME_SECONDS` (positive seconds). The allocation-choices
route is configured with `JEXT_ALLOCATION_CHOICES_PATH`, starting with
`/api/workspaces/{workspace_id}/`. Handoff Project choices use the canonical
Product route. These choice endpoints remain unavailable until their transport
and authorization implementations are completed.

Sign-in allows attempts while the persistent 15-minute address bucket has fewer
than five failures. Failed attempts are counted, including attempts while
limited; successful verification clears the bucket. Account lookup is exact,
while the bucket stores a digest of the stripped, case-folded email. An enrolled
TOTP credential stores its Base32 seed as ASCII bytes and requires a current
six-digit code. Credential verification and failure accounting share a
write-reserved transaction; the controller commits the session separately
before issuing its cookie.

Own personal arrangements use the distinct `personal_arrangement_read` and
`personal_arrangement_update` capabilities on a workspace-scoped role and
binding. These decisions do not grant Board or Project access. Policy denials and scoped restrictions are evaluated from current facts; unknown policy settings remain unavailable.
The `workspace_discover` capability separately permits a workspace to appear
in the authenticated workspace list; choosing a Project or perspective still
requires its own decision.

After providing the settings and an initialized, verified database, the intended
single-worker launch from the repository root is:

```sh
"$JEXT_VENV/bin/uvicorn" backend.app:create_app --factory --host 127.0.0.1 --port 8000 --workers 1 --timeout-graceful-shutdown 5
```

Terminate Uvicorn with SIGTERM for shutdown. Keep the graceful-shutdown limit so
open live streams are cancelled and application resources can be released.
Deploy behind HTTPS with forwarded
scheme headers accepted only from the configured trusted proxy, and use one
application instance per database. Recovery also requires the configured link
signing secret and origin, the absolute recovery-form path in
`BACKEND_AUTH_LINK_PATH`, `BACKEND_SMTP_HOST`, and an envelope address in
`BACKEND_SMTP_SENDER`. The signing secret must contain at least 32 UTF-8 bytes.
Account invitations use the same link and relay settings. An administrator needs
the workspace-scoped `account_invite` capability; eligible recipients are active,
already provisioned accounts with active membership in that workspace.
SMTP is optional for the rest of the application; an unavailable relay does not
confirm recovery delivery. The factory and startup have been verified with
SQLite 3.51.3; several required operations remain incomplete.
