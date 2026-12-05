from __future__ import annotations

import binascii
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from typing import Literal

import pyotp
from argon2 import PasswordHasher, Type, extract_parameters
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from itsdangerous import BadData, URLSafeSerializer
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.config.backend_runtime_config import BackendRuntimeConfig
from backend.domain.identity import RecoveryChallengeServerRecord
from backend.persistence.identity_and_workspace_membership_data_access_manager import (
    IdentityAndWorkspaceMembershipDataAccessManager,
)
from backend.persistence.sql_alchemy_persistence_boundary import (
    SqlAlchemyPersistenceBoundary,
)

__all__ = ["AuthenticationIdentityProducer"]


@dataclass(frozen=True, slots=True)
class SignInEvidence:
    email: str
    password: str = field(repr=False)
    totp: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class IdentityVerificationResult:
    status: Literal["confirmed", "denied", "unavailable"]
    account_id: str | None = None
    session_id: str | None = None
    originating_attempt_id: str | None = None
    workspace_id: str | None = None


@dataclass(frozen=True, slots=True)
class RecoveryEligibilityResult:
    status: Literal["eligible", "ineligible", "unavailable"]
    account_id: str | None = None


@dataclass(frozen=True, slots=True)
class RecoveryChallengeValidationResult:
    status: Literal["confirmed", "denied", "unavailable"]
    challenge_id: str | None = None
    account_id: str | None = None


@dataclass(frozen=True, slots=True)
class _RecoveryReference:
    challenge_id: str
    account_id: str
    expires_at_utc: datetime


def _recovery_serializer(secret: str | None) -> URLSafeSerializer:
    if not secret or len(secret.encode("utf-8")) < 32:
        raise RuntimeError("Recovery signing configuration unavailable")
    return URLSafeSerializer(
        secret, salt="jext-password-recovery-v1", signer_kwargs={"digest_method": sha256}
    )


def sign_recovery_reference(
    secret: str, challenge: RecoveryChallengeServerRecord,
    purpose: Literal["password-recovery", "account-invitation"] = "password-recovery",
) -> str:
    return _recovery_serializer(secret).dumps({
        "purpose": purpose,
        "challenge_id": challenge.id,
        "account_id": challenge.account_id,
        "expires_at_utc": challenge.expires_at_utc.isoformat(),
    })


class AuthenticationIdentityProducer:
    """Derive identity facts without granting resource authority."""

    def __init__(
        self,
        persistence: SqlAlchemyPersistenceBoundary,
        identity: IdentityAndWorkspaceMembershipDataAccessManager,
        backend_runtime_config: BackendRuntimeConfig | None = None,
    ) -> None:
        self._persistence = persistence
        self._identity = identity
        self._runtime_config = backend_runtime_config

    @staticmethod
    def _session_token_digest(session_token: str) -> str:
        # The controller creates a high-entropy token; persist only its digest.
        return sha256(session_token.encode("utf-8")).hexdigest()

    def _recovery_reference(
        self, challenge: str, now_utc: datetime
    ) -> _RecoveryReference | None:
        config = self._runtime_config
        secret = None if config is None else config.get_backend_auth_link_signing_secret()
        serializer = _recovery_serializer(secret)
        try:
            payload = serializer.loads(challenge)
        except BadData:
            return None
        if not isinstance(payload, dict) or payload.get("purpose") not in ("password-recovery", "account-invitation"):
            return None
        challenge_id = payload.get("challenge_id")
        account_id = payload.get("account_id")
        expires = payload.get("expires_at_utc")
        if not isinstance(challenge_id, str) or not challenge_id:
            return None
        if not isinstance(account_id, str) or not account_id or not isinstance(expires, str):
            return None
        try:
            expires_at_utc = datetime.fromisoformat(expires)
        except ValueError:
            return None
        if expires_at_utc.tzinfo is None:
            return None
        current_utc = (
            now_utc.replace(tzinfo=timezone.utc)
            if now_utc.tzinfo is None
            else now_utc.astimezone(timezone.utc)
        )
        expires_at_utc = expires_at_utc.astimezone(timezone.utc)
        if expires_at_utc <= current_utc:
            return None
        return _RecoveryReference(challenge_id, account_id, expires_at_utc)

    # 
    def resolveSession(
        self, session_token: str | None, workspace_id: str | None = None
    ) -> IdentityVerificationResult:
        if not session_token:
            return IdentityVerificationResult(status="denied")

        try:
            token_digest = self._session_token_digest(session_token)
        except UnicodeError:
            return IdentityVerificationResult(status="denied")
        try:
            session_record, account, membership = self._persistence.runReadOnly(
                lambda session: self._identity.readSessionContext(
                    session, token_digest=token_digest, workspace_id=workspace_id
                )
            )
        except (RuntimeError, ValueError, TypeError, SQLAlchemyError):
            return IdentityVerificationResult(status="unavailable")

        if session_record is None:
            return IdentityVerificationResult(status="denied")
        if (
            not isinstance(session_record.id, str)
            or not session_record.id
            or not isinstance(session_record.account_id, str)
            or not session_record.account_id
            or not isinstance(session_record.originating_attempt_id, str)
            or not session_record.originating_attempt_id
            or session_record.token_digest != token_digest
        ):
            return IdentityVerificationResult(status="unavailable")
        try:
            expired = session_record.expires_at_utc <= datetime.now(timezone.utc)
        except (TypeError, ValueError):
            return IdentityVerificationResult(status="unavailable")
        if session_record.revoked or expired:
            return IdentityVerificationResult(status="denied")
        if account is None or account.id != session_record.account_id:
            return IdentityVerificationResult(status="unavailable")
        if not account.active:
            return IdentityVerificationResult(status="denied")

        if workspace_id is not None:
            if membership is None:
                return IdentityVerificationResult(status="denied")
            if (
                membership.workspace_id != workspace_id
                or membership.account_id != account.id
            ):
                return IdentityVerificationResult(status="unavailable")
            if not membership.active:
                return IdentityVerificationResult(status="denied")

        return IdentityVerificationResult(
            status="confirmed",
            account_id=account.id,
            session_id=session_record.id,
            originating_attempt_id=session_record.originating_attempt_id,
            workspace_id=workspace_id,
        )

    def confirmSession(
        self, session_token: str | None, workspace_id: str | None = None
    ) -> IdentityVerificationResult:
        return self.resolveSession(session_token, workspace_id)

    # 
    def verifySession(
        self, session_token: str | None, workspace_id: str | None = None
    ) -> IdentityVerificationResult:
        return self.resolveSession(session_token, workspace_id)

    # 
    def verifySignIn(self, evidence: SignInEvidence) -> IdentityVerificationResult:
        return self.verifyCredentials(evidence)

    def verifyCredentials(self, evidence: SignInEvidence) -> IdentityVerificationResult:
        now = datetime.now(timezone.utc)

        def verify(session: Session) -> IdentityVerificationResult:
            self._identity.beginAuthenticationAttempt(session, email=evidence.email)
            account, facts = self._identity.readAuthenticationFacts(
                session, email=evidence.email, now_utc=now
            )
            eligible = facts.get("rate_limit_eligible")
            required = facts.get("totp_required")
            secret = facts.get("totp_secret")
            if not isinstance(eligible, bool) or not isinstance(required, bool):
                raise ValueError("Authentication facts are unavailable")
            if required != (secret is not None) or (
                secret is not None and not isinstance(secret, bytes)
            ):
                raise ValueError("Authentication facts are inconsistent")

            authenticated = False
            if eligible and account is not None and account.active:
                try:
                    if extract_parameters(account.password_hash).type != Type.ID:
                        raise ValueError("Stored password verifier is not Argon2id")
                    password_valid = PasswordHasher(type=Type.ID).verify(
                        account.password_hash, evidence.password
                    )
                except VerifyMismatchError:
                    password_valid = False
                except (InvalidHashError, VerificationError) as exc:
                    raise ValueError("Stored password verifier is unavailable") from exc

                if password_valid and required:
                    if not isinstance(secret, bytes):
                        raise ValueError("TOTP credential is unavailable")
                    try:
                        totp = pyotp.TOTP(secret.decode("ascii"))
                        # Validate the configured secret even when no code was supplied.
                        if not totp.byte_secret():
                            raise ValueError("Empty TOTP credential")
                        authenticated = evidence.totp is not None and totp.verify(
                            evidence.totp, for_time=now
                        )
                    except (UnicodeError, ValueError, TypeError, binascii.Error) as exc:
                        raise ValueError("Stored TOTP credential is unavailable") from exc
                else:
                    authenticated = password_valid

            self._identity.recordAuthenticationAttempt(
                session, email=evidence.email, now_utc=now, authenticated=authenticated
            )
            if authenticated and account is not None:
                return IdentityVerificationResult(status="confirmed", account_id=account.id)
            return IdentityVerificationResult(status="denied")

        try:
            # The initial write reservation serializes eligibility and accounting
            # with competing attempts in the same SQLite database.
            return self._persistence.runTransaction(verify)
        except (RuntimeError, ValueError, TypeError, SQLAlchemyError):
            return IdentityVerificationResult(status="unavailable")

    # 
    def checkRecoveryEligibility(self, email: str) -> RecoveryEligibilityResult:
        try:
            account = self._persistence.runReadOnly(
                lambda session: self._identity.readRecoveryAccount(session, email=email)
            )
        except (RuntimeError, ValueError, TypeError, SQLAlchemyError):
            return RecoveryEligibilityResult(status="unavailable")

        if account is None or not account.active:
            return RecoveryEligibilityResult(status="ineligible")
        return RecoveryEligibilityResult(status="eligible", account_id=account.id)

    # 
    def validateRecoveryChallenge(
        self, challenge: str, now_utc: datetime
    ) -> RecoveryChallengeValidationResult:
        if not challenge or not challenge.isascii():
            return RecoveryChallengeValidationResult(status="denied")

        try:
            reference = self._recovery_reference(challenge, now_utc)
        except (RuntimeError, ValueError, TypeError):
            return RecoveryChallengeValidationResult(status="unavailable")
        if reference is None:
            return RecoveryChallengeValidationResult(status="denied")
        challenge_id = reference.challenge_id

        try:
            result = self._persistence.runReadOnly(
                lambda session: self._identity.readChallenge(
                    session, challenge_id=challenge_id
                )
            )
        except (RuntimeError, ValueError, TypeError, SQLAlchemyError):
            return RecoveryChallengeValidationResult(status="unavailable")

        if result is None:
            return RecoveryChallengeValidationResult(status="denied")
        challenge_record, account = result
        if (
            challenge_record.id != challenge_id
            or challenge_record.account_id != account.id
            or challenge_record.account_id != reference.account_id
            or challenge_record.expires_at_utc != reference.expires_at_utc
        ):
            return RecoveryChallengeValidationResult(status="unavailable")

        if now_utc.tzinfo is None:
            current_utc = now_utc.replace(tzinfo=timezone.utc)
        else:
            current_utc = now_utc.astimezone(timezone.utc)
        if (
            challenge_record.consumed
            or challenge_record.expires_at_utc <= current_utc
            or not account.active
        ):
            return RecoveryChallengeValidationResult(status="denied")

        return RecoveryChallengeValidationResult(
            status="confirmed",
            challenge_id=challenge_record.id,
            account_id=account.id,
        )


# 
