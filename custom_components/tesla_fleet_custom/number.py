"""Numbers: charge limit and charging current."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberEntityDescription,
)
from homeassistant.const import PERCENTAGE, UnitOfElectricCurrent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import VehicleCommand, VehicleSnapshot
from .coordinator import TeslaConfigEntry, TeslaVehicleCoordinator
from .entity import TeslaEntity

PARALLEL_UPDATES = 1

DEFAULT_MAX_CURRENT = 32
# Lower values only take effect when they are sent twice.
MIN_RELIABLE_CURRENT = 5


@dataclass(frozen=True, kw_only=True)
class TeslaNumberDescription(NumberEntityDescription):
    """Number with its limits and its action."""

    value_fn: Callable[[VehicleSnapshot], int | None]
    min_fn: Callable[[VehicleSnapshot], int]
    max_fn: Callable[[VehicleSnapshot], int]
    set_fn: Callable[[TeslaVehicleCoordinator, int], Awaitable[None]]


async def _async_set_limit(coordinator: TeslaVehicleCoordinator, value: int) -> None:
    await coordinator.async_send_command(
        VehicleCommand.CHARGE_LIMIT,
        {"percent": value},
        expected={"charge": {"charge_limit": value}},
    )


async def _async_set_current(coordinator: TeslaVehicleCoordinator, value: int) -> None:
    for _ in range(2 if value < MIN_RELIABLE_CURRENT else 1):
        await coordinator.async_send_command(
            VehicleCommand.CHARGING_AMPS,
            {"charging_amps": value},
            expected={"charge": {"requested_current": value}},
        )


NUMBERS: tuple[TeslaNumberDescription, ...] = (
    TeslaNumberDescription(
        key="charge_limit",
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda data: data.charge.charge_limit,
        min_fn=lambda data: data.charge.charge_limit_min or 50,
        max_fn=lambda data: data.charge.charge_limit_max or 100,
        set_fn=_async_set_limit,
    ),
    TeslaNumberDescription(
        key="charging_current",
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=NumberDeviceClass.CURRENT,
        value_fn=lambda data: data.charge.requested_current,
        min_fn=lambda data: 0,
        max_fn=lambda data: data.charge.max_current or DEFAULT_MAX_CURRENT,
        set_fn=_async_set_current,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeslaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the numbers of all cars."""
    async_add_entities(
        TeslaNumber(coordinator, description)
        for coordinator in entry.runtime_data.coordinators.values()
        for description in NUMBERS
    )


class TeslaNumber(TeslaEntity, NumberEntity):
    """A setting of one car."""

    entity_description: TeslaNumberDescription
    _attr_native_step = 1

    @property
    def native_value(self) -> int | None:
        """Return the current setting."""
        return self.entity_description.value_fn(self.snapshot)

    @property
    def native_min_value(self) -> float:
        """Return the lowest value the car accepts."""
        return self.entity_description.min_fn(self.snapshot)

    @property
    def native_max_value(self) -> float:
        """Return the highest value the car accepts."""
        return self.entity_description.max_fn(self.snapshot)

    async def async_set_native_value(self, value: float) -> None:
        """Change the setting."""
        await self.entity_description.set_fn(self.coordinator, round(value))
