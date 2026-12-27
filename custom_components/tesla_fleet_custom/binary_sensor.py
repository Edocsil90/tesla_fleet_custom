"""Binary sensors: connectivity, charging, schedules, doors, parking brake."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import VehicleSnapshot, VehicleState
from .coordinator import TeslaConfigEntry
from .entity import TeslaEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class TeslaBinarySensorDescription(BinarySensorEntityDescription):
    """Binary sensor whose value comes from the snapshot."""

    value_fn: Callable[[VehicleSnapshot], bool | None]
    attributes_fn: Callable[[VehicleSnapshot], dict[str, Any]] | None = None


BINARY_SENSORS: tuple[TeslaBinarySensorDescription, ...] = (
    TeslaBinarySensorDescription(
        key="online",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.state is VehicleState.ONLINE,
    ),
    TeslaBinarySensorDescription(
        key="asleep",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.state is VehicleState.ASLEEP,
    ),
    TeslaBinarySensorDescription(
        key="charge_cable",
        device_class=BinarySensorDeviceClass.PLUG,
        value_fn=lambda data: data.charge.cable_connected,
    ),
    TeslaBinarySensorDescription(
        key="charging",
        device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
        value_fn=lambda data: data.charge.is_charging,
    ),
    TeslaBinarySensorDescription(
        key="scheduled_charging",
        value_fn=lambda data: data.charge.scheduled_charging,
        attributes_fn=lambda data: {"start_time": data.charge.schedule_start},
    ),
    TeslaBinarySensorDescription(
        key="scheduled_departure",
        value_fn=lambda data: data.charge.scheduled_departure,
        attributes_fn=lambda data: {"departure_time": data.charge.departure_time},
    ),
    TeslaBinarySensorDescription(
        key="parking_brake",
        value_fn=lambda data: None if data.gear is None else data.gear == "p",
    ),
    TeslaBinarySensorDescription(
        key="user_present",
        device_class=BinarySensorDeviceClass.OCCUPANCY,
        value_fn=lambda data: data.body.user_present,
    ),
    TeslaBinarySensorDescription(
        key="door_driver_front",
        device_class=BinarySensorDeviceClass.DOOR,
        value_fn=lambda data: data.body.door_driver_front,
    ),
    TeslaBinarySensorDescription(
        key="door_driver_rear",
        device_class=BinarySensorDeviceClass.DOOR,
        value_fn=lambda data: data.body.door_driver_rear,
    ),
    TeslaBinarySensorDescription(
        key="door_passenger_front",
        device_class=BinarySensorDeviceClass.DOOR,
        value_fn=lambda data: data.body.door_passenger_front,
    ),
    TeslaBinarySensorDescription(
        key="door_passenger_rear",
        device_class=BinarySensorDeviceClass.DOOR,
        value_fn=lambda data: data.body.door_passenger_rear,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeslaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the binary sensors of all cars."""
    async_add_entities(
        TeslaBinarySensor(coordinator, description)
        for coordinator in entry.runtime_data.coordinators.values()
        for description in BINARY_SENSORS
    )


class TeslaBinarySensor(TeslaEntity, BinarySensorEntity):
    """A binary sensor of one car."""

    entity_description: TeslaBinarySensorDescription

    @property
    def is_on(self) -> bool | None:
        """Return the state."""
        return self.entity_description.value_fn(self.snapshot)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return details of a schedule."""
        if self.entity_description.attributes_fn is None:
            return None
        return self.entity_description.attributes_fn(self.snapshot)
