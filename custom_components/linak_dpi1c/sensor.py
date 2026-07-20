"""Sensor entities for LINAK DPI1C."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import (
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfLength
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .client import LinakDpi1cData
from .coordinator import LinakDpi1cCoordinator
from .entity import LinakDpi1cEntity


@dataclass(frozen=True, kw_only=True)
class LinakSensorEntityDescription(SensorEntityDescription):
    """Describes a LINAK sensor."""

    value_fn: Callable[[LinakDpi1cData], float | str | None]


SENSORS: tuple[LinakSensorEntityDescription, ...] = (
    LinakSensorEntityDescription(
        key="height",
        translation_key="height",
        name="Height",
        native_unit_of_measurement=UnitOfLength.CENTIMETERS,
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:human-male-height",
        value_fn=lambda data: data.height_cm,
    ),
    LinakSensorEntityDescription(
        key="speed",
        translation_key="speed",
        name="Speed",
        native_unit_of_measurement="mm/s",
        suggested_display_precision=1,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:speedometer",
        value_fn=lambda data: data.speed,
    ),
    LinakSensorEntityDescription(
        key="motor_direction",
        translation_key="motor_direction",
        name="Motor direction",
        icon="mdi:arrow-up-down",
        value_fn=lambda data: data.direction,
    ),
    *(
        LinakSensorEntityDescription(
            key=f"preset_{slot + 1}_height",
            translation_key=f"preset_{slot + 1}_height",
            name=f"Preset {slot + 1} height",
            native_unit_of_measurement=UnitOfLength.CENTIMETERS,
            suggested_display_precision=1,
            icon=f"mdi:numeric-{slot + 1}-box",
            value_fn=lambda data, slot=slot: data.preset_heights[slot],
        )
        for slot in range(4)
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up LINAK DPI1C sensors."""
    coordinator: LinakDpi1cCoordinator = entry.runtime_data
    async_add_entities(
        LinakDpi1cSensor(coordinator, description) for description in SENSORS
    )


class LinakDpi1cSensor(LinakDpi1cEntity, SensorEntity):
    """LINAK DPI1C sensor."""

    entity_description: LinakSensorEntityDescription

    @property
    def native_value(self) -> float | str | None:
        """Return the sensor value."""
        if self.coordinator.data is None:
            return None
        return self.entity_description.value_fn(self.coordinator.data)
