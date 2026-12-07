# Jext

Jext is a React/TypeScript workspace with a FastAPI, SQLAlchemy and SQLite
backend. This checkout can start both processes, but a new database contains no
accounts or workspaces, and there is no checked-in seed or initial-admin
provisioning command. Use an already provisioned, compatible database to sign
in. Some application operations remain incomplete; startup is not a guarantee
that every journey is available.

## Prerequisites

- Node.js 20.20.2 and npm 11.4.2; Python 3.12.13 and pip. Versions are recorded
  in `.tool-versions` and `package.json`.
- SQLite **3.51.3 or newer linked to Python's `sqlite3` module**. The system
  `sqlite3` executable's version is not sufficient evidence. On Linux, the
  supplied installer needs a C compiler, make, curl, tar and sha256sum.
- Caddy 2 for the local HTTPS reverse proxy. A browser must trust Caddy's
  local certificate authority.
- Free local ports 5173, 8000 and 8443, plus 2019 for Caddy's local admin API.
- A persistent local database directory. Each database supports one API
  instance with one Uvicorn worker.

## Install

Run these commands from the repository root:

```sh
npm ci --ignore-scripts

export JEXT_VENV="$HOME/.local/share/jext/venv"
python3.12 -m venv "$JEXT_VENV"
"$JEXT_VENV/bin/python" -m pip install --no-deps --only-binary=:all: -r backend/requirements.txt
"$JEXT_VENV/bin/python" -m pip check
```

`package-lock.json` locks npm dependencies. `backend/requirements.txt` pins the
complete Python dependency set, including transitive packages; the install
requires compatible binary wheels and does not include wheel hashes.

Check the SQLite version used by the virtual environment:

```sh
"$JEXT_VENV/bin/python" -c 'import sqlite3; print(sqlite3.sqlite_version)'
```

If it is below 3.51.3, a dynamically linked Linux Python can use the pinned,
checksum-verified library installed by the supplied script:

```sh
scripts/install-sqlite.sh
export JEXT_TOOLCHAIN_HOME="${JEXT_TOOLCHAIN_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}/jext-toolchains}"
export LD_LIBRARY_PATH="$JEXT_TOOLCHAIN_HOME/sqlite/3.51.3/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
"$JEXT_VENV/bin/python" -c 'import sqlite3; print(sqlite3.sqlite_version)'
```

Set `LD_LIBRARY_PATH` in every shell running the API, storage commands or Python
checks. If Python is statically linked, use a Python build linked to a supported
SQLite version instead. See [TOOLCHAIN.md](TOOLCHAIN.md) for storage upgrades
and additional deployment details.

## Database and environment

Initialize only a **new** database. The directory must exist and the database
path must not already exist. Startup verifies the schema but never initializes
or upgrades it.

```sh
mkdir -p "$HOME/.local/share/jext"
export JEXT_DATABASE_PATH="$HOME/.local/share/jext/jext.sqlite3"
"$JEXT_VENV/bin/python" -m backend.persistence.initialize_storage "$JEXT_DATABASE_PATH"
```

For an existing database, set `JEXT_DATABASE_PATH` to its absolute path and
follow the upgrade instructions in `TOOLCHAIN.md` if necessary. Configure the
API in its shell as follows:

```sh
export JEXT_TRUSTED_ORIGINS='https://localhost:8443'
export JEXT_SESSION_COOKIE_NAME='jext_session'
export JEXT_SESSION_LIFETIME_SECONDS=3600
export JEXT_RECOVERY_LIFETIME_SECONDS=3600
export JEXT_ALLOCATION_CHOICES_PATH='/api/workspaces/{workspace_id}/allocation-choices'
```

Also set `JEXT_SESSION_CSRF_SECRET` to a persistent, unpadded base64url secret
of at least 32 bytes. Generate it once using the command below, store it
securely, and export the saved value in the API shell. Changing it invalidates
existing session CSRF evidence.

```sh
"$JEXT_VENV/bin/python" -c 'import secrets; print(secrets.token_urlsafe(32))'
export JEXT_SESSION_CSRF_SECRET='<saved-secret>'
```

The allocation choices path must begin with `/api/workspaces/{workspace_id}/`.
Recovery email additionally requires
`BACKEND_AUTH_LINK_SIGNING_SECRET` (at least 32 UTF-8 bytes),
`BACKEND_AUTH_LINK_ORIGIN` (HTTPS), `BACKEND_AUTH_LINK_PATH` (the absolute
browser recovery-form path), `BACKEND_SMTP_HOST`, and `BACKEND_SMTP_SENDER`;
see `backend/.env.template`. These settings are read
from the process environment, not automatically loaded from the template.

## Run locally

Start the API in the configured shell. Its entrypoint is
`backend.app:create_app`:

```sh
"$JEXT_VENV/bin/uvicorn" backend.app:create_app --factory --host 127.0.0.1 --port 8000 --workers 1 --proxy-headers --forwarded-allow-ips 127.0.0.1 --timeout-graceful-shutdown 5
```

In a second shell at the repository root, start Vite. The browser entrypoint is
`index.html` → `frontend/main.tsx`:

```sh
npm run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

The browser and `/api/*` must share an HTTPS origin. Create a local Caddy
configuration, then run it in a third shell:

```sh
cat > /tmp/jext.Caddyfile <<'EOF'
{
  auto_https disable_redirects
  skip_install_trust
}
https://localhost:8443 {
  tls internal
  handle /api/* {
    reverse_proxy 127.0.0.1:8000
  }
  handle {
    reverse_proxy 127.0.0.1:5173
  }
}
EOF
caddy run --config /tmp/jext.Caddyfile --adapter caddyfile
```

After Caddy starts, run `caddy trust` in another shell to install its local root
certificate, following any operating-system permission prompts. Some browsers
need the certificate imported into their own trust store. Open
**https://localhost:8443/**. Vite is also reachable at
`http://127.0.0.1:5173/` and the API at `http://127.0.0.1:8000/`, but direct
HTTP does not satisfy the authentication origin and secure-cookie requirements.
Uvicorn accepts forwarded headers only from the local proxy in this example.
Stop each process with Ctrl+C. The five-second graceful-shutdown limit closes
remaining live streams so application shutdown can release database resources.

Check readiness after all three processes start. The frontend request should
return the HTML document, and an unauthenticated request to `/api/session`
should reach the API and return 401; these checks do not establish that a user
can sign in. Use the local CA certificate (or a trusted browser) for HTTPS:

```sh
curl --fail --cacert "$HOME/.local/share/caddy/pki/authorities/local/root.crt" https://localhost:8443/ -o /dev/null
curl --cacert "$HOME/.local/share/caddy/pki/authorities/local/root.crt" -H 'Origin: https://localhost:8443' -o /dev/null -w '%{http_code}\n' https://localhost:8443/api/session
```

## Checks and production build

```sh
npm run typecheck
npm run lint
npm run build -- --outDir /tmp/jext-frontend-build
export PYTHONPYCACHEPREFIX=/tmp/jext-pycache
"$JEXT_VENV/bin/python" -m compileall -q backend
"$JEXT_VENV/bin/python" -m unittest discover -s tests -p 'test_storage_release.py'
```

For a deployment, serve the built frontend over HTTPS, route `/api/*` to the
single-worker API on the same origin, configure trusted origins and trusted
proxy addresses for that deployment, and use persistent secrets and storage.
Publish the built assets and application changes to the installation before
expecting it to run the new version. Confirm `git status --porcelain` is empty
and record the tested revision with `git rev-parse HEAD`. Deploy that revision's
backend and built assets together, then repeat the readiness and acceptance
checks against the installation.
