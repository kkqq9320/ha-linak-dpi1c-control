"""Select entities for LINAK DPI1C."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.select import SelectEntity, SelectEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LinakDpi1cCoordinator
from .entity import LinakDpi1cEntity
from .protocol import (
    KEYLOCK_MODE_CONNECT_DOUBLE_TAP_TILT,
    KEYLOCK_MODE_DOUBLE_TAP,
    KEYLOCK_MODE_DOUBLE_TAP_SECOND_PRESS,
)

MODE_OPTIONS = {
    "Double tap, second press to drive": KEYLOCK_MODE_DOUBLE_TAP_SECOND_PRESS,
    "Double tap": KEYLOCK_MODE_DOUBLE_TAP,
    "Press connect button, double-tap the DPI, then tilt": KEYLOCK_MODE_CONNECT_DOUBLE_TAP_TILT,
}
TIMEOUT_OPTIONS = {"3s": 3, "6s": 6, "10s": 10}


@dataclass(frozen=True, kw_only=True)
class LinakSelectEntityDescription(SelectEntityDescription):
    """Describes a LINAK select."""

    kind: str


SELECTS: tuple[LinakSelectEntityDescription, ...] = (
    LinakSelectEntityDescription(
        key="keylock_mode",
        translation_key="keylock_mode",
        name="Keylock mode",
        icon="mdi:gesture-double-tap",
        entity_category=EntityCategory.CONFIG,
        kind="mode",
    ),
    LinakSelectEntityDescription(
        key="keylock_timeout",
        translation_key="keylock_timeout",
        name="Keylock timeout",
        icon="mdi:timer-outline",
        entity_category=EntityCategory.CONFIG,
        kind="timeout",
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up LINAK DPI1C selects."""
    coordinator: LinakDpi1cCoordinator = entry.runtime_data
    async_add_entities(
        LinakDpi1cSelect(coordinator, description) for description in SELECTS
    )


class LinakDpi1cSelect(LinakDpi1cEntity, SelectEntity):
    """LINAK DPI1C select."""

    entity_description: LinakSelectEntityDescription

    @property
    def options(self) -> list[str]:
        """Return options."""
        if self.entity_description.kind == "mode":
            return list(MODE_OPTIONS)
        return list(TIMEOUT_OPTIONS)

    @property
    def current_option(self) -> str | None:
        """Return current option."""
        if self.coordinator.data is None:
            return None
        if self.entity_description.kind == "mode":
            for option, mode in MODE_OPTIONS.items():
                if mode == self.coordinator.data.keylock_mode:
                    return option
            return None
        for option, timeout in TIMEOUT_OPTIONS.items():
            if timeout == self.coordinator.data.keylock_timeout:
                return option
        return None

    async def async_select_option(self, option: str) -> None:
        """Select an option."""
        if self.entity_description.kind == "mode":
            await self.coordinator.client.async_set_keylock_mode(MODE_OPTIONS[option])
        else:
            await self.coordinator.client.async_set_keylock_timeout(
                TIMEOUT_OPTIONS[option]
            )
