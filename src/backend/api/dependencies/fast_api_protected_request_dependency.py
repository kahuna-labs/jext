from dataclasses import dataclass
from hmac import compare_digest

from fastapi import HTTPException, Request, status

from backend.config.backend_runtime_config import derive_session_csrf_evidence
from backend.services.authentication_identity_producer import (
    AuthenticationIdentityProducer,
)

__all__ = ["AdmittedRequestContext", "FastApiProtectedRequestDependency"]


@dataclass(frozen=True, slots=True)
class AdmittedRequestContext:
    account_id: str
    session_id: str
    originating_attempt_id: str
    workspace_id: str | None


class FastApiProtectedRequestDependency:
    """Admit an identity and workspace context without granting resource access."""

    def __init__(
        self,
        authentication_identity_producer: AuthenticationIdentityProducer,
        *,
        session_cookie_name: str | None = None,
        session_csrf_secret: bytes | None = None,
    ) -> None:
        if session_cookie_name == "":
            raise ValueError("session_cookie_name must not be empty")
        self._identity = authentication_identity_producer
        self._session_cookie_name = session_cookie_name
        self._session_csrf_secret = session_csrf_secret

    @staticmethod
    def _requested_workspace(request: Request) -> str | None:
        if "workspace_id" not in request.path_params:
            return None

        workspace_id = request.path_params["workspace_id"]
        if (
            not isinstance(workspace_id, str)
            or not workspace_id
            or workspace_id != workspace_id.strip()
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid workspace context",
            )
        return workspace_id

    def _session_token(self, request: Request) -> str | None:
        cookie_name = self._session_cookie_name
        if cookie_name is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Session admission unavailable",
            )
        return request.cookies.get(cookie_name)

    def _expected_csrf_evidence(self, session_id: str) -> str:
        secret = self._session_csrf_secret
        if secret is None or len(secret) < 32:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="CSRF validation unavailable",
            )
        return derive_session_csrf_evidence(secret, session_id)

    def _validate_csrf(self, request: Request, session_id: str) -> None:
        if request.method in {"GET", "HEAD", "OPTIONS", "TRACE"}:
            return

        values = request.headers.getlist("X-CSRF-Token")
        if len(values) != 1 or not values[0]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid CSRF evidence",
            )

        expected = self._expected_csrf_evidence(session_id)
        if not compare_digest(values[0].encode("utf-8"), expected.encode("utf-8")):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Invalid CSRF evidence",
            )

    async def protectedRequest(self, request: Request) -> AdmittedRequestContext:
        workspace_id = self._requested_workspace(request)
        session_token = self._session_token(request)

        try:
            identity = self._identity.resolveSession(session_token, workspace_id)
        except (RuntimeError, ValueError, TypeError) as exc:
            # Malformed or unavailable stored identity facts cannot confirm admission.
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Session admission unavailable",
            ) from exc

        if identity.status == "denied":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Session or workspace admission denied",
            )
        if identity.status != "confirmed":
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Session admission unavailable",
            )

        account_id = identity.account_id
        session_id = identity.session_id
        attempt_id = identity.originating_attempt_id
        if (
            not isinstance(account_id, str)
            or not account_id
            or not isinstance(session_id, str)
            or not session_id
            or not isinstance(attempt_id, str)
            or not attempt_id
            or identity.workspace_id != workspace_id
        ):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Inconsistent session context",
            )

        self._validate_csrf(request, session_id)
        context = AdmittedRequestContext(
            account_id=account_id,
            session_id=session_id,
            originating_attempt_id=attempt_id,
            workspace_id=workspace_id,
        )
        # Outcome validation uses only this server-admitted identity, never
        # actor information supplied by a command envelope.
        request.state.admitted_context = context
        return context

    async def admit(self, request: Request) -> AdmittedRequestContext:
        return await self.protectedRequest(request)

    async def __call__(self, request: Request) -> AdmittedRequestContext:
        return await self.protectedRequest(request)
