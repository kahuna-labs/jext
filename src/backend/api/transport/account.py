from __future__ import annotations

from typing import Literal, TypeAlias

from pydantic import BaseModel, Field, RootModel, StrictBool, StrictFloat, StrictInt, StrictStr
from typing_extensions import NotRequired, TypedDict

from backend.contracts.projections import AuthenticatedSessionIdentityBrowserProjection
from backend.domain.categories import AccessDecisionBrowserCategory


class _SignInFields(TypedDict):
    email: StrictStr
    password: StrictStr
    totp: NotRequired[StrictStr]
    attemptId: StrictStr


class SignInTransportRequest(RootModel[_SignInFields]):
    @property
    def email(self) -> str:
        return self.root["email"]

    @property
    def password(self) -> str:
        return self.root["password"]

    @property
    def totp(self) -> str | None:
        return self.root.get("totp")

    @property
    def attemptId(self) -> str:
        return self.root["attemptId"]


class RecoveryIssuanceTransportRequest(BaseModel):
    email: StrictStr


class RecoveryRedemptionTransportRequest(BaseModel):
    challenge: StrictStr
    password: StrictStr


class RecoveryOutcomeTransportResponse(BaseModel):
    """Nondisclosing issuance feedback or the result of a redemption."""

    outcome: Literal["confirmed", "rejected", "unavailable"] = Field(
        description=(
            "For issuance, confirmed is the same acknowledgment for eligible and "
            "ineligible addresses regardless of delivery; it proves neither "
            "eligibility, challenge creation, nor delivery. Rejected and unavailable "
            "must not disclose eligibility or delivery either. For redemption, "
            "confirmed means the challenge was consumed and the password change "
            "committed; rejected means no change, and unavailable does not confirm "
            "an outcome."
        )
    )


class OwnAccountControls(BaseModel):
    """Independent decisions for the requester and the returned profile revision."""

    username: AccessDecisionBrowserCategory
    passwordChange: AccessDecisionBrowserCategory


class OwnAccountProfileTransportResponse(BaseModel):
    """Permitted profile fields and independently evaluated action controls."""

    accountId: StrictStr
    username: StrictStr
    email: StrictStr
    revision: StrictInt | StrictFloat
    controls: OwnAccountControls


class OwnUsernameChangeTransportRequest(BaseModel):
    username: StrictStr
    revision: StrictInt | StrictFloat


class OwnPasswordChangeTransportRequest(BaseModel):
    password: StrictStr


class OwnAccountPasswordChangeTransportResponse(BaseModel):
    accountId: StrictStr


class AccountSessionTransportRow(BaseModel):
    """Session fields and its revocation decision in the originating list scope."""

    sessionId: StrictStr
    revoked: StrictBool
    expiresAtUtc: StrictStr
    revocationDecision: AccessDecisionBrowserCategory


class AccountSessionRevocationTransportResponse(BaseModel):
    sessionId: StrictStr
    revoked: StrictBool


class _EmptyParams(TypedDict):
    pass


AccountProtectedMutationHeaders = TypedDict(
    "AccountProtectedMutationHeaders", {"X-CSRF-Token": str}
)


# Successful session responses disclose evidence only after trusted-origin
# admission. Keep it out of the identity body and out of caches.
AccountSessionResponseHeaders = TypedDict(
    "AccountSessionResponseHeaders",
    {"X-CSRF-Token": str, "Cache-Control": Literal["no-store"]},
)


class _SessionSignInTransport(TypedDict):
    method: Literal["POST"]
    path: Literal["/api/session/sign-in"]
    pathParams: _EmptyParams
    queryParams: _EmptyParams
    requestBody: SignInTransportRequest
    responseBody: AuthenticatedSessionIdentityBrowserProjection
    responseHeaders: AccountSessionResponseHeaders


class _SessionReadTransport(TypedDict):
    method: Literal["GET"]
    path: Literal["/api/session"]
    pathParams: _EmptyParams
    queryParams: _EmptyParams
    requestBody: None
    responseBody: AuthenticatedSessionIdentityBrowserProjection
    responseHeaders: AccountSessionResponseHeaders


AccountSessionHttpTransportContract: TypeAlias = (
    _SessionSignInTransport | _SessionReadTransport
)


class _RecoveryIssuanceTransport(TypedDict):
    method: Literal["POST"]
    path: Literal["/api/account/recovery-requests"]
    pathParams: _EmptyParams
    queryParams: _EmptyParams
    requestBody: RecoveryIssuanceTransportRequest
    responseBody: RecoveryOutcomeTransportResponse


class _RecoveryRedemptionTransport(TypedDict):
    method: Literal["POST"]
    path: Literal["/api/account/recovery-redemptions"]
    pathParams: _EmptyParams
    queryParams: _EmptyParams
    requestBody: RecoveryRedemptionTransportRequest
    responseBody: RecoveryOutcomeTransportResponse


AccountRecoveryHttpTransportContract: TypeAlias = (
    _RecoveryIssuanceTransport | _RecoveryRedemptionTransport
)


class _OwnProfileReadTransport(TypedDict):
    method: Literal["GET"]
    path: Literal["/api/account/profile"]
    pathParams: _EmptyParams
    queryParams: _EmptyParams
    requestBody: None
    responseBody: OwnAccountProfileTransportResponse


class _OwnProfileUpdateTransport(TypedDict):
    method: Literal["PATCH"]
    path: Literal["/api/account/profile"]
    pathParams: _EmptyParams
    queryParams: _EmptyParams
    headers: AccountProtectedMutationHeaders
    requestBody: OwnUsernameChangeTransportRequest
    responseBody: OwnAccountProfileTransportResponse


class _OwnPasswordChangeTransport(TypedDict):
    method: Literal["POST"]
    path: Literal["/api/account/password-changes"]
    pathParams: _EmptyParams
    queryParams: _EmptyParams
    headers: AccountProtectedMutationHeaders
    requestBody: OwnPasswordChangeTransportRequest
    responseBody: OwnAccountPasswordChangeTransportResponse


OwnAccountHttpTransportContract: TypeAlias = (
    _OwnProfileReadTransport
    | _OwnProfileUpdateTransport
    | _OwnPasswordChangeTransport
)


class _OwnSessionPathParams(TypedDict):
    session_id: str


class _WorkspaceAccountPathParams(TypedDict):
    workspace_id: str
    account_id: str


class _WorkspaceAccountSessionPathParams(TypedDict):
    workspace_id: str
    account_id: str
    session_id: str


class _OwnSessionsReadTransport(TypedDict):
    method: Literal["GET"]
    path: Literal["/api/account/sessions"]
    pathParams: _EmptyParams
    queryParams: _EmptyParams
    requestBody: None
    responseBody: list[AccountSessionTransportRow]


class _OwnSessionRevocationTransport(TypedDict):
    method: Literal["DELETE"]
    path: Literal["/api/account/sessions/{session_id}"]
    pathParams: _OwnSessionPathParams
    queryParams: _EmptyParams
    headers: AccountProtectedMutationHeaders
    requestBody: None
    responseBody: AccountSessionRevocationTransportResponse


class _WorkspaceAccountSessionsReadTransport(TypedDict):
    method: Literal["GET"]
    path: Literal["/api/workspaces/{workspace_id}/accounts/{account_id}/sessions"]
    pathParams: _WorkspaceAccountPathParams
    queryParams: _EmptyParams
    requestBody: None
    responseBody: list[AccountSessionTransportRow]


class _WorkspaceAccountSessionRevocationTransport(TypedDict):
    method: Literal["DELETE"]
    path: Literal[
        "/api/workspaces/{workspace_id}/accounts/{account_id}/sessions/{session_id}"
    ]
    pathParams: _WorkspaceAccountSessionPathParams
    queryParams: _EmptyParams
    headers: AccountProtectedMutationHeaders
    requestBody: None
    responseBody: AccountSessionRevocationTransportResponse


AccountSessionsHttpTransportContract: TypeAlias = (
    _OwnSessionsReadTransport
    | _OwnSessionRevocationTransport
    | _WorkspaceAccountSessionsReadTransport
    | _WorkspaceAccountSessionRevocationTransport
)
