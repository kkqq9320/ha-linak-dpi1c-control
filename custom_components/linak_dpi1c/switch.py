from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .client import LinakDpi1cData
from .coordinator import LinakDpi1cCoordinator
from .entity import LinakDpi1cEntity


@dataclass(frozen=True, kw_only=True)
class LinakSwitchEntityDescription(SwitchEntityDescription):
    value_fn: Callable[[LinakDpi1cData], bool | None]
    set_fn: Callable[[LinakDpi1cCoordinator, bool], Awaitable[None]]


SWITCHES: tuple[LinakSwitchEntityDescription, ...] = (
    LinakSwitchEntityDescription(
        key="key_lock",
        translation_key="key_lock",
        name="Key lock",
        icon="mdi:lock",
        entity_category=EntityCategory.CONFIG,
        value_fn=lambda data: data.keylock_enabled,
        set_fn=lambda coordinator, enabled: coordinator.client.async_set_keylock(
            enabled
        ),
    ),
    LinakSwitchEntityDescription(
        key="one_touch_drive",
        translation_key="one_touch_drive",
        name="One-touch drive",
        icon="mdi:gesture-tap",
        entity_category=EntityCategory.CONFIG,
        value_fn=lambda data: data.one_touch_enabled,
        set_fn=lambda coordinator, enabled: coordinator.client.async_set_one_touch(
            enabled
        ),
    ),
)

CONNECTION_DESCRIPTION = SwitchEntityDescription(
    key="bluetooth_connection",
    translation_key="bluetooth_connection",
    name="Bluetooth connection",
    icon="mdi:bluetooth-connect",
    entity_category=EntityCategory.CONFIG,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator: LinakDpi1cCoordinator = entry.runtime_data
    async_add_entities(
        [
            LinakDpi1cConnectionSwitch(coordinator, CONNECTION_DESCRIPTION),
            *(LinakDpi1cSwitch(coordinator, description) for description in SWITCHES),
        ]
    )


class LinakDpi1cConnectionSwitch(LinakDpi1cEntity, SwitchEntity):
    """Control whether the integration should maintain a BLE connection."""

    @property
    def available(self) -> bool:
        """Keep connection control available while the desk is disconnected."""
        return self.coordinator.data is not None

    @property
    def is_on(self) -> bool:
        """Return whether automatic connection is enabled."""
        return not self.coordinator.client.released

    async def async_turn_on(self, **kwargs: object) -> None:
        """Enable the connection and refresh desk data."""
        data = await self.coordinator.client.async_resume_connection()
        self.coordinator.async_set_updated_data(data)

    async def async_turn_off(self, **kwargs: object) -> None:
        """Release the connection for another Bluetooth client."""
        await self.coordinator.client.async_release_connection()
        self.coordinator.async_set_updated_data(self.coordinator.client.data)


class LinakDpi1cSwitch(LinakDpi1cEntity, SwitchEntity):
    entity_description: LinakSwitchEntityDescription

    @property
    def is_on(self) -> bool | None:
        if self.coordinator.data is None:
            return None
        return self.entity_description.value_fn(self.coordinator.data)

    async def async_turn_on(self, **kwargs: object) -> None:
        await self.entity_description.set_fn(self.coordinator, True)

    async def async_turn_off(self, **kwargs: object) -> None:
        await self.entity_description.set_fn(self.coordinator, False)
