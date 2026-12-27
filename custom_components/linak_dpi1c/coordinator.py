"""Coordinator for LINAK DPI1C."""

from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .client import LinakDpi1cClient, LinakDpi1cData, LinakDpi1cError

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(minutes=5)
RECONNECT_INTERVAL = timedelta(seconds=10)


class LinakDpi1cCoordinator(DataUpdateCoordinator[LinakDpi1cData]):
    """Coordinate data from a LINAK DPI1C desk."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: LinakDpi1cClient,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=client.device_name,
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client
        self._quick_refresh_used = False
        self.client._connection_lost_callback = self._handle_connection_lost
        self.client._data_callback = self._handle_client_data

    @property
    def address(self) -> str:
        """Return the Bluetooth address."""
        return self.client.address

    @property
    def device_name(self) -> str:
        """Return the configured HA device name."""
        return self.client.device_name

    async def _async_update_data(self) -> LinakDpi1cData:
        quick_refresh = self.update_interval == RECONNECT_INTERVAL
        if quick_refresh:
            self._quick_refresh_used = True
        self.update_interval = UPDATE_INTERVAL
        try:
            data = await self.client.async_refresh()
        except LinakDpi1cError as err:
            raise UpdateFailed(str(err)) from err
        # A quick refresh never allows the next one: a disconnect reported after
        # it ends would otherwise repeat the ten-second retry without end.
        if not quick_refresh:
            self._quick_refresh_used = False
        return data

    async def async_shutdown(self) -> None:
        """Disconnect the BLE client."""
        self.update_interval = UPDATE_INTERVAL
        await super().async_shutdown()
        await self.client.async_disconnect()

    @callback
    def _handle_connection_lost(self) -> None:
        if not self._quick_refresh_used:
            self.update_interval = RECONNECT_INTERVAL

    @callback
    def _handle_client_data(self, data: LinakDpi1cData) -> None:
        if self.client.released:
            self._quick_refresh_used = False
        if data.connected or self.client.released:
            self.update_interval = UPDATE_INTERVAL
        self.async_set_updated_data(data)
