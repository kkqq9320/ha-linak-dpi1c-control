from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime
from time import monotonic, monotonic_ns
from typing import Any, Literal

from bleak import BleakClient
from bleak.exc import BleakError
from bleak_retry_connector import establish_connection
from homeassistant.components import bluetooth

try:
    from homeassistant.components.bluetooth import BluetoothScanningMode
except ImportError:
    BluetoothScanningMode = None  # type: ignore[assignment]

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError

from .bluetooth_helpers import (
    bluetooth_address_for_matcher,
    bluetooth_address_matches,
    linak_connection_options,
)
from .commands import CommandTracker
from .const import MODEL
from .error_feed import ErrorFeed
from .observations import DeskObservations, StatusResult, StatusSource
from .protocol import (
    BASE_HEIGHT_CM,
    CONFIG_CHAR_UUID,
    CTRL_CHAR_UUID,
    CURRENT_HEIGHT_MAX_CM,
    CURRENT_HEIGHT_MIN_CM,
    HEIGHT_SCALE,
    KEYLOCK_MODES,
    MOVE_CHAR_UUID,
    STATUS_CHAR_UUID,
    DeskStatus,
    cm_to_raw,
    command_current_height_read,
    command_delete_preset,
    command_heartbeat,
    command_keylock_read,
    command_name_read,
    command_name_write,
    command_one_touch_read,
    command_preset_read,
    command_save_preset,
    command_set_current_height,
    command_set_keylock,
    command_set_one_touch,
    command_stop,
    command_target_height,
    decode_config_notification,
    decode_status_notification,
    has_arrived_at_target,
    is_opposing_physical_motion,
    normalize_desk_name,
    physical_stop_target_height,
    raw_to_cm,
    target_max_height_cm,
    target_min_height_cm,
)

_LOGGER = logging.getLogger(__name__)

ADDITIONAL_DISCOVERY_TIMEOUT = 15.0
# Desk Connect repeats target writes about every 50 ms; longer gaps can make motion stutter.
MOVE_COMMAND_INTERVAL = 0.05
MOVE_TARGET_GAP_NS = 200_000_000
MOVE_MAX_DURATION = 45.0
STOP_TO_HEARTBEAT_DELAY = 0.1
# After a stop command the desk coasts for about 0.5 s before it stands still.
MOVE_RESTART_DELAY = 2.0
# The desk ignores a new target for about 0.4 s after it reports standing still.
MOVE_SETTLE_DELAY = 0.7
# A Bluetooth proxy can hold queued writes for several seconds before the desk starts.
MOVE_START_TIMEOUT = 10.0
MOVE_STALL_TIMEOUT = 3.0
MOVE_PROGRESS_THRESHOLD_CM = 0.1
MALFORMED_NOTIFICATION_LOG_INTERVAL = 60.0
# Status notifications arrive about every 0.1 s while the desk moves.
MOVING_STATUS_RESYNC_DELAY = 2.0
# The resync read holds the operation lock, so a stalled link must not block commands for long.
STATUS_RESYNC_READ_TIMEOUT = 3.0
# A refresh read normally answers well within this time. A stop waits no longer for it.
STOP_READ_GRACE = 0.5


class LinakDpi1cError(HomeAssistantError):
    """Base exception for LINAK DPI1C errors."""


@dataclass
class LinakDpi1cData:
    height_cm: float | None = None
    raw_height: int | None = None
    height_base_cm: float = BASE_HEIGHT_CM
    speed: float | None = None
    moving: bool = False
    direction: str = "stopped"
    target_height_cm: float | None = None
    measured_height_cm: float | None = None
    measured_raw_height: int | None = None
    name: str | None = None
    preset_heights: list[float | None] = field(default_factory=lambda: [None] * 4)
    preset_raw_heights: list[int | None] = field(default_factory=lambda: [None] * 4)
    keylock_enabled: bool | None = None
    keylock_mode: int = 0x01
    keylock_timeout: int = 0x0A
    one_touch_enabled: bool | None = None
    settings: int = 0
    connected: bool = False


@dataclass
class _Move:
    """Keep repeated targets on the session that accepted the first write."""

    client: BleakClient
    connection_generation: object | None
    request_generation: int
    last_target_ns: int | None = None
    gap_detected: bool = False

    def expired(self, now_ns: int) -> bool:
        return (
            self.last_target_ns is not None
            and now_ns - self.last_target_ns >= MOVE_TARGET_GAP_NS
        )


@dataclass
class _PendingTarget:
    """Keep a completion seen after the restart delay, through the first write."""

    target_cm: float
    request_generation: int
    move: _Move | None = None
    reason: str | None = None
    status: DeskStatus | None = None

    def bind(self, client: BleakClient, generation: object | None) -> _Move:
        if self.move is None:
            self.move = _Move(client, generation, self.request_generation)
        return self.move

    def observe(self, status: DeskStatus, reason: str | None) -> None:
        if reason is None or self.reason == "physical_override":
            return
        self.status = status
        self.reason = reason

    def recalibrate(self, base_cm: float) -> None:
        """A status during connection setup may have used a provisional base."""
        if (
            self.status is None
            or self.move is None
            or self.move.last_target_ns is not None
        ):
            return
        height = raw_to_cm(self.status.raw_height, base_cm)
        if not (
            has_arrived_at_target(height, self.target_cm, self.status.speed)
            or is_opposing_physical_motion(height, self.target_cm, self.status.speed)
        ):
            self.status = None
            self.reason = None


class LinakDpi1cClient:
    def __init__(
        self,
        hass: HomeAssistant,
        address: str,
        device_name: str,
    ) -> None:
        self.hass = hass
        self.address = address
        self.device_name = device_name
        self.data = LinakDpi1cData(name=device_name, target_height_cm=None)
        self._data_callback: Callable[[LinakDpi1cData], None] | None = None
        self._connection_lost_callback: Callable[[], None] | None = None
        self._client: BleakClient | None = None
        self.observations = DeskObservations()
        self._commands = CommandTracker(self.observations)
        self.observations.overlap = self._commands.overlap
        self._error_feed: ErrorFeed | None = None
        self._connection_generation: object | None = None
        self._controls_in_progress = 0
        self._connection_lock = asyncio.Lock()
        self._operation_lock = asyncio.Lock()
        self._movement_lock = asyncio.Lock()
        self._move_task: asyncio.Task[None] | None = None
        self._active_move: _Move | None = None
        self._pending_target: _PendingTarget | None = None
        self._move_request_generation = 0
        self._queued_requests: dict[int, asyncio.Event] = {}
        self._move_setup_interrupt: asyncio.Event | None = None
        self._move_restart_required = False
        self._move_restart_handshake_required = False
        self._next_move_at = 0.0
        self._released = False
        self._last_malformed_notification_log: float | None = None
        self._stops_in_progress = 0
        self._status_resync_handle: asyncio.TimerHandle | None = None
        self._status_resync_task: asyncio.Task[None] | None = None
        self._status_notification_count = 0
        self._status_predates_stop = False
        self._refresh_read_limit: asyncio.Timeout | None = None

    @property
    def connected(self) -> bool:
        return bool(self._client and self._client.is_connected)

    @property
    def released(self) -> bool:
        """Return whether automatic reconnection is disabled."""
        return self._released

    @asynccontextmanager
    async def _control(self, lock: asyncio.Lock) -> AsyncIterator[None]:
        """Count queued and nested operations without giving diagnostics a lock."""
        self._controls_in_progress += 1
        try:
            async with lock:
                yield
        finally:
            self._controls_in_progress -= 1
            self._resume_error_feed()

    def _idle_for_diagnostics(self) -> bool:
        return not (
            self._released
            or self._controls_in_progress
            or self._stops_in_progress
            or self._is_move_task_active()
            or self.data.moving
        )

    def _resume_error_feed(self) -> None:
        if self._error_feed is not None:
            self._error_feed.resume()

    def _enable_error_feed(self, client: BleakClient) -> None:
        if self._client is client and self._error_feed is None:
            self._error_feed = ErrorFeed(
                client, self.observations, self._idle_for_diagnostics
            )
            self._resume_error_feed()

    def _reset_observations(self) -> None:
        self._connection_generation = None
        if self._error_feed is not None:
            self._error_feed.close()
            self._error_feed = None
        self._commands.disconnected()
        self.observations.reset_connection()

    async def async_disconnect(self) -> None:
        async with self._movement_request():
            self._move_restart_required = False
            self._move_restart_handshake_required = False
            await self._async_cancel_move_task("disconnected")
            async with self._control(self._operation_lock):
                async with self._connection_lock:
                    await self._async_disconnect_client()

    async def async_release_connection(self) -> None:
        """Disconnect and keep automatic refreshes from reconnecting."""
        self._released = True
        async with self._movement_request():
            self._move_restart_required = False
            self._move_restart_handshake_required = False
            await self._async_cancel_move_task("disconnected")
            async with self._control(self._operation_lock):
                self._released = True
                async with self._connection_lock:
                    await self._async_disconnect_client()

    async def async_resume_connection(self) -> LinakDpi1cData:
        """Enable automatic reconnection and refresh the desk."""
        async with self._control(self._movement_lock):
            self._released = False
            return await self.async_refresh()

    async def async_refresh(self) -> LinakDpi1cData:
        async with self._control(self._operation_lock):
            if self._released:
                raise LinakDpi1cError("Bluetooth connection is disabled")
            client = await self._async_client(refreshing=True)
            try:
                notifications_before_read = self._status_notification_count
                generation = self._connection_generation
                status = await self._async_read_status_for_refresh(client)
                self._handle_status_read(
                    status, notifications_before_read, "refresh", client, generation
                )
                await self._write_with_client(
                    client, CONFIG_CHAR_UUID, command_name_read()
                )
                await self._write_with_client(
                    client, CONFIG_CHAR_UUID, command_current_height_read()
                )
                await self._write_with_client(
                    client, CONFIG_CHAR_UUID, command_keylock_read()
                )
                await self._write_with_client(
                    client, CONFIG_CHAR_UUID, command_one_touch_read()
                )
                for slot in range(4):
                    await self._write_with_client(
                        client, CONFIG_CHAR_UUID, command_preset_read(slot)
                    )
            except ValueError:
                raise LinakDpi1cError(
                    "Desk returned an invalid status payload"
                ) from None
            except (BleakError, TimeoutError):
                raise LinakDpi1cError(
                    "Failed to read desk status over Bluetooth"
                ) from None
            self._enable_error_feed(client)
        return self.data

    async def _async_read_status_for_refresh(self, client: BleakClient) -> bytearray:
        """Read the status, but only briefly while a stop waits for the lock."""
        grace = STOP_READ_GRACE if self._stops_in_progress else None
        try:
            async with asyncio.timeout(grace) as self._refresh_read_limit:
                return await client.read_gatt_char(STATUS_CHAR_UUID)
        finally:
            self._refresh_read_limit = None

    async def async_move_to_height(self, height_cm: float) -> None:
        with self._commands.request("height", requested_height_cm=height_cm):
            await self._async_move_to_resolved_height(lambda: height_cm)

    async def _async_move_to_resolved_height(
        self,
        target_height_fn: Callable[[], float],
    ) -> None:
        """Move using a target resolved after movement-state serialization."""
        command = self._commands.current()
        command.reason = "replaced"
        async with self._movement_request() as request_generation:
            if request_generation != self._move_request_generation:
                return

            setup_interrupt = asyncio.Event()
            self._move_setup_interrupt = setup_interrupt
            try:
                target = self._clamp_target_height(target_height_fn())
                command.target_height_cm = target
                if self._is_move_task_active() and self.connected:
                    self._move_restart_handshake_required = True
                    # The task can outlast the move by one command interval.
                    if not self._has_arrived():
                        self._move_restart_required = True
                await self._async_cancel_move_task("replaced")
                if self._move_setup_is_stale(request_generation, setup_interrupt):
                    return

                if self._move_restart_handshake_required:
                    command.stop("restart")
                    await self._write_ctrl(command_stop())
                    await asyncio.sleep(STOP_TO_HEARTBEAT_DELAY)
                    await self._write_move(command_heartbeat())
                    self._move_restart_handshake_required = False
                    self._set_stopped()
                    if self._move_setup_is_stale(request_generation, setup_interrupt):
                        return

                if restart_delay := self._remaining_move_restart_delay():
                    if await self._async_wait_for_move_restart(
                        setup_interrupt, restart_delay
                    ):
                        return
                    if self._move_setup_is_stale(request_generation, setup_interrupt):
                        return

                move = await self._async_write_setup_target(
                    target, request_generation, setup_interrupt
                )
                if move is None:
                    return

                self._move_restart_required = False
                self.data.target_height_cm = round(target, 1)
                self._publish()
                self._active_move = move
                self._move_task = self.hass.async_create_task(
                    self._async_move_loop(target, move)
                )
                self._commands.follow(self._move_task, command)
            finally:
                if self._move_setup_interrupt is setup_interrupt:
                    self._move_setup_interrupt = None

    async def async_move_up(self) -> None:
        with self._commands.request("up"):
            await self._async_move_to_resolved_height(
                lambda: target_max_height_cm(self.data.height_base_cm)
            )

    async def async_move_down(self) -> None:
        with self._commands.request("down"):
            await self._async_move_to_resolved_height(
                lambda: target_min_height_cm(self.data.height_base_cm)
            )

    async def async_stop(self) -> None:
        with self._commands.request("stop") as command:
            command.stop("manual")
            await self._async_stop()
            command.reason = "stopped"

    async def _async_stop(self) -> None:
        self._stops_in_progress += 1
        try:
            self._cancel_status_resync(cancel_read=True)
            self._limit_refresh_read()
            async with self._movement_request():
                self._move_restart_required = False
                self._move_restart_handshake_required = False
                was_ble_move = self._is_move_task_active()
                await self._async_cancel_move_task()
                await self._write_ctrl(command_stop())
                if not was_ble_move:
                    await self._write_physical_stop_target()
                await asyncio.sleep(STOP_TO_HEARTBEAT_DELAY)
                await self._write_move(command_heartbeat())
                if self.data.moving:
                    # The desk still coasts and reports when it stands still.
                    self._next_move_at = self.hass.loop.time() + MOVE_RESTART_DELAY
                    self._status_predates_stop = True
        finally:
            self._stops_in_progress -= 1
            self._resume_error_feed()
            self._reschedule_status_resync()

    async def async_save_preset(self, slot: int) -> None:
        async with self._control(self._movement_lock):
            height = self.data.height_cm
            if height is None:
                raise LinakDpi1cError("Current height is unknown")
            base_height_cm = self.data.height_base_cm
            preset_raw = cm_to_raw(height, base_height_cm)
            await self._write_config(command_save_preset(slot, height, base_height_cm))
            self._set_preset(slot, preset_raw)
            self._publish()

    async def async_delete_preset(self, slot: int) -> None:
        async with self._control(self._movement_lock):
            await self._write_config(command_delete_preset(slot))
            self._set_preset(slot, None)
            self._publish()

    async def async_move_to_preset(self, slot: int) -> None:
        with self._commands.request("preset", preset=slot + 1):
            if self.data.preset_raw_heights[slot] is None:
                raise LinakDpi1cError(f"Preset {slot + 1} is not loaded")

            def resolve_target() -> float:
                raw_height = self.data.preset_raw_heights[slot]
                if raw_height is None:
                    raise LinakDpi1cError(f"Preset {slot + 1} is not loaded")
                return raw_to_cm(raw_height, self.data.height_base_cm)

            await self._async_move_to_resolved_height(resolve_target)

    async def async_set_measured_height(self, height_cm: float) -> None:
        """Store the measured current desk height without applying it."""
        async with self._control(self._movement_lock):
            raw_height = self.data.raw_height
            if raw_height is None:
                raise LinakDpi1cError("Current raw height is unknown")
            self.data.measured_height_cm = round(height_cm, 1)
            self.data.measured_raw_height = raw_height
            self._publish()

    async def async_apply_measured_height(self) -> None:
        """Apply the stored measured height to the desk's calibration."""
        async with self._control(self._movement_lock):
            if self._is_move_task_active() or self.data.moving:
                raise LinakDpi1cError(
                    "Cannot apply measured height while the desk is moving"
                )
            measured_height_cm = self.data.measured_height_cm
            if measured_height_cm is None:
                raise LinakDpi1cError("Measured height is not set")
            raw_height = self.data.measured_raw_height
            if raw_height is None:
                raise LinakDpi1cError("Measured raw height is unknown")
            base_height_cm = measured_height_cm - raw_height / HEIGHT_SCALE
            if not CURRENT_HEIGHT_MIN_CM <= base_height_cm <= CURRENT_HEIGHT_MAX_CM:
                raise LinakDpi1cError(
                    "Measured height would produce a calibration outside the supported 0-250 cm range"
                )
            if round(base_height_cm, 2) == 0.01:
                # The desk would report 0.01 cm with the bytes of a cleared preset 2.
                base_height_cm = 0.02
            await self._write_config(command_set_current_height(base_height_cm))
            self._set_height_base(base_height_cm)
            self.data.height_cm = raw_to_cm(
                self.data.raw_height, self.data.height_base_cm
            )
            self.data.target_height_cm = round(self.data.height_cm, 1)
            self._publish()
            await self._write_config_if_connected(command_current_height_read())

    async def async_set_keylock(
        self, enabled: bool, mode: int | None = None, timeout: int | None = None
    ) -> None:
        mode = self.data.keylock_mode if mode is None else mode
        timeout = self.data.keylock_timeout if timeout is None else timeout
        await self._write_config(
            command_set_keylock(mode if enabled else 0, timeout if enabled else 0)
        )
        self.data.keylock_enabled = enabled
        if enabled:
            self.data.keylock_mode = mode
            self.data.keylock_timeout = timeout
        self._publish()
        await self._write_config_if_connected(command_keylock_read())

    async def async_set_one_touch(self, enabled: bool) -> None:
        await self._write_config(command_set_one_touch(enabled, self.data.settings))
        self.data.one_touch_enabled = enabled
        self._publish()
        await self._write_config_if_connected(command_one_touch_read())

    async def async_set_name(self, name: str) -> None:
        """Set the desk name stored on the controller."""
        normalized_name = normalize_desk_name(name)
        await self._write_config(command_name_write(normalized_name))
        self.data.name = normalized_name
        self._publish()
        await self._write_config_if_connected(command_name_read())

    async def _async_client(self, *, refreshing: bool = False) -> BleakClient:
        async with self._connection_lock:
            if self._client and self._client.is_connected:
                return self._client

            self._released = False
            ble_device = await self._async_ble_device()
            if ble_device is None:
                _LOGGER.debug(
                    "LINAK DPI1C desk is not available via a connectable Bluetooth adapter"
                )
                raise LinakDpi1cError(
                    "LINAK DPI1C desk is not available via a connectable Bluetooth adapter"
                )

            generation = object()

            def disconnected(dropped: BleakClient) -> None:
                if generation is self._connection_generation:
                    self._disconnected_callback(dropped)

            def current_session(
                handler: Callable[[Any, bytearray], None],
            ) -> Callable[[Any, bytearray], None]:
                def notify(sender: Any, data: bytearray) -> None:
                    if (
                        generation is self._connection_generation
                        and self._client is client
                        and client.is_connected
                    ):
                        handler(sender, data)

                return notify

            try:
                client = await establish_connection(
                    BleakClient,
                    ble_device,
                    MODEL,
                    disconnected_callback=disconnected,
                    **linak_connection_options(),
                )
                self.data.connected = False
                if self._client is not None:
                    # A replacement can arrive before the old disconnect callback.
                    self._reset_observations()
                self._connection_generation = generation
                self.observations.start_connection()
                self._client = client
                if self._pending_target is not None:
                    self._pending_target.bind(client, generation)
                await client.start_notify(
                    STATUS_CHAR_UUID, current_session(self._status_callback)
                )
                await client.start_notify(
                    CONFIG_CHAR_UUID, current_session(self._config_callback)
                )
                await client.write_gatt_char(
                    CONFIG_CHAR_UUID, command_name_read(), response=False
                )
                await client.write_gatt_char(
                    CONFIG_CHAR_UUID, command_current_height_read(), response=False
                )
                await client.write_gatt_char(
                    CONFIG_CHAR_UUID, command_keylock_read(), response=False
                )
                await client.write_gatt_char(
                    CONFIG_CHAR_UUID, command_one_touch_read(), response=False
                )
                if self._client is not client or not client.is_connected:
                    raise BleakError("Bluetooth connection closed during setup")
            except (BleakError, TimeoutError):
                await self._async_disconnect_client()
                raise LinakDpi1cError(
                    "Failed to initialize authenticated LINAK DPI1C Bluetooth session"
                ) from None
            except asyncio.CancelledError:
                await self._async_disconnect_client()
                raise
            self._commands.connected()
            self.data.connected = True
            if not refreshing:
                # Command reconnects have no separate mandatory status read.
                self._enable_error_feed(client)
            self._publish()
            return client

    async def _async_ble_device(self) -> Any:
        """Return a connectable BLEDevice for the desk, requesting an active scan if needed."""
        ble_device = bluetooth.async_ble_device_from_address(
            self.hass,
            self.address,
            connectable=True,
        )
        if ble_device is not None:
            return ble_device

        process_advertisements = getattr(
            bluetooth, "async_process_advertisements", None
        )
        if process_advertisements is None or BluetoothScanningMode is None:
            return None

        try:
            service_info = await process_advertisements(
                self.hass,
                lambda service_info: bluetooth_address_matches(
                    service_info, self.address
                ),
                {
                    "address": bluetooth_address_for_matcher(self.address),
                    "connectable": True,
                },
                BluetoothScanningMode.ACTIVE,
                ADDITIONAL_DISCOVERY_TIMEOUT,
            )
        except TimeoutError:
            return None

        return service_info.device

    def _same_move_connection(self, move: _Move) -> bool:
        return (
            self._client is move.client
            and self._connection_generation is move.connection_generation
            and move.client.is_connected
        )

    def _owns_move(self, move: _Move) -> bool:
        return (
            self._move_request_generation == move.request_generation
            and self._same_move_connection(move)
        )

    async def _async_move_loop(self, target_cm: float, move: _Move) -> None:
        with self._commands.request("internal") as command:
            command.target_height_cm = target_cm
            try:
                await self._async_run_move(target_cm, move)
                # Keep the BLE move available for takeover without holding the
                # operation lock. A rejected or withdrawn request also wakes us.
                while self._queued_requests and self._same_move_connection(move):
                    await next(iter(self._queued_requests.values())).wait()
            finally:
                if self._move_task is asyncio.current_task():
                    self._move_task = None
                    self._active_move = None
                    self._resume_error_feed()
                    self._reschedule_status_resync()
                # A stop can clear the task before cancellation, or a queued
                # request can fail after the last stationary status arrived.
                if (
                    move.gap_detected
                    and self._move_task is None
                    and self._same_move_connection(move)
                    and not self.data.moving
                    and self.data.height_cm is not None
                    and self.data.target_height_cm == round(target_cm, 1)
                ):
                    self.data.target_height_cm = round(self.data.height_cm, 1)
                    self._publish()

    async def _async_run_move(self, target_cm: float, move: _Move) -> None:
        command = self._commands.current()
        try:
            await asyncio.sleep(MOVE_COMMAND_INTERVAL)
            started_at = monotonic()
            last_progress_at = started_at
            last_height = self.data.height_cm
            has_started = False
            while True:
                async with self._control(self._operation_lock):
                    if not self._same_move_connection(move):
                        command.reason = "disconnected"
                        return
                    if self._move_request_generation != move.request_generation:
                        return

                    if await self._async_finish_if_complete(move, target_cm):
                        return

                    now = monotonic()
                    current_height = self.data.height_cm
                    if current_height is not None and (
                        last_height is None
                        or abs(current_height - last_height) >= MOVE_PROGRESS_THRESHOLD_CM
                    ):
                        if last_height is not None:
                            has_started = True
                        last_height = current_height
                        last_progress_at = now

                    timeout = None
                    if now - started_at >= MOVE_MAX_DURATION:
                        timeout = "Timed out while moving to %.1f cm"
                    elif not has_started and now - started_at >= MOVE_START_TIMEOUT:
                        timeout = "Desk did not start moving toward %.1f cm"
                    elif has_started and now - last_progress_at >= MOVE_STALL_TIMEOUT:
                        timeout = "Desk made no height progress while moving to %.1f cm"

                    if move.expired(monotonic_ns()):
                        await self._async_expire_target(move)
                        return
                    if timeout:
                        await self._async_abort_move(move, timeout, target_cm)
                        return

                    payload = command_target_height(target_cm, self.data.height_base_cm)
                    if not await self._async_write_target(move, payload):
                        await self._async_expire_target(move)
                        return
                await asyncio.sleep(MOVE_COMMAND_INTERVAL)
        except LinakDpi1cError as err:
            command.reason = "communication_failure"
            _LOGGER.error("LINAK DPI1C movement failed: %s", err)
            self._set_stopped()
            if self.data.height_cm is not None:
                self.data.target_height_cm = round(self.data.height_cm, 1)
            self._publish()

    def _move_completion_reason(self, target_cm: float) -> str | None:
        current_height = self.data.height_cm
        # A status from before a stop shows neither an arrival nor panel motion.
        if current_height is None or self._status_predates_stop:
            return None

        speed = self.data.speed
        if has_arrived_at_target(current_height, target_cm, speed):
            return "arrived"

        if is_opposing_physical_motion(current_height, target_cm, speed):
            return "physical_override"

        return None

    async def _async_finish_if_complete(
        self, move: _Move | None, target_cm: float, observed: str | None = None
    ) -> bool:
        """A past arrival retires the target, but only a current one needs a stop."""
        current = self._move_completion_reason(target_cm)
        reason = observed or current
        if reason is None:
            return False
        command = self._commands.current()
        command.reason = reason
        if reason == "physical_override":
            _LOGGER.warning(
                "Physical desk control interrupted HA movement to %.1f cm",
                target_cm,
            )
        elif current == "arrived":
            self._set_stopped()
        if self.data.height_cm is not None:
            self.data.target_height_cm = round(self.data.height_cm, 1)
            self._publish()
        if reason == current == "arrived" and move is not None:
            command.stop("arrival")
            await self._async_stop_on_connection(move, delay=0)
        return True

    async def _async_write_target(self, move: _Move, payload: bytes) -> bool:
        """Measure start to start, including time spent inside the previous BLE write."""
        try:
            with self._commands.write("target") as attempt:
                now_ns = monotonic_ns()
                if move.expired(now_ns):
                    attempt.skipped = True
                    return False
                move.last_target_ns = now_ns
                await move.client.write_gatt_char(MOVE_CHAR_UUID, payload, response=False)
        except BleakError:
            raise LinakDpi1cError("Failed to write BLE command") from None
        return True

    async def _async_stop_on_connection(self, move: _Move, delay: float) -> None:
        """The caller holds the operation lock. Never reconnect for an old move."""
        if not self._owns_move(move):
            return
        await self._write_with_client(move.client, CTRL_CHAR_UUID, command_stop())
        if delay:
            await asyncio.sleep(delay)
        if self._owns_move(move):
            await self._write_with_client(move.client, MOVE_CHAR_UUID, command_heartbeat())

    async def _async_expire_target(self, move: _Move) -> None:
        move.gap_detected = True
        command = self._commands.current()
        command.reason = "target_gap"
        command.stop("timeout")
        prior_notifications = self._status_notification_count
        stop_sent = False
        try:
            await self._async_stop_on_connection(move, delay=STOP_TO_HEARTBEAT_DELAY)
            stop_sent = True
        except (LinakDpi1cError, TimeoutError):
            _LOGGER.error("Failed to finish the delayed LINAK DPI1C movement")
        if self._owns_move(move) and self.data.moving:
            self._next_move_at = self.hass.loop.time() + MOVE_RESTART_DELAY
            if stop_sent and self._status_notification_count == prior_notifications:
                self._status_predates_stop = True

    async def _async_abort_move(self, move: _Move, message: str, target_cm: float) -> None:
        """Stop a movement that exceeded a safety limit."""
        command = self._commands.current()
        command.reason = "timeout"
        command.stop("timeout")
        _LOGGER.warning(message, target_cm)
        try:
            await self._async_stop_on_connection(move, delay=STOP_TO_HEARTBEAT_DELAY)
        except LinakDpi1cError as err:
            _LOGGER.error("LINAK DPI1C movement failed: %s", err)
            return
        if self._owns_move(move):
            self._set_stopped()
            if self.data.height_cm is not None:
                self.data.target_height_cm = round(self.data.height_cm, 1)
            self._publish()

    def _set_stopped(self) -> None:
        self.data.speed = 0.0
        self._set_moving(False, MOVE_RESTART_DELAY)
        self.data.direction = "stopped"

    def _set_moving(self, moving: bool, next_move_delay: float) -> None:
        if self.data.moving and not moving:
            self._next_move_at = self.hass.loop.time() + next_move_delay
        self.data.moving = moving

    async def _write_physical_stop_target(self) -> None:
        """Write a near-current target to stop physical panel movement."""
        if self.data.height_cm is None:
            return
        target = physical_stop_target_height(
            self.data.height_cm, self.data.speed, self.data.height_base_cm
        )
        with self._commands.request("internal") as command:
            command.stop_target_cm = target
            await self._write_move(command_target_height(target, self.data.height_base_cm))

    async def _write_ctrl(self, payload: bytes) -> None:
        await self._write(CTRL_CHAR_UUID, payload)

    async def _write_config(self, payload: bytes) -> None:
        await self._write(CONFIG_CHAR_UUID, payload)

    async def _write_config_if_connected(self, payload: bytes) -> None:
        async with self._control(self._operation_lock):
            client = self._client
            if client and client.is_connected:
                await self._write_with_client(client, CONFIG_CHAR_UUID, payload)

    async def _write_move(self, payload: bytes) -> None:
        await self._write(MOVE_CHAR_UUID, payload)

    async def _write(self, characteristic: str, payload: bytes) -> None:
        async with self._control(self._operation_lock):
            client = await self._async_client()
            await self._write_with_client(client, characteristic, payload)

    async def _write_with_client(
        self, client: BleakClient, characteristic: str, payload: bytes
    ) -> None:
        """Write a command using a client while the operation lock is held."""
        if characteristic == CTRL_CHAR_UUID:
            write = self._commands.write("stop")
        elif characteristic == MOVE_CHAR_UUID:
            write = self._commands.write(
                "heartbeat" if payload == command_heartbeat() else "target"
            )
        else:
            write = nullcontext()
        try:
            with write:
                await client.write_gatt_char(characteristic, payload, response=False)
        except BleakError:
            raise LinakDpi1cError("Failed to write BLE command") from None

    async def _async_disconnect_client(self) -> None:
        """Disconnect the current client while the connection lock is held."""
        client = self._client
        self._client = None
        self._reset_observations()
        if client:
            try:
                await client.disconnect()
            except (BleakError, TimeoutError):
                _LOGGER.debug("Error while disconnecting LINAK DPI1C")
        self._cancel_status_resync()
        self.data.connected = False
        self._publish()

    async def _async_cancel_move_task(self, reason: str = "cancelled") -> None:
        move_task = self._move_task
        self._cancel_move_task(reason)
        if move_task and move_task is not asyncio.current_task():
            try:
                await move_task
            except asyncio.CancelledError:
                pass

    async def _async_write_setup_target(
        self,
        target_cm: float,
        request_generation: int,
        setup_interrupt: asyncio.Event,
    ) -> _Move | None:
        """Write the first target only while its request is still current."""
        pending = _PendingTarget(target_cm, request_generation)
        if self._client is not None and self._client.is_connected:
            pending.bind(self._client, self._connection_generation)
        pending.reason = self._move_completion_reason(target_cm)
        with self._commands.request("internal"):
            if pending.reason == "physical_override" or (
                pending.reason == "arrived" and pending.move is None
            ):
                self._move_restart_required = False
                await self._async_finish_if_complete(None, target_cm, pending.reason)
                return None

            self._pending_target = pending
            try:
                async with self._control(self._operation_lock):
                    return await self._async_start_move(pending, setup_interrupt)
            finally:
                self._pending_target = None

    async def _async_start_move(
        self, pending: _PendingTarget, setup_interrupt: asyncio.Event
    ) -> _Move | None:
        """Stay on the first available connection, including during setup."""
        command = self._commands.current()
        generation = pending.request_generation
        target_cm = pending.target_cm
        if self._move_setup_is_stale(generation, setup_interrupt):
            return None
        move = pending.move
        if move is None:
            client = await self._async_client()
            move = pending.bind(client, self._connection_generation)
            if self._move_setup_is_stale(generation, setup_interrupt):
                return None

        if not self._same_move_connection(move):
            command.reason = "disconnected"
            return None
        if await self._async_finish_if_complete(move, target_cm, pending.reason):
            self._move_restart_required = False
            return None

        payload = command_target_height(target_cm, self.data.height_base_cm)
        await self._async_write_target(move, payload)
        if not self._same_move_connection(move):
            command.reason = "disconnected"
            return None
        stale = self._move_setup_is_stale(generation, setup_interrupt)
        if pending.reason is not None:
            if not stale:
                await self._async_finish_if_complete(move, target_cm, pending.reason)
            self._move_restart_required = False
            return None
        if not stale:
            return move

        self._move_restart_required = True
        self._move_restart_handshake_required = True
        command.stop("interrupted")
        await self._write_with_client(move.client, CTRL_CHAR_UUID, command_stop())
        await asyncio.sleep(STOP_TO_HEARTBEAT_DELAY)
        if self._same_move_connection(move):
            await self._write_with_client(
                move.client, MOVE_CHAR_UUID, command_heartbeat()
            )
            self._move_restart_handshake_required = False
            self._set_stopped()
        return None

    def _remaining_move_restart_delay(self) -> float:
        """Return how long the controller still ignores a new target."""
        if self._move_restart_required:
            return MOVE_RESTART_DELAY
        return max(0.0, self._next_move_at - self.hass.loop.time())

    async def _async_wait_for_move_restart(
        self, setup_interrupt: asyncio.Event, delay: float
    ) -> bool:
        """Wait for the controller restart delay or an interrupt."""
        delay_task = asyncio.create_task(asyncio.sleep(delay))
        interrupt_task = asyncio.create_task(setup_interrupt.wait())
        tasks = (delay_task, interrupt_task)
        try:
            done, _pending = await asyncio.wait(
                tasks,
                return_when=asyncio.FIRST_COMPLETED,
            )
            return interrupt_task in done
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    @asynccontextmanager
    async def _movement_request(self) -> AsyncIterator[int]:
        """Fence off repeats immediately, then take over under the movement lock."""
        self._move_request_generation += 1
        generation = self._move_request_generation
        if self._move_setup_interrupt is not None:
            self._move_setup_interrupt.set()
        self._queued_requests[generation] = asyncio.Event()
        try:
            async with self._control(self._movement_lock):
                self._queued_requests.pop(generation).set()
                yield generation
        finally:
            if waiting := self._queued_requests.pop(generation, None):
                waiting.set()

    def _move_setup_is_stale(
        self,
        request_generation: int,
        setup_interrupt: asyncio.Event,
    ) -> bool:
        return (
            request_generation != self._move_request_generation
            or setup_interrupt.is_set()
        )

    def _cancel_move_task(self, reason: str = "cancelled") -> None:
        if self._move_task and not self._move_task.done():
            if self._active_move and not self._same_move_connection(self._active_move):
                reason = "disconnected"
            self._commands.cancelling(self._move_task, reason)
            self._move_task.cancel()
        self._move_task = None
        self._active_move = None

    def _has_arrived(self) -> bool:
        """Return whether the desk stands still at the target of the last move."""
        height, target = self.data.height_cm, self.data.target_height_cm
        return (
            height is not None
            and target is not None
            and has_arrived_at_target(height, target, self.data.speed)
        )

    def _is_move_task_active(self) -> bool:
        move = self._active_move
        return bool(
            self._move_task
            and not self._move_task.done()
            and (move is None or self._same_move_connection(move))
        )

    def _clamp_target_height(self, height_cm: float) -> float:
        """Clamp a display target height to the calibrated desk travel range."""
        return min(
            max(height_cm, target_min_height_cm(self.data.height_base_cm)),
            target_max_height_cm(self.data.height_base_cm),
        )

    def _set_height_base(self, base_height_cm: float) -> None:
        """Set the calibrated raw-height base and refresh derived display values."""
        calibrated = round(base_height_cm, 2)
        if self.data.height_base_cm != calibrated:
            if self._pending_target is not None:
                self._pending_target.recalibrate(calibrated)
            self.observations.reset_motion()
        self.data.height_base_cm = calibrated
        self._refresh_preset_heights()

    def _refresh_preset_heights(self) -> None:
        for slot, raw_height in enumerate(self.data.preset_raw_heights):
            self._set_preset(slot, raw_height)

    def _set_preset(self, slot: int, raw: int | None) -> None:
        self.data.preset_raw_heights[slot] = raw
        self.data.preset_heights[slot] = (
            None if raw is None else round(raw_to_cm(raw, self.data.height_base_cm), 1)
        )

    @callback
    def _disconnected_callback(self, client: BleakClient) -> None:
        """Handle an unexpected BLE disconnect for the current client."""
        if self._client is not client:
            return
        self._client = None
        self._reset_observations()
        if (
            self.data.connected
            and not self._released
            and self._connection_lost_callback
        ):
            self._connection_lost_callback()
        self.data.connected = False
        self._cancel_move_task("disconnected")
        self._cancel_status_resync()
        self._publish()

    @callback
    def _status_callback(self, _sender: Any, data: bytearray) -> None:
        at = self.observations.receipt_time()
        try:
            self._handle_status(bytes(data), source="notification", at=at)
        except ValueError:
            self._log_malformed_notification()

    @callback
    def _config_callback(self, _sender: Any, data: bytearray) -> None:
        at = self.observations.receipt_time()
        try:
            notification = decode_config_notification(data)
        except ValueError:
            self._log_malformed_notification()
            return
        if notification.name is not None:
            self.data.name = notification.name
        if notification.current_height_cm is not None:
            self._set_height_base(notification.current_height_cm)
            raw_height = self.data.raw_height or 0
            self.data.height_cm = raw_to_cm(raw_height, self.data.height_base_cm)
            if not self.data.moving and not self._is_move_task_active():
                self.data.target_height_cm = round(self.data.height_cm, 1)
            self.observations.record_receipt(
                at, "calibration", height_base_cm=self.data.height_base_cm
            )
        if notification.preset_slot is not None:
            self._set_preset(notification.preset_slot, notification.preset_raw)
            self.observations.record_receipt(
                at, "preset", preset_slot=notification.preset_slot + 1
            )
        if notification.keylock_enabled is not None:
            self.data.keylock_enabled = notification.keylock_enabled
        if notification.keylock_mode in KEYLOCK_MODES[1:]:
            self.data.keylock_mode = notification.keylock_mode
        if (
            notification.keylock_timeout is not None
            and notification.keylock_timeout != 0
        ):
            self.data.keylock_timeout = notification.keylock_timeout
        if notification.settings is not None:
            self.data.settings = notification.settings
            self.data.one_touch_enabled = notification.one_touch_enabled
        self._publish()

    def _log_malformed_notification(self) -> None:
        """Log a generic, rate-limited warning for invalid peripheral input."""
        now = monotonic()
        if (
            self._last_malformed_notification_log is not None
            and now - self._last_malformed_notification_log
            < MALFORMED_NOTIFICATION_LOG_INTERVAL
        ):
            return
        self._last_malformed_notification_log = now
        _LOGGER.warning("Ignored malformed LINAK DPI1C Bluetooth notification")

    def _handle_status_read(
        self,
        payload: bytes | bytearray,
        notifications_before_read: int,
        source: Literal["refresh", "resync"],
        client: BleakClient,
        generation: object | None,
    ) -> None:
        # Session identity gates history only. Even a late read follows the
        # original status and configuration processing path.
        at = None
        if (
            generation is not None
            and generation is self._connection_generation
            and client is self._client
            and client.is_connected
        ):
            at = self.observations.receipt_time()
        result: StatusResult
        if source == "resync" and self._is_move_task_active():
            result = "moving"
        elif self._status_notification_count != notifications_before_read:
            result = "superseded"
        else:
            self._handle_status(bytes(payload), source=source, at=at)
            return
        self.observations.record_receipt(
            at,
            source,
            height_base_cm=self.data.height_base_cm,
            payload=payload,
            result=result,
        )

    def _handle_status(
        self,
        payload: bytes,
        *,
        source: StatusSource = "refresh",
        at: datetime | None = None,
    ) -> None:
        base = self.data.height_base_cm
        try:
            status = decode_status_notification(payload, self.data.height_base_cm)
        except ValueError:
            self.observations.reset_motion()
            self.observations.record_receipt(
                at, source, height_base_cm=base, payload=payload, result="invalid"
            )
            raise
        if source == "notification":
            self._status_notification_count += 1
            self.observations.status(status)
        self.data.height_cm = status.height_cm
        self.data.raw_height = status.raw_height
        self.data.speed = status.speed
        self._status_predates_stop = False
        self._set_moving(status.moving, MOVE_SETTLE_DELAY)
        self.data.direction = status.direction
        pending = self._pending_target
        if pending and pending.move and self._owns_move(pending.move):
            pending.observe(status, self._move_completion_reason(pending.target_cm))
        if (
            self._is_move_task_active()
            and self.data.target_height_cm is not None
            and is_opposing_physical_motion(
                status.height_cm, self.data.target_height_cm, status.speed
            )
        ):
            _LOGGER.warning(
                "Physical desk control detected while moving to %.1f cm; cancelling HA movement at %.1f cm",
                self.data.target_height_cm,
                status.height_cm,
            )
            self._cancel_move_task("physical_override")
            self.data.target_height_cm = round(status.height_cm, 1)
        if not status.moving and not self._is_move_task_active():
            self.data.target_height_cm = round(status.height_cm, 1)
        self._reschedule_status_resync()
        self._resume_error_feed()
        self.observations.record_receipt(
            at, source, height_base_cm=base, payload=payload, result="applied"
        )
        self._publish()

    def _reschedule_status_resync(self) -> None:
        """Re-read status if a moving state outside an HA move goes silent."""
        self._cancel_status_resync()
        if (
            not self._stops_in_progress
            and self.data.moving
            and not self._is_move_task_active()
        ):
            self._status_resync_handle = self.hass.loop.call_later(
                MOVING_STATUS_RESYNC_DELAY, self._start_status_resync
            )

    def _cancel_status_resync(self, *, cancel_read: bool = False) -> None:
        if self._status_resync_handle is not None:
            self._status_resync_handle.cancel()
            self._status_resync_handle = None
        if (
            cancel_read
            and self._status_resync_task is not None
            and self._status_resync_task is not asyncio.current_task()
        ):
            self._status_resync_task.cancel()
            self._status_resync_task = None

    def _limit_refresh_read(self) -> None:
        limit = self._refresh_read_limit
        if limit is not None and limit.when() is None:
            limit.reschedule(self.hass.loop.time() + STOP_READ_GRACE)

    @callback
    def _start_status_resync(self) -> None:
        # A new timer can fire while the previous read still holds the lock.
        self._cancel_status_resync(cancel_read=True)
        task = self.hass.async_create_task(self._async_resync_status())
        self._status_resync_task = task
        task.add_done_callback(self._status_resync_done)

    def _status_resync_done(self, task: asyncio.Task[None]) -> None:
        if self._status_resync_task is task:
            self._status_resync_task = None

    async def _async_resync_status(self) -> None:
        """Read the status characteristic once without reconnecting."""
        async with self._control(self._operation_lock):
            if not self.data.moving or self._is_move_task_active():
                return
            client = self._client
            if client is None or not client.is_connected:
                return
            notifications_before_read = self._status_notification_count
            generation = self._connection_generation
            try:
                async with asyncio.timeout(STATUS_RESYNC_READ_TIMEOUT):
                    status = await client.read_gatt_char(STATUS_CHAR_UUID)
            except (BleakError, TimeoutError):
                _LOGGER.debug("LINAK DPI1C status resync read failed")
                return
            try:
                self._handle_status_read(
                    status, notifications_before_read, "resync", client, generation
                )
            except ValueError:
                self._log_malformed_notification()

    def _publish(self) -> None:
        if self._data_callback:
            self._data_callback(self.data)
