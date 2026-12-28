"""Setup, polling, commands and MQTT in a running Home Assistant."""

from __future__ import annotations

from datetime import timedelta
import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_mqtt_message,
    async_fire_time_changed,
    mock_restore_cache_with_extra_data,
)

from custom_components.tesla_fleet_custom.const import DOMAIN
from custom_components.tesla_fleet_custom.coordinator import TeslaVehicleCoordinator
from custom_components.tesla_fleet_custom.diagnostics import (
    async_get_config_entry_diagnostics,
)
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
import homeassistant.util.dt as dt_util
from homeassistant.util.file import WriteError

from .conftest import LATITUDE, LONGITUDE, PIN, VIN, FakeTesla, make_entry, make_jwt

COMPONENT = Path(__file__).parent.parent / "custom_components" / DOMAIN


def entity_id(hass: HomeAssistant, domain: str, key: str) -> str:
    result = er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{VIN}_{key}")
    assert result is not None, key
    return result


def state(hass: HomeAssistant, domain: str, key: str) -> str:
    current = hass.states.get(entity_id(hass, domain, key))
    assert current is not None
    return current.state


def coordinator_of(entry: MockConfigEntry) -> TeslaVehicleCoordinator:
    return entry.runtime_data.coordinators[VIN]


async def call(
    hass: HomeAssistant, domain: str, service: str, key: str, **data: Any
) -> None:
    platform = "cover" if domain == DOMAIN else domain
    await hass.services.async_call(
        domain,
        service,
        {ATTR_ENTITY_ID: entity_id(hass, platform, key), **data},
        blocking=True,
    )


async def setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


# --- Setup --------------------------------------------------------------------


async def test_entities(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert entry.state is ConfigEntryState.LOADED
    assert state(hass, "sensor", "battery_level") == "71"
    assert float(state(hass, "sensor", "rated_range")) == pytest.approx(321.8688)
    assert state(hass, "sensor", "charging_state") == "disconnected"
    assert state(hass, "sensor", "gear") == "p"
    assert state(hass, "sensor", "speed") == "0"
    assert state(hass, "binary_sensor", "online") == "on"
    assert state(hass, "binary_sensor", "charge_cable") == "off"
    assert state(hass, "binary_sensor", "parking_brake") == "on"
    assert state(hass, "lock", "doors") == "locked"
    assert state(hass, "lock", "charge_port_latch") == "unlocked"
    assert state(hass, "cover", "windows") == "closed"
    assert state(hass, "climate", "climate") == "off"
    assert state(hass, "switch", "polling") == "on"
    tracker = hass.states.get(entity_id(hass, "device_tracker", "location"))
    assert tracker is not None
    assert tracker.attributes["latitude"] == LATITUDE
    assert state(hass, "device_tracker", "route_destination") == "unknown"
    for item in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id):
        assert item.unique_id.startswith(f"{VIN}_")
        assert item.platform == DOMAIN


async def test_every_entity_is_translated(
    hass: HomeAssistant, entry: MockConfigEntry
) -> None:
    def keys(node: Any) -> Any:
        if not isinstance(node, dict):
            return None
        return {key: keys(value) for key, value in node.items()}

    files = {
        name: json.loads((COMPONENT / name).read_text(encoding="utf-8"))
        for name in ("strings.json", "translations/en.json", "translations/pt.json")
    }
    assert files["strings.json"] == files["translations/en.json"]
    assert keys(files["strings.json"]) == keys(files["translations/pt.json"])
    translated = files["strings.json"]["entity"]
    used: set[tuple[str, str]] = set()
    for item in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id):
        assert item.translation_key in translated[item.domain], item.entity_id
        used.add((item.domain, item.translation_key))
    assert used == {
        (domain, key) for domain in translated for key in translated[domain]
    }


async def test_unload(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_no_secret_in_logs_or_diagnostics(
    hass: HomeAssistant, tesla: FakeTesla, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="custom_components.tesla_fleet_custom")
    entry = make_entry(tesla)
    tesla.access_token = make_jwt(99)  # forces a renewal
    await setup(hass, entry)
    tesla.reject_next = [(503, {"error": f"failed for {VIN}"}, {})]
    await call(hass, "button", "press", "refresh")
    await hass.async_block_till_done()

    own_log = "\n".join(
        record.getMessage() + (record.exc_text or "")
        for record in caplog.records
        if record.name.startswith("custom_components.tesla_fleet_custom")
    )
    diagnostics = json.dumps(await async_get_config_entry_diagnostics(hass, entry))
    assert "failed for" in own_log
    for text in (own_log, diagnostics):
        for secret in (
            VIN,
            str(LATITUDE),
            str(LONGITUDE),
            tesla.access_token,
            tesla.refresh_token,
            entry.options["pin_hash"],
            "Relâmpago",
        ):
            assert secret not in text
    assert '"battery_level": 71' in diagnostics


# --- Tokens -------------------------------------------------------------------


async def test_rotation_is_stored_without_reload(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    runtime = entry.runtime_data
    tesla.access_token = make_jwt(50)  # Tesla revokes the current one
    await coordinator_of(entry).async_force_refresh()
    await hass.async_block_till_done()
    assert len(tesla.refreshes) == 1
    assert tesla.refreshes[0]["client_id"] == "ownerapi"
    assert entry.data["refresh_token"] == "rotated-refresh-token-1"
    assert entry.data["access_token"] == tesla.access_token
    assert entry.runtime_data is runtime
    assert coordinator_of(entry).last_update_success


async def test_expired_login_starts_reauth(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    tesla.access_token = make_jwt(50)
    tesla.refresh_token = "something-else"
    await coordinator_of(entry).async_force_refresh()
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


async def test_wrong_token_kind_switches_tls_once(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    refusal = (
        403,
        {"error": "forbidden, see https://developer.tesla.com/docs/fleet-api"},
        {},
    )
    tesla.reject_next = [refusal]
    coordinator = coordinator_of(entry)
    await coordinator.async_force_refresh()
    assert coordinator.last_update_success
    assert entry.data["tls_profile"] == "default"
    assert len(tesla.refreshes) == 1
    # Still refused: no endless renewals.
    tesla.reject_next = [refusal]
    await coordinator.async_force_refresh()
    assert not coordinator.last_update_success
    assert len(tesla.refreshes) == 1


async def test_failed_write_is_survived(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    tesla: FakeTesla,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The disk is full when Tesla replaces the refresh token."""
    entry = make_entry(tesla)
    await setup(hass, entry)
    on_disk = dict(entry.data)

    tesla.access_token = make_jwt(50)  # forces a renewal
    with patch(
        "homeassistant.helpers.storage.Store._async_write_data",
        side_effect=WriteError("disk full"),
    ) as write:
        await coordinator_of(entry).async_force_refresh()
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done(wait_background_tasks=True)
    assert write.called
    assert "Error writing config for core.config_entries" in caplog.text
    assert tesla.refresh_token not in caplog.text
    assert tesla.access_token not in caplog.text

    # Everything goes on with the token in memory.
    await coordinator_of(entry).async_force_refresh()
    assert coordinator_of(entry).last_update_success
    assert len(tesla.refreshes) == 1

    # After a restart only the replaced token is left. The user is asked for a
    # new one, and nothing else is lost.
    await hass.config_entries.async_unload(entry.entry_id)
    hass.config_entries.async_update_entry(entry, data=on_disk)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    (flow,) = hass.config_entries.flow.async_progress()
    assert flow["context"]["source"] == SOURCE_REAUTH
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"refresh_token": tesla.refresh_token}
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.state is ConfigEntryState.LOADED
    assert state(hass, "sensor", "battery_level") == "71"


@pytest.mark.parametrize("status", [403, 412])
async def test_refused_account_is_not_retried(
    hass: HomeAssistant, tesla: FakeTesla, status: int
) -> None:
    tesla.reject_next = [(status, {"error": "no"}, {})]
    entry = make_entry(tesla)
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_server_error_is_retried(hass: HomeAssistant, tesla: FakeTesla) -> None:
    tesla.reject_next = [(502, {}, {})]
    entry = make_entry(tesla)
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY


# --- Sleep --------------------------------------------------------------------


async def test_sleeping_car_is_left_alone(
    hass: HomeAssistant, tesla: FakeTesla
) -> None:
    tesla.state = "asleep"
    entry = make_entry(tesla)
    entry.add_to_hass(hass)
    entity = er.async_get(hass).async_get_or_create(
        "sensor", DOMAIN, f"{VIN}_battery_level", config_entry=entry
    )
    mock_restore_cache_with_extra_data(
        hass,
        [
            (
                State(entity.entity_id, "64"),
                {"native_value": 64, "native_unit_of_measurement": "%"},
            )
        ],
    )
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    await call(hass, "button", "press", "refresh")
    assert tesla.count("vehicle") >= 2
    assert tesla.count("vehicle_data") == 0
    assert tesla.count("wake_up") == 0
    assert state(hass, "binary_sensor", "asleep") == "on"
    # The value from before the restart, but never a stale lock state.
    assert state(hass, "sensor", "battery_level") == "64"
    assert state(hass, "lock", "doors") == "unknown"


async def test_idle_car_gets_a_sleep_window(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    coordinator = coordinator_of(entry)
    module = "custom_components.tesla_fleet_custom.coordinator.time.monotonic"
    with patch(module) as clock:
        clock.return_value = 1000.0
        # Woken up at setup: one idle poll, so this is the second one.
        await coordinator.async_refresh()
        polls = tesla.count("vehicle_data")
        clock.return_value = 1000.0 + 1259
        await coordinator.async_refresh()
        assert tesla.count("vehicle_data") == polls
        # The button still works.
        await call(hass, "button", "press", "refresh")
        assert tesla.count("vehicle_data") == polls + 1
        # The window starts again after that poll, then ends.
        clock.return_value = 1000.0 + 1259 + 1261
        await coordinator.async_refresh()
        assert tesla.count("vehicle_data") == polls + 2


async def test_active_car_is_polled_faster(
    tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    coordinator = coordinator_of(entry)
    assert coordinator.update_interval == timedelta(seconds=600)
    tesla.data["drive_state"].update(shift_state="D", speed=50)
    await coordinator.async_force_refresh()
    assert coordinator.update_interval == timedelta(seconds=300)
    for _ in range(4):
        polls = tesla.count("vehicle_data")
        await coordinator.async_refresh()
        assert tesla.count("vehicle_data") == polls + 1


async def test_rate_limit(tesla: FakeTesla, entry: MockConfigEntry) -> None:
    tesla.reject_next = [(429, {}, {"Retry-After": "120"})]
    coordinator = coordinator_of(entry)
    await coordinator.async_refresh()
    assert not coordinator.last_update_success


async def test_polling_switch(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    await call(hass, "switch", "turn_off", "polling")
    assert state(hass, "switch", "polling") == "off"
    calls = len(tesla.calls)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(days=1))
    await hass.async_block_till_done()
    assert len(tesla.calls) == calls

    # Remembered after a restart.
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert state(hass, "switch", "polling") == "off"
    assert tesla.count("vehicle_data") == 1
    await call(hass, "switch", "turn_on", "polling")
    assert state(hass, "switch", "polling") == "on"
    assert tesla.count("vehicle_data") == 2


async def test_wake_on_start(hass: HomeAssistant, tesla: FakeTesla) -> None:
    tesla.state = "asleep"
    entry = make_entry(tesla, wake_on_start=True)
    await setup(hass, entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert tesla.count("wake_up") == 1
    assert state(hass, "sensor", "battery_level") == "71"


# --- Commands -----------------------------------------------------------------


async def test_unlock_needs_the_pin(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    for data in ({}, {"code": "0000"}):
        with pytest.raises(ServiceValidationError):
            await call(hass, "lock", "unlock", "doors", **data)
    assert tesla.commands == []
    await call(hass, "lock", "unlock", "doors", code=PIN)
    assert state(hass, "lock", "doors") == "unlocked"
    # Locking never does.
    await call(hass, "lock", "lock", "doors")
    assert state(hass, "lock", "doors") == "locked"
    assert [command for command, _ in tesla.commands] == ["door_unlock", "door_lock"]


@pytest.mark.parametrize(
    ("key", "command", "params"),
    [
        ("frunk", "actuate_trunk", {"which_trunk": "front"}),
        ("trunk", "actuate_trunk", {"which_trunk": "rear"}),
        (
            "windows",
            "window_control",
            {"command": "vent", "lat": LATITUDE, "lon": LONGITUDE},
        ),
        ("sun_roof", "sun_roof_control", {"state": "vent"}),
    ],
)
async def test_opening_needs_the_pin(
    hass: HomeAssistant,
    tesla: FakeTesla,
    entry: MockConfigEntry,
    key: str,
    command: str,
    params: dict[str, Any],
) -> None:
    with pytest.raises(ServiceValidationError):
        await call(hass, "cover", "open_cover", key)
    with pytest.raises(ServiceValidationError):
        await call(hass, DOMAIN, "open_with_pin", key, pin="0000")
    assert tesla.commands == []
    await call(hass, DOMAIN, "open_with_pin", key, pin=PIN)
    assert tesla.commands == [(command, params)]
    assert state(hass, "cover", key) == "open"


async def test_without_pin_everything_critical_is_blocked(
    hass: HomeAssistant, tesla: FakeTesla
) -> None:
    entry = make_entry(tesla)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, options={})
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    with pytest.raises(ServiceValidationError):
        await call(hass, "lock", "unlock", "doors", code="1234")
    with pytest.raises(ServiceValidationError):
        await call(hass, DOMAIN, "open_with_pin", "frunk", pin="1234")
    await call(hass, "cover", "open_cover", "charge_port")
    assert [command for command, _ in tesla.commands] == ["charge_port_door_open"]


async def test_closing_never_opens_the_trunk(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    """The car closed the trunk since the last poll; the command is a toggle."""
    tesla.data["vehicle_state"]["rt"] = 1
    await coordinator_of(entry).async_force_refresh()
    assert state(hass, "cover", "trunk") == "open"
    tesla.data["vehicle_state"]["rt"] = 0
    await call(hass, "cover", "close_cover", "trunk")
    assert tesla.commands == []
    assert state(hass, "cover", "trunk") == "closed"


async def test_trunk_needs_a_position_from_the_car(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    """A position from an earlier poll or from MQTT is not a confirmation."""
    tesla.data["vehicle_state"]["rt"] = 1
    await coordinator_of(entry).async_force_refresh()
    for incomplete in ("rt", None):
        if incomplete is None:
            del tesla.data["vehicle_state"]
        else:
            del tesla.data["vehicle_state"][incomplete]
        with pytest.raises(HomeAssistantError) as error:
            await call(hass, "cover", "close_cover", "trunk")
        assert error.value.translation_key == "trunk_state_unknown"
    assert tesla.commands == []


async def test_trunk_is_not_stopped_halfway(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    """While it closes the car still reports it open, and a toggle reverses it."""
    tesla.data["vehicle_state"]["rt"] = 1
    await call(hass, "cover", "close_cover", "trunk")
    await call(hass, "cover", "close_cover", "trunk")
    assert tesla.commands == [("actuate_trunk", {"which_trunk": "rear"})]


async def test_trunk_can_be_tried_again(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    """Something was in the way, so it is still open after it had time to move."""
    tesla.data["vehicle_state"]["rt"] = 1
    with patch("custom_components.tesla_fleet_custom.cover.TRUNK_MOVE_SECONDS", 0):
        await call(hass, "cover", "close_cover", "trunk")
        await call(hass, "cover", "close_cover", "trunk")
    assert len(tesla.commands) == 2


async def test_command_wakes_the_car(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    tesla.state = "asleep"
    await call(hass, "button", "press", "honk_horn")
    assert tesla.count("wake_up") == 1
    assert tesla.commands == [("honk_horn", {})]


async def test_car_that_does_not_wake_up(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    tesla.state = "asleep"
    tesla.wakes = False
    with (
        patch("custom_components.tesla_fleet_custom.coordinator.WAKE_TIMEOUT", 0),
        pytest.raises(HomeAssistantError) as error,
    ):
        await call(hass, "button", "press", "flash_lights")
    assert error.value.translation_key == "vehicle_unavailable"
    assert tesla.commands == []


@pytest.mark.parametrize(
    ("result", "rejection", "key"),
    [
        ({"result": False, "reason": "cabin comfort"}, None, "command_refused"),
        (
            {"result": True},
            (403, {"error": "Tesla Vehicle Command Protocol required"}, {}),
            "signing_required",
        ),
        (
            {"result": True},
            (
                403,
                {"error": "forbidden, see https://developer.tesla.com/docs/fleet-api"},
                {},
            ),
            "signing_required",
        ),
    ],
)
async def test_command_errors(
    hass: HomeAssistant,
    tesla: FakeTesla,
    entry: MockConfigEntry,
    result: dict[str, Any],
    rejection: tuple[int, dict[str, Any], dict[str, str]] | None,
    key: str,
) -> None:
    tesla.command_result = result
    coordinator = coordinator_of(entry)
    if rejection:
        ensure = coordinator._async_ensure_online

        async def then_reject() -> None:
            await ensure()
            tesla.reject_next = [rejection]

        with (
            patch.object(coordinator, "_async_ensure_online", then_reject),
            pytest.raises(HomeAssistantError) as error,
        ):
            await call(hass, "switch", "turn_on", "sentry_mode")
    else:
        with pytest.raises(HomeAssistantError) as error:
            await call(hass, "switch", "turn_on", "sentry_mode")
    assert error.value.translation_key == key
    assert state(hass, "switch", "sentry_mode") == "off"
    # A refused command must not touch a login that works for reading.
    assert tesla.refreshes == []
    assert entry.data["tls_profile"] == "tls12"


async def test_climate(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    async def preset(name: str) -> str:
        await call(hass, "climate", "set_preset_mode", "climate", preset_mode=name)
        current = hass.states.get(entity_id(hass, "climate", "climate"))
        assert current is not None
        return str(current.attributes["preset_mode"])

    current = hass.states.get(entity_id(hass, "climate", "climate"))
    assert current is not None
    assert current.attributes["current_temperature"] == 21.5  # half degrees
    assert current.attributes["temperature"] == 20.5
    await call(hass, "climate", "set_temperature", "climate", temperature=22)
    assert await preset("defrost") == "defrost"
    assert await preset("dog") == "dog"
    assert await preset("none") == "none"
    assert state(hass, "climate", "climate") == "heat_cool"
    await call(hass, "climate", "turn_off", "climate")
    assert state(hass, "climate", "climate") == "off"
    keeper = "set_climate_keeper_mode"
    assert tesla.commands == [
        ("set_temps", {"driver_temp": 22.0, "passenger_temp": 22.0}),
        ("set_preconditioning_max", {"on": True, "manual_override": False}),
        ("set_preconditioning_max", {"on": False, "manual_override": False}),
        (keeper, {"climate_keeper_mode": 2, "manual_override": False}),
        (keeper, {"climate_keeper_mode": 0, "manual_override": False}),
        ("auto_conditioning_stop", {}),
    ]


async def test_command_is_confirmed_by_a_poll(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    await call(hass, "switch", "turn_on", "valet_mode")
    assert state(hass, "switch", "valet_mode") == "on"
    polls = tesla.count("vehicle_data")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=6))
    await hass.async_block_till_done(wait_background_tasks=True)
    assert tesla.count("vehicle_data") == polls + 1
    assert state(hass, "switch", "valet_mode") == "off"


async def pick(hass: HomeAssistant, key: str, option: str) -> str:
    await call(hass, "select", "select_option", key, option=option)
    return state(hass, "select", key)


async def test_seats(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    assert state(hass, "select", "seat_front_left") == "auto"
    assert state(hass, "select", "seat_front_right") == "medium"
    assert state(hass, "select", "seat_third_row_left") == "off"
    # Leaves the automatic mode and starts the climate control first.
    assert await pick(hass, "seat_front_left", "high") == "high"
    assert await pick(hass, "seat_front_right", "cool_low") == "cool_low"
    assert await pick(hass, "seat_front_right", "off") == "off"
    assert await pick(hass, "seat_rear_center", "low") == "low"
    auto, heat, cool = (
        "remote_auto_seat_climate_request",
        "remote_seat_heater_request",
        "remote_seat_cooler_request",
    )
    assert tesla.commands == [
        (
            auto,
            {"auto_seat_position": 1, "seat_position": 1, "auto_climate_on": False},
        ),
        ("auto_conditioning_start", {}),
        (heat, {"heater": 0, "seat_position": 0, "level": 3}),
        (cool, {"seat_position": 2, "seat_cooler_level": 2}),
        (cool, {"seat_position": 2, "seat_cooler_level": 1}),
        (heat, {"heater": 1, "seat_position": 1, "level": 0}),
        (heat, {"heater": 4, "seat_position": 4, "level": 1}),
    ]


async def test_other_selects(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    assert state(hass, "select", "cabin_overheat_protection") == "fan_only"
    assert await pick(hass, "cabin_overheat_protection", "on") == "on"
    assert await pick(hass, "steering_wheel_level", "high") == "high"
    assert await pick(hass, "steering_wheel_level", "auto") == "auto"
    assert await pick(hass, "steering_wheel_level", "off") == "off"
    auto = "remote_auto_steering_wheel_heat_climate_request"
    level = "remote_steering_wheel_heat_level_request"
    assert tesla.commands == [
        ("set_cabin_overheat_protection", {"on": True, "fan_only": False}),
        ("auto_conditioning_start", {}),
        (level, {"level": 3}),
        (auto, {"on": True}),
        (auto, {"on": False}),
        (level, {"level": 0}),
    ]


async def test_numbers(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    await call(hass, "number", "set_value", "charge_limit", value=90)
    assert state(hass, "number", "charge_limit") == "90"
    await call(hass, "number", "set_value", "charging_current", value=10)
    await call(hass, "number", "set_value", "charging_current", value=3)
    assert tesla.commands == [
        ("set_charge_limit", {"percent": 90}),
        ("set_charging_amps", {"charging_amps": 10}),
        ("set_charging_amps", {"charging_amps": 3}),
        ("set_charging_amps", {"charging_amps": 3}),
    ]
    with pytest.raises(ServiceValidationError):
        await call(hass, "number", "set_value", "charging_current", value=17)


async def test_software_update(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    current = hass.states.get(entity_id(hass, "update", "software_update"))
    assert current is not None
    assert current.state == "on"
    assert current.attributes["installed_version"] == "2026.44.3"
    assert current.attributes["latest_version"] == "2026.48.1"
    await call(hass, "update", "install", "software_update")
    assert tesla.commands == [("schedule_software_update", {"offset_sec": 0})]


async def test_optional_equipment(hass: HomeAssistant, tesla: FakeTesla) -> None:
    """A sleeping car reports its equipment later, and only once."""
    tesla.state = "asleep"
    tesla.data["vehicle_config"].update(
        third_row_seats="None", sun_roof_installed=None, has_seat_cooling=False
    )
    entry = make_entry(tesla)
    await setup(hass, entry)
    registry = er.async_get(hass)

    def exists(domain: str, key: str) -> bool:
        return registry.async_get_entity_id(domain, DOMAIN, f"{VIN}_{key}") is not None

    assert exists("select", "seat_front_left") is False
    tesla.state = "online"
    for _ in range(2):
        await coordinator_of(entry).async_force_refresh()
        await hass.async_block_till_done()
    assert exists("select", "seat_front_left")
    assert exists("select", "seat_rear_left")
    assert not exists("select", "seat_third_row_left")
    assert not exists("cover", "sun_roof")
    seat = hass.states.get(entity_id(hass, "select", "seat_front_left"))
    assert seat is not None
    assert "cool_low" not in seat.attributes["options"]


async def test_device_actions_need_the_pin(
    hass: HomeAssistant, tesla: FakeTesla, entry: MockConfigEntry
) -> None:
    lock = er.async_get(hass).async_get(entity_id(hass, "lock", "doors"))
    assert lock is not None
    assert lock.device_id is not None

    async def run(action: str, pin: str, device_id: str = lock.device_id) -> None:
        await hass.services.async_call(
            DOMAIN, action, {"device_id": device_id, "pin": pin}, blocking=True
        )

    for action in ("remote_start", "trigger_homelink"):
        with pytest.raises(ServiceValidationError):
            await run(action, "0000")
        with pytest.raises(ServiceValidationError):
            await run(action, PIN, "unknown")
    assert tesla.commands == []
    await run("remote_start", PIN)
    await run("trigger_homelink", PIN)
    assert tesla.commands == [
        ("remote_start_drive", {}),
        ("trigger_homelink", {"lat": LATITUDE, "lon": LONGITUDE}),
    ]
    tesla.commands.clear()
    tesla.data["vehicle_state"]["homelink_nearby"] = False
    with pytest.raises(ServiceValidationError):
        await run("trigger_homelink", PIN)
    # Without a position in the answer, the last known one does not count.
    tesla.data["vehicle_state"]["homelink_nearby"] = True
    del tesla.data["drive_state"]["latitude"]
    with pytest.raises(ServiceValidationError):
        await run("trigger_homelink", PIN)
    assert tesla.commands == []


# --- MQTT ---------------------------------------------------------------------


async def flush(hass: HomeAssistant) -> None:
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=2))
    await hass.async_block_till_done()


@pytest.mark.parametrize("car_id", [0, 7])
async def test_teslamate(
    hass: HomeAssistant, tesla: FakeTesla, mqtt_mock: Any, car_id: int
) -> None:
    tesla.state = "asleep"
    entry = make_entry(tesla, mqtt_enabled=True, mqtt_car_id=car_id)
    await setup(hass, entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    coordinator = coordinator_of(entry)
    assert not coordinator.mqtt_active
    if not car_id:
        async_fire_mqtt_message(hass, "teslamate/cars/3/vin", "5YJ3E1EA7KF000000")
        async_fire_mqtt_message(hass, "teslamate/cars/7/vin", VIN)
        await hass.async_block_till_done()
    base = "teslamate/cars/7"
    route = {
        "destination": "Casa",
        "miles_to_arrival": 10,
        "minutes_to_arrival": 12,
        "location": {"latitude": 38.7, "longitude": -9.1},
        "error": None,
    }
    for topic, payload in {
        "state": "driving",
        "battery_level": "55",
        "speed": "83",
        "shift_state": "D",
        "rated_battery_range_km": "300.5",
        "time_to_full_charge": "1.5",
        "location": '{"latitude": 40.1, "longitude": -8.2}',
        "active_route": json.dumps(route),
        "locked": "false",
        "tpms_pressure_fl": "banana",
        "outside_temp": "1000",
    }.items():
        async_fire_mqtt_message(hass, f"{base}/{topic}", payload)
    async_fire_mqtt_message(hass, "teslamate/cars/3/battery_level", "1")
    async_fire_mqtt_message(hass, f"{base}/active_route/x", "ignored")
    calls = len(tesla.calls)
    await flush(hass)

    assert coordinator.mqtt_active
    assert state(hass, "binary_sensor", "online") == "on"
    assert state(hass, "sensor", "battery_level") == "55"
    assert state(hass, "sensor", "speed") == "83.0"
    assert float(state(hass, "sensor", "time_to_full_charge")) == 90
    assert state(hass, "lock", "doors") == "unlocked"
    assert state(hass, "sensor", "outside_temperature") == "unknown"
    tracker = hass.states.get(entity_id(hass, "device_tracker", "route_destination"))
    assert tracker is not None
    assert tracker.attributes["destination"] == "Casa"
    assert len(tesla.calls) == calls

    # REST only checks now and then.
    await coordinator.async_refresh()
    assert coordinator.update_interval == timedelta(seconds=1800)

    no_route = '{"error": "No active route available"}'
    async_fire_mqtt_message(hass, f"{base}/active_route", no_route)
    async_fire_mqtt_message(hass, f"{base}/speed", "")
    await flush(hass)
    assert state(hass, "device_tracker", "route_destination") == "unknown"

    # Entities survive an outage of Tesla's API.
    tesla.reject_next = [(503, {}, {})]
    await coordinator.async_refresh()
    assert not coordinator.last_update_success
    assert state(hass, "sensor", "battery_level") != "unavailable"

    assert await hass.config_entries.async_unload(entry.entry_id)
    async_fire_mqtt_message(hass, f"{base}/battery_level", "12")
    await flush(hass)
    assert coordinator.data.charge.battery_level != 12


async def test_teslamate_without_mqtt(
    hass: HomeAssistant, tesla: FakeTesla, caplog: pytest.LogCaptureFixture
) -> None:
    entry = make_entry(tesla, mqtt_enabled=True)
    await setup(hass, entry)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED
    assert "MQTT integration is not set up" in caplog.text
