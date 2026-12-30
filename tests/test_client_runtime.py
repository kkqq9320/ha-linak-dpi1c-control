import asyncio
import importlib
import sys
import unittest
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch


def _install_home_assistant_stubs() -> None:
    """Install the small import surface needed by the client runtime tests."""
    bleak = ModuleType("bleak")

    class BleakClient:
        pass

    bleak.BleakClient = BleakClient
    bleak_exc = ModuleType("bleak.exc")

    class BleakError(Exception):
        pass

    bleak_exc.BleakError = BleakError

    connector = ModuleType("bleak_retry_connector")

    async def establish_connection(*args, **kwargs):
        raise AssertionError("Unexpected real connection attempt")

    connector.establish_connection = establish_connection

    homeassistant = ModuleType("homeassistant")
    components = ModuleType("homeassistant.components")
    bluetooth = ModuleType("homeassistant.components.bluetooth")
    components.bluetooth = bluetooth
    config_entries = ModuleType("homeassistant.config_entries")
    config_entries.ConfigEntry = object
    core = ModuleType("homeassistant.core")
    core.HomeAssistant = object
    core.callback = lambda function: function
    const = ModuleType("homeassistant.const")
    exceptions = ModuleType("homeassistant.exceptions")

    class HomeAssistantError(Exception):
        pass

    class ConfigEntryNotReady(HomeAssistantError):
        pass

    exceptions.HomeAssistantError = HomeAssistantError
    exceptions.ConfigEntryNotReady = ConfigEntryNotReady
    helpers = ModuleType("homeassistant.helpers")
    update_coordinator = ModuleType("homeassistant.helpers.update_coordinator")

    class DataUpdateCoordinator:
        def __class_getitem__(cls, _item):
            return cls

        def __init__(
            self, hass, logger, *, config_entry=None, name=None, update_interval=None
        ):
            self.hass = hass
            self.logger = logger
            self.config_entry = config_entry
            self.name = name
            self.update_interval = update_interval
            self.data = None
            self._base_shutdown_complete = False
            if config_entry is not None:
                config_entry.async_on_unload(self.async_shutdown)

        async def async_shutdown(self) -> None:
            self._base_shutdown_complete = True

        def async_set_updated_data(self, data) -> None:
            self.data = data

    class UpdateFailed(Exception):
        pass

    update_coordinator.DataUpdateCoordinator = DataUpdateCoordinator
    update_coordinator.UpdateFailed = UpdateFailed
    helpers.update_coordinator = update_coordinator

    class Platform(StrEnum):
        BINARY_SENSOR = "binary_sensor"
        BUTTON = "button"
        EVENT = "event"
        NUMBER = "number"
        SELECT = "select"
        SENSOR = "sensor"
        SWITCH = "switch"
        TEXT = "text"

    const.Platform = Platform
    homeassistant.components = components
    homeassistant.config_entries = config_entries
    homeassistant.exceptions = exceptions
    homeassistant.helpers = helpers

    sys.modules.update(
        {
            "bleak": bleak,
            "bleak.exc": bleak_exc,
            "bleak_retry_connector": connector,
            "homeassistant": homeassistant,
            "homeassistant.components": components,
            "homeassistant.components.bluetooth": bluetooth,
            "homeassistant.config_entries": config_entries,
            "homeassistant.core": core,
            "homeassistant.const": const,
            "homeassistant.exceptions": exceptions,
            "homeassistant.helpers": helpers,
            "homeassistant.helpers.update_coordinator": update_coordinator,
        }
    )


_install_home_assistant_stubs()
client_module = importlib.import_module("custom_components.linak_dpi1c.client")
integration_module = importlib.import_module("custom_components.linak_dpi1c")
protocol_module = importlib.import_module("custom_components.linak_dpi1c.protocol")
coordinator_module = importlib.import_module(
    "custom_components.linak_dpi1c.coordinator"
)

ConfigEntryNotReady = sys.modules["homeassistant.exceptions"].ConfigEntryNotReady
HomeAssistantError = sys.modules["homeassistant.exceptions"].HomeAssistantError

SENSITIVE_DIAGNOSTIC_CANARY = "secret-proxy-name [2001:db8::1] /org/bluez/hci0"


class _FakeHass:
    @property
    def loop(self):
        return asyncio.get_running_loop()

    def async_create_task(self, coroutine):
        return asyncio.create_task(coroutine)


class _TaskRecordingHass(_FakeHass):
    def __init__(self) -> None:
        self.tasks = []

    def async_create_task(self, coroutine):
        task = super().async_create_task(coroutine)
        self.tasks.append(task)
        return task


class _FakeEntry:
    def __init__(self) -> None:
        self.data = {
            "address": "02:00:00:00:AA:01",
            "device_name": "Desk",
        }
        self.runtime_data = None
        self.unload_callbacks = []

    def async_on_unload(self, callback):
        self.unload_callbacks.append(callback)
        return callback


def _fake_ble_client():
    return SimpleNamespace(
        is_connected=True,
        services=SimpleNamespace(get_characteristic=lambda _uuid: None),
        start_notify=AsyncMock(),
        write_gatt_char=AsyncMock(),
        disconnect=AsyncMock(),
    )


def _status(raw, direction):
    speed = (direction * 16).to_bytes(2, "little", signed=True)
    return bytearray(raw.to_bytes(2, "little") + speed)


class _DiagnosticBle:
    """Separate the optional characteristic from mandatory desk traffic."""

    def __init__(self):
        self.is_connected = True
        self.services = Mock()
        self.services.get_characteristic.return_value = SimpleNamespace(
            properties=["notify", "read"]
        )
        self.callbacks = {}
        self.subscriptions = []
        self.status_read = AsyncMock(return_value=_status(2000, 0))
        self.error_notify = AsyncMock()
        self.error_read = AsyncMock(return_value=bytearray())
        self.write_gatt_char = AsyncMock()
        self.disconnect = AsyncMock()

    async def start_notify(self, uuid, callback):
        self.callbacks[uuid] = callback
        self.subscriptions.append(uuid)
        if uuid == protocol_module.ERROR_CHAR_UUID:
            await self.error_notify()

    async def read_gatt_char(self, uuid):
        if uuid == protocol_module.ERROR_CHAR_UUID:
            return await self.error_read()
        if uuid == protocol_module.STATUS_CHAR_UUID:
            return await self.status_read()
        raise AssertionError("Unexpected read")

    def status(self, raw, direction):
        self.callbacks[protocol_module.STATUS_CHAR_UUID](None, _status(raw, direction))

    def error(self, value):
        self.callbacks[protocol_module.ERROR_CHAR_UUID](None, bytearray([value]))


class DeskDiagnosticsRuntimeTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ble = _DiagnosticBle()
        self.client = client_module.LinakDpi1cClient(_FakeHass(), "test", "Desk")
        self.client._async_ble_device = AsyncMock(return_value=object())
        self.connect = self.enterContext(
            patch.object(client_module, "establish_connection", return_value=self.ble)
        )
        self.addAsyncCleanup(self.client.async_disconnect)

    def _listen(self):
        self.signals = []
        self.rollbacks = []
        obs = self.client.observations
        obs.subscribe(
            "unparsed_signal", lambda e: self.signals.append(e.attributes["hex_value"])
        )
        obs.subscribe("suspected_rollback", self.rollbacks.append)
        obs.mark_ready()

    def _receipts(self):
        events = []
        self.client.observations.subscribe("bluetooth_receipt", events.append)
        self._listen()
        return events

    async def test_receipt_read_order(self):
        events = self._receipts()
        at = datetime(2025, 1, 1, microsecond=123456, tzinfo=UTC)
        self.client.observations.utcnow = lambda: at
        ble = self.ble
        await self.client.async_refresh()
        notify = ble.callbacks[protocol_module.STATUS_CHAR_UUID]
        duplicate = _status(1800, 1)
        notify(None, duplicate)
        notify(None, duplicate)
        duplicate.clear()
        expected = [
            ("refresh", "applied", _status(2000, 0), at),
            ("notification", "applied", _status(1800, 1), at),
            ("notification", "applied", _status(1800, 1), at),
        ]
        data = self.client.data
        for source, read in (
            ("refresh", self.client.async_refresh),
            ("resync", self.client._async_resync_status),
        ):
            for incoming in (None, _status(2200, -1), bytearray([255])):
                with self.subTest(source=source, incoming=incoming):
                    reply = _status(2100, 1)

                    async def during_read(incoming=incoming, reply=reply):
                        nonlocal at
                        at += timedelta(seconds=1)
                        if incoming is not None:
                            notify(None, incoming)
                            outcome = "applied" if len(incoming) == 4 else "invalid"
                            expected.append(("notification", outcome, incoming, at))
                        at += timedelta(microseconds=1)
                        return reply

                    ble.status_read.side_effect = during_read
                    await read()
                    newer = incoming is not None and len(incoming) == 4
                    outcome = "superseded" if newer else "applied"
                    expected.append((source, outcome, reply.copy(), at))
                    reply.clear()
                    self.assertEqual(data.height_cm, 82 if newer else 81)
                    self.assertEqual(
                        data.speed,
                        (-1 if newer else 1) * protocol_module.SPEED_SCALE_MM_S,
                    )
        ble.status_read.side_effect = TimeoutError
        with self.assertRaisesRegex(client_module.LinakDpi1cError, "Failed to read"):
            await self.client.async_refresh()
        await self.client._async_resync_status()
        self.assertEqual(len(events), len(expected))
        for i, (event, (source, result, packet, observed)) in enumerate(
            zip(events, expected), 1
        ):
            self.assertEqual((event.event_type, event.observed_at), (source, observed))
            self.assertEqual(
                event.attributes,
                {
                    "sequence": i,
                    "connection": 1,
                    "height_base_cm": 60.0,
                    "length": len(packet),
                    "hex_value": packet.hex().upper(),
                    "result": result,
                },
            )

    async def test_receipt_read_order_move_waits_and_active_move_skips(self):
        events = self._receipts()
        await self.client.async_refresh()
        self.ble.status(2000, 1)
        started, resume = asyncio.Event(), asyncio.Event()

        async def delayed():
            started.set()
            await resume.wait()
            return _status(2100, 1)

        self.ble.status_read.side_effect = delayed
        read = asyncio.create_task(self.client._async_resync_status())
        await asyncio.wait_for(started.wait(), 1)
        move = asyncio.create_task(self.client.async_move_to_height(90))
        await asyncio.sleep(0)
        self.assertFalse(move.done())
        self.assertIsNone(self.client._move_task)
        resume.set()
        await asyncio.gather(read, move)
        self.assertEqual(self.client.data.height_cm, 81)
        self.assertIsNotNone(self.client._move_task)
        await self.client._async_cancel_move_task()

        async def moving():
            self.client._move_task = asyncio.create_task(asyncio.sleep(10))
            return bytearray([255])

        self.ble.status_read.side_effect = moving
        with self.assertNoLogs(client_module.__name__, level="WARNING"):
            await self.client._async_resync_status()
        self.assertEqual(self.client.data.height_cm, 81)
        self.assertEqual(self.client.data.speed, protocol_module.SPEED_SCALE_MM_S)
        self.assertEqual(
            [
                (e.event_type, e.attributes["result"], e.attributes["hex_value"])
                for e in events[-2:]
            ],
            [("resync", "applied", "34081000"), ("resync", "moving", "FF")],
        )

    async def test_receipt_read_order_after_disconnect(self):
        events = self._receipts()
        ble = self.ble

        async def late():
            self.connect.await_args.kwargs["disconnected_callback"](ble)
            return _status(2300, -1)

        for refresh, fail_write, writes in (
            (False, False, 0),
            (True, False, 8),
            (True, True, 1),
        ):
            ble.status_read.side_effect = None
            await self.client.async_refresh()
            ble.status(1900, 1)
            count = len(events)
            ble.status_read.side_effect = late
            ble.write_gatt_char.reset_mock()
            if fail_write:
                ble.write_gatt_char.side_effect = client_module.BleakError()
                with self.assertRaisesRegex(
                    client_module.LinakDpi1cError, "Failed to write"
                ):
                    await self.client.async_refresh()
            elif refresh:
                await self.client.async_refresh()
            else:
                await self.client._async_resync_status()
            self.assertFalse(self.client.data.connected)
            self.assertEqual(self.client.data.height_cm, 83)
            self.assertEqual(self.client.data.speed, -protocol_module.SPEED_SCALE_MM_S)
            self.assertEqual(ble.write_gatt_char.await_count, writes)
            self.assertEqual(len(events), count)
        self.assertEqual(
            [e.attributes["connection"] for e in events], [1, 1, 2, 2, 3, 3]
        )

    async def test_receipt_config_filter(self):
        events = self._receipts()
        await self.client.async_refresh()
        config = self.ble.callbacks[protocol_module.CONFIG_CHAR_UUID]
        data = self.client.data
        with self.assertLogs(client_module.__name__, level="WARNING") as logs:
            for packet in (
                b"\x01\x05ALPHA",
                bytes.fromhex("010401010A8F"),
                bytes([1, 11, 1]) + bytes(10),
                bytes.fromhex("0105FF00001200"),
                bytes.fromhex("010301FFFF"),
                bytes.fromhex("0105030000D007"),
            ):
                config(None, bytearray(packet))
        self.assertEqual(len(logs.output), 1)
        self.assertEqual(data.name, "ALPHA")
        self.assertEqual(data.preset_heights[3], 80)
        self.assertEqual(data.height_cm, 80)
        config(None, bytearray.fromhex("0103016419"))
        self.assertEqual(data.height_cm, 85)
        self.assertEqual(data.preset_heights[3], 85)
        self.ble.status(2100, 0)
        config(None, bytearray.fromhex("0103010100"))
        self.assertIsNone(data.preset_heights[1])
        self.assertEqual(data.height_cm, 86)
        await self.client.async_save_preset(0)
        await self.client.async_set_measured_height(87)
        await self.client.async_apply_measured_height()
        self.assertEqual(data.height_base_cm, 66)
        self.assertEqual(
            [e.event_type for e in events],
            [
                "refresh",
                "preset",
                "calibration",
                "notification",
                "preset",
            ],
        )
        self.assertEqual(events[0].attributes["height_base_cm"], 60)
        self.assertEqual(events[3].attributes["height_base_cm"], 65)
        self.assertEqual(events[3].attributes["hex_value"], "34080000")
        for index, fields in (
            (1, {"preset_slot": 4}),
            (2, {"height_base_cm": 65}),
            (4, {"preset_slot": 2}),
        ):
            self.assertEqual(
                events[index].attributes,
                {"sequence": index + 1, "connection": 1, **fields},
            )

    async def test_receipt_failures_payloads(self):
        events = self._receipts()
        await self.client.async_refresh()
        notify = self.ble.callbacks[protocol_module.STATUS_CHAR_UUID]
        packets = [
            b"",
            b"a",
            b"ab",
            b"abc",
            bytes.fromhex("FFFF0000"),
            _status(6600, 0),
            _status(2001, 1) + b"extra",
            _status(2002, 1) + bytes(508),
            _status(2003, 1) + bytes(509),
        ]
        with self.assertLogs(client_module.__name__, level="WARNING") as logs:
            for packet in packets:
                notify(None, bytearray(packet))
            self.ble.status_read.return_value = bytearray.fromhex("DEAD")
            with self.assertRaisesRegex(
                client_module.LinakDpi1cError, "invalid status"
            ):
                await self.client.async_refresh()
            await self.client._async_resync_status()
        self.assertEqual(len(logs.output), 1)
        self.assertNotIn("DEAD", str(logs.output))
        self.assertAlmostEqual(self.client.data.height_cm, 80.03)
        self.assertEqual(self.client.data.speed, protocol_module.SPEED_SCALE_MM_S)
        self.assertEqual(
            [e.event_type for e in events[1:]],
            ["notification"] * 9 + ["refresh", "resync"],
        )
        self.assertEqual(
            [e.attributes["result"] for e in events[1:]],
            ["invalid"] * 4
            + ["applied", "invalid"]
            + ["applied"] * 3
            + ["invalid"] * 2,
        )
        for e, packet in zip(
            events[1:], packets + [bytes.fromhex("DEAD")] * 2, strict=True
        ):
            self.assertEqual(e.attributes["length"], len(packet))
            if len(packet) > 512:
                self.assertTrue(e.attributes["omitted"])
                self.assertNotIn("hex_value", e.attributes)
            else:
                self.assertEqual(e.attributes["hex_value"], packet.hex().upper())
                self.assertNotIn("omitted", e.attributes)

    async def test_receipt_failures_do_not_change_control(self):
        obs = self.client.observations
        broken = Mock(side_effect=RuntimeError("DEADBEEF"))
        obs.subscribe("bluetooth_receipt", broken)
        events = self._receipts()
        with self.assertLogs("custom_components.linak_dpi1c", level="WARNING") as logs:
            await self.client.async_refresh()
            await asyncio.sleep(0)
            with patch.object(obs, "utcnow", broken):
                self.ble.status(2010, 1)
                self.assertAlmostEqual(self.client.data.height_cm, 80.1)
            with patch("custom_components.linak_dpi1c.observations.DeskEvent", broken):
                self.ble.status(2200, 1)
                self.assertEqual(self.client.data.height_cm, 82)
            self.ble.status(2150, -1)
            self.ble.status(1800, 0)
            with patch.object(obs, "emit", broken):
                self.ble.status_read.return_value = bytearray.fromhex("DEAD")
                with self.assertRaisesRegex(
                    client_module.LinakDpi1cError, "invalid status"
                ):
                    await self.client.async_refresh()
                self.ble.callbacks[protocol_module.CONFIG_CHAR_UUID](
                    None, bytearray.fromhex("010301D417")
                )
            self.ble.write_gatt_char.reset_mock()
            await self.client.async_stop()
        self.assertEqual(len(logs.output), 1)
        self.assertNotIn("DEADBEEF", str(logs.output))
        self.assertEqual(len(self.rollbacks), 1)
        self.assertEqual(self.client.data.height_cm, 79)
        self.assertEqual(len(events), 3)
        self.assertEqual(
            [call.args for call in self.ble.write_gatt_char.await_args_list],
            [
                (protocol_module.CTRL_CHAR_UUID, protocol_module.command_stop()),
                (
                    protocol_module.MOVE_CHAR_UUID,
                    protocol_module.command_target_height(79, 61),
                ),
                (protocol_module.MOVE_CHAR_UUID, protocol_module.command_heartbeat()),
            ],
        )

    async def test_receipt_startup_reused_transport(self):
        events = self._receipts()
        await self.client.async_refresh()
        stale = self.ble.callbacks.copy()
        await self.client.async_release_connection()
        await self.client.async_resume_connection()
        stale[protocol_module.STATUS_CHAR_UUID](None, _status(1234, 1))
        stale[protocol_module.CONFIG_CHAR_UUID](None, bytearray.fromhex("0103016419"))
        self.ble.status(2010, 0)
        self.assertEqual([e.attributes["connection"] for e in events], [1, 2, 2])
        self.assertEqual([e.attributes["sequence"] for e in events], [1, 2, 3])
        self.assertEqual(self.client.data.height_base_cm, 60)

        async def replaced_during_read():
            self.connect.await_args.kwargs["disconnected_callback"](self.ble)
            await self.client._async_client(refreshing=True)
            return _status(2300, 0)

        self.ble.status_read.side_effect = replaced_during_read
        await self.client.async_refresh()
        self.assertEqual(self.client.data.height_cm, 83)
        self.ble.status(2000, 0)
        self.assertEqual([e.attributes["connection"] for e in events], [1, 2, 2, 3])
        self.assertEqual(events[-1].attributes["hex_value"], "D0070000")

    async def test_optional_feed_lifetime(self):
        ble = self.ble
        status_started, resume_status = asyncio.Event(), asyncio.Event()

        async def delayed_status():
            status_started.set()
            await resume_status.wait()
            return _status(2000, 0)

        ble.status_read.side_effect = delayed_status
        refresh = asyncio.create_task(self.client.async_refresh())
        await asyncio.wait_for(status_started.wait(), 0.5)
        self.assertEqual(
            ble.subscriptions,
            [protocol_module.STATUS_CHAR_UUID, protocol_module.CONFIG_CHAR_UUID],
        )
        resume_status.set()
        await asyncio.wait_for(refresh, 0.5)
        await asyncio.sleep(0)
        ble.error_notify.assert_awaited_once()
        ble.error_read.assert_awaited_once()
        self._listen()
        ble.error(1)
        await self.client.async_refresh()
        await asyncio.sleep(0)
        ble.error_notify.assert_awaited_once()
        ble.error_read.assert_awaited_once()

        # Even callbacks retained by a reused transport belong to its old session.
        stale = ble.callbacks.copy()
        lost = self.connect.await_args.kwargs["disconnected_callback"]
        await self.client.async_release_connection()
        self.assertEqual(self.client.observations.reception, "pending")
        await self.client.async_resume_connection()
        await asyncio.sleep(0)
        lost(ble)
        stale[protocol_module.STATUS_CHAR_UUID](None, _status(2100, 1))
        stale[protocol_module.CONFIG_CHAR_UUID](None, bytearray.fromhex("0103016419"))
        stale[protocol_module.ERROR_CHAR_UUID](None, bytearray([2]))
        self.assertEqual(self.client.data.height_cm, 80.0)
        self.assertTrue(self.client.connected)
        self.assertEqual(ble.error_notify.await_count, 2)
        self.assertEqual(ble.error_read.await_count, 2)
        ble.error(3)
        await self.client.async_disconnect()
        ble.error(4)
        self.assertEqual(self.signals, ["01", "03"])

    async def test_failed_first_refresh_does_not_start_optional_work(self):
        self.ble.status_read.side_effect = client_module.BleakError("unavailable")
        with self.assertRaises(client_module.LinakDpi1cError):
            await self.client.async_refresh()
        await asyncio.sleep(0)
        self.ble.error_notify.assert_not_awaited()
        self.ble.error_read.assert_not_awaited()
        self.ble.status_read.side_effect = None
        await self.client.async_refresh()
        await asyncio.sleep(0)
        self.ble.error_notify.assert_awaited_once()

    async def test_disconnect_during_rediscovery_still_marks_desk_offline(self):
        await self.client.async_refresh()
        await asyncio.sleep(0)
        lost = self.connect.await_args.kwargs["disconnected_callback"]
        self.ble.is_connected = False

        async def discover():
            lost(self.ble)
            return None

        self.client._async_ble_device.side_effect = discover
        with self.assertRaises(client_module.LinakDpi1cError):
            await self.client.async_refresh()
        self.assertFalse(self.client.data.connected)
        self.assertEqual(self.client.observations.reception, "pending")

    async def test_optional_failures_are_independent(self):
        self._listen()
        ble = self.ble
        characteristic = ble.services.get_characteristic.return_value
        ble.services.get_characteristic.return_value = None
        await self.client.async_refresh()
        await asyncio.sleep(0)
        self.assertEqual(self.client.observations.reception, "unsupported")
        ble.error_notify.assert_not_awaited()
        ble.error_read.assert_not_awaited()
        await self.client.async_disconnect()

        ble.services.get_characteristic.return_value = characteristic
        ble.error_notify.side_effect = client_module.BleakError(
            SENSITIVE_DIAGNOSTIC_CANARY
        )
        ble.error_read.return_value = bytearray([5])
        await self.client.async_refresh()
        await asyncio.sleep(0)
        self.assertEqual(self.client.observations.reception, "failed")
        self.assertEqual(self.signals, ["05"])
        await self.client.async_disconnect()

        ble.error_notify.side_effect = None
        ble.error_read.side_effect = TimeoutError(SENSITIVE_DIAGNOSTIC_CANARY)
        await self.client.async_refresh()
        await asyncio.sleep(0)
        ble.error(6)
        self.assertEqual(self.client.observations.reception, "receiving")
        self.assertEqual(self.signals, ["05", "06"])

    async def test_optional_timeouts_are_separate_and_not_retried(self):
        feed = importlib.import_module("custom_components.linak_dpi1c.error_feed")
        self.assertEqual(feed.ERROR_IO_TIMEOUT, 2.0)
        subscribed, read = asyncio.Event(), asyncio.Event()

        async def hang(cancelled):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        async def subscribe():
            await hang(subscribed)

        async def snapshot():
            await hang(read)

        self.ble.error_notify.side_effect = subscribe
        self.ble.error_read.side_effect = snapshot
        with patch.object(feed, "ERROR_IO_TIMEOUT", 0.01):
            await self.client.async_refresh()
            await asyncio.wait_for(subscribed.wait(), 0.5)
            await asyncio.wait_for(read.wait(), 0.5)
            await self.client.async_refresh()
            await asyncio.sleep(0)
        self.ble.error_notify.assert_awaited_once()
        self.ble.error_read.assert_awaited_once()
        self.assertEqual(self.client.observations.reception, "failed")

    async def test_release_during_subscription_discards_late_success(self):
        self._listen()
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def delayed_subscribe():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()

        self.ble.error_notify.side_effect = delayed_subscribe
        await asyncio.wait_for(self.client.async_refresh(), 0.5)
        await asyncio.wait_for(started.wait(), 0.5)
        await asyncio.wait_for(self.client.async_release_connection(), 0.5)
        await asyncio.wait_for(cancelled.wait(), 0.5)
        self.ble.error(13)
        self.ble.error_read.assert_not_awaited()
        self.assertEqual(self.signals, [])
        self.assertEqual(self.client.observations.reception, "pending")

    async def test_stop_does_not_wait_for_subscription_or_read(self):
        self._listen()
        for operation, expected in (
            (self.ble.error_notify, ["08", "07"]),
            (self.ble.error_read, ["08"]),
        ):
            with self.subTest(operation=operation):
                self.signals.clear()
                started, resume = asyncio.Event(), asyncio.Event()
                stopped = asyncio.Event()

                async def blocked():
                    started.set()
                    await resume.wait()
                    return bytearray([7])

                async def write(uuid, payload, **kwargs):
                    if uuid == protocol_module.CTRL_CHAR_UUID:
                        stopped.set()

                operation.side_effect = blocked
                self.ble.error_read.return_value = bytearray([7])
                self.ble.write_gatt_char.side_effect = write
                await asyncio.wait_for(self.client.async_refresh(), 0.5)
                await asyncio.wait_for(started.wait(), 0.5)
                self.ble.error(8)
                stop = asyncio.create_task(self.client.async_stop())
                await asyncio.wait_for(stopped.wait(), 0.5)
                self.assertFalse(resume.is_set())
                await asyncio.wait_for(stop, 0.5)
                resume.set()
                await asyncio.sleep(0)
                operation.side_effect = None
                await self.client.async_disconnect()
                self.assertEqual(self.signals, expected)

    async def test_motion_during_subscription_defers_only_the_read(self):
        self._listen()
        started, resume = asyncio.Event(), asyncio.Event()

        async def blocked():
            started.set()
            await resume.wait()

        self.ble.error_notify.side_effect = blocked
        self.ble.error_read.return_value = bytearray([2])
        await asyncio.wait_for(self.client.async_refresh(), 0.5)
        await asyncio.wait_for(started.wait(), 0.5)
        self.ble.error(1)
        self.ble.status(2100, 1)
        resume.set()
        await asyncio.sleep(0)
        self.ble.error_read.assert_not_awaited()
        self.assertEqual(self.signals, ["01"])
        self.ble.status(2200, 0)
        await asyncio.sleep(0)
        self.ble.error_notify.assert_awaited_once()
        self.ble.error_read.assert_awaited_once()
        self.assertEqual(self.signals, ["01", "02"])

    async def test_notification_during_read_prevents_stale_clear(self):
        def decode(payload):
            if payload == b"clear":
                return protocol_module.ErrorReport("clear")
            return protocol_module.ErrorReport("current", "E02")

        async def snapshot():
            self.ble.error(1)
            return bytearray(b"clear")

        self.client.observations = client_module.DeskObservations(decoder=decode)
        self.ble.error_read.side_effect = snapshot
        await self.client.async_refresh()
        await asyncio.sleep(0)
        self.ble.error_read.assert_awaited_once()
        self.assertEqual(self.client.observations.current_error, "E02")

    async def test_disconnect_during_read_invalidates_late_results(self):
        self._listen()
        started, cancelled = asyncio.Event(), asyncio.Event()

        async def late_read():
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                return bytearray([9])

        self.ble.error_read.side_effect = late_read
        await asyncio.wait_for(self.client.async_refresh(), 0.5)
        await asyncio.wait_for(started.wait(), 0.5)
        self.connect.await_args.kwargs["disconnected_callback"](self.ble)
        await asyncio.wait_for(cancelled.wait(), 0.5)
        self.ble.error(10)
        self.assertEqual(self.signals, [])
        self.assertEqual(self.client.observations.reception, "pending")

    async def test_command_reconnect_waits_for_control_to_finish(self):
        stopping = asyncio.Event()

        async def write(uuid, payload, **kwargs):
            if uuid == protocol_module.CTRL_CHAR_UUID:
                stopping.set()

        self.ble.write_gatt_char.side_effect = write
        await self.client.async_move_to_height(95)
        await asyncio.sleep(0)
        self.ble.status_read.assert_not_awaited()
        self.ble.error_notify.assert_not_awaited()
        stop = asyncio.create_task(self.client.async_stop())
        await asyncio.wait_for(stopping.wait(), 0.5)
        self.ble.error_notify.assert_not_awaited()
        await stop
        await asyncio.sleep(0)
        self.ble.error_notify.assert_awaited_once()
        self.ble.error_read.assert_awaited_once()
        await self.client.async_refresh()
        await asyncio.sleep(0)
        self.ble.error_notify.assert_awaited_once()
        self.ble.error_read.assert_awaited_once()

    async def test_live_status_only(self):
        now = 0
        self.client.observations = client_module.DeskObservations(now_ms=lambda: now)
        self._listen()
        ble = self.ble
        await self.client.async_refresh()
        await asyncio.sleep(0)
        ble.status_read.return_value = _status(2000, 1)
        await self.client.async_refresh()
        ble.write_gatt_char.reset_mock()

        def reverse():
            nonlocal now
            ble.status(2200, 1)
            ble.status(2150, -1)
            ble.status(1800, 0)
            now += 1000  # Keep successive movement scenarios independent.

        reverse()
        self.assertFalse(self.rollbacks)
        ble.status(2000, 1)
        calibrate = ble.callbacks[protocol_module.CONFIG_CHAR_UUID]
        calibrate(None, bytearray.fromhex("0103016419"))
        ble.error(11)
        reverse()
        self.assertFalse(self.rollbacks)
        ble.status(2000, 1)
        with self.assertLogs(client_module.__name__, level="WARNING"):
            ble.callbacks[protocol_module.STATUS_CHAR_UUID](None, bytearray([0]))
        ble.error(12)
        reverse()
        self.assertFalse(self.rollbacks)
        self.assertEqual(self.signals, ["0B", "0C"])
        ble.status(2000, 1)
        calibrate(None, bytearray.fromhex("0103016419"))  # Unchanged.
        reverse()
        self.assertEqual(len(self.rollbacks), 1)
        self.assertEqual(self.rollbacks[0].attributes["distance_cm"], 4.0)
        ble.write_gatt_char.assert_not_awaited()


def _controlled_restart_sleep():
    real_sleep = asyncio.sleep
    started = asyncio.Event()
    allowed = asyncio.Event()

    async def controlled_sleep(delay: float) -> None:
        if delay == 2.0:
            started.set()
            await allowed.wait()
            return
        await real_sleep(0)

    return controlled_sleep, started, allowed


def _move_payloads(writes):
    return [
        payload
        for characteristic, payload in writes
        if characteristic == client_module.MOVE_CHAR_UUID
    ]


def _move_request(client, height, **kwargs):
    target = client_module.Target("height", height)
    return client_module._Move(
        client_module.Movement(target, client.data.height_base_cm),
        client._move_request_generation,
        **kwargs,
    )


def _active_request(client, height=100):
    move = _move_request(client, height)
    move.bind(client._client, client._connection_generation)
    move.movement.start_target(client_module.monotonic_ns())
    move.registered.set()
    client._active_move = move
    return move


class LinakDpi1cClientRuntimeTest(unittest.IsolatedAsyncioTestCase):
    def _client(self):
        client = client_module.LinakDpi1cClient(
            _FakeHass(),
            "02:00:00:00:AA:01",
            "Desk",
        )
        client.data.height_cm = 80.0
        client.data.speed = 0.0
        client.data.moving = True
        client.data.target_height_cm = 100.0
        client._write_move = AsyncMock()
        client._write_ctrl = AsyncMock()
        client._publish = Mock()
        return client

    def _record_dormant_move_tasks(self, client):
        tasks = []

        def create_dormant_move_task(coroutine):
            coroutine.close()
            task = asyncio.create_task(asyncio.Event().wait())
            tasks.append(task)
            return task

        async def cancel_tasks() -> None:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

        client.hass.async_create_task = create_dormant_move_task
        self.addAsyncCleanup(cancel_tasks)
        return tasks

    async def _run_during_calibration_write(self, client, command):
        client.data.moving = False
        client.data.raw_height = 2000
        calibration_write_started = asyncio.Event()
        allow_calibration_write = asyncio.Event()

        async def write_gatt_char(_characteristic, payload, **_kwargs) -> None:
            if payload == client_module.command_set_current_height(65.0):
                calibration_write_started.set()
                await allow_calibration_write.wait()

        write = AsyncMock(side_effect=write_gatt_char)
        client._client = SimpleNamespace(is_connected=True, write_gatt_char=write)
        await client.async_set_measured_height(85.0)

        apply_calibration = asyncio.create_task(client.async_apply_measured_height())
        await asyncio.wait_for(calibration_write_started.wait(), timeout=0.5)
        overlapping = asyncio.create_task(command)
        await asyncio.sleep(0)
        waited_for_apply = not overlapping.done()
        allow_calibration_write.set()
        await asyncio.gather(apply_calibration, overlapping)
        return waited_for_apply, [call.args for call in write.await_args_list]

    async def _move_across_calibration_change(self, client, move):
        write = AsyncMock()
        client._client = SimpleNamespace(is_connected=True, write_gatt_char=write)
        self._record_dormant_move_tasks(client)
        await client._movement_lock.acquire()
        move_task = asyncio.create_task(move)
        await asyncio.sleep(0)
        client._set_height_base(65.0)
        client._movement_lock.release()
        await move_task
        return _move_payloads(call.args for call in write.await_args_list)

    async def _run_during_restart_delay(self, client, command) -> bool:
        client._client = _fake_ble_client()
        client._client.write_gatt_char.side_effect = self._route_writes(client)
        controlled_sleep, restart_delay_started, allow_restart = (
            _controlled_restart_sleep()
        )
        spawned_move_tasks = self._record_dormant_move_tasks(client)
        _active_request(client)
        client._move_task = asyncio.create_task(asyncio.Event().wait())
        spawned_move_tasks.append(client._move_task)

        with patch.object(client_module.asyncio, "sleep", new=controlled_sleep):
            target_change = asyncio.create_task(client.async_move_to_height(110.0))
            await asyncio.wait_for(restart_delay_started.wait(), timeout=0.5)
            overlapping = asyncio.create_task(command)
            try:
                await asyncio.wait_for(asyncio.shield(overlapping), timeout=0.5)
                interrupted_delay = True
            except TimeoutError:
                interrupted_delay = False
            allow_restart.set()
            await asyncio.gather(target_change, overlapping)

        return interrupted_delay

    def test_move_command_interval_matches_desk_connect_capture(self) -> None:
        self.assertEqual(client_module.MOVE_COMMAND_INTERVAL, 0.05)

    async def test_refresh_does_not_expose_backend_error_details(self) -> None:
        client = self._client()
        client._client = SimpleNamespace(
            is_connected=True,
            read_gatt_char=AsyncMock(
                side_effect=client_module.BleakError(SENSITIVE_DIAGNOSTIC_CANARY)
            ),
        )

        with self.assertRaises(client_module.LinakDpi1cError) as raised:
            await client.async_refresh()

        self.assertEqual(
            "Failed to read desk status over Bluetooth",
            str(raised.exception),
        )
        self.assertNotIn(SENSITIVE_DIAGNOSTIC_CANARY, str(raised.exception))
        self.assertIsNone(raised.exception.__cause__)

    async def test_refresh_rejects_malformed_status_with_generic_error(self) -> None:
        client = self._client()
        client._client = SimpleNamespace(
            is_connected=True,
            read_gatt_char=AsyncMock(return_value=b"\x00"),
        )

        with self.assertRaises(client_module.LinakDpi1cError) as raised:
            await client.async_refresh()

        self.assertEqual(
            "Desk returned an invalid status payload",
            str(raised.exception),
        )
        self.assertIsNone(raised.exception.__cause__)
        client._publish.assert_not_called()

    async def test_refresh_keeps_newer_status_and_reads_configuration(self) -> None:
        async def read_gatt_char(_uuid):
            client._status_callback(None, bytearray.fromhex("da076400"))
            return bytes.fromhex("d0070000")

        client = self._client_with_status_read(AsyncMock(side_effect=read_gatt_char))
        client._client.write_gatt_char = AsyncMock()
        self.addCleanup(client._cancel_status_resync)

        data = await client.async_refresh()

        self.assertEqual(
            (data.height_cm, data.moving, data.direction), (80.1, True, "up")
        )
        self.assertIsNotNone(client._status_resync_handle)
        self.assertEqual(
            [call.args for call in client._client.write_gatt_char.await_args_list],
            [
                (client_module.CONFIG_CHAR_UUID, bytes.fromhex(payload))
                for payload in (
                    "7f2600",
                    "7f8100",
                    "7f3f00",
                    "7f8800",
                    "7f990000",
                    "7f990001",
                    "7f990002",
                    "7f990003",
                )
            ],
        )

    async def test_refresh_uses_valid_reply_after_malformed_notification(self) -> None:
        async def read_gatt_char(_uuid):
            client._status_callback(None, bytearray.fromhex("00"))
            return bytes.fromhex("d0070000")

        client = self._client_with_status_read(AsyncMock(side_effect=read_gatt_char))
        client.data.height_cm = None
        client._client.write_gatt_char = AsyncMock()

        with self.assertLogs(client_module.__name__, level="WARNING"):
            data = await client.async_refresh()

        self.assertEqual(data.height_cm, 80.0)

    async def test_connection_does_not_expose_backend_error_details(self) -> None:
        client = self._client()
        client._async_ble_device = AsyncMock(return_value=object())
        client._async_disconnect_client = AsyncMock()

        with (
            patch.object(
                client_module,
                "establish_connection",
                new=AsyncMock(
                    side_effect=client_module.BleakError(SENSITIVE_DIAGNOSTIC_CANARY)
                ),
            ),
            self.assertRaises(client_module.LinakDpi1cError) as raised,
        ):
            await client._async_client()

        self.assertEqual(
            "Failed to initialize authenticated LINAK DPI1C Bluetooth session",
            str(raised.exception),
        )
        self.assertNotIn(SENSITIVE_DIAGNOSTIC_CANARY, str(raised.exception))
        self.assertIsNone(raised.exception.__cause__)

    async def test_write_does_not_expose_backend_error_details(self) -> None:
        client = self._client()
        bleak_client = SimpleNamespace(
            write_gatt_char=AsyncMock(
                side_effect=client_module.BleakError(SENSITIVE_DIAGNOSTIC_CANARY)
            )
        )

        with self.assertRaises(client_module.LinakDpi1cError) as raised:
            await client._write_with_client(
                bleak_client,
                client_module.CONFIG_CHAR_UUID,
                b"\x00",
            )

        self.assertEqual("Failed to write BLE command", str(raised.exception))
        self.assertNotIn(SENSITIVE_DIAGNOSTIC_CANARY, str(raised.exception))
        self.assertIsNone(raised.exception.__cause__)

    async def test_disconnect_does_not_log_backend_error_details(self) -> None:
        client = self._client()
        client._client = SimpleNamespace(
            disconnect=AsyncMock(
                side_effect=client_module.BleakError(SENSITIVE_DIAGNOSTIC_CANARY)
            )
        )

        with self.assertLogs(client_module._LOGGER, level="DEBUG") as captured:
            await client._async_disconnect_client()

        logs = "\n".join(captured.output)
        self.assertIn("Error while disconnecting LINAK DPI1C", logs)
        self.assertNotIn(SENSITIVE_DIAGNOSTIC_CANARY, logs)
        self.assertNotIn("2001:db8::1", logs)
        self.assertNotIn("/org/bluez/hci0", logs)

    async def test_unavailable_path_does_not_request_or_log_raw_diagnostics(
        self,
    ) -> None:
        client = self._client()
        client._async_ble_device = AsyncMock(return_value=None)
        reachability_diagnostics = Mock(return_value=SENSITIVE_DIAGNOSTIC_CANARY)

        with (
            patch.object(
                client_module,
                "BluetoothReachabilityIntent",
                SimpleNamespace(CONNECTION=object()),
                create=True,
            ),
            patch.object(
                client_module.bluetooth,
                "async_address_reachability_diagnostics",
                reachability_diagnostics,
                create=True,
            ),
            self.assertLogs(client_module._LOGGER, level="DEBUG") as captured,
            self.assertRaises(client_module.LinakDpi1cError),
        ):
            await client._async_client()

        reachability_diagnostics.assert_not_called()
        logs = "\n".join(captured.output)
        self.assertNotIn(SENSITIVE_DIAGNOSTIC_CANARY, logs)
        self.assertNotIn("2001:db8::1", logs)
        self.assertNotIn("/org/bluez/hci0", logs)

    async def test_move_to_height_surfaces_initial_write_failure(self) -> None:
        client = self._client()
        client.data.target_height_cm = 80.0
        client._client = SimpleNamespace(
            is_connected=True,
            write_gatt_char=AsyncMock(
                side_effect=client_module.BleakError(SENSITIVE_DIAGNOSTIC_CANARY)
            ),
        )

        try:
            with self.assertRaisesRegex(
                HomeAssistantError,
                "^Failed to write BLE command$",
            ):
                await client.async_move_to_height(100.0)
        finally:
            await client._async_cancel_move_task()

        self.assertIsNone(client._move_task)
        self.assertEqual(client.data.target_height_cm, 80.0)

    async def test_apply_measured_height_uses_measurement_raw_snapshot(self) -> None:
        client = self._client()
        client.data.moving = False
        client.data.raw_height = 2000
        client._write_config = AsyncMock()

        await client.async_set_measured_height(85.0)
        client.data.raw_height = 3000
        await client.async_apply_measured_height()

        self.assertEqual(client.data.measured_raw_height, 2000)
        client._write_config.assert_awaited_once_with(
            client_module.command_set_current_height(65.0)
        )
        self.assertEqual(client.data.height_base_cm, 65.0)

    async def test_apply_measured_height_preserves_raw_height_precision(self) -> None:
        client = self._client()
        client._write_config = AsyncMock()
        client._status_callback(None, bytearray.fromhex("00050000"))
        await client.async_set_measured_height(72.8)
        client._status_callback(None, bytearray.fromhex("04050000"))

        await client.async_apply_measured_height()

        self.assertEqual(client.data.height_cm, 72.84)
        self.assertEqual(client.data.target_height_cm, 72.8)
        self.assertEqual(client.data.measured_height_cm, 72.8)

    async def test_apply_measured_height_reads_the_calibration_back(self) -> None:
        client = self._client()
        client._client = SimpleNamespace(is_connected=True, write_gatt_char=AsyncMock())
        client._status_callback(None, bytearray.fromhex("d0070000"))
        await client.async_set_measured_height(85.0)

        await client.async_apply_measured_height()

        self.assertEqual(
            [call.args[1] for call in client._client.write_gatt_char.await_args_list],
            [
                client_module.command_set_current_height(65.0),
                client_module.command_current_height_read(),
            ],
        )

        # The desk kept its old calibration.
        client._config_callback(None, bytearray.fromhex("0103017017"))

        self.assertEqual((client.data.height_base_cm, client.data.height_cm), (60, 80))

    async def test_target_waits_for_calibration_base_update(self) -> None:
        client = self._client()
        self._record_dormant_move_tasks(client)

        _, writes = await self._run_during_calibration_write(
            client, client.async_move_to_height(100.0)
        )

        move_payloads = _move_payloads(writes)
        self.assertNotIn(
            client_module.command_target_height(100.0, client_module.BASE_HEIGHT_CM),
            move_payloads,
        )
        self.assertIn(
            client_module.command_target_height(100.0, 65.0),
            move_payloads,
        )

    async def test_new_measurement_waits_for_inflight_calibration_apply(self) -> None:
        client = self._client()

        setter_waited_for_apply, _ = await self._run_during_calibration_write(
            client, client.async_set_measured_height(90.0)
        )

        self.assertTrue(setter_waited_for_apply)
        self.assertEqual(client.data.height_base_cm, 65.0)
        self.assertEqual(client.data.measured_height_cm, 90.0)

    async def test_apply_measured_height_rejects_active_movement(self) -> None:
        client = self._client()
        client.data.moving = False
        client.data.raw_height = 2000
        client._write_config = AsyncMock()
        await client.async_set_measured_height(85.0)
        client.data.moving = True
        client._move_task = asyncio.create_task(asyncio.Event().wait())

        try:
            with self.assertRaisesRegex(HomeAssistantError, "moving"):
                await client.async_apply_measured_height()
        finally:
            await client._async_cancel_move_task()

        client._write_config.assert_not_awaited()

    async def test_same_base_reply_preserves_height_and_saved_preset_raw(self) -> None:
        client = self._client()
        client._write_config = AsyncMock()
        heights = []
        for _ in range(2):
            client._status_callback(None, bytearray.fromhex("04050000"))
            heights.append(client.data.height_cm)
            client._config_callback(None, bytearray.fromhex("0103017017"))
            heights.append(client.data.height_cm)

        await client.async_save_preset(0)

        with self.subTest("current height"):
            self.assertEqual(heights, [72.84] * 4)
        with self.subTest("saved preset"):
            client._write_config.assert_awaited_once_with(
                bytes.fromhex("7f99800001010405")
            )
            self.assertEqual(client.data.preset_raw_heights[0], 1284)
            self.assertEqual(client.data.preset_heights[0], 72.8)

    async def test_save_preset_uses_same_raw_value_for_command_and_cache(self) -> None:
        client = self._client()

        _, writes = await self._run_during_calibration_write(
            client, client.async_save_preset(0)
        )

        save_payload = next(
            payload
            for characteristic, payload in writes
            if characteristic == client_module.CONFIG_CHAR_UUID
            and payload.startswith(bytes.fromhex("7f9980"))
        )
        raw_sent = int.from_bytes(save_payload[-2:], "little")
        self.assertEqual(raw_sent, client.data.preset_raw_heights[0])
        self.assertEqual(
            save_payload,
            client_module.command_save_preset(0, 85.0, 65.0),
        )

    async def test_move_up_resolves_maximum_after_base_change(self) -> None:
        client = self._client()
        client.data.moving = False

        move_payloads = await self._move_across_calibration_change(
            client, client.async_move_up()
        )

        self.assertIn(
            client_module.command_target_height(130.0, 65.0),
            move_payloads,
        )

    async def test_move_to_preset_resolves_height_after_base_change(self) -> None:
        client = self._client()
        client.data.moving = False
        client.data.preset_raw_heights[0] = 2000
        client.data.preset_heights[0] = 80.0

        move_payloads = await self._move_across_calibration_change(
            client, client.async_move_to_preset(0)
        )

        self.assertIn(
            client_module.command_target_height(85.0, 65.0),
            move_payloads,
        )

    @patch.object(client_module, "MOVE_SETTLE_DELAY", 0.0)
    async def test_move_to_preset_waits_for_overwrite_of_same_slot(self) -> None:
        client = self._client()
        client.data.preset_raw_heights[0] = 1000
        write_started = asyncio.Event()
        release_write = asyncio.Event()

        async def write_gatt_char(characteristic, _payload, **_kwargs):
            if characteristic == client_module.CONFIG_CHAR_UUID:
                write_started.set()
                await release_write.wait()

        write = AsyncMock(side_effect=write_gatt_char)
        client._client = SimpleNamespace(is_connected=True, write_gatt_char=write)
        client._status_callback(None, bytearray.fromhex("94110000"))
        del client._write_ctrl, client._write_move
        self.addAsyncCleanup(client._async_cancel_move_task)
        save = asyncio.create_task(client.async_save_preset(0))
        await asyncio.wait_for(write_started.wait(), timeout=0.2)
        move = asyncio.create_task(client.async_move_to_preset(0))
        await asyncio.sleep(0)
        release_write.set()
        await asyncio.gather(save, move)

        self.assertEqual(client.data.preset_raw_heights[0], 4500)
        self.assertEqual(
            [call.args for call in write.await_args_list],
            [
                (client_module.CONFIG_CHAR_UUID, bytes.fromhex("7f99800001019411")),
                (client_module.CTRL_CHAR_UUID, bytes.fromhex("ff00")),
                (client_module.MOVE_CHAR_UUID, bytes.fromhex("0180")),
            ],
        )

    async def test_move_to_preset_raises_after_deletion_of_same_slot(self) -> None:
        client = self._client()
        client._status_callback(None, bytearray.fromhex("94110000"))
        client.data.preset_raw_heights[0] = 1000
        write_started = asyncio.Event()
        release_write = asyncio.Event()

        async def write_gatt_char(characteristic, _payload, **_kwargs):
            if characteristic == client_module.CONFIG_CHAR_UUID:
                write_started.set()
                await release_write.wait()

        write = AsyncMock(side_effect=write_gatt_char)
        client._client = SimpleNamespace(is_connected=True, write_gatt_char=write)
        self.addAsyncCleanup(client._async_cancel_move_task)
        delete = asyncio.create_task(client.async_delete_preset(0))
        await asyncio.wait_for(write_started.wait(), timeout=0.2)
        move = asyncio.create_task(client.async_move_to_preset(0))
        await asyncio.sleep(0)
        release_write.set()
        await delete

        with self.assertRaisesRegex(
            client_module.LinakDpi1cError, "Preset 1 is not loaded"
        ):
            await move
        write.assert_awaited_once_with(
            client_module.CONFIG_CHAR_UUID,
            bytes.fromhex("7f9980000100"),
            response=False,
        )

    async def test_measured_height_requires_known_raw_height(self) -> None:
        client = self._client()
        client.data.raw_height = None

        with self.assertRaisesRegex(HomeAssistantError, "raw height is unknown"):
            await client.async_set_measured_height(85.0)

    async def test_release_wins_over_refresh_waiting_for_operation_lock(self) -> None:
        client = self._client()
        client._async_client = AsyncMock(
            side_effect=AssertionError("refresh reconnected after release")
        )
        await client._operation_lock.acquire()
        refresh_task = asyncio.create_task(client.async_refresh())
        await asyncio.sleep(0)
        release_task = asyncio.create_task(client.async_release_connection())
        await asyncio.sleep(0)
        client._operation_lock.release()

        with self.assertRaisesRegex(HomeAssistantError, "disabled"):
            await refresh_task
        await release_task

        client._async_client.assert_not_awaited()

    async def test_retarget_rechecks_physical_override_after_restart_delay(
        self,
    ) -> None:
        client = self._client()
        ble_client = _fake_ble_client()
        client._client = ble_client
        real_sleep = asyncio.sleep
        ble_client.write_gatt_char.side_effect = self._route_writes(client)
        _active_request(client)
        client._move_task = asyncio.create_task(asyncio.Event().wait())

        async def change_to_opposing_motion(delay: float) -> None:
            if delay == 2.0:
                client._status_callback(None, _status(2000, -1))
            await real_sleep(0)

        try:
            with (
                patch.object(
                    client_module.asyncio, "sleep", new=change_to_opposing_motion
                ),
                self.assertLogs(client_module._LOGGER, level="WARNING"),
            ):
                await client.async_move_to_height(110.0)
        finally:
            await client._async_cancel_move_task()

        client._write_move.assert_awaited_once_with(client_module.command_heartbeat())
        self.assertEqual(client.data.target_height_cm, 80.0)

    async def test_only_latest_target_writes_during_retarget_setup(self) -> None:
        client = self._client()
        ble_client = _fake_ble_client()
        client._client = ble_client
        client.data.speed = 1.0
        real_sleep = asyncio.sleep
        controlled_sleep, restart_delay_started, allow_restart = (
            _controlled_restart_sleep()
        )
        spawned_move_tasks = self._record_dormant_move_tasks(client)
        _active_request(client)
        client._move_task = asyncio.create_task(asyncio.Event().wait())
        spawned_move_tasks.append(client._move_task)

        with patch.object(client_module.asyncio, "sleep", new=controlled_sleep):
            first_target = asyncio.create_task(client.async_move_to_height(110.0))
            await asyncio.wait_for(restart_delay_started.wait(), timeout=0.5)
            second_target = asyncio.create_task(client.async_move_to_height(100.0))
            latest_target = asyncio.create_task(client.async_move_to_height(70.0))
            await real_sleep(0)
            latest_waited_for_first = not latest_target.done()
            allow_restart.set()
            await asyncio.gather(first_target, second_target, latest_target)

        self.assertTrue(latest_waited_for_first)
        written_payloads = [call.args[0] for call in client._write_move.await_args_list]
        written_payloads.extend(
            call.args[1] for call in ble_client.write_gatt_char.await_args_list
        )
        self.assertNotIn(
            client_module.command_target_height(110.0, client.data.height_base_cm),
            written_payloads,
        )
        self.assertNotIn(
            client_module.command_target_height(100.0, client.data.height_base_cm),
            written_payloads,
        )
        self.assertIn(
            client_module.command_target_height(70.0, client.data.height_base_cm),
            written_payloads,
        )

    async def test_superseded_target_does_not_write_after_waiting_for_operation_lock(
        self,
    ) -> None:
        client = self._client()
        ble_client = _fake_ble_client()
        client._client = ble_client
        del client._write_move
        self._record_dormant_move_tasks(client)
        await client._operation_lock.acquire()

        with patch.object(client_module, "MOVE_RESTART_DELAY", 0.0):
            old_target = asyncio.create_task(client.async_move_to_height(110.0))
            await asyncio.sleep(0)
            latest_target = asyncio.create_task(client.async_move_to_height(90.0))
            await asyncio.sleep(0)
            client._operation_lock.release()
            await asyncio.gather(old_target, latest_target)

        written_payloads = [
            call.args[1] for call in ble_client.write_gatt_char.await_args_list
        ]
        self.assertNotIn(
            client_module.command_target_height(110.0, client.data.height_base_cm),
            written_payloads,
        )
        self.assertIn(
            client_module.command_target_height(90.0, client.data.height_base_cm),
            written_payloads,
        )

    async def test_failed_compensating_stop_keeps_restart_handshake_pending(
        self,
    ) -> None:
        client = self._client()
        setup_interrupt = asyncio.Event()
        write_count = 0

        async def write_then_fail_stop(*_args, **_kwargs) -> None:
            nonlocal write_count
            write_count += 1
            if write_count == 1:
                setup_interrupt.set()
                return
            raise client_module.BleakError("stop failed")

        client._client = SimpleNamespace(
            is_connected=True,
            write_gatt_char=AsyncMock(side_effect=write_then_fail_stop),
        )

        with self.assertRaisesRegex(
            HomeAssistantError,
            "^Failed to write BLE command$",
        ):
            await client._async_write_setup_target(
                _move_request(client, 110, interrupt=setup_interrupt)
            )

        self.assertTrue(client._move_restart_required)
        self.assertTrue(client._move_restart_handshake_required)

    async def test_latest_target_inherits_restart_handshake_during_task_cleanup(
        self,
    ) -> None:
        client = self._client()
        ble_client = _fake_ble_client()
        client._client = ble_client
        cleanup_started = asyncio.Event()
        allow_cleanup = asyncio.Event()

        async def slow_move_cleanup() -> None:
            try:
                await asyncio.Event().wait()
            finally:
                cleanup_started.set()
                await allow_cleanup.wait()

        spawned_move_tasks = self._record_dormant_move_tasks(client)
        _active_request(client)
        client._move_task = asyncio.create_task(slow_move_cleanup())
        spawned_move_tasks.append(client._move_task)
        await asyncio.sleep(0)

        with patch.object(client_module, "MOVE_RESTART_DELAY", 0.0):
            old_target = asyncio.create_task(client.async_move_to_height(110.0))
            await cleanup_started.wait()
            latest_target = asyncio.create_task(client.async_move_to_height(90.0))
            await asyncio.sleep(0)
            allow_cleanup.set()
            await asyncio.gather(old_target, latest_target)

        written_payloads = [call.args[0] for call in client._write_move.await_args_list]
        written_payloads.extend(
            call.args[1] for call in ble_client.write_gatt_char.await_args_list
        )
        self.assertIn(client_module.command_heartbeat(), written_payloads)
        self.assertIn(
            client_module.command_target_height(90.0, client.data.height_base_cm),
            written_payloads,
        )

    async def test_resume_queued_after_release_wins_connection_order(self) -> None:
        client = self._client()
        client.async_refresh = AsyncMock(return_value=client.data)
        await client._movement_lock.acquire()

        release = asyncio.create_task(client.async_release_connection())
        await asyncio.sleep(0)
        resume = asyncio.create_task(client.async_resume_connection())
        await asyncio.sleep(0)
        resume_waited_for_release = not resume.done()
        client._movement_lock.release()
        await asyncio.gather(release, resume)

        self.assertTrue(resume_waited_for_release)
        self.assertFalse(client.released)

    async def test_release_during_retarget_cancels_the_new_move_loop(self) -> None:
        client = self._client()

        release_interrupted_delay = await self._run_during_restart_delay(
            client, client.async_release_connection()
        )

        self.assertTrue(client.released)
        self.assertIsNone(client._move_task)
        self.assertTrue(release_interrupted_delay)
        self.assertEqual(
            [call.args[0] for call in client._write_move.await_args_list],
            [client_module.command_heartbeat()],
        )

    async def test_stop_during_retarget_prevents_stale_target_write(self) -> None:
        client = self._client()

        stop_interrupted_delay = await self._run_during_restart_delay(
            client, client.async_stop()
        )

        self.assertTrue(stop_interrupted_delay)
        written_payloads = [call.args[0] for call in client._write_move.await_args_list]
        self.assertNotIn(
            client_module.command_target_height(110.0, client.data.height_base_cm),
            written_payloads,
        )

    @patch.object(client_module, "MOVE_RESTART_DELAY", 0.0)
    async def test_move_after_stop_ignores_the_status_from_before_it(self) -> None:
        for name, target_cm in (("opposite", 70.0), ("last reported height", 80.0)):
            with self.subTest(name):
                client = self._client()
                client._client = SimpleNamespace(
                    is_connected=True, write_gatt_char=AsyncMock()
                )
                self._record_dormant_move_tasks(client)
                self.addCleanup(client._cancel_status_resync)
                client._status_callback(None, bytearray.fromhex("d0076400"))

                await client.async_stop()
                await client.async_move_to_height(target_cm)

                client._client.write_gatt_char.assert_awaited_once_with(
                    client_module.MOVE_CHAR_UUID,
                    client_module.command_target_height(target_cm),
                    response=False,
                )
                self.assertEqual(
                    (client.data.speed, client.data.moving, client.data.direction),
                    (0.5859375, True, "up"),
                )

    async def test_stop_shows_the_desk_moving_until_it_reports_standing_still(
        self,
    ) -> None:
        client = self._client()
        client._client = SimpleNamespace(is_connected=True, write_gatt_char=AsyncMock())
        self.addCleanup(client._cancel_status_resync)
        client._status_callback(None, bytearray.fromhex("d0076400"))
        shown = []
        client._publish = lambda: shown.append(client.data.moving)

        await client.async_stop()
        client._status_callback(None, bytearray.fromhex("da076400"))
        client._status_callback(None, bytearray.fromhex("e4070000"))

        self.assertEqual(shown, [True, False])

    @patch.object(client_module, "MOVING_STATUS_RESYNC_DELAY", 0.01)
    async def test_stop_reads_the_status_when_the_desk_reports_nothing_more(
        self,
    ) -> None:
        client = self._client()
        client._client = SimpleNamespace(
            is_connected=True,
            write_gatt_char=AsyncMock(),
            read_gatt_char=AsyncMock(return_value=bytearray.fromhex("e4070000")),
        )
        self.addCleanup(client._cancel_status_resync)
        client._status_callback(None, bytearray.fromhex("d0076400"))

        await client.async_stop()
        await asyncio.sleep(0.05)

        client._client.read_gatt_char.assert_awaited_once()
        self.assertEqual((client.data.moving, client.data.height_cm), (False, 80.2))

    @patch.object(client_module, "MOVE_RESTART_DELAY", 0.0)
    async def test_panel_motion_after_stop_cancels_an_opposing_move(self) -> None:
        client = self._client()
        client._client = SimpleNamespace(is_connected=True, write_gatt_char=AsyncMock())
        self.addCleanup(client._cancel_status_resync)
        self.addAsyncCleanup(client._async_cancel_move_task)
        client._status_callback(None, bytearray.fromhex("d0076400"))

        await client.async_stop()
        await client.async_move_to_height(70.0)
        move_task = client._move_task
        self.assertIsNotNone(move_task)
        with self.assertLogs(client_module.__name__, level="WARNING"):
            client._status_callback(None, bytearray.fromhex("da076400"))
        with self.assertRaises(asyncio.CancelledError):
            await move_task

        self.assertFalse(client._is_move_task_active())
        self.assertEqual((client.data.speed, client.data.direction), (0.5859375, "up"))
        self.assertTrue(client.data.moving)

    @patch.object(client_module, "MOVE_SETTLE_DELAY", 0.05)
    async def test_move_right_after_arrival_waits_for_the_settle_delay(self) -> None:
        client = self._client()
        loop = asyncio.get_running_loop()
        write_times = []

        async def write_gatt_char(*_args, **_kwargs) -> None:
            write_times.append(loop.time())

        client._client = SimpleNamespace(
            is_connected=True, write_gatt_char=write_gatt_char
        )
        self._record_dormant_move_tasks(client)
        client._status_callback(None, bytearray.fromhex("d0076400"))
        self.addCleanup(client._cancel_status_resync)
        client._status_callback(None, bytearray.fromhex("d0070000"))
        stopped_at = loop.time()

        await client.async_move_to_height(90.0)

        self.assertEqual(len(write_times), 1)
        self.assertGreaterEqual(write_times[0] - stopped_at, 0.045)
        self.assertLess(write_times[0] - stopped_at, client_module.MOVE_RESTART_DELAY)

    @patch.object(client_module, "MOVE_SETTLE_DELAY", 0.2)
    async def test_target_sent_on_the_arrival_report_waits_for_the_settle_delay(
        self,
    ) -> None:
        client = self._client()
        del client._write_move, client._write_ctrl
        loop = asyncio.get_running_loop()
        writes = []

        async def write_gatt_char(characteristic, payload, **_kwargs) -> None:
            writes.append((loop.time(), characteristic, payload))

        client._client = SimpleNamespace(
            is_connected=True, write_gatt_char=write_gatt_char
        )
        client.hass.async_create_task = asyncio.create_task
        self.addCleanup(client._cancel_status_resync)
        self.addAsyncCleanup(client._async_cancel_move_task)
        client.data.moving = False
        await client.async_move_to_height(90.0)
        client._status_callback(None, bytearray.fromhex("d0076006"))
        await asyncio.sleep(0)
        client._status_callback(None, bytearray.fromhex("b80b0000"))
        arrived_at = loop.time()
        self.assertTrue(client._is_move_task_active())
        writes.clear()

        await client.async_move_to_height(80.0)

        target = client_module.command_target_height(80.0)
        started_at = next(at for at, _, payload in writes if payload == target)
        self.assertGreaterEqual(started_at - arrived_at, 0.195)
        self.assertLess(started_at - arrived_at, 0.5)
        self.assertEqual(
            [payload for _, _, payload in writes][:2],
            [client_module.command_stop(), client_module.command_heartbeat()],
        )

    @patch.object(client_module, "MOVE_SETTLE_DELAY", 0.0)
    async def test_move_after_a_stop_command_waits_for_the_restart_delay(self) -> None:
        client = self._client()
        client._client = SimpleNamespace(is_connected=True, write_gatt_char=AsyncMock())
        self._record_dormant_move_tasks(client)
        client._status_callback(None, bytearray.fromhex("d0076400"))
        with patch.object(client_module, "MOVE_RESTART_DELAY", 0.05):
            await client.async_stop()
            stopped_at = asyncio.get_running_loop().time()
            # The desk has not reported standing still yet.
            await client.async_move_to_height(90.0)

        self.assertGreaterEqual(asyncio.get_running_loop().time() - stopped_at, 0.045)

    @patch.object(client_module, "MOVE_RESTART_DELAY", 0.05)
    async def test_opposite_move_while_coasting_after_stop_is_not_dropped(
        self,
    ) -> None:
        client = self._client()
        client._client = SimpleNamespace(is_connected=True, write_gatt_char=AsyncMock())
        self._record_dormant_move_tasks(client)
        self.addCleanup(client._cancel_status_resync)
        client._status_callback(None, bytearray.fromhex("d0076400"))
        await client.async_stop()
        client._status_callback(None, bytearray.fromhex("da076400"))

        move = asyncio.create_task(client.async_move_to_height(70.0))
        await asyncio.sleep(0)
        client._status_callback(None, bytearray.fromhex("e4070000"))
        await move

        client._client.write_gatt_char.assert_awaited_once_with(
            client_module.MOVE_CHAR_UUID, bytes.fromhex("e803"), response=False
        )

    def _route_writes(self, client):
        """Route writes on the original connection to the existing command mocks."""

        async def write(uuid, payload, **kwargs):
            if uuid == client_module.CTRL_CHAR_UUID:
                await client._write_ctrl(payload)
            else:
                self.assertEqual(uuid, client_module.MOVE_CHAR_UUID)
                await client._write_move(payload)

        return write

    async def _run_move_loop(self, client, target):
        if client._client is None:
            client._client = _fake_ble_client()
        move = _active_request(client, target)
        if status := client._movement_status():
            move.movement.observe(status.raw_height, status.speed)
        elif client.data.height_cm is not None:
            raw = protocol_module.cm_to_raw(client.data.height_cm)
            client._status_callback(None, _status(raw, int(client.data.speed)))
        with patch.object(
            client._client, "write_gatt_char", self._route_writes(client), create=True
        ):
            try:
                await client._async_move_loop(move)
            finally:
                client._move_task_done(asyncio.current_task())

    async def test_move_that_never_starts_aborts_after_start_timeout(self) -> None:
        client = self._client()

        with (
            patch.object(client_module, "monotonic", side_effect=[0.0, 0.0, 10.0]),
            patch.object(client_module.asyncio, "sleep", new=AsyncMock()),
            self.assertLogs(client_module._LOGGER, level="WARNING") as logs,
        ):
            await self._run_move_loop(client, 100.0)

        self.assertIn("did not start moving toward 100.0 cm", logs.output[0])
        client._write_ctrl.assert_awaited_once_with(client_module.command_stop())
        self.assertEqual(
            client._write_move.await_args_list[-1].args[0],
            client_module.command_heartbeat(),
        )
        self.assertFalse(client.data.moving)
        self.assertEqual(client.data.target_height_cm, 80.0)

    async def test_stalled_move_after_start_sends_stop_and_heartbeat(self) -> None:
        client = self._client()

        def desk_starts_on_first_write(_payload):
            if client._write_move.await_count == 1:
                client._status_callback(None, _status(2100, 1))

        client._write_move.side_effect = desk_starts_on_first_write
        with (
            patch.object(client_module, "monotonic", side_effect=[0.0, 0.0, 0.5, 4.0]),
            patch.object(client_module.asyncio, "sleep", new=AsyncMock()),
            self.assertLogs(client_module._LOGGER, level="WARNING") as logs,
        ):
            await self._run_move_loop(client, 100.0)

        self.assertIn(
            "made no height progress while moving to 100.0 cm", logs.output[0]
        )
        client._write_ctrl.assert_awaited_once_with(client_module.command_stop())
        self.assertEqual(
            client._write_move.await_args_list[-1].args[0],
            client_module.command_heartbeat(),
        )
        self.assertFalse(client.data.moving)
        self.assertEqual(client.data.target_height_cm, 81.0)

    @patch.object(client_module, "MOVE_SETTLE_DELAY", 0.0)
    async def test_failed_abort_preserves_motion_and_blocks_opposing_move(self) -> None:
        client = self._client_with_status_read(AsyncMock())
        client._client.write_gatt_char = AsyncMock()
        client._write_ctrl.side_effect = client_module.LinakDpi1cError("stop failed")
        self.addCleanup(client._cancel_status_resync)
        self.addAsyncCleanup(client._async_cancel_move_task)

        with (
            patch.object(client_module, "MOVE_START_TIMEOUT", 0),
            self.assertLogs(client_module._LOGGER, level="ERROR") as logs,
        ):
            client._move_task = asyncio.create_task(self._run_move_loop(client, 100.0))
            client._handle_status(bytes.fromhex("d0076400"))
            await client._move_task

        client._write_ctrl.assert_awaited_once_with(client_module.command_stop())
        self.assertIn("LINAK DPI1C movement failed: stop failed", logs.output[0])
        self.assertEqual(
            (client.data.speed, client.data.moving, client.data.direction),
            (0.5859375, True, "up"),
        )
        self.assertEqual(client.data.target_height_cm, 100.0)
        self.assertIsNotNone(client._status_resync_handle)
        with self.assertLogs(client_module._LOGGER, level="WARNING"):
            await client.async_move_to_height(70.0)
        client._client.write_gatt_char.assert_not_awaited()
        client._handle_status(bytes.fromhex("d0070000"))
        await client.async_move_to_height(70.0)
        client._client.write_gatt_char.assert_awaited_once_with(
            client_module.MOVE_CHAR_UUID, bytes.fromhex("e803"), response=False
        )

    @patch.object(client_module, "MOVE_RESTART_DELAY", 0.0)
    async def test_abort_clears_speed_before_a_move_in_the_opposite_direction(
        self,
    ) -> None:
        client = self._client()
        client._client = SimpleNamespace(is_connected=True, write_gatt_char=AsyncMock())
        self.addCleanup(client._cancel_status_resync)
        self.addAsyncCleanup(client._async_cancel_move_task)
        client._status_callback(None, bytearray.fromhex("d0076400"))

        with (
            self.assertLogs(client_module.__name__, level="WARNING"),
            patch.object(client_module, "MOVE_START_TIMEOUT", 0),
        ):
            await self._run_move_loop(client, 100.0)
        await client.async_move_to_height(70.0)

        client._client.write_gatt_char.assert_awaited_once_with(
            client_module.MOVE_CHAR_UUID, bytes.fromhex("e803"), response=False
        )
        self.assertEqual(
            (client.data.speed, client.data.moving, client.data.direction),
            (0.0, False, "stopped"),
        )

    async def test_first_known_height_does_not_count_as_movement_start(self) -> None:
        client = self._client()
        client.data.height_cm = None

        def height_becomes_known_on_first_write(_payload):
            if client._write_move.await_count == 1:
                client._status_callback(None, _status(2000, 0))

        client._write_move.side_effect = height_becomes_known_on_first_write
        with (
            patch.object(client_module, "monotonic", side_effect=[0.0, 0.0, 4.0, 10.0]),
            patch.object(client_module.asyncio, "sleep", new=AsyncMock()),
            self.assertLogs(client_module._LOGGER, level="WARNING") as logs,
        ):
            await self._run_move_loop(client, 100.0)

        self.assertIn("did not start moving", logs.output[0])
        self.assertNotIn("no height progress", "\n".join(logs.output))

    async def test_move_duration_limit_stops(self) -> None:
        client = self._client()

        with (
            patch.object(client_module, "MOVE_MAX_DURATION", 5.0),
            patch.object(client_module, "monotonic", side_effect=[0.0, 0.0, 6.0]),
            patch.object(client_module.asyncio, "sleep", new=AsyncMock()),
        ):
            with self.assertLogs(client_module._LOGGER, level="WARNING") as logs:
                await self._run_move_loop(client, 100.0)

        self.assertIn("Timed out while moving", logs.output[0])
        client._write_ctrl.assert_awaited_once_with(client_module.command_stop())
        self.assertFalse(client.data.moving)

    async def test_cancelled_move_loop_does_not_schedule_resync(self) -> None:
        client = self._client()
        self.addCleanup(client._cancel_status_resync)
        started = asyncio.Event()

        async def write(_payload):
            started.set()
            await asyncio.Event().wait()

        client._write_move.side_effect = write
        client._move_task = asyncio.create_task(self._run_move_loop(client, 100.0))
        await asyncio.wait_for(started.wait(), timeout=5)
        await client._async_cancel_move_task()
        self.assertIsNone(client._status_resync_handle)

    async def test_late_resync_completion_keeps_newer_task(self) -> None:
        client = self._client()
        async with client._operation_lock:
            client._start_status_resync()
            older = client._status_resync_task
            client._start_status_resync()
            newer = client._status_resync_task
            with self.assertRaises(asyncio.CancelledError):
                await older
            self.assertIs(client._status_resync_task, newer)
        await newer

    async def test_arrival_clears_motion(self) -> None:
        client = self._client()
        client.data.speed = 0.0
        client.data.direction = "up"

        await self._run_move_loop(client, 80.0)

        client._write_ctrl.assert_awaited_once_with(client_module.command_stop())
        client._write_move.assert_awaited_once_with(client_module.command_heartbeat())
        self.assertEqual(
            (client.data.speed, client.data.moving, client.data.direction),
            (0.0, False, "stopped"),
        )

    async def test_move_to_the_lowest_height_arrives_below_the_end_stop(self) -> None:
        client = self._client()
        client._client = SimpleNamespace(is_connected=True)
        for lowest_raw in (-2, -protocol_module.END_STOP_MARGIN_RAW):
            with self.subTest(lowest_raw=lowest_raw):
                client._write_move.reset_mock()
                lowest = lowest_raw.to_bytes(2, "little", signed=True)
                client._status_callback(None, bytearray.fromhex("2c0190ff"))
                client._status_callback(None, bytearray(lowest + bytes(2)))

                await self._run_move_loop(client, 60.0)

                # An arrival writes no target. A timeout would.
                client._write_move.assert_awaited_once_with(
                    client_module.command_heartbeat()
                )
                self.assertAlmostEqual(client.data.height_cm, 60 + lowest_raw / 100)
                self.assertFalse(client.data.moving)

    async def test_movement_write_failure_is_consumed_and_updates_state(self) -> None:
        client = self._client()
        client.data.speed = 1.0
        client.data.direction = "up"
        client._write_move.side_effect = client_module.LinakDpi1cError("write failed")

        with (
            patch.object(client_module, "monotonic", side_effect=[0.0, 0.0]),
            self.assertLogs(client_module._LOGGER, level="ERROR"),
        ):
            await self._run_move_loop(client, 100.0)

        self.assertEqual(client.data.speed, 0.0)
        self.assertFalse(client.data.moving)
        self.assertEqual(client.data.direction, "stopped")
        self.assertEqual(client.data.target_height_cm, 80.0)

    async def test_cancel_move_task_waits_for_task_cleanup(self) -> None:
        client = self._client()
        cleanup_finished = asyncio.Event()

        async def move_forever() -> None:
            try:
                await asyncio.Event().wait()
            finally:
                cleanup_finished.set()

        client._move_task = asyncio.create_task(move_forever())
        await asyncio.sleep(0)

        await client._async_cancel_move_task()

        self.assertTrue(cleanup_finished.is_set())
        self.assertIsNone(client._move_task)

    async def test_stopped_notification_does_not_replace_active_target(self) -> None:
        client = self._client()
        client._move_task = asyncio.create_task(asyncio.Event().wait())

        client._handle_status(bytes.fromhex("d0070000"))

        self.assertEqual(client.data.target_height_cm, 100.0)
        await client._async_cancel_move_task()

    @patch.object(client_module, "MOVE_SETTLE_DELAY", 0.0)
    async def test_current_height_reply_does_not_replace_active_move_target(
        self,
    ) -> None:
        client = self._client()
        client._client = SimpleNamespace(is_connected=True, write_gatt_char=AsyncMock())
        client._status_callback(None, bytearray.fromhex("d0070000"))
        await client.async_move_to_height(100.0)
        move_task = client._move_task
        self.addAsyncCleanup(client._async_cancel_move_task)
        self.addCleanup(client._cancel_status_resync)

        client._config_callback(None, bytearray.fromhex("0103017017"))
        client._status_callback(None, bytearray.fromhex("0c086400"))

        self.assertEqual(client.data.target_height_cm, 100.0)
        self.assertIs(client._move_task, move_task)
        self.assertTrue(client._is_move_task_active())

    def _client_with_status_read(self, read: AsyncMock):
        client = self._client()
        client.hass = _TaskRecordingHass()
        client.data.moving = False
        client._client = SimpleNamespace(is_connected=True, read_gatt_char=read)
        return client

    async def test_silent_moving_status_is_resynced(self) -> None:
        read = AsyncMock(return_value=bytes.fromhex("d0070000"))
        client = self._client_with_status_read(read)

        with patch.object(client_module, "MOVING_STATUS_RESYNC_DELAY", 0.01):
            client._handle_status(bytes.fromhex("d0079cff"))
            self.assertTrue(client.data.moving)
            await asyncio.sleep(0.05)

        read.assert_awaited_once_with(client_module.STATUS_CHAR_UUID)
        self.assertFalse(client.data.moving)
        self.assertEqual(client.data.direction, "stopped")

    async def test_move_completion_resyncs_moving_status_during_stop_write(
        self,
    ) -> None:
        read = AsyncMock(return_value=bytes.fromhex("a00f0000"))
        client = self._client_with_status_read(read)
        client._client.write_gatt_char = AsyncMock()
        self.addCleanup(client._cancel_status_resync)
        self.addAsyncCleanup(client._async_cancel_move_task)

        async def moving_status_during_stop(uuid, payload, **kwargs):
            if uuid == client_module.CTRL_CHAR_UUID:
                client._status_callback(None, bytearray.fromhex("a00f6400"))

        client._client.write_gatt_char.side_effect = moving_status_during_stop
        with patch.object(client_module, "MOVING_STATUS_RESYNC_DELAY", 0.01):
            await client.async_move_to_height(100.0)
            client._status_callback(None, bytearray.fromhex("a00f0000"))
            await client._move_task
            self.assertTrue(client.data.moving)
            await asyncio.sleep(0.05)

        self.assertEqual(
            [call.args for call in client._client.write_gatt_char.await_args_list],
            [
                (client_module.MOVE_CHAR_UUID, bytes.fromhex("a00f")),
                (client_module.CTRL_CHAR_UUID, bytes.fromhex("ff00")),
                (client_module.MOVE_CHAR_UUID, bytes.fromhex("0180")),
            ],
        )
        read.assert_awaited_once_with(client_module.STATUS_CHAR_UUID)
        self.assertFalse(client.data.moving)

    async def test_stopped_notification_cancels_status_resync(self) -> None:
        read = AsyncMock(return_value=bytes.fromhex("d0070000"))
        client = self._client_with_status_read(read)

        with patch.object(client_module, "MOVING_STATUS_RESYNC_DELAY", 0.01):
            client._handle_status(bytes.fromhex("d0079cff"))
            client._handle_status(bytes.fromhex("d0070000"))
            await asyncio.sleep(0.05)

        read.assert_not_awaited()
        self.assertEqual(client.hass.tasks, [])

    async def test_status_resync_skipped_while_move_task_runs(self) -> None:
        read = AsyncMock(return_value=bytes.fromhex("d0070000"))
        client = self._client_with_status_read(read)
        client._move_task = asyncio.create_task(asyncio.Event().wait())

        with patch.object(client_module, "MOVING_STATUS_RESYNC_DELAY", 0.01):
            # Moving up, toward the active 100 cm target, keeps the task running.
            client._handle_status(bytes.fromhex("d0076400"))
            await asyncio.sleep(0.05)

        read.assert_not_awaited()
        await client._async_cancel_move_task()

    async def test_status_resync_does_not_reconnect(self) -> None:
        read = AsyncMock(return_value=bytes.fromhex("d0070000"))
        client = self._client_with_status_read(read)
        client._async_client = AsyncMock()

        with patch.object(client_module, "MOVING_STATUS_RESYNC_DELAY", 0.01):
            client._handle_status(bytes.fromhex("d0079cff"))
            client._client = None
            await asyncio.sleep(0.05)

        client._async_client.assert_not_awaited()
        read.assert_not_awaited()
        self.assertTrue(client.data.moving)

    async def test_status_resync_read_failure_keeps_state(self) -> None:
        read = AsyncMock(side_effect=client_module.BleakError("read failed"))
        client = self._client_with_status_read(read)

        with patch.object(client_module, "MOVING_STATUS_RESYNC_DELAY", 0.01):
            client._handle_status(bytes.fromhex("d0079cff"))
            await asyncio.sleep(0.05)

        read.assert_awaited_once_with(client_module.STATUS_CHAR_UUID)
        self.assertIsNone(client.hass.tasks[0].exception())
        self.assertTrue(client.data.moving)

    async def test_status_resync_discards_read_older_than_new_notification(
        self,
    ) -> None:
        client = self._client_with_status_read(AsyncMock())

        async def newer_notification_arrives_during_read(_uuid):
            client._status_callback(None, bytearray(bytes.fromhex("da076400")))
            return bytes.fromhex("d0070000")

        client._client.read_gatt_char.side_effect = (
            newer_notification_arrives_during_read
        )
        with patch.object(client_module, "MOVING_STATUS_RESYNC_DELAY", 0.01):
            client._handle_status(bytes.fromhex("d0079cff"))
            await asyncio.sleep(0.05)

        self.assertIsNone(client.hass.tasks[0].exception())
        self.assertTrue(client.data.moving)
        self.assertEqual(client.data.direction, "up")
        self.assertEqual(client.data.height_cm, 80.1)

    async def test_status_resync_uses_valid_reply_after_malformed_notification(
        self,
    ) -> None:
        async def read_gatt_char(_uuid):
            client._status_callback(None, bytearray.fromhex("00"))
            return bytes.fromhex("d0070000")

        client = self._client_with_status_read(AsyncMock(side_effect=read_gatt_char))
        self.addCleanup(client._cancel_status_resync)

        with (
            patch.object(client_module, "MOVING_STATUS_RESYNC_DELAY", 0.01),
            self.assertLogs(client_module.__name__, level="WARNING"),
        ):
            client._status_callback(None, bytearray.fromhex("da076400"))
            await asyncio.sleep(0.05)

        self.assertEqual((client.data.height_cm, client.data.moving), (80.0, False))

    async def test_status_resync_rechecks_move_task_after_taking_lock(self) -> None:
        read = AsyncMock(return_value=bytes.fromhex("d0070000"))
        client = self._client_with_status_read(read)

        with patch.object(client_module, "MOVING_STATUS_RESYNC_DELAY", 0.01):
            async with client._operation_lock:
                client._handle_status(bytes.fromhex("d0079cff"))
                await asyncio.sleep(0.05)
                client._move_task = asyncio.create_task(asyncio.Event().wait())
            await asyncio.sleep(0.05)

        read.assert_not_awaited()
        await client._async_cancel_move_task()

    async def test_hung_status_resync_read_releases_operation_lock(self) -> None:
        async def never_returns(_uuid):
            await asyncio.Event().wait()

        client = self._client_with_status_read(AsyncMock(side_effect=never_returns))

        with (
            patch.object(client_module, "MOVING_STATUS_RESYNC_DELAY", 0.01),
            patch.object(client_module, "STATUS_RESYNC_READ_TIMEOUT", 0.01),
        ):
            client._handle_status(bytes.fromhex("d0079cff"))
            await asyncio.sleep(0.1)

        task = client.hass.tasks[0]
        self.assertTrue(task.done())
        self.assertIsNone(task.exception())
        self.assertFalse(client._operation_lock.locked())
        self.assertTrue(client.data.moving)

    async def test_stop_cancels_hung_resync_before_writing(self) -> None:
        read_started = asyncio.Event()
        release_read = asyncio.Event()
        read_finished = asyncio.Event()
        stop_written = asyncio.Event()

        async def hung_read(_uuid):
            read_started.set()
            try:
                await release_read.wait()
                return bytes.fromhex("d0070000")
            finally:
                read_finished.set()

        async def write_gatt_char(characteristic, payload, **_kwargs):
            if characteristic == client_module.CTRL_CHAR_UUID:
                self.assertEqual(payload, bytes.fromhex("ff00"))
                self.assertTrue(read_finished.is_set())
                stop_written.set()

        client = self._client_with_status_read(AsyncMock(side_effect=hung_read))
        client._client.write_gatt_char = AsyncMock(side_effect=write_gatt_char)
        del client._write_ctrl
        self.addCleanup(client._cancel_status_resync)

        with patch.object(client_module, "MOVING_STATUS_RESYNC_DELAY", 0):
            client._status_callback(None, bytearray.fromhex("d0076400"))
            await asyncio.wait_for(read_started.wait(), timeout=0.2)
            stop = asyncio.create_task(client.async_stop())
            try:
                await asyncio.wait_for(stop_written.wait(), timeout=0.15)
                wrote_before_releasing_read = True
            except TimeoutError:
                wrote_before_releasing_read = False
            finally:
                release_read.set()
                await stop

        self.assertTrue(
            wrote_before_releasing_read, "Stop was blocked by a status read"
        )

    async def test_stop_is_not_held_up_by_a_hung_refresh_read(self) -> None:
        for read_starts in ("before the stop", "between the stop writes"):
            with self.subTest(read_starts=read_starts):
                read_started = asyncio.Event()

                async def hung_read(_uuid):
                    read_started.set()
                    await asyncio.Event().wait()

                client = self._client_with_status_read(AsyncMock(side_effect=hung_read))
                del client._write_ctrl
                del client._write_move
                writes = []
                refreshes = []

                async def write(_characteristic, payload, **_kwargs):
                    if not refreshes:
                        refreshes.append(asyncio.create_task(client.async_refresh()))
                        await asyncio.sleep(0)
                    writes.append(payload)

                client._client.write_gatt_char = write
                if read_starts == "before the stop":
                    refreshes.append(asyncio.create_task(client.async_refresh()))
                    await asyncio.wait_for(read_started.wait(), timeout=0.2)

                with patch.object(client_module, "STOP_READ_GRACE", 0.01):
                    await asyncio.wait_for(client.async_stop(), timeout=1.0)

                self.assertTrue(read_started.is_set())
                self.assertEqual(writes[0], client_module.command_stop())
                self.assertEqual(writes[-1], client_module.command_heartbeat())
                with self.assertRaisesRegex(
                    client_module.LinakDpi1cError, "read desk status"
                ):
                    await refreshes[0]

    async def test_repeated_stops_do_not_extend_a_refresh_read(self) -> None:
        read_started = asyncio.Event()

        async def hung_read(_uuid):
            read_started.set()
            await asyncio.Event().wait()

        client = self._client_with_status_read(AsyncMock(side_effect=hung_read))
        refresh = asyncio.create_task(client.async_refresh())
        await asyncio.wait_for(read_started.wait(), timeout=0.2)

        with patch.object(client_module, "STOP_READ_GRACE", 0.1):
            stops = []
            for _ in range(5):
                stops.append(asyncio.create_task(client.async_stop()))
                await asyncio.sleep(0.04)
            self.assertTrue(refresh.done())
        await asyncio.gather(*stops)
        self.assertIsInstance(refresh.exception(), client_module.LinakDpi1cError)

    async def test_refresh_read_that_answers_survives_a_stop(self) -> None:
        read_started = asyncio.Event()
        answer = asyncio.Event()

        async def slow_read(_uuid):
            read_started.set()
            await answer.wait()
            return bytes.fromhex("b80b0000")

        client = self._client_with_status_read(AsyncMock(side_effect=slow_read))
        client._client.write_gatt_char = AsyncMock()
        refresh = asyncio.create_task(client.async_refresh())
        await asyncio.wait_for(read_started.wait(), timeout=0.2)
        stop = asyncio.create_task(client.async_stop())
        await asyncio.sleep(0)
        answer.set()

        await asyncio.gather(refresh, stop)
        self.assertEqual(client.data.raw_height, 3000)

    async def test_stop_after_the_refresh_read_waits_for_its_writes(self) -> None:
        client = self._client_with_status_read(
            AsyncMock(return_value=bytes.fromhex("b80b0000"))
        )
        write_started = asyncio.Event()
        finish_write = asyncio.Event()

        async def write(_characteristic, _payload, **_kwargs):
            write_started.set()
            await finish_write.wait()

        client._client.write_gatt_char = write
        refresh = asyncio.create_task(client.async_refresh())
        await asyncio.wait_for(write_started.wait(), timeout=0.2)
        stop = asyncio.create_task(client.async_stop())
        await asyncio.sleep(0)
        finish_write.set()

        await asyncio.gather(refresh, stop)
        client._write_ctrl.assert_awaited_once_with(client_module.command_stop())

    async def test_slow_panel_stop_keeps_resync_out_of_stop_writes(self) -> None:
        read = AsyncMock(return_value=bytes.fromhex("d0070000"))
        client = self._client_with_status_read(read)
        del client._write_ctrl
        del client._write_move
        writes = []

        async def write(characteristic, payload, **_kwargs):
            writes.append(payload)
            if characteristic == client_module.CTRL_CHAR_UUID:
                client._status_callback(None, bytearray.fromhex("d0076400"))
                await asyncio.sleep(0.05)

        client._client.write_gatt_char = AsyncMock(side_effect=write)
        with patch.object(client_module, "MOVING_STATUS_RESYNC_DELAY", 0.01):
            await client.async_stop()

        read.assert_not_awaited()
        self.assertEqual(
            writes,
            [
                bytes.fromhex("ff00"),
                bytes.fromhex("0208"),
                client_module.command_heartbeat(),
            ],
        )

    async def test_overlapping_stops_reschedule_only_after_last_stop(self) -> None:
        client = self._client()
        self.addCleanup(client._cancel_status_resync)
        client._write_ctrl.side_effect = client_module.LinakDpi1cError("stop failed")
        async with client._movement_lock:
            first = asyncio.create_task(client.async_stop())
            second = asyncio.create_task(client.async_stop())
            await asyncio.sleep(0)
            second.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await second
            pending_timer = client._status_resync_handle

        with self.assertRaisesRegex(client_module.LinakDpi1cError, "stop failed"):
            await first
        self.assertIsNone(pending_timer)
        self.assertIsNotNone(client._status_resync_handle)

    async def test_failed_stop_reschedules_silent_moving_status(self) -> None:
        read = AsyncMock(
            side_effect=[
                client_module.BleakError("read failed"),
                bytes.fromhex("d0070000"),
            ]
        )
        client = self._client_with_status_read(read)
        client._write_ctrl.side_effect = client_module.LinakDpi1cError("write failed")
        self.addCleanup(client._cancel_status_resync)

        with patch.object(client_module, "MOVING_STATUS_RESYNC_DELAY", 0.01):
            client._status_callback(None, bytearray.fromhex("d0076400"))
            await asyncio.sleep(0.05)
            self.assertTrue(client.data.moving)
            with self.assertRaisesRegex(client_module.LinakDpi1cError, "write failed"):
                await client.async_stop()
            self.assertTrue(client.data.moving)
            await asyncio.sleep(0.05)

        self.assertEqual(read.await_count, 2)
        self.assertFalse(client.data.moving)

    def test_malformed_callbacks_preserve_state_and_rate_limit_warning(self) -> None:
        client = self._client()
        client._set_height_base(65.0)
        client.data.height_cm = 85.0
        client.data.raw_height = 2000
        client.data.name = "Desk"
        invalid_base = bytes((0x01, 0x03, 0x01)) + (25001).to_bytes(2, "little")

        with (
            patch.object(client_module, "monotonic", side_effect=(100.0, 120.0, 160.0)),
            patch.object(client_module._LOGGER, "warning") as warning,
        ):
            client._status_callback(None, bytearray(b"\x00"))
            client._config_callback(None, bytearray(invalid_base))
            client._status_callback(None, bytearray(b"\x00"))

        self.assertEqual(client.data.height_cm, 85.0)
        self.assertEqual(client.data.raw_height, 2000)
        self.assertEqual(client.data.height_base_cm, 65.0)
        self.assertEqual(client.data.name, "Desk")
        client._publish.assert_not_called()
        self.assertEqual(warning.call_count, 2)
        warning.assert_called_with(
            "Ignored malformed LINAK DPI1C Bluetooth notification"
        )

    async def test_ble_cache_miss_runs_single_active_scan(self) -> None:
        client = self._client()
        device = object()
        service_info = SimpleNamespace(device=device)
        request_active_scan = AsyncMock()
        process_advertisements = AsyncMock(return_value=service_info)

        with (
            patch.object(
                client_module.bluetooth,
                "async_ble_device_from_address",
                return_value=None,
                create=True,
            ),
            patch.object(
                client_module.bluetooth,
                "async_request_active_scan",
                request_active_scan,
                create=True,
            ),
            patch.object(
                client_module.bluetooth,
                "async_process_advertisements",
                process_advertisements,
                create=True,
            ),
            patch.object(
                client_module,
                "BluetoothScanningMode",
                SimpleNamespace(ACTIVE="active"),
            ),
        ):
            result = await client._async_ble_device()

        self.assertIs(result, device)
        request_active_scan.assert_not_awaited()
        process_advertisements.assert_awaited_once()

    async def test_connection_setup_timeout_cleans_up_before_retry(self) -> None:
        client = self._client()
        client._async_ble_device = AsyncMock(return_value=object())
        failed_client = _fake_ble_client()
        failed_client.start_notify.side_effect = TimeoutError(
            SENSITIVE_DIAGNOSTIC_CANARY
        )
        replacement = _fake_ble_client()
        connect = AsyncMock(side_effect=[failed_client, replacement])

        with patch.object(client_module, "establish_connection", connect):
            with self.assertRaises(client_module.LinakDpi1cError) as raised:
                await client._async_client()

            self.assertEqual(
                str(raised.exception),
                "Failed to initialize authenticated LINAK DPI1C Bluetooth session",
            )
            self.assertTrue(raised.exception.__suppress_context__)
            failed_client.disconnect.assert_awaited_once()
            self.assertIsNone(client._client)
            self.assertFalse(client.data.connected)
            self.assertIs(await client._async_client(), replacement)

        self.assertEqual(connect.await_count, 2)
        self.assertTrue(client.data.connected)

    async def test_cancelled_connection_setup_cleans_up_before_retry(self) -> None:
        notify_started = asyncio.Event()

        async def start_notify(*_args) -> None:
            notify_started.set()
            await asyncio.Event().wait()

        client = self._client()
        client._async_ble_device = AsyncMock(return_value=object())
        cancelled_client = _fake_ble_client()
        cancelled_client.start_notify.side_effect = start_notify
        replacement = _fake_ble_client()
        connect = AsyncMock(side_effect=[cancelled_client, replacement])

        with patch.object(client_module, "establish_connection", connect):
            setup = asyncio.create_task(client._async_client())
            await notify_started.wait()
            setup.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await setup

            cancelled_client.disconnect.assert_awaited_once()
            self.assertIsNone(client._client)
            self.assertFalse(client.data.connected)
            self.assertIs(await client._async_client(), replacement)

        self.assertEqual(connect.await_count, 2)
        self.assertTrue(client.data.connected)

    async def test_disconnect_timeout_still_publishes_disconnected(self) -> None:
        client = self._client()
        client.data.connected = True
        client._client = _fake_ble_client()
        client._client.disconnect.side_effect = TimeoutError(
            SENSITIVE_DIAGNOSTIC_CANARY
        )

        with self.assertLogs(client_module._LOGGER, level="DEBUG") as captured:
            await client.async_disconnect()

        self.assertIsNone(client._client)
        self.assertFalse(client.data.connected)
        client._publish.assert_called_once()
        self.assertEqual(
            captured.output,
            [f"DEBUG:{client_module.__name__}:Error while disconnecting LINAK DPI1C"],
        )

    async def test_setting_follow_up_does_not_reconnect_after_release(self) -> None:
        write_started = asyncio.Event()
        finish_write = asyncio.Event()

        async def write_name(*_args, **_kwargs) -> None:
            write_started.set()
            await finish_write.wait()

        client = self._client()
        client._async_ble_device = AsyncMock(return_value=object())
        original = _fake_ble_client()
        original.write_gatt_char.side_effect = write_name
        client._client = original
        client.data.connected = True
        replacement = _fake_ble_client()
        connect = AsyncMock(return_value=replacement)

        with patch.object(client_module, "establish_connection", connect):
            set_name = asyncio.create_task(client.async_set_name("New Desk"))
            await write_started.wait()
            release = asyncio.create_task(client.async_release_connection())
            await asyncio.sleep(0)
            self.assertTrue(client.released)
            finish_write.set()
            await asyncio.gather(set_name, release)

            self.assertTrue(client.released)
            self.assertIsNone(client._client)
            connect.assert_not_awaited()
            original.disconnect.assert_awaited_once()
            original.write_gatt_char.assert_awaited_once_with(
                client_module.CONFIG_CHAR_UUID,
                client_module.command_name_write("New Desk"),
                response=False,
            )
            replacement.write_gatt_char.assert_not_awaited()

            await client.async_set_name("Other Desk")
            connect.assert_awaited_once()
            self.assertFalse(client.released)

    async def test_setting_follow_up_reads_use_existing_connection(self) -> None:
        cases = (
            (
                "async_set_keylock",
                True,
                client_module.command_set_keylock(0x01, 0x0A),
                client_module.command_keylock_read(),
            ),
            (
                "async_set_one_touch",
                True,
                client_module.command_set_one_touch(True),
                client_module.command_one_touch_read(),
            ),
            (
                "async_set_name",
                "New Desk",
                client_module.command_name_write("New Desk"),
                client_module.command_name_read(),
            ),
        )
        for method, value, write, read in cases:
            with self.subTest(method=method):
                client = self._client()
                ble_client = _fake_ble_client()
                client._client = ble_client
                client.data.connected = True

                await getattr(client, method)(value)

                self.assertEqual(
                    [call.args for call in ble_client.write_gatt_char.await_args_list],
                    [
                        (client_module.CONFIG_CHAR_UUID, write),
                        (client_module.CONFIG_CHAR_UUID, read),
                    ],
                )

    async def test_set_name_over_the_controller_limit_writes_nothing(self) -> None:
        client = self._client()
        client._write_config = AsyncMock()

        with self.assertRaises(ValueError):
            await client.async_set_name("1234567890123")

        client._write_config.assert_not_awaited()

    def test_preset_height_follows_a_base_change_and_a_cleared_slot(self) -> None:
        client = self._client()
        client._config_callback(None, bytearray.fromhex("0103016419"))
        client._config_callback(None, bytearray.fromhex("0105020000d007"))
        self.assertEqual(client.data.preset_heights[2], 85.0)

        client._config_callback(None, bytearray.fromhex("010301401f"))
        self.assertEqual(client.data.preset_heights[2], 100.0)

        client._config_callback(None, bytearray.fromhex("0103020100"))
        self.assertIsNone(client.data.preset_heights[2])

    @patch.object(client_module, "MOVE_SETTLE_DELAY", 0.0)
    async def test_low_calibration_reply_is_not_a_cleared_preset(self) -> None:
        client = self._client()
        del client._write_move
        client._client = _fake_ble_client()
        self._record_dormant_move_tasks(client)
        client._handle_status(bytes.fromhex("a00f0000"))
        client._config_callback(None, bytearray.fromhex("0105010000d007"))

        client._config_callback(None, bytearray.fromhex("0103016400"))

        self.assertEqual(client.data.height_base_cm, 1.0)
        self.assertEqual(client.data.preset_raw_heights[1], 2000)
        await client.async_move_to_height(61.0)
        self.assertEqual(
            _move_payloads(
                call.args for call in client._client.write_gatt_char.await_args_list
            )[-1],
            (6000).to_bytes(2, "little"),
        )

    async def test_calibration_never_writes_the_cleared_preset_bytes(self) -> None:
        client = self._client()
        client._write_config = AsyncMock()
        client.data.moving = False
        client.data.raw_height = 1229

        await client.async_set_measured_height(12.3)
        await client.async_apply_measured_height()

        client._write_config.assert_awaited_once_with(
            client_module.command_set_current_height(0.02)
        )
        self.assertEqual(client.data.height_base_cm, 0.02)

    async def test_saved_and_deleted_preset_heights(self) -> None:
        client = self._client()
        client._set_height_base(65.0)
        client.data.height_cm = 90.0

        async def base_changes_during_write(_payload) -> None:
            client._set_height_base(80.0)

        client._write_config = AsyncMock(side_effect=base_changes_during_write)
        await client.async_save_preset(0)
        self.assertEqual(client.data.preset_heights[0], 105.0)

        await client.async_delete_preset(0)
        self.assertEqual(
            (client.data.preset_raw_heights[0], client.data.preset_heights[0]),
            (None, None),
        )

    async def test_lock_turned_off_elsewhere_keeps_its_timeout(self) -> None:
        client = self._client()
        client._config_callback(None, bytearray.fromhex("01040102068f"))
        self.assertTrue(client.data.keylock_enabled)

        client._config_callback(None, bytearray.fromhex("010401000a8f"))

        self.assertFalse(client.data.keylock_enabled)
        self.assertEqual(
            (client.data.keylock_mode, client.data.keylock_timeout), (0x02, 10)
        )

    async def test_one_touch_keeps_the_other_desk_settings(self) -> None:
        for other in (0x00, 0x04, 0x80, 0x01):
            with self.subTest(other=other):
                client = self._client()
                client._write_config = AsyncMock()
                reply = "010b%02x01000000000078563412"
                client._config_callback(None, bytearray.fromhex(reply % (other | 0x18)))
                self.assertTrue(client.data.one_touch_enabled)

                await client.async_set_one_touch(False)
                client._write_config.assert_awaited_once_with(
                    bytes((0x7F, 0x88, 0x80, other, 1, 2, 3, 4, 5, 6))
                )
                client._config_callback(None, bytearray.fromhex(reply % other))
                self.assertFalse(client.data.one_touch_enabled)

    async def test_locked_panel_shows_as_locked_and_keeps_the_chosen_mode(self) -> None:
        client = self._client()
        client._write_config = AsyncMock()
        client._config_callback(None, bytearray.fromhex("01040102068f"))
        client._config_callback(None, bytearray.fromhex("01040100068f"))
        self.assertFalse(client.data.keylock_enabled)
        client._config_callback(None, bytearray.fromhex("01040103008f"))
        self.assertTrue(client.data.keylock_enabled)

        await client.async_set_keylock(True)

        client._write_config.assert_awaited_once_with(
            client_module.command_set_keylock(0x02, 6)
        )

    async def test_keylock_off_then_on_reuses_mode_and_timeout(self) -> None:
        client = self._client()
        client._write_config = AsyncMock()

        await client.async_set_keylock(True, mode=0x02, timeout=6)
        await client.async_set_keylock(False)
        await client.async_set_keylock(True)

        self.assertEqual(
            [call.args[0].hex() for call in client._write_config.await_args_list],
            ["7f3f80000206", "7f3f80000000", "7f3f80000206"],
        )


class LinakDpi1cCoordinatorRuntimeTest(unittest.IsolatedAsyncioTestCase):
    def _coordinator(self):
        hass = _FakeHass()
        entry = _FakeEntry()
        client = client_module.LinakDpi1cClient(hass, **entry.data)
        coordinator = coordinator_module.LinakDpi1cCoordinator(hass, entry, client)
        publications = []

        def record_publication(data) -> None:
            publications.append((data.connected, coordinator.update_interval))

        coordinator.async_set_updated_data = Mock(side_effect=record_publication)
        return coordinator, publications

    def _connect_fake_client(self, coordinator):
        client = coordinator.client
        ble_client = _fake_ble_client()
        client._client = ble_client
        client.data.connected = True
        ble_client.disconnect.side_effect = lambda: client._disconnected_callback(
            ble_client
        )
        return ble_client

    def test_unexpected_disconnect_publishes_with_reconnect_interval(self) -> None:
        coordinator, publications = self._coordinator()
        ble_client = self._connect_fake_client(coordinator)

        coordinator.client._disconnected_callback(ble_client)

        self.assertEqual(publications, [(False, timedelta(seconds=10))])

    async def test_failed_reconnect_restores_normal_interval(self) -> None:
        coordinator, publications = self._coordinator()
        ble_client = self._connect_fake_client(coordinator)
        client = coordinator.client

        async def refresh() -> None:
            client._publish()
            raise client_module.LinakDpi1cError("Connection unavailable")

        client.async_refresh = AsyncMock(side_effect=refresh)
        client._disconnected_callback(ble_client)

        with self.assertRaisesRegex(coordinator_module.UpdateFailed, "unavailable"):
            await coordinator._async_update_data()

        self.assertEqual(
            publications,
            [(False, timedelta(seconds=10)), (False, timedelta(minutes=5))],
        )
        self.assertEqual(coordinator.update_interval, timedelta(minutes=5))

        replacement = self._connect_fake_client(coordinator)
        client._disconnected_callback(replacement)
        self.assertEqual(publications[-1], (False, timedelta(minutes=5)))

    async def _drop_during_status_read(
        self, coordinator, *, error=client_module.BleakError, error_first=False
    ) -> None:
        client = coordinator.client
        client._async_ble_device = AsyncMock(return_value=object())
        ble_client = _fake_ble_client()

        async def read_status(_characteristic):
            ble_client.is_connected = False
            if not error_first:
                client._disconnected_callback(ble_client)
            raise error("Disconnected")

        ble_client.read_gatt_char = read_status
        with (
            patch.object(
                client_module,
                "establish_connection",
                AsyncMock(return_value=ble_client),
            ),
            self.assertRaises((coordinator_module.UpdateFailed, TimeoutError)),
        ):
            await coordinator._async_update_data()
        if error_first:
            client._disconnected_callback(ble_client)

    async def _refresh_over_new_connection(self, coordinator, refresh):
        client = coordinator.client
        client._async_ble_device = AsyncMock(return_value=object())
        ble_client = _fake_ble_client()
        ble_client.read_gatt_char = AsyncMock(return_value=bytes.fromhex("d0070000"))
        with patch.object(
            client_module, "establish_connection", AsyncMock(return_value=ble_client)
        ):
            await refresh()
        return ble_client

    async def test_loss_during_quick_refresh_restores_normal_interval(self) -> None:
        for error in (client_module.BleakError, TimeoutError):
            for error_first in (False, True):
                with self.subTest(error=error.__name__, error_first=error_first):
                    coordinator, publications = self._coordinator()
                    ble_client = self._connect_fake_client(coordinator)
                    coordinator.client._disconnected_callback(ble_client)
                    self.assertEqual(publications[-1], (False, timedelta(seconds=10)))

                    await self._drop_during_status_read(
                        coordinator, error=error, error_first=error_first
                    )

                    self.assertFalse(coordinator.client.data.connected)
                    self.assertEqual(coordinator.update_interval, timedelta(minutes=5))

    async def test_only_regular_refresh_allows_another_quick_refresh(self) -> None:
        coordinator, publications = self._coordinator()
        client = coordinator.client
        client._disconnected_callback(self._connect_fake_client(coordinator))
        self.assertEqual(publications[-1], (False, timedelta(seconds=10)))

        quick = await self._refresh_over_new_connection(
            coordinator, coordinator._async_update_data
        )
        client._disconnected_callback(quick)
        self.assertEqual(publications[-1], (False, timedelta(minutes=5)))

        regular = await self._refresh_over_new_connection(
            coordinator, coordinator._async_update_data
        )
        client._disconnected_callback(regular)
        self.assertEqual(publications[-1], (False, timedelta(seconds=10)))

    async def test_release_allows_another_quick_refresh(self) -> None:
        coordinator, publications = self._coordinator()
        client = coordinator.client
        client._disconnected_callback(self._connect_fake_client(coordinator))
        await self._drop_during_status_read(coordinator)

        await client.async_release_connection()
        resumed = await self._refresh_over_new_connection(
            coordinator, client.async_resume_connection
        )
        client._disconnected_callback(resumed)

        self.assertEqual(publications[-1], (False, timedelta(seconds=10)))

    async def test_failed_resume_preserves_pending_quick_refresh(self) -> None:
        coordinator, publications = self._coordinator()
        client = coordinator.client
        ble_client = self._connect_fake_client(coordinator)
        client._disconnected_callback(ble_client)
        client._async_ble_device = AsyncMock(return_value=object())
        replacement = _fake_ble_client()
        replacement.start_notify.side_effect = client_module.BleakError("Disconnected")

        with (
            patch.object(
                client_module,
                "establish_connection",
                AsyncMock(return_value=replacement),
            ),
            self.assertRaises(client_module.LinakDpi1cError),
        ):
            await client.async_resume_connection()

        self.assertEqual(len(publications), 2)
        self.assertEqual(publications[-1], (False, timedelta(seconds=10)))

    async def test_loss_during_regular_refresh_requests_quick_refresh(self) -> None:
        for error_first in (False, True):
            with self.subTest(error_first=error_first):
                coordinator, _ = self._coordinator()

                await self._drop_during_status_read(
                    coordinator, error_first=error_first
                )

                self.assertEqual(coordinator.update_interval, timedelta(seconds=10))

    async def test_release_and_shutdown_publish_with_normal_interval(self) -> None:
        for action in ("release", "shutdown"):
            for already_disconnected in (False, True):
                with self.subTest(
                    action=action, already_disconnected=already_disconnected
                ):
                    coordinator, publications = self._coordinator()
                    ble_client = self._connect_fake_client(coordinator)
                    if already_disconnected:
                        coordinator.client._disconnected_callback(ble_client)
                        publications.clear()

                    if action == "release":
                        await coordinator.client.async_release_connection()
                    else:
                        await coordinator.async_shutdown()

                    self.assertTrue(publications)
                    self.assertEqual(set(publications), {(False, timedelta(minutes=5))})

    async def test_disconnect_during_setup_keeps_normal_interval(self) -> None:
        coordinator, publications = self._coordinator()
        client = coordinator.client
        client._async_ble_device = AsyncMock(return_value=object())
        ble_client = _fake_ble_client()

        async def write_config(_characteristic, payload, *, response) -> None:
            if payload == client_module.command_one_touch_read():
                ble_client.is_connected = False
                client._disconnected_callback(ble_client)

        ble_client.write_gatt_char.side_effect = write_config
        with (
            patch.object(
                client_module,
                "establish_connection",
                AsyncMock(return_value=ble_client),
            ),
            self.assertRaises(client_module.LinakDpi1cError),
        ):
            await client._async_client()

        self.assertIsNone(client._client)
        self.assertTrue(publications)
        self.assertEqual(set(publications), {(False, timedelta(minutes=5))})

    async def test_command_reconnect_restores_normal_interval(self) -> None:
        coordinator, publications = self._coordinator()
        client = coordinator.client
        old_client = self._connect_fake_client(coordinator)
        client._disconnected_callback(old_client)
        client._async_ble_device = AsyncMock(return_value=object())
        replacement = _fake_ble_client()

        with patch.object(
            client_module, "establish_connection", AsyncMock(return_value=replacement)
        ):
            await client.async_set_name("New Desk")

        self.assertIs(client._client, replacement)
        self.assertEqual(publications[0], (False, timedelta(seconds=10)))
        self.assertEqual(set(publications[1:]), {(True, timedelta(minutes=5))})

        publication_count = len(publications)
        client._disconnected_callback(old_client)

        self.assertEqual(len(publications), publication_count)
        self.assertTrue(client.data.connected)
        self.assertEqual(publications[-1], (True, timedelta(minutes=5)))

    async def test_shutdown_stops_coordinator_before_disconnecting_client(self) -> None:
        entry = _FakeEntry()
        client = SimpleNamespace(
            address="02:00:00:00:AA:01",
            device_name="Desk",
            _data_callback=None,
        )
        coordinator = coordinator_module.LinakDpi1cCoordinator(
            _FakeHass(), entry, client
        )

        async def disconnect() -> None:
            self.assertTrue(coordinator._base_shutdown_complete)

        client.async_disconnect = AsyncMock(side_effect=disconnect)

        await coordinator.async_shutdown()

        self.assertEqual(entry.unload_callbacks, [coordinator.async_shutdown])
        client.async_disconnect.assert_awaited_once()


@contextmanager
def _patched_entry_setup(coordinator_class):
    fake_coordinator_module = ModuleType("custom_components.linak_dpi1c.coordinator")
    fake_coordinator_module.LinakDpi1cCoordinator = coordinator_class
    forward_setups = AsyncMock()
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_forward_entry_setups=forward_setups)
    )

    with (
        patch.object(client_module, "LinakDpi1cClient", Mock()),
        patch.dict(
            sys.modules,
            {"custom_components.linak_dpi1c.coordinator": fake_coordinator_module},
        ),
    ):
        yield hass, _FakeEntry(), forward_setups


class IntegrationSetupRuntimeTest(unittest.IsolatedAsyncioTestCase):
    def test_first_refresh_timeout_covers_discovery_connection_and_reads(self) -> None:
        connection_timeout = 20.0
        first_reads_margin = 10.0

        self.assertGreaterEqual(
            integration_module.FIRST_REFRESH_TIMEOUT,
            client_module.ADDITIONAL_DISCOVERY_TIMEOUT
            + connection_timeout
            + first_reads_margin,
        )

    async def test_diagnostics_ready_after_all_platforms(self):
        class FakeCoordinator:
            def __init__(self, hass, entry, client):
                self.client = client

            async def async_config_entry_first_refresh(self):
                pass

        async def forward(entry, platforms):
            self.assertIn("event", platforms)
            entry.runtime_data.client.observations.mark_ready.assert_not_called()

        with _patched_entry_setup(FakeCoordinator) as (hass, entry, forward_setups):
            forward_setups.side_effect = forward
            self.assertTrue(await integration_module.async_setup_entry(hass, entry))
            forward_setups.assert_awaited_once()
            entry.runtime_data.client.observations.mark_ready.assert_called_once_with()

    async def test_first_refresh_failure_passes_entry_and_skips_platforms(self) -> None:
        constructed_with_entry = None

        class FakeCoordinator:
            def __init__(self, hass, entry, client) -> None:
                nonlocal constructed_with_entry
                constructed_with_entry = entry

            async def async_config_entry_first_refresh(self) -> None:
                raise RuntimeError("refresh failed")

        with _patched_entry_setup(FakeCoordinator) as (hass, entry, forward_setups):
            with self.assertRaisesRegex(RuntimeError, "refresh failed"):
                await integration_module.async_setup_entry(hass, entry)

        self.assertIs(constructed_with_entry, entry)
        forward_setups.assert_not_awaited()

    async def test_first_refresh_timeout_raises_not_ready_and_cancels_refresh(
        self,
    ) -> None:
        refresh_cancelled = asyncio.Event()

        class FakeCoordinator:
            def __init__(self, hass, *args) -> None:
                pass

            async def async_config_entry_first_refresh(self) -> None:
                try:
                    await asyncio.Event().wait()
                finally:
                    refresh_cancelled.set()

        with (
            patch.object(integration_module, "FIRST_REFRESH_TIMEOUT", 0.01),
            _patched_entry_setup(FakeCoordinator) as (hass, entry, forward_setups),
        ):
            raised = None
            try:
                await asyncio.wait_for(
                    integration_module.async_setup_entry(hass, entry),
                    timeout=0.25,
                )
            except Exception as err:
                raised = err

        self.assertIsInstance(raised, ConfigEntryNotReady)
        self.assertIsInstance(raised.__cause__, TimeoutError)
        self.assertTrue(refresh_cancelled.is_set())
        forward_setups.assert_not_awaited()


def _import_platform(platform: str, extra_surface=None) -> ModuleType:
    from dataclasses import dataclass

    @dataclass(frozen=True, kw_only=True)
    class Description:
        key: str
        translation_key: str | None = None
        name: str | None = None
        icon: str | None = None
        entity_category: str | None = None
        event_types: list[str] | None = None
        native_unit_of_measurement: str | None = None
        suggested_display_precision: int | None = None
        state_class: str | None = None

    class CoordinatorEntity:
        def __class_getitem__(cls, _item):
            return cls

        def __init__(self, coordinator) -> None:
            self.coordinator = coordinator

        @property
        def available(self):
            return self.coordinator.last_update_success

        async def async_added_to_hass(self):
            pass

    surface = {
        "homeassistant.components.sensor": {
            "SensorEntity": type("SensorEntity", (), {}),
            "SensorEntityDescription": Description,
            "SensorStateClass": SimpleNamespace(MEASUREMENT="measurement"),
        },
        "homeassistant.components.event": {"EventEntityDescription": Description},
        "homeassistant.components.select": {
            "SelectEntity": type("SelectEntity", (), {}),
            "SelectEntityDescription": Description,
        },
        "homeassistant.components.switch": {
            "SwitchEntity": type("SwitchEntity", (), {}),
            "SwitchEntityDescription": Description,
        },
        "homeassistant.helpers.device_registry": {"CONNECTION_BLUETOOTH": "bluetooth"},
        "homeassistant.helpers.entity": {
            "DeviceInfo": dict,
            "EntityDescription": Description,
        },
        "homeassistant.helpers.entity_platform": {
            "AddConfigEntryEntitiesCallback": object,
        },
    }
    for name, members in (extra_surface or {}).items():
        surface.setdefault(name, {}).update(members)
    modules = {name: ModuleType(name) for name in surface}
    for name, members in surface.items():
        modules[name].__dict__.update(members)

    with (
        patch.dict(sys.modules, modules),
        patch.object(
            sys.modules["homeassistant.const"],
            "EntityCategory",
            SimpleNamespace(CONFIG="config", DIAGNOSTIC="diagnostic"),
            create=True,
        ),
        patch.object(
            sys.modules["homeassistant.const"],
            "UnitOfLength",
            SimpleNamespace(CENTIMETERS="cm"),
            create=True,
        ),
        patch.object(
            sys.modules["homeassistant.helpers.update_coordinator"],
            "CoordinatorEntity",
            CoordinatorEntity,
            create=True,
        ),
    ):
        return importlib.import_module(f"custom_components.linak_dpi1c.{platform}")


class LinakDpi1cEntityRuntimeTest(unittest.IsolatedAsyncioTestCase):
    def _coordinator(self):
        client = client_module.LinakDpi1cClient(
            _FakeHass(), "02:00:00:00:AA:01", "Desk"
        )
        return coordinator_module.LinakDpi1cCoordinator(
            client.hass, _FakeEntry(), client
        )

    async def test_keylock_selects_show_and_change_their_own_setting(self) -> None:
        select = _import_platform("select")
        coordinator = self._coordinator()
        coordinator.data = coordinator.client.data
        coordinator.client._write_config = AsyncMock()
        mode, timeout = (
            select.LinakDpi1cSelect(coordinator, description)
            for description in select.SELECTS
        )
        self.assertEqual(
            (mode.current_option, timeout.current_option),
            ("Double tap, second press to drive", "10s"),
        )

        await mode.async_select_option("Double tap")
        await timeout.async_select_option("6s")

        self.assertEqual(
            [
                call.args[0].hex()
                for call in coordinator.client._write_config.await_args_list
            ],
            ["7f3f8000020a", "7f3f80000206"],
        )
        self.assertEqual(
            (mode.current_option, timeout.current_option), ("Double tap", "6s")
        )

    async def test_connection_switch_is_updated_after_every_turn(self) -> None:
        switch = _import_platform("switch")
        coordinator = self._coordinator()
        entity = switch.LinakDpi1cConnectionSwitch(
            coordinator, switch.CONNECTION_DESCRIPTION
        )
        published = []
        coordinator.async_set_updated_data = lambda _data: published.append(
            entity.is_on
        )
        ble_client = _fake_ble_client()
        ble_client.read_gatt_char = AsyncMock(return_value=bytes.fromhex("d0070000"))
        coordinator.client._async_ble_device = AsyncMock(return_value=object())

        with patch.object(
            client_module, "establish_connection", AsyncMock(return_value=ble_client)
        ):
            for step, turn, is_on in (
                ("off without a desk", entity.async_turn_off, False),
                ("on and connect", entity.async_turn_on, True),
                ("on while connected", entity.async_turn_on, True),
                ("off while connected", entity.async_turn_off, False),
            ):
                with self.subTest(step):
                    published.clear()
                    await turn()
                    self.assertEqual(published[-1:], [is_on])


class _CommandTestCase(unittest.IsolatedAsyncioTestCase):
    CTRL = "99fa0002-338a-1024-8a49-009c0215f78a"
    MOVE = "99fa0031-338a-1024-8a49-009c0215f78a"
    STOP = (CTRL, b"\xff\x00")
    END = (MOVE, b"\x01\x80")
    TARGET = (MOVE, b"\xa0\x0f")  # 100 cm

    def setUp(self):
        self.client = client_module.LinakDpi1cClient(_FakeHass(), "test", "Desk")
        self.ble = _fake_ble_client()
        self.client._client = self.ble
        self.client._status_callback(None, _status(2000, 0))
        self.events = []
        self.client.observations.subscribe("ha_motion_command", self.events.append)
        self.addAsyncCleanup(self.client.async_disconnect)

    def stages(self, stage):
        self.client.observations.mark_ready()
        return [e.attributes for e in self.events if e.event_type == stage]

    def results(self, *reasons):
        requests = self.stages("requested")
        finished = self.stages("finished")
        ids = [r["request_id"] for r in requests]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertCountEqual(ids, [f["request_id"] for f in finished])
        ordered = sorted(finished, key=lambda f: ids.index(f["request_id"]))
        self.assertEqual([f["reason"] for f in ordered], list(reasons))
        return ordered

    def wire(self):
        writes = self.ble.write_gatt_char.await_args_list
        for call in writes:
            self.assertEqual(call.kwargs, {"response": False})
        return [call.args for call in writes]


class CommandRuntimeTest(_CommandTestCase):
    async def test_command_ownership(self):
        client = self.client
        client.data.preset_raw_heights[3] = 4000
        async with client._movement_lock:
            old = asyncio.create_task(client.async_move_down())
            await asyncio.sleep(0)
            new = asyncio.create_task(client.async_move_to_preset(3))
            await asyncio.sleep(0)
        await asyncio.gather(old, new)
        client._status_callback(None, _status(4000, 0))  # Before the loop can stop.
        await client.async_move_to_preset(3)
        first, second, third = self.results("replaced", "replaced", "arrived")
        self.assertEqual(first["transmission"], "not_attempted")
        self.assertEqual([second["preset"], third["preset"]], [4, 4])
        self.assertEqual(second["target_count"], 1)
        self.assertEqual(third["target_count"], 0)
        self.assertEqual(
            self.wire(), [self.TARGET, self.STOP, self.END, self.STOP, self.END]
        )
        self.assertEqual(
            [(s["request_id"], s.get("stop_reason")) for s in self.stages("sent")],
            [(second["request_id"], None)]
            + [
                (third["request_id"], purpose)
                for purpose in ("restart", "restart", "arrival", "arrival")
            ],
        )

    async def test_command_ownership_cancel_before_loop_starts(self):
        await self.client.async_move_up()
        await self.client.async_stop()
        movement, stop = self.results("cancelled", "stopped")
        self.assertEqual(movement["command_type"], "up")
        self.assertEqual(stop["command_type"], "stop")
        self.assertEqual(stop["manual_stop_target_result"], "not_attempted")
        self.assertEqual(self.wire(), [(self.MOVE, b"\x64\x19"), self.STOP, self.END])

    async def test_command_ownership_replaced_during_first_write(self):
        started = asyncio.Event()
        resume = asyncio.Event()

        async def pause(*args, **kwargs):
            if not started.is_set():
                started.set()
                await resume.wait()

        self.ble.write_gatt_char.side_effect = pause
        move = asyncio.create_task(self.client.async_move_to_height(100))
        await asyncio.wait_for(started.wait(), 1)
        stop = asyncio.create_task(self.client.async_stop())
        await asyncio.sleep(0)
        resume.set()
        await asyncio.gather(move, stop)
        old, new = self.results("replaced", "stopped")
        self.assertEqual(old["interrupted_stop_result"], "sent")
        self.assertEqual(new["manual_stop_target_result"], "sent")
        self.assertEqual(
            self.wire(),
            [
                self.TARGET,
                self.STOP,
                self.END,
                self.STOP,
                (self.MOVE, b"\xd0\x07"),
                self.END,
            ],
        )

    async def test_command_ownership_disconnect_and_panel(self):
        await self.client.async_move_up()
        self.client._status_callback(None, _status(2000, -1))
        await asyncio.sleep(0)
        await self.client.async_move_down()
        task = self.client._move_task
        self.client._disconnected_callback(self.ble)
        await asyncio.gather(task, return_exceptions=True)
        self.results("physical_override", "disconnected")
        self.assertEqual(self.wire(), [(self.MOVE, b"\x64\x19"), (self.MOVE, b"\0\0")])

    async def test_command_wire_parity(self):
        async def arrive(*args, **kwargs):
            if self.ble.write_gatt_char.await_count == 3:
                self.client._status_callback(None, _status(4000, 0))

        self.ble.write_gatt_char.side_effect = arrive
        await self.client.async_move_to_height(100)
        await self.client._move_task
        (result,) = self.results("arrived")
        self.assertEqual(self.wire(), [self.TARGET] * 3 + [self.STOP, self.END])
        self.assertEqual(result["target_count"], 3)
        self.assertEqual(result["arrival_heartbeat_result"], "sent")
        sent = self.stages("sent")
        self.assertEqual(
            [s["write_type"] for s in sent], ["target", "stop", "heartbeat"]
        )
        self.assertLess(sent[0]["sent_at"], result["last_target_sent_at"])
        self.assertLess(result["last_target_sent_at"], sent[1]["attempted_at"])

    async def test_command_wire_parity_manual_stop_partial_failure(self):
        self.client.data.speed = 2
        self.ble.write_gatt_char.side_effect = [
            None,
            client_module.BleakError(SENSITIVE_DIAGNOSTIC_CANARY),
        ]
        with self.assertRaisesRegex(
            HomeAssistantError, "^Failed to write BLE command$"
        ):
            await self.client.async_stop()
        self.assertEqual(self.wire(), [self.STOP, (self.MOVE, b"\x02\x08")])
        (result,) = self.results("unknown")
        self.assertEqual(result["transmission"], "unknown")
        self.assertEqual(result["manual_stop_result"], "sent")
        self.assertEqual(result["manual_stop_target_result"], "failed")
        self.assertEqual(result["manual_heartbeat_result"], "not_attempted")
        self.assertNotIn(SENSITIVE_DIAGNOSTIC_CANARY, repr(self.events))

    async def test_command_wire_parity_cancellation(self):
        started = asyncio.Event()

        async def block(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        self.ble.write_gatt_char.side_effect = block
        task = asyncio.create_task(self.client.async_move_to_height(100))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        (result,) = self.results("unknown")
        self.assertEqual(result["target_result"], "cancelled")
        self.assertEqual(result["transmission"], "unknown")
        self.assertEqual(result["target_count"], 0)
        self.assertIn("target_attempted_at", result)
        self.assertFalse(self.stages("sent"))
        self.assertEqual(self.wire(), [self.TARGET])

    async def test_command_ownership_timeout_and_missing_preset(self):
        with self.assertRaises(HomeAssistantError):
            await self.client.async_move_to_preset(0)
        with patch.object(client_module, "MOVE_START_TIMEOUT", 0):
            await self.client.async_move_to_height(100)
            await self.client._move_task
        preset, move = self.results("not_sent", "timeout")
        self.assertEqual(preset["preset"], 1)
        self.assertEqual(move["timeout_stop_result"], "sent")
        self.assertEqual(self.wire(), [self.TARGET, self.STOP, self.END])

    async def test_command_wire_parity_recording_failure(self):
        self.client.observations.mark_ready()
        self.client.observations.emit = Mock(side_effect=RuntimeError("private"))
        self.ble.write_gatt_char.side_effect = [None, None, None, TimeoutError()]
        await self.client.async_stop()
        with self.assertRaises(TimeoutError):
            await self.client.async_move_up()
        self.assertEqual(
            self.wire(),
            [self.STOP, (self.MOVE, b"\xd0\x07"), self.END, (self.MOVE, b"\x64\x19")],
        )

    async def test_command_reconnect_preserves_request(self):
        self.ble.is_connected = False
        self.client._async_ble_device = AsyncMock(return_value=object())
        replacement = _fake_ble_client()
        with patch.object(
            client_module, "establish_connection", return_value=replacement
        ):
            await self.client.async_move_to_height(100)
        await self.client.async_disconnect()
        (move,) = self.results("disconnected")
        self.assertEqual(move["target_count"], 1)
        self.assertEqual(len(self.stages("sent")), 1)
        self.assertEqual(self.stages("sent")[0]["request_id"], move["request_id"])

    async def test_command_unavailable_and_internal_control(self):
        self.client._async_ble_device = AsyncMock(return_value=None)
        self.ble.is_connected = False
        with self.assertRaises(HomeAssistantError):
            await self.client.async_move_down()
        (move,) = self.results("communication_failure")
        self.assertEqual(move["transmission"], "not_attempted")
        self.ble.is_connected = True
        await self.client._async_write_setup_target(_move_request(self.client, 80))
        self.assertEqual(len(self.stages("requested")), 1)
        internal = self.stages("finished")[1]
        self.assertEqual(internal["command_type"], "internal")
        self.assertEqual(internal["arrival_heartbeat_result"], "sent")
        self.assertEqual(
            {s["request_id"] for s in self.stages("sent")}, {internal["request_id"]}
        )

    async def test_command_wire_parity_failure_after_success(self):
        self.ble.write_gatt_char.side_effect = [None, client_module.BleakError()]
        await self.client.async_move_to_height(100)
        with self.assertLogs(client_module.__name__, level="ERROR"):
            await self.client._move_task
        (move,) = self.results("unknown")
        self.assertEqual(move["target_result"], "failed")
        self.assertEqual(move["target_count"], 1)
        self.assertEqual(move["last_target_sent_at"], self.stages("sent")[0]["sent_at"])
        self.assertLess(move["last_target_sent_at"], move["target_attempted_at"])
        self.assertEqual(self.wire(), [self.TARGET, self.TARGET])

    async def test_command_ownership_arrival_write_timeout(self):
        async def arrive(*args, **kwargs):
            if args == self.END:
                raise TimeoutError

        self.ble.write_gatt_char.side_effect = arrive
        await self.client.async_move_to_height(100)
        self.client._status_callback(None, _status(4000, 0))
        with self.assertRaises(TimeoutError):
            await self.client._move_task
        (move,) = self.results("unknown")
        self.assertEqual(move["arrival_stop_result"], "sent")
        self.assertEqual(move["arrival_heartbeat_result"], "failed")
        self.assertEqual(self.wire(), [self.TARGET, self.STOP, self.END])

    async def test_command_overlap_after_control_reconnect(self):
        now = 500
        self.client.observations.now_ms = lambda: now
        self.ble.is_connected = False
        replacement = _DiagnosticBle()
        self.client._async_ble_device = AsyncMock(return_value=object())
        with patch.object(
            client_module, "establish_connection", return_value=replacement
        ):
            await self.client.async_move_to_height(100)
        overlap = self.client.observations.overlap
        self.assertEqual(overlap(499, 500)["command_overlap"], "unknown")
        now = 3000
        rollbacks = []
        self.client.observations.subscribe("suspected_rollback", rollbacks.append)
        replacement.status(2000, 1)
        replacement.status(2200, 1)
        replacement.status(2100, -1)
        replacement.status(1800, 0)
        sent = self.stages("sent")[0]
        self.assertEqual(rollbacks[0].attributes["request_id"], sent["request_id"])
        self.assertEqual(rollbacks[0].attributes["sent_at"], sent["sent_at"])
        self.assertEqual(rollbacks[0].attributes["write_type"], "target")


class TargetGapTest(_CommandTestCase):
    def setUp(self):
        super().setUp()
        self.now = 10_000_999_999
        self.enterContext(
            patch.object(client_module, "monotonic_ns", lambda: self.now, create=True)
        )
        self.enterContext(
            patch.object(client_module, "monotonic", lambda: self.now / 1e9)
        )
        self.yield_once = asyncio.sleep
        self.enterContext(patch.object(asyncio, "sleep", self.sleep))
        self.client.observations.now_ms = lambda: 0
        self.client.observations.mark_ready()

    async def sleep(self, delay):
        self.now += round(delay * 1e9)
        await self.yield_once(0)

    def reset_move(self):
        self.ble.write_gatt_char.reset_mock(side_effect=True)
        self.events.clear()
        self.client._client = self.ble
        self.ble.is_connected = True
        self.client._status_callback(None, _status(2000, 0))

    def calibrate(self, base):
        encoded = round(base * 100).to_bytes(2, "little")
        self.client._config_callback(None, bytearray(b"\x01\x03\x01" + encoded))

    async def test_calibration_during_refresh(self):
        client = self.client
        client._connection_generation = object()
        cases = [
            ([(3800, 0), 62, (3900, 0)], "arrived"),
            ([(3800, 0), 62], "arrived"),
            ([(4000, 0), 62, (3900, 0)], None),
            ([(4060, 1), 59.70, (4110, 0)], None),
            ([(3940, -1), 60.30, (3890, 0)], None),
        ]
        for first, second, direction, base, last in (
            (4060, 4090, 1, 59.70, 4110),
            (3940, 3910, -1, 60.30, 3890),
        ):
            for a, b in ((first, second), (second, first)):
                cases.append(
                    (
                        [(a, direction), (b, direction), base, (last, 0)],
                        "physical_override",
                    )
                )
        for updates, expected in cases:
            with self.subTest(updates=updates):
                await self._check_refresh_samples(updates, expected)

    async def _check_refresh_samples(self, updates, expected):
        client = self.client
        self.reset_move()
        self.calibrate(60)
        client._next_move_at = 0
        started, resume = asyncio.Event(), asyncio.Event()

        async def read(uuid):
            started.set()
            await resume.wait()
            return _status(2000, -1)  # Superseded by notifications.

        self.ble.read_gatt_char = AsyncMock(side_effect=read)
        async with asyncio.timeout(1):
            refresh = asyncio.create_task(client.async_refresh())
            await started.wait()
            request = asyncio.create_task(client.async_move_to_height(100))
            await self.yield_once(0)
            for update in updates:
                if isinstance(update, tuple):
                    client._status_callback(None, _status(*update))
                else:
                    self.calibrate(update)
            resume.set()
            await refresh
            await request
        control = [w for w in self.wire() if w[0] in (self.MOVE, self.CTRL)]
        if client._move_task:
            await client.async_stop()
        if expected is None:
            raw = round((100 - client.data.height_base_cm) * 100)
            self.assertEqual(control, [(self.MOVE, raw.to_bytes(2, "little"))])
            self.results("cancelled", "stopped")
        else:
            arrival = updates == [(3800, 0), 62]
            self.assertEqual(control, [self.STOP, self.END] if arrival else [])
            (result,) = self.results(expected)
            self.assertEqual(result["target_result"], "not_attempted")

    async def test_reconnect_calibration_uses_only_new_status(self):
        client = self.client
        client._status_callback(None, _status(3800, 0))
        self.ble.is_connected = False
        client._async_ble_device = AsyncMock(return_value=object())
        replacement = _fake_ble_client()

        async def notify(uuid, callback):
            if uuid == client_module.CONFIG_CHAR_UUID:
                callback(None, bytearray.fromhex("0103013818"))  # Base 62 cm.

        replacement.start_notify.side_effect = notify
        with patch.object(
            client_module, "establish_connection", return_value=replacement
        ):
            await client.async_move_to_height(100)
        self.assertEqual(
            [
                call.args
                for call in replacement.write_gatt_char.await_args_list
                if call.args[0] != client_module.CONFIG_CHAR_UUID
            ],
            [(self.MOVE, (3800).to_bytes(2, "little"))],
        )
        await client.async_stop()
        self.results("cancelled", "stopped")

    async def test_calibration_override_resumes_status_read(self):
        client = self.client
        await client.async_move_to_height(100)
        task = client._move_task
        client._status_callback(None, _status(3900, 1))
        self.calibrate(62)
        await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.wire(), [self.TARGET])
        self.results("physical_override")
        self.assertIsNotNone(client._status_resync_handle)

    async def test_calibration_ignores_stale_and_synthetic_positions(self):
        client = self.client
        client._connection_generation = object()
        client.data.raw_height = None
        self.calibrate(60)
        await client.async_move_down()
        self.assertEqual(self.wire(), [(self.MOVE, bytes(2))])
        await client.async_stop()
        self.reset_move()
        client._status_callback(None, _status(0, 0))
        await client.async_move_down()
        self.assertEqual(self.wire(), [self.STOP, self.END])
        self.results("arrived")

        for source in ("previous", "late_read", "before_stop"):
            with self.subTest(source=source):
                self.reset_move()
                old = client._connection_generation
                client._status_callback(None, _status(3800, -1))
                if source == "before_stop":
                    await client.async_stop()
                    self.events.clear()
                    self.ble.write_gatt_char.reset_mock()
                else:
                    client._connection_generation = object()
                async with client._operation_lock:
                    client._next_move_at = 0
                    request = asyncio.create_task(client.async_move_to_height(100))
                    await self.yield_once(0)
                    if source == "late_read":
                        client._handle_status_read(
                            _status(3800, -1),
                            client._status_notification_count,
                            "refresh",
                            self.ble,
                            old,
                        )
                    self.calibrate(62)
                await request
                self.assertEqual(self.wire(), [(self.MOVE, b"\xd8\x0e")])
                await client.async_stop()
                self.calibrate(60)

    async def test_target_intent_across_calibration(self):
        for kind, initial, raw in (
            ("up", 6000, 6500),
            ("down", 500, 0),
            ("preset", 2000, 3200),
            ("preset", 4200, 3200),
            ("height", 2000, 4000),
        ):
            for when in ("before", "during", "between"):
                with self.subTest(kind=kind, initial=initial, when=when):
                    await self._check_calibrated_target(kind, initial, raw, when)

    async def _check_calibrated_target(self, kind, initial, raw, when):
        client = self.client
        self.reset_move()
        self.calibrate(60)
        client._set_preset(0, 3200)
        client._status_callback(None, _status(initial, 0))
        client._next_move_at = 0
        actual = []
        after = 3800 if kind == "height" else raw

        def change():
            client._set_preset(0, 1500)
            self.calibrate(62)

        def write(uuid, payload, **kwargs):
            if uuid != self.MOVE or payload == self.END[1]:
                return
            actual.append(
                (
                    int.from_bytes(payload, "little"),
                    client._commands.current().target_height_cm,
                )
            )
            if len(actual) == 1 and when == "during":
                change()
            if len(actual) == 2:
                client._status_callback(None, _status(after, 0))

        self.ble.write_gatt_char.side_effect = write
        move = {
            "up": client.async_move_up,
            "down": client.async_move_down,
            "preset": lambda: client.async_move_to_preset(0),
            "height": lambda: client.async_move_to_height(100),
        }[kind]
        async with client._operation_lock:
            request = asyncio.create_task(move())
            await self.yield_once(0)
            if when == "before":
                change()
        await request
        if when == "between":
            change()
        shown = client.data.target_height_cm
        await client._move_task
        final = (after, 62 + after / 100)
        first = final if when == "before" else (raw, 60 + raw / 100)
        self.assertEqual(actual, [first, final])
        self.assertEqual(shown, final[1])
        self.assertEqual(self.stages("sent")[0]["target_height_cm"], first[1])
        (result,) = self.results("arrived")
        self.assertEqual(result["target_height_cm"], final[1])
        self.assertEqual(self.wire()[-2:], [self.STOP, self.END])

    async def test_override_uses_unrounded_target_and_exact_boundary(self):
        client = self.client
        await client.async_move_to_height(100.04)
        client._status_callback(None, _status(4051, 1))
        self.assertTrue(client._is_move_task_active())
        client._status_callback(None, _status(4054, 1))
        self.assertFalse(client._is_move_task_active())

    async def test_calibration_after_write_retires_repeats(self):
        for when in ("first", "repeat", "sleep"):
            for speed, reason in ((0, "arrived"), (1, "physical_override")):
                with self.subTest(when=when, speed=speed):
                    await self._check_repeat_retired(when, speed, reason)

    async def _check_repeat_retired(self, when, speed, reason):
        client = self.client
        self.reset_move()
        self.calibrate(60)
        client._next_move_at = 0

        def update():
            client._status_callback(None, _status(3900 if speed else 3800, speed))
            self.calibrate(62)
            client._status_callback(None, _status(3500, 0))
            self.calibrate(60)

        def write(*args, **kwargs):
            if (
                args == self.TARGET
                and when != "sleep"
                and self.ble.write_gatt_char.await_count
                == (1 if when == "first" else 2)
            ):
                update()

        self.ble.write_gatt_char.side_effect = write
        await client.async_move_to_height(100)
        task = client._move_task
        if when == "sleep":
            update()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.wire(), [self.TARGET] * (2 if when == "repeat" else 1))
        self.results(reason)

    def _use_restart_clock(self):
        loop = asyncio.get_running_loop()
        self.client.hass = SimpleNamespace(
            loop=SimpleNamespace(
                time=lambda: self.now / 1e9, call_later=loop.call_later
            ),
            async_create_task=asyncio.create_task,
        )

    async def test_first_write_handover(self):
        self._use_restart_clock()
        for action in ("replace", "arrived", "stop", "failure", "twice"):
            with self.subTest(action=action):
                await self._check_first_handover(action)

    async def _check_first_handover(self, action):
        client = self.client
        self.reset_move()
        client._next_move_at = 0
        started, resume = asyncio.Event(), asyncio.Event()
        times = []

        async def write(*args, **kwargs):
            times.append(self.now)
            if args == self.TARGET:
                started.set()
                await resume.wait()
            elif args == self.STOP and action == "failure" and len(times) == 2:
                raise client_module.BleakError()

        self.ble.write_gatt_char.side_effect = write
        async with asyncio.timeout(1):
            first = asyncio.create_task(client.async_move_to_height(100))
            await started.wait()
            client._status_callback(None, _status(3900, 1))
            client._status_callback(None, _status(4000, 0))
            stopped = self.now
            self.now += 250_000_000
            if action == "arrived":
                resume.set()
                await first
            if action == "twice":
                middle = asyncio.create_task(client.async_move_down())
                await self.yield_once(0)
            last = asyncio.create_task(
                client.async_stop() if action == "stop" else client.async_move_up()
            )
            await self.yield_once(0)
            resume.set()
            if action == "failure":
                with self.assertRaises(HomeAssistantError):
                    await first
            else:
                await first
            if action == "twice":
                await middle
            await last

        if action == "stop":
            self.assertEqual(
                self.wire(),
                [self.TARGET, self.STOP, self.END, self.STOP, self.TARGET, self.END],
            )
            first_result, _ = self.results("replaced", "stopped")
            self.assertEqual(first_result["interrupted_heartbeat_result"], "sent")
            return
        expected = [self.TARGET, self.STOP, self.END, (self.MOVE, b"\x64\x19")]
        if action == "failure":
            expected.insert(1, self.STOP)
        self.assertEqual(self.wire(), expected)
        if action == "arrived":
            self.assertEqual(times[1], times[2])
            self.assertAlmostEqual(times[3] - stopped, 700_000_000, delta=1)
        else:
            self.assertEqual(times[-2] - times[-3], 100_000_000)
            self.assertEqual(times[-1] - times[-2], 2_000_000_000)
        await client.async_stop()
        reason = {"arrived": "arrived", "failure": "unknown"}.get(action, "replaced")
        results = self.results(
            reason, *(["replaced"] if action == "twice" else []), "cancelled", "stopped"
        )
        purpose = "arrival" if action == "arrived" else "interrupted"
        self.assertEqual(
            results[0][purpose + "_stop_result"],
            "failed" if action == "failure" else "sent",
        )
        if action == "failure":
            self.assertEqual(results[-2]["restart_heartbeat_result"], "sent")

    async def test_interrupted_first_write_authority(self):
        for action in (
            "before",
            "after",
            "between",
            "session",
            "disconnect",
            "release",
            "manual",
            "drop_between",
        ):
            with self.subTest(action=action):
                await self._check_interrupted_authority(action)

    async def _check_interrupted_authority(self, action):
        client = self.client
        self.reset_move()
        client._released = False
        client._next_move_at = 0
        started, resume = asyncio.Event(), asyncio.Event()

        async def write(*args, **kwargs):
            if args == self.TARGET:
                started.set()
                await resume.wait()
            if args == self.STOP:
                if action == "between":
                    client._status_callback(None, _status(2100, -1))
                elif action == "drop_between":
                    client._connection_generation = object()

        self.ble.write_gatt_char.side_effect = write
        async with asyncio.timeout(1):
            first = asyncio.create_task(client.async_move_to_height(100))
            await started.wait()
            if action == "before":
                client._status_callback(None, _status(2100, -1))
            if action == "session":
                client._connection_generation = object()
            other = {
                "disconnect": client.async_disconnect,
                "release": client.async_release_connection,
                "manual": client.async_stop,
            }.get(action, client.async_move_up)
            request = asyncio.create_task(other())
            await self.yield_once(0)
            if action in ("after", "manual"):
                client._status_callback(None, _status(2100, -1))
            self.assertFalse(first.done())
            resume.set()
            await first
            await request

        prefix = [self.TARGET]
        if action in ("between", "drop_between"):
            prefix.append(self.STOP)
        if action in ("session", "drop_between"):
            prefix.append((self.MOVE, b"\x64\x19"))
            await client.async_stop()
            prefix.extend([self.STOP, self.END])
        if action == "manual":
            prefix.extend(
                [self.STOP, (self.MOVE, (2050).to_bytes(2, "little")), self.END]
            )
        self.assertEqual(self.wire(), prefix)
        self.assertFalse(client._move_restart_handshake_required)
        self.assertFalse(client._move_restart_required)
        self.assertEqual(len(self.stages("requested")), len(self.stages("finished")))
        self.assertEqual(self.stages("finished")[0]["target_count"], 1)

    async def test_gap_finalization_ownership(self):
        self._use_restart_clock()
        for action in ("queued", "fresh_read", "same_target", "cancel_end"):
            with self.subTest(action=action):
                await self._check_gap_handover(action)

    async def _check_gap_handover(self, action):
        client = self.client
        self.reset_move()
        client._next_move_at = 0
        started, resume = asyncio.Event(), asyncio.Event()
        control = []

        async def write(*args, **kwargs):
            if args[0] == client_module.CONFIG_CHAR_UUID:
                return
            control.append((self.now, args))
            if args == self.END and not started.is_set():
                started.set()
                await resume.wait()

        self.ble.write_gatt_char.side_effect = write
        async with asyncio.timeout(1):
            await client.async_move_to_height(100)
            old = client._move_task
            client._status_callback(None, _status(2100, 1))
            self.now += 200_000_000
            await started.wait()
            if action == "queued":
                save = asyncio.create_task(client.async_save_preset(1))
                await self.yield_once(0)
                request = asyncio.create_task(client.async_move_to_height(70))
                await self.yield_once(0)
                resume.set()
                await save
                await request
                self.assertEqual(
                    [wire for _, wire in control],
                    [self.TARGET, self.STOP, self.END, (self.MOVE, b"\xe8\x03")],
                )
                self.assertEqual(control[3][0] - control[2][0], 2_000_000_000)
                await client.async_stop()
                expired, new, _ = self.results("target_gap", "cancelled", "stopped")
                self.assertNotIn("restart_stop_result", new)
            elif action == "same_target":
                client._status_callback(None, _status(2123, 0))
                self.assertEqual(client.data.target_height_cm, 81.2)
                client._connection_generation = object()
                await client.async_move_to_height(100)
                self.assertEqual(client.data.target_height_cm, 100)
                self.assertEqual(
                    self.wire(), [self.TARGET, self.STOP, self.END, self.TARGET]
                )
                await client.async_stop()
                expired, _, _ = self.results("target_gap", "cancelled", "stopped")
            else:
                if action == "fresh_read":
                    count = client._status_notification_count
                    client._handle_status_read(
                        _status(2120, 1),
                        count,
                        "refresh",
                        self.ble,
                        client._connection_generation,
                    )
                    self.assertEqual(count, client._status_notification_count)
                    resume.set()
                else:
                    old.cancel()
                await asyncio.gather(old, return_exceptions=True)
                self.assertIsNone(client.data.target_height_cm)
                self.assertTrue(client.data.moving)
                self.assertIsNotNone(client._status_resync_handle)
                await client.async_move_to_height(70)
                expired, _ = self.results("target_gap", "physical_override")
                self.assertEqual(self.wire(), [self.TARGET, self.STOP, self.END])
            self.assertEqual(expired["timeout_stop_result"], "sent")
            self.assertEqual(
                expired["timeout_heartbeat_result"],
                "sent" if action in ("queued", "fresh_read") else "cancelled",
            )

    async def test_slow_repeat_expires_at_return(self):
        times = []

        def write(*args, **kwargs):
            times.append(self.now)
            if args == self.TARGET and len(times) == 2:
                self.now += 200_000_000

        self.ble.write_gatt_char.side_effect = write
        await self.client.async_move_to_height(100)
        await self.client._move_task
        self.assertEqual(self.wire(), [self.TARGET, self.TARGET, self.STOP, self.END])
        self.assertEqual(times[2] - times[1], 200_000_000)
        self.assertEqual(times[3] - times[2], 100_000_000)
        (move,) = self.results("target_gap")
        self.assertEqual(move["target_count"], 2)

    async def test_slow_first_write_finishes_in_registered_task(self):
        for action in ("finish", "cancel", "replace", "eager", "direct_cancel"):
            with self.subTest(action=action):
                await self._check_slow_first_write(action)

    async def _check_slow_first_write(self, action):
        client = self.client
        self.reset_move()
        client._next_move_at = 0
        tasks, times = [], []
        started = asyncio.Event()

        def create_task(coro):
            task = asyncio.Task(
                coro, loop=asyncio.get_running_loop(), eager_start=action == "eager"
            )
            tasks.append(task)
            return task

        async def write(*args, **kwargs):
            times.append(self.now)
            if args == self.TARGET:
                self.now += 200_000_000
            elif args == self.STOP and action == "replace" and not started.is_set():
                started.set()
                await asyncio.Event().wait()

        client.hass.async_create_task = create_task
        self.ble.write_gatt_char.side_effect = write
        async with asyncio.timeout(1):
            await client.async_move_to_height(100)
            self.assertFalse(client._movement_lock.locked())
            self.assertFalse(client._operation_lock.locked())
            self.assertEqual(tasks, [client._move_task])
            self.assertEqual(self.wire(), [self.TARGET])
            if action == "direct_cancel":
                tasks[0].cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await tasks[0]
                self.assertIsNone(client._move_task)
                self.assertIsNone(client._active_move)
                self.assertEqual(self.wire(), [self.TARGET])
                self.results("cancelled")
                return
            if action == "cancel":
                await client.async_stop()
                self.results("cancelled", "stopped")
            elif action == "replace":
                await started.wait()
                await client.async_move_down()
                self.assertEqual(
                    self.wire(),
                    [
                        self.TARGET,
                        self.STOP,
                        self.STOP,
                        self.END,
                        (self.MOVE, bytes(2)),
                    ],
                )
                await client.async_stop()
                old, _, _ = self.results("target_gap", "cancelled", "stopped")
                self.assertEqual(old["timeout_stop_result"], "cancelled")
            else:
                await tasks[0]
                self.results("target_gap")
        self.assertEqual(times[1] - times[0], 200_000_000)
        if action != "replace":
            self.assertEqual(self.wire(), [self.TARGET, self.STOP, self.END])

    async def test_move_waits_past_stall_timeout_for_desk_to_start(self):
        started = self.now

        def arrive(*args, **kwargs):
            if self.now - started >= 4_000_000_000:
                self.client._status_callback(None, _status(3980, 0))

        self.ble.write_gatt_char.side_effect = arrive
        with self.assertNoLogs(client_module._LOGGER, level="WARNING"):
            await self.client.async_move_to_height(100)
            await self.client._move_task
        self.assertEqual(self.wire(), [self.TARGET] * 81 + [self.STOP, self.END])
        self.results("arrived")
        self.assertEqual(self.client.data.target_height_cm, 99.8)

    async def test_target_gap_boundary(self):
        for gap in (199_000_000, 199_999_999, 200_000_000, 201_000_000, 1_250_000_000):
            with self.subTest(gap=gap):
                self.reset_move()
                await self.client.async_move_to_height(100)
                self.now += gap - 50_000_000  # Scheduling delay before the first sleep.
                if gap == 1_250_000_000:
                    for raw, speed in ((2100, 1), (2200, 1), (2190, 0)):
                        self.client._status_callback(None, _status(raw, speed))

                def arrive(*args, **kwargs):
                    if args == self.TARGET:
                        self.client._status_callback(None, _status(4000, 0))

                self.ble.write_gatt_char.side_effect = arrive
                await self.client._move_task
                repeats = int(gap < 200_000_000)
                self.assertEqual(
                    self.wire(), [self.TARGET] * (1 + repeats) + [self.STOP, self.END]
                )
                (result,) = self.results("arrived" if repeats else "target_gap")
                self.assertEqual(result["target_count"], 1 + repeats)
                if not repeats:
                    self.assertEqual(
                        result["target_attempted_at"],
                        self.stages("sent")[0]["attempted_at"],
                    )
                    self.assertEqual(result["timeout_stop_result"], "sent")
                    self.assertEqual(result["timeout_heartbeat_result"], "sent")
                    self.assertEqual(
                        self.client.data.target_height_cm, self.client.data.height_cm
                    )

    async def test_target_gap_during_write_preparation(self):
        await self.client.async_move_to_height(100)
        utcnow = self.client.observations.utcnow

        def slow_preparation():
            self.client.observations.utcnow = utcnow
            self.now += 150_000_000
            return utcnow()

        self.client.observations.utcnow = slow_preparation
        await self.client._move_task
        self.assertEqual(self.wire(), [self.TARGET, self.STOP, self.END])
        (result,) = self.results("target_gap")
        self.assertEqual(result["target_count"], 1)
        self.assertEqual(
            result["target_attempted_at"], self.stages("sent")[0]["attempted_at"]
        )

    async def test_target_gap_slow_writes_and_other_limits(self):
        for index, delay in ((1, 150), (2, 150), (2, 10000), (2, 45000), (3, 3000)):
            with self.subTest(write=index, delay_ms=delay):
                self.reset_move()

                def slow(*args, **kwargs):
                    if args != self.TARGET:
                        return
                    count = self.ble.write_gatt_char.await_count
                    if count == index:
                        self.now += delay * 1_000_000
                    if count > index:
                        self.client._status_callback(None, _status(4000, 0))
                    elif index == 3 and count == 2:
                        self.client._status_callback(None, _status(2100, 0))

                self.ble.write_gatt_char.side_effect = slow
                await self.client.async_move_to_height(100)
                await self.client._move_task
                self.assertEqual(
                    self.wire(), [self.TARGET] * index + [self.STOP, self.END]
                )
                (result,) = self.results("target_gap")
                self.assertEqual(result["target_count"], index)

    async def test_target_gap_independent_desks_and_new_request(self):
        other = client_module.LinakDpi1cClient(_FakeHass(), "second", "Desk")
        self.addAsyncCleanup(other.async_disconnect)
        other._client = _fake_ble_client()
        other.data.height_cm = 80
        await self.client.async_move_to_height(100)
        self.now += 1_250_000_000
        await self.yield_once(0)
        await other.async_move_to_height(100)
        other_task = other._move_task
        await self.client._move_task
        await self.yield_once(0)
        await other.async_stop()
        await asyncio.gather(other_task, return_exceptions=True)
        self.assertEqual(self.wire(), [self.TARGET, self.STOP, self.END])
        self.assertGreaterEqual(
            [c.args for c in other._client.write_gatt_char.await_args_list].count(
                self.TARGET
            ),
            2,
        )
        self.client._move_restart_required = True
        await self.client.async_move_to_height(100)
        await self.yield_once(0)
        await self.yield_once(0)
        await self.client.async_stop()
        self.assertEqual(
            self.wire()[3:], [self.TARGET, self.TARGET, self.STOP, self.END]
        )
        self.results("target_gap", "cancelled", "stopped")

    async def test_target_gap_waiting_for_lock(self):
        for change in ("none", "disconnect", "replace", "session", "arrive"):
            with self.subTest(change=change):
                self.reset_move()
                await self.client.async_move_to_height(100)
                task = self.client._move_task
                replacement = _fake_ble_client()
                async with self.client._operation_lock:
                    await self.yield_once(0)
                    await self.yield_once(0)
                    self.assertFalse(task.done())
                    self.now += 150_000_000
                    if change == "disconnect":
                        self.ble.is_connected = False
                    if change == "replace":
                        self.client._client = replacement
                    if change == "session":
                        self.client._connection_generation = object()
                    if change == "arrive":
                        self.client._status_callback(None, _status(4000, 0))
                with patch.object(
                    self.client, "_async_client", wraps=self.client._async_client
                ) as connect:
                    await task
                    connect.assert_not_awaited()
                replacement.write_gatt_char.assert_not_awaited()
                self.client._client = self.ble
                self.ble.is_connected = True
                expected = {"none": "target_gap", "arrive": "arrived"}.get(
                    change, "disconnected"
                )
                self.results(expected)
                tail = [] if expected == "disconnected" else [self.STOP, self.END]
                self.assertEqual(self.wire(), [self.TARGET] + tail)

    async def test_target_gap_queued_handoff(self):
        for target, gap_ms in ((70, 80), (96, 80), (None, 80), (70, 250), (None, 250)):
            with self.subTest(target=target, gap_ms=gap_ms):
                self.reset_move()
                saving = asyncio.Event()
                release = asyncio.Event()
                writes = []

                async def record(characteristic, payload, **kwargs):
                    if characteristic == client_module.CONFIG_CHAR_UUID:
                        saving.set()
                        await release.wait()
                    else:
                        writes.append((self.now, (characteristic, payload)))

                self.ble.write_gatt_char.side_effect = record
                await self.client.async_move_to_height(90)
                self.client._status_callback(None, _status(2070, 1))
                async with asyncio.timeout(1):
                    save = asyncio.create_task(self.client.async_save_preset(1))
                    await saving.wait()
                    # The repeat is queued for the operation lock before the
                    # new request queues for the movement lock held by save.
                    await self.yield_once(0)
                    self.now = writes[0][0] + gap_ms * 1_000_000
                    request = asyncio.create_task(
                        self.client.async_stop()
                        if target is None
                        else self.client.async_move_to_height(target)
                    )
                    await self.yield_once(0)
                    release.set()
                    await save
                    await request
                    if target is not None:
                        await self.client.async_stop()

                expected = [(self.MOVE, b"\xb8\x0b"), self.STOP, self.END]
                if target is not None:
                    expected += [
                        (self.MOVE, client_module.command_target_height(target)),
                        self.STOP,
                        self.END,
                    ]
                self.assertEqual([wire for _, wire in writes], expected)
                if target is None:
                    self.results("cancelled", "stopped")
                else:
                    self.assertEqual(writes[3][0] - writes[2][0], 2_000_000_000)
                    self.results("replaced", "cancelled", "stopped")

    async def test_target_gap_queued_handoff_interrupted(self):
        for action, reasons in (
            ("cancel", ("cancelled", "cancelled")),
            ("delete", ("cancelled", "not_sent")),
            ("panel", ("physical_override", "physical_override")),
            ("session", ("disconnected", "cancelled", "stopped")),
        ):
            with self.subTest(action=action):
                self.reset_move()
                client = self.client
                client._set_preset(0, 3600)
                await client.async_move_to_height(100)
                client._status_callback(None, _status(2070, 1))
                old = client._move_task
                async with asyncio.timeout(1):
                    async with client._movement_lock:
                        request = asyncio.create_task(client.async_move_to_preset(0))
                        await self.yield_once(0)
                        await self.yield_once(0)
                        self.assertFalse(old.done())
                        # A setting holding the movement lock can still write.
                        async with client._operation_lock:
                            if action == "cancel":
                                request.cancel()
                            elif action == "delete":
                                client._set_preset(0, None)
                            elif action == "panel":
                                client._status_callback(None, _status(2050, -1))
                            else:
                                client._connection_generation = object()
                        if action == "cancel":
                            with self.assertRaises(asyncio.CancelledError):
                                await request
                            await old
                    if action == "delete":
                        with self.assertRaisesRegex(HomeAssistantError, "not loaded"):
                            await request
                    elif action != "cancel":
                        await request
                    if action == "session":
                        await client.async_stop()
                    await asyncio.gather(old, return_exceptions=True)
                    await self.yield_once(0)  # Run the move's completion callback.

                self.assertIsNone(client._move_task)
                self.results(*reasons)
                if action == "session":
                    self.assertEqual(
                        self.wire(),
                        [self.TARGET, (self.MOVE, b"\x10\x0e"), self.STOP, self.END],
                    )
                else:
                    self.assertEqual(self.wire(), [self.TARGET])

    async def test_target_gap_queued_during_expiry_stop(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def pause(*args, **kwargs):
            if args == self.STOP and not started.is_set():
                started.set()
                await release.wait()

        self.ble.write_gatt_char.side_effect = pause
        await self.client.async_move_to_height(100)
        self.client._status_callback(None, _status(2070, 1))
        self.now += 200_000_000
        async with asyncio.timeout(1):
            await started.wait()
            # Save holds the movement lock but needs the expiring move's
            # operation lock. The replacement must still inherit the move.
            save = asyncio.create_task(self.client.async_save_preset(1))
            await self.yield_once(0)
            request = asyncio.create_task(self.client.async_move_to_height(70))
            await self.yield_once(0)
            release.set()
            await save
            await request
            await self.client.async_stop()

        self.assertEqual(
            [wire for wire in self.wire() if wire[0] != client_module.CONFIG_CHAR_UUID],
            [
                self.TARGET,
                self.STOP,
                self.STOP,
                self.END,
                (self.MOVE, b"\xe8\x03"),
                self.STOP,
                self.END,
            ],
        )
        old, new, _ = self.results("target_gap", "cancelled", "stopped")
        self.assertEqual(old["timeout_stop_result"], "sent")
        self.assertEqual(old["timeout_heartbeat_result"], "not_attempted")
        self.assertEqual(new["restart_heartbeat_result"], "sent")

    async def test_target_gap_preemption_before_expiry(self):
        for action in ("stop", "replace", "panel"):
            with self.subTest(action=action):
                self.reset_move()
                await self.client.async_move_to_height(100)
                old = self.client._move_task
                self.now += 200_000_000
                if action == "stop":
                    await self.client.async_stop()
                    self.results("cancelled", "stopped")
                    self.assertEqual(self.wire(), [self.TARGET, self.STOP, self.END])
                elif action == "replace":
                    await self.client.async_move_down()
                    await self.client.async_stop()
                    self.results("replaced", "cancelled", "stopped")
                    self.assertEqual(
                        self.wire(),
                        [
                            self.TARGET,
                            self.STOP,
                            self.END,
                            (self.MOVE, b"\0\0"),
                            self.STOP,
                            self.END,
                        ],
                    )
                else:
                    self.client._status_callback(None, _status(2000, -1))
                    await asyncio.gather(old, return_exceptions=True)
                    self.results("physical_override")
                    self.assertEqual(self.wire(), [self.TARGET])
                    self.assertTrue(self.client.data.moving)

    async def test_target_gap_preemption_during_stop(self):
        for part, action in (
            (self.STOP, "stop"),
            (self.END, "replace"),
            (self.STOP, "panel"),
        ):
            with self.subTest(part=part, action=action):
                self.reset_move()
                started = asyncio.Event()

                async def pause(*args, **kwargs):
                    if args == part and not started.is_set():
                        started.set()
                        await asyncio.Event().wait()

                self.ble.write_gatt_char.side_effect = pause
                await self.client.async_move_to_height(100)
                old = self.client._move_task
                self.now += 200_000_000
                await asyncio.wait_for(started.wait(), 1)
                prefix = [self.TARGET, self.STOP] + (
                    [self.END] if part == self.END else []
                )
                if action == "stop":
                    await self.client.async_stop()
                    result, _ = self.results("target_gap", "stopped")
                    self.assertEqual(self.wire(), prefix + [self.STOP, self.END])
                elif action == "replace":
                    await self.client.async_move_down()
                    await self.client.async_stop()
                    result, _, _ = self.results("target_gap", "cancelled", "stopped")
                    self.assertEqual(
                        self.wire(),
                        prefix
                        + [
                            self.STOP,
                            self.END,
                            (self.MOVE, b"\0\0"),
                            self.STOP,
                            self.END,
                        ],
                    )
                else:
                    self.client._status_callback(None, _status(2100, -1))
                    await asyncio.gather(old, return_exceptions=True)
                    (result,) = self.results("target_gap")
                    self.assertEqual(self.wire(), prefix)
                    self.assertTrue(self.client.data.moving)
                self.assertEqual(result["target_count"], 1)
                self.assertEqual(result["transmission"], "unknown")
                self.assertEqual(
                    result["timeout_stop_result"],
                    "cancelled" if part == self.STOP else "sent",
                )
                self.assertEqual(
                    result["timeout_heartbeat_result"],
                    "not_attempted" if part == self.STOP else "cancelled",
                )

    async def _pause_after_expiry_stop(self):
        """Hold the expired move between its stop write and heartbeat."""
        client = self.client
        published = []
        client._data_callback = lambda data: published.append(
            (data.height_cm, data.target_height_cm, data.moving)
        )
        paused = asyncio.Event()
        release = asyncio.Event()

        async def pause(delay):
            if delay == 0.1:
                paused.set()
                await release.wait()
            else:
                await self.sleep(delay)

        with patch.object(asyncio, "sleep", pause):
            await client.async_move_to_height(100)
            client._status_callback(None, _status(2100, 1))
            self.now += 200_000_000
            await asyncio.wait_for(paused.wait(), 1)
        self.assertEqual(self.wire(), [self.TARGET, self.STOP])
        return release, published

    async def test_target_gap_stopped_height_during_handoff(self):
        client = self.client
        for action in ("stop", "delete", "delete_late_status"):
            with self.subTest(action=action):
                self.reset_move()
                client._set_preset(0, 3400)
                release, published = await self._pause_after_expiry_stop()
                old = client._move_task
                if action != "delete_late_status":
                    client._status_callback(None, _status(2123, 0))

                async with asyncio.timeout(1):
                    if action == "stop":
                        await client.async_stop()
                    else:
                        async with client._movement_lock:
                            request = asyncio.create_task(client.async_move_to_preset(0))
                            await self.yield_once(0)
                            client._set_preset(0, None)
                            release.set()
                            await self.yield_once(0)
                            if action == "delete_late_status":
                                client._status_callback(None, _status(2123, 0))
                        with self.assertRaisesRegex(HomeAssistantError, "not loaded"):
                            await request
                        await old
                        await self.yield_once(0)  # Run the move's completion callback.

                self.assertEqual(published[-1], (81.23, 81.2, False))
                self.assertEqual(client.data.target_height_cm, 81.2)
                tail = [self.STOP, self.END] if action == "stop" else []
                self.assertEqual(self.wire(), [self.TARGET, self.STOP] + tail)
                result, _ = self.results(
                    "target_gap", "stopped" if action == "stop" else "not_sent"
                )
                self.assertEqual(result["timeout_stop_result"], "sent")
                self.assertEqual(result["timeout_heartbeat_result"], "not_attempted")
                self.assertEqual(result["transmission"], "sent")

    async def test_target_gap_stopped_height_preserves_new_target(self):
        client = self.client
        for action in ("replace", "session"):
            with self.subTest(action=action):
                self.reset_move()
                release, published = await self._pause_after_expiry_stop()
                client._status_callback(None, _status(2123, 0))
                async with asyncio.timeout(1):
                    if action == "replace":
                        await client.async_move_to_height(94)
                        await client.async_stop()
                        self.results("target_gap", "cancelled", "stopped")
                        expected = 94
                    else:
                        self.assertEqual(published[-1], (81.23, 81.2, False))
                        client._connection_generation = object()
                        before = len(published)
                        release.set()
                        await client._move_task
                        self.results("target_gap")
                        self.assertEqual(self.wire(), [self.TARGET, self.STOP])
                        self.assertEqual(len(published), before)
                        expected = 81.2
                self.assertEqual(published[-1], (81.23, expected, False))
                self.assertEqual(client.data.target_height_cm, expected)

    async def test_target_gap_restart_waiting_for_status_read(self):
        client = self.client
        for updates, reason in (
            ([], "arrived"),  # The read itself reports arrival.
            ([(2123, 1)], "physical_override"),
            (
                [(2110, 1), (2120, 1), (2130, 1), (2140, 1), (2150, 0)],
                "physical_override",
            ),
            ([(1000, 0), (950, 0)], "arrived"),
            ([(1000, 0), (1150, -1)], "arrived"),
            ([(1000, 0), (1150, 1)], "physical_override"),
            ([(1900, -1), (1850, 0)], None),
        ):
            with self.subTest(updates=updates):
                self.reset_move()
                await client.async_move_to_height(100)
                client._status_callback(None, _status(2100, 1))
                self.now += 200_000_000
                await client._move_task

                async def read(uuid):
                    self.assertEqual(uuid, client_module.STATUS_CHAR_UUID)
                    # Let setup reach the operation lock before the read returns.
                    await self.yield_once(0)
                    for raw, direction in updates:
                        client._status_callback(None, _status(raw, direction))
                    return _status(1000, 0)

                self.ble.read_gatt_char = AsyncMock(side_effect=read)
                client._next_move_at = 0  # The restart delay has elapsed.
                async with asyncio.timeout(1):
                    await asyncio.gather(
                        client._async_resync_status(), client.async_move_to_height(70)
                    )

                self.ble.read_gatt_char.assert_awaited_once()
                prefix = [self.TARGET, self.STOP, self.END]
                if reason is None:
                    self.assertEqual(
                        self.wire()[:4], prefix + [(self.MOVE, b"\xe8\x03")]
                    )
                    await client.async_stop()
                    self.results("target_gap", "cancelled", "stopped")
                    continue
                self.assertIsNone(client._move_task)
                self.assertEqual(
                    self.wire(), prefix if updates else prefix + [self.STOP, self.END]
                )
                _, new = self.results("target_gap", reason)
                self.assertEqual(new["target_count"], 0)
                self.assertEqual(new["target_result"], "not_attempted")
                if not updates:
                    self.assertEqual(new["arrival_stop_result"], "sent")
                    self.assertEqual(new["arrival_heartbeat_result"], "sent")
                else:
                    raw, direction = updates[-1]
                    self.assertEqual(client.data.moving, bool(direction))
                    self.assertEqual(client.data.height_cm, 60 + raw / 100)
                    if not direction:
                        self.assertEqual(
                            client.data.target_height_cm, client.data.height_cm
                        )
                    self.assertEqual(new["transmission"], "not_attempted")

    async def test_target_gap_first_target_rechecks_status_after_connect(self):
        client = self.client
        client._async_ble_device = AsyncMock(return_value=object())
        self.ble.is_connected = False
        replacement = _fake_ble_client()

        async def notify(uuid, callback):
            if uuid == client_module.STATUS_CHAR_UUID:
                callback(None, _status(2123, 1))

        replacement.start_notify.side_effect = notify
        with patch.object(
            client_module, "establish_connection", return_value=replacement
        ) as connect:
            await client.async_move_to_height(70)
            replacement.is_connected = False
            # A known override or arrival must not initiate a reconnect.
            await client.async_move_to_height(70)
            client._status_callback(None, _status(1000, 0))
            await client.async_move_to_height(70)
            connect.assert_awaited_once()
        self.assertTrue(
            all(
                call.args[0] == client_module.CONFIG_CHAR_UUID
                for call in replacement.write_gatt_char.await_args_list
            )
        )
        self.results("physical_override", "physical_override", "arrived")

    async def test_target_gap_first_target_during_connection_setup(self):
        client = self.client
        client._async_ble_device = AsyncMock(return_value=object())
        for status, reason in (
            ((2123, 1), "physical_override"),
            ((1000, 0), "arrived"),
        ):
            with self.subTest(status=status):
                self.reset_move()
                self.ble.is_connected = False
                replacement = _DiagnosticBle()

                def configure(*args, **kwargs):
                    if args[1] == client_module.command_name_read():
                        replacement.status(*status)
                        replacement.status(2000, 0)

                replacement.write_gatt_char.side_effect = configure
                with patch.object(
                    client_module, "establish_connection", return_value=replacement
                ):
                    await client.async_move_to_height(70)
                self.assertTrue(
                    all(
                        call.args[0] == client_module.CONFIG_CHAR_UUID
                        for call in replacement.write_gatt_char.await_args_list
                    )
                )
                (move,) = self.results(reason)
                self.assertEqual(move["target_count"], 0)
                replacement.write_gatt_char.reset_mock(side_effect=True)
                await client.async_move_to_height(70)
                replacement.write_gatt_char.assert_awaited_once_with(
                    self.MOVE, b"\xe8\x03", response=False
                )
                await client.async_disconnect()
                self.results(reason, "disconnected")

    async def test_target_gap_first_target_in_flight(self):
        client = self.client
        for delay in (0.1, 0.25):
            with self.subTest(delay=delay):
                self.reset_move()

                async def delayed(*args, **kwargs):
                    if args != self.TARGET:
                        return
                    client._status_callback(None, _status(1900, -1))
                    client._status_callback(None, _status(1850, 0))
                    await asyncio.sleep(delay)

                self.ble.write_gatt_char.side_effect = delayed
                await client.async_move_to_height(100)
                if client._move_task:
                    await client._move_task
                self.assertEqual(self.wire(), [self.TARGET])
                (move,) = self.results("physical_override")
                self.assertEqual(move["target_count"], 1)
                self.assertEqual(client.data.target_height_cm, 78.5)

    async def test_target_gap_first_target_failure_does_not_affect_retry(self):
        client = self.client

        def fail(*args, **kwargs):
            if args == self.TARGET:
                client._status_callback(None, _status(1900, -1))
                client._status_callback(None, _status(1850, 0))
                raise client_module.BleakError()

        self.ble.write_gatt_char.side_effect = fail
        with self.assertRaises(HomeAssistantError):
            await client.async_move_to_height(100)
        self.ble.write_gatt_char.side_effect = None
        await client.async_move_to_height(100)
        await client.async_stop()
        self.assertEqual(self.wire(), [self.TARGET, self.TARGET, self.STOP, self.END])
        self.results("unknown", "cancelled", "stopped")

    async def test_target_gap_first_target_connection_lost_while_waiting(self):
        client = self.client
        client._async_ble_device = AsyncMock(return_value=object())
        for change in ("drop", "replace", "session"):
            with self.subTest(change=change):
                self.reset_move()
                replacement = _fake_ble_client()
                async with client._operation_lock:
                    setup = asyncio.create_task(client.async_move_to_height(100))
                    await self.yield_once(0)
                    if change == "drop":
                        client._disconnected_callback(self.ble)
                    elif change == "replace":
                        client._client = replacement
                    else:
                        client._connection_generation = object()
                with patch.object(
                    client_module, "establish_connection", return_value=replacement
                ) as connect:
                    await setup
                    connect.assert_not_awaited()
                replacement.write_gatt_char.assert_not_awaited()
                self.assertEqual(self.wire(), [])
                self.results("disconnected")

    async def test_target_gap_first_target_rechecks_calibration(self):
        client = self.client
        async with client._operation_lock:
            setup = asyncio.create_task(client.async_move_to_height(100))
            await self.yield_once(0)
            client._status_callback(None, _status(4000, 0))
            # The status preceded the controller's reply with the actual base.
            client._config_callback(None, bytearray.fromhex("0103016419"))
            client._status_callback(None, _status(4050, 0))
        await setup
        self.assertEqual(self.wire(), [(self.MOVE, (3500).to_bytes(2, "little"))])
        await client.async_stop()
        self.results("cancelled", "stopped")

    async def test_target_gap_first_target_interrupted(self):
        client = self.client
        for action in ("cancel", "replace", "stop", "release"):
            with self.subTest(action=action):
                self.reset_move()
                async with client._operation_lock:
                    setup = asyncio.create_task(client.async_move_to_height(100))
                    await self.yield_once(0)
                    client._status_callback(None, _status(4000, 0))
                    client._status_callback(None, _status(2000, 0))
                    if action == "cancel":
                        setup.cancel()
                    else:
                        interrupt = {
                            "replace": lambda: client.async_move_to_height(100),
                            "stop": client.async_stop,
                            "release": client.async_release_connection,
                        }[action]
                        request = asyncio.create_task(interrupt())
                        await self.yield_once(0)
                if action == "cancel":
                    with self.assertRaises(asyncio.CancelledError):
                        await setup
                    self.results("cancelled")
                else:
                    await asyncio.gather(setup, request)
                if action == "stop":
                    self.assertEqual(
                        self.wire(), [self.STOP, (self.MOVE, b"\xd0\x07"), self.END]
                    )
                    self.results("replaced", "stopped")
                elif action == "release":
                    self.assertEqual(self.wire(), [])
                    self.results("replaced")
                else:
                    if action == "cancel":
                        await client.async_move_to_height(100)
                    self.assertEqual(self.wire()[0], self.TARGET)
                    await client.async_stop()
                    self.results(
                        "cancelled" if action == "cancel" else "replaced",
                        "cancelled",
                        "stopped",
                    )

    async def test_target_gap_restart_after_stop(self):
        for status in ("previous", "during_stop", "fresh", "failed_stop", "failed_end"):
            with self.subTest(status=status):
                self.reset_move()
                await self.client.async_move_to_height(100)
                self.client._status_callback(None, _status(2070, 1))

                def stop(*args, **kwargs):
                    if args == self.STOP and status == "during_stop":
                        self.client._status_callback(None, _status(2080, 1))
                    if (args, status) in (
                        (self.STOP, "failed_stop"),
                        (self.END, "failed_end"),
                    ):
                        raise client_module.BleakError()

                self.ble.write_gatt_char.side_effect = stop
                self.now += 200_000_000
                await self.client._move_task
                self.ble.write_gatt_char.side_effect = None
                self.assertTrue(self.client.data.moving)
                if status == "fresh":
                    self.client._status_callback(None, _status(2090, 1))

                await self.client.async_move_to_height(70)
                expected = [self.TARGET, self.STOP]
                if status != "failed_stop":
                    expected.append(self.END)
                if status == "previous":
                    expected.append((self.MOVE, b"\xe8\x03"))
                    self.assertTrue(self.client.data.moving)
                    await self.client.async_stop()
                    expected += [self.STOP, self.END]
                    self.results("target_gap", "cancelled", "stopped")
                else:
                    self.results("target_gap", "physical_override")
                self.assertEqual(self.wire(), expected)

    async def test_target_gap_stop_failure(self):
        for failure in ("stop", "end", "replace", "none"):
            with self.subTest(failure=failure):
                self.reset_move()
                replacement = _fake_ble_client()

                def fail(*args, **kwargs):
                    if args == self.STOP:
                        if failure == "stop":
                            raise client_module.BleakError(SENSITIVE_DIAGNOSTIC_CANARY)
                        if failure == "replace":
                            self.client._client = replacement
                    if args == self.END and failure == "end":
                        raise TimeoutError(SENSITIVE_DIAGNOSTIC_CANARY)

                self.ble.write_gatt_char.side_effect = fail
                await self.client.async_move_to_height(100)
                self.client._status_callback(None, _status(2100, 1))
                self.now += 200_000_000
                await self.client._move_task
                replacement.write_gatt_char.assert_not_awaited()
                self.client._client = self.ble
                tail = [self.END] if failure in ("none", "end") else []
                self.assertEqual(self.wire(), [self.TARGET, self.STOP] + tail)
                (result,) = self.results("target_gap")
                self.assertEqual(
                    result["timeout_stop_result"],
                    "failed" if failure == "stop" else "sent",
                )
                self.assertEqual(
                    result["timeout_heartbeat_result"],
                    {"end": "failed", "none": "sent"}.get(failure, "not_attempted"),
                )
                self.assertEqual(
                    result["transmission"],
                    "unknown" if failure in ("stop", "end") else "sent",
                )
                self.assertNotIn(SENSITIVE_DIAGNOSTIC_CANARY, repr(self.events))
                self.assertTrue(self.client.data.moving)
                self.assertEqual(self.client.data.direction, "up")
                self.assertIsNotNone(self.client._status_resync_handle)
                self.ble.read_gatt_char = AsyncMock(return_value=_status(2150, 0))
                await self.client._async_resync_status()
                self.assertFalse(self.client.data.moving)
                self.assertEqual(self.client.data.target_height_cm, 81.5)
