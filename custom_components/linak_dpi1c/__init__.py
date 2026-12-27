"""LINAK DPI1C Home Assistant integration."""

from __future__ import annotations

import asyncio

# Allow time for Bluetooth discovery, connection setup, and the first reads.
FIRST_REFRESH_TIMEOUT = 60.0


async def async_setup_entry(hass, entry) -> bool:
    """Set up a LINAK DPI1C desk from a config entry."""
    from homeassistant.exceptions import ConfigEntryNotReady

    from .client import LinakDpi1cClient
    from .const import CONF_ADDRESS, CONF_DEVICE_NAME, PLATFORMS
    from .coordinator import LinakDpi1cCoordinator

    client = LinakDpi1cClient(
        hass,
        entry.data[CONF_ADDRESS],
        entry.data[CONF_DEVICE_NAME],
    )
    coordinator = LinakDpi1cCoordinator(hass, entry, client)
    entry.runtime_data = coordinator
    try:
        async with asyncio.timeout(FIRST_REFRESH_TIMEOUT):
            await coordinator.async_config_entry_first_refresh()
    except TimeoutError as err:
        raise ConfigEntryNotReady("Timed out connecting to LINAK DPI1C desk") from err

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass, entry) -> bool:
    """Unload a LINAK DPI1C config entry."""
    from .const import PLATFORMS

    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
