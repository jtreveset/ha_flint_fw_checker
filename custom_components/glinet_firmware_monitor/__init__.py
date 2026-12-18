"""GL.iNet Firmware Monitor: notify when new stable router firmware is out."""

from __future__ import annotations

from homeassistant.const import (
    CONF_PASSWORD,
    CONF_URL,
    CONF_USERNAME,
    CONF_VERIFY_SSL,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import GlinetRouterClient
from .const import DEFAULT_VERIFY_SSL
from .coordinator import (
    GlinetFirmwareConfigEntry,
    GlinetFirmwareCoordinator,
    interval_from_options,
)

PLATFORMS: list[Platform] = [Platform.UPDATE, Platform.SENSOR]


def create_router_client(
    hass: HomeAssistant, url: str, username: str, password: str, verify_ssl: bool
) -> GlinetRouterClient:
    """Create a router client.

    GL.iNet routers serve HTTPS with a self-signed certificate, so by default
    TLS verification is off for the (local) router connection. The GL.iNet
    cloud API always uses a verified session.
    """
    return GlinetRouterClient(
        async_get_clientsession(hass, verify_ssl=verify_ssl), url, username, password
    )


async def async_setup_entry(hass: HomeAssistant, entry: GlinetFirmwareConfigEntry) -> bool:
    """Set up GL.iNet Firmware Monitor from a config entry."""
    router = create_router_client(
        hass,
        entry.data[CONF_URL],
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
        entry.data.get(CONF_VERIFY_SSL, DEFAULT_VERIFY_SSL),
    )
    coordinator = GlinetFirmwareCoordinator(hass, entry, router, async_get_clientsession(hass))
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GlinetFirmwareConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_entry_updated(hass: HomeAssistant, entry: GlinetFirmwareConfigEntry) -> None:
    # Only the check interval can change through options, and it is applied
    # live. Data changes (reauth, reconfigure) are reloaded by the flow that
    # makes them; the interval is then unchanged, so this does nothing.
    await entry.runtime_data.async_set_normal_interval(interval_from_options(entry))
