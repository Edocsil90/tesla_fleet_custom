"""Diagnostics without credentials, VINs or positions."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_CLIENT_ID
from homeassistant.core import HomeAssistant

from .const import CONF_BLUETOOTH_URL, CONF_PROXY_CA_CERT, CONF_PROXY_URL
from .coordinator import TeslaConfigEntry
from .security import SENSITIVE_KEYS, redact_sensitive_data

TO_REDACT = SENSITIVE_KEYS | {
    CONF_BLUETOOTH_URL,
    CONF_CLIENT_ID,
    CONF_PROXY_CA_CERT,
    CONF_PROXY_URL,
    "api_id",
    "heading",
    "latitude",
    "longitude",
    "name",
    "polling_disabled",
    "route_destination",
    "route_latitude",
    "route_longitude",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: TeslaConfigEntry
) -> dict[str, Any]:
    """Return redacted diagnostics for a config entry."""
    runtime = entry.runtime_data
    diagnostics = {
        "entry": {
            "version": entry.version,
            "data": dict(entry.data),
            "options": dict(entry.options),
        },
        "pin_configured": runtime.pin_guard.configured,
        # A list, because the VINs are the keys of the dictionary.
        "vehicles": [
            {
                "polling_enabled": coordinator.polling_enabled,
                "mqtt_active": coordinator.mqtt_active,
                "last_update_success": coordinator.last_update_success,
                "last_error": str(coordinator.last_exception)
                if coordinator.last_exception
                else None,
                "update_interval": str(coordinator.update_interval),
                "data": asdict(coordinator.data),
            }
            for coordinator in runtime.coordinators.values()
        ],
    }
    # The second pass catches secrets inside free text, such as error messages.
    redacted: dict[str, Any] = redact_sensitive_data(
        async_redact_data(diagnostics, TO_REDACT)
    )
    return redacted
