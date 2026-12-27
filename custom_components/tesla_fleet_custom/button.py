"""Buttons: wake up, horn, lights, refresh."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import VehicleCommand
from .coordinator import TeslaConfigEntry, TeslaVehicleCoordinator
from .entity import TeslaEntity

PARALLEL_UPDATES = 1


@dataclass(frozen=True, kw_only=True)
class TeslaButtonDescription(ButtonEntityDescription):
    """Button with its action."""

    press_fn: Callable[[TeslaVehicleCoordinator], Awaitable[None]]


BUTTONS: tuple[TeslaButtonDescription, ...] = (
    TeslaButtonDescription(
        key="wake_up",
        press_fn=lambda coordinator: coordinator.async_wake_up(),
    ),
    TeslaButtonDescription(
        key="honk_horn",
        press_fn=lambda coordinator: coordinator.async_send_command(
            VehicleCommand.HONK_HORN
        ),
    ),
    TeslaButtonDescription(
        key="flash_lights",
        press_fn=lambda coordinator: coordinator.async_send_command(
            VehicleCommand.FLASH_LIGHTS
        ),
    ),
    TeslaButtonDescription(
        key="refresh",
        entity_category=EntityCategory.DIAGNOSTIC,
        press_fn=lambda coordinator: coordinator.async_force_refresh(),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeslaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the buttons of all cars."""
    async_add_entities(
        TeslaButton(coordinator, description)
        for coordinator in entry.runtime_data.coordinators.values()
        for description in BUTTONS
    )


class TeslaButton(TeslaEntity, ButtonEntity):
    """A button of one car."""

    entity_description: TeslaButtonDescription

    async def async_press(self) -> None:
        """Run the action."""
        await self.entity_description.press_fn(self.coordinator)
