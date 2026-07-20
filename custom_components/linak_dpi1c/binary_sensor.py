"""Binary sensor entities for LINAK DPI1C."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LinakDpi1cCoordinator
from .entity import LinakDpi1cEntity

MOVING_DESCRIPTION = BinarySensorEntityDescription(
    key="moving",
    translation_key="moving",
    name="Moving",
    icon="mdi:desk",
)

CONNECTED_DESCRIPTION = BinarySensorEntityDescription(
    key="connected",
    translation_key="connected",
    name="Connected",
    device_class=BinarySensorDeviceClass.CONNECTIVITY,
    entity_category=EntityCategory.DIAGNOSTIC,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up LINAK DPI1C binary sensors."""
    coordinator: LinakDpi1cCoordinator = entry.runtime_data
    async_add_entities(
        [
            LinakDpi1cMovingSensor(coordinator, MOVING_DESCRIPTION),
            LinakDpi1cConnectedSensor(coordinator, CONNECTED_DESCRIPTION),
        ]
    )


class LinakDpi1cMovingSensor(LinakDpi1cEntity, BinarySensorEntity):
    """Moving state for the desk."""

    @property
    def is_on(self) -> bool | None:
        """Return true if the desk is moving."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.moving


class LinakDpi1cConnectedSensor(LinakDpi1cEntity, BinarySensorEntity):
    """Bluetooth connection state for the desk."""

    @property
    def available(self) -> bool:
        """Keep the connection diagnostic available while disconnected."""
        return self.coordinator.data is not None

    @property
    def is_on(self) -> bool | None:
        """Return true if the desk is connected."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.connected
