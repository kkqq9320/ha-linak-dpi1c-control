"""Synthetic diagnostic inputs, independent of Bluetooth and Home Assistant."""

import unittest
from datetime import UTC, datetime, timedelta

from custom_components.linak_dpi1c.observations import DeskEvent, DeskObservations
from custom_components.linak_dpi1c.protocol import (
    ERROR_CHAR_UUID,
    ErrorReport,
    decode_error,
    decode_status_notification,
)
from custom_components.linak_dpi1c.rollback import RollbackDetector


def fake_decoder(payload):
    return {
        b"active": ErrorReport("current", "E02"),
        b"other": ErrorReport("current", "E99"),
        b"pulse": ErrorReport("occurrence", "E09"),
        b"clear": ErrorReport("clear"),
    }.get(payload, decode_error(payload))


class ObservationsTest(unittest.TestCase):
    def setUp(self):
        self.ms = 0
        self.utc = datetime(2025, 1, 1, tzinfo=UTC)
        self.events = []

    def desk(self, **kwargs):
        return DeskObservations(
            now_ms=lambda: self.ms, utcnow=lambda: self.utc, **kwargs
        )

    def test_receipt_startup_is_independent_and_delivered_once(self):
        desk, other = self.desk(), self.desk()
        signals, second = [], []
        desk.subscribe("unparsed_signal", signals.append)
        desk.error(b"x", "read")
        for value in range(33):
            desk.record_receipt(self.utc, "preset", preset_slot=value % 4 + 1)
        other.record_receipt(self.utc, "calibration", height_base_cm=65)
        self.assertFalse(desk.dropped_events)
        self.assertFalse(signals)
        removed = []
        desk.subscribe("bluetooth_receipt", removed.append)()
        unsubscribe = desk.subscribe("bluetooth_receipt", self.events.append)
        other.subscribe("bluetooth_receipt", second.append)
        self.utc += timedelta(minutes=1)
        desk.mark_ready()
        desk.mark_ready()
        other.mark_ready()
        self.assertFalse(removed)
        self.assertEqual([e.attributes["hex_value"] for e in signals], ["78"])
        self.assertEqual(
            [e.attributes["sequence"] for e in self.events], list(range(2, 34))
        )
        self.assertEqual(self.events[0].observed_at, self.utc - timedelta(minutes=1))
        self.assertEqual(self.events[0].attributes["startup_dropped"], 1)
        self.assertEqual(second[0].attributes["sequence"], 1)
        self.assertNotIn("startup_dropped", second[0].attributes)
        unsubscribe()
        desk.record_receipt(self.utc, "preset", preset_slot=1)
        desk.subscribe("bluetooth_receipt", self.events.append)
        desk.mark_ready()
        self.assertEqual(len(self.events), 32)
        desk.record_receipt(self.utc, "preset", preset_slot=2)
        self.assertEqual(self.events[-1].attributes["sequence"], 35)
        self.assertNotIn("startup_dropped", self.events[-1].attributes)

    def test_verified_only(self):
        self.assertEqual(ERROR_CHAR_UUID, "99fa0003-338a-1024-8a49-009c0215f78a")
        desk = self.desk()
        desk.subscribe("unparsed_signal", self.events.append)
        desk.subscribe("last_error", self.events.append)
        desk.mark_ready()
        desk.set_reception("failed")
        desk.error(b"", "read")
        self.assertEqual(desk.interpretation, "unknown")
        self.assertFalse(self.events)
        for payload in (b"\x00", b"E02", b"\xab" * 8, b"\xab" * 9):
            desk.error(payload, "notification")
            self.assertIsNone(desk.current_error)
            self.assertEqual(desk.reception, "failed")
            self.assertEqual(desk.interpretation, "unparsed")
        self.assertEqual(
            [e.event_type for e in self.events], ["unparsed"] * 3 + ["oversize"]
        )
        self.assertEqual(
            [dict(e.attributes) for e in self.events],
            [
                {"hex_value": "00"},
                {"hex_value": "453032"},
                {"hex_value": "AB" * 8},
                {"length": 9},
            ],
        )
        self.assertEqual(self.events[0].observed_at, self.utc)
        self.assertEqual(decode_error(b""), ErrorReport("unknown"))

    def test_consecutive_duplicates(self):
        for signal, key in ((b"pulse", "last_error"), (b"x", "unparsed_signal")):
            with self.subTest(signal=signal):
                desk = self.desk(decoder=fake_decoder)
                events = []
                desk.subscribe(key, events.append)
                desk.mark_ready()
                for self.ms in (0, 999, 1000):
                    desk.error(signal, "notification")
                    desk.error(signal, "read")
                self.assertEqual(len(events), 2)
                desk.error(b"clear", "notification")
                desk.error(signal, "notification")
                self.assertEqual(len(events), 3)
                self.assertIsNone(desk.current_error)
                desk.reset_connection()
                desk.error(signal, "read")
                self.assertEqual(len(events), 4)

    def test_error_lifetime(self):
        desk = self.desk(decoder=fake_decoder)
        changes = []
        desk.subscribe("current_error", changes.append)
        desk.subscribe("last_error", self.events.append)
        desk.mark_ready()
        desk.set_reception("receiving")
        desk.error(b"active", "read")
        self.assertEqual(desk.current_error, "E02")
        self.assertEqual(self.events[0].event_type, "found_on_read")
        self.assertEqual(self.events[0].attributes["meaning"], "overload_up")
        self.utc += timedelta(minutes=1)
        desk.error(b"active", "notification")
        desk.reset_motion()
        self.assertEqual(desk.current_error, "E02")
        for invalid in (b"", b"?", b"?" * 9):
            desk.error(invalid, "notification")
            self.assertIsNone(desk.current_error)
            desk.error(b"active", "notification")
            self.assertEqual(desk.current_error, "E02")
        self.assertEqual(len(self.events), 1)
        desk.error(b"clear", "notification")
        self.assertEqual(desk.current_error, "no_error")
        desk.error(b"active", "notification")
        desk.error(b"other", "notification")
        self.assertEqual(self.events[-1].attributes["meaning"], "unknown")
        self.assertEqual(desk.current_error, "E99")
        self.assertEqual(desk.interpretation, "confirmed")
        desk.error(b"pulse", "notification")
        self.assertIsNone(desk.current_error)
        self.assertEqual(
            self.events[-1].attributes["meaning"], "internal_communication"
        )
        self.assertEqual(
            [e.attributes["code"] for e in self.events], ["E02", "E02", "E99", "E09"]
        )
        self.assertEqual(self.events[1].event_type, "reported")
        self.assertEqual(self.events[1].observed_at, self.utc)
        desk.error(b"active", "read")
        self.assertEqual(desk.current_error, "E02")
        self.assertEqual(self.events[-1].event_type, "found_on_read")
        desk.reset_connection()
        self.assertEqual(desk.reception, "pending")
        self.assertEqual(desk.interpretation, "unknown")
        self.assertEqual(changes[-1].attributes["reception"], "pending")
        desk.set_reception("failed")
        desk.error(b"other", "read")
        self.assertIsNone(desk.current_error)
        self.assertEqual(self.events[-1].event_type, "found_on_read")
        self.assertEqual(len(self.events), 6)

    def test_startup_is_ordered_bounded_and_isolated(self):
        desk, other = self.desk(), self.desk()
        changes = []
        desk.subscribe("current_error", changes.append)
        for value in range(33):
            desk.error(bytes([value]), "notification")
        self.assertTrue(desk.dropped_events)
        self.assertTrue(changes[-1].attributes["dropped_events"])
        self.assertFalse(other.dropped_events)
        other.error(b"z", "read")
        other.reset_connection()
        other.subscribe("unparsed_signal", self.events.append)
        other.mark_ready()
        self.assertFalse(self.events)
        unsubscribe = desk.subscribe("unparsed_signal", self.events.append)
        self.assertFalse(self.events)
        desk.mark_ready()
        desk.mark_ready()
        self.assertEqual(
            [e.attributes["hex_value"] for e in self.events],
            [f"{value:02X}" for value in range(1, 33)],
        )
        unsubscribe()
        desk.error(b"y", "notification")
        desk.subscribe("unparsed_signal", self.events.append)
        desk.mark_ready()
        self.assertEqual(len(self.events), 32)
        desk.reset_connection()
        self.assertFalse(desk.dropped_events)
        desk.error(b"y", "notification")
        self.assertEqual(len(self.events), 33)

    def test_disabled_keys_snapshot_and_callback_failure(self):
        desk = self.desk()
        desk.error(b"x", "read")
        desk.mark_ready()
        desk.subscribe("unparsed_signal", self.events.append)
        desk.mark_ready()
        self.assertFalse(self.events)

        def broken(event):
            raise RuntimeError("private exception")

        desk.subscribe("ha_motion_command", broken)
        desk.subscribe("ha_motion_command", self.events.append)
        attrs = {"count": 1}
        event = DeskEvent("ha_motion_command", "sent", self.utc, attrs)
        attrs["count"] = 2
        with self.assertLogs(level="WARNING") as logs:
            desk.emit(event)
        self.assertNotIn("private exception", str(logs.output))
        self.assertEqual(self.events[0].attributes["count"], 1)
        with self.assertRaises(TypeError):
            event.attributes["count"] = 3

    def test_rollback_boundaries(self):
        def trace(
            sign=1,
            travel=100,
            wait=300,
            distance=350,
            duration=2000,
            gap=500,
            pause=True,
        ):
            detector = RollbackDetector()
            pivot = 2000 + travel * sign
            turn = 100 + gap + wait
            self.assertIsNone(detector.feed(2000, sign, 100))
            self.assertIsNone(detector.feed(pivot - sign, sign, 100 + gap))
            if pause:
                self.assertIsNone(detector.feed(pivot - sign, 0, 100 + gap))
                self.assertIsNone(detector.feed(pivot - sign, 0, 250 + gap))
            self.assertIsNone(detector.feed(pivot, -sign, turn))
            for elapsed in (500, 1000, 1500, 1900):
                self.assertIsNone(
                    detector.feed(pivot - sign * 400, -sign, turn + elapsed)
                )
            end = pivot - sign * distance
            result = detector.feed(end, 0, turn + duration)
            self.assertIsNone(detector.feed(end, 0, turn + duration + 1))
            return result

        for sign, direction in ((1, "up"), (-1, "down")):
            for pause in (True, False):
                for distance in (350, 450):
                    with self.subTest(sign=sign, pause=pause, distance=distance):
                        result = trace(sign, distance=distance, pause=pause)
                        self.assertEqual(result.direction, direction)
                        self.assertEqual(result.start_ms, 100)
                        self.assertEqual(result.reversal_ms, 900)
                        self.assertEqual(result.peak_raw, 2000 + sign * 100)
                        self.assertEqual(
                            result.stop_raw, result.peak_raw - sign * distance
                        )
                        self.assertEqual(result.distance_raw, distance)
        for args in (
            {"travel": 99},
            {"wait": 301},
            {"wait": 301, "pause": False},
            {"distance": 349},
            {"distance": 451},
            {"duration": 2001},
            {"gap": 501},
        ):
            with self.subTest(args=args):
                self.assertIsNone(trace(**args))

    def test_interrupted_reversal(self):
        for interruption in (
            (1800, 1, 400),  # Second reversal.
            (1900, 0, 400),  # First stop too short.
            (1800, -1, 299),  # Reordered.
            (1800, -1, 801),  # Gap.
        ):
            detector = RollbackDetector()
            for sample in [
                (2000, 1, 100),
                (2200, 1, 200),
                (2150, -1, 300),
                interruption,
                (1800, 0, max(650, interruption[2] + 1)),
            ]:
                self.assertIsNone(detector.feed(*sample))
        detector = RollbackDetector()
        for sample in [
            (2000, 1, 0),
            (2200, 0, 100),
            (2200, 1, 200),
            (2200, -1, 300),
            (1800, 0, 400),
        ]:
            self.assertIsNone(detector.feed(*sample))

    def test_calibrated_rollback_and_overlap(self):
        windows = []

        def overlap(start_ms, stop_ms):
            windows.append((start_ms, stop_ms))
            return {"command_overlap": "sent", "request_id": "example"}

        desk = self.desk(overlap=overlap)
        desk.subscribe("suspected_rollback", self.events.append)
        desk.mark_ready()
        reversal = self.utc
        for index, reset in enumerate((desk.reset_motion, desk.reset_connection, None)):
            for offset, raw, speed in [
                (3000, 2000, 1),
                (3400, 2217, 1),
                (3600, 2100, -1),
                (4100, 1900, -1),
                (4400, 1814, 0),
            ]:
                self.ms = index * 2000 + offset
                self.utc = reversal + timedelta(milliseconds=2 * (offset - 3600))
                value = raw.to_bytes(2, "little") + (16 * speed).to_bytes(
                    2, "little", signed=True
                )
                desk.status(decode_status_notification(value, base_height_cm=65.06))
                if offset == 3600 and reset:
                    reset()
        self.assertEqual(windows, [(5000, 8400)])
        self.assertEqual(len(self.events), 1)
        event = self.events[0]
        self.assertEqual(event.event_type, "suspected")
        self.assertEqual(event.observed_at, self.utc)
        self.assertEqual(
            dict(event.attributes),
            {
                "reversed_at": reversal.isoformat(),
                "stopped_at": self.utc.isoformat(),
                "direction": "up",
                "peak_height_cm": 87.23,
                "stop_height_cm": 83.2,
                "distance_cm": 4.03,
                "command_overlap": "sent",
                "request_id": "example",
            },
        )

    def test_unavailable_overlap_and_callback_isolation(self):
        def broken(*args):
            raise RuntimeError("private")

        desk = self.desk()
        desk.subscribe("suspected_rollback", self.events.append)
        desk.mark_ready()
        with self.assertLogs(level="WARNING") as logs:
            self._feed_two_rollbacks(desk, broken)
        self.assertNotIn("private", str(logs.output))
        self.assertEqual(
            [e.attributes["command_overlap"] for e in self.events],
            ["unknown", "unknown"],
        )

    def _feed_two_rollbacks(self, desk, broken):
        for index, desk.overlap in enumerate((None, broken)):
            for offset, height, speed in [
                (0, 800, 1),
                (200, 1000, 1),
                (300, 950, -1),
                (800, 600, 0),
            ]:
                self.ms = index * 2000 + offset
                value = height.to_bytes(2, "little") + (16 * speed).to_bytes(
                    2, "little", signed=True
                )
                desk.status(decode_status_notification(value))

    def test_read_then_notification_and_live_subscription_loss(self):
        desk = self.desk(decoder=fake_decoder)
        desk.set_reception("receiving")
        desk.subscribe("unparsed_signal", self.events.append)
        desk.subscribe("last_error", self.events.append)
        desk.error(b"x", "read")
        desk.error(b"x", "notification")
        desk.error(b"active", "notification")
        desk.error(b"y", "notification")
        desk.error(b"active", "notification")
        self.assertEqual(desk.current_error, "E02")
        desk.set_reception("failed")
        self.assertIsNone(desk.current_error)
        desk.mark_ready()
        self.assertEqual(
            [e.event_type for e in self.events], ["unparsed", "reported", "unparsed"]
        )
