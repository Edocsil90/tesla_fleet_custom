"""Sleep-aware data update coordinator, one per vehicle."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    MqttUpdate,
    SectionUpdates,
    TeslaApiError,
    TeslaAuthError,
    TeslaCommandError,
    TeslaFleetClient,
    TeslaMateListener,
    TeslaRateLimitError,
    TeslaSigningRequiredError,
    TeslaVehicleUnavailableError,
    VehicleCommand,
    VehicleSnapshot,
    VehicleState,
    VehicleSummary,
)
from .const import (
    COMMAND_REFRESH_DELAY,
    CONF_ACTIVE_INTERVAL,
    CONF_POLLING_DISABLED,
    CONF_SLEEP_WINDOW,
    DEFAULT_ACTIVE_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SLEEP_WINDOW,
    DOMAIN,
    IDLE_POLLS_BEFORE_SLEEP,
    MQTT_REST_INTERVAL,
    WAKE_POLL_INTERVAL,
    WAKE_TIMEOUT,
)
from .security import PinGuard, get_logger

_LOGGER = get_logger(__name__)


@dataclass(slots=True)
class TeslaRuntimeData:
    """Objects shared by the platforms of one config entry."""

    client: TeslaFleetClient
    coordinators: dict[str, TeslaVehicleCoordinator]
    pin_guard: PinGuard
    mqtt: TeslaMateListener | None = None


type TeslaConfigEntry = ConfigEntry[TeslaRuntimeData]


class TeslaVehicleCoordinator(DataUpdateCoordinator[VehicleSnapshot]):
    """Poll one car without keeping it awake.

    Every cycle first reads the connectivity, which does not disturb the car.
    vehicle_data is only requested while the car is online, and once nothing is
    happening the requests stop for the length of the sleep window, so that the
    car can fall asleep.
    """

    config_entry: TeslaConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: TeslaConfigEntry,
        client: TeslaFleetClient,
        summary: VehicleSummary,
        mqtt_active: Callable[[], bool],
    ) -> None:
        """Initialize with the identity from the vehicle list."""
        self.vin = summary.vin
        self._client = client
        self._mqtt_active = mqtt_active
        self._scan_interval: int = entry.options.get(
            CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
        )
        self._active_interval: int = entry.options.get(
            CONF_ACTIVE_INTERVAL, DEFAULT_ACTIVE_INTERVAL
        )
        self._sleep_window: int = entry.options.get(
            CONF_SLEEP_WINDOW, DEFAULT_SLEEP_WINDOW
        )
        self._idle_polls = 0
        self._quiet_until: float | None = None
        self._force_next = False
        self._wake_lock = asyncio.Lock()
        self._cancel_delayed_refresh: CALLBACK_TYPE | None = None
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} vehicle",
            always_update=False,
        )
        self.data = VehicleSnapshot(summary=summary)
        self.update_interval = self._next_interval()

    # --- State for the entities ----------------------------------------------

    @property
    def polling_enabled(self) -> bool:
        """Return True unless the user switched polling off for this car."""
        return self.vin not in self.config_entry.data.get(CONF_POLLING_DISABLED, [])

    @property
    def mqtt_active(self) -> bool:
        """Return True while TeslaMate delivers data for this car."""
        return self._mqtt_active()

    # --- Polling -------------------------------------------------------------

    def _next_interval(self) -> timedelta | None:
        """Return the time until the next cycle, None to stop polling."""
        if not self.polling_enabled:
            return None
        seconds = self._active_interval if self.data.is_busy else self._scan_interval
        if self.data.state is not VehicleState.ONLINE:
            seconds = self._scan_interval
        if self.mqtt_active:
            seconds = max(seconds, MQTT_REST_INTERVAL)
        return timedelta(seconds=seconds)

    def _should_let_sleep(self) -> bool:
        """Return True while the car must not get vehicle_data requests."""
        return self._quiet_until is not None and time.monotonic() < self._quiet_until

    def _track_idle(self) -> None:
        """Start the sleep window once nothing has happened for a while."""
        if self.data.is_kept_awake:
            self._idle_polls = 0
            self._quiet_until = None
            return
        self._idle_polls += 1
        if self._sleep_window and self._idle_polls >= IDLE_POLLS_BEFORE_SLEEP:
            self._quiet_until = time.monotonic() + self._sleep_window

    @callback
    def _set_state(self, state: VehicleState) -> None:
        """Store a new connectivity and adapt the idle tracking."""
        previous = self.data.state
        self.data = self.data.with_state(state)
        if state is VehicleState.ONLINE and previous is not VehicleState.ONLINE:
            # The car woke up. One poll shows why; if there is no reason, it is
            # left alone again right away.
            self._idle_polls = IDLE_POLLS_BEFORE_SLEEP - 1
            self._quiet_until = None

    async def _async_update_data(self) -> VehicleSnapshot:
        """Run one polling cycle."""
        force, self._force_next = self._force_next, False
        if not force and not self.polling_enabled:
            self.update_interval = None
            return self.data
        try:
            await self._async_poll(force)
        except TeslaAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except TeslaRateLimitError as err:
            raise UpdateFailed(str(err), retry_after=err.retry_after) from err
        except TeslaApiError as err:
            raise UpdateFailed(str(err)) from err
        finally:
            self.update_interval = self._next_interval()
        return self.data

    async def _async_poll(self, force: bool) -> None:
        """Read the state and, if that is harmless, the live data.

        self.data is read again after every request, because MQTT messages and
        commands may have changed it in the meantime.
        """
        summary = await self._client.async_get_vehicle(self.data.summary)
        self._set_state(summary.state)
        if summary.state is not VehicleState.ONLINE:
            return
        if not force and self._should_let_sleep():
            _LOGGER.debug("Car is idle, not disturbing it")
            return
        try:
            payload = await self._client.async_get_vehicle_data(summary)
        except TeslaVehicleUnavailableError:
            # It fell asleep or lost its connection between the two requests.
            self._set_state(VehicleState.OFFLINE)
            return
        self.data = self.data.merged_with_api(payload)
        self._track_idle()

    async def async_force_refresh(self) -> None:
        """Read the live data now, even inside the sleep window.

        A sleeping car is not woken up.
        """
        self._force_next = True
        await self.async_refresh()

    async def async_set_polling(self, enabled: bool) -> None:
        """Switch polling on or off for this car and remember it."""
        disabled = set(self.config_entry.data.get(CONF_POLLING_DISABLED, []))
        if enabled:
            disabled.discard(self.vin)
        else:
            disabled.add(self.vin)
        self.hass.config_entries.async_update_entry(
            self.config_entry,
            data={**self.config_entry.data, CONF_POLLING_DISABLED: sorted(disabled)},
        )
        self.update_interval = self._next_interval()
        # Also replaces the timer that is already running.
        await self.async_refresh()

    # --- Push updates --------------------------------------------------------

    @callback
    def async_apply_mqtt(self, update: MqttUpdate) -> None:
        """Merge a batch from TeslaMate."""
        previous = self.data
        if update.state is not None:
            self._set_state(update.state)
        self._merge(previous, update.sections)

    @callback
    def _merge(self, previous: VehicleSnapshot, updates: SectionUpdates) -> None:
        self.data = self.data.merged_with_values(updates)
        # async_set_updated_data would restart the timer on every message, and
        # the safety net poll would never run.
        if self.data != previous:
            self.async_update_listeners()

    # --- Commands ------------------------------------------------------------

    async def async_wake_up(self) -> None:
        """Wake the car up and wait until it is online."""
        try:
            await self._async_ensure_online()
        except TeslaApiError as err:
            raise self._translate(err) from err
        await self.async_force_refresh()

    async def async_send_command(
        self,
        command: VehicleCommand,
        params: Mapping[str, Any] | None = None,
        *,
        expected: SectionUpdates | None = None,
    ) -> None:
        """Send a command, waking the car up first if necessary.

        expected holds the values the command should lead to. They are shown
        right away and confirmed by a poll a few seconds later.
        """
        try:
            if not self._client.uses_bluetooth(command):
                await self._async_ensure_online()
            await self._client.async_command(self.data.summary, command, params)
        except TeslaApiError as err:
            raise self._translate(err) from err
        if expected is not None:
            self._merge(self.data, expected)
        self._schedule_forced_refresh()

    async def async_get_confirmed_data(self) -> VehicleSnapshot:
        """Return data read from the car just now, waking it up if necessary.

        It holds only what this answer contains. What the answer leaves out is
        None, not the last known value, which may be old or come from MQTT.
        """
        try:
            await self._async_ensure_online()
            payload = await self._client.async_get_vehicle_data(self.data.summary)
            confirmed = VehicleSnapshot(self.data.summary).merged_with_api(payload)
            self.data = self.data.merged_with_api(payload)
        except TeslaApiError as err:
            raise self._translate(err) from err
        self.async_update_listeners()
        return confirmed

    async def _async_ensure_online(self) -> None:
        """Return once the car is online, or raise."""
        async with self._wake_lock:
            summary = await self._client.async_get_vehicle(self.data.summary)
            if summary.state is not VehicleState.ONLINE:
                _LOGGER.debug("Waking the car up")
                await self._client.async_wake_up(summary)
                summary = await self._async_wait_until_online(summary)
            self._set_state(summary.state)

    async def _async_wait_until_online(self, summary: VehicleSummary) -> VehicleSummary:
        deadline = time.monotonic() + WAKE_TIMEOUT
        while time.monotonic() < deadline:
            await asyncio.sleep(WAKE_POLL_INTERVAL)
            summary = await self._client.async_get_vehicle(summary)
            if summary.state is VehicleState.ONLINE:
                return summary
        raise TeslaVehicleUnavailableError("the car did not wake up")

    def _translate(self, err: TeslaApiError) -> HomeAssistantError:
        """Turn a client error into one the user can read."""
        placeholders = {"error": str(err)}
        if isinstance(err, TeslaAuthError):
            self.config_entry.async_start_reauth(self.hass)
            key = "auth_failed"
        elif isinstance(err, TeslaSigningRequiredError):
            key = "signing_required"
        elif isinstance(err, TeslaVehicleUnavailableError):
            key = "vehicle_unavailable"
        elif isinstance(err, TeslaCommandError):
            key = "command_refused"
        else:
            key = "request_failed"
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=key,
            translation_placeholders=placeholders,
        )

    @callback
    def _schedule_forced_refresh(self) -> None:
        """Confirm the result of a command shortly after it."""
        self._cancel_forced_refresh()

        async def refresh(_now: datetime) -> None:
            self._cancel_delayed_refresh = None
            await self.async_force_refresh()

        self._cancel_delayed_refresh = async_call_later(
            self.hass, COMMAND_REFRESH_DELAY, refresh
        )

    @callback
    def _cancel_forced_refresh(self) -> None:
        if self._cancel_delayed_refresh is not None:
            self._cancel_delayed_refresh()
            self._cancel_delayed_refresh = None

    async def async_shutdown(self) -> None:
        """Stop all timers."""
        self._cancel_forced_refresh()
        await super().async_shutdown()
