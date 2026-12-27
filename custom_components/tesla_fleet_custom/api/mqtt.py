"""Optional live updates from TeslaMate through Home Assistant's MQTT client."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
import json
import re
from typing import TYPE_CHECKING, Any, Final

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later

from ..security import get_logger
from .models import SectionUpdates, VehicleState, number

if TYPE_CHECKING:
    from homeassistant.components.mqtt import ReceiveMessage

_LOGGER = get_logger(__name__)

BATCH_SECONDS: Final = 1.0
MAX_PAYLOAD_LENGTH: Final = 8192
_CAR_ID_RE: Final = re.compile(r"[0-9]{1,9}")

# TeslaMate's states. "start" and "unavailable" say nothing about the car.
STATE_MAP: Final[dict[str, VehicleState]] = {
    "online": VehicleState.ONLINE,
    "driving": VehicleState.ONLINE,
    "charging": VehicleState.ONLINE,
    "updating": VehicleState.ONLINE,
    "suspended": VehicleState.ONLINE,
    "asleep": VehicleState.ASLEEP,
    "offline": VehicleState.OFFLINE,
}

# Topic -> section and field of VehicleSnapshot. TeslaMate already publishes in
# the units of the models.
TOPIC_MAP: Final[dict[str, tuple[str, str]]] = {
    "battery_level": ("charge", "battery_level"),
    "usable_battery_level": ("charge", "usable_battery_level"),
    "charge_limit_soc": ("charge", "charge_limit"),
    "charge_current_request": ("charge", "requested_current"),
    "charge_current_request_max": ("charge", "max_current"),
    "rated_battery_range_km": ("charge", "rated_range"),
    "est_battery_range_km": ("charge", "estimated_range"),
    "ideal_battery_range_km": ("charge", "ideal_range"),
    "charging_state": ("charge", "raw_charging_state"),
    "charger_power": ("charge", "charger_power"),
    "charger_actual_current": ("charge", "charger_current"),
    "charger_voltage": ("charge", "charger_voltage"),
    "charge_energy_added": ("charge", "energy_added"),
    "charge_port_door_open": ("charge", "port_door_open"),
    "inside_temp": ("climate", "inside_temp"),
    "outside_temp": ("climate", "outside_temp"),
    "is_climate_on": ("climate", "is_on"),
    "climate_keeper_mode": ("climate", "keeper_mode"),
    "shift_state": ("drive", "shift_state"),
    "speed": ("drive", "speed"),
    "power": ("drive", "power"),
    "heading": ("drive", "heading"),
    "locked": ("body", "locked"),
    "sentry_mode": ("body", "sentry_mode"),
    "is_user_present": ("body", "user_present"),
    "odometer": ("body", "odometer"),
    "version": ("body", "software_version"),
    "driver_front_door_open": ("body", "door_driver_front"),
    "driver_rear_door_open": ("body", "door_driver_rear"),
    "passenger_front_door_open": ("body", "door_passenger_front"),
    "passenger_rear_door_open": ("body", "door_passenger_rear"),
    "frunk_open": ("body", "frunk_open"),
    "trunk_open": ("body", "trunk_open"),
    "driver_front_window_open": ("body", "window_driver_front"),
    "driver_rear_window_open": ("body", "window_driver_rear"),
    "passenger_front_window_open": ("body", "window_passenger_front"),
    "passenger_rear_window_open": ("body", "window_passenger_rear"),
    "tpms_pressure_fl": ("body", "pressure_front_left"),
    "tpms_pressure_fr": ("body", "pressure_front_right"),
    "tpms_pressure_rl": ("body", "pressure_rear_left"),
    "tpms_pressure_rr": ("body", "pressure_rear_right"),
}


@dataclass(frozen=True, slots=True)
class MqttUpdate:
    """A batch of changes for one car."""

    state: VehicleState | None
    sections: SectionUpdates


@dataclass(slots=True)
class _Car:
    """Subscription and pending changes of one car."""

    car_id: int
    unsubscribe: CALLBACK_TYPE | None = None
    healthy: bool = True
    seen: bool = False
    state: VehicleState | None = None
    sections: dict[str, dict[str, Any]] = field(default_factory=dict)
    cancel_flush: CALLBACK_TYPE | None = None


def _parse_json_object(payload: str) -> Mapping[str, Any]:
    """Parse a JSON object or raise ValueError."""
    try:
        data = json.loads(payload)
    except RecursionError as err:
        raise ValueError("nested too deeply") from err
    if not isinstance(data, Mapping):
        raise ValueError("not a JSON object")
    return data


class TeslaMateListener:
    """Subscribe to TeslaMate and hand over validated, batched changes."""

    def __init__(
        self,
        hass: HomeAssistant,
        prefix: str,
        on_update: Mapping[str, Callable[[MqttUpdate], None]],
        car_id: int = 0,
    ) -> None:
        """Initialize the listener.

        on_update maps each VIN to its callback. With car_id 0 the cars are
        found by TeslaMate's VIN topic.
        """
        self._hass = hass
        self._prefix = prefix
        self._on_update = on_update
        self._car_id = car_id
        self._cars: dict[str, _Car] = {}
        self._unsubscribe_vin: CALLBACK_TYPE | None = None
        self._stopped = False

    async def async_start(self) -> None:
        """Subscribe as soon as the MQTT client is available."""
        if "mqtt" not in self._hass.config.components:
            _LOGGER.warning(
                "TeslaMate sync is enabled, but the MQTT integration is not set up"
            )
            return
        # Imported late: the module needs paho-mqtt, which only exists where
        # the MQTT integration is in use.
        from homeassistant.components import mqtt  # noqa: PLC0415

        if not await mqtt.async_wait_for_mqtt_client(self._hass):
            _LOGGER.warning("TeslaMate sync: the MQTT client is not available")
            return
        if self._stopped:
            return
        if self._car_id:
            await self._async_add_car(next(iter(self._on_update)), self._car_id)
            return
        self._unsubscribe_vin = await mqtt.async_subscribe(
            self._hass, f"{self._prefix}/cars/+/vin", self._async_vin_received
        )
        self._stop_if_too_late()

    @callback
    def async_stop(self) -> None:
        """Unsubscribe from everything."""
        self._stopped = True
        if self._unsubscribe_vin is not None:
            self._unsubscribe_vin()
            self._unsubscribe_vin = None
        for car in self._cars.values():
            self._release(car)
        self._cars.clear()

    @callback
    def is_active(self, vin: str) -> bool:
        """Return True while TeslaMate delivers data for this car."""
        car = self._cars.get(vin)
        if car is None or not car.seen or not car.healthy:
            return False
        from homeassistant.components import mqtt  # noqa: PLC0415

        return "mqtt" in self._hass.config.components and mqtt.is_connected(self._hass)

    @staticmethod
    def _release(car: _Car) -> None:
        if car.unsubscribe is not None:
            car.unsubscribe()
            car.unsubscribe = None
        if car.cancel_flush is not None:
            car.cancel_flush()
            car.cancel_flush = None

    def _stop_if_too_late(self) -> None:
        """Clean up if the entry was unloaded while a subscription was pending."""
        if self._stopped:
            self.async_stop()

    async def _async_vin_received(self, message: ReceiveMessage) -> None:
        """Connect a TeslaMate car to one of our cars."""
        vin = str(message.payload).strip()
        car_id = message.topic.split("/")[-2]
        if self._stopped or vin not in self._on_update:
            return
        if not _CAR_ID_RE.fullmatch(car_id):
            return
        known = self._cars.get(vin)
        # A car that was removed and added again leaves its old topics behind.
        # The highest ID is the current one.
        if known is not None and known.car_id >= int(car_id):
            return
        if known is not None:
            self._release(known)
        await self._async_add_car(vin, int(car_id))

    async def _async_add_car(self, vin: str, car_id: int) -> None:
        """Subscribe to all topics of one car."""
        from homeassistant.components import mqtt  # noqa: PLC0415

        car = _Car(car_id=car_id)
        self._cars[vin] = car

        @callback
        def received(message: ReceiveMessage) -> None:
            self._async_message(vin, car, message)

        car.unsubscribe = await mqtt.async_subscribe(
            self._hass, f"{self._prefix}/cars/{car_id}/+", received
        )
        _LOGGER.debug("Listening to TeslaMate car %s", car_id)
        self._stop_if_too_late()

    @callback
    def _async_message(self, vin: str, car: _Car, message: ReceiveMessage) -> None:
        """Validate one message and add it to the next batch."""
        payload = message.payload
        if not isinstance(payload, str) or len(payload) > MAX_PAYLOAD_LENGTH:
            return
        topic = message.topic.rsplit("/", 1)[-1]
        try:
            handled = self._parse(car, topic, payload)
        except (ValueError, OverflowError) as err:
            _LOGGER.debug("Ignoring invalid TeslaMate topic %s: %s", topic, err)
            return
        if not handled:
            return
        car.seen = True
        if car.cancel_flush is None:

            @callback
            def flush(_now: Any) -> None:
                self._async_flush(vin, car)

            car.cancel_flush = async_call_later(self._hass, BATCH_SECONDS, flush)

    @staticmethod
    def _parse(car: _Car, topic: str, payload: str) -> bool:
        """Store one message in the batch. Return False for unused topics."""
        if topic == "state":
            state = STATE_MAP.get(payload)
            if state is None:
                return False
            car.state = state
            return True
        if topic == "healthy":
            car.healthy = payload != "false"
            return True
        if topic == "location":
            location = _parse_json_object(payload)
            latitude = number(-90, 90)(location.get("latitude"))
            longitude = number(-180, 180)(location.get("longitude"))
            car.sections.setdefault("drive", {}).update(
                latitude=latitude, longitude=longitude
            )
            return True
        if topic == "active_route":
            car.sections.setdefault("drive", {}).update(
                _parse_route(_parse_json_object(payload))
            )
            return True
        if topic == "time_to_full_charge":
            hours = None if payload in ("", "nil") else number(0, 1000)(payload)
            car.sections.setdefault("charge", {})["minutes_to_full"] = (
                None if hours is None else hours * 60
            )
            return True
        if (target := TOPIC_MAP.get(topic)) is None:
            return False
        section, name = target
        car.sections.setdefault(section, {})[name] = (
            None if payload in ("", "nil") else payload
        )
        return True

    @callback
    def _async_flush(self, vin: str, car: _Car) -> None:
        """Deliver the batch."""
        car.cancel_flush = None
        update = MqttUpdate(state=car.state, sections=car.sections)
        car.state = None
        car.sections = {}
        self._on_update[vin](update)


def _parse_route(route: Mapping[str, Any]) -> dict[str, Any]:
    """Translate the active_route object. Without a route everything is None."""
    location = route.get("location")
    if route.get("error") or not isinstance(location, Mapping):
        return dict.fromkeys(
            (
                "route_destination",
                "route_latitude",
                "route_longitude",
                "route_minutes",
                "route_distance",
            )
        )
    miles = route.get("miles_to_arrival")
    return {
        "route_destination": route.get("destination"),
        "route_latitude": location.get("latitude"),
        "route_longitude": location.get("longitude"),
        "route_minutes": route.get("minutes_to_arrival"),
        "route_distance": None if miles is None else number(0, 50000)(miles) * 1.609344,
    }
