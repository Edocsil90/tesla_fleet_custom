"""A fake Tesla that answers over real HTTP."""

from __future__ import annotations

import base64
from collections.abc import AsyncGenerator, Generator
from copy import deepcopy
import json
import time
from typing import Any
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tesla_fleet_custom.api import client as client_module
from custom_components.tesla_fleet_custom.const import DOMAIN
from custom_components.tesla_fleet_custom.security import create_pin_hash
from homeassistant.core import HomeAssistant

VIN = "LRW3E7FS0RC123456"
API_ID = "1492931234567890"
PIN = "4821"
LATITUDE = 38.722252
LONGITUDE = -9.139337

VEHICLE_DATA: dict[str, Any] = {
    "charge_state": {
        "battery_level": 71,
        "usable_battery_level": 70,
        "battery_range": 200.0,
        "est_battery_range": 180.0,
        "charge_limit_soc": 80,
        "charging_state": "Disconnected",
        "charger_power": 0,
        "charge_port_door_open": False,
        "charge_port_latch": "Disengaged",
        "minutes_to_full_charge": 0,
        "charge_limit_soc_min": 50,
        "charge_limit_soc_max": 100,
        "charge_current_request": 16,
        "charge_current_request_max": 16,
        "scheduled_charging_mode": "StartAt",
        "scheduled_charging_start_time": 1798333200,
    },
    "climate_state": {
        "inside_temp": 21.4,
        "outside_temp": 13.0,
        "driver_temp_setting": 20.5,
        "passenger_temp_setting": 20.5,
        "is_climate_on": False,
        "climate_keeper_mode": "off",
        "defrost_mode": 0,
        "steering_wheel_heater": False,
        "steering_wheel_heat_level": 0,
        "auto_steering_wheel_heat": False,
        "cabin_overheat_protection": "FanOnly",
        "seat_heater_left": 0,
        "seat_heater_right": 2,
        "seat_heater_rear_left": 0,
        "seat_heater_rear_center": 0,
        "seat_heater_rear_right": 0,
        "seat_heater_third_row_left": 0,
        "seat_heater_third_row_right": 0,
        "seat_fan_front_left": 0,
        "seat_fan_front_right": 0,
        "auto_seat_climate_left": True,
        "auto_seat_climate_right": False,
    },
    "drive_state": {
        "shift_state": None,
        "speed": None,
        "power": 0,
        "heading": 90,
        "latitude": LATITUDE,
        "longitude": LONGITUDE,
    },
    "vehicle_state": {
        "locked": True,
        "sentry_mode": False,
        "valet_mode": False,
        "is_user_present": False,
        "odometer": 10000.0,
        "car_version": "2026.44.3 abcdef",
        "df": 0,
        "dr": 0,
        "pf": 0,
        "pr": 0,
        "ft": 0,
        "rt": 0,
        "fd_window": 0,
        "fp_window": 0,
        "rd_window": 0,
        "rp_window": 0,
        "tpms_pressure_fl": 2.9,
        "homelink_nearby": True,
        "sun_roof_state": "closed",
        "software_update": {
            "status": "available",
            "version": "2026.48.1",
            "install_perc": 1,
        },
    },
    "vehicle_config": {
        "car_type": "models",
        "plg": True,
        "rear_seat_heaters": 1,
        "third_row_seats": "FuturisFoldFlat",
        "has_seat_cooling": True,
        "sun_roof_installed": 1,
    },
}


def make_jwt(number: int, lifetime: int = 28800) -> str:
    """Build a token that looks like one of Tesla's."""

    def part(data: dict[str, Any]) -> str:
        raw = base64.urlsafe_b64encode(json.dumps(data).encode())
        return raw.rstrip(b"=").decode()

    claims = {"exp": int(time.time()) + lifetime, "n": number}
    return f"{part({'alg': 'RS256'})}.{part(claims)}.signature{number}"


class FakeTesla:
    """Token endpoint, vehicle endpoints and command endpoint."""

    def __init__(self) -> None:
        self.state = "online"
        self.data = deepcopy(VEHICLE_DATA)
        self.refresh_token = "initial-refresh-token"
        self.access_token = make_jwt(0)
        self.refreshes: list[dict[str, str]] = []
        self.calls: list[str] = []
        self.commands: list[tuple[str, dict[str, Any]]] = []
        self.command_result: dict[str, Any] = {"result": True, "reason": ""}
        self.reject_next: list[tuple[int, dict[str, Any], dict[str, str]]] = []
        self.wakes = True
        self.vin = VIN
        self.tag = API_ID
        self.server: TestServer | None = None

    @property
    def url(self) -> str:
        assert self.server is not None
        return str(self.server.make_url("")).rstrip("/")

    def count(self, call: str) -> int:
        return self.calls.count(call)

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_post("/token", self._token)
        app.router.add_get("/api/1/products", self._products)
        app.router.add_get("/api/1/vehicles/{tag}", self._vehicle)
        app.router.add_get("/api/1/vehicles/{tag}/vehicle_data", self._vehicle_data)
        app.router.add_post("/api/1/vehicles/{tag}/wake_up", self._wake_up)
        app.router.add_post("/api/1/vehicles/{tag}/command/{command}", self._command)
        return app

    def _summary(self) -> dict[str, Any]:
        return {
            "id": int(API_ID),
            "id_s": API_ID,
            "vin": self.vin,
            "display_name": "Relâmpago",
            "state": self.state,
        }

    async def _token(self, request: web.Request) -> web.Response:
        form = dict(await request.post())
        self.refreshes.append(form)
        if form["refresh_token"] != self.refresh_token:
            return web.json_response({"error": "login_required"}, status=401)
        number = len(self.refreshes)
        self.refresh_token = f"rotated-refresh-token-{number}"
        self.access_token = make_jwt(number)
        return web.json_response(
            {
                "access_token": self.access_token,
                "refresh_token": self.refresh_token,
                "expires_in": 28800,
                "token_type": "Bearer",
            }
        )

    def _refuse(self, request: web.Request) -> web.Response | None:
        if self.reject_next:
            status, body, headers = self.reject_next.pop(0)
            return web.json_response(body, status=status, headers=headers)
        if request.headers.get("Authorization") != f"Bearer {self.access_token}":
            return web.json_response({"error": "invalid bearer token"}, status=401)
        return None

    async def _products(self, request: web.Request) -> web.Response:
        self.calls.append("products")
        products = [self._summary(), {"energy_site_id": 1, "resource_type": "battery"}]
        return self._refuse(request) or web.json_response({"response": products})

    async def _vehicle(self, request: web.Request) -> web.Response:
        self.calls.append("vehicle")
        assert request.match_info["tag"] == self.tag
        return self._refuse(request) or web.json_response({"response": self._summary()})

    async def _vehicle_data(self, request: web.Request) -> web.Response:
        self.calls.append("vehicle_data")
        assert "location_data" in request.query["endpoints"].split(";")
        if self.state != "online":
            return web.json_response({"error": "vehicle unavailable"}, status=408)
        return self._refuse(request) or web.json_response({"response": self.data})

    async def _wake_up(self, request: web.Request) -> web.Response:
        self.calls.append("wake_up")
        if self.wakes:
            self.state = "online"
        return self._refuse(request) or web.json_response({"response": self._summary()})

    async def _command(self, request: web.Request) -> web.Response:
        command = request.match_info["command"]
        self.commands.append((command, await request.json()))
        return self._refuse(request) or web.json_response(
            {"response": self.command_result}
        )


@pytest.fixture(autouse=True)
def _custom_integrations(enable_custom_integrations: None) -> None:
    """Load the integration from this repository."""


@pytest.fixture
async def tesla(socket_enabled: None) -> AsyncGenerator[FakeTesla]:
    """Start the fake and point the integration at it."""
    fake = FakeTesla()
    fake.server = TestServer(fake.app())
    await fake.server.start_server()
    auth = "custom_components.tesla_fleet_custom.api.auth"
    with (
        patch.dict(
            client_module.REGION_HOSTS, dict.fromkeys(client_module.Region, fake.url)
        ),
        patch(f"{auth}.TOKEN_URL_OWNER_API", f"{fake.url}/token"),
        patch(f"{auth}.TOKEN_URL_FLEET_API", f"{fake.url}/token"),
    ):
        yield fake
    await fake.server.close()


@pytest.fixture(autouse=True)
def _fast_wake() -> Generator[None]:
    """Do not wait between two looks at a car that wakes up."""
    with patch(
        "custom_components.tesla_fleet_custom.coordinator.WAKE_POLL_INTERVAL", 0
    ):
        yield


def make_entry(tesla: FakeTesla, **options: Any) -> MockConfigEntry:
    """Return an entry with valid tokens and a PIN."""
    salt, pin_hash = create_pin_hash(PIN)
    return MockConfigEntry(
        domain=DOMAIN,
        title="Tesla",
        unique_id="account",
        data={
            "region": "owner",
            "client_id": "ownerapi",
            "proxy_url": None,
            "proxy_ca_cert": None,
            "proxy_reads": False,
            "refresh_token": tesla.refresh_token,
            "access_token": tesla.access_token,
            "expires_at": time.time() + 28800,
            "tls_profile": "tls12",
            "vins": [VIN],
        },
        options={"pin_salt": salt, "pin_hash": pin_hash, **options},
    )


@pytest.fixture
async def entry(hass: HomeAssistant, tesla: FakeTesla) -> MockConfigEntry:
    """Set up the integration."""
    config_entry = make_entry(tesla)
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry
