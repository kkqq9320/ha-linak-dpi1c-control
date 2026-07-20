"""Number entities for LINAK DPI1C."""

from __future__ import annotations

from homeassistant.components.number import (
    NumberEntity,
    NumberEntityDescription,
    NumberMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfLength
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LinakDpi1cCoordinator
from .entity import LinakDpi1cEntity
from .protocol import (
    CURRENT_HEIGHT_MAX_CM,
    CURRENT_HEIGHT_MIN_CM,
    MAX_HEIGHT_CM,
    MIN_HEIGHT_CM,
    target_max_height_cm,
    target_min_height_cm,
)

TARGET_HEIGHT_DESCRIPTION = NumberEntityDescription(
    key="target_height",
    translation_key="target_height",
    name="Target height",
    native_min_value=MIN_HEIGHT_CM,
    native_max_value=MAX_HEIGHT_CM,
    native_step=0.1,
    native_unit_of_measurement=UnitOfLength.CENTIMETERS,
    mode=NumberMode.SLIDER,
    icon="mdi:human-male-height",
)

MEASURED_HEIGHT_DESCRIPTION = NumberEntityDescription(
    key="measured_height",
    translation_key="measured_height",
    name="Measured height",
    native_min_value=CURRENT_HEIGHT_MIN_CM,
    native_max_value=CURRENT_HEIGHT_MAX_CM,
    native_step=0.1,
    native_unit_of_measurement=UnitOfLength.CENTIMETERS,
    mode=NumberMode.BOX,
    icon="mdi:ruler",
    entity_category=EntityCategory.CONFIG,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up LINAK DPI1C numbers."""
    coordinator: LinakDpi1cCoordinator = entry.runtime_data
    async_add_entities(
        [
            LinakDpi1cTargetHeightNumber(coordinator, TARGET_HEIGHT_DESCRIPTION),
            LinakDpi1cMeasuredHeightNumber(coordinator, MEASURED_HEIGHT_DESCRIPTION),
        ]
    )


class LinakDpi1cTargetHeightNumber(LinakDpi1cEntity, NumberEntity):
    """Target height number."""

    @property
    def native_min_value(self) -> float:
        """Return minimum target height for the current calibration."""
        if self.coordinator.data is None:
            return MIN_HEIGHT_CM
        return target_min_height_cm(self.coordinator.data.height_base_cm)

    @property
    def native_max_value(self) -> float:
        """Return maximum target height for the current calibration."""
        if self.coordinator.data is None:
            return MAX_HEIGHT_CM
        return target_max_height_cm(self.coordinator.data.height_base_cm)

    @property
    def native_value(self) -> float | None:
        """Return target height."""
        if self.coordinator.data is None:
            return None
        if self.coordinator.data.target_height_cm is not None:
            return self.coordinator.data.target_height_cm
        return self.coordinator.data.height_cm

    async def async_set_native_value(self, value: float) -> None:
        """Set target height."""
        await self.coordinator.client.async_move_to_height(value)


class LinakDpi1cMeasuredHeightNumber(LinakDpi1cEntity, NumberEntity):
    """Measured current-height input number."""

    @property
    def native_value(self) -> float | None:
        """Return the stored measured current-height input value."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.measured_height_cm

    async def async_set_native_value(self, value: float) -> None:
        """Store measured height without applying it to the desk."""
        await self.coordinator.client.async_set_measured_height(value)
