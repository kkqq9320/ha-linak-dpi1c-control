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
from .movement import (
    MOVE_TARGET_GAP_NS as MOVE_TARGET_GAP_NS,  # noqa: PLC0414 - re-export
)
from .movement import Movement, Target
from .observations import DeskObservations, StatusResult, StatusSource
from .protocol import (
    BASE_HEIGHT_CM,
    CONFIG_CHAR_UUID,
    CTRL_CHAR_UUID,
    CURRENT_HEIGHT_MAX_CM,
    CURRENT_HEIGHT_MIN_CM,
    HEIGHT_SCALE,
    KEYLOCK_MODES,
    MAX_HEIGHT_RAW,
    MIN_HEIGHT_RAW,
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
    normalize_desk_name,
    physical_stop_target_height,
    raw_to_cm,
)

_LOGGER = logging.getLogger(__name__)

ADDITIONAL_DISCOVERY_TIMEOUT = 15.0
# Desk Connect repeats target writes about every 50 ms; longer gaps can make motion stutter.
MOVE_COMMAND_INTERVAL = 0.05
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
    """Bind one request to the first connection available for its target."""

    movement: Movement
    request_generation: int
    client: BleakClient | None = None
    connection_generation: object | None = None
    interrupt: asyncio.Event = field(default_factory=asyncio.Event)
    interrupted_by: str | None = None
    registered: asyncio.Event = field(default_factory=asyncio.Event)
    stop_sent: bool = False
    heartbeat_sent: bool = False

    def bind(self, client: BleakClient, generation: object | None) -> None:
        if self.client is None:
            self.client = client
            self.connection_generation = generation

    @property
    def stop_complete(self) -> bool:
        return self.stop_sent and self.heartbeat_sent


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
        self._setup_move: _Move | None = None
        self._move_request_generation = 0
        self._queued_requests: dict[int, asyncio.Event] = {}
        self._restart_move: _Move | None = None
        self._move_restart_required = False
        self._next_move_at = 0.0
        self._released = False
        self._last_malformed_notification_log: float | None = None
        self._stops_in_progress = 0
        self._status_resync_handle: asyncio.TimerHandle | None = None
        self._status_resync_task: asyncio.Task[None] | None = None
        self._status_notification_count = 0
        self._status_revision = 0
        self._last_status: DeskStatus | None = None
        self._status_generation: object | None = None
        self._status_client: BleakClient | None = None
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
        self._last_status = None
        self._status_client = None
        self._connection_generation = None
        if self._error_feed is not None:
            self._error_feed.close()
            self._error_feed = None
        self._commands.disconnected()
        self.observations.reset_connection()

    async def async_disconnect(self) -> None:
        async with self._movement_request("disconnect"):
            self._move_restart_required = False
            self._restart_move = None
            await self._async_cancel_move_task("disconnected")
            async with self._control(self._operation_lock), self._connection_lock:
                await self._async_disconnect_client()

    async def async_release_connection(self) -> None:
        """Disconnect and keep automatic refreshes from reconnecting."""
        self._released = True
        async with self._movement_request("disconnect"):
            self._move_restart_required = False
            self._restart_move = None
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
            await self._async_move_to_resolved_height(
                lambda: Target("height", height_cm)
            )

    async def _async_move_to_resolved_height(
        self, resolve: Callable[[], Target]
    ) -> None:
        """Snapshot the requested position after pending preset changes."""
        command = self._commands.current()
        command.reason = "replaced"
        async with self._movement_request() as generation:
            if generation != self._move_request_generation:
                return

            move = _Move(Movement(resolve(), self.data.height_base_cm), generation)
            command.target_height_cm = move.movement.target_cm
            self._setup_move = move
            try:
                previous = self._active_move
                if (
                    previous is not None
                    and self._is_move_task_active()
                    and not previous.stop_complete
                ):
                    self._restart_move = previous
                    self._move_restart_required = not previous.movement.arrived
                await self._async_cancel_move_task("replaced")
                if move.interrupt.is_set():
                    return

                if self._restart_move is not None:
                    async with self._control(self._operation_lock):
                        await self._async_finish_handover(self._restart_move, "restart")
                    if move.interrupt.is_set():
                        return

                if delay := self._remaining_move_restart_delay():
                    if await self._async_wait_for_move_restart(move.interrupt, delay):
                        return
                    if move.interrupt.is_set():
                        return

                if not await self._async_write_setup_target(move):
                    return

                # An eager task must see its owner and its command before it can
                # finish, including when the first write took the whole interval.
                self._move_task = self.hass.async_create_task(
                    self._async_move_loop(move)
                )
                self._move_task.add_done_callback(self._move_task_done)
                self._commands.follow(self._move_task, command)
                move.registered.set()
                if move.movement.gap_detected:
                    self._show_expired_height()
                else:
                    self.data.target_height_cm = round(move.movement.target_cm, 1)
                self._publish()
            finally:
                self._setup_move = None
                if move.movement.last_start_ns is None:
                    command.target_height_cm = move.movement.target_cm
                if self._active_move is move and self._move_task is None:
                    self._active_move = None
                    move.movement.retire()
                    self._reschedule_status_resync()

    async def async_move_up(self) -> None:
        with self._commands.request("up"):
            await self._async_move_to_resolved_height(
                lambda: Target("raw", MAX_HEIGHT_RAW)
            )

    async def async_move_down(self) -> None:
        with self._commands.request("down"):
            await self._async_move_to_resolved_height(
                lambda: Target("raw", MIN_HEIGHT_RAW)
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
            async with self._movement_request("stop"):
                self._move_restart_required = False
                self._restart_move = None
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

            def resolve_target() -> Target:
                raw_height = self.data.preset_raw_heights[slot]
                if raw_height is None:
                    raise LinakDpi1cError(f"Preset {slot + 1} is not loaded")
                return Target("raw", raw_height)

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
                if self._active_move is not None:
                    self._active_move.bind(client, generation)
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
            move.client is not None
            and self._client is move.client
            and self._connection_generation is move.connection_generation
            and move.client.is_connected
            and not self._released
            and move.interrupted_by != "disconnect"
        )

    def _owns_move(self, move: _Move) -> bool:
        return (
            self._active_move is move
            and not move.interrupt.is_set()
            and self._move_request_generation == move.request_generation
            and self._same_move_connection(move)
        )

    async def _async_move_loop(self, move: _Move) -> None:
        await move.registered.wait()
        with self._commands.request("internal"):
            try:
                await self._async_run_move(move)
                # A queued request can still be withdrawn or fail to load its
                # preset. Never keep the operation lock while awaiting takeover.
                while self._queued_requests and self._same_move_connection(move):
                    await next(iter(self._queued_requests.values())).wait()
            finally:
                move.movement.retire()

    def _move_task_done(self, task: asyncio.Task[None]) -> None:
        """Release only this task's state, even on cancellation before startup."""
        if self._move_task is task:
            self._move_task = None
            self._active_move = None
            self._resume_error_feed()
            self._reschedule_status_resync()

    async def _async_run_move(self, move: _Move) -> None:
        command = self._commands.current()
        movement = move.movement
        try:
            if not movement.expired(monotonic_ns()):
                await asyncio.sleep(MOVE_COMMAND_INTERVAL)
            started_at = monotonic()
            last_progress_at = started_at
            last_height = self._progress_height()
            has_started = False
            while True:
                async with self._control(self._operation_lock):
                    if await self._async_finish_repeat(move):
                        return

                    now = monotonic()
                    current_height = self._progress_height()
                    if current_height is not None and (
                        last_height is None
                        or abs(current_height - last_height)
                        >= MOVE_PROGRESS_THRESHOLD_CM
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

                    if timeout:
                        await self._async_abort_move(move, timeout, movement.target_cm)
                        return

                    await self._async_write_target(move)
                    if await self._async_finish_repeat(move):
                        return
                await asyncio.sleep(MOVE_COMMAND_INTERVAL)
        except LinakDpi1cError as err:
            command.reason = "communication_failure"
            _LOGGER.error("LINAK DPI1C movement failed: %s", err)
            if self._owns_move(move):
                self._set_stopped()
                if self.data.height_cm is not None:
                    self.data.target_height_cm = round(self.data.height_cm, 1)
                self._publish()

    def _movement_status(self) -> DeskStatus | None:
        """Only an accepted sample from this session can direct movement."""
        if (
            self._status_predates_stop
            or self._status_generation is not self._connection_generation
            or self._status_client is not self._client
        ):
            return None
        return self._last_status

    def _progress_height(self) -> float | None:
        status = self._movement_status()
        return None if status is None else status.raw_height / HEIGHT_SCALE

    async def _async_finish_repeat(self, move: _Move) -> bool:
        if not self._same_move_connection(move):
            self._commands.current().reason = "disconnected"
            return True
        if not self._owns_move(move):
            return True
        if await self._async_finish_if_complete(move):
            return True
        if move.movement.expired(monotonic_ns()):
            await self._async_expire_target(move)
            return True
        return False

    async def _async_finish_if_complete(self, move: _Move) -> bool:
        """A past arrival retires the target, but only a current one needs a stop."""
        movement = move.movement
        reason = movement.completion
        if reason is None:
            return False
        movement.retire()
        command = self._commands.current()
        command.reason = reason
        if reason == "physical_override":
            _LOGGER.warning(
                "Physical desk control interrupted HA movement to %.1f cm",
                movement.target_cm,
            )
        elif movement.arrived:
            self._set_stopped()
        if self.data.height_cm is not None:
            self.data.target_height_cm = round(self.data.height_cm, 1)
            self._publish()
        if reason == "arrived" and movement.arrived and self._owns_move(move):
            command.stop("arrival")
            await self._async_stop_on_connection(move, delay=0)
        return True

    async def _async_write_target(self, move: _Move) -> None:
        """Consume permission only at the BLE boundary, under the operation lock."""
        movement = move.movement
        try:
            with self._commands.write("target") as attempt:
                target_cm = movement.target_cm
                payload = command_target_height(target_cm, self.data.height_base_cm)
                if not self._owns_move(move) or not movement.start_target(
                    monotonic_ns()
                ):
                    attempt.skipped = True
                    return
                self._commands.current().target_height_cm = target_cm
                await move.client.write_gatt_char(
                    MOVE_CHAR_UUID, payload, response=False
                )
        except BleakError:
            raise LinakDpi1cError("Failed to write BLE command") from None

    async def _async_stop_on_connection(
        self, move: _Move, delay: float, *, handover: bool = False
    ) -> None:
        """Handover survives replacement, never disconnection or panel motion."""

        def allowed() -> bool:
            if move.movement.completion == "physical_override":
                return False
            return (
                self._same_move_connection(move) if handover else self._owns_move(move)
            )

        if not allowed():
            return
        move.stop_sent = await self._write_with_client(
            move.client, CTRL_CHAR_UUID, command_stop(), allowed=allowed
        )
        if not move.stop_sent:
            return
        if delay and allowed():
            await asyncio.sleep(delay)
        if allowed():
            move.heartbeat_sent = await self._write_with_client(
                move.client, MOVE_CHAR_UUID, command_heartbeat(), allowed=allowed
            )

    def _show_expired_height(self) -> None:
        self.data.target_height_cm = (
            None
            if self.data.moving or self.data.height_cm is None
            else round(self.data.height_cm, 1)
        )

    async def _async_expire_target(self, move: _Move) -> None:
        move.movement.retire()
        command = self._commands.current()
        command.reason = "target_gap"
        command.stop("timeout")
        self._show_expired_height()
        self._publish()
        prior_status = self._status_revision
        try:
            await self._async_stop_on_connection(move, delay=STOP_TO_HEARTBEAT_DELAY)
        except (LinakDpi1cError, TimeoutError):
            _LOGGER.error("Failed to finish the delayed LINAK DPI1C movement")
        # A replacement may already be queued behind a setting. A heartbeat
        # handed off before it queued still counts when the call succeeds.
        if self._same_move_connection(move) and self.data.moving:
            self._next_move_at = self.hass.loop.time() + MOVE_RESTART_DELAY
            if move.stop_complete and self._status_revision == prior_status:
                self._status_predates_stop = True

    async def _async_abort_move(
        self, move: _Move, message: str, target_cm: float
    ) -> None:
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
        if self.data.moving:
            self._status_predates_stop = True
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
            await self._write_move(
                command_target_height(target, self.data.height_base_cm)
            )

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
        self,
        client: BleakClient,
        characteristic: str,
        payload: bytes,
        *,
        allowed: Callable[[], bool] | None = None,
    ) -> bool:
        """Recheck automatic stop authority after preparing the write record."""
        if characteristic == CTRL_CHAR_UUID:
            write = self._commands.write("stop")
        elif characteristic == MOVE_CHAR_UUID:
            write = self._commands.write(
                "heartbeat" if payload == command_heartbeat() else "target"
            )
        else:
            write = nullcontext()
        try:
            with write as attempt:
                if allowed is not None and not allowed():
                    attempt.skipped = True
                    return False
                await client.write_gatt_char(characteristic, payload, response=False)
                return True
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

    async def _async_write_setup_target(self, move: _Move) -> bool:
        """Watch accepted samples from the end of the restart wait onward."""
        self._active_move = move
        movement = move.movement
        movement.recalibrate(self.data.height_base_cm)
        if self.connected:
            move.bind(self._client, self._connection_generation)
        if status := self._movement_status():
            movement.observe(status.raw_height, status.speed)

        with self._commands.request("internal") as command:
            command.target_height_cm = movement.target_cm
            if move.client is None:
                if movement.completion is not None:
                    self._move_restart_required = False
                    await self._async_finish_if_complete(move)
                    return False
                movement.discard_samples()

            async with self._control(self._operation_lock):
                if move.interrupt.is_set():
                    return False
                if move.client is None:
                    client = await self._async_client()
                    move.bind(client, self._connection_generation)
                    if move.interrupt.is_set():
                        return False
                if not self._same_move_connection(move):
                    command.reason = "disconnected"
                    return False

                self._move_restart_required = False
                command.target_height_cm = movement.target_cm
                if await self._async_finish_if_complete(move):
                    return False

                await self._async_write_target(move)
                if not self._same_move_connection(move):
                    command.reason = "disconnected"
                    return False
                if movement.completion == "physical_override":
                    await self._async_finish_if_complete(move)
                    return False
                if not self._owns_move(move):
                    # The first call has returned successfully. Its cleanup now
                    # belongs to this request even if arrival was also reported.
                    if movement.last_start_ns is not None:
                        self._move_restart_required = True
                        self._restart_move = move
                        await self._async_finish_handover(move, "interrupted")
                    return False
                if await self._async_finish_if_complete(move):
                    return False
                # Close repeats immediately, but leave the stop to the task so
                # the caller releases both locks before waiting for it.
                movement.expired(monotonic_ns())
                return True

    @property
    def _move_restart_handshake_required(self) -> bool:
        return self._restart_move is not None

    async def _async_finish_handover(self, move: _Move, purpose: str) -> None:
        """Complete the old session's stop before allowing a new target."""
        move.movement.retire()
        if move.stop_complete:
            self._move_restart_required = False
            self._restart_move = None
            return
        try:
            self._commands.current().stop(purpose)
            await self._async_stop_on_connection(
                move, delay=STOP_TO_HEARTBEAT_DELAY, handover=True
            )
        finally:
            if (
                not self._same_move_connection(move)
                or move.movement.completion == "physical_override"
            ):
                self._restart_move = None
                self._move_restart_required = False
            elif move.stop_complete:
                self._restart_move = None
                self._set_stopped()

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
    async def _movement_request(
        self, kind: Literal["move", "stop", "disconnect"] = "move"
    ) -> AsyncIterator[int]:
        """Fence off repeats immediately, before waiting for the movement lock."""
        self._move_request_generation += 1
        generation = self._move_request_generation
        for move in (self._setup_move, self._active_move, self._restart_move):
            if move is not None and move.interrupted_by != "disconnect":
                move.interrupted_by = kind
                move.interrupt.set()
        self._queued_requests[generation] = asyncio.Event()
        try:
            async with self._control(self._movement_lock):
                self._queued_requests.pop(generation).set()
                yield generation
        finally:
            if waiting := self._queued_requests.pop(generation, None):
                waiting.set()

    def _cancel_move_task(self, reason: str = "cancelled") -> None:
        if self._move_task and not self._move_task.done():
            if self._active_move and not self._same_move_connection(self._active_move):
                reason = "disconnected"
            self._commands.cancelling(self._move_task, reason)
            self._move_task.cancel()
        self._move_task = None
        self._active_move = None

    def _is_move_task_active(self) -> bool:
        move = self._active_move
        return bool(
            self._move_task
            and not self._move_task.done()
            and (move is None or self._same_move_connection(move))
        )

    def _observe_move(self, status: DeskStatus | None = None) -> None:
        """Re-evaluate on calibration without manufacturing a status sample."""
        move = self._active_move or self._restart_move
        if move is None or not self._same_move_connection(move):
            return
        movement = move.movement
        if status is None:
            movement.recalibrate(self.data.height_base_cm)
        else:
            movement.observe(status.raw_height, status.speed)

        if move is not self._active_move:
            return
        if movement.gap_detected:
            self._show_expired_height()
        elif status is None and self._move_task is not None and not movement.closed:
            self.data.target_height_cm = round(movement.target_cm, 1)
        if self._move_task is not None and movement.completion == "physical_override":
            _LOGGER.warning(
                "Physical desk control interrupted HA movement to %.1f cm",
                movement.target_cm,
            )
            self._cancel_move_task("physical_override")
            if not movement.gap_detected and self.data.height_cm is not None:
                self.data.target_height_cm = round(self.data.height_cm, 1)
            if status is None:
                self._reschedule_status_resync()
                self._resume_error_feed()

    def _set_height_base(self, base_height_cm: float) -> None:
        """Set the calibrated raw-height base and refresh derived display values."""
        calibrated = round(base_height_cm, 2)
        if self.data.height_base_cm != calibrated:
            self.observations.reset_motion()
        self.data.height_base_cm = calibrated
        raw_height = self.data.raw_height or 0
        self.data.height_cm = raw_to_cm(raw_height, self.data.height_base_cm)
        self._refresh_preset_heights()
        self._observe_move()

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
        # Preserve display and configuration handling for late reads, but
        # never use them to direct a move on another connection.
        at = None
        current = (
            generation is self._connection_generation
            and client is self._client
            and client.is_connected
        )
        if current and generation is not None:
            at = self.observations.receipt_time()
        result: StatusResult
        if source == "resync" and self._is_move_task_active():
            result = "moving"
        elif self._status_notification_count != notifications_before_read:
            result = "superseded"
        else:
            self._handle_status(bytes(payload), source=source, at=at, current=current)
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
        current: bool = True,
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
        self.data.direction = status.direction
        if current:
            self._last_status = status
            self._status_generation = self._connection_generation
            self._status_client = self._client
            self._status_revision += 1
            self._status_predates_stop = False
            self._set_moving(status.moving, MOVE_SETTLE_DELAY)
            self._observe_move(status)
        else:
            self.data.moving = status.moving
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
