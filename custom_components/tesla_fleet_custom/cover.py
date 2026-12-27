"""Covers: frunk, trunk, charge port, windows and sunroof."""

from __future__ import annotations

from abc import abstractmethod
import time
from typing import Any

from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntity,
    CoverEntityDescription,
    CoverEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import VehicleCommand
from .const import DOMAIN
from .coordinator import TeslaConfigEntry, TeslaVehicleCoordinator
from .entity import TeslaEntity, async_add_when_supported
from .security import PinGuard

PARALLEL_UPDATES = 1

OPEN_AND_CLOSE = CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE

# A powered liftgate takes several seconds to open or close.
TRUNK_MOVE_SECONDS = 15

FRUNK = CoverEntityDescription(key="frunk", device_class=CoverDeviceClass.DOOR)
TRUNK = CoverEntityDescription(key="trunk", device_class=CoverDeviceClass.DOOR)
CHARGE_PORT = CoverEntityDescription(
    key="charge_port", device_class=CoverDeviceClass.DOOR
)
WINDOWS = CoverEntityDescription(key="windows", device_class=CoverDeviceClass.WINDOW)
SUN_ROOF = CoverEntityDescription(key="sun_roof", device_class=CoverDeviceClass.WINDOW)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeslaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the covers of all cars."""
    guard = entry.runtime_data.pin_guard
    async_add_entities(
        entity
        for coordinator in entry.runtime_data.coordinators.values()
        for entity in (
            TeslaFrunk(coordinator, FRUNK, guard),
            TeslaTrunk(coordinator, TRUNK, guard),
            TeslaWindows(coordinator, WINDOWS, guard),
            TeslaChargePort(coordinator, CHARGE_PORT, None),
        )
    )
    for coordinator in entry.runtime_data.coordinators.values():
        async_add_when_supported(
            entry,
            coordinator,
            async_add_entities,
            [
                (
                    lambda data: bool(data.config.sun_roof),
                    TeslaSunRoof(coordinator, SUN_ROOF, guard),
                )
            ],
        )


class TeslaCover(TeslaEntity, CoverEntity):
    """A cover. With a PIN guard, opening it needs the PIN."""

    def __init__(
        self,
        coordinator: TeslaVehicleCoordinator,
        description: CoverEntityDescription,
        pin_guard: PinGuard | None,
    ) -> None:
        """Initialize the cover."""
        super().__init__(coordinator, description)
        self._pin_guard = pin_guard

    @abstractmethod
    async def _async_open(self) -> None:
        """Open the cover. The PIN has been checked."""

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Handle cover.open_cover, which cannot carry a PIN."""
        await self.async_open_with_pin(None)

    async def async_open_with_pin(self, pin: str | None) -> None:
        """Handle tesla_fleet_custom.open_with_pin."""
        if self._pin_guard is not None:
            await self._pin_guard.async_require(pin)
        await self._async_open()


class TeslaFrunk(TeslaCover):
    """Front trunk. It can only be closed by hand."""

    _attr_supported_features = CoverEntityFeature.OPEN

    @property
    def is_closed(self) -> bool | None:
        """Return True if the frunk is closed."""
        is_open = self.snapshot.body.frunk_open
        return None if is_open is None else not is_open

    async def _async_open(self) -> None:
        await self.coordinator.async_send_command(
            VehicleCommand.ACTUATE_TRUNK,
            {"which_trunk": "front"},
            expected={"body": {"frunk_open": True}},
        )


class TeslaTrunk(TeslaCover):
    """Rear trunk. One command toggles it, so the position is checked first."""

    _moving_to_open: bool | None = None
    _moving_until = 0.0

    @property
    def supported_features(self) -> CoverEntityFeature:
        """Allow closing only with a powered liftgate."""
        if self.snapshot.config.powered_liftgate:
            return OPEN_AND_CLOSE
        return CoverEntityFeature.OPEN

    @property
    def is_closed(self) -> bool | None:
        """Return True if the trunk is closed."""
        is_open = self.snapshot.body.trunk_open
        return None if is_open is None else not is_open

    async def _async_open(self) -> None:
        await self._async_move(to_open=True)

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the trunk.

        Only sent if the car confirms that the trunk is open. Otherwise the
        toggle would open it, and nobody has given a PIN for that.
        """
        await self._async_move(to_open=False)

    async def _async_move(self, *, to_open: bool) -> None:
        # Until it arrives the car reports the old position, and a second
        # command would stop or reverse it halfway.
        if self._moving_to_open is to_open and time.monotonic() < self._moving_until:
            return
        snapshot = await self.coordinator.async_get_confirmed_data()
        if snapshot.body.trunk_open is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="trunk_state_unknown"
            )
        if snapshot.body.trunk_open is to_open:
            return
        await self.coordinator.async_send_command(
            VehicleCommand.ACTUATE_TRUNK,
            {"which_trunk": "rear"},
            expected={"body": {"trunk_open": to_open}},
        )
        self._moving_to_open = to_open
        self._moving_until = time.monotonic() + TRUNK_MOVE_SECONDS


class TeslaChargePort(TeslaCover):
    """Charge port door. It gives no access to the car, so it needs no PIN."""

    _attr_supported_features = OPEN_AND_CLOSE

    @property
    def is_closed(self) -> bool | None:
        """Return True if the charge port is closed."""
        is_open = self.snapshot.charge.port_door_open
        return None if is_open is None else not is_open

    async def _async_open(self) -> None:
        await self.coordinator.async_send_command(
            VehicleCommand.CHARGE_PORT_OPEN,
            expected={"charge": {"port_door_open": True}},
        )

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the charge port."""
        await self.coordinator.async_send_command(
            VehicleCommand.CHARGE_PORT_CLOSE,
            expected={"charge": {"port_door_open": False}},
        )


class TeslaWindows(TeslaCover):
    """All windows. Opening vents them a few centimetres."""

    _attr_supported_features = OPEN_AND_CLOSE

    @property
    def is_closed(self) -> bool | None:
        """Return True if all windows are closed."""
        is_open = self.snapshot.body.windows_open
        return None if is_open is None else not is_open

    async def _async_open(self) -> None:
        await self._async_control("vent", is_open=True)

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close all windows."""
        await self._async_control("close", is_open=False)

    async def _async_control(self, action: str, *, is_open: bool) -> None:
        drive = self.snapshot.drive
        await self.coordinator.async_send_command(
            VehicleCommand.WINDOW_CONTROL,
            {
                "command": action,
                # Cars without command signing only close their windows if the
                # request comes from nearby.
                "lat": drive.latitude or 0,
                "lon": drive.longitude or 0,
            },
            expected={
                "body": {
                    "window_driver_front": is_open,
                    "window_driver_rear": is_open,
                    "window_passenger_front": is_open,
                    "window_passenger_rear": is_open,
                }
            },
        )


class TeslaSunRoof(TeslaCover):
    """Sunroof of older Model S. Opening vents it."""

    _attr_supported_features = OPEN_AND_CLOSE

    @property
    def is_closed(self) -> bool | None:
        """Return True if the sunroof is closed."""
        state = self.snapshot.body.sun_roof_state
        return None if state is None else state == "closed"

    async def _async_open(self) -> None:
        await self._async_control("vent", expected="vent")

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close the sunroof."""
        await self._async_control("close", expected="closed")

    async def _async_control(self, action: str, *, expected: str) -> None:
        await self.coordinator.async_send_command(
            VehicleCommand.SUN_ROOF,
            {"state": action},
            expected={"body": {"sun_roof_state": expected}},
        )
