"""OAuth2 token handling: automatic renewal and refresh token rotation."""

from __future__ import annotations

import asyncio
import base64
import binascii
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
import json
import re
import ssl
import time
from typing import Any, Final

import aiohttp

from ..security import get_logger
from .models import TeslaAuthError, TeslaConnectionError

_LOGGER = get_logger(__name__)

CLIENT_ID_OWNER_API: Final = "ownerapi"

# Tokens of the first-party client and of registered Fleet API apps come from
# different hosts.
TOKEN_URL_OWNER_API: Final = "https://auth.tesla.com/oauth2/v3/token"  # noqa: S105
TOKEN_URL_FLEET_API: Final = "https://fleet-auth.prd.vn.cloud.tesla.com/oauth2/v3/token"  # noqa: S105

EXPIRY_MARGIN: Final = 300
REQUEST_TIMEOUT: Final = aiohttp.ClientTimeout(total=30)
MAX_RESPONSE_BYTES: Final = 64 * 1024
MAX_TOKEN_LENGTH: Final = 16 * 1024
TLS_SWITCH_COOLDOWN: Final = 86400

_ERROR_CODE_RE: Final = re.compile(r"[a-z_]{1,40}")
_TOKEN_RE: Final = re.compile(r"[\x21-\x7e]+")


class TlsProfile(StrEnum):
    """How the TLS handshake with the token endpoint is made.

    Since June 2026 auth.tesla.com looks at the handshake of the renewal and
    may answer with a token that the Owner API rejects with HTTP 403. TLS 1.2
    is what works from Home Assistant today, so the Owner API starts with it;
    the other profile is the fallback should Tesla change its mind.
    Certificates are fully verified in either case.
    """

    DEFAULT = "default"
    TLS_1_2 = "tls12"


@dataclass(frozen=True, slots=True)
class TokenSet:
    """A pair of tokens. The tokens never show up in its repr."""

    refresh_token: str = field(repr=False)
    access_token: str = field(default="", repr=False)
    expires_at: float = 0.0
    tls_profile: TlsProfile = TlsProfile.DEFAULT

    @classmethod
    def from_user(
        cls, refresh_token: str, access_token: str | None, client_id: str
    ) -> TokenSet:
        """Build a token set from pasted tokens."""
        access = (access_token or "").strip()
        return cls(
            refresh_token=refresh_token.strip(),
            access_token=access,
            expires_at=jwt_expiry(access) if access else 0.0,
            tls_profile=TlsProfile.TLS_1_2
            if client_id == CLIENT_ID_OWNER_API
            else TlsProfile.DEFAULT,
        )

    @property
    def needs_refresh(self) -> bool:
        """Return True if the access token is missing or about to expire."""
        return not self.access_token or time.time() >= self.expires_at - EXPIRY_MARGIN


def jwt_expiry(token: str) -> float:
    """Return the expiry of a JWT, or 0 if it has none.

    The signature is not checked: the value only decides when to renew and is
    never used to trust the token.
    """
    parts = token.split(".")
    if len(parts) != 3:
        return 0.0
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded))
    except (binascii.Error, ValueError, RecursionError):
        return 0.0
    expiry = claims.get("exp") if isinstance(claims, Mapping) else None
    if isinstance(expiry, bool) or not isinstance(expiry, (int, float)):
        return 0.0
    # A token that claims to live longer than a day is treated as one that
    # expires in a day.
    return min(float(expiry), time.time() + 86400)


def _create_tls12_context() -> ssl.SSLContext:
    """Return a verifying context limited to TLS 1.2. Reads from disk."""
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.maximum_version = ssl.TLSVersion.TLSv1_2
    # aiohttp only announces HTTP/1.1 on contexts of its own. Without this the
    # handshake differs from the one that is known to work.
    context.set_alpn_protocols(["http/1.1"])
    return context


async def read_limited(response: aiohttp.ClientResponse, limit: int) -> bytes:
    """Read a response body, but never more than limit bytes."""
    body = bytearray()
    async for chunk in response.content.iter_chunked(16 * 1024):
        body.extend(chunk)
        if len(body) > limit:
            raise TeslaConnectionError("response too large")
    return bytes(body)


def _valid_token(value: str) -> bool:
    return len(value) <= MAX_TOKEN_LENGTH and _TOKEN_RE.fullmatch(value) is not None


class TeslaAuth:
    """Hold the tokens of one account and renew them when needed."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        tokens: TokenSet,
        client_id: str = CLIENT_ID_OWNER_API,
        on_tokens_updated: Callable[[TokenSet], None] | None = None,
    ) -> None:
        """Initialize with the stored tokens.

        on_tokens_updated runs right after every renewal, before the new token
        is used, because the previous refresh token may already be void.
        """
        self._session = session
        self._tokens = tokens
        self._client_id = client_id
        self._on_tokens_updated = on_tokens_updated
        self._lock = asyncio.Lock()
        self._tls12_context: ssl.SSLContext | None = None
        self._tls_switched_at: float | None = None

    @property
    def tokens(self) -> TokenSet:
        """Return the current tokens."""
        return self._tokens

    @property
    def client_id(self) -> str:
        """Return the OAuth2 client the tokens belong to."""
        return self._client_id

    async def async_get_access_token(self) -> str:
        """Return a valid access token, renewing it first if necessary."""
        async with self._lock:
            if self._tokens.needs_refresh:
                await self._async_refresh(self._tokens.tls_profile)
            return self._tokens.access_token

    async def async_refresh(self, rejected_token: str | None = None) -> None:
        """Renew the tokens.

        With rejected_token, nothing happens if another request has already
        replaced that token.
        """
        async with self._lock:
            if rejected_token is None or rejected_token == self._tokens.access_token:
                await self._async_refresh(self._tokens.tls_profile)

    async def async_switch_tls_profile(self, rejected_token: str) -> bool:
        """Renew the tokens with the other TLS handshake.

        Returns False if that has already been tried recently.
        """
        async with self._lock:
            if rejected_token != self._tokens.access_token:
                return True
            now = time.monotonic()
            if (
                self._tls_switched_at is not None
                and now - self._tls_switched_at < TLS_SWITCH_COOLDOWN
            ):
                return False
            self._tls_switched_at = now
            profile = (
                TlsProfile.TLS_1_2
                if self._tokens.tls_profile is TlsProfile.DEFAULT
                else TlsProfile.DEFAULT
            )
            _LOGGER.debug(
                "Access token rejected, renewing with TLS profile %s", profile
            )
            await self._async_refresh(profile)
            return True

    async def async_api_ssl(self) -> ssl.SSLContext | bool:
        """Return the ssl argument for requests to the Owner API."""
        return await self._async_ssl(self._tokens.tls_profile)

    async def _async_ssl(self, profile: TlsProfile) -> ssl.SSLContext | bool:
        """Return the ssl argument for aiohttp. True means full verification."""
        if profile is TlsProfile.DEFAULT:
            return True
        if self._tls12_context is None:
            self._tls12_context = await asyncio.get_running_loop().run_in_executor(
                None, _create_tls12_context
            )
        return self._tls12_context

    async def _async_refresh(self, profile: TlsProfile) -> None:
        """Exchange the refresh token. The caller holds the lock."""
        form = {
            "grant_type": "refresh_token",
            "client_id": self._client_id,
            "refresh_token": self._tokens.refresh_token,
        }
        if self._client_id == CLIENT_ID_OWNER_API:
            url = TOKEN_URL_OWNER_API
            form["scope"] = "openid email offline_access"
        else:
            url = TOKEN_URL_FLEET_API

        try:
            async with self._session.post(
                url,
                data=form,
                headers={"Accept": "application/json"},
                ssl=await self._async_ssl(profile),
                timeout=REQUEST_TIMEOUT,
                allow_redirects=False,
            ) as response:
                status = response.status
                body = await read_limited(response, MAX_RESPONSE_BYTES)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise TeslaConnectionError(
                f"token endpoint not reachable ({type(err).__name__})"
            ) from err

        try:
            payload = json.loads(body)
        except (ValueError, RecursionError):
            payload = None

        if status in (400, 401):
            code = payload.get("error") if isinstance(payload, Mapping) else None
            if not isinstance(code, str) or not _ERROR_CODE_RE.fullmatch(code):
                code = f"HTTP {status}"
            raise TeslaAuthError(f"refresh token rejected ({code})")
        if status != 200:
            raise TeslaConnectionError(f"token endpoint answered HTTP {status}")

        self._tokens = self._parse(payload, profile)
        _LOGGER.debug("Access token renewed")
        if self._on_tokens_updated is not None:
            self._on_tokens_updated(self._tokens)

    def _parse(self, payload: Any, profile: TlsProfile) -> TokenSet:
        """Validate the answer of the token endpoint."""
        if not isinstance(payload, Mapping):
            raise TeslaConnectionError("invalid answer from the token endpoint")
        access_token = payload.get("access_token")
        # RFC 6749 section 6: without a new refresh token the old one stays valid.
        refresh_token = payload.get("refresh_token") or self._tokens.refresh_token
        expires_in = payload.get("expires_in")
        if (
            not isinstance(access_token, str)
            or not isinstance(refresh_token, str)
            or not _valid_token(access_token)
            or not _valid_token(refresh_token)
            or isinstance(expires_in, bool)
            or not isinstance(expires_in, int)
            or not 0 < expires_in <= 31536000
        ):
            raise TeslaConnectionError("invalid answer from the token endpoint")
        return TokenSet(
            refresh_token=refresh_token,
            access_token=access_token,
            expires_at=time.time() + expires_in,
            tls_profile=profile,
        )
