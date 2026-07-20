"""Button entities for LINAK DPI1C."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import LinakDpi1cCoordinator
from .entity import LinakDpi1cEntity


@dataclass(frozen=True, kw_only=True)
class LinakButtonEntityDescription(ButtonEntityDescription):
    """Describes a LINAK button."""

    press_fn: Callable[[LinakDpi1cCoordinator], Awaitable[None]]


def _button_descriptions() -> list[LinakButtonEntityDescription]:
    descriptions = [
        LinakButtonEntityDescription(
            key="move_up",
            translation_key="move_up",
            name="Move up",
            icon="mdi:arrow-up-bold",
            press_fn=lambda coordinator: coordinator.client.async_move_up(),
        ),
        LinakButtonEntityDescription(
            key="move_down",
            translation_key="move_down",
            name="Move down",
            icon="mdi:arrow-down-bold",
            press_fn=lambda coordinator: coordinator.client.async_move_down(),
        ),
        LinakButtonEntityDescription(
            key="move_stop",
            translation_key="move_stop",
            name="Move stop",
            icon="mdi:stop",
            press_fn=lambda coordinator: coordinator.client.async_stop(),
        ),
        LinakButtonEntityDescription(
            key="disconnect",
            translation_key="disconnect",
            name="Disconnect",
            icon="mdi:bluetooth-off",
            entity_category=EntityCategory.CONFIG,
            press_fn=lambda coordinator: coordinator.client.async_release_connection(),
        ),
        LinakButtonEntityDescription(
            key="apply_measured_height",
            translation_key="apply_measured_height",
            name="Apply measured height",
            icon="mdi:ruler-square",
            entity_category=EntityCategory.CONFIG,
            press_fn=lambda coordinator: (
                coordinator.client.async_apply_measured_height()
            ),
        ),
    ]
    for slot in range(4):
        human_slot = slot + 1
        descriptions.extend(
            [
                LinakButtonEntityDescription(
                    key=f"preset_{human_slot}",
                    translation_key=f"preset_{human_slot}",
                    name=f"Preset {human_slot}",
                    icon=f"mdi:numeric-{human_slot}-box",
                    press_fn=lambda coordinator, slot=slot: (
                        coordinator.client.async_move_to_preset(slot)
                    ),
                ),
                LinakButtonEntityDescription(
                    key=f"save_preset_{human_slot}",
                    translation_key=f"save_preset_{human_slot}",
                    name=f"Preset save {human_slot}",
                    icon="mdi:content-save",
                    entity_category=EntityCategory.CONFIG,
                    press_fn=lambda coordinator, slot=slot: (
                        coordinator.client.async_save_preset(slot)
                    ),
                ),
                LinakButtonEntityDescription(
                    key=f"delete_preset_{human_slot}",
                    translation_key=f"delete_preset_{human_slot}",
                    name=f"Preset delete {human_slot}",
                    icon="mdi:delete",
                    entity_category=EntityCategory.CONFIG,
                    press_fn=lambda coordinator, slot=slot: (
                        coordinator.client.async_delete_preset(slot)
                    ),
                ),
            ]
        )
    return descriptions


BUTTONS = tuple(_button_descriptions())


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up LINAK DPI1C buttons."""
    coordinator: LinakDpi1cCoordinator = entry.runtime_data
    async_add_entities(
        LinakDpi1cButton(coordinator, description) for description in BUTTONS
    )


class LinakDpi1cButton(LinakDpi1cEntity, ButtonEntity):
    """LINAK DPI1C button."""

    entity_description: LinakButtonEntityDescription

    async def async_press(self) -> None:
        """Press the button."""
        await self.entity_description.press_fn(self.coordinator)
