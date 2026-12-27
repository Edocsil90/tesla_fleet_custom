"""Tesla Fleet Custom: Tesla vehicles without third-party libraries."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial
from typing import Any

import voluptuous as vol

from homeassistant.components.cover import DOMAIN as COVER_DOMAIN
from homeassistant.const import (
    ATTR_DEVICE_ID,
    CONF_ACCESS_TOKEN,
    CONF_CLIENT_ID,
    CONF_REGION,
)
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import config_validation as cv, device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.service import async_register_platform_entity_service
from homeassistant.helpers.typing import ConfigType

from .api import (
    CLIENT_ID_OWNER_API,
    Region,
    TeslaApiError,
    TeslaAuth,
    TeslaAuthError,
    TeslaFleetClient,
    TeslaForbiddenError,
    TeslaMateListener,
    TeslaRegionError,
    TlsProfile,
    TokenSet,
    VehicleCommand,
    create_proxy_ssl_context,
)
from .const import (
    ATTR_PIN,
    CONF_BLUETOOTH_URL,
    CONF_EXPIRES_AT,
    CONF_MQTT_CAR_ID,
    CONF_MQTT_ENABLED,
    CONF_MQTT_PREFIX,
    CONF_PIN_HASH,
    CONF_PIN_SALT,
    CONF_PROXY_CA_CERT,
    CONF_PROXY_READS,
    CONF_PROXY_URL,
    CONF_REFRESH_TOKEN,
    CONF_TLS_PROFILE,
    CONF_WAKE_ON_START,
    DEFAULT_MQTT_CAR_ID,
    DEFAULT_MQTT_ENABLED,
    DEFAULT_MQTT_PREFIX,
    DEFAULT_WAKE_ON_START,
    DOMAIN,
    PLATFORMS,
    SERVICE_OPEN_WITH_PIN,
    SERVICE_REMOTE_START,
    SERVICE_TRIGGER_HOMELINK,
)
from .coordinator import TeslaConfigEntry, TeslaRuntimeData, TeslaVehicleCoordinator
from .security import PinGuard, get_logger

_LOGGER = get_logger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

DEVICE_SERVICE_SCHEMA = vol.Schema(
    {vol.Required(ATTR_DEVICE_ID): cv.string, vol.Required(ATTR_PIN): cv.string}
)


def tokens_as_data(tokens: TokenSet) -> dict[str, Any]:
    """Return the part of the config entry that holds the tokens."""
    return {
        CONF_ACCESS_TOKEN: tokens.access_token,
        CONF_REFRESH_TOKEN: tokens.refresh_token,
        CONF_EXPIRES_AT: tokens.expires_at,
        CONF_TLS_PROFILE: tokens.tls_profile.value,
    }


def create_auth(
    hass: HomeAssistant,
    data: Mapping[str, Any],
    on_tokens_updated: Callable[[TokenSet], None] | None = None,
) -> TeslaAuth:
    """Create the token manager for config entry data."""
    return TeslaAuth(
        async_get_clientsession(hass),
        TokenSet(
            refresh_token=data[CONF_REFRESH_TOKEN],
            access_token=data.get(CONF_ACCESS_TOKEN, ""),
            expires_at=data.get(CONF_EXPIRES_AT, 0.0),
            tls_profile=TlsProfile(data.get(CONF_TLS_PROFILE, TlsProfile.DEFAULT)),
        ),
        client_id=data.get(CONF_CLIENT_ID, CLIENT_ID_OWNER_API),
        on_tokens_updated=on_tokens_updated,
    )


async def async_create_client(
    hass: HomeAssistant,
    data: Mapping[str, Any],
    auth: TeslaAuth,
    bluetooth_url: str | None = None,
) -> TeslaFleetClient:
    """Create the API client for config entry data.

    Raises OSError (ssl.SSLError included) if the CA certificate of the proxy
    cannot be loaded.
    """
    proxy_url = data.get(CONF_PROXY_URL)
    proxy_ssl = None
    if proxy_url and (ca_file := data.get(CONF_PROXY_CA_CERT)):
        proxy_ssl = await hass.async_add_executor_job(create_proxy_ssl_context, ca_file)
    return TeslaFleetClient(
        async_get_clientsession(hass),
        auth,
        Region(data[CONF_REGION]),
        proxy_url=proxy_url,
        proxy_ssl=proxy_ssl,
        proxy_reads=data.get(CONF_PROXY_READS, False),
        bluetooth_url=bluetooth_url,
    )


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions that need a PIN."""
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_OPEN_WITH_PIN,
        entity_domain=COVER_DOMAIN,
        schema={vol.Required(ATTR_PIN): cv.string},
        func="async_open_with_pin",
    )

    async def remote_start(call: ServiceCall) -> None:
        coordinator = await _async_authorized_car(hass, call)
        await coordinator.async_send_command(VehicleCommand.REMOTE_START)

    async def trigger_homelink(call: ServiceCall) -> None:
        coordinator = await _async_authorized_car(hass, call)
        data = await coordinator.async_get_confirmed_data()
        if (
            not data.body.homelink_nearby
            or data.drive.latitude is None
            or data.drive.longitude is None
        ):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="homelink_not_nearby"
            )
        await coordinator.async_send_command(
            VehicleCommand.HOMELINK,
            {"lat": data.drive.latitude, "lon": data.drive.longitude},
        )

    hass.services.async_register(
        DOMAIN, SERVICE_REMOTE_START, remote_start, schema=DEVICE_SERVICE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, SERVICE_TRIGGER_HOMELINK, trigger_homelink, schema=DEVICE_SERVICE_SCHEMA
    )
    return True


async def _async_authorized_car(
    hass: HomeAssistant, call: ServiceCall
) -> TeslaVehicleCoordinator:
    """Check the PIN and return the car of the device in the call."""
    device = dr.async_get(hass).async_get(call.data[ATTR_DEVICE_ID])
    vins = {
        identifier
        for domain, identifier in (device.identifiers if device else ())
        if domain == DOMAIN
    }
    entries: list[TeslaConfigEntry] = hass.config_entries.async_loaded_entries(DOMAIN)
    for entry in entries:
        for vin, coordinator in entry.runtime_data.coordinators.items():
            if vin in vins:
                await entry.runtime_data.pin_guard.async_require(call.data[ATTR_PIN])
                return coordinator
    raise ServiceValidationError(
        translation_domain=DOMAIN, translation_key="car_not_found"
    )


async def async_setup_entry(hass: HomeAssistant, entry: TeslaConfigEntry) -> bool:
    """Set up one Tesla account."""

    @callback
    def store_tokens(tokens: TokenSet) -> None:
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, **tokens_as_data(tokens)}
        )

    auth = create_auth(hass, entry.data, store_tokens)
    try:
        client = await async_create_client(
            hass, entry.data, auth, entry.options.get(CONF_BLUETOOTH_URL)
        )
    except OSError as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN, translation_key="invalid_ca_cert"
        ) from err

    try:
        vehicles = await client.async_list_vehicles()
    except TeslaAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except (TeslaForbiddenError, TeslaRegionError) as err:
        # Trying again does not help; it would only burn through tokens.
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="access_refused",
            translation_placeholders={"error": str(err)},
        ) from err
    except TeslaApiError as err:
        raise ConfigEntryNotReady(str(err)) from err

    listener: TeslaMateListener | None = None

    def mqtt_active(vin: str) -> bool:
        return listener is not None and listener.is_active(vin)

    coordinators: dict[str, TeslaVehicleCoordinator] = {}
    for vehicle in vehicles:
        coordinator = TeslaVehicleCoordinator(
            hass, entry, client, vehicle, partial(mqtt_active, vehicle.vin)
        )
        entry.async_on_unload(coordinator.async_shutdown)
        await coordinator.async_config_entry_first_refresh()
        coordinators[vehicle.vin] = coordinator

    entry.runtime_data = TeslaRuntimeData(
        client=client,
        coordinators=coordinators,
        pin_guard=PinGuard(
            hass, entry.options.get(CONF_PIN_SALT), entry.options.get(CONF_PIN_HASH)
        ),
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    if entry.options.get(CONF_MQTT_ENABLED, DEFAULT_MQTT_ENABLED) and coordinators:
        car_id = entry.options.get(CONF_MQTT_CAR_ID, DEFAULT_MQTT_CAR_ID)
        if car_id and len(coordinators) > 1:
            _LOGGER.warning(
                "A fixed TeslaMate car ID only works with a single car;"
                " finding the cars by VIN instead"
            )
            car_id = DEFAULT_MQTT_CAR_ID
        listener = TeslaMateListener(
            hass,
            entry.options.get(CONF_MQTT_PREFIX, DEFAULT_MQTT_PREFIX),
            {vin: item.async_apply_mqtt for vin, item in coordinators.items()},
            car_id,
        )
        entry.runtime_data.mqtt = listener
        entry.async_on_unload(listener.async_stop)
        entry.async_create_background_task(
            hass, listener.async_start(), f"{DOMAIN} TeslaMate subscription"
        )

    if entry.options.get(CONF_WAKE_ON_START, DEFAULT_WAKE_ON_START):
        for coordinator in coordinators.values():
            entry.async_create_background_task(
                hass, _async_wake_on_start(coordinator), f"{DOMAIN} wake on start"
            )
    return True


async def _async_wake_on_start(coordinator: TeslaVehicleCoordinator) -> None:
    """Wake a car up without failing the setup."""
    if not coordinator.polling_enabled:
        return
    try:
        await coordinator.async_wake_up()
    except HomeAssistantError as err:
        _LOGGER.warning("Could not wake the car up on start: %s", err)


async def async_unload_entry(hass: HomeAssistant, entry: TeslaConfigEntry) -> bool:
    """Unload one Tesla account."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: TeslaConfigEntry, device: dr.DeviceEntry
) -> bool:
    """Allow removing cars that no longer belong to the account."""
    return not any(
        domain == DOMAIN and identifier in entry.runtime_data.coordinators
        for domain, identifier in device.identifiers
    )
