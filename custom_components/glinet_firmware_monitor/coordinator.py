"""Data update coordinator for the GL.iNet Firmware Monitor integration."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging

import aiohttp

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    FirmwareRelease,
    GlinetError,
    GlinetRouterClient,
    InvalidAuth,
    RouterInfo,
    async_get_latest_stable,
)
from .const import (
    CONF_SCAN_INTERVAL_HOURS,
    DEFAULT_SCAN_INTERVAL_HOURS,
    DOMAIN,
    RETRY_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)

type GlinetFirmwareConfigEntry = ConfigEntry[GlinetFirmwareCoordinator]


@dataclass(frozen=True, slots=True)
class FirmwareData:
    """Result of one firmware check."""

    router: RouterInfo
    latest: FirmwareRelease
    checked_at: datetime


class GlinetFirmwareCoordinator(DataUpdateCoordinator[FirmwareData]):
    """Fetch the installed and the latest stable firmware once per interval."""

    config_entry: GlinetFirmwareConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: GlinetFirmwareConfigEntry,
        router: GlinetRouterClient,
        cloud_session: aiohttp.ClientSession,
    ) -> None:
        """Initialise the coordinator."""
        self._normal_interval = timedelta(
            hours=entry.options.get(CONF_SCAN_INTERVAL_HOURS, DEFAULT_SCAN_INTERVAL_HOURS)
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=self._normal_interval,
        )
        self._router = router
        self._cloud_session = cloud_session

    async def _async_update_data(self) -> FirmwareData:
        try:
            router = await self._router.async_get_router_info()
        except InvalidAuth as err:
            # Stops polling and asks the user to re-enter the password, rather
            # than hammering the router (which locks out after failed logins).
            raise ConfigEntryAuthFailed(f"Router rejected the login: {err}") from err
        except GlinetError as err:
            self._retry_soon()
            raise UpdateFailed(f"Could not read firmware from router: {err}") from err

        try:
            latest = await async_get_latest_stable(self._cloud_session, router.model)
        except GlinetError as err:
            self._retry_soon()
            raise UpdateFailed(f"Could not get latest stable firmware from GL.iNet: {err}") from err

        if self.update_interval != self._normal_interval:
            _LOGGER.info("Firmware check succeeded again; back to normal interval")
            self.update_interval = self._normal_interval

        _LOGGER.debug(
            "Router %s reports firmware %s; latest stable is %s",
            router.model,
            router.firmware_version,
            latest.version,
        )
        return FirmwareData(router=router, latest=latest, checked_at=dt_util.utcnow())

    def _retry_soon(self) -> None:
        if self._normal_interval > RETRY_INTERVAL:
            self.update_interval = RETRY_INTERVAL
