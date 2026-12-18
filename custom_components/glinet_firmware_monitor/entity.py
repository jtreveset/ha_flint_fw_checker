"""Base entity for the GL.iNet Firmware Monitor integration."""

from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, model_display_name
from .coordinator import GlinetFirmwareCoordinator


class GlinetFirmwareEntity(CoordinatorEntity[GlinetFirmwareCoordinator]):
    """Common device info for all entities of a config entry."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: GlinetFirmwareCoordinator, key: str) -> None:
        """Initialise the entity."""
        super().__init__(coordinator)
        entry = coordinator.config_entry
        router = coordinator.data.router
        self._attr_unique_id = f"{entry.unique_id or entry.entry_id}_{key}"
        # Sharing the MAC connection lets Home Assistant merge this device with
        # the same router created by other integrations, when the MACs match.
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.unique_id or entry.entry_id)},
            connections={(CONNECTION_NETWORK_MAC, router.mac)} if router.mac else set(),
            manufacturer=MANUFACTURER,
            model=router.model.upper(),
            name=model_display_name(router.model),
            # No sw_version: it would go stale between reloads and could overwrite
            # what another integration reports for the same (merged) device.
        )
