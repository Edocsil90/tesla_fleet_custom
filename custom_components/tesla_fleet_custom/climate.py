"""Climate control with the Defrost, Keep, Dog and Camp modes."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    PRESET_NONE,
    ClimateEntity,
    ClimateEntityDescription,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, PRECISION_HALVES, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import VehicleCommand
from .coordinator import TeslaConfigEntry
from .entity import TeslaEntity

PARALLEL_UPDATES = 1

DEFAULT_MIN_TEMP = 15.0
DEFAULT_MAX_TEMP = 28.0

PRESET_DEFROST = "defrost"
# Preset -> number the car expects.
KEEPER_MODES = {PRESET_NONE: 0, "keep": 1, "dog": 2, "camp": 3}
# Value the car reports -> preset.
KEEPER_PRESETS = {"on": "keep", "keep": "keep", "dog": "dog", "camp": "camp"}
DEFROST_MAX = 2

CLIMATE = ClimateEntityDescription(key="climate")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeslaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one climate entity per car."""
    async_add_entities(
        TeslaClimate(coordinator, CLIMATE)
        for coordinator in entry.runtime_data.coordinators.values()
    )


class TeslaClimate(TeslaEntity, ClimateEntity):
    """Climate control of one car."""

    # Home Assistant 2026.12 renamed the temperature properties and drops the old
    # names in 2027.11. Older versions only know the old ones, so both exist.
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_precision = PRECISION_HALVES
    _attr_target_temperature_step = PRECISION_HALVES
    _attr_hvac_modes = [HVACMode.HEAT_COOL, HVACMode.OFF]
    _attr_preset_modes = [PRESET_NONE, PRESET_DEFROST, "keep", "dog", "camp"]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    @property
    def hvac_mode(self) -> HVACMode | None:
        """Return whether the climate control runs."""
        if (is_on := self.snapshot.climate.is_on) is None:
            return None
        return HVACMode.HEAT_COOL if is_on else HVACMode.OFF

    @property
    def native_current_temperature(self) -> float | None:
        """Return the cabin temperature."""
        return self.snapshot.climate.inside_temp

    @property
    def native_target_temperature(self) -> float | None:
        """Return the temperature set for the driver."""
        return self.snapshot.climate.driver_temp

    @property
    def current_temperature(self) -> float | None:
        """Return the cabin temperature before Home Assistant 2026.12."""
        return self.native_current_temperature

    @property
    def target_temperature(self) -> float | None:
        """Return the target temperature before Home Assistant 2026.12."""
        return self.native_target_temperature

    @property
    def min_temp(self) -> float:
        """Return the lowest temperature the car accepts."""
        value = self.snapshot.climate.min_temp
        return DEFAULT_MIN_TEMP if value is None else value

    @property
    def max_temp(self) -> float:
        """Return the highest temperature the car accepts."""
        value = self.snapshot.climate.max_temp
        return DEFAULT_MAX_TEMP if value is None else value

    @property
    def preset_mode(self) -> str | None:
        """Return the active special mode."""
        climate = self.snapshot.climate
        if climate.defrost_mode:
            return PRESET_DEFROST
        if climate.keeper_mode is None and climate.is_on is None:
            return None
        return KEEPER_PRESETS.get(climate.keeper_mode or "", PRESET_NONE)

    async def async_turn_on(self) -> None:
        """Start the climate control."""
        await self.coordinator.async_send_command(
            VehicleCommand.CLIMATE_START, expected={"climate": {"is_on": True}}
        )

    async def async_turn_off(self) -> None:
        """Stop the climate control and every special mode."""
        await self.coordinator.async_send_command(
            VehicleCommand.CLIMATE_STOP,
            expected={
                "climate": {"is_on": False, "keeper_mode": "off", "defrost_mode": 0}
            },
        )

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Start or stop the climate control."""
        if hvac_mode == HVACMode.OFF:
            await self.async_turn_off()
        else:
            await self.async_turn_on()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set the temperature on both sides."""
        if (temperature := kwargs.get(ATTR_TEMPERATURE)) is not None:
            await self.coordinator.async_send_command(
                VehicleCommand.SET_TEMPERATURES,
                {"driver_temp": temperature, "passenger_temp": temperature},
                expected={
                    "climate": {
                        "driver_temp": temperature,
                        "passenger_temp": temperature,
                    }
                },
            )
        if (hvac_mode := kwargs.get(ATTR_HVAC_MODE)) is not None:
            await self.async_set_hvac_mode(hvac_mode)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Start a special mode, or end the active one."""
        current = self.preset_mode
        if preset_mode == PRESET_DEFROST:
            await self._async_set_defrost(True)
            return
        if current == PRESET_DEFROST:
            await self._async_set_defrost(False)
            if preset_mode == PRESET_NONE:
                return
        expected: dict[str, Any] = {
            "keeper_mode": "off" if preset_mode == PRESET_NONE else preset_mode
        }
        if preset_mode != PRESET_NONE:
            expected["is_on"] = True
        await self.coordinator.async_send_command(
            VehicleCommand.CLIMATE_KEEPER,
            {
                "climate_keeper_mode": KEEPER_MODES[preset_mode],
                "manual_override": False,
            },
            expected={"climate": expected},
        )

    async def _async_set_defrost(self, enabled: bool) -> None:
        expected: dict[str, Any] = {"defrost_mode": DEFROST_MAX if enabled else 0}
        if enabled:
            expected["is_on"] = True
        await self.coordinator.async_send_command(
            VehicleCommand.PRECONDITIONING_MAX,
            {"on": enabled, "manual_override": False},
            expected={"climate": expected},
        )
