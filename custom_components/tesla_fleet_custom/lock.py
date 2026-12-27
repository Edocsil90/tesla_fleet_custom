"""Locks: the doors and the latch of the charge port."""

from __future__ import annotations

from typing import Any

from homeassistant.components.lock import LockEntity, LockEntityDescription
from homeassistant.const import ATTR_CODE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import VehicleCommand
from .const import DOMAIN
from .coordinator import TeslaConfigEntry, TeslaVehicleCoordinator
from .entity import TeslaEntity
from .security import PinGuard

PARALLEL_UPDATES = 1

DOORS = LockEntityDescription(key="doors")
CHARGE_PORT_LATCH = LockEntityDescription(key="charge_port_latch")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeslaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the locks of all cars."""
    entities: list[LockEntity] = []
    for coordinator in entry.runtime_data.coordinators.values():
        entities.append(TeslaDoorLock(coordinator, entry.runtime_data.pin_guard))
        entities.append(TeslaChargePortLatch(coordinator, CHARGE_PORT_LATCH))
    async_add_entities(entities)


class TeslaDoorLock(TeslaEntity, LockEntity):
    """Door lock. Unlocking always needs the PIN."""

    # Makes the dashboard ask for a code. Home Assistant checks the format for
    # locking too, so it has to accept an empty code; unlocking without a
    # correct one is refused by the PIN guard.
    _attr_code_format = r"^(\d{4,8})?$"

    def __init__(
        self, coordinator: TeslaVehicleCoordinator, pin_guard: PinGuard
    ) -> None:
        """Initialize the lock."""
        super().__init__(coordinator, DOORS)
        self._pin_guard = pin_guard

    @property
    def is_locked(self) -> bool | None:
        """Return True if the doors are locked."""
        return self.snapshot.body.locked

    async def async_lock(self, **kwargs: Any) -> None:
        """Lock the doors. No PIN needed."""
        await self.coordinator.async_send_command(
            VehicleCommand.DOOR_LOCK, expected={"body": {"locked": True}}
        )

    async def async_unlock(self, **kwargs: Any) -> None:
        """Check the PIN and unlock the doors."""
        await self._pin_guard.async_require(kwargs.get(ATTR_CODE))
        await self.coordinator.async_send_command(
            VehicleCommand.DOOR_UNLOCK, expected={"body": {"locked": False}}
        )


class TeslaChargePortLatch(TeslaEntity, LockEntity):
    """Latch that holds the charge cable."""

    @property
    def is_locked(self) -> bool | None:
        """Return True while the latch is engaged."""
        return self.snapshot.charge.port_latched

    async def async_lock(self, **kwargs: Any) -> None:
        """Explain that the latch cannot be engaged remotely."""
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="latch_locks_itself"
        )

    async def async_unlock(self, **kwargs: Any) -> None:
        """Release the cable. The car does that when the port is opened."""
        await self.coordinator.async_send_command(
            VehicleCommand.CHARGE_PORT_OPEN,
            expected={"charge": {"port_latch": "Disengaged"}},
        )
