"""Redaction, PIN and model validation."""

from __future__ import annotations

import logging

import pytest

from custom_components.tesla_fleet_custom.api import normalize_proxy_url
from custom_components.tesla_fleet_custom.api.models import (
    ChargeData,
    DriveData,
    VehicleSnapshot,
    VehicleState,
    VehicleSummary,
)
from custom_components.tesla_fleet_custom.security import (
    MAX_PIN_ATTEMPTS,
    REDACTED,
    PinGuard,
    create_pin_hash,
    get_logger,
    redact_sensitive_data,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from .conftest import LATITUDE, LONGITUDE, PIN, VIN, make_jwt


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        (f"Authorization: Bearer {make_jwt(1)}", make_jwt(1)),
        (f"token is {make_jwt(1)} ok", "signature1"),
        ('{"refresh_token": "plain-secret"}', "plain-secret"),
        ("refresh_token=plain-secret&x=1", "plain-secret"),
        ("got qts-0123456789abcdef0123456789abcdef", "0123456789abcdef"),
        ("got EU_0123456789abcdef0123456789abcdef", "0123456789abcdef"),
        (f"GET /api/1/vehicles/{VIN}/vehicle_data", VIN),
        (f"entity {VIN}_battery_level", VIN),
        (f"'latitude': {LATITUDE}, 'longitude': {LONGITUDE}", "38.72"),
        (f"active_route_latitude={LATITUDE}", "38.72"),
        (f"at {LATITUDE}, {LONGITUDE}", "9.139"),
        ("pin: 4821", "4821"),
    ],
)
def test_redacts_text(text: str, secret: str) -> None:
    result = redact_sensitive_data(text)
    assert secret not in result
    assert REDACTED in result


def test_keeps_harmless_text() -> None:
    text = "HTTP 503: upstream error, battery at 71 %, retry in 300 s"
    assert redact_sensitive_data(text) == text


def test_redacts_structures() -> None:
    data = {
        "vin": VIN,
        VIN: 1,
        "nested": [{"native_latitude": 1.5, "speed": 10}],
        "empty": None,
    }
    assert redact_sensitive_data(data) == {
        "vin": REDACTED,
        REDACTED: 1,
        "nested": [{"native_latitude": REDACTED, "speed": 10}],
        "empty": None,
    }


def test_log_filter_covers_arguments_and_tracebacks(
    caplog: pytest.LogCaptureFixture,
) -> None:
    logger = get_logger("custom_components.tesla_fleet_custom.test")
    with caplog.at_level(logging.DEBUG, logger=logger.name):
        logger.debug("car %s", VIN)
        try:
            raise ValueError(f"failed for {VIN}")
        except ValueError:
            logger.exception("oops %s", {"access_token": "abc"})
    assert VIN not in caplog.text
    assert "abc" not in caplog.text
    assert "ValueError" in caplog.text


async def test_pin_guard(hass: HomeAssistant) -> None:
    salt, pin_hash = create_pin_hash(PIN)
    guard = PinGuard(hass, salt, pin_hash)
    await guard.async_require(PIN)

    with pytest.raises(ServiceValidationError) as error:
        await guard.async_require(None)
    assert error.value.translation_key == "pin_required"

    for _ in range(MAX_PIN_ATTEMPTS):
        with pytest.raises(ServiceValidationError) as error:
            await guard.async_require("0000")
        assert error.value.translation_key == "pin_invalid"
    # Even the right PIN is refused now.
    with pytest.raises(ServiceValidationError) as error:
        await guard.async_require(PIN)
    assert error.value.translation_key == "pin_locked_out"


async def test_every_lockout_is_longer(hass: HomeAssistant) -> None:
    """Otherwise all PINs with 4 digits could be tried within a week."""
    salt, pin_hash = create_pin_hash(PIN)
    guard = PinGuard(hass, salt, pin_hash)

    async def lockout() -> int:
        for _ in range(MAX_PIN_ATTEMPTS):
            with pytest.raises(ServiceValidationError):
                await guard.async_require("0000")
        with pytest.raises(ServiceValidationError) as error:
            await guard.async_require(PIN)
        assert error.value.translation_placeholders is not None
        guard._locked_until = 0.0  # The time has passed.
        return round(int(error.value.translation_placeholders["seconds"]) / 60)

    assert [await lockout() for _ in range(6)] == [5, 10, 20, 40, 60, 60]
    # The right PIN starts over.
    await guard.async_require(PIN)
    assert await lockout() == 5


async def test_no_pin_means_blocked(hass: HomeAssistant) -> None:
    with pytest.raises(ServiceValidationError) as error:
        await PinGuard(hass, None, None).async_require("1234")
    assert error.value.translation_key == "pin_not_configured"


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:4443",
        "https://user:pw@localhost:4443",
        "https://localhost:4443/path",
        "https://localhost:4443?x=1",
        "https://localhost:99999",
        "ftp://localhost",
        "localhost:4443",
        "https://",
        "",
    ],
)
def test_rejects_proxy_urls(url: str) -> None:
    with pytest.raises(ValueError):
        normalize_proxy_url(url)


def test_accepts_proxy_url() -> None:
    assert normalize_proxy_url(" https://localhost:4443/ ") == "https://localhost:4443"
    assert normalize_proxy_url("https://[::1]:4443") == "https://[::1]:4443"


def test_invalid_values_keep_the_previous_state() -> None:
    charge = ChargeData().merged_with_api({"battery_level": 71, "battery_range": 100})
    assert charge.rated_range == pytest.approx(160.9344)
    for bad in (
        101,
        -1,
        "x",
        True,
        [],
        {},
        float("nan"),
        float("inf"),
        10**400,
    ):
        assert charge.merged_with_api({"battery_level": bad}).battery_level == 71
    assert charge.merged_with_api({"battery_level": None}).battery_level is None
    assert charge.merged_with_api({}).battery_level == 71


def test_route_disappears() -> None:
    drive = DriveData().merged_with_api(
        {"active_route_latitude": 40.0, "active_route_longitude": -8.0, "latitude": 1.0}
    )
    assert drive.route_latitude == 40.0
    drive = drive.merged_with_api({"power": 0})
    assert drive.route_latitude is None
    assert drive.latitude == 1.0


def test_gear() -> None:
    summary = VehicleSummary(VIN, "1", None, VehicleState.ONLINE)
    snapshot = VehicleSnapshot(summary)
    assert snapshot.gear is None
    snapshot = snapshot.merged_with_api({"drive_state": {"shift_state": None}})
    assert snapshot.gear == "p"
    assert not snapshot.is_busy
    assert snapshot.merged_with_values({"drive": {"shift_state": "D"}}).is_busy
    assert VIN not in repr(snapshot)
