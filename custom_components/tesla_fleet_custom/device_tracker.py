"""Device trackers: position of the car and destination of the active route."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.device_tracker import (
    TrackerEntity,
    TrackerEntityDescription,
)
from homeassistant.const import ATTR_LATITUDE, ATTR_LONGITUDE
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .api import VehicleSnapshot
from .coordinator import TeslaConfigEntry, TeslaVehicleCoordinator
from .entity import TeslaEntity

PARALLEL_UPDATES = 0

type Position = tuple[float | None, float | None]


@dataclass(frozen=True, kw_only=True)
class TeslaTrackerDescription(TrackerEntityDescription):
    """Tracker whose position comes from the snapshot."""

    position_fn: Callable[[VehicleSnapshot], Position]
    attributes_fn: Callable[[VehicleSnapshot], dict[str, Any]]
    restore: bool


TRACKERS: tuple[TeslaTrackerDescription, ...] = (
    TeslaTrackerDescription(
        key="location",
        position_fn=lambda data: (data.drive.latitude, data.drive.longitude),
        attributes_fn=lambda data: {"heading": data.drive.heading},
        restore=True,
    ),
    TeslaTrackerDescription(
        key="route_destination",
        position_fn=lambda data: (
            data.drive.route_latitude,
            data.drive.route_longitude,
        ),
        attributes_fn=lambda data: {"destination": data.drive.route_destination},
        restore=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeslaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the trackers of all cars."""
    async_add_entities(
        TeslaTracker(coordinator, description)
        for coordinator in entry.runtime_data.coordinators.values()
        for description in TRACKERS
    )


class TeslaTracker(TeslaEntity, TrackerEntity, RestoreEntity):
    """A position on the map."""

    entity_description: TeslaTrackerDescription

    def __init__(
        self, coordinator: TeslaVehicleCoordinator, description: TeslaTrackerDescription
    ) -> None:
        """Initialize the tracker."""
        super().__init__(coordinator, description)
        self._restored: Position = (None, None)

    async def async_added_to_hass(self) -> None:
        """Load the position from before the restart."""
        await super().async_added_to_hass()
        if (
            not self.entity_description.restore
            or (last := await self.async_get_last_state()) is None
        ):
            return
        latitude = last.attributes.get(ATTR_LATITUDE)
        longitude = last.attributes.get(ATTR_LONGITUDE)
        if isinstance(latitude, (int, float)) and isinstance(longitude, (int, float)):
            self._restored = (latitude, longitude)

    @property
    def _position(self) -> Position:
        position = self.entity_description.position_fn(self.snapshot)
        return self._restored if None in position else position

    @property
    def latitude(self) -> float | None:
        """Return the latitude."""
        return self._position[0]

    @property
    def longitude(self) -> float | None:
        """Return the longitude."""
        return self._position[1]

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return details of the position."""
        return self.entity_description.attributes_fn(self.snapshot)
