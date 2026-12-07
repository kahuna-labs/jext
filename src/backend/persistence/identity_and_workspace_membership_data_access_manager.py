from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import Literal, Optional

from sqlalchemy import text
from sqlalchemy.engine import RowMapping
from sqlalchemy.orm import Session

from backend.domain.identity import (
    AccountIdentityServerRecord,
    AuthenticatedSessionServerRecord,
    RecoveryChallengeServerRecord,
    WorkspaceMembershipServerRecord,
    WorkspaceWorkingTimeBasisServerRecord,
)

__all__ = ["IdentityAndWorkspaceMembershipDataAccessManager"]

_ACCOUNT_COLUMNS = """
    a.id AS a_id, a.username AS a_username, a.email AS a_email,
    a.password_hash AS a_password_hash, a.active AS a_active,
    a.revision AS a_revision
"""
_ACCOUNT_RETURNING = """
    id AS a_id, username AS a_username, email AS a_email,
    password_hash AS a_password_hash, active AS a_active,
    revision AS a_revision
"""
_SESSION_COLUMNS = """
    s.id AS s_id, s.account_id AS s_account_id,
    s.originating_attempt_id AS s_originating_attempt_id,
    s.token_digest AS s_token_digest, s.expires_at_utc AS s_expires_at_utc,
    s.revoked AS s_revoked
"""
_MEMBERSHIP_COLUMNS = """
    m.workspace_id AS m_workspace_id, m.account_id AS m_account_id,
    m.active AS m_active, m.weekly_available_hours AS m_weekly_available_hours
"""
_CHALLENGE_COLUMNS = """
    c.id AS c_id, c.account_id AS c_account_id,
    c.expires_at_utc AS c_expires_at_utc, c.consumed AS c_consumed
"""

_AUTHENTICATION_WINDOW = timedelta(minutes=15)
_AUTHENTICATION_ATTEMPT_LIMIT = 5


def _authentication_bucket(email: str) -> str:
    # Lookup remains exact; variants of the same address share a throttle.
    return sha256(email.strip().casefold().encode("utf-8")).hexdigest()


def _as_utc(value: datetime) -> datetime:
    # Naive values in these UTC-designated fields denote UTC, not local time.
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _stored_utc(value: datetime) -> str:
    return _as_utc(value).isoformat(timespec="microseconds")


def _read_utc(value: str) -> datetime:
    return _as_utc(datetime.fromisoformat(value))


def _account(row: RowMapping) -> AccountIdentityServerRecord:
    return AccountIdentityServerRecord(
        id=row["a_id"],
        username=row["a_username"],
        email=row["a_email"],
        password_hash=row["a_password_hash"],
        active=bool(row["a_active"]),
        revision=row["a_revision"],
    )


def _session(row: RowMapping) -> AuthenticatedSessionServerRecord:
    return AuthenticatedSessionServerRecord(
        id=row["s_id"],
        account_id=row["s_account_id"],
        originating_attempt_id=row["s_originating_attempt_id"],
        token_digest=row["s_token_digest"],
        expires_at_utc=_read_utc(row["s_expires_at_utc"]),
        revoked=bool(row["s_revoked"]),
    )


def _membership(row: RowMapping) -> WorkspaceMembershipServerRecord:
    return WorkspaceMembershipServerRecord(
        workspace_id=row["m_workspace_id"],
        account_id=row["m_account_id"],
        active=bool(row["m_active"]),
        weekly_available_hours=row["m_weekly_available_hours"],
    )


def _challenge(row: RowMapping) -> RecoveryChallengeServerRecord:
    return RecoveryChallengeServerRecord(
        id=row["c_id"],
        account_id=row["c_account_id"],
        expires_at_utc=_read_utc(row["c_expires_at_utc"]),
        consumed=bool(row["c_consumed"]),
    )


def _working_week(row: RowMapping) -> WorkspaceWorkingTimeBasisServerRecord:
    days = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
    weights = None if row.get("monday") is None else tuple(row[day] for day in days)
    return WorkspaceWorkingTimeBasisServerRecord(
        workspace_id=row["w_id"],
        standard_week_hours=row["w_standard_week_hours"],
        revision=row["w_revision"],
        daily_hour_weights=weights,
    )


class IdentityAndWorkspaceMembershipDataAccessManager:
    """Identity persistence operations using caller-supplied sessions."""

    # 
    def readSessionContext(
        self,
        session: Session,
        *,
        token_digest: str,
        workspace_id: Optional[str],
    ) -> tuple[
        Optional[AuthenticatedSessionServerRecord],
        Optional[AccountIdentityServerRecord],
        Optional[WorkspaceMembershipServerRecord],
    ]:
        row = session.execute(
            text(
                f"SELECT {_SESSION_COLUMNS} "
                "FROM account_sessions AS s WHERE s.token_digest = :token_digest"
            ),
            {"token_digest": token_digest},
        ).mappings().one_or_none()
        if row is None:
            return None, None, None

        session_record = _session(row)
        account = self.readAccount(session, account_id=session_record.account_id)
        if workspace_id is None:
            return session_record, account, None

        membership_row = session.execute(
            text(
                f"SELECT {_MEMBERSHIP_COLUMNS} FROM workspace_memberships AS m "
                "WHERE m.workspace_id = :workspace_id AND m.account_id = :account_id"
            ),
            {"workspace_id": workspace_id, "account_id": session_record.account_id},
        ).mappings().one_or_none()
        membership = None if membership_row is None else _membership(membership_row)
        return session_record, account, membership

    def readAuthenticationFacts(
        self, session: Session, *, email: str, now_utc: Optional[datetime] = None
    ) -> tuple[Optional[AccountIdentityServerRecord], dict[str, object]]:
        now = _as_utc(now_utc if now_utc is not None else datetime.now(timezone.utc))
        account = self.readRecoveryAccount(session, email=email)
        secret = None
        if account is not None:
            secret = session.execute(
                text(
                    "SELECT totp_secret FROM account_mfa_credentials "
                    "WHERE account_id = :account_id"
                ),
                {"account_id": account.id},
            ).scalar_one_or_none()
            if secret is not None and not isinstance(secret, bytes):
                raise ValueError("Invalid stored TOTP credential")

        bucket = session.execute(
            text(
                """
                SELECT attempt_count,
                       CASE WHEN julianday(window_start_utc) IS NULL THEN NULL
                            WHEN julianday(window_start_utc) <= julianday(:cutoff) THEN 1
                            ELSE 0 END AS expired
                FROM authentication_rate_limits WHERE bucket_key = :bucket_key
                """
            ),
            {
                "bucket_key": _authentication_bucket(email),
                "cutoff": _stored_utc(now - _AUTHENTICATION_WINDOW),
            },
        ).mappings().one_or_none()
        if bucket is not None and bucket["expired"] is None:
            raise ValueError("Invalid authentication rate-limit window")
        eligible = (
            bucket is None
            or bool(bucket["expired"])
            or bucket["attempt_count"] < _AUTHENTICATION_ATTEMPT_LIMIT
        )
        return account, {
            "rate_limit_eligible": eligible,
            "totp_required": secret is not None,
            "totp_secret": secret,
        }

    def recordAuthenticationAttempt(
        self, session: Session, *, email: str, now_utc: datetime, authenticated: bool
    ) -> None:
        bucket_key = _authentication_bucket(email)
        if authenticated:
            session.execute(
                text("DELETE FROM authentication_rate_limits WHERE bucket_key = :bucket_key"),
                {"bucket_key": bucket_key},
            )
            return

        now = _as_utc(now_utc)
        session.execute(
            text(
                """
                INSERT INTO authentication_rate_limits
                    (bucket_key, window_start_utc, attempt_count)
                VALUES (:bucket_key, :now_utc, 1)
                ON CONFLICT(bucket_key) DO UPDATE SET
                    window_start_utc = CASE
                        WHEN julianday(authentication_rate_limits.window_start_utc)
                             <= julianday(:cutoff)
                        THEN :now_utc ELSE authentication_rate_limits.window_start_utc END,
                    attempt_count = CASE
                        WHEN julianday(authentication_rate_limits.window_start_utc)
                             <= julianday(:cutoff)
                        THEN 1 ELSE authentication_rate_limits.attempt_count + 1 END
                """
            ),
            {
                "bucket_key": bucket_key,
                "now_utc": _stored_utc(now),
                "cutoff": _stored_utc(now - _AUTHENTICATION_WINDOW),
            },
        )

    def beginAuthenticationAttempt(self, session: Session, *, email: str) -> None:
        # Acquire SQLite's writer reservation before reading eligibility. Even
        # when the bucket is absent, the UPDATE starts a write transaction.
        session.execute(
            text(
                "UPDATE authentication_rate_limits SET attempt_count = attempt_count "
                "WHERE bucket_key = :bucket_key"
            ),
            {"bucket_key": _authentication_bucket(email)},
        )

    # 
    def createSession(
        self, session: Session, *, record: AuthenticatedSessionServerRecord
    ) -> AuthenticatedSessionServerRecord:
        session.execute(
            text(
                """
                INSERT INTO account_sessions
                    (id, account_id, originating_attempt_id, token_digest,
                     expires_at_utc, revoked)
                VALUES
                    (:id, :account_id, :originating_attempt_id, :token_digest,
                     :expires_at_utc, :revoked)
                """
            ),
            {
                "id": record.id,
                "account_id": record.account_id,
                "originating_attempt_id": record.originating_attempt_id,
                "token_digest": record.token_digest,
                "expires_at_utc": _stored_utc(record.expires_at_utc),
                "revoked": record.revoked,
            },
        )
        return record

    # 
    def readAccount(
        self, session: Session, *, account_id: str
    ) -> Optional[AccountIdentityServerRecord]:
        row = session.execute(
            text(f"SELECT {_ACCOUNT_COLUMNS} FROM accounts AS a WHERE a.id = :account_id"),
            {"account_id": account_id},
        ).mappings().one_or_none()
        return None if row is None else _account(row)

    def readRecoveryAccount(
        self, session: Session, *, email: str
    ) -> Optional[AccountIdentityServerRecord]:
        row = session.execute(
            text(f"SELECT {_ACCOUNT_COLUMNS} FROM accounts AS a WHERE a.email = :email"),
            {"email": email},
        ).mappings().one_or_none()
        return None if row is None else _account(row)

    # 
    def updateUsername(
        self,
        session: Session,
        *,
        account_id: str,
        username: str,
        expected_revision: int,
    ) -> AccountIdentityServerRecord:
        row = session.execute(
            text(
                "UPDATE accounts SET username = :username, revision = revision + 1 "
                "WHERE id = :account_id AND revision = :expected_revision "
                f"RETURNING {_ACCOUNT_RETURNING}"
            ),
            {
                "account_id": account_id,
                "username": username,
                "expected_revision": expected_revision,
            },
        ).mappings().one_or_none()
        if row is None:
            raise LookupError("Account not found or revision conflict")
        return _account(row)

    # 
    def updatePasswordVerifier(
        self, session: Session, *, account_id: str, password_hash: str
    ) -> str:
        updated_id = session.execute(
            text(
                "UPDATE accounts SET password_hash = :password_hash "
                "WHERE id = :account_id RETURNING id"
            ),
            {"account_id": account_id, "password_hash": password_hash},
        ).scalar_one_or_none()
        if updated_id is None:
            raise LookupError("Account not found")
        return updated_id

    # 
    def readSessions(
        self, session: Session, *, account_id: str, workspace_id: Optional[str]
    ) -> list[AuthenticatedSessionServerRecord]:
        rows = session.execute(
            text(
                f"""
                SELECT {_SESSION_COLUMNS}
                FROM account_sessions AS s
                WHERE s.account_id = :account_id
                  AND (
                    :workspace_id IS NULL OR EXISTS (
                        SELECT 1 FROM workspace_memberships AS m
                        WHERE m.workspace_id = :workspace_id
                          AND m.account_id = s.account_id
                    )
                  )
                ORDER BY s.id
                """
            ),
            {"account_id": account_id, "workspace_id": workspace_id},
        ).mappings().all()
        return [_session(row) for row in rows]

    def readSessionById(
        self, session: Session, *, workspace_id: str, session_id: str,
    ) -> AuthenticatedSessionServerRecord | None:
        """Resolve a session identity within the selected workspace."""
        row = session.execute(text(f"""
            SELECT {_SESSION_COLUMNS} FROM account_sessions AS s
            WHERE s.id=:session_id AND EXISTS (
                SELECT 1 FROM workspace_memberships AS m
                WHERE m.workspace_id=:workspace_id AND m.account_id=s.account_id
            )
        """), {"workspace_id": workspace_id, "session_id": session_id}).mappings().one_or_none()
        return None if row is None else _session(row)

    # 
    def revokeSession(
        self, session: Session, *, account_id: str, session_id: str
    ) -> bool:
        revoked = session.execute(
            text(
                "UPDATE account_sessions SET revoked = 1 "
                "WHERE id = :session_id AND account_id = :account_id "
                "RETURNING revoked"
            ),
            {"account_id": account_id, "session_id": session_id},
        ).scalar_one_or_none()
        if revoked is None:
            raise LookupError("Session not found for account")
        return bool(revoked)

    # 
    def facts(
        self, session: Session, *, workspace_id: str, account_id: Optional[str]
    ) -> tuple[list[AccountIdentityServerRecord], list[WorkspaceMembershipServerRecord]]:
        rows = session.execute(
            text(
                f"""
                SELECT {_ACCOUNT_COLUMNS}, {_MEMBERSHIP_COLUMNS}
                FROM workspace_memberships AS m
                JOIN accounts AS a ON a.id = m.account_id
                WHERE m.workspace_id = :workspace_id
                  AND (:account_id IS NULL OR m.account_id = :account_id)
                ORDER BY a.id
                """
            ),
            {"workspace_id": workspace_id, "account_id": account_id},
        ).mappings().all()
        return ([_account(row) for row in rows], [_membership(row) for row in rows])

    def readWorkspaceDiscoveryCandidates(
        self, session: Session, *, account_id: str
    ) -> tuple[tuple[str, str, int, WorkspaceMembershipServerRecord], ...]:
        # Candidates are internal facts. The discovery controller must still
        # check membership, disclosure and authorization before projecting them.
        rows = session.execute(
            text(
                f"""
                SELECT w.id AS w_id, w.name AS w_name, w.revision AS w_revision,
                       {_MEMBERSHIP_COLUMNS}
                FROM workspace_memberships AS m
                JOIN workspaces AS w ON w.id = m.workspace_id
                WHERE m.account_id = :account_id
                ORDER BY w.id
                """
            ),
            {"account_id": account_id},
        ).mappings().all()
        return tuple(
            (row["w_id"], row["w_name"], row["w_revision"], _membership(row))
            for row in rows
        )

    def readWorkspaceMemberships(
        self, session: Session, *, workspace_id: str
    ) -> list[WorkspaceMembershipServerRecord]:
        # Inactive memberships also participate in security invariants.
        rows = session.execute(
            text(
                f"SELECT {_MEMBERSHIP_COLUMNS} FROM workspace_memberships AS m "
                "WHERE m.workspace_id = :workspace_id ORDER BY m.account_id"
            ),
            {"workspace_id": workspace_id},
        ).mappings().all()
        return [_membership(row) for row in rows]

    def readAccountWorkspaceIds(
        self, session: Session, *, account_id: str
    ) -> tuple[str, ...]:
        """Return every workspace affected by a change to this global account."""
        rows = session.execute(
            text(
                "SELECT workspace_id FROM workspace_memberships "
                "WHERE account_id = :account_id ORDER BY workspace_id"
            ),
            {"account_id": account_id},
        ).scalars()
        return tuple(rows)

    # 
    def readAccountChoices(
        self,
        session: Session,
        *,
        workspace_id: str,
        resource_kind: Literal["product", "task"],
        resource_id: str,
        project_id: Optional[str],
        sprint_id: Optional[str],
    ) -> list[tuple[AccountIdentityServerRecord, WorkspaceMembershipServerRecord]]:
        # The caller retains target context and applies eligibility and disclosure.
        # These are internal records, not response projections.
        accounts, memberships = self.facts(
            session, workspace_id=workspace_id, account_id=None
        )
        return list(zip(accounts, memberships, strict=True))

    # 
    def readWorkingWeek(
        self, session: Session, *, workspace_id: str
    ) -> Optional[WorkspaceWorkingTimeBasisServerRecord]:
        row = session.execute(
            text(
                """
                SELECT w.id AS w_id, w.standard_week_hours AS w_standard_week_hours,
                       w.revision AS w_revision, d.monday, d.tuesday, d.wednesday,
                       d.thursday, d.friday, d.saturday, d.sunday
                FROM workspaces AS w
                LEFT JOIN workspace_working_day_weights AS d ON d.workspace_id = w.id
                WHERE w.id = :workspace_id
                """
            ),
            {"workspace_id": workspace_id},
        ).mappings().one_or_none()
        return None if row is None else _working_week(row)

    # 
    def saveWorkingWeek(
        self,
        session: Session,
        *,
        workspace_id: str,
        standard_week_hours: float,
        expected_revision: int,
    ) -> WorkspaceWorkingTimeBasisServerRecord:
        # The declared storage and working-week flow use the workspace revision.
        row = session.execute(
            text(
                """
                UPDATE workspaces
                SET standard_week_hours = :standard_week_hours,
                    revision = revision + 1
                WHERE id = :workspace_id AND revision = :expected_revision
                RETURNING id AS w_id,
                          standard_week_hours AS w_standard_week_hours,
                          revision AS w_revision
                """
            ),
            {
                "workspace_id": workspace_id,
                "standard_week_hours": standard_week_hours,
                "expected_revision": expected_revision,
            },
        ).mappings().one_or_none()
        if row is None:
            raise LookupError("Workspace not found or revision conflict")
        # Read the full basis so changing weekly hours preserves its distribution.
        basis = self.readWorkingWeek(session, workspace_id=workspace_id)
        if basis is None:
            raise LookupError("Workspace not found")
        return basis

    # 
    def deactivateAccount(
        self, session: Session, *, account_id: str, expected_revision: int
    ) -> AccountIdentityServerRecord:
        row = session.execute(
            text(
                "UPDATE accounts SET active = 0, revision = revision + 1 "
                "WHERE id = :account_id AND revision = :expected_revision "
                f"RETURNING {_ACCOUNT_RETURNING}"
            ),
            {"account_id": account_id, "expected_revision": expected_revision},
        ).mappings().one_or_none()
        if row is None:
            raise LookupError("Account not found or revision conflict")
        return _account(row)

    # 
    def readOwnProfile(
        self, session: Session, *, account_id: str
    ) -> Optional[AccountIdentityServerRecord]:
        return self.readAccount(session, account_id=account_id)

    def updateOwnAccount(
        self,
        session: Session,
        *,
        account_id: str,
        username: Optional[str],
        password_hash: Optional[str],
        expected_revision: Optional[int],
    ) -> AccountIdentityServerRecord:
        if username is not None and password_hash is None and expected_revision is not None:
            return self.updateUsername(
                session,
                account_id=account_id,
                username=username,
                expected_revision=expected_revision,
            )
        if username is None and password_hash is not None and expected_revision is None:
            updated_id = self.updatePasswordVerifier(
                session, account_id=account_id, password_hash=password_hash
            )
            account = self.readAccount(session, account_id=updated_id)
            if account is None:
                raise RuntimeError("Updated account could not be read")
            return account
        raise ValueError("Exactly one valid account operation is required")

    # 
    def createChallenge(
        self, session: Session, *, record: RecoveryChallengeServerRecord
    ) -> RecoveryChallengeServerRecord:
        if record.consumed:
            raise ValueError("A new recovery challenge must be unconsumed")
        session.execute(
            text(
                """
                INSERT INTO authentication_challenges
                    (id, account_id, expires_at_utc, consumed)
                VALUES (:id, :account_id, :expires_at_utc, :consumed)
                """
            ),
            {
                "id": record.id,
                "account_id": record.account_id,
                "expires_at_utc": _stored_utc(record.expires_at_utc),
                "consumed": record.consumed,
            },
        )
        return record

    # 
    def readChallenge(
        self, session: Session, *, challenge_id: str
    ) -> Optional[tuple[RecoveryChallengeServerRecord, AccountIdentityServerRecord]]:
        row = session.execute(
            text(
                f"""
                SELECT {_CHALLENGE_COLUMNS}, {_ACCOUNT_COLUMNS}
                FROM authentication_challenges AS c
                JOIN accounts AS a ON a.id = c.account_id
                WHERE c.id = :challenge_id
                """
            ),
            {"challenge_id": challenge_id},
        ).mappings().one_or_none()
        if row is None:
            return None
        return _challenge(row), _account(row)

    def consumeChallengeAndUpdatePassword(
        self,
        session: Session,
        *,
        challenge_id: str,
        account_id: str,
        now_utc: datetime,
        password_hash: str,
    ) -> Optional[tuple[str, str]]:
        expiry = session.execute(
            text(
                """
                SELECT expires_at_utc FROM authentication_challenges
                WHERE id = :challenge_id AND account_id = :account_id
                  AND consumed = 0
                """
            ),
            {"challenge_id": challenge_id, "account_id": account_id},
        ).scalar_one_or_none()
        if expiry is None:
            return None
        if _read_utc(expiry) <= _as_utc(now_utc):
            return None

        # Match the observed expiry in the conditional write, preserving exact
        # datetime precision without relying on SQLite's rounded date functions.
        with session.begin_nested():
            consumed_id = session.execute(
                text(
                    """
                    UPDATE authentication_challenges SET consumed = 1
                    WHERE id = :challenge_id AND account_id = :account_id
                      AND consumed = 0 AND expires_at_utc = :expiry
                    RETURNING id
                    """
                ),
                {
                    "challenge_id": challenge_id,
                    "account_id": account_id,
                    "expiry": expiry,
                },
            ).scalar_one_or_none()
            if consumed_id is None:
                return None
            updated_id = self.updatePasswordVerifier(
                session, account_id=account_id, password_hash=password_hash
            )
            return consumed_id, updated_id


# 
