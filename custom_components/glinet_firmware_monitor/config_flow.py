"""Config flow for the GL.iNet Firmware Monitor integration."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import (
    CONF_HOST,
    CONF_PASSWORD,
    CONF_URL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
)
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
    LoginBlocked,
    NoStableFirmware,
    RouterInfo,
    SessionError,
    async_get_latest_stable,
    build_rpc_url,
    normalize_mac,
)
from .const import (
    CONF_SCAN_INTERVAL_HOURS,
    DEFAULT_HOST,
    DEFAULT_SCAN_INTERVAL_HOURS,
    DEFAULT_USERNAME,
    DEFAULT_VERIFY_SSL,
    DOMAIN,
    MAX_SCAN_INTERVAL_HOURS,
    MIN_SCAN_INTERVAL_HOURS,
    model_display_name,
)

_LOGGER = logging.getLogger(__name__)

_PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


async def _async_check_router(
    hass: HomeAssistant, url: str, username: str, password: str, verify_ssl: bool
) -> tuple[RouterInfo | None, str | None]:
    """Log in to the router. Returns (router info, form error key)."""
    try:
        router = await create_router_client(
            hass, url, username, password, verify_ssl
        ).async_get_router_info()
    except InvalidAuth:
        return None, "invalid_auth"
    except LoginBlocked:
        return None, "login_blocked"
    except CannotConnect:
        return None, "cannot_connect"
    except (InvalidResponse, SessionError):
        _LOGGER.debug("Unexpected router response while validating %s", url, exc_info=True)
        return None, "invalid_response"
    except Exception:
        _LOGGER.exception("Unexpected error while validating %s", url)
        return None, "unknown"
    return router, None


async def _async_check_cloud(hass: HomeAssistant, model: str) -> str | None:
    """Check GL.iNet publishes stable firmware for the model. Returns a form error key."""
    try:
        await async_get_latest_stable(async_get_clientsession(hass), model)
    except NoStableFirmware:
        return "unsupported_model"
    except CannotConnect:
        return "cloud_unreachable"
    except InvalidResponse:
        _LOGGER.debug("Unexpected firmware API response for %s", model, exc_info=True)
        return "cloud_invalid_response"
    except Exception:
        _LOGGER.exception("Unexpected error querying the firmware API for %s", model)
        return "unknown"
    return None


def _identity_error(entry: ConfigEntry, router: RouterInfo) -> str | None:
    """Check the router is the one the entry belongs to.

    Entries keyed by MAC (the normal case) require the router to report that
    same MAC. Entries for a router that never reported one can't be checked.
    """
    expected_mac = normalize_mac(entry.unique_id)
    if expected_mac is None or router.mac == expected_mac:
        return None
    if router.mac is None:
        return "cannot_verify_router"
    return "wrong_router"


def _canonical_url(url: Any) -> str | None:
    try:
        return build_rpc_url(url) if isinstance(url, str) else None
    except ValueError:
        return None


def _router_configured(
    entries: Iterable[ConfigEntry],
    url: str,
    mac: str | None,
    *,
    exclude: ConfigEntry | None = None,
) -> bool:
    """Whether another entry already monitors the router at url reporting mac.

    An entry keyed by MAC is the same router only if the MAC matches: its
    address is just where to find it, so two such entries may briefly point
    at the same address while routers move (polling reports the mismatch).
    A router without a MAC can only be told apart by its current address.
    """
    for other in entries:
        if exclude is not None and other.entry_id == exclude.entry_id:
            continue
        other_mac = normalize_mac(other.unique_id)
        if mac is not None and other_mac == mac:
            return True
        if (mac is None or other_mac is None) and _canonical_url(other.data.get(CONF_URL)) == url:
            return True
    return False


def _host_from_url(url: str) -> str:
    """The address to prefill for a stored RPC URL.

    The /rpc path is implied, unless dropping it would change the endpoint.
    """
    host = url.removesuffix("/rpc")
    return host if _canonical_url(host) == url else url


class GlinetFirmwareConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the router address and credentials."""
        errors: dict[str, str] = {}
        if user_input is not None:
            verify_ssl = user_input.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL)
            try:
                url = build_rpc_url(user_input[CONF_HOST])
            except ValueError:
                errors[CONF_HOST] = "invalid_host"
            else:
                router, error = await _async_check_router(
                    self.hass,
                    url,
                    user_input[CONF_USERNAME],
                    user_input[CONF_PASSWORD],
                    verify_ssl,
                )
                if router is not None:
                    # Without a MAC the entry gets no unique id (its entities
                    # are keyed by the entry id) and is identified by address.
                    # Setting None also clears a MAC from an earlier attempt.
                    await self.async_set_unique_id(router.mac)
                    # Adding the same router again is a no-op: it must not
                    # silently rewrite the existing entry's address.
                    if router.mac:
                        self._abort_if_unique_id_configured()
                    if _router_configured(self._async_current_entries(), url, router.mac):
                        return self.async_abort(reason="already_configured")
                    error = await _async_check_cloud(self.hass, router.model)
                if error is None and router is not None:
                    # Check again: another flow may have added or moved an entry
                    # to this router while the cloud was being checked. Nothing
                    # awaits between this check and creating the entry.
                    if _router_configured(self._async_current_entries(), url, router.mac):
                        return self.async_abort(reason="already_configured")
                    return self.async_create_entry(
                        title=model_display_name(router.model),
                        data={
                            CONF_URL: url,
                            CONF_USERNAME: user_input[CONF_USERNAME],
                            CONF_PASSWORD: user_input[CONF_PASSWORD],
                            CONF_VERIFY_SSL: verify_ssl,
                        },
                    )
                errors["base"] = error or "unknown"

        defaults = user_input or {}
        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=defaults.get(CONF_HOST, DEFAULT_HOST)): str,
                vol.Required(
                    CONF_USERNAME,
                    default=defaults.get(CONF_USERNAME, DEFAULT_USERNAME),
                ): str,
                vol.Required(CONF_PASSWORD): _PASSWORD_SELECTOR,
                vol.Required(
                    CONF_VERIFY_SSL,
                    default=defaults.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL),
                ): bool,
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start re-authentication after the router rejected the password."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new password.

        Only the router is checked: a GL.iNet cloud outage must not prevent
        saving a corrected password.
        """
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            router, error = await _async_check_router(
                self.hass,
                entry.data[CONF_URL],
                entry.data[CONF_USERNAME],
                user_input[CONF_PASSWORD],
                entry.data.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL),
            )
            if router is not None:
                if identity_error := _identity_error(entry, router):
                    # The address now leads to a different (or unidentifiable)
                    # router; storing a password that works there would mix up
                    # two devices. Reconfigure is the way to a new address.
                    return self.async_abort(reason=identity_error)
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )
            errors["base"] = error or "unknown"

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): _PASSWORD_SELECTOR}),
            description_placeholders={"url": entry.data[CONF_URL]},
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the router address, credentials or certificate check.

        The entry keeps its identity, so the router at the new address must be
        the same router. As in reauth, only the router is checked.
        """
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            verify_ssl = user_input.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL)
            # The stored password is never shown; leaving the field empty keeps it.
            password = user_input.get(CONF_PASSWORD) or entry.data[CONF_PASSWORD]
            try:
                url = build_rpc_url(user_input[CONF_HOST])
            except ValueError:
                errors[CONF_HOST] = "invalid_host"
            else:
                router, error = await _async_check_router(
                    self.hass, url, user_input[CONF_USERNAME], password, verify_ssl
                )
                if router is not None:
                    error = _identity_error(entry, router)
                if router is not None and error is None:
                    # Same rule as adding: don't end up monitoring a router
                    # another entry covers. MAC-keyed entries only clash by MAC,
                    # so routers that swapped addresses can both be fixed.
                    if _router_configured(
                        self._async_current_entries(), url, router.mac, exclude=entry
                    ):
                        return self.async_abort(reason="already_configured")
                    return self.async_update_reload_and_abort(
                        entry,
                        data_updates={
                            CONF_URL: url,
                            CONF_USERNAME: user_input[CONF_USERNAME],
                            CONF_PASSWORD: password,
                            CONF_VERIFY_SSL: verify_ssl,
                        },
                    )
                errors["base"] = error or "unknown"

        defaults = user_input or {
            CONF_HOST: _host_from_url(entry.data[CONF_URL]),
            CONF_USERNAME: entry.data[CONF_USERNAME],
            CONF_VERIFY_SSL: entry.data.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL),
        }
        schema = vol.Schema(
            {
                vol.Required(CONF_HOST, default=defaults[CONF_HOST]): str,
                vol.Required(CONF_USERNAME, default=defaults[CONF_USERNAME]): str,
                vol.Optional(CONF_PASSWORD): _PASSWORD_SELECTOR,
                vol.Required(
                    CONF_VERIFY_SSL,
                    default=defaults.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL),
                ): bool,
            }
        )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=schema,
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
