"""Sensors: battery, range, charging, temperatures, odometer, tires, route."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfLength,
    UnitOfPower,
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .api import VehicleSnapshot
from .coordinator import TeslaConfigEntry, TeslaVehicleCoordinator
from .entity import TeslaEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class TeslaSensorDescription(SensorEntityDescription):
    """Sensor whose value comes from the snapshot."""

    value_fn: Callable[[VehicleSnapshot], StateType | datetime]


def _range(
    key: str, value_fn: Callable[[VehicleSnapshot], StateType], *, enabled: bool = True
) -> TeslaSensorDescription:
    return TeslaSensorDescription(
        key=key,
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        entity_registry_enabled_default=enabled,
        value_fn=value_fn,
    )


def _temperature(
    key: str, value_fn: Callable[[VehicleSnapshot], StateType]
) -> TeslaSensorDescription:
    return TeslaSensorDescription(
        key=key,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=value_fn,
    )


def _tire_pressure(
    key: str, value_fn: Callable[[VehicleSnapshot], StateType]
) -> TeslaSensorDescription:
    return TeslaSensorDescription(
        key=key,
        native_unit_of_measurement=UnitOfPressure.BAR,
        device_class=SensorDeviceClass.PRESSURE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=value_fn,
    )


SENSORS: tuple[TeslaSensorDescription, ...] = (
    # Battery
    TeslaSensorDescription(
        key="battery_level",
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.charge.battery_level,
    ),
    TeslaSensorDescription(
        key="usable_battery_level",
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        entity_registry_enabled_default=False,
        value_fn=lambda data: data.charge.usable_battery_level,
    ),
    _range("rated_range", lambda data: data.charge.rated_range),
    _range("estimated_range", lambda data: data.charge.estimated_range),
    _range("ideal_range", lambda data: data.charge.ideal_range, enabled=False),
    # Charging
    TeslaSensorDescription(
        key="charging_state",
        device_class=SensorDeviceClass.ENUM,
        options=[
            "disconnected",
            "no_power",
            "starting",
            "charging",
            "complete",
            "stopped",
        ],
        value_fn=lambda data: data.charge.charging_state,
    ),
    TeslaSensorDescription(
        key="charger_power",
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.charge.charger_power,
    ),
    TeslaSensorDescription(
        key="charge_rate",
        native_unit_of_measurement=UnitOfSpeed.KILOMETERS_PER_HOUR,
        device_class=SensorDeviceClass.SPEED,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        value_fn=lambda data: data.charge.charge_rate,
    ),
    TeslaSensorDescription(
        key="charger_current",
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.charge.charger_current,
    ),
    TeslaSensorDescription(
        key="charger_voltage",
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.charge.charger_voltage,
    ),
    TeslaSensorDescription(
        key="charge_energy_added",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
        value_fn=lambda data: data.charge.energy_added,
    ),
    TeslaSensorDescription(
        key="time_to_full_charge",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
        suggested_display_precision=0,
        value_fn=lambda data: data.charge.minutes_to_full,
    ),
    TeslaSensorDescription(
        key="charge_limit",
        native_unit_of_measurement=PERCENTAGE,
        value_fn=lambda data: data.charge.charge_limit,
    ),
    # Climate
    _temperature("inside_temperature", lambda data: data.climate.inside_temp),
    _temperature("outside_temperature", lambda data: data.climate.outside_temp),
    # Driving
    TeslaSensorDescription(
        key="odometer",
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=0,
        value_fn=lambda data: data.body.odometer,
    ),
    TeslaSensorDescription(
        key="gear",
        device_class=SensorDeviceClass.ENUM,
        options=["p", "r", "n", "d"],
        value_fn=lambda data: data.gear,
    ),
    TeslaSensorDescription(
        key="speed",
        native_unit_of_measurement=UnitOfSpeed.KILOMETERS_PER_HOUR,
        device_class=SensorDeviceClass.SPEED,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        # The API reports no speed while the car is parked.
        value_fn=lambda data: (
            0 if data.drive.speed is None and data.gear == "p" else data.drive.speed
        ),
    ),
    TeslaSensorDescription(
        key="power",
        native_unit_of_measurement=UnitOfPower.KILO_WATT,
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda data: data.drive.power,
    ),
    # Tires
    _tire_pressure(
        "tire_pressure_front_left", lambda data: data.body.pressure_front_left
    ),
    _tire_pressure(
        "tire_pressure_front_right", lambda data: data.body.pressure_front_right
    ),
    _tire_pressure(
        "tire_pressure_rear_left", lambda data: data.body.pressure_rear_left
    ),
    _tire_pressure(
        "tire_pressure_rear_right", lambda data: data.body.pressure_rear_right
    ),
    # Active route
    TeslaSensorDescription(
        key="route_time_to_arrival",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
        suggested_display_precision=0,
        value_fn=lambda data: data.drive.route_minutes,
    ),
    _range("route_distance_to_arrival", lambda data: data.drive.route_distance),
    # Software and state of the data
    TeslaSensorDescription(
        key="last_update",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.last_update,
    ),
    TeslaSensorDescription(
        key="software_version",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.body.software_version,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeslaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors of all cars."""
    async_add_entities(
        TeslaSensor(coordinator, description)
        for coordinator in entry.runtime_data.coordinators.values()
        for description in SENSORS
    )


class TeslaSensor(TeslaEntity, RestoreSensor):
    """A sensor that keeps its last value while the car sleeps.

    After a restart of Home Assistant the car is not woken up; the value from
    before the restart is shown until the first live data arrives.
    """

    entity_description: TeslaSensorDescription

    def __init__(
        self, coordinator: TeslaVehicleCoordinator, description: TeslaSensorDescription
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator, description)
        self._restored: StateType | datetime = None

    async def async_added_to_hass(self) -> None:
        """Load the value from before the restart."""
        await super().async_added_to_hass()
        if (last := await self.async_get_last_sensor_data()) is None:
            return
        value = last.native_value
        options = self.entity_description.options
        if isinstance(value, (str, int, float, datetime)) and (
            options is None or value in options
        ):
            self._restored = value

    @property
    def native_value(self) -> StateType | datetime:
        """Return the live value, or the restored one before any live data."""
        value = self.entity_description.value_fn(self.snapshot)
        if value is None and self.snapshot.last_update is None:
            return self._restored
        return value
