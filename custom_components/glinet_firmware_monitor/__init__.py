"""GL.iNet Firmware Monitor: notify when new stable router firmware is out."""

from __future__ import annotations

from homeassistant.const import CONF_PASSWORD, CONF_URL, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import GlinetRouterClient
from .coordinator import GlinetFirmwareConfigEntry, GlinetFirmwareCoordinator

PLATFORMS: list[Platform] = [Platform.UPDATE, Platform.SENSOR]


def create_router_client(
    hass: HomeAssistant, url: str, username: str, password: str
) -> GlinetRouterClient:
    """Create a router client.

    GL.iNet routers serve HTTPS with a self-signed certificate, so TLS
    verification is disabled for the (local) router connection only.
    """
    return GlinetRouterClient(
        async_get_clientsession(hass, verify_ssl=False), url, username, password
    )


async def async_setup_entry(hass: HomeAssistant, entry: GlinetFirmwareConfigEntry) -> bool:
    """Set up GL.iNet Firmware Monitor from a config entry."""
    router = create_router_client(
        hass, entry.data[CONF_URL], entry.data[CONF_USERNAME], entry.data[CONF_PASSWORD]
    )
    coordinator = GlinetFirmwareCoordinator(hass, entry, router, async_get_clientsession(hass))
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GlinetFirmwareConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_options_updated(hass: HomeAssistant, entry: GlinetFirmwareConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
