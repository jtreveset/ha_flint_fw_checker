"""Config flow for the GL.iNet Firmware Monitor integration."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PASSWORD, CONF_URL, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import create_router_client
from .api import (
    CannotConnect,
    InvalidAuth,
    InvalidResponse,
    NoStableFirmware,
    RouterInfo,
    async_get_latest_stable,
    build_rpc_url,
)
from .const import (
    CONF_SCAN_INTERVAL_HOURS,
    DEFAULT_HOST,
    DEFAULT_SCAN_INTERVAL_HOURS,
    DEFAULT_USERNAME,
    DOMAIN,
    MAX_SCAN_INTERVAL_HOURS,
    MIN_SCAN_INTERVAL_HOURS,
    model_display_name,
)

_LOGGER = logging.getLogger(__name__)

_PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


async def _async_validate(
    hass: HomeAssistant, url: str, username: str, password: str
) -> tuple[RouterInfo, dict[str, str]]:
    """Log in to the router and check GL.iNet publishes firmware for it.

    Returns the router info (when the login worked) and a form-errors dict.
    """
    router: RouterInfo | None = None
    try:
        router = await create_router_client(hass, url, username, password).async_get_router_info()
        await async_get_latest_stable(async_get_clientsession(hass), router.model)
    except InvalidAuth:
        return router, {"base": "invalid_auth"}
    except NoStableFirmware:
        return router, {"base": "unsupported_model"}
    except CannotConnect:
        return router, {"base": "cannot_connect" if router is None else "cloud_unreachable"}
    except InvalidResponse:
        _LOGGER.debug("Unexpected response while validating %s", url, exc_info=True)
        return router, {"base": "invalid_response"}
    except Exception:
        _LOGGER.exception("Unexpected error while validating %s", url)
        return router, {"base": "unknown"}
    return router, {}


class GlinetFirmwareConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the router address and credentials."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                url = build_rpc_url(user_input[CONF_HOST])
            except ValueError:
                errors[CONF_HOST] = "invalid_host"
            else:
                router, errors = await _async_validate(
                    self.hass,
                    url,
                    user_input[CONF_USERNAME],
                    user_input[CONF_PASSWORD],
                )
                if not errors:
                    await self.async_set_unique_id(router.mac or url)
                    self._abort_if_unique_id_configured(updates={CONF_URL: url})
                    return self.async_create_entry(
                        title=model_display_name(router.model),
                        data={
                            CONF_URL: url,
                            CONF_USERNAME: user_input[CONF_USERNAME],
                            CONF_PASSWORD: user_input[CONF_PASSWORD],
                        },
                    )

        defaults = user_input or {}
        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, DEFAULT_HOST)): str,
                vol.Required(
                    CONF_USERNAME,
                    default=defaults.get(CONF_USERNAME, DEFAULT_USERNAME),
                ): str,
                vol.Required(CONF_PASSWORD): _PASSWORD_SELECTOR,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start re-authentication after the router rejected the password."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new password."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            _, errors = await _async_validate(
                self.hass,
                entry.data[CONF_URL],
                entry.data[CONF_USERNAME],
                user_input[CONF_PASSWORD],
            )
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): _PASSWORD_SELECTOR}),
            description_placeholders={"url": entry.data[CONF_URL]},
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return GlinetFirmwareOptionsFlow()


class GlinetFirmwareOptionsFlow(OptionsFlow):
    """Let the user change how often to check."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(
                data={CONF_SCAN_INTERVAL_HOURS: int(user_input[CONF_SCAN_INTERVAL_HOURS])}
            )

        current = self.config_entry.options.get(
            CONF_SCAN_INTERVAL_HOURS, DEFAULT_SCAN_INTERVAL_HOURS
        )
        schema = vol.Schema(
            {
                vol.Required(CONF_SCAN_INTERVAL_HOURS, default=current): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_SCAN_INTERVAL_HOURS,
                        max=MAX_SCAN_INTERVAL_HOURS,
                        step=1,
                        mode=NumberSelectorMode.BOX,
                        unit_of_measurement="h",
                    )
                )
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
