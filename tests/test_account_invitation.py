"""Account invitation through the application, SQLite, and a local SMTP relay."""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import socketserver
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config.runtime_contracts import SQLITE_MIGRATION_CHECKSUMS
from backend.domain.identity import RecoveryChallengeServerRecord
from backend.services.authentication_identity_producer import sign_recovery_reference


ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "https://jext.test"
SECRET = "invitation-signing-secret-at-least-32-bytes"
PASSWORD = "initial-password"


class RelayHandler(socketserver.StreamRequestHandler):
    def handle(self):
        server = self.server
        assert isinstance(server, Relay)
        self.wfile.write(b"220 local-test-relay ESMTP\r\n")
        while line := self.rfile.readline(10000):
            command = line.decode("ascii", "replace").strip().upper()
            if command.startswith(("EHLO", "HELO", "MAIL FROM", "RCPT TO")):
                self.wfile.write(b"250 OK\r\n")
            elif command == "DATA":
                self.wfile.write(b"354 End with dot\r\n")
                data = bytearray()
                while item := self.rfile.readline(100000):
                    if item == b".\r\n":
                        break
                    data.extend(item[1:] if item.startswith(b"..") else item)
                with sqlite3.connect(server.database) as db:
                    committed = db.execute("SELECT COUNT(*) FROM authentication_challenges").fetchone()[0]
                server.messages.append((bytes(data), committed))
                self.wfile.write(b"250 Accepted\r\n")
            elif command == "QUIT":
                self.wfile.write(b"221 Bye\r\n")
                break
            else:
                self.wfile.write(b"250 OK\r\n")


class Relay(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    database: Path
    messages: list[tuple[bytes, int]]


class AccountInvitationIntegration(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="jext-uc10-db-")
        self.addCleanup(self.directory.cleanup)
        self.database = Path(self.directory.name) / "workspace.sqlite3"
        with sqlite3.connect(self.database) as db:
            for name in ("sqlite_schema.sql", "sqlite_project_workflow_rules_schema.sql"):
                db.executescript((ROOT / "backend" / "persistence" / name).read_text())
            db.executemany("INSERT INTO schema_migrations VALUES (?, ?)", SQLITE_MIGRATION_CHECKSUMS.items())
            db.executemany("INSERT INTO workspaces VALUES (?, ?, 40, 0)", [("w1", "First"), ("w2", "Second")])
            verifier = PasswordHasher().hash(PASSWORD)
            db.executemany("INSERT INTO accounts VALUES (?, ?, ?, ?, ?, 0)", [
                ("admin", "Admin", "admin@example.test", verifier, 1),
                ("target", "Target", "target@example.test", verifier, 1),
                ("inactive", "Inactive", "inactive@example.test", verifier, 0),
                ("outsider", "Outsider", "outsider@example.test", verifier, 1),
            ])
            db.executemany("INSERT INTO workspace_memberships VALUES (?, ?, 1, NULL)", [
                ("w1", "admin"), ("w1", "target"), ("w1", "inactive"), ("w2", "outsider"),
            ])
            capabilities = json.dumps(["workspace_discover", "administration_choices_read", "workspace_account_read", "account_invite"])
            db.execute("INSERT INTO roles VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       ("role", "w1", "Admin", "workspace_administrator", "workspace", "w1", capabilities, 0))
            db.execute("INSERT INTO role_bindings VALUES (?, ?, ?, ?, ?, ?)",
                       ("w1", "role", "account", "admin", "workspace", "w1"))

        # A distinct loopback address avoids sharing the relay's fixed port with other tests.
        for _ in range(20):
            host = f"127.{secrets.randbelow(254) + 1}.{secrets.randbelow(254) + 1}.{secrets.randbelow(254) + 1}"
            try:
                self.relay = Relay((host, 25), RelayHandler)
                break
            except OSError:
                continue
        else:
            self.fail("No local SMTP relay address available")
        self.relay.database = self.database
        self.relay.messages = []
        thread = threading.Thread(target=self.relay.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(self.relay.server_close)
        self.addCleanup(self.relay.shutdown)
        env = {
            "JEXT_DATABASE_PATH": str(self.database), "JEXT_TRUSTED_ORIGINS": ORIGIN,
            "JEXT_SESSION_COOKIE_NAME": "jext_session",
            "JEXT_SESSION_CSRF_SECRET": base64.urlsafe_b64encode(b"x" * 32).rstrip(b"=").decode(),
            "JEXT_SESSION_LIFETIME_SECONDS": "3600", "JEXT_RECOVERY_LIFETIME_SECONDS": "3600",
            "JEXT_ALLOCATION_CHOICES_PATH": "/api/workspaces/{workspace_id}/allocation-choices",
            "BACKEND_AUTH_LINK_SIGNING_SECRET": SECRET, "BACKEND_AUTH_LINK_ORIGIN": ORIGIN,
            "BACKEND_AUTH_LINK_PATH": "/", "BACKEND_SMTP_HOST": host, "BACKEND_SMTP_SENDER": "jext@example.test",
        }
        self.environment = patch.dict(os.environ, env)
        self.environment.start()
        self.addCleanup(self.environment.stop)
        app = create_app()
        self.admin = TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)
        self.recipient = TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)
        self.admin.__enter__()
        self.addCleanup(self.admin.__exit__, None, None, None)
        self.recipient.__enter__()
        self.addCleanup(self.recipient.__exit__, None, None, None)
        response = self.admin.post("/api/session/sign-in", headers={"Origin": ORIGIN},
            json={"email": "admin@example.test", "password": PASSWORD, "attemptId": "admin-attempt"})
        self.assertEqual(response.status_code, 200, response.text)
        self.csrf = response.headers["X-CSRF-Token"]

    def rows(self, query, parameters=()):
        with sqlite3.connect(self.database) as db:
            return db.execute(query, parameters).fetchall()

    def invite(self, email="target@example.test", csrf=None):
        return self.admin.post("/api/workspaces/w1/administration/invitations",
            headers={"X-CSRF-Token": self.csrf if csrf is None else csrf}, json={"email": email})

    def redeem(self, challenge):
        return self.recipient.post("/api/account/recovery-redemptions",
            json={"challenge": challenge, "password": "new-secure-password"})

    def test_issue_smtp_and_redeem_once(self):
        choices = self.admin.get("/api/workspaces/w1/administration/choices")
        self.assertEqual(choices.status_code, 200, choices.text)
        decision = choices.json()["invitationDecision"]
        self.assertEqual((decision["actorId"], decision["workspaceId"], decision["resourceId"],
                          decision["action"], decision["decision"]), ("admin", "w1", "w1", "account_invite", "allowed"))
        response = self.invite()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), {"outcome": "confirmed"})
        self.assertEqual(len(self.relay.messages), 1)
        raw, committed = self.relay.messages[0]
        self.assertEqual(committed, 1)
        message = BytesParser(policy=policy.default).parsebytes(raw)
        self.assertEqual(message["To"], "target@example.test")
        self.assertEqual(message["Subject"], "Workspace invitation")
        match = re.search(r"https://\S+", message.get_content())
        if match is None:
            self.fail("Invitation email contains no recovery link")
        link = match.group()
        challenge = parse_qs(urlsplit(link).fragment)["challenge"][0]
        records = self.rows("SELECT account_id, expires_at_utc, consumed FROM authentication_challenges")
        self.assertEqual((records[0][0], records[0][2]), ("target", 0))
        self.assertGreater(datetime.fromisoformat(records[0][1]), datetime.now(timezone.utc))
        self.assertEqual(self.redeem(challenge + "x").json()["outcome"], "rejected")
        self.assertEqual(self.rows("SELECT consumed FROM authentication_challenges"), [(0,)])
        self.assertEqual(self.redeem(challenge).json()["outcome"], "confirmed")
        self.assertEqual(self.redeem(challenge).json()["outcome"], "rejected")
        self.assertEqual(self.rows("SELECT consumed FROM authentication_challenges"), [(1,)])
        login = self.recipient.post("/api/session/sign-in", headers={"Origin": ORIGIN},
            json={"email": "target@example.test", "password": "new-secure-password", "attemptId": "recipient-attempt"})
        self.assertEqual(login.status_code, 200, login.text)

    def test_authority_csrf_and_eligibility(self):
        self.assertEqual(self.recipient.post("/api/workspaces/w1/administration/invitations",
                                            json={"email": "target@example.test"}).status_code, 401)
        self.assertEqual(self.invite(csrf="bad").status_code, 403)
        self.assertEqual(self.invite("bad-email").status_code, 422)
        for address in ("absent@example.test", "inactive@example.test", "outsider@example.test"):
            response = self.invite(address)
            self.assertEqual(response.json(), {"outcome": "confirmed"})
        self.assertEqual(self.rows("SELECT * FROM authentication_challenges"), [])
        self.assertEqual(self.relay.messages, [])
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET capability_ids=? WHERE id='role'",
                       (json.dumps(["administration_choices_read", "workspace_account_read"]),))
        decision = self.admin.get("/api/workspaces/w1/administration/choices").json()["invitationDecision"]
        self.assertEqual(decision["decision"], "denied")
        self.assertEqual(self.invite().status_code, 403)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE roles SET business_role='contributor', capability_ids=? WHERE id='role'",
                       (json.dumps(["account_invite"]),))
        self.assertEqual(self.invite().status_code, 403)
        self.assertEqual(self.rows("SELECT * FROM authentication_challenges"), [])

    def test_expiry_and_unavailable_relay(self):
        # Delivery configuration failure cannot turn issuance into a delivery claim.
        os.environ["BACKEND_SMTP_HOST"] = ""
        self.assertEqual(self.invite().json(), {"outcome": "confirmed"})
        row = self.rows("SELECT id, account_id FROM authentication_challenges")[0]
        self.assertEqual(self.relay.messages, [])
        expired = datetime.now(timezone.utc) - timedelta(seconds=1)
        with sqlite3.connect(self.database) as db:
            db.execute("UPDATE authentication_challenges SET expires_at_utc=? WHERE id=?", (expired.isoformat(), row[0]))
        challenge = sign_recovery_reference(SECRET, RecoveryChallengeServerRecord(row[0], row[1], expired, False), "account-invitation")
        self.assertEqual(self.redeem(challenge).json()["outcome"], "rejected")
        self.assertEqual(self.rows("SELECT consumed FROM authentication_challenges"), [(0,)])
        verifier = self.rows("SELECT password_hash FROM accounts WHERE id='target'")[0][0]
        self.assertTrue(PasswordHasher().verify(verifier, PASSWORD))

    def test_existing_password_recovery_still_works(self):
        response = self.recipient.post("/api/account/recovery-requests", json={"email": "target@example.test"})
        self.assertEqual(response.json(), {"outcome": "confirmed"})
        self.assertEqual(len(self.relay.messages), 1)
        message = BytesParser(policy=policy.default).parsebytes(self.relay.messages[0][0])
        self.assertEqual(message["Subject"], "Password recovery")
        match = re.search(r"https://\S+", message.get_content())
        if match is None:
            self.fail("Recovery email contains no recovery link")
        link = match.group()
        challenge = parse_qs(urlsplit(link).fragment)["challenge"][0]
        self.assertEqual(self.redeem(challenge).json()["outcome"], "confirmed")
        self.assertEqual(self.redeem(challenge).json()["outcome"], "rejected")


if __name__ == "__main__":
    unittest.main()
