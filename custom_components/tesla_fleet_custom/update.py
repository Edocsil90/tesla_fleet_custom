"""Software updates of the car."""

from __future__ import annotations

from typing import Any

from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityDescription,
    UpdateEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import VehicleCommand
from .coordinator import TeslaConfigEntry
from .entity import TeslaEntity

PARALLEL_UPDATES = 1

INSTALLABLE = ("available", "scheduled")
INSTALLING = "installing"

SOFTWARE_UPDATE = UpdateEntityDescription(
    key="software_update", device_class=UpdateDeviceClass.FIRMWARE
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: TeslaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one update entity per car."""
    async_add_entities(
        TeslaUpdate(coordinator, SOFTWARE_UPDATE)
        for coordinator in entry.runtime_data.coordinators.values()
    )


def _without_hash(version: str | None) -> str | None:
    """Turn "2026.44.3 abcdef" into "2026.44.3"."""
    return version.split(" ", 1)[0] if version else None


class TeslaUpdate(TeslaEntity, UpdateEntity):
    """The software of one car."""

    @property
    def supported_features(self) -> UpdateEntityFeature:
        """Offer the installation once the update has been downloaded."""
        features = UpdateEntityFeature.PROGRESS
        if self.snapshot.body.update_status in INSTALLABLE:
            features |= UpdateEntityFeature.INSTALL
        return features

    @property
    def installed_version(self) -> str | None:
        """Return the installed version."""
        return _without_hash(self.snapshot.body.software_version)

    @property
    def latest_version(self) -> str | None:
        """Return the version of a pending update, if there is one."""
        body = self.snapshot.body
        if body.update_status is None:
            return self.installed_version
        return _without_hash(body.update_version) or self.installed_version

    @property
    def in_progress(self) -> bool:
        """Return True during the installation."""
        return self.snapshot.body.update_status == INSTALLING

    @property
    def update_percentage(self) -> int | None:
        """Return the progress of the installation."""
        return self.snapshot.body.update_percentage if self.in_progress else None

    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Start the installation now. The car cannot be used meanwhile."""
        await self.coordinator.async_send_command(
            VehicleCommand.SOFTWARE_UPDATE,
            {"offset_sec": 0},
            expected={"body": {"update_status": INSTALLING}},
        )
