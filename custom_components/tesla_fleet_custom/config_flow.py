"""Config, reauthentication, reconfiguration and options flows."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import (
    CONF_ACCESS_TOKEN,
    CONF_CLIENT_ID,
    CONF_REGION,
    CONF_SCAN_INTERVAL,
)
from homeassistant.core import callback
from homeassistant.helpers import selector

from . import async_create_client, create_auth, tokens_as_data
from .api import (
    CLIENT_ID_OWNER_API,
    Region,
    TeslaApiError,
    TeslaAuth,
    TeslaAuthError,
    TeslaCertificateError,
    TeslaConnectionError,
    TeslaForbiddenError,
    TeslaRateLimitError,
    TeslaRegionError,
    TokenSet,
    VehicleSummary,
    async_is_public,
    normalize_bluetooth_url,
    normalize_proxy_url,
)
from .const import (
    ATTR_PIN,
    CONF_ACTIVE_INTERVAL,
    CONF_BLUETOOTH_URL,
    CONF_MQTT_CAR_ID,
    CONF_MQTT_ENABLED,
    CONF_MQTT_PREFIX,
    CONF_PIN_HASH,
    CONF_PIN_SALT,
    CONF_PROXY_CA_CERT,
    CONF_PROXY_READS,
    CONF_PROXY_URL,
    CONF_REFRESH_TOKEN,
    CONF_REMOVE_PIN,
    CONF_SLEEP_WINDOW,
    CONF_VINS,
    CONF_WAKE_ON_START,
    DEFAULT_ACTIVE_INTERVAL,
    DEFAULT_MQTT_CAR_ID,
    DEFAULT_MQTT_ENABLED,
    DEFAULT_MQTT_PREFIX,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SLEEP_WINDOW,
    DEFAULT_WAKE_ON_START,
    DOMAIN,
    MAX_INTERVAL,
    MAX_SLEEP_WINDOW,
    MIN_ACTIVE_INTERVAL,
    MIN_SCAN_INTERVAL,
)
from .coordinator import TeslaConfigEntry
from .security import create_pin_hash, get_logger, is_valid_pin_format

_LOGGER = get_logger(__name__)

_PASSWORD = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)
_TEXT = selector.TextSelector()


def _region_selector(*regions: Region) -> selector.SelectSelector:
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=[region.value for region in regions],
            translation_key=CONF_REGION,
            mode=selector.SelectSelectorMode.LIST,
        )
    )


_PROXY_FIELDS: dict[vol.Marker, Any] = {
    vol.Optional(CONF_PROXY_URL): _TEXT,
    vol.Optional(CONF_PROXY_CA_CERT): _TEXT,
    vol.Required(CONF_PROXY_READS, default=False): selector.BooleanSelector(),
}
_TOKEN_FIELDS: dict[vol.Marker, Any] = {
    vol.Required(CONF_REFRESH_TOKEN): _PASSWORD,
    vol.Optional(CONF_ACCESS_TOKEN): _PASSWORD,
}

TOKEN_SCHEMA = vol.Schema(_TOKEN_FIELDS)
FLEET_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_REGION, default=Region.EUROPE.value): _region_selector(
            Region.EUROPE, Region.NORTH_AMERICA
        ),
        vol.Required(CONF_CLIENT_ID): _TEXT,
        **_TOKEN_FIELDS,
        **_PROXY_FIELDS,
    }
)
RECONFIGURE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_REGION): _region_selector(*Region),
        vol.Required(CONF_CLIENT_ID): _TEXT,
        vol.Optional(CONF_REFRESH_TOKEN): _PASSWORD,
        **_PROXY_FIELDS,
    }
)
# What tesla_auth tokens need: nothing but themselves.
OWNER_CONNECTION: dict[str, Any] = {
    CONF_REGION: Region.OWNER.value,
    CONF_CLIENT_ID: CLIENT_ID_OWNER_API,
    CONF_PROXY_URL: None,
    CONF_PROXY_CA_CERT: None,
    CONF_PROXY_READS: False,
}


def _seconds(minimum: int, maximum: int) -> vol.All:
    return vol.All(
        selector.NumberSelector(
            selector.NumberSelectorConfig(
                min=minimum,
                max=maximum,
                step=1,
                unit_of_measurement="s",
                mode=selector.NumberSelectorMode.BOX,
            )
        ),
        vol.Coerce(int),
    )


OPTIONS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL): _seconds(
            MIN_SCAN_INTERVAL, MAX_INTERVAL
        ),
        vol.Required(CONF_ACTIVE_INTERVAL, default=DEFAULT_ACTIVE_INTERVAL): _seconds(
            MIN_ACTIVE_INTERVAL, MAX_INTERVAL
        ),
        vol.Required(CONF_SLEEP_WINDOW, default=DEFAULT_SLEEP_WINDOW): _seconds(
            0, MAX_SLEEP_WINDOW
        ),
        vol.Required(
            CONF_WAKE_ON_START, default=DEFAULT_WAKE_ON_START
        ): selector.BooleanSelector(),
        vol.Optional(CONF_BLUETOOTH_URL): _TEXT,
        vol.Optional(ATTR_PIN): _PASSWORD,
        vol.Required(CONF_REMOVE_PIN, default=False): selector.BooleanSelector(),
        vol.Required(
            CONF_MQTT_ENABLED, default=DEFAULT_MQTT_ENABLED
        ): selector.BooleanSelector(),
        vol.Required(CONF_MQTT_PREFIX, default=DEFAULT_MQTT_PREFIX): _TEXT,
        vol.Required(CONF_MQTT_CAR_ID, default=DEFAULT_MQTT_CAR_ID): vol.All(
            selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0, max=99999, step=1, mode=selector.NumberSelectorMode.BOX
                )
            ),
            vol.Coerce(int),
        ),
    }
)


def _normalize_connection(user_input: Mapping[str, Any]) -> dict[str, Any]:
    """Return the connection settings as stored. Raises ValueError."""
    proxy_url = (user_input.get(CONF_PROXY_URL) or "").strip()
    ca_file = (user_input.get(CONF_PROXY_CA_CERT) or "").strip()
    return {
        CONF_REGION: Region(user_input[CONF_REGION]).value,
        CONF_CLIENT_ID: user_input[CONF_CLIENT_ID].strip() or CLIENT_ID_OWNER_API,
        CONF_PROXY_URL: normalize_proxy_url(proxy_url) if proxy_url else None,
        CONF_PROXY_CA_CERT: ca_file or None,
        CONF_PROXY_READS: bool(proxy_url and user_input[CONF_PROXY_READS]),
    }


class TeslaFleetCustomConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up an account from tokens created outside Home Assistant."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        # Checking a refresh token uses it up. If a later check fails, the next
        # attempt has to continue with its successor.
        self._successors: dict[tuple[str, str], TokenSet] = {}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: TeslaConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return OptionsFlow()

    # --- Validation ----------------------------------------------------------

    def _auth_for(self, client_id: str, user_input: Mapping[str, Any]) -> TeslaAuth:
        """Return a token manager for tokens typed into a form."""
        pasted = TokenSet.from_user(
            user_input[CONF_REFRESH_TOKEN],
            user_input.get(CONF_ACCESS_TOKEN),
            client_id,
        )
        key = (client_id, pasted.refresh_token)

        def remember(tokens: TokenSet) -> None:
            self._successors[key] = tokens

        return create_auth(
            self.hass,
            {
                CONF_CLIENT_ID: client_id,
                **tokens_as_data(self._successors.get(key, pasted)),
            },
            remember,
        )

    async def _async_validate(
        self, connection: Mapping[str, Any], auth: TeslaAuth, *, renew: bool
    ) -> tuple[list[VehicleSummary], dict[str, str]]:
        """Check everything against the real servers."""
        try:
            client = await async_create_client(self.hass, connection, auth)
        except OSError:
            return [], {CONF_PROXY_CA_CERT: "invalid_ca_cert"}
        try:
            await client.async_check_proxy()
        except TeslaCertificateError:
            return [], {CONF_PROXY_URL: "proxy_certificate"}
        except TeslaConnectionError:
            return [], {CONF_PROXY_URL: "proxy_unreachable"}

        try:
            if renew:
                # Proves that the refresh token works, not just the access token.
                await auth.async_refresh()
            vehicles = await client.async_list_vehicles()
        except TeslaAuthError as err:
            _LOGGER.debug("Token check failed: %s", err)
            return [], {"base": "invalid_auth"}
        except (TeslaForbiddenError, TeslaRegionError) as err:
            _LOGGER.debug("Access refused: %s", err)
            if auth.client_id != CLIENT_ID_OWNER_API:
                return [], {"base": "region_refused"}
            if connection[CONF_REGION] != Region.OWNER:
                return [], {"base": "fleet_needs_client_id"}
            return [], {"base": "owner_api_refused"}
        except TeslaRateLimitError:
            return [], {"base": "rate_limited"}
        except TeslaApiError as err:
            _LOGGER.debug("Validation failed: %s", err)
            return [], {"base": "cannot_connect"}
        if not vehicles:
            return [], {"base": "no_vehicles"}
        return vehicles, {}

    # --- Steps ---------------------------------------------------------------

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask where the tokens come from."""
        return self.async_show_menu(step_id="user", menu_options=["owner", "fleet"])

    async def async_step_owner(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Set up with tokens from tesla_auth. No developer account needed."""
        errors: dict[str, str] = {}
        if user_input is not None:
            result, errors = await self._async_try_to_create(
                OWNER_CONNECTION, user_input
            )
            if result is not None:
                return result
        return self.async_show_form(
            step_id="owner",
            data_schema=self.add_suggested_values_to_schema(TOKEN_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_fleet(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Set up with an own app at developer.tesla.com."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                connection = _normalize_connection(user_input)
            except ValueError:
                errors[CONF_PROXY_URL] = "invalid_proxy_url"
            else:
                result, errors = await self._async_try_to_create(connection, user_input)
                if result is not None:
                    return result
        return self.async_show_form(
            step_id="fleet",
            data_schema=self.add_suggested_values_to_schema(FLEET_SCHEMA, user_input),
            errors=errors,
        )

    async def _async_try_to_create(
        self, connection: Mapping[str, Any], user_input: Mapping[str, Any]
    ) -> tuple[ConfigFlowResult | None, dict[str, str]]:
        """Check the input. Return the end of the flow, or the errors."""
        auth = self._auth_for(connection[CONF_CLIENT_ID], user_input)
        vehicles, errors = await self._async_validate(connection, auth, renew=True)
        if errors:
            return None, errors
        vins = sorted(vehicle.vin for vehicle in vehicles)
        if self._async_known_vins() & set(vins):
            return self.async_abort(reason="already_configured"), {}
        await self.async_set_unique_id(
            hashlib.sha256(",".join(vins).encode()).hexdigest()[:32]
        )
        self._abort_if_unique_id_configured()
        return (
            self.async_create_entry(
                title="Tesla",
                data={**connection, **tokens_as_data(auth.tokens), CONF_VINS: vins},
            ),
            {},
        )

    @callback
    def _async_known_vins(self) -> set[str]:
        return {
            vin
            for entry in self._async_current_entries()
            for vin in entry.data.get(CONF_VINS, [])
        }

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start again after Tesla rejected the refresh token."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for new tokens."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            auth = self._auth_for(entry.data[CONF_CLIENT_ID], user_input)
            vehicles, errors = await self._async_validate(entry.data, auth, renew=True)
            if not errors:
                vins = {vehicle.vin for vehicle in vehicles}
                if not vins & set(entry.data[CONF_VINS]):
                    return self.async_abort(reason="wrong_account")
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={
                        **tokens_as_data(auth.tokens),
                        CONF_VINS: sorted(vins),
                    },
                )
            # Proxy errors have no field of their own in this form.
            errors = {"base": next(iter(errors.values()))}
        return self.async_show_form(
            step_id="reauth_confirm", data_schema=TOKEN_SCHEMA, errors=errors
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the region, the client ID or the proxy."""
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                connection = _normalize_connection(user_input)
            except ValueError:
                errors[CONF_PROXY_URL] = "invalid_proxy_url"
            else:
                new_token = bool(user_input.get(CONF_REFRESH_TOKEN))
                if new_token:
                    auth = self._auth_for(connection[CONF_CLIENT_ID], user_input)
                elif connection[CONF_CLIENT_ID] == entry.data[CONF_CLIENT_ID]:
                    auth = self._auth_of_entry(entry)
                else:
                    # Tokens only work with the client they were issued to.
                    errors[CONF_REFRESH_TOKEN] = "token_needed_for_client_id"
                if not errors:
                    vehicles, errors = await self._async_validate(
                        connection, auth, renew=new_token
                    )
                if not errors:
                    vins = {vehicle.vin for vehicle in vehicles}
                    if not vins & set(entry.data[CONF_VINS]):
                        return self.async_abort(reason="wrong_account")
                    return self.async_update_reload_and_abort(
                        entry,
                        data_updates={
                            **connection,
                            **tokens_as_data(auth.tokens),
                            CONF_VINS: sorted(vins),
                        },
                    )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                RECONFIGURE_SCHEMA,
                user_input
                or {
                    key: entry.data.get(key)
                    for key in (
                        CONF_REGION,
                        CONF_CLIENT_ID,
                        CONF_PROXY_URL,
                        CONF_PROXY_CA_CERT,
                        CONF_PROXY_READS,
                    )
                },
            ),
            errors=errors,
        )

    @callback
    def _auth_of_entry(self, entry: TeslaConfigEntry) -> TeslaAuth:
        """Return the token manager of an entry.

        A loaded entry shares its own, so that a renewal here does not leave it
        with an outdated refresh token.
        """
        if entry.state is ConfigEntryState.LOADED:
            return entry.runtime_data.client.auth

        def store(tokens: TokenSet) -> None:
            self.hass.config_entries.async_update_entry(
                entry, data={**entry.data, **tokens_as_data(tokens)}
            )

        return create_auth(self.hass, entry.data, store)


class OptionsFlow(OptionsFlowWithReload):
    """Polling, Bluetooth, PIN and TeslaMate options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show all options in one form."""
        errors: dict[str, str] = {}
        options = self.config_entry.options
        if user_input is not None:
            new_options = dict(user_input)
            pin = (new_options.pop(ATTR_PIN, None) or "").strip()
            remove_pin = new_options.pop(CONF_REMOVE_PIN)
            prefix = new_options[CONF_MQTT_PREFIX].strip().strip("/")
            new_options[CONF_MQTT_PREFIX] = prefix
            if bluetooth_url := new_options.pop(CONF_BLUETOOTH_URL, "").strip():
                try:
                    bluetooth_url = normalize_bluetooth_url(bluetooth_url)
                    if await async_is_public(bluetooth_url):
                        raise ValueError("public address")
                    client = await async_create_client(
                        self.hass,
                        OWNER_CONNECTION,
                        create_auth(self.hass, self.config_entry.data),
                        bluetooth_url,
                    )
                    await client.async_check_bluetooth()
                except ValueError:
                    errors[CONF_BLUETOOTH_URL] = "invalid_bluetooth_url"
                except TeslaApiError:
                    errors[CONF_BLUETOOTH_URL] = "bluetooth_unreachable"
                else:
                    new_options[CONF_BLUETOOTH_URL] = bluetooth_url
            if pin and not is_valid_pin_format(pin):
                errors[ATTR_PIN] = "invalid_pin"
            elif pin and remove_pin:
                errors[CONF_REMOVE_PIN] = "pin_conflict"
            if not prefix or any(char in prefix for char in "+#\0"):
                errors[CONF_MQTT_PREFIX] = "invalid_prefix"
            if (
                new_options[CONF_MQTT_CAR_ID]
                and len(self.config_entry.data[CONF_VINS]) > 1
            ):
                errors[CONF_MQTT_CAR_ID] = "car_id_needs_single_car"
            if not errors:
                if pin:
                    (
                        new_options[CONF_PIN_SALT],
                        new_options[CONF_PIN_HASH],
                    ) = await self.hass.async_add_executor_job(create_pin_hash, pin)
                elif not remove_pin and CONF_PIN_HASH in options:
                    new_options[CONF_PIN_SALT] = options[CONF_PIN_SALT]
                    new_options[CONF_PIN_HASH] = options[CONF_PIN_HASH]
                return self.async_create_entry(data=new_options)
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, user_input or options
            ),
            errors=errors,
        )
