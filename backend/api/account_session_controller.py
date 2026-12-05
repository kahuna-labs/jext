from __future__ import annotations

import hmac
import smtplib
from datetime import datetime, timedelta, timezone
from email.errors import MessageError
from email.headerregistry import Address
from email.message import EmailMessage
from math import isfinite
from secrets import token_urlsafe
from typing import Annotated, Callable, Literal, TypeVar
from urllib.parse import quote, urlsplit
from uuid import uuid4

from argon2 import PasswordHasher, Type
from fastapi import Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, TypeAdapter, ValidationError
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.responses import JSONResponse

from backend.api.authorized_content_retrieval_controller import (
    AuthorizedContentRetrievalController,
)
from backend.api.dependencies.fast_api_origin_policy_dependency import (
    FastApiOriginPolicyDependency,
)
from backend.api.dependencies.fast_api_protected_request_dependency import (
    AdmittedRequestContext,
    FastApiProtectedRequestDependency,
)
from backend.api.transport.account import (
    AccountSessionRevocationTransportResponse,
    AccountSessionTransportRow,
    OwnAccountControls,
    OwnAccountPasswordChangeTransportResponse,
    OwnAccountProfileTransportResponse,
    OwnPasswordChangeTransportRequest,
    OwnUsernameChangeTransportRequest,
    RecoveryIssuanceTransportRequest,
    RecoveryOutcomeTransportResponse,
    RecoveryRedemptionTransportRequest,
    SignInTransportRequest,
)
from backend.config.backend_runtime_config import (
    BackendRuntimeConfig,
    derive_session_csrf_evidence,
)
from backend.contracts.projections import AuthenticatedSessionIdentityBrowserProjection
from backend.domain.categories import AccessDecisionBrowserCategory, AccessDecisionServerCategory
from backend.domain.identity import (
    AccountIdentityServerRecord,
    AuthenticatedSessionServerRecord,
    RecoveryChallengeServerRecord,
)
from backend.domain.security import ScopedAccessDecisionServerValue
from backend.persistence.identity_and_workspace_membership_data_access_manager import (
    IdentityAndWorkspaceMembershipDataAccessManager,
)
from backend.persistence.sql_alchemy_persistence_boundary import (
    SqlAlchemyPersistenceBoundary,
)
from backend.services.authentication_identity_producer import (
    AuthenticationIdentityProducer,
    SignInEvidence,
    sign_recovery_reference,
)
from backend.services.authorization_decision_producer import AuthorizationDecisionProducer

__all__ = ["AccountSessionController"]

_Model = TypeVar("_Model", bound=BaseModel)


async def _parse_body(request: Request, model: type[_Model]) -> _Model:
    try:
        return model.model_validate_json(await request.body())
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="Invalid request body") from exc


def _json_response(model: BaseModel) -> JSONResponse:
    return JSONResponse(content=model.model_dump(mode="json"))


def _profile_response(
    account: AccountIdentityServerRecord, controls: OwnAccountControls
) -> OwnAccountProfileTransportResponse:
    return OwnAccountProfileTransportResponse(
        accountId=account.id,
        username=account.username,
        email=account.email,
        revision=account.revision,
        controls=controls,
    )


def _control_decision(check: Callable[[], None]) -> AccessDecisionBrowserCategory:
    try:
        check()
    except HTTPException as exc:
        if exc.status_code == 403:
            return "denied"
        if exc.status_code == 503:
            return "unavailable"
        raise
    return "allowed"


def _require_nonblank(value: str, label: str) -> None:
    if not value.strip():
        raise HTTPException(status_code=422, detail=f"Invalid {label}")


def _revision(value: int | float) -> int:
    if not isfinite(value) or value < 0 or int(value) != value:
        raise HTTPException(status_code=422, detail="Invalid account revision")
    return int(value)


class AccountSessionController:
    """Account and session operations over the registered server dependencies."""

    def __init__(
        self,
        persistence: SqlAlchemyPersistenceBoundary,
        protected_request: FastApiProtectedRequestDependency,
        origin_policy: FastApiOriginPolicyDependency,
        authentication: AuthenticationIdentityProducer,
        authorization: AuthorizationDecisionProducer,
        identity: IdentityAndWorkspaceMembershipDataAccessManager,
        authorized_content: AuthorizedContentRetrievalController,
        backend_runtime_config: BackendRuntimeConfig,
        *,
        session_csrf_secret: bytes | None = None,
        session_lifetime: timedelta | None = None,
        recovery_lifetime: timedelta | None = None,
    ) -> None:
        self._persistence = persistence
        self._protected_request = protected_request
        self._origin_policy = origin_policy
        self._authentication = authentication
        self._authorization = authorization
        self._identity = identity
        self._authorized_content = authorized_content
        self._runtime_config = backend_runtime_config
        self._session_csrf_secret = session_csrf_secret
        self._session_lifetime = session_lifetime
        self._recovery_lifetime = recovery_lifetime
        self._password_hasher = PasswordHasher(type=Type.ID)

    def _current_account(
        self, session: Session, context: AdmittedRequestContext
    ) -> tuple[AccountIdentityServerRecord, AuthenticatedSessionServerRecord]:
        account = self._identity.readAccount(session, account_id=context.account_id)
        if account is None or not account.active:
            raise HTTPException(status_code=401, detail="Session is not current")

        sessions = self._identity.readSessions(
            session, account_id=context.account_id, workspace_id=context.workspace_id
        )
        current = next((item for item in sessions if item.id == context.session_id), None)
        if (
            current is None
            or current.revoked
            or current.expires_at_utc <= datetime.now(timezone.utc)
            or current.account_id != account.id
            or current.originating_attempt_id != context.originating_attempt_id
        ):
            raise HTTPException(status_code=401, detail="Session is not current")

        if context.workspace_id is not None:
            accounts, memberships = self._identity.facts(
                session,
                workspace_id=context.workspace_id,
                account_id=context.account_id,
            )
            if (
                len(accounts) != 1
                or len(memberships) != 1
                or accounts[0].id != account.id
                or not accounts[0].active
                or not memberships[0].active
            ):
                raise HTTPException(status_code=403, detail="Workspace admission denied")
        return account, current

    def _require_profile_read(
        self, session: Session, context: AdmittedRequestContext
    ) -> None:
        self._require_account_decision(
            self._authorization.authorizeOwnProfile(session, context), context,
            None, "own_profile_read", "account", context.account_id,
        )

    def _require_username_change(
        self, session: Session, context: AdmittedRequestContext
    ) -> None:
        self._require_account_decision(
            self._authorization.authorizeOwnUsernameChange(session, context), context,
            None, "own_username_change", "account", context.account_id,
        )

    def _require_password_change(
        self, session: Session, context: AdmittedRequestContext
    ) -> None:
        self._require_account_decision(
            self._authorization.authorizeOwnPasswordChange(session, context), context,
            None, "own_password_change", "account", context.account_id,
        )

    def _profile_controls(
        self, session: Session, context: AdmittedRequestContext
    ) -> OwnAccountControls:
        return OwnAccountControls(
            username=_control_decision(lambda: self._require_username_change(session, context)),
            passwordChange=_control_decision(lambda: self._require_password_change(session, context)),
        )

    def _require_session_inspection(
        self,
        session: Session,
        context: AdmittedRequestContext,
        workspace_id: str | None,
        account_id: str,
    ) -> None:
        self._require_account_decision(
            self._authorization.authorizeSessionInspection(session, context, workspace_id, account_id),
            context, workspace_id, "session_inspect", "account", account_id,
        )

    def _require_session_revocation(
        self,
        session: Session,
        context: AdmittedRequestContext,
        workspace_id: str | None,
        account_id: str,
        session_id: str,
    ) -> None:
        self._require_account_decision(
            self._authorization.authorizeSessionRevocation(
                session, context, workspace_id, account_id, session_id
            ), context, workspace_id, "session_revoke", "account_session", session_id,
        )

    @staticmethod
    def _require_account_decision(
        decision: ScopedAccessDecisionServerValue,
        context: AdmittedRequestContext,
        workspace_id: str | None,
        action: str,
        resource_kind: str,
        resource_id: str,
    ) -> None:
        if (
            context.workspace_id != workspace_id
            or
            decision.principal_id != context.account_id
            or decision.workspace_id != workspace_id
            or decision.resource_kind != resource_kind
            or decision.resource_id != resource_id
            or decision.action != action
            or decision.field is not None
            or decision.relationship is not None
        ):
            raise HTTPException(status_code=503, detail="Inconsistent session authorization")
        if decision.decision == AccessDecisionServerCategory.DENIED:
            raise HTTPException(status_code=403, detail="Session authorization denied")
        if decision.decision != AccessDecisionServerCategory.ALLOWED or decision.restrictions:
            raise HTTPException(status_code=503, detail="Session authorization unavailable")

    def _csrf_evidence(self, session_id: str) -> str:
        secret = self._session_csrf_secret
        if secret is None or len(secret) < 32:
            raise HTTPException(status_code=503, detail="Session evidence unavailable")
        evidence = derive_session_csrf_evidence(secret, session_id)
        expected = self._protected_request._expected_csrf_evidence(session_id)
        if not hmac.compare_digest(evidence.encode(), expected.encode()):
            raise HTTPException(status_code=503, detail="Session evidence unavailable")
        return evidence

    @staticmethod
    def _csrf_disclosure_header() -> str:
        return "X-CSRF-Token"

    @property
    def session_cookie_name(self) -> str:
        """The deployment-configured name shared with protected admission."""
        name = self._protected_request._session_cookie_name
        if name is None:
            raise HTTPException(status_code=503, detail="Session cookie unavailable")
        return name

    def _cookie_name(self) -> str:
        return self.session_cookie_name

    def _session_expiry(self, now: datetime) -> datetime:
        lifetime = self._session_lifetime
        if lifetime is None or lifetime <= timedelta(0):
            raise HTTPException(status_code=503, detail="Session lifetime unavailable")
        return now + lifetime

    def _challenge_expiry(self, now: datetime) -> datetime:
        lifetime = self._recovery_lifetime
        if lifetime is None or lifetime <= timedelta(0):
            raise HTTPException(status_code=503, detail="Recovery lifetime unavailable")
        return now + lifetime

    # 
    async def signIn(
        self, request: Request, response: Response, body: SignInTransportRequest
    ) -> AuthenticatedSessionIdentityBrowserProjection:
        await self._origin_policy.check(request)
        _require_nonblank(body.email, "email")
        _require_nonblank(body.password, "password")
        _require_nonblank(body.attemptId, "attempt identity")
        verification = await run_in_threadpool(
            self._authentication.verifyCredentials,
            SignInEvidence(email=body.email, password=body.password, totp=body.totp),
        )
        if verification.status == "denied":
            raise HTTPException(status_code=401, detail="Authentication denied")
        if verification.status == "unavailable":
            raise HTTPException(status_code=503, detail="Authentication unavailable")
        account_id = verification.account_id
        if not account_id:
            raise HTTPException(status_code=503, detail="Authentication unavailable")

        now = datetime.now(timezone.utc)
        session_id = str(uuid4())
        expires_at = self._session_expiry(now)
        cookie_name = self._cookie_name()
        token = token_urlsafe(32)
        try:
            token_digest = self._authentication._session_token_digest(token)
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail="Session issuance unavailable") from exc
        evidence = self._csrf_evidence(session_id)
        evidence_header = self._csrf_disclosure_header()

        record = AuthenticatedSessionServerRecord(
            id=session_id,
            account_id=account_id,
            originating_attempt_id=body.attemptId,
            token_digest=token_digest,
            expires_at_utc=expires_at,
            revoked=False,
        )

        def create(session: Session) -> AuthenticatedSessionServerRecord:
            account = self._identity.readAccount(session, account_id=account_id)
            if account is None or not account.active:
                raise HTTPException(status_code=401, detail="Authentication denied")
            stored = self._identity.createSession(session, record=record)
            if stored != record:
                raise RuntimeError("Persisted session does not match the issued session")
            return stored

        stored = await run_in_threadpool(self._persistence.runTransaction, create)
        response.set_cookie(
            key=cookie_name,
            value=token,
            expires=stored.expires_at_utc,
            secure=True,
            httponly=True,
            samesite="lax",
        )
        response.headers[evidence_header] = evidence
        response.headers["Cache-Control"] = "no-store"
        return AuthenticatedSessionIdentityBrowserProjection(
            accountId=stored.account_id,
            sessionId=stored.id,
            originatingAttemptId=stored.originating_attempt_id,
        )

    # 
    async def issueSessionProjection(
        self,
        request: Request,
        session: AuthenticatedSessionServerRecord,
        account: AccountIdentityServerRecord,
    ) -> Response:
        await self._origin_policy.checkOrigin(request)
        if (
            not account.active
            or account.id != session.account_id
            or session.revoked
            or session.expires_at_utc <= datetime.now(timezone.utc)
        ):
            raise HTTPException(status_code=401, detail="Session is not current")
        evidence = self._csrf_evidence(session.id)
        evidence_header = self._csrf_disclosure_header()
        projection = AuthenticatedSessionIdentityBrowserProjection(
            accountId=account.id,
            sessionId=session.id,
            originatingAttemptId=session.originating_attempt_id,
        )
        result = _json_response(projection)
        result.headers[evidence_header] = evidence
        result.headers["Cache-Control"] = "no-store"
        return result

    async def handleSessionAuthentication(self, request: Request) -> Response:
        if request.method == "POST":
            body = await _parse_body(request, SignInTransportRequest)
            metadata = Response()
            projection = await self.signIn(request, metadata, body)
            result = _json_response(projection)
            for name, value in metadata.raw_headers:
                if name.lower() not in (b"content-length", b"content-type"):
                    result.raw_headers.append((name, value))
            return result

        await self._origin_policy.checkOrigin(request)
        context = await self._protected_request.protectedRequest(request)

        def read(session: Session) -> tuple[AccountIdentityServerRecord, AuthenticatedSessionServerRecord]:
            return self._current_account(session, context)

        account, current = await run_in_threadpool(self._persistence.runReadOnly, read)
        return await self.issueSessionProjection(request, current, account)

    # 
    async def profile(
        self,
        context: Annotated[
            AdmittedRequestContext,
            Depends(FastApiProtectedRequestDependency.protectedRequest),
        ],
    ) -> OwnAccountProfileTransportResponse:
        def read(session: Session) -> OwnAccountProfileTransportResponse:
            account, _ = self._current_account(session, context)
            self._require_profile_read(session, context)
            return _profile_response(account, self._profile_controls(session, context))

        expected = await run_in_threadpool(self._persistence.runReadOnly, read)
        response = await self._authorized_content.readOwnProfile(context)
        if response.status_code != 200:
            raise HTTPException(status_code=response.status_code, detail="Profile read failed")
        projected = OwnAccountProfileTransportResponse.model_validate_json(bytes(response.body))
        if projected != expected:
            raise HTTPException(status_code=503, detail="Profile projection is inconsistent")
        return projected

    # 
    async def updateUsername(
        self,
        body: OwnUsernameChangeTransportRequest,
        context: Annotated[
            AdmittedRequestContext,
            Depends(FastApiProtectedRequestDependency.protectedRequest),
        ],
    ) -> OwnAccountProfileTransportResponse:
        _require_nonblank(body.username, "username")
        expected_revision = _revision(body.revision)

        def update(session: Session) -> OwnAccountProfileTransportResponse:
            self._current_account(session, context)
            self._require_username_change(session, context)
            try:
                account = self._identity.updateUsername(
                    session,
                    account_id=context.account_id,
                    username=body.username,
                    expected_revision=expected_revision,
                )
            except LookupError as exc:
                raise HTTPException(status_code=409, detail="Account revision conflict") from exc
            if account.id != context.account_id:
                raise RuntimeError("Updated account does not match the requester")
            return _profile_response(account, self._profile_controls(session, context))

        try:
            return await run_in_threadpool(self._persistence.runTransaction, update)
        except IntegrityError as exc:
            if (
                getattr(exc.orig, "sqlite_errorname", None) == "SQLITE_CONSTRAINT_UNIQUE"
                and "accounts.username" in str(exc.orig)
            ):
                raise HTTPException(status_code=409, detail="Username is already in use") from exc
            raise

    # 
    async def changePassword(
        self, context: AdmittedRequestContext, body: OwnPasswordChangeTransportRequest
    ) -> OwnAccountPasswordChangeTransportResponse:
        _require_nonblank(body.password, "password")
        password_hash = await run_in_threadpool(self._password_hasher.hash, body.password)

        def update(session: Session) -> OwnAccountPasswordChangeTransportResponse:
            self._current_account(session, context)
            self._require_password_change(session, context)
            account_id = self._identity.updatePasswordVerifier(
                session, account_id=context.account_id, password_hash=password_hash
            )
            if account_id != context.account_id:
                raise RuntimeError("Updated account does not match the requester")
            return OwnAccountPasswordChangeTransportResponse(accountId=account_id)

        return await run_in_threadpool(self._persistence.runTransaction, update)

    async def passwordChange(
        self,
        body: OwnPasswordChangeTransportRequest,
        context: Annotated[
            AdmittedRequestContext,
            Depends(FastApiProtectedRequestDependency.protectedRequest),
        ],
    ) -> OwnAccountPasswordChangeTransportResponse:
        return await self.changePassword(context, body)

    async def handleAccountProfile(self, request: Request) -> Response:
        context = await self._protected_request.protectedRequest(request)
        if request.method == "GET":
            return _json_response(await self.profile(context))
        if request.method == "PATCH":
            username_body = await _parse_body(request, OwnUsernameChangeTransportRequest)
            return _json_response(await self.updateUsername(username_body, context))
        password_body = await _parse_body(request, OwnPasswordChangeTransportRequest)
        return _json_response(await self.passwordChange(password_body, context))

    @staticmethod
    def _session_target(
        context: AdmittedRequestContext,
        workspace_id: str | None,
        account_id: str | None,
    ) -> str:
        if workspace_id is None:
            if account_id is not None:
                raise HTTPException(status_code=400, detail="Invalid session scope")
            return context.account_id
        if account_id is None or context.workspace_id != workspace_id:
            raise HTTPException(status_code=403, detail="Invalid session scope")
        return account_id

    # 
    async def inspectSessions(
        self,
        request: Request,
        context: Annotated[
            AdmittedRequestContext,
            Depends(FastApiProtectedRequestDependency.protectedRequest),
        ],
        workspace_id: str | None = None,
        account_id: str | None = None,
    ) -> list[AccountSessionTransportRow]:
        if (
            request.path_params.get("workspace_id") != workspace_id
            or request.path_params.get("account_id") != account_id
        ):
            raise HTTPException(status_code=400, detail="Invalid session scope")
        target = self._session_target(context, workspace_id, account_id)

        def authorize(session: Session) -> None:
            self._current_account(session, context)
            self._require_session_inspection(session, context, workspace_id, target)

        await run_in_threadpool(self._persistence.runReadOnly, authorize)
        response = await self._authorized_content.readSessions(context, target, workspace_id)
        if response.status_code != 200:
            raise HTTPException(status_code=response.status_code, detail="Session read failed")
        projected = TypeAdapter(list[AccountSessionTransportRow]).validate_json(
            bytes(response.body)
        )

        def verify(session: Session) -> list[AccountSessionTransportRow]:
            self._current_account(session, context)
            self._require_session_inspection(session, context, workspace_id, target)
            records = self._identity.readSessions(
                session, account_id=target, workspace_id=workspace_id
            )
            by_id = {record.id: record for record in records}
            for row in projected:
                record = by_id.get(row.sessionId)
                if (
                    record is None
                    or record.account_id != target
                    or record.revoked != row.revoked
                    or record.expires_at_utc.isoformat() != row.expiresAtUtc
                ):
                    raise HTTPException(status_code=503, detail="Session projection is inconsistent")
                decision = _control_decision(
                    lambda: self._require_session_revocation(
                        session, context, workspace_id, target, row.sessionId
                    )
                )
                if row.revocationDecision != decision:
                    raise HTTPException(status_code=503, detail="Session decision is inconsistent")
            return projected

        return await run_in_threadpool(self._persistence.runReadOnly, verify)

    # 
    async def revokeSession(self, request: Request) -> Response:
        context = await self._protected_request.protectedRequest(request)
        workspace_id = request.path_params.get("workspace_id")
        account_id = request.path_params.get("account_id")
        session_id = request.path_params["session_id"]
        target = self._session_target(context, workspace_id, account_id)

        def revoke(session: Session) -> AccountSessionRevocationTransportResponse:
            self._current_account(session, context)
            self._require_session_revocation(
                session, context, workspace_id, target, session_id
            )
            records = self._identity.readSessions(
                session, account_id=target, workspace_id=workspace_id
            )
            if not any(record.id == session_id and record.account_id == target for record in records):
                raise HTTPException(status_code=404, detail="Session not found")
            revoked = self._identity.revokeSession(
                session, account_id=target, session_id=session_id
            )
            if not revoked:
                raise RuntimeError("Session revocation was not confirmed")
            return AccountSessionRevocationTransportResponse(
                sessionId=session_id, revoked=revoked
            )

        result = await run_in_threadpool(self._persistence.runTransaction, revoke)
        return _json_response(result)

    async def handleSessions(self, request: Request) -> Response:
        if request.method == "DELETE":
            return await self.revokeSession(request)
        context = await self._protected_request.protectedRequest(request)
        rows = await self.inspectSessions(
            request,
            context,
            request.path_params.get("workspace_id"),
            request.path_params.get("account_id"),
        )
        return JSONResponse(content=[row.model_dump(mode="json") for row in rows])

    @staticmethod
    def _issuance_response(accepted: bool | None) -> Response:
        # The same acknowledgment is returned regardless of eligibility or relay acceptance.
        return _json_response(RecoveryOutcomeTransportResponse(outcome="confirmed"))

    @staticmethod
    def _recovery_link(
        challenge: RecoveryChallengeServerRecord, secret: str, origin: str, path: str,
        purpose: Literal["password-recovery", "account-invitation"] = "password-recovery",
    ) -> str:
        reference = sign_recovery_reference(secret, challenge, purpose)
        return f"{origin}{path}#challenge={quote(reference, safe='')}"

    async def deliverRecoveryLink(
        self, challenge: RecoveryChallengeServerRecord, recipient_email: str,
        purpose: Literal["password-recovery", "account-invitation"] = "password-recovery",
    ) -> bool:
        secret = self._runtime_config.get_backend_auth_link_signing_secret()
        origin = self._runtime_config.get_backend_auth_link_origin()
        path = self._runtime_config.get_backend_auth_link_path()
        host = self._runtime_config.get_backend_smtp_host()
        sender = self._runtime_config.get_backend_smtp_sender()
        if (
            not secret or len(secret.encode("utf-8")) < 32
            or not origin or not path or not host or host != host.strip()
            or not sender or sender != sender.strip() or "\r" in sender or "\n" in sender
            or not path.startswith("/") or path.startswith("//")
            or any(char.isspace() or char in "\\?#" for char in path)
        ):
            return False
        try:
            parsed = urlsplit(origin)
            valid_origin = (
                parsed.scheme == "https"
                and parsed.hostname is not None
                and parsed.username is None
                and parsed.password is None
                and not parsed.path
                and not parsed.query
                and not parsed.fragment
                and parsed.port != 0
            )
        except ValueError:
            return False
        if not valid_origin:
            return False

        try:
            sender_address = Address(addr_spec=sender)
        except (MessageError, ValueError):
            return False
        if not sender_address.username or not sender_address.domain:
            return False

        link = self._recovery_link(challenge, secret, origin, path, purpose)
        message = EmailMessage()
        message["From"] = sender_address
        message["To"] = recipient_email
        message["Subject"] = "Workspace invitation" if purpose == "account-invitation" else "Password recovery"
        message.set_content(
            f"Use this link to {'set your password' if purpose == 'account-invitation' else 'reset your password'}:\n\n{link}\n"
        )

        def send() -> bool:
            try:
                with smtplib.SMTP(host=host, port=25, timeout=10) as relay:
                    refused = relay.send_message(message, from_addr=sender_address.addr_spec)
                return not refused
            except (smtplib.SMTPException, OSError):
                return False

        return await run_in_threadpool(send)

    # 
    async def recoveryRequest(self, request: Request) -> Response:
        body = await _parse_body(request, RecoveryIssuanceTransportRequest)
        _require_nonblank(body.email, "email")
        eligibility = await run_in_threadpool(
            self._authentication.checkRecoveryEligibility, body.email
        )
        if eligibility.status == "unavailable":
            return _json_response(RecoveryOutcomeTransportResponse(outcome="unavailable"))

        # Resolve the nondisclosing outcome before any challenge or mail side effect.
        ineligible_response = self._issuance_response(None)
        if eligibility.status == "ineligible":
            return ineligible_response
        account_id = eligibility.account_id
        if not account_id:
            return ineligible_response

        def create(session: Session) -> tuple[RecoveryChallengeServerRecord, str]:
            account = self._identity.readAccount(session, account_id=account_id)
            if account is None or not account.active or account.email != body.email:
                raise HTTPException(status_code=503, detail="Recovery eligibility unavailable")
            stored = self._identity.createChallenge(session, record=challenge)
            if stored != challenge:
                raise RuntimeError("Persisted challenge does not match the issued challenge")
            return stored, account.email

        try:
            now = datetime.now(timezone.utc)
            challenge = RecoveryChallengeServerRecord(
                id=str(uuid4()),
                account_id=account_id,
                expires_at_utc=self._challenge_expiry(now),
                consumed=False,
            )
            stored, recipient = await run_in_threadpool(self._persistence.runTransaction, create)
            accepted = await self.deliverRecoveryLink(stored, recipient)
        except (SQLAlchemyError, HTTPException, RuntimeError, ValueError, TypeError, OverflowError, OSError):
            # Failures after eligibility was established must not reveal that
            # the address exists. Confirmation only acknowledges the request.
            return ineligible_response
        return self._issuance_response(accepted)

    # 
    async def redeemChallenge(self, request: Request) -> Response:
        body = await _parse_body(request, RecoveryRedemptionTransportRequest)
        _require_nonblank(body.password, "password")
        validation = await run_in_threadpool(
            self._authentication.validateRecoveryChallenge,
            body.challenge,
            datetime.now(timezone.utc),
        )
        if validation.status == "denied":
            return _json_response(RecoveryOutcomeTransportResponse(outcome="rejected"))
        if validation.status == "unavailable":
            return _json_response(RecoveryOutcomeTransportResponse(outcome="unavailable"))
        challenge_id = validation.challenge_id
        account_id = validation.account_id
        if not challenge_id or not account_id:
            raise HTTPException(status_code=503, detail="Recovery validation unavailable")
        password_hash = await run_in_threadpool(self._password_hasher.hash, body.password)

        def redeem(session: Session) -> bool:
            now = datetime.now(timezone.utc)
            found = self._identity.readChallenge(session, challenge_id=challenge_id)
            if found is None:
                return False
            challenge, account = found
            if (
                challenge.id != challenge_id
                or challenge.account_id != account_id
                or account.id != account_id
                or not account.active
                or challenge.consumed
                or challenge.expires_at_utc <= now
            ):
                return False
            result = self._identity.consumeChallengeAndUpdatePassword(
                session,
                challenge_id=challenge_id,
                account_id=account_id,
                now_utc=now,
                password_hash=password_hash,
            )
            if result is None:
                return False
            if result != (challenge_id, account_id):
                raise RuntimeError("Recovery result does not match the challenge")
            return True

        committed = await run_in_threadpool(self._persistence.runTransaction, redeem)
        return _json_response(RecoveryOutcomeTransportResponse(
            outcome="confirmed" if committed else "rejected"
        ))

    async def handleRecovery(self, request: Request) -> Response:
        if request.url.path == "/api/account/recovery-requests":
            return await self.recoveryRequest(request)
        return await self.redeemChallenge(request)


# 
