"""BLE client for LINAK DPI1C desks."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from time import monotonic
from typing import Any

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
from .const import MODEL
from .protocol import (
    BASE_HEIGHT_CM,
    CONFIG_CHAR_UUID,
    CTRL_CHAR_UUID,
    CURRENT_HEIGHT_MAX_CM,
    CURRENT_HEIGHT_MIN_CM,
    HEIGHT_SCALE,
    MOVE_CHAR_UUID,
    STATUS_CHAR_UUID,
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
MOVE_MAX_DURATION = 45.0
MOVE_RESTART_DELAY = 2.0
# A Bluetooth proxy can hold queued writes for several seconds before the desk starts.
MOVE_START_TIMEOUT = 10.0
MOVE_STALL_TIMEOUT = 3.0
MOVE_PROGRESS_THRESHOLD_CM = 0.1
MALFORMED_NOTIFICATION_LOG_INTERVAL = 60.0
# Status notifications arrive about every 0.1 s while the desk moves.
MOVING_STATUS_RESYNC_DELAY = 2.0
# The resync read holds the operation lock, so a stalled link must not block commands for long.
STATUS_RESYNC_READ_TIMEOUT = 3.0


class LinakDpi1cError(HomeAssistantError):
    """Base exception for LINAK DPI1C errors."""


@dataclass
class LinakDpi1cData:
    """Current state cache for a DPI1C desk."""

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
    connected: bool = False


class LinakDpi1cClient:
    """High-level BLE client for LINAK DPI1C."""

    def __init__(
        self,
        hass: HomeAssistant,
        address: str,
        device_name: str,
        data_callback: Callable[[LinakDpi1cData], None] | None = None,
    ) -> None:
        """Initialize the BLE client."""
        self.hass = hass
        self.address = address
        self.device_name = device_name
        self.data = LinakDpi1cData(name=device_name, target_height_cm=None)
        self._height_base_cm = BASE_HEIGHT_CM
        self._data_callback = data_callback
        self._connection_lost_callback: Callable[[], None] | None = None
        self._client: BleakClient | None = None
        self._connection_lock = asyncio.Lock()
        self._operation_lock = asyncio.Lock()
        self._movement_lock = asyncio.Lock()
        self._move_task: asyncio.Task[None] | None = None
        self._move_request_generation = 0
        self._move_setup_interrupt: asyncio.Event | None = None
        self._move_restart_required = False
        self._move_restart_handshake_required = False
        self._released = False
        self._last_malformed_notification_log: float | None = None
        self._stops_in_progress = 0
        self._status_resync_handle: asyncio.TimerHandle | None = None
        self._status_resync_task: asyncio.Task[None] | None = None
        self._status_notification_count = 0

    @property
    def connected(self) -> bool:
        """Return if the BLE client is connected."""
        return bool(self._client and self._client.is_connected)

    @property
    def released(self) -> bool:
        """Return whether automatic reconnection is disabled."""
        return self._released

    async def async_disconnect(self) -> None:
        """Disconnect from the desk and stop any active movement loop."""
        self._invalidate_move_requests()
        async with self._movement_lock:
            self._move_restart_required = False
            self._move_restart_handshake_required = False
            await self._async_cancel_move_task()
            async with self._operation_lock:
                async with self._connection_lock:
                    await self._async_disconnect_client()

    async def async_release_connection(self) -> None:
        """Disconnect and keep automatic refreshes from reconnecting."""
        self._released = True
        self._invalidate_move_requests()
        async with self._movement_lock:
            self._move_restart_required = False
            self._move_restart_handshake_required = False
            await self._async_cancel_move_task()
            async with self._operation_lock:
                self._released = True
                async with self._connection_lock:
                    await self._async_disconnect_client()

    async def async_resume_connection(self) -> LinakDpi1cData:
        """Enable automatic reconnection and refresh the desk."""
        async with self._movement_lock:
            self._released = False
            return await self.async_refresh()

    async def async_refresh(self) -> LinakDpi1cData:
        """Connect and refresh the current desk state."""
        async with self._operation_lock:
            if self._released:
                raise LinakDpi1cError("Bluetooth connection is disabled")
            client = await self._async_client()
            try:
                notifications_before_read = self._status_notification_count
                status = await client.read_gatt_char(STATUS_CHAR_UUID)
                self._handle_status_read(status, notifications_before_read)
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
            except BleakError:
                raise LinakDpi1cError(
                    "Failed to read desk status over Bluetooth"
                ) from None
        return self.data

    async def async_move_to_height(self, height_cm: float) -> None:
        """Move the desk to a target height."""
        await self._async_move_to_resolved_height(lambda: height_cm)

    async def _async_move_to_resolved_height(
        self,
        target_height_fn: Callable[[], float],
    ) -> None:
        """Move using a target resolved after movement-state serialization."""
        self._move_request_generation += 1
        request_generation = self._move_request_generation
        self._interrupt_move_setup()
        async with self._movement_lock:
            if request_generation != self._move_request_generation:
                return

            setup_interrupt = asyncio.Event()
            self._move_setup_interrupt = setup_interrupt
            try:
                target = self._clamp_target_height(target_height_fn())
                was_moving = self._is_move_task_active()
                if was_moving and self.connected:
                    self._move_restart_required = True
                    self._move_restart_handshake_required = True
                await self._async_cancel_move_task()
                if self._move_setup_is_stale(request_generation, setup_interrupt):
                    return

                if not was_moving and not self._move_restart_required:
                    completion_reason = self._move_completion_reason(target)
                    if completion_reason is not None:
                        self._move_restart_required = False
                        self._move_restart_handshake_required = False
                        if completion_reason == "arrived":
                            await self._write_ctrl(command_stop())
                        return

                if self._move_restart_handshake_required:
                    await self._write_ctrl(command_stop())
                    await asyncio.sleep(0.1)
                    await self._write_move(command_heartbeat())
                    self._move_restart_handshake_required = False
                    self._set_stopped()
                    if self._move_setup_is_stale(request_generation, setup_interrupt):
                        return

                if self._move_restart_required:
                    if await self._async_wait_for_move_restart(setup_interrupt):
                        return
                    if self._move_setup_is_stale(request_generation, setup_interrupt):
                        return
                    completion_reason = self._move_completion_reason(target)
                    if completion_reason is not None:
                        self._move_restart_required = False
                        self._move_restart_handshake_required = False
                        if completion_reason == "arrived":
                            await self._write_ctrl(command_stop())
                        return

                if not await self._async_write_setup_target(
                    command_target_height(target, self._height_base_cm),
                    request_generation,
                    setup_interrupt,
                ):
                    return

                self._move_restart_required = False
                self._move_restart_handshake_required = False
                self.data.target_height_cm = round(target, 1)
                self._publish()
                self._move_task = self.hass.async_create_task(
                    self._async_move_loop(target, MOVE_COMMAND_INTERVAL)
                )
            finally:
                if self._move_setup_interrupt is setup_interrupt:
                    self._move_setup_interrupt = None

    async def async_move_up(self) -> None:
        """Move toward the configured maximum height."""
        await self._async_move_to_resolved_height(
            lambda: target_max_height_cm(self._height_base_cm)
        )

    async def async_move_down(self) -> None:
        """Move toward the configured minimum height."""
        await self._async_move_to_resolved_height(
            lambda: target_min_height_cm(self._height_base_cm)
        )

    async def async_stop(self) -> None:
        """Stop the desk."""
        self._invalidate_move_requests()
        self._stops_in_progress += 1
        try:
            self._cancel_status_resync(cancel_read=True)
            async with self._movement_lock:
                self._move_restart_required = False
                self._move_restart_handshake_required = False
                was_ble_move = self._is_move_task_active()
                await self._async_cancel_move_task()
                await self._write_ctrl(command_stop())
                if not was_ble_move:
                    await self._write_physical_stop_target()
                await asyncio.sleep(0.1)
                await self._write_move(command_heartbeat())
                self._set_stopped()
                self._publish()
        finally:
            self._stops_in_progress -= 1
            self._reschedule_status_resync()

    async def async_save_preset(self, slot: int) -> None:
        """Save the current height to a preset slot."""
        async with self._movement_lock:
            height = self.data.height_cm
            if height is None:
                raise LinakDpi1cError("Current height is unknown")
            base_height_cm = self._height_base_cm
            preset_raw = cm_to_raw(height, base_height_cm)
            await self._write_config(command_save_preset(slot, height, base_height_cm))
            self.data.preset_raw_heights[slot] = preset_raw
            self.data.preset_heights[slot] = round(
                raw_to_cm(preset_raw, self._height_base_cm), 1
            )
            self._publish()

    async def async_delete_preset(self, slot: int) -> None:
        """Delete a preset slot."""
        async with self._movement_lock:
            await self._write_config(command_delete_preset(slot))
            self.data.preset_raw_heights[slot] = None
            self.data.preset_heights[slot] = None
            self._publish()

    async def async_move_to_preset(self, slot: int) -> None:
        """Move the desk to a stored preset."""
        if self.data.preset_raw_heights[slot] is None:
            raise LinakDpi1cError(f"Preset {slot + 1} is not loaded")

        def resolve_target() -> float:
            raw_height = self.data.preset_raw_heights[slot]
            if raw_height is None:
                raise LinakDpi1cError(f"Preset {slot + 1} is not loaded")
            return raw_to_cm(raw_height, self._height_base_cm)

        await self._async_move_to_resolved_height(resolve_target)

    async def async_set_measured_height(self, height_cm: float) -> None:
        """Store the measured current desk height without applying it."""
        async with self._movement_lock:
            raw_height = self.data.raw_height
            if raw_height is None:
                raise LinakDpi1cError("Current raw height is unknown")
            self.data.measured_height_cm = round(height_cm, 1)
            self.data.measured_raw_height = raw_height
            self._publish()

    async def async_apply_measured_height(self) -> None:
        """Apply the stored measured height to the desk's calibration."""
        async with self._movement_lock:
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
            await self._write_config(command_set_current_height(base_height_cm))
            self._set_height_base(base_height_cm)
            raw_height = self.data.raw_height or 0
            self.data.height_cm = raw_to_cm(raw_height, self._height_base_cm)
            self.data.target_height_cm = round(self.data.height_cm, 1)
            self._publish()

    async def async_set_keylock(
        self, enabled: bool, mode: int | None = None, timeout: int | None = None
    ) -> None:
        """Set keylock state and options."""
        if enabled:
            mode = mode if mode is not None else self.data.keylock_mode or 0x01
            timeout = (
                timeout if timeout is not None else self.data.keylock_timeout or 0x0A
            )
        else:
            mode = 0
            timeout = 0
        await self._write_config(command_set_keylock(mode, timeout))
        self.data.keylock_enabled = enabled
        if enabled:
            self.data.keylock_mode = mode
            self.data.keylock_timeout = timeout
        self._publish()
        await self._write_config_if_connected(command_keylock_read())

    async def async_set_keylock_mode(self, mode: int) -> None:
        """Set keylock mode while preserving the current timeout."""
        await self.async_set_keylock(True, mode=mode, timeout=self.data.keylock_timeout)

    async def async_set_keylock_timeout(self, timeout: int) -> None:
        """Set keylock timeout while preserving the current mode."""
        await self.async_set_keylock(True, mode=self.data.keylock_mode, timeout=timeout)

    async def async_set_one_touch(self, enabled: bool) -> None:
        """Set one-touch drive."""
        await self._write_config(command_set_one_touch(enabled))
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

    async def _async_client(self) -> BleakClient:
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

            try:
                client = await establish_connection(
                    BleakClient,
                    ble_device,
                    MODEL,
                    disconnected_callback=self._disconnected_callback,
                    **linak_connection_options(),
                )
                self.data.connected = False
                self._client = client
                await client.start_notify(STATUS_CHAR_UUID, self._status_callback)
                await client.start_notify(CONFIG_CHAR_UUID, self._config_callback)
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
            self.data.connected = True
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
        except (TimeoutError, asyncio.TimeoutError):
            return None

        return getattr(service_info, "device", None)

    async def _async_move_loop(
        self, target_cm: float, initial_delay: float = 0.0
    ) -> None:
        try:
            if initial_delay:
                await asyncio.sleep(initial_delay)
            started_at = monotonic()
            last_progress_at = started_at
            last_height = self.data.height_cm
            has_started = False
            while True:
                completion_reason = self._move_completion_reason(target_cm)
                if completion_reason is not None:
                    if completion_reason == "arrived":
                        await self._write_ctrl(command_stop())
                    break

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

                if now - started_at >= MOVE_MAX_DURATION:
                    await self._async_abort_move(
                        "Timed out while moving to %.1f cm",
                        target_cm,
                    )
                    break

                if not has_started:
                    if now - started_at >= MOVE_START_TIMEOUT:
                        await self._async_abort_move(
                            "Desk did not start moving toward %.1f cm",
                            target_cm,
                        )
                        break
                elif now - last_progress_at >= MOVE_STALL_TIMEOUT:
                    await self._async_abort_move(
                        "Desk made no height progress while moving to %.1f cm",
                        target_cm,
                    )
                    break

                await self._write_move(
                    command_target_height(target_cm, self._height_base_cm)
                )
                await asyncio.sleep(MOVE_COMMAND_INTERVAL)
        except asyncio.CancelledError:
            raise
        except LinakDpi1cError as err:
            _LOGGER.error("LINAK DPI1C movement failed: %s", err)
            self._set_stopped()
            if self.data.height_cm is not None:
                self.data.target_height_cm = round(self.data.height_cm, 1)
            self._publish()
        finally:
            if self._move_task is asyncio.current_task():
                self._move_task = None
                self._reschedule_status_resync()

    def _move_completion_reason(self, target_cm: float) -> str | None:
        """Return why the current move loop should stop, if it should."""
        current_height = self.data.height_cm
        if current_height is None:
            return None

        speed = self.data.speed
        if has_arrived_at_target(current_height, target_cm, speed):
            self._set_stopped()
            self.data.target_height_cm = round(current_height, 1)
            self._publish()
            return "arrived"

        if is_opposing_physical_motion(current_height, target_cm, speed):
            _LOGGER.warning(
                "Physical desk control detected while moving to %.1f cm; aborting HA movement at %.1f cm",
                target_cm,
                current_height,
            )
            self.data.target_height_cm = round(current_height, 1)
            self._publish()
            return "physical_override"

        return None

    async def _async_abort_move(self, message: str, target_cm: float) -> None:
        """Stop a movement that exceeded a safety limit."""
        _LOGGER.warning(message, target_cm)
        try:
            await self._write_ctrl(command_stop())
            await asyncio.sleep(0.1)
            await self._write_move(command_heartbeat())
        except LinakDpi1cError as err:
            _LOGGER.error("LINAK DPI1C movement failed: %s", err)
            return
        self._set_stopped()
        if self.data.height_cm is not None:
            self.data.target_height_cm = round(self.data.height_cm, 1)
        self._publish()

    def _set_stopped(self) -> None:
        self.data.speed = 0.0
        self.data.moving = False
        self.data.direction = "stopped"

    async def _write_physical_stop_target(self) -> None:
        """Write a near-current target to stop physical panel movement."""
        if self.data.height_cm is None:
            return
        target = physical_stop_target_height(
            self.data.height_cm, self.data.speed, self._height_base_cm
        )
        await self._write_move(command_target_height(target, self._height_base_cm))

    async def _write_ctrl(self, payload: bytes) -> None:
        await self._write(CTRL_CHAR_UUID, payload)

    async def _write_config(self, payload: bytes) -> None:
        await self._write(CONFIG_CHAR_UUID, payload)

    async def _write_config_if_connected(self, payload: bytes) -> None:
        async with self._operation_lock:
            client = self._client
            if client and client.is_connected:
                await self._write_with_client(client, CONFIG_CHAR_UUID, payload)

    async def _write_move(self, payload: bytes) -> None:
        await self._write(MOVE_CHAR_UUID, payload)

    async def _write(self, characteristic: str, payload: bytes) -> None:
        async with self._operation_lock:
            client = await self._async_client()
            await self._write_with_client(client, characteristic, payload)

    async def _write_with_client(
        self, client: BleakClient, characteristic: str, payload: bytes
    ) -> None:
        """Write a command using a client while the operation lock is held."""
        try:
            await client.write_gatt_char(characteristic, payload, response=False)
        except BleakError:
            raise LinakDpi1cError("Failed to write BLE command") from None

    async def _async_disconnect_client(self) -> None:
        """Disconnect the current client while the connection lock is held."""
        client = self._client
        self._client = None
        if client:
            try:
                await client.disconnect()
            except (BleakError, TimeoutError):
                _LOGGER.debug("Error while disconnecting LINAK DPI1C")
        self._cancel_status_resync()
        self.data.connected = False
        self._publish()

    async def _async_cancel_move_task(self) -> None:
        """Cancel and await the active movement task."""
        move_task = self._move_task
        self._cancel_move_task()
        if move_task and move_task is not asyncio.current_task():
            try:
                await move_task
            except asyncio.CancelledError:
                pass

    async def _async_write_setup_target(
        self,
        payload: bytes,
        request_generation: int,
        setup_interrupt: asyncio.Event,
    ) -> bool:
        """Write the first target only while its request is still current."""
        async with self._operation_lock:
            if self._move_setup_is_stale(request_generation, setup_interrupt):
                return False
            client = await self._async_client()
            if self._move_setup_is_stale(request_generation, setup_interrupt):
                return False

            await self._write_with_client(client, MOVE_CHAR_UUID, payload)
            if not self._move_setup_is_stale(request_generation, setup_interrupt):
                return True

            self._move_restart_required = True
            self._move_restart_handshake_required = True
            await self._write_with_client(client, CTRL_CHAR_UUID, command_stop())
            await asyncio.sleep(0.1)
            await self._write_with_client(client, MOVE_CHAR_UUID, command_heartbeat())
            self._move_restart_handshake_required = False
            self._set_stopped()
            return False

    async def _async_wait_for_move_restart(
        self, setup_interrupt: asyncio.Event
    ) -> bool:
        """Wait for the controller restart delay or an interrupt."""
        delay_task = asyncio.create_task(asyncio.sleep(MOVE_RESTART_DELAY))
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

    def _invalidate_move_requests(self) -> None:
        """Invalidate queued target requests and interrupt active setup."""
        self._move_request_generation += 1
        self._interrupt_move_setup()

    def _interrupt_move_setup(self) -> None:
        """Wake an active target setup so a newer command can take over."""
        if self._move_setup_interrupt is not None:
            self._move_setup_interrupt.set()

    def _move_setup_is_stale(
        self,
        request_generation: int,
        setup_interrupt: asyncio.Event,
    ) -> bool:
        """Return whether a target setup was superseded or interrupted."""
        return (
            request_generation != self._move_request_generation
            or setup_interrupt.is_set()
        )

    def _cancel_move_task(self) -> None:
        if self._move_task and not self._move_task.done():
            self._move_task.cancel()
        self._move_task = None

    def _is_move_task_active(self) -> bool:
        return bool(self._move_task and not self._move_task.done())

    def _clamp_target_height(self, height_cm: float) -> float:
        """Clamp a display target height to the calibrated desk travel range."""
        return min(
            max(height_cm, target_min_height_cm(self._height_base_cm)),
            target_max_height_cm(self._height_base_cm),
        )

    def _set_height_base(self, base_height_cm: float) -> None:
        """Set the calibrated raw-height base and refresh derived display values."""
        self._height_base_cm = round(base_height_cm, 2)
        self.data.height_base_cm = self._height_base_cm
        self._refresh_preset_heights()

    def _refresh_preset_heights(self) -> None:
        """Refresh displayed preset heights from stored raw preset values."""
        for slot, raw_height in enumerate(self.data.preset_raw_heights):
            if raw_height is not None:
                self.data.preset_heights[slot] = round(
                    raw_to_cm(raw_height, self._height_base_cm), 1
                )

    @callback
    def _disconnected_callback(self, client: BleakClient) -> None:
        """Handle an unexpected BLE disconnect for the current client."""
        if self._client is not client:
            return
        self._client = None
        if (
            self.data.connected
            and not self._released
            and self._connection_lost_callback
        ):
            self._connection_lost_callback()
        self.data.connected = False
        self._cancel_move_task()
        self._cancel_status_resync()
        self._publish()

    @callback
    def _status_callback(self, _sender: Any, data: bytearray) -> None:
        try:
            self._handle_status(bytes(data), notification=True)
        except ValueError:
            self._log_malformed_notification()

    @callback
    def _config_callback(self, _sender: Any, data: bytearray) -> None:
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
            self.data.height_cm = raw_to_cm(raw_height, self._height_base_cm)
            if not self.data.moving and not self._is_move_task_active():
                self.data.target_height_cm = round(self.data.height_cm, 1)
        if notification.preset_slot is not None and 0 <= notification.preset_slot <= 3:
            self.data.preset_raw_heights[notification.preset_slot] = (
                notification.preset_raw
            )
            if notification.preset_raw is None:
                self.data.preset_heights[notification.preset_slot] = None
            else:
                self.data.preset_heights[notification.preset_slot] = round(
                    raw_to_cm(notification.preset_raw, self._height_base_cm),
                    1,
                )
        if notification.keylock_enabled is not None:
            self.data.keylock_enabled = notification.keylock_enabled
        if notification.keylock_mode is not None and notification.keylock_mode != 0:
            self.data.keylock_mode = notification.keylock_mode
        if (
            notification.keylock_timeout is not None
            and notification.keylock_timeout != 0
        ):
            self.data.keylock_timeout = notification.keylock_timeout
        if notification.one_touch_enabled is not None:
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
        self, payload: bytes | bytearray, notifications_before_read: int
    ) -> None:
        if self._status_notification_count == notifications_before_read:
            self._handle_status(bytes(payload))

    def _handle_status(self, payload: bytes, *, notification: bool = False) -> None:
        status = decode_status_notification(payload, self._height_base_cm)
        if notification:
            self._status_notification_count += 1
        self.data.height_cm = status.height_cm
        self.data.raw_height = status.raw_height
        self.data.height_base_cm = self._height_base_cm
        self.data.speed = status.speed
        self.data.moving = status.moving
        self.data.direction = status.direction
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
            self._cancel_move_task()
            self.data.target_height_cm = round(status.height_cm, 1)
        if not status.moving and not self._is_move_task_active():
            self.data.target_height_cm = round(status.height_cm, 1)
        self._reschedule_status_resync()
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
        async with self._operation_lock:
            if not self.data.moving or self._is_move_task_active():
                return
            client = self._client
            if client is None or not client.is_connected:
                return
            notifications_before_read = self._status_notification_count
            try:
                async with asyncio.timeout(STATUS_RESYNC_READ_TIMEOUT):
                    status = await client.read_gatt_char(STATUS_CHAR_UUID)
            except (BleakError, TimeoutError):
                _LOGGER.debug("LINAK DPI1C status resync read failed")
                return
            if self._is_move_task_active():
                return
            try:
                self._handle_status_read(status, notifications_before_read)
            except ValueError:
                self._log_malformed_notification()

    def _publish(self) -> None:
        if self._data_callback:
            self._data_callback(self.data)
