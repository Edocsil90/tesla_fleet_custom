"""Config, reauth, reconfigure and options flows, and the proxy."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from ipaddress import IPv4Address
from pathlib import Path
import ssl
from typing import Any
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestServer
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tesla_fleet_custom.api import client as client_module
from custom_components.tesla_fleet_custom.api.client import TeslaFleetClient
from custom_components.tesla_fleet_custom.api.models import TeslaApiError
from custom_components.tesla_fleet_custom.const import DOMAIN
from custom_components.tesla_fleet_custom.security import hash_pin
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError

from .conftest import VIN, FakeTesla, make_entry, make_jwt


async def start(hass: HomeAssistant, step: str = "owner") -> str:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": step}
    )
    assert result["type"] is FlowResultType.FORM
    assert not result["errors"]
    return result["flow_id"]


def tokens(tesla: FakeTesla, **changes: Any) -> dict[str, Any]:
    return {"refresh_token": f"  {tesla.refresh_token}\n", **changes}


def form(tesla: FakeTesla, **changes: Any) -> dict[str, Any]:
    return {
        **tokens(tesla),
        "region": "owner",
        "client_id": "ownerapi",
        "proxy_reads": False,
        **changes,
    }


async def test_user_flow(hass: HomeAssistant, tesla: FakeTesla) -> None:
    flow_id = await start(hass)
    result = await hass.config_entries.flow.async_configure(
        flow_id, tokens(tesla, access_token=tesla.access_token)
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["vins"] == [VIN]
    assert result["data"]["refresh_token"] == "rotated-refresh-token-1"
    assert result["data"]["region"] == "owner"
    assert result["data"]["client_id"] == "ownerapi"
    assert result["data"]["tls_profile"] == "tls12"
    assert VIN not in result["title"]
    assert VIN not in str(result["result"].unique_id)

    # The same car cannot be added twice.
    result = await hass.config_entries.flow.async_configure(
        await start(hass), tokens(tesla)
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_retry_continues_with_the_rotated_token(
    hass: HomeAssistant, tesla: FakeTesla
) -> None:
    flow_id = await start(hass)
    data = tokens(tesla)
    tesla.reject_next = [(502, {}, {})]
    result = await hass.config_entries.flow.async_configure(flow_id, data)
    assert result["errors"] == {"base": "cannot_connect"}
    # The pasted refresh token has been used up, but the same form works.
    result = await hass.config_entries.flow.async_configure(flow_id, data)
    assert result["type"] is FlowResultType.CREATE_ENTRY


@pytest.mark.parametrize(
    ("changes", "status", "errors"),
    [
        ({"refresh_token": "wrong"}, None, {"base": "invalid_auth"}),
        (
            {"region": "eu", "client_id": "ownerapi"},
            403,
            {"base": "fleet_needs_client_id"},
        ),
        ({"region": "eu", "client_id": "abc-123"}, 412, {"base": "region_refused"}),
        ({}, 429, {"base": "rate_limited"}),
        ({"proxy_url": "http://x:4443"}, None, {"proxy_url": "invalid_proxy_url"}),
        (
            {"proxy_url": "https://127.0.0.1:1"},
            None,
            {"proxy_url": "proxy_unreachable"},
        ),
        (
            {"proxy_url": "https://127.0.0.1:1", "proxy_ca_cert": "/does/not/exist"},
            None,
            {"proxy_ca_cert": "invalid_ca_cert"},
        ),
    ],
)
async def test_user_flow_errors(
    hass: HomeAssistant,
    tesla: FakeTesla,
    changes: dict[str, Any],
    status: int | None,
    errors: dict[str, str],
) -> None:
    if status:
        tesla.reject_next = [(status, {"error": "no"}, {})]
    data = form(tesla, **{"region": "eu", "client_id": "abc-123", **changes})
    result = await hass.config_entries.flow.async_configure(
        await start(hass, "fleet"), data
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == errors


async def test_owner_api_refuses(hass: HomeAssistant, tesla: FakeTesla) -> None:
    tesla.reject_next = [(403, {"error": "no"}, {})]
    result = await hass.config_entries.flow.async_configure(
        await start(hass), tokens(tesla)
    )
    assert result["errors"] == {"base": "owner_api_refused"}


async def test_fleet_flow(hass: HomeAssistant, tesla: FakeTesla) -> None:
    tesla.tag = VIN
    result = await hass.config_entries.flow.async_configure(
        await start(hass, "fleet"), form(tesla, region="na", client_id="abc-123")
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["region"] == "na"
    assert result["data"]["tls_profile"] == "default"
    assert tesla.refreshes[0]["client_id"] == "abc-123"


async def test_reauth(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"refresh_token": tesla.refresh_token}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.data["refresh_token"] == tesla.refresh_token

    tesla.vin = "5YJ3E1EA7KF000000"
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"refresh_token": tesla.refresh_token}
    )
    assert result["reason"] == "wrong_account"


async def test_options(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    base = {
        "scan_interval": 900,
        "active_interval": 120,
        "sleep_window": 0,
        "wake_on_start": False,
        "remove_pin": False,
        "mqtt_enabled": False,
        "mqtt_prefix": "teslamate/account_0/",
        "mqtt_car_id": 0,
    }

    async def submit(**changes: Any) -> Any:
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {**base, **changes}
        )
        await hass.async_block_till_done()
        return result

    old_hash = entry.options["pin_hash"]
    runtime = entry.runtime_data
    assert (await submit())["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["pin_hash"] == old_hash
    assert entry.options["mqtt_prefix"] == "teslamate/account_0"
    assert isinstance(entry.options["scan_interval"], int)
    assert entry.runtime_data is not runtime

    assert (await submit(pin="12a4"))["errors"] == {"pin": "invalid_pin"}
    assert (await submit(pin="1234", remove_pin=True))["errors"] == {
        "remove_pin": "pin_conflict"
    }
    assert (await submit(mqtt_prefix="a/#"))["errors"] == {
        "mqtt_prefix": "invalid_prefix"
    }

    await submit(pin="975310")
    assert "975310" not in str(entry.options)
    assert entry.options["pin_hash"] == hash_pin("975310", entry.options["pin_salt"])
    await submit(remove_pin=True)
    assert "pin_hash" not in entry.options


# --- Proxy --------------------------------------------------------------------


class Proxy:
    """Stands in for tesla-http-proxy, with a self-signed certificate."""

    def __init__(self, port: int, ca_file: Path) -> None:
        self.url = f"https://127.0.0.1:{port}"
        self.ca_file = str(ca_file)
        self.requests: list[tuple[str, str]] = []


@pytest.fixture
async def proxy(socket_enabled: None, tmp_path: Path) -> AsyncGenerator[Proxy]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(IPv4Address("127.0.0.1"))]),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    ca_file = tmp_path / "proxy.pem"
    key_file = tmp_path / "proxy.key"
    ca_file.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(ca_file, key_file)

    async def handler(request: web.Request) -> web.Response:
        fake.requests.append((request.method, request.path))
        return web.json_response({"response": {"result": True, "reason": ""}})

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", handler)
    server = TestServer(app, host="127.0.0.1", scheme="https")
    await server.start_server(ssl=context)
    assert server.port is not None
    fake = Proxy(server.port, ca_file)
    yield fake
    await server.close()


async def test_commands_go_through_the_proxy(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry, proxy: Proxy
) -> None:
    """Reconfigure the entry, keep the tokens, send a signed command by VIN."""

    async def reconfigure(**changes: Any) -> Any:
        result = await entry.start_reconfigure_flow(hass)
        data = form(tesla, proxy_url=proxy.url, **changes)
        del data["refresh_token"]
        result = await hass.config_entries.flow.async_configure(result["flow_id"], data)
        await hass.async_block_till_done()
        return result

    # Not trusted without its certificate. The server side of the refused
    # handshake reports a reset connection, which is expected here.
    hass.loop.set_exception_handler(lambda loop, context: None)
    assert (await reconfigure())["errors"] == {"proxy_url": "proxy_certificate"}
    # Other client, other tokens.
    result = await reconfigure(proxy_ca_cert=proxy.ca_file, client_id="abc")
    assert result["errors"] == {"refresh_token": "token_needed_for_client_id"}

    result = await reconfigure(proxy_ca_cert=proxy.ca_file)
    assert result["reason"] == "reconfigure_successful"
    assert tesla.refreshes == []

    proxy.requests.clear()
    await entry.runtime_data.coordinators[VIN].async_send_command(
        client_module.VehicleCommand.FLASH_LIGHTS
    )
    assert proxy.requests == [("POST", f"/api/1/vehicles/{VIN}/command/flash_lights")]
    assert tesla.commands == []


# --- Bluetooth ----------------------------------------------------------------


class Bluetooth:
    """Stands in for TeslaBleHttpProxy 2.5."""

    def __init__(self) -> None:
        self.requests: list[tuple[str, dict[str, str], Any]] = []
        self.headers: list[str] = []
        self.error = ""
        self.url = ""

    async def version(self, request: web.Request) -> web.Response:
        return web.json_response({"response": {"version": "2.5.0"}})

    async def command(self, request: web.Request) -> web.Response:
        self.headers.extend(request.headers)
        self.requests.append((request.path, dict(request.query), await request.json()))
        return web.json_response(
            {"response": {"result": not self.error, "reason": self.error, "vin": VIN}},
            status=503 if self.error else 200,
        )


@pytest.fixture
async def bluetooth(socket_enabled: None) -> AsyncGenerator[Bluetooth]:
    fake = Bluetooth()
    app = web.Application()
    app.router.add_get("/api/proxy/1/version", fake.version)
    app.router.add_post("/api/1/vehicles/{vin}/command/{command}", fake.command)
    server = TestServer(app)
    await server.start_server()
    fake.url = str(server.make_url("")).rstrip("/")
    yield fake
    await server.close()


async def test_bluetooth(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry, bluetooth: Bluetooth
) -> None:
    base = {
        "scan_interval": 600,
        "active_interval": 300,
        "sleep_window": 1260,
        "wake_on_start": False,
        "remove_pin": False,
        "mqtt_enabled": False,
        "mqtt_prefix": "teslamate",
        "mqtt_car_id": 0,
    }

    async def submit(url: str) -> Any:
        result = await hass.config_entries.options.async_init(entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {**base, "bluetooth_url": url}
        )
        await hass.async_block_till_done()
        return result

    field = "bluetooth_url"
    for url in ("http://8.8.8.8:8080", "ftp://x", "http://x:8080/path"):
        assert (await submit(url))["errors"] == {field: "invalid_bluetooth_url"}
    with patch.object(
        hass.loop,
        "getaddrinfo",
        return_value=[(2, 1, 6, "", ("8.8.8.8", 8080))],
    ):
        # Public addresses hidden behind a name or another notation.
        for url in ("http://proxy.example.com:8080", "http://134744072:8080"):
            assert (await submit(url))["errors"] == {field: "invalid_bluetooth_url"}
    result = await submit("http://127.0.0.1:1")
    assert result["errors"] == {field: "bluetooth_unreachable"}
    result = await submit(f"{bluetooth.url}/")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[field] == bluetooth.url

    # The proxy wakes the car up itself, so Tesla is not involved at all.
    tesla.state = "asleep"
    calls = len(tesla.calls)
    coordinator = entry.runtime_data.coordinators[VIN]
    command = client_module.VehicleCommand
    await coordinator.async_send_command(command.CHARGE_LIMIT, {"percent": 80})
    assert bluetooth.requests == [
        (
            f"/api/1/vehicles/{VIN}/command/set_charge_limit",
            {"wait": "true"},
            {"percent": 80},
        )
    ]
    assert "Authorization" not in bluetooth.headers
    assert tesla.commands == []
    assert len(tesla.calls) == calls

    # Errors reach the user.
    bluetooth.error = "vehicle not in range"
    with pytest.raises(HomeAssistantError) as error:
        await coordinator.async_send_command(command.HONK_HORN)
    assert error.value.translation_key == "command_refused"
    assert "not in range" in str(error.value.translation_placeholders)

    # Not supported over Bluetooth: straight to Tesla.
    await coordinator.async_send_command(command.VALET_MODE, {"on": True})
    assert [name for name, _ in tesla.commands] == ["set_valet_mode"]

    # Leaving the field empty removes the proxy.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(result["flow_id"], base)
    assert field not in entry.options


def test_bluetooth_commands_exist_in_the_proxy() -> None:
    """The names must match those of TeslaBleHttpProxy 2.5."""
    assert {str(command) for command in client_module.BLUETOOTH_COMMANDS} == {
        "actuate_trunk",
        "auto_conditioning_start",
        "auto_conditioning_stop",
        "charge_port_door_close",
        "charge_port_door_open",
        "charge_start",
        "charge_stop",
        "door_lock",
        "door_unlock",
        "flash_lights",
        "honk_horn",
        "set_charge_limit",
        "set_charging_amps",
        "set_sentry_mode",
        "set_temps",
    }


# --- Client -------------------------------------------------------------------


async def test_redirects_are_not_followed(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    client: TeslaFleetClient = entry.runtime_data.client
    tesla.reject_next = [(302, {}, {"Location": f"{tesla.url}/api/1/products"})]
    with pytest.raises(TeslaApiError):
        await client.async_list_vehicles()


async def test_huge_answers_are_refused(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    client: TeslaFleetClient = entry.runtime_data.client
    with (
        patch.object(client_module, "MAX_RESPONSE_BYTES", 50),
        pytest.raises(TeslaApiError, match="too large"),
    ):
        await client.async_list_vehicles()


async def test_fleet_api_uses_vin_and_own_client(
    hass: HomeAssistant, tesla: FakeTesla
) -> None:
    entry = make_entry(tesla)
    entry.add_to_hass(hass)
    tesla.access_token = make_jwt(5)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "region": "eu", "client_id": "abc-123"}
    )
    tesla.tag = VIN
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert tesla.refreshes[0]["client_id"] == "abc-123"
    assert "scope" not in tesla.refreshes[0]
