"""Diagnostic sensors for the GL.iNet Firmware Monitor integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import FirmwareData, GlinetFirmwareConfigEntry, GlinetFirmwareCoordinator
from .entity import GlinetFirmwareEntity

PARALLEL_UPDATES = 0


@dataclass(frozen=True, kw_only=True)
class GlinetFirmwareSensorDescription(SensorEntityDescription):
    """Describes a firmware sensor."""

    value_fn: Callable[[FirmwareData], str | datetime | None]
    attrs_fn: Callable[[FirmwareData], dict[str, Any]] | None = None


SENSORS: tuple[GlinetFirmwareSensorDescription, ...] = (
    GlinetFirmwareSensorDescription(
        key="installed_firmware",
        translation_key="installed_firmware",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.router.firmware_version,
        attrs_fn=lambda data: {"firmware_type": data.router.firmware_type},
    ),
    GlinetFirmwareSensorDescription(
        key="latest_stable_firmware",
        translation_key="latest_stable_firmware",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.latest.version,
        attrs_fn=lambda data: {
            "release_time": data.latest.release_time,
            "download_url": data.latest.download_url,
            "sha256": data.latest.sha256,
        },
    ),
    GlinetFirmwareSensorDescription(
        key="last_check",
        translation_key="last_check",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda data: data.checked_at,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GlinetFirmwareConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the firmware sensors."""
    coordinator = entry.runtime_data
    async_add_entities(GlinetFirmwareSensor(coordinator, description) for description in SENSORS)


class GlinetFirmwareSensor(GlinetFirmwareEntity, SensorEntity):
    """A firmware-related value."""

    entity_description: GlinetFirmwareSensorDescription

    def __init__(
        self,
        coordinator: GlinetFirmwareCoordinator,
        description: GlinetFirmwareSensorDescription,
    ) -> None:
        """Initialise the sensor."""
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> str | datetime | None:
        """Return the sensor value."""
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Return extra attributes."""
        if self.entity_description.attrs_fn is None:
            return None
        return self.entity_description.attrs_fn(self.coordinator.data)
