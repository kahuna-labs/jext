"""Check real API bootstrap, route admission and shutdown with an open stream."""

import ast
import base64
from collections import Counter
from contextlib import closing
from http.client import IncompleteRead
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import urllib.request

from argon2 import PasswordHasher
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from sqlalchemy import event

import backend.app as application
from backend.backend_api_router_registry import BackendApiRouterRegistry
from backend.persistence.initialize_storage import initialize_storage
from backend.persistence.sql_alchemy_persistence_boundary import SqlAlchemyPersistenceBoundary

ROOT = Path(__file__).resolve().parents[1]


def settings(path, origin="https://testserver"):
    return {
        "JEXT_DATABASE_PATH": str(path), "JEXT_TRUSTED_ORIGINS": origin,
        "JEXT_SESSION_COOKIE_NAME": "jext_session",
        "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"s" * 32).decode().rstrip("="),
        "JEXT_SESSION_LIFETIME_SECONDS": "3600", "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
        "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices",
    }


class RuntimeBootstrapTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="jext-bootstrap-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.database = self.root / "db.sqlite3"
        initialize_storage(self.database)

    def test_settings_reject_missing_invalid_and_colliding_routes(self):
        missing = self.root / "must-not-be-created.sqlite3"
        valid = settings(missing)
        variants = []
        for key in valid:
            invalid = valid.copy()
            del invalid[key]
            variants.append((f"missing {key}", invalid))
        for key, value in (
            ("JEXT_DATABASE_PATH", "relative.sqlite3"), ("JEXT_TRUSTED_ORIGINS", "http://testserver"),
            ("JEXT_TRUSTED_ORIGINS", "https://testserver/path"), ("JEXT_SESSION_COOKIE_NAME", "bad name"),
            ("JEXT_SESSION_CSRF_SECRET", "short"), ("JEXT_SESSION_CSRF_SECRET", "!!!!"),
            ("JEXT_SESSION_LIFETIME_SECONDS", "0"), ("JEXT_RECOVERY_LIFETIME_SECONDS", "invalid"),
            ("JEXT_ALLOCATION_CHOICES_PATH", "/api/not-a-workspace"),
        ):
            invalid = valid.copy()
            invalid[key] = value
            variants.append((f"invalid {key}: {value}", invalid))
        for label, invalid in variants:
            with self.subTest(label=label), patch.dict(os.environ, invalid, clear=True):
                with self.assertRaises((RuntimeError, ValueError)):
                    application.create_app()
                self.assertFalse(missing.exists())
        collision = settings(self.database)
        collision["JEXT_ALLOCATION_CHOICES_PATH"] = "/api/workspaces/{workspace_id}/search"
        with patch.dict(os.environ, collision), self.assertRaisesRegex(RuntimeError, "Duplicate route"):
            application.create_app()

    def test_registration_routes_and_engine_disposal(self):
        calls, captured, disposed = [], {}, []
        original_configure = application.configure_backend
        original_engine = application.create_engine
        original_verify = SqlAlchemyPersistenceBoundary.verify_storage
        original_persistence = SqlAlchemyPersistenceBoundary.register_persistence_participants
        original_routes = BackendApiRouterRegistry.register_runtime_routes

        def make_engine(*args, **kwargs):
            engine = original_engine(*args, **kwargs)
            event.listen(engine, "engine_disposed", lambda instance: disposed.append(instance))
            return engine

        def configure(**kwargs):
            captured.update(kwargs)
            return original_configure(**kwargs)

        def trace(name, method):
            def wrapped(instance, *args, **kwargs):
                calls.append(name)
                return method(instance, *args, **kwargs)
            return wrapped

        with patch.dict(os.environ, settings(self.database)), \
             patch.object(application, "create_engine", side_effect=make_engine), \
             patch.object(application, "configure_backend", side_effect=configure), \
             patch.object(SqlAlchemyPersistenceBoundary, "verify_storage", trace("verify", original_verify)), \
             patch.object(SqlAlchemyPersistenceBoundary, "register_persistence_participants", trace("persistence", original_persistence)), \
             patch.object(BackendApiRouterRegistry, "register_runtime_routes", trace("routes", original_routes)):
            app = application.create_app()
            self.assertEqual(calls, ["verify", "persistence", "routes"])
            self.assertEqual(disposed, [])
            with TestClient(app, base_url="https://testserver") as client:
                self.assertEqual(client.get("/api/session", headers={"Origin": "https://testserver"}).status_code, 401)
            self.assertEqual(len(disposed), 1)

        routes = [route for route in app.routes if isinstance(route, APIRoute) and route.path.startswith("/api/")]
        pairs = [(method, route.path) for route in routes for method in route.methods]
        self.assertFalse([pair for pair, count in Counter(pairs).items() if count > 1])
        documented = "\n".join((ROOT / "documentation/documentation.md").read_text().splitlines()[3170:4700])
        required = set(re.findall(r'method:\s*"(GET|POST|PUT|PATCH|DELETE)";\s*path:\s*"([^"\n]+)"', documented))
        for source in (ROOT / "backend/api/transport").glob("*.py"):
            tree = ast.parse(source.read_text())
            for node in tree.body:
                if not isinstance(node, ast.ClassDef):
                    continue
                fields = {}
                for item in node.body:
                    if (isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)
                        and isinstance(item.annotation, ast.Subscript)
                        and isinstance(item.annotation.value, ast.Name) and item.annotation.value.id == "Literal"):
                        value = item.annotation.slice
                        values = value.elts if isinstance(value, ast.Tuple) else [value]
                        fields[item.target.id] = [x.value for x in values if isinstance(x, ast.Constant) and isinstance(x.value, str)]
                for method in fields.get("method", []):
                    for path in fields.get("path", []):
                        if method in {"GET", "POST", "PUT", "PATCH", "DELETE"} and path.startswith("/api/"):
                            required.add((method, path))
        self.assertGreaterEqual(len(required), 57)
        self.assertEqual(required - set(pairs), set())
        public = {("POST", "/api/session/sign-in"), ("POST", "/api/account/recovery-requests"),
                  ("POST", "/api/account/recovery-redemptions")}
        for route in routes:
            dependencies = {getattr(item.call, "__name__", "") for item in route.dependant.dependencies}
            for method in route.methods:
                if (method, route.path) not in public:
                    self.assertIn("protectedRequest", dependencies, (method, route.path))
                if route.path in ("/api/session", "/api/session/sign-in"):
                    self.assertIn("check", dependencies, (method, route.path))

        participants = captured["route_participants"]
        for name in participants:
            for variant in ("missing", "none", "wrong"):
                with self.subTest(participant=name, variant=variant):
                    inputs = dict(participants)
                    if variant == "missing":
                        del inputs[name]
                    else:
                        inputs[name] = None if variant == "none" else object()
                    host = FastAPI()
                    registry = BackendApiRouterRegistry(host)
                    initial_count = len(host.routes)
                    with self.assertRaises(RuntimeError):
                        registry.register_runtime_routes(**inputs)
                    self.assertEqual(len(host.routes), initial_count)
        class Duplicate(application.AccountSessionController, application.WorkspaceContextController):
            pass
        duplicate = object.__new__(Duplicate)
        host = FastAPI()
        with self.assertRaisesRegex(RuntimeError, "Duplicate"):
            BackendApiRouterRegistry(host).register_runtime_routes(
                **{**participants, "account_session": duplicate, "workspace_context": duplicate})
        with self.assertRaisesRegex(RuntimeError, "frozen"):
            captured["router_registry"].register_runtime_routes(**participants)

        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE schema_migrations SET checksum='invalid' WHERE version='baseline-schema-v1'")
        disposed.clear()
        with patch.dict(os.environ, settings(self.database)), patch.object(application, "create_engine", side_effect=make_engine):
            with self.assertRaises(RuntimeError):
                application.create_app()
        self.assertEqual(len(disposed), 1)

    def test_sigterm_closes_authorized_stream_and_runs_lifespan_shutdown(self):
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("INSERT INTO workspaces VALUES ('w', 'Workspace', 40, 0)")
            db.execute("INSERT INTO accounts VALUES ('a', 'Actor', 'a@example.test', ?, 1, 0)",
                       (PasswordHasher().hash("valid password example"),))
            db.execute("INSERT INTO workspace_memberships VALUES ('w', 'a', 1, 40)")
            db.execute("INSERT INTO roles VALUES ('role', 'w', 'Role', 'delivery_manager', 'workspace', 'w', ?, 0)",
                       (json.dumps(["live_subscribe"]),))
            db.execute("INSERT INTO role_bindings VALUES ('w', 'role', 'account', 'a', 'workspace', 'w')")
        key, cert = self.root / "key.pem", self.root / "cert.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)],
                       check=True, timeout=15, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        origin = f"https://127.0.0.1:{port}"
        env = dict(os.environ, **settings(self.database, origin))
        with tempfile.TemporaryFile(mode="w+") as log:
            process = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "backend.app:create_app", "--factory", "--host", "127.0.0.1",
                 "--port", str(port), "--workers", "1", "--ssl-keyfile", str(key), "--ssl-certfile", str(cert),
                 "--timeout-graceful-shutdown", "5"], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
            )
            try:
                deadline = time.monotonic() + 25
                while time.monotonic() < deadline and process.poll() is None:
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=.2):
                            break
                    except OSError:
                        time.sleep(.2)
                else:
                    self.fail("API did not start")
                context = ssl._create_unverified_context()
                data = json.dumps({"email": "a@example.test", "password": "valid password example", "attemptId": "test"}).encode()
                login = urllib.request.Request(origin + "/api/session/sign-in", data=data,
                                               headers={"Origin": origin, "Content-Type": "application/json"})
                with urllib.request.urlopen(login, context=context, timeout=10) as response:
                    cookie = SimpleCookie()
                    cookie.load(response.headers["Set-Cookie"])
                    cookie_header = "jext_session=" + cookie["jext_session"].value
                request = urllib.request.Request(origin + "/api/workspaces/w/live/invalidations",
                                                 headers={"Cookie": cookie_header})
                with urllib.request.urlopen(request, context=context, timeout=10) as stream:
                    self.assertEqual(stream.status, 200)
                    self.assertEqual(stream.readline(), b": connected\n")
                    process.terminate()
                    process.wait(timeout=12)
                    try:
                        remaining = stream.read()
                        self.assertIn(remaining, (b"", b"\n"))
                    except (IncompleteRead, OSError):
                        pass
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
                log.seek(0)
                output = log.read()
            self.assertIn("Application shutdown complete", output)


if __name__ == "__main__":
    unittest.main()
