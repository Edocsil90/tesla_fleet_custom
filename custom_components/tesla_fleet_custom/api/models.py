"""Typed, validated models for everything the integration knows about a car.

All values are stored in one set of units: km, km/h, °C, bar, kW, kWh.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, datetime
from enum import StrEnum
import math
import re
from typing import Any, Final, Self

from ..security import get_logger

_LOGGER = get_logger(__name__)

MILES_TO_KM: Final = 1.609344
MAX_TEXT_LENGTH: Final = 128

_VIN_RE: Final = re.compile(r"[A-HJ-NPR-Z0-9]{17}")
_API_ID_RE: Final = re.compile(r"[0-9]{1,24}")

type Parser = Callable[[Any], Any]
type SectionUpdates = Mapping[str, Mapping[str, Any]]


# --- Errors ------------------------------------------------------------------


class TeslaApiError(Exception):
    """Base class for all errors raised by the client."""


class TeslaAuthError(TeslaApiError):
    """The credentials are no longer valid; the user has to log in again."""


class TeslaConnectionError(TeslaApiError):
    """The server could not be reached or gave an unusable answer."""


class TeslaCertificateError(TeslaConnectionError):
    """The TLS certificate of the server is not trusted."""


class TeslaForbiddenError(TeslaApiError):
    """Tesla refuses this token for this API or this scope."""


class TeslaRegionError(TeslaApiError):
    """The account or app is not registered in the selected region."""


class TeslaSigningRequiredError(TeslaApiError):
    """The car only takes signed commands, which need the Tesla HTTP Proxy."""


class TeslaVehicleUnavailableError(TeslaApiError):
    """The car is asleep or offline."""


class TeslaCommandError(TeslaApiError):
    """The car received the command and refused it."""


class TeslaRateLimitError(TeslaApiError):
    """Too many requests."""

    def __init__(self, retry_after: int) -> None:
        """Store how many seconds to wait."""
        super().__init__(f"rate limit reached, retry after {retry_after} s")
        self.retry_after = retry_after


# --- Validation --------------------------------------------------------------


def number(minimum: float, maximum: float) -> Parser:
    """Return a parser for a finite number within limits."""

    def parse(value: Any) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise ValueError("not a number")
        result = float(value)
        if not math.isfinite(result) or not minimum <= result <= maximum:
            raise ValueError("number out of range")
        return result

    return parse


def integer(minimum: int, maximum: int) -> Parser:
    """Return a parser for a whole number within limits."""
    parse_number = number(minimum, maximum)

    def parse(value: Any) -> int:
        result: float = parse_number(value)
        return round(result)

    return parse


def boolean(value: Any) -> bool:
    """Parse a JSON or MQTT boolean."""
    if isinstance(value, bool):
        return value
    if value in (0, "false"):
        return False
    if value in (1, "true"):
        return True
    raise ValueError("not a boolean")


def opening(value: Any) -> bool:
    """Parse a door or window: 0 is closed, any other number is open."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value != 0
    return boolean(value)


def text(value: Any) -> str | None:
    """Parse a short printable text."""
    if not isinstance(value, str):
        raise ValueError("not a text")
    cleaned = "".join(char for char in value if char.isprintable()).strip()
    if cleaned in ("", "nil", "<invalid>"):
        return None
    return cleaned[:MAX_TEXT_LENGTH]


def timestamp(value: Any) -> datetime:
    """Parse seconds since 1970."""
    # 2000 to 2100.
    return datetime.fromtimestamp(number(946684800, 4102444800)(value), UTC)


_PERCENT: Final = integer(0, 100)
_LEVEL: Final = integer(0, 10)
_RANGE: Final = number(0, 2000)
_TEMPERATURE: Final = number(-70, 100)
_PRESSURE: Final = number(0, 10)
_LATITUDE: Final = number(-90, 90)
_LONGITUDE: Final = number(-180, 180)


def _spec(
    key: str, parse: Parser, *, scale: float = 1.0, clear_if_absent: bool = False
) -> Any:
    """Describe how a field is read from the vehicle_data payload."""
    return field(
        default=None,
        metadata={
            "key": key,
            "parse": parse,
            "scale": scale,
            "clear_if_absent": clear_if_absent,
        },
    )


@dataclass(frozen=True, slots=True)
class _Section:
    """One block of vehicle_data."""

    def merged_with_api(self, payload: Mapping[str, Any]) -> Self:
        """Return a copy updated from the API.

        Values that are missing or invalid keep their previous state.
        """
        changes: dict[str, Any] = {}
        for item in fields(self):
            key = item.metadata["key"]
            if key not in payload:
                if item.metadata["clear_if_absent"]:
                    changes[item.name] = None
                continue
            value = payload[key]
            if value is None:
                changes[item.name] = None
                continue
            scale = item.metadata["scale"]
            try:
                if scale != 1.0:
                    value = number(-1e9, 1e9)(value) * scale
                changes[item.name] = item.metadata["parse"](value)
            except (ValueError, OverflowError) as err:
                _LOGGER.debug("Ignoring invalid value for %s: %s", key, err)
        return replace(self, **changes)

    def merged_with_values(self, values: Mapping[str, Any]) -> Self:
        """Return a copy with values that already use this model's units."""
        changes: dict[str, Any] = {}
        specs = {item.name: item.metadata for item in fields(self)}
        for name, value in values.items():
            if name not in specs:
                raise KeyError(name)
            if value is None:
                changes[name] = None
                continue
            try:
                changes[name] = specs[name]["parse"](value)
            except (ValueError, OverflowError) as err:
                _LOGGER.debug("Ignoring invalid value for %s: %s", name, err)
        return replace(self, **changes)


# --- Models ------------------------------------------------------------------


class VehicleState(StrEnum):
    """Connectivity of the car."""

    ONLINE = "online"
    ASLEEP = "asleep"
    OFFLINE = "offline"
    UNKNOWN = "unknown"

    @classmethod
    def parse(cls, value: Any) -> VehicleState:
        """Return the state, or UNKNOWN for anything unexpected."""
        try:
            return cls(value)
        except ValueError:
            return cls.UNKNOWN


CHARGING_STATES: Final[dict[str, str]] = {
    "Disconnected": "disconnected",
    "Unplugged": "disconnected",
    "NoPower": "no_power",
    "Starting": "starting",
    "Charging": "charging",
    "Complete": "complete",
    "Stopped": "stopped",
}


@dataclass(frozen=True, slots=True)
class ChargeData(_Section):
    """Battery and charging."""

    battery_level: int | None = _spec("battery_level", _PERCENT)
    usable_battery_level: int | None = _spec("usable_battery_level", _PERCENT)
    charge_limit: int | None = _spec("charge_limit_soc", _PERCENT)
    rated_range: float | None = _spec("battery_range", _RANGE, scale=MILES_TO_KM)
    estimated_range: float | None = _spec(
        "est_battery_range", _RANGE, scale=MILES_TO_KM
    )
    ideal_range: float | None = _spec("ideal_battery_range", _RANGE, scale=MILES_TO_KM)
    raw_charging_state: str | None = _spec("charging_state", text)
    charger_power: float | None = _spec("charger_power", number(-50, 2000))
    charge_rate: float | None = _spec("charge_rate", number(0, 5000), scale=MILES_TO_KM)
    charger_current: float | None = _spec("charger_actual_current", number(-100, 2000))
    charger_voltage: float | None = _spec("charger_voltage", number(0, 2000))
    energy_added: float | None = _spec("charge_energy_added", number(0, 1000))
    minutes_to_full: float | None = _spec("minutes_to_full_charge", number(0, 100000))
    charge_limit_min: int | None = _spec("charge_limit_soc_min", _PERCENT)
    charge_limit_max: int | None = _spec("charge_limit_soc_max", _PERCENT)
    requested_current: int | None = _spec("charge_current_request", integer(0, 200))
    max_current: int | None = _spec("charge_current_request_max", integer(0, 200))
    schedule_mode: str | None = _spec("scheduled_charging_mode", text)
    schedule_start: datetime | None = _spec("scheduled_charging_start_time", timestamp)
    departure_time: datetime | None = _spec("scheduled_departure_time", timestamp)
    preconditioning: bool | None = _spec("preconditioning_enabled", boolean)
    off_peak_charging: bool | None = _spec("off_peak_charging_enabled", boolean)
    port_door_open: bool | None = _spec("charge_port_door_open", boolean)
    port_latch: str | None = _spec("charge_port_latch", text)

    @property
    def charging_state(self) -> str | None:
        """Return the normalized charging state."""
        if self.raw_charging_state is None:
            return None
        return CHARGING_STATES.get(self.raw_charging_state)

    @property
    def is_charging(self) -> bool | None:
        """Return True while energy flows or is about to."""
        if self.raw_charging_state is None:
            return None
        return self.charging_state in ("charging", "starting")

    @property
    def cable_connected(self) -> bool | None:
        """Return True while a charge cable is plugged in."""
        if self.raw_charging_state is None:
            return None
        return self.charging_state != "disconnected"

    @property
    def scheduled_charging(self) -> bool | None:
        """Return True if the car waits for a start time."""
        return None if self.schedule_mode is None else self.schedule_mode == "StartAt"

    @property
    def scheduled_departure(self) -> bool | None:
        """Return True if the car prepares for a departure time."""
        if self.schedule_mode is None:
            return None
        return bool(
            self.schedule_mode == "DepartBy"
            or self.preconditioning
            or self.off_peak_charging
        )

    @property
    def port_latched(self) -> bool | None:
        """Return True while the charge port latch is engaged."""
        if self.port_latch is None:
            return None
        return self.port_latch == "Engaged"


@dataclass(frozen=True, slots=True)
class ClimateData(_Section):
    """Climate control."""

    inside_temp: float | None = _spec("inside_temp", _TEMPERATURE)
    outside_temp: float | None = _spec("outside_temp", _TEMPERATURE)
    driver_temp: float | None = _spec("driver_temp_setting", _TEMPERATURE)
    passenger_temp: float | None = _spec("passenger_temp_setting", _TEMPERATURE)
    min_temp: float | None = _spec("min_avail_temp", _TEMPERATURE)
    max_temp: float | None = _spec("max_avail_temp", _TEMPERATURE)
    is_on: bool | None = _spec("is_climate_on", boolean)
    keeper_mode: str | None = _spec("climate_keeper_mode", text)
    defrost_mode: int | None = _spec("defrost_mode", integer(0, 10))
    steering_wheel_heater: bool | None = _spec("steering_wheel_heater", boolean)
    steering_wheel_level: int | None = _spec("steering_wheel_heat_level", _LEVEL)
    steering_wheel_auto: bool | None = _spec("auto_steering_wheel_heat", boolean)
    overheat_protection: str | None = _spec("cabin_overheat_protection", text)
    seat_front_left: int | None = _spec("seat_heater_left", _LEVEL)
    seat_front_right: int | None = _spec("seat_heater_right", _LEVEL)
    seat_rear_left: int | None = _spec("seat_heater_rear_left", _LEVEL)
    seat_rear_center: int | None = _spec("seat_heater_rear_center", _LEVEL)
    seat_rear_right: int | None = _spec("seat_heater_rear_right", _LEVEL)
    seat_third_row_left: int | None = _spec("seat_heater_third_row_left", _LEVEL)
    seat_third_row_right: int | None = _spec("seat_heater_third_row_right", _LEVEL)
    seat_fan_front_left: int | None = _spec("seat_fan_front_left", _LEVEL)
    seat_fan_front_right: int | None = _spec("seat_fan_front_right", _LEVEL)
    seat_auto_front_left: bool | None = _spec("auto_seat_climate_left", boolean)
    seat_auto_front_right: bool | None = _spec("auto_seat_climate_right", boolean)


@dataclass(frozen=True, slots=True)
class DriveData(_Section):
    """Driving, position and navigation."""

    shift_state: str | None = _spec("shift_state", text)
    speed: float | None = _spec("speed", number(0, 500), scale=MILES_TO_KM)
    power: float | None = _spec("power", number(-2000, 2000))
    heading: int | None = _spec("heading", integer(0, 360))
    latitude: float | None = _spec("latitude", _LATITUDE)
    longitude: float | None = _spec("longitude", _LONGITUDE)
    route_destination: str | None = _spec(
        "active_route_destination", text, clear_if_absent=True
    )
    route_latitude: float | None = _spec(
        "active_route_latitude", _LATITUDE, clear_if_absent=True
    )
    route_longitude: float | None = _spec(
        "active_route_longitude", _LONGITUDE, clear_if_absent=True
    )
    route_minutes: float | None = _spec(
        "active_route_minutes_to_arrival", number(0, 100000), clear_if_absent=True
    )
    route_distance: float | None = _spec(
        "active_route_miles_to_arrival",
        number(0, 50000),
        scale=MILES_TO_KM,
        clear_if_absent=True,
    )


@dataclass(frozen=True, slots=True)
class BodyData(_Section):
    """Doors, windows, locks, tires and software."""

    locked: bool | None = _spec("locked", boolean)
    sentry_mode: bool | None = _spec("sentry_mode", boolean)
    valet_mode: bool | None = _spec("valet_mode", boolean)
    user_present: bool | None = _spec("is_user_present", boolean)
    odometer: float | None = _spec("odometer", number(0, 1e7), scale=MILES_TO_KM)
    software_version: str | None = _spec("car_version", text)
    update_status: str | None = _spec("software_update_status", text)
    update_version: str | None = _spec("software_update_version", text)
    update_percentage: int | None = _spec("software_update_install_perc", _PERCENT)
    homelink_nearby: bool | None = _spec("homelink_nearby", boolean)
    sun_roof_state: str | None = _spec("sun_roof_state", text)
    door_driver_front: bool | None = _spec("df", opening)
    door_driver_rear: bool | None = _spec("dr", opening)
    door_passenger_front: bool | None = _spec("pf", opening)
    door_passenger_rear: bool | None = _spec("pr", opening)
    frunk_open: bool | None = _spec("ft", opening)
    trunk_open: bool | None = _spec("rt", opening)
    window_driver_front: bool | None = _spec("fd_window", opening)
    window_driver_rear: bool | None = _spec("rd_window", opening)
    window_passenger_front: bool | None = _spec("fp_window", opening)
    window_passenger_rear: bool | None = _spec("rp_window", opening)
    pressure_front_left: float | None = _spec("tpms_pressure_fl", _PRESSURE)
    pressure_front_right: float | None = _spec("tpms_pressure_fr", _PRESSURE)
    pressure_rear_left: float | None = _spec("tpms_pressure_rl", _PRESSURE)
    pressure_rear_right: float | None = _spec("tpms_pressure_rr", _PRESSURE)

    @property
    def windows_open(self) -> bool | None:
        """Return True if any window is open, None while that is unknown."""
        windows = (
            self.window_driver_front,
            self.window_driver_rear,
            self.window_passenger_front,
            self.window_passenger_rear,
        )
        if any(windows):
            return True
        if None in windows:
            return None
        return False


@dataclass(frozen=True, slots=True)
class ConfigData(_Section):
    """Equipment."""

    car_type: str | None = _spec("car_type", text)
    powered_liftgate: bool | None = _spec("plg", boolean)
    rear_seat_heaters: bool | None = _spec("rear_seat_heaters", opening)
    third_row_seats: str | None = _spec("third_row_seats", text)
    seat_cooling: bool | None = _spec("has_seat_cooling", boolean)
    sun_roof: bool | None = _spec("sun_roof_installed", opening)

    @property
    def has_third_row(self) -> bool:
        """Return True with a third row. Tesla writes "None" if there is none."""
        return self.third_row_seats not in (None, "None")


@dataclass(frozen=True, slots=True)
class VehicleSummary:
    """Identity and connectivity, readable without waking the car."""

    vin: str = field(repr=False)
    api_id: str = field(repr=False)
    name: str | None
    state: VehicleState

    @classmethod
    def from_api(cls, payload: Any) -> VehicleSummary:
        """Validate one item of the vehicle list."""
        if not isinstance(payload, Mapping):
            raise TeslaConnectionError("unexpected vehicle structure")
        vin = payload.get("vin")
        if not isinstance(vin, str) or not _VIN_RE.fullmatch(vin):
            raise TeslaConnectionError("vehicle without a valid VIN")
        api_id = str(payload.get("id_s") or payload.get("id") or "")
        if not _API_ID_RE.fullmatch(api_id):
            raise TeslaConnectionError("vehicle without a valid ID")
        name = payload.get("display_name")
        return cls(
            vin=vin,
            api_id=api_id,
            name=text(name) if isinstance(name, str) else None,
            state=VehicleState.parse(payload.get("state")),
        )


# Name of the section in the model -> name of the block in vehicle_data.
_API_BLOCKS: Final[dict[str, str]] = {
    "charge": "charge_state",
    "climate": "climate_state",
    "drive": "drive_state",
    "body": "vehicle_state",
    "config": "vehicle_config",
}


@dataclass(frozen=True, slots=True)
class VehicleSnapshot:
    """Everything known about one car at one moment."""

    summary: VehicleSummary
    charge: ChargeData = field(default_factory=ChargeData)
    climate: ClimateData = field(default_factory=ClimateData)
    drive: DriveData = field(default_factory=DriveData)
    body: BodyData = field(default_factory=BodyData)
    config: ConfigData = field(default_factory=ConfigData)
    last_update: datetime | None = None

    @property
    def state(self) -> VehicleState:
        """Return the connectivity of the car."""
        return self.summary.state

    @property
    def gear(self) -> str | None:
        """Return p, r, n or d. A parked car reports no shift state."""
        if self.drive.shift_state is not None:
            gear = self.drive.shift_state.lower()
            return gear if gear in ("p", "r", "n", "d") else None
        return "p" if self.last_update is not None else None

    @property
    def is_busy(self) -> bool:
        """Return True while the car drives or charges."""
        return self.gear in ("d", "r", "n") or bool(self.charge.is_charging)

    @property
    def is_kept_awake(self) -> bool:
        """Return True while the car would not fall asleep anyway."""
        return bool(
            self.is_busy
            or self.climate.is_on
            or self.body.sentry_mode
            or self.body.user_present
        )

    def with_state(self, state: VehicleState) -> VehicleSnapshot:
        """Return a copy with another connectivity."""
        return replace(self, summary=replace(self.summary, state=state))

    def merged_with_api(self, payload: Mapping[str, Any]) -> VehicleSnapshot:
        """Return a copy updated from a vehicle_data response."""
        blocks = dict(payload)
        location = blocks.get("location_data")
        drive = blocks.get("drive_state")
        if isinstance(location, Mapping) and isinstance(drive, Mapping):
            blocks["drive_state"] = {**location, **drive}
        body = blocks.get("vehicle_state")
        if isinstance(body, Mapping) and isinstance(
            update := body.get("software_update"), Mapping
        ):
            blocks["vehicle_state"] = {
                **body,
                **{f"software_update_{key}": item for key, item in update.items()},
            }

        changes: dict[str, Any] = {}
        for name, block in _API_BLOCKS.items():
            data = blocks.get(block)
            if isinstance(data, Mapping):
                changes[name] = getattr(self, name).merged_with_api(data)
        if not changes:
            raise TeslaConnectionError("vehicle_data without any known block")
        return replace(self, last_update=datetime.now(UTC), **changes)

    def merged_with_values(self, updates: SectionUpdates) -> VehicleSnapshot:
        """Return a copy with values in model units (MQTT and commands)."""
        changes = {
            name: getattr(self, name).merged_with_values(values)
            for name, values in updates.items()
        }
        return replace(self, **changes)
