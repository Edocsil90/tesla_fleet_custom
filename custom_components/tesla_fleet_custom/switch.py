"""Switches: charging, sentry mode, heated steering wheel, valet, polling."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import VehicleCommand
from .coordinator import TeslaConfigEntry, TeslaVehicleCoordinator
from .entity import TeslaEntity

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class TeslaSwitchDescription(SwitchEntityDescription):
    """Switch with its state and its action."""

    is_on_fn: Callable[[TeslaVehicleCoordinator], bool | None]
    set_fn: Callable[[TeslaVehicleCoordinator, bool], Awaitable[None]]


async def _async_set_charging(
    coordinator: TeslaVehicleCoordinator, enabled: bool
) -> None:
    await coordinator.async_send_command(
        VehicleCommand.CHARGE_START if enabled else VehicleCommand.CHARGE_STOP,
        expected={
            "charge": {"raw_charging_state": "Starting" if enabled else "Stopped"}
        },
    )


async def _async_set_sentry(
    coordinator: TeslaVehicleCoordinator, enabled: bool
) -> None:
    await coordinator.async_send_command(
        VehicleCommand.SENTRY_MODE,
        {"on": enabled},
        expected={"body": {"sentry_mode": enabled}},
    )


async def _async_set_steering_wheel_heater(
    coordinator: TeslaVehicleCoordinator, enabled: bool
) -> None:
    await coordinator.async_send_command(
        VehicleCommand.STEERING_WHEEL_HEATER,
        {"on": enabled},
        expected={"climate": {"steering_wheel_heater": enabled}},
    )


async def _async_set_valet(coordinator: TeslaVehicleCoordinator, enabled: bool) -> None:
    await coordinator.async_send_command(
        VehicleCommand.VALET_MODE,
        # Empty: the car uses the valet PIN that was set on its own screen.
        {"on": enabled, "password": ""},  # nosec B105
        expected={"body": {"valet_mode": enabled}},
    )


async def _async_set_polling(
    coordinator: TeslaVehicleCoordinator, enabled: bool
) -> None:
    await coordinator.async_set_polling(enabled)


SWITCHES: tuple[TeslaSwitchDescription, ...] = (
    TeslaSwitchDescription(
        key="charging",
        is_on_fn=lambda coordinator: coordinator.data.charge.is_charging,
        set_fn=_async_set_charging,
    ),
    TeslaSwitchDescription(
        key="sentry_mode",
        is_on_fn=lambda coordinator: coordinator.data.body.sentry_mode,
        set_fn=_async_set_sentry,
    ),
    TeslaSwitchDescription(
        key="steering_wheel_heater",
        is_on_fn=lambda coordinator: coordinator.data.climate.steering_wheel_heater,
        set_fn=_async_set_steering_wheel_heater,
    ),
    TeslaSwitchDescription(
        key="valet_mode",
        is_on_fn=lambda coordinator: coordinator.data.body.valet_mode,
        set_fn=_async_set_valet,
    ),
    TeslaSwitchDescription(
        key="polling",
        entity_category=EntityCategory.CONFIG,
        is_on_fn=lambda coordinator: coordinator.polling_enabled,
        set_fn=_async_set_polling,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeslaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the switches of all cars."""
    async_add_entities(
        TeslaSwitch(coordinator, description)
        for coordinator in entry.runtime_data.coordinators.values()
        for description in SWITCHES
    )


class TeslaSwitch(TeslaEntity, SwitchEntity):
    """A switch of one car."""

    entity_description: TeslaSwitchDescription

    @property
    def is_on(self) -> bool | None:
        """Return the state."""
        return self.entity_description.is_on_fn(self.coordinator)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Switch on."""
        await self.entity_description.set_fn(self.coordinator, True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Switch off."""
        await self.entity_description.set_fn(self.coordinator, False)
        self.async_write_ha_state()
