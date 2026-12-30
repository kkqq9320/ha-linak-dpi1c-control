"""Exercise the Home Assistant boundary without a desk or a running instance."""

import asyncio
import json
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from test_client_runtime import (
    _DiagnosticBle,
    _FakeHass,
    _import_platform,
    client_module,
    protocol_module,
)

from custom_components.linak_dpi1c.commands import CommandTracker
from custom_components.linak_dpi1c.observations import DeskEvent, DeskObservations
from custom_components.linak_dpi1c.protocol import (
    ErrorReport,
    decode_status_notification,
)

AT = datetime(2025, 1, 1, 12, 34, 56, tzinfo=UTC)
ERROR = {"code": "E02", "meaning": "overload_up", "observed_at": AT.isoformat()}


class EventStub:
    restored = None
    latest = None

    @property
    def event_types(self):
        return self.entity_description.event_types

    async def async_get_last_event_data(self):
        await asyncio.sleep(0)
        return self.restored

    async def async_get_last_state(self):
        return SimpleNamespace(state=self.restore_time)

    def _trigger_event(self, kind, attributes):
        assert type(attributes) is dict
        self.latest = (kind, attributes)


async def translations(hass, language, category, integrations):
    root = Path(__file__).resolve().parents[1] / "custom_components" / "linak_dpi1c"
    data = json.loads((root / "translations" / f"{language}.json").read_text())

    def flatten(prefix, item):
        if isinstance(item, dict):
            for key, child in item.items():
                yield from flatten(f"{prefix}.{key}", child)
        else:
            yield prefix, item

    return dict(flatten(f"component.linak_dpi1c.{category}", data[category]))


SURFACE = {
    "homeassistant.components.event": {
        "EventEntity": EventStub,
        "EventExtraStoredData": SimpleNamespace,
    },
    "homeassistant.util": {"dt": SimpleNamespace(as_local=lambda at: at)},
    "homeassistant.helpers.translation": {"async_get_translations": translations},
}


class DiagnosticTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tasks = []
        self.service = AsyncMock()
        self.hass = SimpleNamespace(
            config=SimpleNamespace(language="ko"),
            services=SimpleNamespace(
                has_service=Mock(return_value=True), async_call=self.service
            ),
            async_create_task=self.schedule,
        )
        self.obs = DeskObservations(utcnow=lambda: AT)

    def schedule(self, coro, *, eager_start):
        self.assertFalse(eager_start)
        self.tasks.append(asyncio.create_task(coro))
        return self.tasks[-1]

    async def entities(self, obs, address="private-address"):
        coordinator = SimpleNamespace(
            client=SimpleNamespace(
                address=address, device_name="private-name", observations=obs
            ),
            data=SimpleNamespace(connected=True),
            last_update_success=True,
        )
        entry = SimpleNamespace(runtime_data=coordinator)
        items = []
        for platform in ("sensor", "event"):
            await _import_platform(platform, SURFACE).async_setup_entry(
                self.hass, entry, items.extend
            )
        diagnostics = {}
        for item in items:
            description = item.entity_description
            if description.entity_category != "diagnostic":
                continue
            key = description.key
            self.assertEqual(item._attr_unique_id, f"{address}_{key}")
            self.assertEqual(item._attr_translation_key, key)
            item.hass = self.hass
            domain = (
                "sensor" if key in ("current_error", "bluetooth_receipt") else "event"
            )
            item.entity_id = f"{domain}.renamed_{key}"
            item.removers = []
            item.async_on_remove = item.removers.append
            item.writes = []
            item.async_write_ha_state = lambda e=item: e.writes.append(
                getattr(e, "latest", None)
            )
            diagnostics[key] = item
        self.assertCountEqual(
            diagnostics,
            [
                "current_error",
                "bluetooth_receipt",
                "last_error",
                "unparsed_signal",
                "suspected_rollback",
                "ha_motion_command",
            ],
        )
        return diagnostics

    async def test_receipt_sensor(self):
        client = client_module.LinakDpi1cClient(_FakeHass(), "test", "Desk")
        client._async_ble_device = AsyncMock(return_value=object())
        self.addAsyncCleanup(client.async_disconnect)
        ble = _DiagnosticBle()
        self.enterContext(
            patch.object(client_module, "establish_connection", return_value=ble)
        )
        obs = client.observations
        at = AT.replace(microsecond=123456)
        obs.utcnow = lambda: at
        sensor = (await self.entities(obs, "test"))["bluetooth_receipt"]
        sensor.coordinator.data = client.data
        description = sensor.entity_description
        self.assertTrue(description.native_unit_of_measurement)
        self.assertIsNone(description.state_class)
        for language, name in (("ko", "블루투스 수신"), ("en", "Bluetooth receipt")):
            labels = await translations(self.hass, language, "entity", [])
            self.assertEqual(
                labels["component.linak_dpi1c.entity.sensor.bluetooth_receipt.name"],
                name,
            )
        self.assertIsNone(sensor.native_value)
        writes = []
        sensor.async_write_ha_state = lambda: writes.append(
            (sensor.native_value, sensor.extra_state_attributes, sensor.available)
        )
        await client.async_refresh()
        await sensor.async_added_to_hass()
        obs.mark_ready()
        for raw in (2000, 2000, 2100):
            ble.status(raw, 0)
        sensor._handle_coordinator_update()
        await client.async_release_connection()
        sensor.coordinator.last_update_success = False
        self.assertTrue(sensor.available)
        self.assertEqual(sensor.native_value, 4)
        self.assertEqual(len(writes), 4)

        async def burst(*args, **kwargs):
            ble.write_gatt_char.side_effect = None
            self.assertFalse(client.data.connected)
            ble.status(1800, 1)
            ble.status(1800, 1)
            ble.callbacks[protocol_module.CONFIG_CHAR_UUID](
                None, bytearray.fromhex("0103016419")
            )

        ble.write_gatt_char.side_effect = burst
        await client.async_resume_connection()
        self.assertEqual([n for n, _, _ in writes], list(range(1, 9)))
        self.assertTrue(all(available for _, _, available in writes))
        self.assertEqual(
            [attrs["connection"] for _, attrs, _ in writes], [1] * 4 + [2] * 4
        )
        self.assertEqual(
            [attrs.get("hex_value") for _, attrs, _ in writes],
            ["D0070000"] * 3 + ["34080000", "08071000", "08071000", None, "D0070000"],
        )
        self.assertEqual(
            writes[1][1],
            {
                "source": "notification",
                "observed_at": at.isoformat(),
                "connection": 1,
                "height_base_cm": 60,
                "length": 4,
                "hex_value": "D0070000",
                "result": "applied",
            },
        )
        self.assertIsNot(writes[1][1], writes[2][1])
        self.assertEqual(
            writes[6][1],
            {
                "source": "calibration",
                "observed_at": at.isoformat(),
                "connection": 2,
                "height_base_cm": 65,
            },
        )
        self.assertEqual(writes[7][1]["height_base_cm"], 65)
        for remove in sensor.removers:
            remove()
        ble.status(1800, 0)
        await sensor.async_added_to_hass()
        sensor._handle_coordinator_update()
        self.assertIsNone(sensor.native_value)
        self.assertFalse(sensor.extra_state_attributes)
        self.assertEqual(len(writes), 8)
        ble.status(1900, 0)
        self.assertEqual(writes[-1][0], 10)
        self.assertEqual(len(writes), 9)
        self.assertFalse(self.tasks)
        self.service.assert_not_called()

    async def test_receipt_sensor_disabled_and_fresh_instance(self):
        self.obs.record_receipt(AT, "preset", preset_slot=1)
        self.obs.mark_ready()
        self.obs.record_receipt(AT, "preset", preset_slot=2)
        for obs in (self.obs, DeskObservations()):
            sensor = (await self.entities(obs))["bluetooth_receipt"]
            await sensor.async_added_to_hass()
            obs.mark_ready()
            self.assertFalse(sensor.writes)
            self.assertIsNone(sensor.native_value)
            self.assertFalse(sensor.extra_state_attributes)
        self.assertFalse(self.tasks)

    async def test_restore_and_drain(self):
        items = await self.entities(self.obs)
        error = items["last_error"]
        error.restore_time = AT.isoformat()
        error.restored = SimpleNamespace(
            last_event_type="reported", last_event_attributes=ERROR
        )
        restore = asyncio.create_task(error.async_get_last_event_data())
        await asyncio.sleep(0)
        self.assertFalse(restore.done())
        self.assertEqual(self.tasks, [])
        self.assertEqual(error.writes, [])
        # A notification during platform restoration must replace the old event.
        newer = {"code": "E09", "meaning": "internal_communication"}
        self.obs.emit(DeskEvent("last_error", "reported", AT, newer))
        saved = await restore
        error.latest = (saved.last_event_type, saved.last_event_attributes)
        self.obs.error(b"\xab", "read")
        self.obs.error(b"\xcd", "notification")
        other = DeskObservations()
        second = await self.entities(other, "other")
        for item in (*items.values(), *second.values()):
            await item.async_added_to_hass()
        self.obs.mark_ready()
        self.obs.mark_ready()
        signal = items["unparsed_signal"]
        self.assertEqual([a["hex_value"] for _, a in signal.writes], ["AB", "CD"])
        self.assertEqual(
            error.writes, [("reported", newer | {"observed_at": AT.isoformat()})]
        )
        self.assertFalse(second["last_error"].writes)
        self.obs.reset_connection()
        error.coordinator.data.connected = False
        error.coordinator.last_update_success = False
        self.assertTrue(error.available)
        self.assertEqual(error.latest[1]["code"], "E09")
        self.assertFalse(items["current_error"].available)
        for remove in signal.removers:
            remove()
        self.obs.error(b"\x01", "notification")
        await signal.async_added_to_hass()
        self.obs.error(b"\x02", "notification")
        self.assertEqual([a["hex_value"] for _, a in signal.writes], ["AB", "CD", "02"])
        await asyncio.gather(*self.tasks)
        self.assertEqual(self.service.await_count, 1)

    async def test_invalid_restore(self):
        items = await self.entities(self.obs)
        for key, stage, fields in (
            ("last_error", "unparsed", ERROR),
            ("last_error", "reported", ERROR | {"extra": "private"}),
            ("last_error", "reported", ERROR | {"code": "E0200"}),
            ("last_error", "reported", ERROR | {"meaning": "unknown"}),
            ("last_error", "reported", ERROR | {"observed_at": "2025-01-01T00:00:00"}),
            ("last_error", "reported", ERROR | {"observed_at": []}),
            ("last_error", "reported", None),
            ("unparsed_signal", "unparsed", {"hex_value": "AB" * 9}),
            ("unparsed_signal", "unparsed", {"hex_value": "AAZ"}),
            ("unparsed_signal", "oversize", {"length": True}),
            ("unparsed_signal", "oversize", {"length": 8}),
            ("ha_motion_command", "finished", {"reason": "private"}),
            ("suspected_rollback", "suspected", {"distance_cm": float("inf")}),
        ):
            entity = items[key]
            if key != "last_error":
                fields["observed_at"] = AT.isoformat()
            entity.restored = SimpleNamespace(
                last_event_type=stage, last_event_attributes=fields
            )
            with self.subTest(key=key, fields=fields):
                self.assertIsNone(await entity.async_get_last_event_data())
        entity.restore_time = "invalid"
        self.assertIsNone(await entity.async_get_last_state())
        self.assertFalse(self.tasks)

    async def test_live_error(self):
        obs = DeskObservations(decoder=lambda _: ErrorReport("current", "E02"))
        sensor = (await self.entities(obs))["current_error"]
        await sensor.async_added_to_hass()
        self.assertIsNone(sensor.native_value)
        obs.set_reception("receiving")
        obs.error(b"x", "notification")
        self.assertEqual(sensor.native_value, "E02")
        self.assertEqual(sensor.extra_state_attributes["meaning"], "overload_up")
        obs.reset_connection()
        obs.set_reception("failed")
        self.assertIsNone(sensor.native_value)
        self.assertEqual(
            sensor.extra_state_attributes,
            {
                "reception": "failed",
                "interpretation": "unknown",
                "dropped_events": False,
            },
        )
        self.assertTrue(sensor.writes)

    async def test_activity_privacy(self):
        items = await self.entities(self.obs)
        for item in items.values():
            await item.async_added_to_hass()
        self.obs.mark_ready()
        self.obs.error(bytes.fromhex("DEADBEEF"), "notification")
        self.obs.emit(DeskEvent("last_error", "found_on_read", AT, ERROR))
        tracker = CommandTracker(self.obs)
        with tracker.request("preset", preset=3) as move:
            move.target_height_cm = 99.25
            for _ in range(2):
                with tracker.write("target"):
                    pass
            move.stop("arrival")
            with tracker.write("stop"), tracker.write("heartbeat"):
                pass
            move.reason = "arrived"
        for raw, speed in [(1500, 1), (1650, 1), (1500, -1), (1250, 0)]:
            self.obs.status(
                decode_status_notification(
                    raw.to_bytes(2, "little")
                    + (16 * speed).to_bytes(2, "little", signed=True)
                )
            )
        self.service.assert_not_called()
        command = items["ha_motion_command"]
        self.assertEqual(
            [stage for stage, _ in command.writes],
            ["requested", "sent", "sent", "sent", "finished"],
        )
        for key in ("ha_motion_command", "suspected_rollback", "unparsed_signal"):
            entity = items[key]
            for stage, attrs in entity.writes:
                entity.restored = SimpleNamespace(
                    last_event_type=stage, last_event_attributes=attrs
                )
                self.assertIsNotNone(await entity.async_get_last_event_data())
        await asyncio.gather(*self.tasks)
        self.assertEqual(self.service.await_count, 3)
        for call in self.service.await_args_list:
            self.assertEqual(call.args[:2], ("logbook", "log"))
            self.assertEqual(set(call.args[2]), {"entity_id", "name", "message"})
            self.assertTrue(call.args[2]["entity_id"].startswith("event.renamed_"))
        calls = str(self.service.await_args_list)
        for token in (
            "E02",
            "상승 중 과부하",
            "연결",
            "4.00",
            "프리셋",
            "99.25",
            "도착",
            "12:34:56",
        ):
            self.assertIn(token, calls)
        for secret in ("private", "DEADBEEF", move.identity["request_id"]):
            self.assertNotIn(secret, calls)
        self.hass.config.language = "en"
        with tracker.request("up") as move:
            move.stop("restart")
            with tracker.write("stop"):
                pass
            move.reason = "replaced"
        await asyncio.gather(*self.tasks)
        message = self.service.await_args.args[2]["message"].lower()
        for phrase in ("target not sent", "stop", "replaced"):
            self.assertIn(phrase, message)

    async def test_target_gap_activity_and_restore(self):
        entity = (await self.entities(self.obs))["ha_motion_command"]
        await entity.async_added_to_hass()
        self.obs.mark_ready()
        tracker = CommandTracker(self.obs)
        for language, target, gap, failure in (
            ("ko", "목표 전송", "전송 지연으로 반복 중단", "정지 쓰기 실패"),
            (
                "en",
                "Target sent",
                "Target repetition ended after a delay",
                "Stop on timeout write failed",
            ),
        ):
            with self.subTest(language=language):
                self.hass.config.language = language
                with tracker.request("height", requested_height_cm=100) as move:
                    move.target_height_cm = 100
                    with tracker.write("target"):
                        pass
                    move.reason = "target_gap"
                    move.stop("timeout")
                    with self.assertRaises(TimeoutError), tracker.write("stop"):
                        raise TimeoutError("DEADBEEF")
                await asyncio.gather(*self.tasks)
                stage, attrs = entity.latest
                self.assertEqual(stage, "finished")
                self.assertEqual(attrs["reason"], "target_gap")
                self.assertEqual(attrs["transmission"], "unknown")
                self.assertEqual(attrs["timeout_heartbeat_result"], "not_attempted")
                entity.restored = SimpleNamespace(
                    last_event_type=stage, last_event_attributes=attrs
                )
                self.assertIs(await entity.async_get_last_event_data(), entity.restored)
                message = self.service.await_args.args[2]["message"]
                for text in (target, gap, failure):
                    self.assertIn(text, message)
                for secret in (
                    "DEADBEEF",
                    "private",
                    attrs["request_id"],
                    "target_gap",
                ):
                    self.assertNotIn(secret, message)
                self.assertEqual(self.service.await_count, 1)
                self.service.reset_mock()

    async def test_stop_and_interrupted_writes(self):
        entity = (await self.entities(self.obs))["ha_motion_command"]
        await entity.async_added_to_hass()
        self.obs.mark_ready()
        tracker = CommandTracker(self.obs)
        with (
            self.assertRaises(asyncio.CancelledError),
            tracker.request("down"),
            tracker.write("target"),
        ):
            raise asyncio.CancelledError
        with self.assertRaises(TimeoutError), tracker.request("stop") as stop:
            stop.stop("manual")
            with tracker.write("stop"):
                pass
            stop.stop_target_cm = 72
            with tracker.write("target"):
                raise TimeoutError("DEADBEEF")
        await asyncio.gather(*self.tasks)
        first, second = [c.args[2]["message"] for c in self.service.await_args_list]
        self.assertIn("전송 불명", first)
        self.assertNotIn("미전송", first)
        self.assertIn("정지 요청 전송됨", second)
        self.assertIn("정지 보조 목표 쓰기 실패", second)
        self.assertNotIn("DEADBEEF", second)
        stage, attrs = entity.latest
        self.assertEqual(attrs["manual_heartbeat_result"], "not_attempted")
        for invalid in (
            {"request_id": "private"},
            {"manual_stop_result": "private"},
            {"manual_stop_attempted_at": "2025-02-31T00:00:00+00:00"},
            {"target_count": True},
            {"stop_target_cm": float("nan")},
            {"reason": "private"},
        ):
            entity.restored = SimpleNamespace(
                last_event_type=stage, last_event_attributes=attrs | invalid
            )
            self.assertIsNone(await entity.async_get_last_event_data())

    async def test_unavailable_and_failing_activity(self):
        error = (await self.entities(self.obs))["last_error"]
        await error.async_added_to_hass()
        self.obs.mark_ready()
        self.hass.services.has_service.return_value = False
        self.obs.emit(DeskEvent("last_error", "reported", AT, ERROR))
        await asyncio.gather(*self.tasks)
        self.service.assert_not_called()
        self.hass.services.has_service.return_value = True
        self.service.side_effect = RuntimeError("DEADBEEF")
        with self.assertLogs("custom_components.linak_dpi1c", level="DEBUG") as logs:
            for _ in range(2):
                self.obs.emit(DeskEvent("last_error", "reported", AT, ERROR))
            await asyncio.gather(*self.tasks)
        self.assertEqual(len(error.writes), 3)
        self.assertEqual(len(logs.output), 1)
        self.assertNotIn("DEADBEEF", str(logs.output))
