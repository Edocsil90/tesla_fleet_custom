"""Embedded Tesla API client. It has no third-party dependencies."""

from __future__ import annotations

from .auth import TeslaAuth, TlsProfile, TokenSet
from .client import (
    CLIENT_ID_OWNER_API,
    REGION_HOSTS,
    Region,
    TeslaFleetClient,
    VehicleCommand,
    async_is_public,
    create_proxy_ssl_context,
    normalize_bluetooth_url,
    normalize_proxy_url,
)
from .models import (
    SectionUpdates,
    TeslaApiError,
    TeslaAuthError,
    TeslaCertificateError,
    TeslaCommandError,
    TeslaConnectionError,
    TeslaForbiddenError,
    TeslaRateLimitError,
    TeslaRegionError,
    TeslaSigningRequiredError,
    TeslaVehicleUnavailableError,
    VehicleSnapshot,
    VehicleState,
    VehicleSummary,
)
from .mqtt import MqttUpdate, TeslaMateListener

__all__ = [
    "CLIENT_ID_OWNER_API",
    "REGION_HOSTS",
    "MqttUpdate",
    "Region",
    "SectionUpdates",
    "TeslaApiError",
    "TeslaAuth",
    "TeslaAuthError",
    "TeslaCertificateError",
    "TeslaCommandError",
    "TeslaConnectionError",
    "TeslaFleetClient",
    "TeslaForbiddenError",
    "TeslaMateListener",
    "TeslaRateLimitError",
    "TeslaRegionError",
    "TeslaSigningRequiredError",
    "TeslaVehicleUnavailableError",
    "TlsProfile",
    "TokenSet",
    "VehicleCommand",
    "VehicleSnapshot",
    "VehicleState",
    "VehicleSummary",
    "async_is_public",
    "create_proxy_ssl_context",
    "normalize_bluetooth_url",
    "normalize_proxy_url",
]
