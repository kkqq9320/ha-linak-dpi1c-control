"""Shared entity helpers for LINAK DPI1C."""

from __future__ import annotations

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import DeviceInfo, EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, MODEL
from .coordinator import LinakDpi1cCoordinator


class LinakDpi1cEntity(CoordinatorEntity[LinakDpi1cCoordinator]):
    """Base entity for a LINAK DPI1C desk."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: LinakDpi1cCoordinator,
        description: EntityDescription,
    ) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.address}_{description.key}"
        self._attr_translation_key = description.translation_key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.address)},
            connections={(dr.CONNECTION_BLUETOOTH, coordinator.address)},
            name=coordinator.device_name,
            manufacturer=MANUFACTURER,
            model=MODEL,
        )

    @property
    def available(self) -> bool:
        """Return whether fresh data can be obtained from the desk."""
        return (
            super().available
            and self.coordinator.data is not None
            and self.coordinator.data.connected
        )
