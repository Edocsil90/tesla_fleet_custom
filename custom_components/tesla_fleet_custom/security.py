"""Log redaction and PIN protection for the Tesla Fleet Custom integration."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import hashlib
import hmac
import logging
import re
import secrets
import time
from typing import Any, Final

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from .const import DOMAIN, PIN_PATTERN

REDACTED: Final = "***REDACTED***"

SENSITIVE_KEYS: Final = frozenset(
    {
        "access_token",
        "authorization",
        "client_secret",
        "id",
        "id_s",
        "id_token",
        "pin",
        "pin_hash",
        "pin_salt",
        "password",
        "refresh_token",
        "token",
        "unique_id",
        "user_id",
        "vehicle_id",
        "vin",
        "vins",
    }
)

_SECRET_PATTERNS: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    # Authorization headers.
    (re.compile(r"(?i)\bbearer\s+[^\s\"',}]+"), f"Bearer {REDACTED}"),
    # JSON web tokens.
    (re.compile(r"eyJ[\w-]{5,}\.[\w-]+(?:\.[\w-]*)?"), REDACTED),
    # Opaque Tesla tokens such as "qts-...", "eu-..." or "EU_<hex>".
    (re.compile(r"\b(?:qts|eu|na|cn)-[\w.-]{24,}", re.IGNORECASE), REDACTED),
    (re.compile(r"\b(?:EU|NA|CN)_[0-9A-Za-z]{24,}"), REDACTED),
    # key=value and "key": "value" pairs holding a credential.
    (
        re.compile(
            r"(?i)([\"']?\b(?:access_token|refresh_token|id_token|client_secret"
            r"|password|pin|pin_hash|pin_salt)\b[\"']?\s*[:=]\s*[\"']?)"
            r"[^\s\"',&})]+"
        ),
        rf"\g<1>{REDACTED}",
    ),
    # key=value and "key": value pairs holding a coordinate.
    (
        re.compile(
            r"(?i)([\"']?\b(?:\w+_)?(?:latitude|longitude|lat|lon|lng)\b[\"']?"
            r"\s*[:=]\s*[\"']?)-?\d+(?:\.\d+)?"
        ),
        rf"\g<1>{REDACTED}",
    ),
    # Bare coordinate pairs.
    (re.compile(r"-?\d{1,3}\.\d{4,}\s*,\s*-?\d{1,3}\.\d{4,}"), REDACTED),
    # Vehicle identification numbers, also inside "{vin}_{key}" unique IDs.
    (
        re.compile(r"(?<![A-Za-z0-9])[A-HJ-NPR-Z0-9]{17}(?![A-Za-z0-9])"),
        REDACTED,
    ),
)


def _is_sensitive_key(key: object) -> bool:
    """Return True if the value stored under this key must never be shown."""
    if not isinstance(key, str):
        return False
    name = key.lower()
    return name in SENSITIVE_KEYS or name.endswith(("latitude", "longitude"))


def redact_sensitive_data(value: Any) -> Any:
    """Return a copy of value without tokens, VINs, PINs or coordinates."""
    if isinstance(value, str):
        for pattern, replacement in _SECRET_PATTERNS:
            value = pattern.sub(replacement, value)
        return value
    if isinstance(value, Mapping):
        return {
            redact_sensitive_data(key): (
                REDACTED
                if _is_sensitive_key(key) and item not in (None, "")
                else redact_sensitive_data(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple, set, frozenset)):
        return [redact_sensitive_data(item) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return redact_sensitive_data(str(value))


class SensitiveDataFilter(logging.Filter):
    """Redact every record before any handler can see it."""

    def filter(self, record: logging.LogRecord) -> bool:
        """Rewrite the record in place and keep it."""
        try:
            message = record.getMessage()
        except (TypeError, ValueError):
            message = f"{record.msg} {record.args}"
        record.msg = redact_sensitive_data(message)
        record.args = None
        if record.exc_info:
            # Handlers render exc_info themselves, so hand them clean text.
            record.exc_text = redact_sensitive_data(
                logging.Formatter().formatException(record.exc_info)
            )
            record.exc_info = None
        return True


def get_logger(name: str) -> logging.Logger:
    """Return the logger of a module with the redaction filter installed.

    Filters are not inherited by child loggers, so every module of this
    integration has to get its logger from here.
    """
    logger = logging.getLogger(name)
    if not any(isinstance(item, SensitiveDataFilter) for item in logger.filters):
        logger.addFilter(SensitiveDataFilter())
    return logger


# --- PIN ---------------------------------------------------------------------

MAX_PIN_ATTEMPTS: Final = 5
PIN_LOCKOUT_SECONDS: Final = 300
MAX_PIN_LOCKOUT_SECONDS: Final = 3600

_LOGGER = get_logger(__name__)


def is_valid_pin_format(pin: str) -> bool:
    """Return True for 4 to 8 ASCII digits."""
    return pin.isascii() and re.fullmatch(PIN_PATTERN, pin) is not None


def hash_pin(pin: str, salt: str) -> str:
    """Return the scrypt hash of a PIN. CPU bound: call it from an executor."""
    return hashlib.scrypt(
        pin.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1
    ).hex()


def create_pin_hash(pin: str) -> tuple[str, str]:
    """Return a new salt and the matching hash. Call it from an executor."""
    salt = secrets.token_hex(16)
    return salt, hash_pin(pin, salt)


class PinGuard:
    """Check the PIN in front of commands that give physical access to the car.

    Without a configured PIN those commands are refused (fail closed).
    """

    def __init__(
        self, hass: HomeAssistant, salt: str | None, pin_hash: str | None
    ) -> None:
        """Initialize the guard with the stored salt and hash."""
        self._hass = hass
        self._salt = salt
        self._hash = pin_hash
        self._failures = 0
        self._next_lockout = PIN_LOCKOUT_SECONDS
        self._locked_until = 0.0
        self._lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        """Return True if a PIN has been set in the options."""
        return bool(self._salt and self._hash)

    async def async_require(self, pin: str | None) -> None:
        """Raise ServiceValidationError unless the PIN is correct."""
        if self._salt is None or self._hash is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="pin_not_configured"
            )
        # The lock stops parallel calls from getting more than five guesses.
        async with self._lock:
            remaining = self._locked_until - time.monotonic()
            if remaining > 0:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="pin_locked_out",
                    translation_placeholders={"seconds": str(int(remaining) + 1)},
                )
            if not pin:
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="pin_required"
                )
            if is_valid_pin_format(pin):
                candidate = await self._hass.async_add_executor_job(
                    hash_pin, pin, self._salt
                )
                if hmac.compare_digest(candidate, self._hash):
                    self._failures = 0
                    self._next_lockout = PIN_LOCKOUT_SECONDS
                    return
            self._failures += 1
            _LOGGER.warning(
                "Wrong PIN for a protected command (%s of %s attempts)",
                self._failures,
                MAX_PIN_ATTEMPTS,
            )
            if self._failures >= MAX_PIN_ATTEMPTS:
                self._failures = 0
                self._locked_until = time.monotonic() + self._next_lockout
                # Twice as long each time, or all PINs with 4 digits could be
                # tried within a week.
                self._next_lockout = min(
                    2 * self._next_lockout, MAX_PIN_LOCKOUT_SECONDS
                )
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="pin_invalid"
            )
