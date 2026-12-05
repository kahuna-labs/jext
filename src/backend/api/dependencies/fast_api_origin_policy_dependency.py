from __future__ import annotations

import re
from collections.abc import Iterable
from ipaddress import IPv6Address
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, status


_Origin = tuple[str, str, int | None]
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*\Z")
_REG_NAME = re.compile(r"(?:[A-Za-z0-9._~!$&'()*+,;=-]|%[0-9A-Fa-f]{2})+\Z")
_DEFAULT_PORTS = {"http": 80, "https": 443}


def _origin_key(value: str) -> _Origin | None:
    if not value.isascii() or any(ord(char) <= 32 or ord(char) == 127 for char in value):
        return None

    scheme, separator, authority = value.partition("://")
    if not separator or not _SCHEME.fullmatch(scheme) or not authority:
        return None

    if authority.startswith("["):
        closing_bracket = authority.find("]")
        if closing_bracket < 0:
            return None
        suffix = authority[closing_bracket + 1 :]
        if suffix and (not suffix.startswith(":") or not suffix[1:].isdigit()):
            return None
    else:
        host_text, port_separator, port_text = authority.partition(":")
        if not _REG_NAME.fullmatch(host_text):
            return None
        if port_separator and not port_text.isdigit():
            return None

    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        port = parsed.port
        if host is None or parsed.path or parsed.query or parsed.fragment:
            return None
        if authority.startswith("[") and ":" in host:
            host = IPv6Address(host).compressed
    except ValueError:
        return None

    normalized_scheme = scheme.lower()
    if port == _DEFAULT_PORTS.get(normalized_scheme):
        port = None
    return normalized_scheme, host.lower(), port


class FastApiOriginPolicyDependency:
    def __init__(self, trusted_origins: Iterable[str] | None = None) -> None:
        self._trusted_origins: frozenset[_Origin] | None

        if trusted_origins is None:
            self._trusted_origins = None
            return

        origins: set[_Origin] = set()
        for configured_origin in trusted_origins:
            origin = _origin_key(configured_origin)
            if origin is None:
                raise ValueError("Invalid configured trusted origin")
            origins.add(origin)
        self._trusted_origins = frozenset(origins)

    #  Bind this method as the sign-in dependency.
    async def check(self, request: Request) -> None:
        # Credential submission always requires an explicit Origin.
        if request.method != "GET" and len(request.headers.getlist("origin")) != 1:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Transport policy rejected the request",
            )
        await self.checkOrigin(request)

    #  The session controller retains cookie and response ownership.
    async def checkOrigin(self, request: Request) -> None:
        if request.url.scheme != "https":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Transport policy rejected the request",
            )

        origin_headers = request.headers.getlist("origin")
        if len(origin_headers) == 1:
            origin = _origin_key(origin_headers[0])
        elif (
            not origin_headers
            and request.method == "GET"
            and request.headers.getlist("sec-fetch-site") == ["same-origin"]
        ):
            # Browsers generally omit Origin on same-origin GETs. Fetch Metadata
            # confirms the requesting page is same-origin; still require that
            # origin to be present in the deployment's trusted-origin policy.
            url = urlsplit(str(request.url))
            origin = _origin_key(f"{url.scheme}://{url.netloc}")
        else:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Transport policy rejected the request",
            )

        if origin is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Transport policy rejected the request",
            )

        trusted_origins = self._trusted_origins
        if trusted_origins is None:
            # Deployment must supply the trusted-origin policy at composition.
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Transport policy unavailable",
            )

        if origin not in trusted_origins:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Transport policy rejected the request",
            )


__all__ = ["FastApiOriginPolicyDependency"]
