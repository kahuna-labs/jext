from __future__ import annotations

import base64
import binascii
import hmac
import re
from collections.abc import Mapping
from datetime import timedelta
from os import environ

__all__ = ["BackendRuntimeConfig", "derive_session_csrf_evidence"]


def derive_session_csrf_evidence(secret: bytes, session_id: str) -> str:
    """Derive the shared, session-bound CSRF evidence from a deployment secret."""
    if len(secret) < 32:
        raise ValueError("Session CSRF secret must be at least 256 bits")
    digest = hmac.digest(secret, session_id.encode("utf-8"), "sha256")
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class BackendRuntimeConfig:
    """Read deployment configuration from the process environment."""

    def __init__(self, environment: Mapping[str, str] | None = None) -> None:
        self._environment = environ if environment is None else environment

    def get_session_csrf_secret(self) -> bytes:
        """Return the persistent, unpadded base64url-encoded deployment secret."""
        encoded = self._environment.get("JEXT_SESSION_CSRF_SECRET", "")
        if re.fullmatch(r"[A-Za-z0-9_-]+", encoded) is None:
            raise RuntimeError("Invalid session CSRF secret encoding")
        try:
            secret = base64.b64decode(
                encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True
            )
        except (ValueError, binascii.Error) as exc:
            raise RuntimeError("Invalid session CSRF secret encoding") from exc
        canonical = base64.urlsafe_b64encode(secret).rstrip(b"=").decode("ascii")
        if len(secret) < 32 or canonical != encoded:
            raise RuntimeError(
                "Session CSRF secret must be at least 256 bits, encoded as base64url"
            )
        return secret

    def get_trusted_origins(self) -> tuple[str, ...] | None:
        """Return the separately configured origin policy, if supplied."""
        value = self._environment.get("JEXT_TRUSTED_ORIGINS")
        return None if value is None else tuple(value.split(","))

    def _positive_lifetime(self, name: str) -> timedelta:
        value = self._environment.get(name, "")
        if not value.isascii() or not value.isdecimal():
            raise RuntimeError(f"Invalid configuration: {name}")
        try:
            seconds = int(value)
            if seconds < 1:
                raise ValueError
            return timedelta(seconds=seconds)
        except (ValueError, OverflowError) as exc:
            raise RuntimeError(f"Invalid configuration: {name}") from exc

    def get_session_lifetime(self) -> timedelta:
        return self._positive_lifetime("JEXT_SESSION_LIFETIME_SECONDS")

    def get_recovery_lifetime(self) -> timedelta:
        return self._positive_lifetime("JEXT_RECOVERY_LIFETIME_SECONDS")

    #  Validation belongs to the recovery controller.
    def get_backend_auth_link_signing_secret(self) -> str | None:
        return self._environment.get("BACKEND_AUTH_LINK_SIGNING_SECRET")

    def get_backend_auth_link_origin(self) -> str | None:
        return self._environment.get("BACKEND_AUTH_LINK_ORIGIN")

    def get_backend_smtp_host(self) -> str | None:
        return self._environment.get("BACKEND_SMTP_HOST")

    def get_backend_smtp_sender(self) -> str | None:
        return self._environment.get("BACKEND_SMTP_SENDER")

    def get_backend_auth_link_path(self) -> str | None:
        return self._environment.get("BACKEND_AUTH_LINK_PATH")

    # The recovery flow also names these getters in camel case.
    getBackendAuthLinkSigningSecret = get_backend_auth_link_signing_secret
    getBackendAuthLinkOrigin = get_backend_auth_link_origin
    getBackendSmtpHost = get_backend_smtp_host
