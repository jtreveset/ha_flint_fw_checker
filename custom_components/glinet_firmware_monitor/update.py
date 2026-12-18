"""Firmware update entity for the GL.iNet Firmware Monitor integration.

This entity is read-only: it reports updates but cannot install them.
"""

from __future__ import annotations

from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import version_key
from .const import firmware_download_page
from .coordinator import GlinetFirmwareConfigEntry, GlinetFirmwareCoordinator
from .entity import GlinetFirmwareEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GlinetFirmwareConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the firmware update entity."""
    async_add_entities([GlinetFirmwareUpdate(entry.runtime_data)])


class GlinetFirmwareUpdate(GlinetFirmwareEntity, UpdateEntity):
    """Stable firmware available for the router."""

    _attr_device_class = UpdateDeviceClass.FIRMWARE
    _attr_supported_features = UpdateEntityFeature.RELEASE_NOTES
    _attr_translation_key = "firmware"

    def __init__(self, coordinator: GlinetFirmwareCoordinator) -> None:
        """Initialise the entity."""
        super().__init__(coordinator, "firmware")
        self._attr_release_url = firmware_download_page(coordinator.data.router.model)
        self._attr_title = "GL.iNet firmware (stable)"

    @property
    def entity_picture(self) -> str | None:
        """No picture, so the frontend shows the entity icon from icons.json.

        Home Assistant's default for update entities is the integration's brand
        icon (from 2026.3 the local brand/icon.png, before that a "not
        available" placeholder from brands.home-assistant.io). The brand icon's
        update arrow looks like an update is waiting even when the firmware is
        up to date. UpdateEntity ignores _attr_entity_picture, hence the
        override.
        """
        return None

    @property
    def installed_version(self) -> str:
        """Firmware version installed on the router."""
        return self.coordinator.data.router.firmware_version

    @property
    def latest_version(self) -> str:
        """Newest stable firmware published by GL.iNet."""
        return self.coordinator.data.latest.version

    def version_is_newer(self, latest_version: str, installed_version: str) -> bool:
        """Compare with the same numeric rule used to pick the latest release."""
        return version_key(latest_version) > version_key(installed_version)

    async def async_release_notes(self) -> str | None:
        """Release notes (HTML from GL.iNet, which the frontend renders)."""
        return self.coordinator.data.latest.release_notes
