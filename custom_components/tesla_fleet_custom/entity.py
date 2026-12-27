"""Base class of all entities."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import VehicleSnapshot
from .const import DOMAIN, MANUFACTURER
from .coordinator import TeslaConfigEntry, TeslaVehicleCoordinator

# Fourth character of the VIN.
MODELS = {
    "S": "Model S",
    "3": "Model 3",
    "X": "Model X",
    "Y": "Model Y",
    "C": "Cybertruck",
    "R": "Roadster",
    "T": "Semi",
}


class TeslaEntity(CoordinatorEntity[TeslaVehicleCoordinator]):
    """An entity of one car."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: TeslaVehicleCoordinator, description: EntityDescription
    ) -> None:
        """Set the identity from the VIN and the entity key."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.vin}_{description.key}"
        self._attr_translation_key = description.key
        model = MODELS.get(coordinator.vin[3])
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.vin)},
            manufacturer=MANUFACTURER,
            model=model,
            name=coordinator.data.summary.name or model or MANUFACTURER,
            sw_version=coordinator.data.body.software_version,
        )

    @property
    def snapshot(self) -> VehicleSnapshot:
        """Return the current data of the car."""
        return self.coordinator.data

    @property
    def available(self) -> bool:
        """Stay available while either REST or MQTT works."""
        return super().available or self.coordinator.mqtt_active


@callback
def async_add_when_supported(
    entry: TeslaConfigEntry,
    coordinator: TeslaVehicleCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
    candidates: Sequence[tuple[Callable[[VehicleSnapshot], bool], TeslaEntity]],
) -> None:
    """Add entities for optional equipment once the car has reported it.

    A car that sleeps while Home Assistant starts does so much later.
    """
    waiting = list(candidates)

    @callback
    def check() -> None:
        if not waiting or coordinator.data.last_update is None:
            return
        ready = [item for item in waiting if item[0](coordinator.data)]
        if ready:
            waiting[:] = [item for item in waiting if item not in ready]
            async_add_entities([entity for _, entity in ready])

    entry.async_on_unload(coordinator.async_add_listener(check))
    check()
