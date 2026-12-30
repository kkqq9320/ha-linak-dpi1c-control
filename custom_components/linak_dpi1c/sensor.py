from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from homeassistant.components.sensor import (
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory, UnitOfLength
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .client import LinakDpi1cData
from .coordinator import LinakDpi1cCoordinator
from .entity import LinakDpi1cEntity
from .observations import Attribute, DeskEvent
from .protocol import error_meaning

BLUETOOTH_RECEIPT = SensorEntityDescription(
    key="bluetooth_receipt",
    translation_key="bluetooth_receipt",
    name="Bluetooth receipt",
    entity_category=EntityCategory.DIAGNOSTIC,
    native_unit_of_measurement="#",
    icon="mdi:bluetooth-transfer",
)

CURRENT_ERROR = SensorEntityDescription(
    key="current_error",
    translation_key="current_error",
    name="Current error",
    entity_category=EntityCategory.DIAGNOSTIC,
    icon="mdi:alert-circle-outline",
)


@dataclass(frozen=True, kw_only=True)
class LinakSensorEntityDescription(SensorEntityDescription):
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
    coordinator: LinakDpi1cCoordinator = entry.runtime_data
    async_add_entities(
        [
            *(LinakDpi1cSensor(coordinator, description) for description in SENSORS),
            LinakCurrentError(coordinator, CURRENT_ERROR),
            LinakBluetoothReceipt(coordinator, BLUETOOTH_RECEIPT),
        ]
    )


class LinakDpi1cSensor(LinakDpi1cEntity, SensorEntity):
    entity_description: LinakSensorEntityDescription

    @property
    def native_value(self) -> float | str | None:
        return self.entity_description.value_fn(self.coordinator.data)


class LinakCurrentError(LinakDpi1cEntity, SensorEntity):
    """Show only errors confirmed on the current connection."""

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.client.observations.subscribe(
                "current_error", lambda _: self.async_write_ha_state()
            )
        )

    @property
    def native_value(self) -> str | None:
        return self.coordinator.client.observations.current_error

    @property
    def extra_state_attributes(self) -> dict[str, str | bool]:
        obs = self.coordinator.client.observations
        attributes = {
            "reception": obs.reception,
            "interpretation": obs.interpretation,
            "dropped_events": obs.dropped_events,
        }
        if obs.current_error and obs.current_error != "no_error":
            attributes["meaning"] = error_meaning(obs.current_error)
        return attributes


class LinakBluetoothReceipt(LinakDpi1cEntity, SensorEntity):
    """Publish one numbered snapshot per receipt, including during setup."""

    _receipt: DeskEvent | None = None

    @property
    def available(self) -> bool:
        return True

    @callback
    def _handle_coordinator_update(self) -> None:
        """Only a receipt changes this sensor."""

    async def async_added_to_hass(self) -> None:
        self._receipt = None
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.client.observations.subscribe(
                self.entity_description.key, self._publish
            )
        )

    @callback
    def _publish(self, event: DeskEvent) -> None:
        self._receipt = event
        self.async_write_ha_state()

    @property
    def native_value(self) -> int | None:
        if self._receipt is None:
            return None
        return cast(int, self._receipt.attributes["sequence"])

    @property
    def extra_state_attributes(self) -> dict[str, Attribute] | None:
        event = self._receipt
        if event is None:
            return None
        fields = dict(event.attributes)
        del fields["sequence"]
        fields.update(
            observed_at=event.observed_at.isoformat(timespec="microseconds"),
            source=event.event_type,
        )
        return fields
