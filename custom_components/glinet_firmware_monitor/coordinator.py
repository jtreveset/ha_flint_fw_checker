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
    normalize_mac,
)
from .const import (
    CONF_SCAN_INTERVAL_HOURS,
    DEFAULT_SCAN_INTERVAL_HOURS,
    DOMAIN,
    MAX_CONSECUTIVE_AUTH_FAILURES,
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


def interval_from_options(entry: ConfigEntry) -> timedelta:
    """The configured (normal) check interval."""
    return timedelta(hours=entry.options.get(CONF_SCAN_INTERVAL_HOURS, DEFAULT_SCAN_INTERVAL_HOURS))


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
        self._normal_interval = interval_from_options(entry)
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=self._normal_interval,
        )
        self._router = router
        self._cloud_session = cloud_session
        # Entries are keyed by the router's MAC when it reports one; otherwise
        # by URL, and then the router's identity cannot be checked.
        self._expected_mac = normalize_mac(entry.unique_id)
        self._auth_failures = 0

    async def async_set_normal_interval(self, interval: timedelta) -> None:
        """Apply a new check interval without reloading the entry."""
        if interval == self._normal_interval:
            return
        self._normal_interval = interval
        self.update_interval = interval
        # Refresh now so the next check is scheduled with the new interval.
        await self.async_request_refresh()

    async def _async_update_data(self) -> FirmwareData:
        try:
            router = await self._router.async_get_router_info()
        except InvalidAuth as err:
            # GL.iNet occasionally rejects a correct password, so while polling
            # only ask for a new one after several rejected logins without a
            # successful router read in between (other failures neither count
            # nor reset), then stop rather than risk locking the router. At
            # setup ask immediately: setup retries create a new coordinator, so
            # counting there would retry a wrong password indefinitely.
            self._auth_failures += 1
            if self.data is None or self._auth_failures >= MAX_CONSECUTIVE_AUTH_FAILURES:
                raise ConfigEntryAuthFailed(f"Router rejected the login: {err}") from err
            self._retry_soon()
            raise UpdateFailed(
                f"Router rejected the login ({self._auth_failures}/"
                f"{MAX_CONSECUTIVE_AUTH_FAILURES} before asking for the password): {err}"
            ) from err
        except GlinetError as err:
            self._retry_soon()
            raise UpdateFailed(f"Could not read firmware from router: {err}") from err
        self._auth_failures = 0

        if self._expected_mac and router.mac != self._expected_mac:
            # The address now leads to a different GL.iNet device (DHCP/DNS
            # change), or to one whose identity can't be confirmed. Don't
            # report someone else's firmware as this router's.
            self._retry_soon()
            if router.mac is None:
                raise UpdateFailed(
                    "The router at the configured address did not report its MAC address, "
                    f"so it can't be confirmed to be the configured router ({self._expected_mac})."
                )
            raise UpdateFailed(
                f"A different router (MAC {router.mac}) answers at the configured "
                f"address; expected {self._expected_mac}. Use Reconfigure on the integration "
                "entry to enter the router's current address."
            )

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
