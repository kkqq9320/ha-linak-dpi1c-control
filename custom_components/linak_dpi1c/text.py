"""Text entities for LINAK DPI1C."""

from __future__ import annotations

from homeassistant.components.text import TextEntity, TextEntityDescription, TextMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LinakDpi1cCoordinator
from .entity import LinakDpi1cEntity

NAME_DESCRIPTION = TextEntityDescription(
    key="desk_name",
    translation_key="desk_name",
    name="Name",
    native_min=1,
    native_max=12,
    pattern=r"^[\x20-\x7E]{1,12}$",
    mode=TextMode.TEXT,
    icon="mdi:tag-text",
    entity_category=EntityCategory.CONFIG,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up LINAK DPI1C text entities."""
    coordinator: LinakDpi1cCoordinator = entry.runtime_data
    async_add_entities([LinakDpi1cNameText(coordinator, NAME_DESCRIPTION)])


class LinakDpi1cNameText(LinakDpi1cEntity, TextEntity):
    """Desk name text entity."""

    @property
    def native_value(self) -> str | None:
        """Return the desk name stored in the controller."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.name

    async def async_set_value(self, value: str) -> None:
        """Set desk name."""
        await self.coordinator.client.async_set_name(value)
