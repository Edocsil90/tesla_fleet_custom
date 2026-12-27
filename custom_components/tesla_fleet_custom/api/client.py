"""Asynchronous HTTP client for Tesla's APIs and the two command proxies.

Commands take one of three routes:

- directly to Tesla, for cars that still accept unsigned commands;
- TeslaBleHttpProxy, which signs them and sends them over Bluetooth. It needs
  no developer account and never sees a token;
- Tesla's own HTTP proxy, which signs them for a registered Fleet API app.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from enum import StrEnum
from ipaddress import ip_address
import json
import socket
import ssl
from typing import Any, Final
from urllib.parse import quote

import aiohttp
from yarl import URL

from ..security import get_logger, redact_sensitive_data
from .auth import CLIENT_ID_OWNER_API, TeslaAuth, read_limited
from .models import (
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
    VehicleSummary,
)

__all__ = [
    "CLIENT_ID_OWNER_API",
    "REGION_HOSTS",
    "Region",
    "TeslaFleetClient",
    "VehicleCommand",
    "async_is_public",
    "create_proxy_ssl_context",
    "normalize_bluetooth_url",
    "normalize_proxy_url",
]

_LOGGER = get_logger(__name__)

USER_AGENT: Final = "HomeAssistant-tesla_fleet_custom/2.0"
READ_TIMEOUT: Final = aiohttp.ClientTimeout(total=45)
COMMAND_TIMEOUT: Final = aiohttp.ClientTimeout(total=60)
MAX_RESPONSE_BYTES: Final = 4 * 1024 * 1024
DEFAULT_RETRY_AFTER: Final = 300
MAX_RETRY_AFTER: Final = 86400

VEHICLE_DATA_BLOCKS: Final = (
    "charge_state",
    "climate_state",
    "closures_state",
    "drive_state",
    "vehicle_config",
    "vehicle_state",
)

# Refusals that mean "the car is already in the state you asked for".
BENIGN_REASONS: Final = frozenset(
    {
        "already_set",
        "already_started",
        "already_open",
        "already_closed",
        "charging",
        "is_charging",
        "not_charging",
        "requested",
    }
)


class Region(StrEnum):
    """API that serves the account."""

    OWNER = "owner"
    EUROPE = "eu"
    NORTH_AMERICA = "na"


REGION_HOSTS: Final[dict[Region, str]] = {
    Region.OWNER: "https://owner-api.teslamotors.com",
    Region.EUROPE: "https://fleet-api.prd.eu.vn.cloud.tesla.com",
    Region.NORTH_AMERICA: "https://fleet-api.prd.na.vn.cloud.tesla.com",
}


class VehicleCommand(StrEnum):
    """The only commands this client will ever send."""

    ACTUATE_TRUNK = "actuate_trunk"
    AUTO_SEAT_CLIMATE = "remote_auto_seat_climate_request"
    AUTO_STEERING_WHEEL_HEAT = "remote_auto_steering_wheel_heat_climate_request"
    CABIN_OVERHEAT_PROTECTION = "set_cabin_overheat_protection"
    CHARGE_LIMIT = "set_charge_limit"
    CHARGE_PORT_CLOSE = "charge_port_door_close"
    CHARGE_PORT_OPEN = "charge_port_door_open"
    CHARGE_START = "charge_start"
    CHARGE_STOP = "charge_stop"
    CHARGING_AMPS = "set_charging_amps"
    CLIMATE_KEEPER = "set_climate_keeper_mode"
    CLIMATE_START = "auto_conditioning_start"
    CLIMATE_STOP = "auto_conditioning_stop"
    DOOR_LOCK = "door_lock"
    DOOR_UNLOCK = "door_unlock"
    FLASH_LIGHTS = "flash_lights"
    HONK_HORN = "honk_horn"
    HOMELINK = "trigger_homelink"
    PRECONDITIONING_MAX = "set_preconditioning_max"
    REMOTE_START = "remote_start_drive"
    SEAT_COOLER = "remote_seat_cooler_request"
    SEAT_HEATER = "remote_seat_heater_request"
    SENTRY_MODE = "set_sentry_mode"
    SET_TEMPERATURES = "set_temps"
    SOFTWARE_UPDATE = "schedule_software_update"
    STEERING_WHEEL_HEATER = "remote_steering_wheel_heater_request"
    STEERING_WHEEL_LEVEL = "remote_steering_wheel_heat_level_request"
    SUN_ROOF = "sun_roof_control"
    VALET_MODE = "set_valet_mode"
    WINDOW_CONTROL = "window_control"


# What TeslaBleHttpProxy 2.5 can send. Everything else goes to Tesla.
BLUETOOTH_COMMANDS: Final = frozenset(
    {
        VehicleCommand.ACTUATE_TRUNK,
        VehicleCommand.CHARGE_LIMIT,
        VehicleCommand.CHARGE_PORT_CLOSE,
        VehicleCommand.CHARGE_PORT_OPEN,
        VehicleCommand.CHARGE_START,
        VehicleCommand.CHARGE_STOP,
        VehicleCommand.CHARGING_AMPS,
        VehicleCommand.CLIMATE_START,
        VehicleCommand.CLIMATE_STOP,
        VehicleCommand.DOOR_LOCK,
        VehicleCommand.DOOR_UNLOCK,
        VehicleCommand.FLASH_LIGHTS,
        VehicleCommand.HONK_HORN,
        VehicleCommand.SENTRY_MODE,
        VehicleCommand.SET_TEMPERATURES,
    }
)


def _parse_base_url(value: str, schemes: tuple[str, ...]) -> URL:
    """Return the origin of a proxy URL or raise ValueError."""
    try:
        url = URL(value.strip())
        port = url.port
    except ValueError as err:
        raise ValueError("invalid URL") from err
    if (
        url.scheme not in schemes
        or not url.host
        or not port
        or url.user is not None
        or url.password is not None
        or url.query_string
        or url.fragment
        or url.path not in ("", "/")
    ):
        raise ValueError("invalid proxy URL")
    return url.origin()


def normalize_bluetooth_url(value: str) -> str:
    """Validate the URL of TeslaBleHttpProxy and return its base.

    HTTP is fine here, because no token is ever sent to it. The proxy has no
    login though, so a public address is refused. For names, see async_is_public.
    """
    url = _parse_base_url(value, ("http", "https"))
    try:
        address = ip_address(url.host or "")
    except ValueError:
        return str(url)
    if address.is_global:
        raise ValueError("public address")
    return str(url)


async def async_is_public(url: str) -> bool:
    """Return True if the host name in a URL belongs to a public address.

    A name that cannot be resolved here is not refused: Home Assistant finds
    names such as "proxy.local" in ways of its own, and the connection is
    checked next anyway.
    """
    parsed = URL(url)
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            parsed.host, parsed.port, type=socket.SOCK_STREAM
        )
    except OSError:
        return False
    # Many devices at home also have a public IPv6 address.
    return bool(infos) and all(ip_address(info[4][0]).is_global for info in infos)


def normalize_proxy_url(value: str) -> str:
    """Validate the URL of the Tesla HTTP Proxy and return its base.

    Only HTTPS is accepted, because every request carries the access token.
    """
    return str(_parse_base_url(value, ("https",)))


def create_proxy_ssl_context(ca_file: str) -> ssl.SSLContext:
    """Return a context that only trusts ca_file. Reads from disk.

    The certificate chain and the host name are still verified.
    """
    return ssl.create_default_context(cafile=ca_file)


def _error_text(payload: Any) -> str:
    """Return a short error text without sensitive data."""
    parts: list[str] = []
    if isinstance(payload, Mapping):
        for key in ("error", "error_description", "reason", "message"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                parts.append(value)
    message = "".join(c for c in " ".join(parts) if c.isprintable())
    return str(redact_sensitive_data(message))[:300]


class TeslaFleetClient:
    """Read vehicles and send commands for one account."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        auth: TeslaAuth,
        region: Region,
        *,
        proxy_url: str | None = None,
        proxy_ssl: ssl.SSLContext | None = None,
        proxy_reads: bool = False,
        bluetooth_url: str | None = None,
    ) -> None:
        """Initialize the client.

        proxy_url receives the commands, and the reads too with proxy_reads.
        proxy_ssl is only ever used for the proxy, never for Tesla's servers.
        bluetooth_url has priority for the commands TeslaBleHttpProxy supports.
        """
        self._session = session
        self.auth = auth
        self._region = region
        self._proxy_url = proxy_url
        self._proxy_ssl = proxy_ssl
        self._proxy_reads = proxy_reads and proxy_url is not None
        self._bluetooth_url = bluetooth_url
        self._location_allowed = True

    # --- Public API ----------------------------------------------------------

    async def async_list_vehicles(self) -> list[VehicleSummary]:
        """Return all cars of the account without waking them."""
        response = await self._async_request(
            "GET", "/api/1/products", via_proxy=self._proxy_reads
        )
        if not isinstance(response, list):
            raise TeslaConnectionError("unexpected product list")
        return [
            VehicleSummary.from_api(item)
            for item in response
            if isinstance(item, Mapping) and item.get("vin")
        ]

    async def async_get_vehicle(self, vehicle: VehicleSummary) -> VehicleSummary:
        """Return the connectivity of a car without waking it."""
        response = await self._async_request(
            "GET",
            f"/api/1/vehicles/{self._tag(vehicle, self._proxy_reads)}",
            via_proxy=self._proxy_reads,
        )
        summary = VehicleSummary.from_api(response)
        if summary.vin != vehicle.vin:
            raise TeslaConnectionError("answer for another vehicle")
        return summary

    async def async_get_vehicle_data(self, vehicle: VehicleSummary) -> dict[str, Any]:
        """Return the live data of a car that is online.

        This request keeps the car awake: check the state first.
        """
        path = f"/api/1/vehicles/{self._tag(vehicle, self._proxy_reads)}/vehicle_data"
        blocks = VEHICLE_DATA_BLOCKS
        if self._location_allowed:
            try:
                return await self._async_read_blocks(path, (*blocks, "location_data"))
            except TeslaForbiddenError:
                # Fleet API tokens without the vehicle_location scope.
                if self._region is Region.OWNER:
                    raise
                data = await self._async_read_blocks(path, blocks)
                self._location_allowed = False
                _LOGGER.warning(
                    "Tesla refuses the location: the token has no"
                    " vehicle_location scope. Continuing without it"
                )
                return data
        return await self._async_read_blocks(path, blocks)

    async def async_wake_up(self, vehicle: VehicleSummary) -> None:
        """Ask a car to wake up. It can take a minute to come online."""
        await self._async_request(
            "POST",
            f"/api/1/vehicles/{self._tag(vehicle, self._proxy_reads)}/wake_up",
            via_proxy=self._proxy_reads,
            json_body={},
        )

    async def async_command(
        self,
        vehicle: VehicleSummary,
        command: VehicleCommand,
        params: Mapping[str, Any] | None = None,
    ) -> None:
        """Send one command by the best route available.

        Commands are never repeated after a timeout, since the car may have
        carried them out already.
        """
        if self.uses_bluetooth(command):
            await self._async_bluetooth_command(vehicle, command, params)
            return
        via_proxy = self._proxy_url is not None
        path = (
            f"/api/1/vehicles/{self._tag(vehicle, via_proxy)}/command/{command.value}"
        )
        try:
            response = await self._async_request(
                "POST",
                path,
                via_proxy=via_proxy,
                json_body=dict(params or {}),
                client_timeout=COMMAND_TIMEOUT,
            )
        except TeslaForbiddenError as err:
            if self._region is Region.OWNER and not via_proxy:
                # Reads work with this token, so it is the car that insists on
                # signed commands.
                raise TeslaSigningRequiredError(str(err)) from err
            raise
        if not isinstance(response, Mapping) or not isinstance(
            response.get("result"), bool
        ):
            raise TeslaConnectionError("unexpected answer to a command")
        if response["result"]:
            return
        reason = _error_text(response) or "unknown reason"
        if reason in BENIGN_REASONS:
            _LOGGER.debug("Command %s not needed: %s", command, reason)
            return
        raise TeslaCommandError(reason)

    def uses_bluetooth(self, command: VehicleCommand) -> bool:
        """Return True if a command goes over Bluetooth.

        TeslaBleHttpProxy wakes the car up by itself.
        """
        return self._bluetooth_url is not None and command in BLUETOOTH_COMMANDS

    async def _async_bluetooth_command(
        self,
        vehicle: VehicleSummary,
        command: VehicleCommand,
        params: Mapping[str, Any] | None,
    ) -> None:
        """Send a command to TeslaBleHttpProxy and wait for the result."""
        tag = quote(vehicle.vin, safe="")
        status, _, payload = await self._async_send(
            "POST",
            f"{self._bluetooth_url}/api/1/vehicles/{tag}/command/{command.value}",
            True,
            {},
            json_body=dict(params or {}),
            params={"wait": "true"},
            client_timeout=COMMAND_TIMEOUT,
        )
        response = payload.get("response") if isinstance(payload, Mapping) else None
        # Failures come as HTTP 503 with a normal body.
        if not isinstance(response, Mapping) or not isinstance(
            response.get("result"), bool
        ):
            raise TeslaConnectionError(f"Bluetooth proxy answered HTTP {status}")
        if not response["result"]:
            raise TeslaCommandError(
                f"Bluetooth: {_error_text(response) or 'unknown reason'}"
            )

    async def async_check_bluetooth(self) -> None:
        """Check that TeslaBleHttpProxy answers. This does not contact the car."""
        if self._bluetooth_url is None:
            return
        status, _, _ = await self._async_send(
            "GET", f"{self._bluetooth_url}/api/proxy/1/version", True, {}
        )
        if status != 200:
            raise TeslaConnectionError(f"Bluetooth proxy answered HTTP {status}")

    async def async_check_proxy(self) -> None:
        """Check that the proxy answers over a trusted TLS connection."""
        if self._proxy_url is None:
            return
        await self._async_send("GET", f"{self._proxy_url}/", self._proxy_ssl_arg(), {})

    # --- Internals -----------------------------------------------------------

    def _tag(self, vehicle: VehicleSummary, via_proxy: bool) -> str:
        """Return how a car is addressed: the Owner API wants its own ID."""
        if self._region is Region.OWNER and not via_proxy:
            return quote(vehicle.api_id, safe="")
        return quote(vehicle.vin, safe="")

    def _proxy_ssl_arg(self) -> ssl.SSLContext | bool:
        return self._proxy_ssl if self._proxy_ssl is not None else True

    async def _async_read_blocks(
        self, path: str, blocks: tuple[str, ...]
    ) -> dict[str, Any]:
        response = await self._async_request(
            "GET",
            path,
            via_proxy=self._proxy_reads,
            params={"endpoints": ";".join(blocks)},
        )
        if not isinstance(response, dict):
            raise TeslaConnectionError("unexpected vehicle_data structure")
        return response

    async def _async_request(
        self,
        method: str,
        path: str,
        *,
        via_proxy: bool,
        json_body: dict[str, Any] | None = None,
        params: Mapping[str, str] | None = None,
        client_timeout: aiohttp.ClientTimeout = READ_TIMEOUT,
    ) -> Any:
        """Send an authorized request and return the "response" member."""
        if via_proxy and self._proxy_url is not None:
            base, ssl_arg = self._proxy_url, self._proxy_ssl_arg()
        else:
            base, ssl_arg = REGION_HOSTS[self._region], True

        refreshed = switched = False
        while True:
            token = await self.auth.async_get_access_token()
            if self._region is Region.OWNER and not via_proxy:
                ssl_arg = await self.auth.async_api_ssl()
            status, headers, payload = await self._async_send(
                method,
                f"{base}{path}",
                ssl_arg,
                {"Authorization": f"Bearer {token}"},
                json_body=json_body,
                params=params,
                client_timeout=client_timeout,
            )
            if status == 401 and not refreshed:
                refreshed = True
                await self.auth.async_refresh(rejected_token=token)
                continue
            if (
                status == 403
                # A refused command says nothing about the token. Renewing it in
                # another way could break reads that work.
                and method == "GET"
                and not switched
                and not via_proxy
                and self._is_wrong_token_kind(payload)
            ):
                switched = True
                if await self.auth.async_switch_tls_profile(token):
                    continue
            return self._unwrap(status, headers, payload)

    def _is_wrong_token_kind(self, payload: Any) -> bool:
        """Return True if the Owner API got a token made for the Fleet API."""
        if self._region is not Region.OWNER:
            return False
        message = _error_text(payload).lower()
        return "fleet-api" in message and "command protocol" not in message

    async def _async_send(
        self,
        method: str,
        url: str,
        ssl_arg: ssl.SSLContext | bool,
        headers: Mapping[str, str],
        *,
        json_body: dict[str, Any] | None = None,
        params: Mapping[str, str] | None = None,
        client_timeout: aiohttp.ClientTimeout = READ_TIMEOUT,
    ) -> tuple[int, Mapping[str, str], Any]:
        """Send one request and return status, headers and parsed body."""
        try:
            async with self._session.request(
                method,
                url,
                headers={
                    "Accept": "application/json",
                    "User-Agent": USER_AGENT,
                    **headers,
                },
                json=json_body,
                params=params,
                ssl=ssl_arg,
                timeout=client_timeout,
                # A redirect could send the access token to another host.
                allow_redirects=False,
            ) as response:
                body = await read_limited(response, MAX_RESPONSE_BYTES)
                status, response_headers = response.status, response.headers
        except (aiohttp.ClientSSLError, ssl.SSLError) as err:
            raise TeslaCertificateError(
                f"TLS connection failed ({type(err).__name__})"
            ) from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise TeslaConnectionError(
                f"request failed ({type(err).__name__})"
            ) from err
        try:
            payload = json.loads(body) if body else None
        except (ValueError, RecursionError):
            payload = None
        return status, response_headers, payload

    @staticmethod
    def _unwrap(status: int, headers: Mapping[str, str], payload: Any) -> Any:
        """Return the "response" member or raise the matching error."""
        if 200 <= status < 300:
            if not isinstance(payload, Mapping) or "response" not in payload:
                raise TeslaConnectionError("answer without a response member")
            return payload["response"]

        message = f"HTTP {status} {_error_text(payload)}".strip()
        lowered = message.lower()
        if status == 401:
            raise TeslaAuthError(message)
        if status in (403, 422) and "command protocol" in lowered:
            raise TeslaSigningRequiredError(message)
        if status in (402, 403):
            raise TeslaForbiddenError(message)
        if status == 408:
            raise TeslaVehicleUnavailableError(message)
        if status in (412, 421):
            raise TeslaRegionError(message)
        if status == 429:
            raise TeslaRateLimitError(_retry_after(headers))
        if status >= 500:
            raise TeslaConnectionError(message)
        raise TeslaApiError(message)


def _retry_after(headers: Mapping[str, str]) -> int:
    """Return a sane number of seconds from the Retry-After header."""
    value = headers.get("Retry-After", "")
    if value.isascii() and value.isdigit() and len(value) < 10:
        return max(1, min(int(value), MAX_RETRY_AFTER))
    return DEFAULT_RETRY_AFTER
