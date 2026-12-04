"""UI setup and options flow for Medusa Protect."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import uuid4

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import (
    MedusaApiClient,
    MedusaApiError,
    MedusaAuthenticationError,
    MedusaConnectionError,
)
from .const import (
    API_ENVIRONMENTS,
    CONF_ACCESS_TOKEN,
    CONF_ACCESS_TOKEN_EXPIRES_AT,
    CONF_ALLOWED_CLOSE_DEVICE_IDS,
    CONF_ALLOWED_OPEN_DEVICE_IDS,
    CONF_AUTH_VERSION,
    CONF_CONSUMPTION_INTERVAL,
    CONF_CUSTOMER_ID,
    CONF_DEVICE_ID,
    CONF_EMAIL,
    CONF_ENVIRONMENT,
    CONF_REFRESH_TOKEN,
    CONF_REFRESH_TOKEN_EXPIRES_AT,
    CONF_SCAN_INTERVAL,
    CONF_SCOPES,
    CONF_SESSION_ID,
    DEFAULT_CONSUMPTION_INTERVAL,
    DEFAULT_ENVIRONMENT,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    HA_AUTH_VERSION,
    MAX_CONSUMPTION_INTERVAL,
    MAX_SCAN_INTERVAL,
    MIN_CONSUMPTION_INTERVAL,
    MIN_SCAN_INTERVAL,
)
from .models import MedusaTokens, allowed_close_device_ids, allowed_open_device_ids
from .session_store import (
    CONF_SESSION_STORAGE_VERSION,
    SESSION_STORAGE_VERSION,
    MedusaSessionStore,
)


def _account_id(environment: str, customer_id: str) -> str:
    """Keep existing production IDs stable and isolate test accounts."""

    return (
        customer_id if environment == "production" else f"{environment}:{customer_id}"
    )


def _token_data(tokens: MedusaTokens, customer_id: str) -> dict[str, Any]:
    """Persist only a complete dedicated Home Assistant session."""

    if (
        not tokens.session_id
        or not tokens.refresh_token
        or tokens.refresh_token_expires_at is None
        or tokens.customer_id != customer_id
    ):
        raise MedusaAuthenticationError("Home Assistant session metadata is incomplete")
    return {
        CONF_AUTH_VERSION: HA_AUTH_VERSION,
        CONF_CUSTOMER_ID: customer_id,
        CONF_SESSION_ID: tokens.session_id,
        CONF_ACCESS_TOKEN: tokens.access_token,
        CONF_ACCESS_TOKEN_EXPIRES_AT: tokens.access_token_expires_at,
        CONF_REFRESH_TOKEN: tokens.refresh_token,
        CONF_REFRESH_TOKEN_EXPIRES_AT: tokens.refresh_token_expires_at,
        CONF_SCOPES: list(tokens.scopes),
    }


async def _discard_session(client: MedusaApiClient) -> None:
    """Revoke only the newly created session after an unfinished setup."""

    try:
        await client.async_revoke_session()
    except Exception:
        # Cleanup must not hide the original validation error or flow abort.
        # Do not include account data, server responses or tokens in logs.
        pass


class MedusaProtectConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Configure a Medusa customer account."""

    VERSION = 2
    _device_id: str | None = None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Log in once and retain only the issued API tokens."""

        errors: dict[str, str] = {}
        if user_input is not None:
            environment = user_input.get(CONF_ENVIRONMENT, DEFAULT_ENVIRONMENT)
            if environment not in API_ENVIRONMENTS:
                return self.async_abort(reason="invalid_environment")
            email = str(user_input[CONF_EMAIL]).strip().lower()
            if self._device_id is None:
                self._device_id = f"home-assistant-{uuid4()}"
            client = MedusaApiClient(
                async_get_clientsession(self.hass),
                base_url=API_ENVIRONMENTS[environment],
                device_id=self._device_id,
            )
            retained = False
            signed_in = False
            try:
                await client.async_login(email, user_input[CONF_PASSWORD])
                signed_in = True
                customer = await client.async_get_customer()
                await client.async_get_devices()
                # Reads can rotate the tokens: retain the current pair, not the
                # original login response which may already have been consumed.
                tokens = client.tokens
                if tokens is None:
                    raise MedusaAuthenticationError("Home Assistant login required")
                data = _token_data(tokens, customer.customer_id)
                await self.async_set_unique_id(
                    _account_id(environment, customer.customer_id)
                )
                self._abort_if_unique_id_configured()
                result = self.async_create_entry(
                    title=(
                        f"{customer.name} (Development)"
                        if environment == "development"
                        else customer.name
                    ),
                    data={
                        CONF_EMAIL: email,
                        CONF_DEVICE_ID: self._device_id,
                        CONF_ENVIRONMENT: environment,
                        **data,
                    },
                )
                retained = True
                return result
            except MedusaAuthenticationError:
                errors["base"] = "invalid_auth"
            except MedusaConnectionError:
                errors["base"] = "cannot_connect"
            except (MedusaApiError, ValueError):
                errors["base"] = "unknown"
            finally:
                if signed_in and not retained:
                    await _discard_session(client)

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_ENVIRONMENT,
                    default=(user_input or {}).get(
                        CONF_ENVIRONMENT, DEFAULT_ENVIRONMENT
                    ),
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=list(API_ENVIRONMENTS),
                        mode=SelectSelectorMode.DROPDOWN,
                        translation_key="environment",
                    )
                ),
                vol.Required(CONF_EMAIL): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.EMAIL)
                ),
                vol.Required(CONF_PASSWORD): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reauth(
        self, _entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start reauthentication for an expired account."""

        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Replace tokens after the customer signs in again."""

        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        environment = entry.data.get(CONF_ENVIRONMENT)
        if environment not in API_ENVIRONMENTS:
            return self.async_abort(reason="invalid_environment")
        if user_input is not None:
            client = MedusaApiClient(
                async_get_clientsession(self.hass),
                base_url=API_ENVIRONMENTS[environment],
                device_id=entry.data[CONF_DEVICE_ID],
            )
            retained = False
            signed_in = False
            try:
                await client.async_login(
                    entry.data[CONF_EMAIL], user_input[CONF_PASSWORD]
                )
                signed_in = True
                customer = await client.async_get_customer()
                tokens = client.tokens
                if tokens is None:
                    raise MedusaAuthenticationError("Home Assistant login required")
                data = _token_data(tokens, customer.customer_id)
                await self.async_set_unique_id(
                    _account_id(environment, customer.customer_id)
                )
                self._abort_if_unique_id_mismatch(reason="wrong_account")
                if (
                    entry.data.get(CONF_CUSTOMER_ID, customer.customer_id)
                    != customer.customer_id
                ):
                    return self.async_abort(reason="wrong_account")
                store = MedusaSessionStore(
                    self.hass,
                    entry.entry_id,
                    environment=environment,
                    customer_id=customer.customer_id,
                    device_id=entry.data[CONF_DEVICE_ID],
                )
                await store.async_replace(tokens)
                data[CONF_SESSION_STORAGE_VERSION] = SESSION_STORAGE_VERSION
                result = self.async_update_reload_and_abort(entry, data_updates=data)
                retained = True
                return result
            except MedusaAuthenticationError:
                errors["base"] = "invalid_auth"
            except MedusaConnectionError:
                errors["base"] = "cannot_connect"
            except (MedusaApiError, ValueError):
                errors["base"] = "unknown"
            finally:
                if signed_in and not retained:
                    await _discard_session(client)

        schema = vol.Schema(
            {
                vol.Required(CONF_PASSWORD): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                )
            }
        )
        return self.async_show_form(
            step_id="reauth_confirm", data_schema=schema, errors=errors
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: config_entries.ConfigEntry):
        """Return the Medusa options flow."""

        return MedusaProtectOptionsFlow()


class MedusaProtectOptionsFlow(OptionsFlowWithReload):
    """Configure polling and independent per-device valve permissions."""

    def _close_device_choices(self) -> dict[str, str]:
        """Use this loaded hub's current reads, never the global device registry."""

        runtime = getattr(self.config_entry, "runtime_data", None)
        coordinator = getattr(runtime, "coordinator", None)
        if coordinator is None or coordinator.data is None:
            return {}
        return {
            device_id: f"{device.name} (SN {device.serial_number})"
            for device_id, device in coordinator.data.devices.items()
            if device.device_id == device_id
            and device.serial_number
            and coordinator.is_device_data_fresh(device_id)
        }

    def _open_device_choices(self, choices: dict[str, str]) -> dict[str, str]:
        """Offer only known online devices for explicit opening."""

        if self.config_entry.data.get(CONF_ENVIRONMENT) not in API_ENVIRONMENTS:
            return {}
        runtime = getattr(self.config_entry, "runtime_data", None)
        coordinator = getattr(runtime, "coordinator", None)
        if coordinator is None or coordinator.data is None:
            return {}
        return {
            device_id: label
            for device_id, label in choices.items()
            if (device := coordinator.data.devices[device_id]).connectivity is True
            and device.connectivity_state == "online"
            and device.telemetry_state == "fresh"
            and device.valve_state in {"open", "closed"}
            and device.leak_detected is False
        }

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage customer-visible integration options."""

        options = self.config_entry.options
        choices = self._close_device_choices()
        known_environment = (
            self.config_entry.data.get(CONF_ENVIRONMENT) in API_ENVIRONMENTS
        )
        open_choices = self._open_device_choices(choices)
        errors: dict[str, str] = {}
        selected = sorted(
            allowed_close_device_ids(options.get(CONF_ALLOWED_CLOSE_DEVICE_IDS))
            & choices.keys()
        )
        selected_open = sorted(
            allowed_open_device_ids(options.get(CONF_ALLOWED_OPEN_DEVICE_IDS))
            & open_choices.keys()
        )
        if user_input is not None:
            submitted = user_input.get(CONF_ALLOWED_CLOSE_DEVICE_IDS, [])
            submitted_ids = allowed_close_device_ids(submitted)
            if (
                not isinstance(submitted, list)
                or len(submitted_ids) != len(submitted)
                or not submitted_ids <= choices.keys()
            ):
                errors[CONF_ALLOWED_CLOSE_DEVICE_IDS] = "invalid_close_devices"
            submitted_open = user_input.get(CONF_ALLOWED_OPEN_DEVICE_IDS, [])
            submitted_open_ids = allowed_open_device_ids(submitted_open)
            if (
                not isinstance(submitted_open, list)
                or len(submitted_open_ids) != len(submitted_open)
                or not submitted_open_ids <= open_choices.keys()
            ):
                errors[CONF_ALLOWED_OPEN_DEVICE_IDS] = "invalid_open_devices"
            if not errors:
                # Deliberately discard legacy global permissions. No implicit
                # migration, wildcard or permission for subsequently found devices.
                return self.async_create_entry(
                    data={
                        CONF_ALLOWED_CLOSE_DEVICE_IDS: sorted(submitted_ids),
                        **(
                            {CONF_ALLOWED_OPEN_DEVICE_IDS: sorted(submitted_open_ids)}
                            if known_environment
                            else {}
                        ),
                        CONF_SCAN_INTERVAL: user_input.get(
                            CONF_SCAN_INTERVAL,
                            options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                        ),
                        CONF_CONSUMPTION_INTERVAL: user_input.get(
                            CONF_CONSUMPTION_INTERVAL,
                            options.get(
                                CONF_CONSUMPTION_INTERVAL,
                                DEFAULT_CONSUMPTION_INTERVAL,
                            ),
                        ),
                    }
                )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_ALLOWED_CLOSE_DEVICE_IDS,
                    default=selected,
                ): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            {"value": device_id, "label": label}
                            for device_id, label in sorted(choices.items())
                        ],
                        multiple=True,
                        custom_value=False,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                **(
                    {
                        vol.Required(
                            CONF_ALLOWED_OPEN_DEVICE_IDS, default=selected_open
                        ): SelectSelector(
                            SelectSelectorConfig(
                                options=[
                                    {"value": device_id, "label": label}
                                    for device_id, label in sorted(open_choices.items())
                                ],
                                multiple=True,
                                custom_value=False,
                                mode=SelectSelectorMode.DROPDOWN,
                            )
                        )
                    }
                    if known_environment
                    else {}
                ),
                vol.Required(
                    CONF_SCAN_INTERVAL,
                    default=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_SCAN_INTERVAL,
                        max=MAX_SCAN_INTERVAL,
                        step=10,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement="s",
                    )
                ),
                vol.Required(
                    CONF_CONSUMPTION_INTERVAL,
                    default=options.get(
                        CONF_CONSUMPTION_INTERVAL, DEFAULT_CONSUMPTION_INTERVAL
                    ),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_CONSUMPTION_INTERVAL,
                        max=MAX_CONSUMPTION_INTERVAL,
                        step=300,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement="s",
                    )
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
