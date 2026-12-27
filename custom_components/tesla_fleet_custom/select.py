"""Selects: seats, steering wheel and cabin overheat protection."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import VehicleCommand, VehicleSnapshot
from .coordinator import TeslaConfigEntry, TeslaVehicleCoordinator
from .entity import TeslaEntity, async_add_when_supported

PARALLEL_UPDATES = 1

OFF = "off"
AUTO = "auto"
HEAT_LEVELS = [OFF, "low", "medium", "high"]
COOL_LEVELS = [OFF, "cool_low", "cool_medium", "cool_high"]

STEERING_WHEEL_LEVELS = {OFF: 0, "low": 1, "high": 3}

# Value the car reports -> option.
OVERHEAT_STATES = {"Off": OFF, "On": "on", "FanOnly": "fan_only", "No A/C": "fan_only"}
# Option -> parameters and the value that is expected afterwards.
OVERHEAT_COMMANDS = {
    OFF: ({"on": False, "fan_only": False}, "Off"),
    "fan_only": ({"on": True, "fan_only": True}, "FanOnly"),
    "on": ({"on": True, "fan_only": False}, "On"),
}


@dataclass(frozen=True, kw_only=True)
class TeslaSeatDescription(SelectEntityDescription):
    """A seat. Front seats also have an automatic mode and maybe cooling."""

    heater_id: int
    front_id: int | None = None
    supported_fn: Callable[[VehicleSnapshot], bool] = lambda data: True


SEATS: tuple[TeslaSeatDescription, ...] = (
    TeslaSeatDescription(key="seat_front_left", heater_id=0, front_id=1),
    TeslaSeatDescription(key="seat_front_right", heater_id=1, front_id=2),
    TeslaSeatDescription(
        key="seat_rear_left",
        heater_id=2,
        supported_fn=lambda data: bool(data.config.rear_seat_heaters),
    ),
    TeslaSeatDescription(
        key="seat_rear_center",
        heater_id=4,
        supported_fn=lambda data: bool(data.config.rear_seat_heaters),
    ),
    TeslaSeatDescription(
        key="seat_rear_right",
        heater_id=5,
        supported_fn=lambda data: bool(data.config.rear_seat_heaters),
    ),
    TeslaSeatDescription(
        key="seat_third_row_left",
        heater_id=6,
        supported_fn=lambda data: data.config.has_third_row,
    ),
    TeslaSeatDescription(
        key="seat_third_row_right",
        heater_id=7,
        supported_fn=lambda data: data.config.has_third_row,
    ),
)
STEERING_WHEEL = SelectEntityDescription(key="steering_wheel_level")
OVERHEAT_PROTECTION = SelectEntityDescription(
    key="cabin_overheat_protection", entity_category=EntityCategory.CONFIG
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeslaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the selects that each car supports."""
    for coordinator in entry.runtime_data.coordinators.values():
        async_add_entities([TeslaOverheatProtection(coordinator, OVERHEAT_PROTECTION)])
        async_add_when_supported(
            entry,
            coordinator,
            async_add_entities,
            [
                (
                    lambda data: data.climate.steering_wheel_level is not None,
                    TeslaSteeringWheel(coordinator, STEERING_WHEEL),
                ),
                *((seat.supported_fn, TeslaSeat(coordinator, seat)) for seat in SEATS),
            ],
        )


async def _async_ensure_climate(coordinator: TeslaVehicleCoordinator) -> None:
    """Seats and steering wheel only heat while the climate control runs."""
    if not coordinator.data.climate.is_on:
        await coordinator.async_send_command(
            VehicleCommand.CLIMATE_START, expected={"climate": {"is_on": True}}
        )


class TeslaSeat(TeslaEntity, SelectEntity):
    """Heating and cooling of one seat."""

    entity_description: TeslaSeatDescription

    @property
    def _has_cooling(self) -> bool:
        return self.entity_description.front_id is not None and bool(
            self.snapshot.config.seat_cooling
        )

    @property
    def options(self) -> list[str]:
        """Return what this seat can do."""
        options = list(HEAT_LEVELS)
        if self.entity_description.front_id is not None:
            options.append(AUTO)
        if self._has_cooling:
            options.extend(COOL_LEVELS[1:])
        return options

    def _value(self, prefix: str) -> int | bool | None:
        """Read seat_*, seat_fan_* or seat_auto_* of this seat."""
        name = self.entity_description.key.replace("seat_", prefix, 1)
        value: int | bool | None = getattr(self.snapshot.climate, name)
        return value

    @property
    def current_option(self) -> str | None:
        """Return the active mode."""
        if self.entity_description.front_id is not None:
            if self._value("seat_auto_"):
                return AUTO
            if self._has_cooling and (level := self._value("seat_fan_")):
                return COOL_LEVELS[level] if level < len(COOL_LEVELS) else None
        heat = self._value("seat_")
        if heat is None or heat >= len(HEAT_LEVELS):
            return None
        return HEAT_LEVELS[heat]

    async def async_select_option(self, option: str) -> None:
        """Change the mode."""
        if option == AUTO:
            await self._async_ensure_auto(True)
            return
        if self._value_is_auto:
            await self._async_ensure_auto(False)
        if option != OFF:
            await _async_ensure_climate(self.coordinator)
        if option in COOL_LEVELS[1:]:
            await self._async_cool(COOL_LEVELS.index(option))
            return
        if self._has_cooling and self._value("seat_fan_"):
            await self._async_cool(0)
        await self._async_heat(HEAT_LEVELS.index(option))

    @property
    def _value_is_auto(self) -> bool:
        return self.entity_description.front_id is not None and bool(
            self._value("seat_auto_")
        )

    def _expect(self, prefix: str, value: int | bool) -> dict[str, dict[str, object]]:
        name = self.entity_description.key.replace("seat_", prefix, 1)
        return {"climate": {name: value}}

    async def _async_ensure_auto(self, enabled: bool) -> None:
        if enabled:
            await _async_ensure_climate(self.coordinator)
        position = self.entity_description.front_id
        await self.coordinator.async_send_command(
            VehicleCommand.AUTO_SEAT_CLIMATE,
            {
                "auto_seat_position": position,
                "seat_position": position,
                "auto_climate_on": enabled,
            },
            expected=self._expect("seat_auto_", enabled),
        )

    async def _async_heat(self, level: int) -> None:
        position = self.entity_description.heater_id
        await self.coordinator.async_send_command(
            VehicleCommand.SEAT_HEATER,
            # The Owner API reads "heater", Tesla's proxy "seat_position".
            {"heater": position, "seat_position": position, "level": level},
            expected=self._expect("seat_", level),
        )

    async def _async_cool(self, level: int) -> None:
        await self.coordinator.async_send_command(
            VehicleCommand.SEAT_COOLER,
            {
                "seat_position": self.entity_description.front_id,
                # The command counts from 1 (off), the car reports from 0.
                "seat_cooler_level": level + 1,
            },
            expected=self._expect("seat_fan_", level),
        )


class TeslaSteeringWheel(TeslaEntity, SelectEntity):
    """Steering wheel heater with several levels."""

    _attr_options = [*STEERING_WHEEL_LEVELS, AUTO]

    @property
    def current_option(self) -> str | None:
        """Return the active level."""
        climate = self.snapshot.climate
        if climate.steering_wheel_auto:
            return AUTO
        for option, level in STEERING_WHEEL_LEVELS.items():
            if level == climate.steering_wheel_level:
                return option
        return None

    async def async_select_option(self, option: str) -> None:
        """Change the level."""
        auto = option == AUTO
        if option != OFF:
            await _async_ensure_climate(self.coordinator)
        if auto or self.snapshot.climate.steering_wheel_auto:
            await self.coordinator.async_send_command(
                VehicleCommand.AUTO_STEERING_WHEEL_HEAT,
                {"on": auto},
                expected={"climate": {"steering_wheel_auto": auto}},
            )
        if not auto:
            level = STEERING_WHEEL_LEVELS[option]
            await self.coordinator.async_send_command(
                VehicleCommand.STEERING_WHEEL_LEVEL,
                {"level": level},
                expected={"climate": {"steering_wheel_level": level}},
            )


class TeslaOverheatProtection(TeslaEntity, SelectEntity):
    """Protection of the parked cabin against heat."""

    _attr_options = list(OVERHEAT_COMMANDS)

    @property
    def current_option(self) -> str | None:
        """Return the active mode."""
        return OVERHEAT_STATES.get(self.snapshot.climate.overheat_protection or "")

    async def async_select_option(self, option: str) -> None:
        """Change the mode."""
        params, expected = OVERHEAT_COMMANDS[option]
        await self.coordinator.async_send_command(
            VehicleCommand.CABIN_OVERHEAT_PROTECTION,
            params,
            expected={"climate": {"overheat_protection": expected}},
        )
