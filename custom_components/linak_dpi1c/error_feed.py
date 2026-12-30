"""Optional error notifications and one initial read per BLE connection."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from bleak import BleakClient

from .observations import DeskObservations
from .protocol import ERROR_CHAR_UUID

ERROR_IO_TIMEOUT = 2.0


class ErrorFeed:
    """Run only the remaining setup steps when the desk is idle."""

    def __init__(
        self,
        client: BleakClient,
        observations: DeskObservations,
        idle: Callable[[], bool],
    ) -> None:
        self._client = client
        self._observations = observations
        self._idle = idle
        self._closed = False
        self._accept_notifications = False
        self._notification_count = 0
        self._subscribe_pending = True
        self._read_pending = True
        self._task: asyncio.Task[None] | None = None

    def close(self) -> None:
        """Invalidate callbacks immediately, even if BLE cancellation takes time."""
        self._closed = True
        if self._task is not None:
            self._task.cancel()

    def resume(self) -> None:
        """Never wait for control locks or keep a task alive while moving."""
        if (
            (self._subscribe_pending or self._read_pending)
            and (self._task is None or self._task.done())
            and self._idle()
            and not self._closed
        ):
            self._task = asyncio.create_task(self._run())

    def _connected(self) -> bool:
        return not self._closed and self._client.is_connected

    async def _run(self) -> None:
        if not self._connected() or not self._idle():
            return
        if self._subscribe_pending:
            self._subscribe_pending = False
            await self._subscribe()
        if self._read_pending and self._connected() and self._idle():
            self._read_pending = False
            try:
                async with asyncio.timeout(ERROR_IO_TIMEOUT):
                    notifications_at_start = self._notification_count
                    data = await self._client.read_gatt_char(ERROR_CHAR_UUID)
            except Exception:  # A failed snapshot does not invalidate notifications.
                return
            if self._connected() and self._notification_count == notifications_at_start:
                self._observations.error(bytes(data), "read")

    async def _subscribe(self) -> None:
        try:
            characteristic = self._client.services.get_characteristic(ERROR_CHAR_UUID)
            if characteristic is None:
                self._read_pending = False
                self._observations.set_reception("unsupported")
                return
            properties = characteristic.properties
            self._read_pending = "read" in properties
            if "notify" not in properties and "indicate" not in properties:
                self._observations.set_reception("unsupported")
                return

            # The backend can deliver the first notification before returning.
            self._accept_notifications = True
            async with asyncio.timeout(ERROR_IO_TIMEOUT):
                await self._client.start_notify(ERROR_CHAR_UUID, self._notify)
        except Exception:  # Backend errors can contain device identifiers.
            self._accept_notifications = False
            if self._connected():
                self._observations.set_reception("failed")
        else:
            if self._connected():
                self._observations.set_reception("receiving")

    def _notify(self, _sender: Any, data: bytearray) -> None:
        if self._accept_notifications and self._connected():
            self._notification_count += 1
            self._observations.set_reception("receiving")
            self._observations.error(bytes(data), "notification")
