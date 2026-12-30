"""Command intervals use monotonic time even when the wall clock changes."""

import unittest
from datetime import UTC, datetime, timedelta

from custom_components.linak_dpi1c.commands import CommandTracker
from custom_components.linak_dpi1c.observations import DeskObservations
from custom_components.linak_dpi1c.protocol import decode_status_notification


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.ms = 0
        self.utc = datetime(2025, 1, 1, tzinfo=UTC)
        self.events = []
        self.obs = DeskObservations(now_ms=lambda: self.ms, utcnow=lambda: self.utc)
        self.tracker = CommandTracker(self.obs)
        self.obs.overlap = self.tracker.overlap
        self.obs.subscribe("ha_motion_command", self.events.append)
        self.obs.subscribe("suspected_rollback", self.events.append)
        self.obs.mark_ready()
        self.tracker.connected()

    def move(self, when):
        self.ms = when
        with self.tracker.request("up"), self.tracker.write("target"):
            self.utc -= timedelta(seconds=1)
        return self.events[-2]

    def test_command_overlap(self):
        self.move(999)
        self.assertEqual(self.tracker.overlap(1000, 4400), {"command_overlap": "none"})
        first = self.move(1000)
        for ms, raw, speed in [
            (3000, 2000, 1),
            (3400, 2217, 1),
            (3600, 2100, -1),
            (4100, 1900, -1),
            (4400, 1814, 0),
        ]:
            self.ms = ms
            packet = raw.to_bytes(2, "little") + (16 * speed).to_bytes(
                2, "little", signed=True
            )
            self.obs.status(decode_status_notification(packet))
        rollback = self.events[-1]
        self.assertEqual(rollback.key, "suspected_rollback")
        self.assertEqual(rollback.attributes["command_overlap"], "sent")
        for key in ("request_id", "command_type", "write_type", "attempted_at"):
            self.assertEqual(rollback.attributes[key], first.attributes[key])
        self.assertEqual(rollback.attributes["sent_at"], first.observed_at.isoformat())
        self.move(4401)
        matched = self.tracker.overlap(1000, 4400)
        self.assertEqual(matched["request_id"], first.attributes["request_id"])

    def test_command_overlap_pending_active_and_latest(self):
        overlap = self.tracker.overlap
        with self.tracker.request("down"):
            self.ms = 50
            self.assertEqual(overlap(10, 50)["command_overlap"], "requested")
            with self.tracker.write("target"):
                self.ms = 60
                self.assertEqual(overlap(55, 60)["command_overlap"], "uncertain")
                self.ms = 70
            self.assertEqual(overlap(55, 60)["command_overlap"], "uncertain")
            self.ms = 100
            self.assertEqual(overlap(90, 100)["command_overlap"], "sent")
            latest = self.move(100).attributes["request_id"]
            self.assertEqual(overlap(90, 100)["request_id"], latest)
        self.assertEqual(overlap(101, 102)["command_overlap"], "none")
        self.ms = 105
        with (
            self.assertRaises(TimeoutError),
            self.tracker.request("up"),
            self.tracker.write("target"),
        ):
            raise TimeoutError
        self.assertEqual(overlap(100, 105)["command_overlap"], "uncertain")

    def test_command_overlap_reconnect_during_write(self):
        overlap = self.tracker.overlap
        self.move(10)
        with self.tracker.request("height", requested_height_cm=100):
            request = self.events[-1]
            self.tracker.disconnected()
            self.tracker.connected()
            self.assertEqual(overlap(10, 10)["command_overlap"], "requested")
            with self.tracker.write("target"):
                self.ms = 20
                self.tracker.disconnected()
                self.tracker.connected()
                self.assertEqual(overlap(20, 20)["command_overlap"], "uncertain")
            self.ms = 30
            self.assertEqual(
                overlap(30, 30)["request_id"], request.attributes["request_id"]
            )
        self.assertEqual(overlap(20, 30)["command_overlap"], "sent")
        self.assertEqual(overlap(31, 31)["command_overlap"], "none")

    def test_command_overlap_truncation_and_connection_gap(self):
        overlap = self.tracker.overlap
        self.assertEqual(overlap(-1, 0)["command_overlap"], "unknown")
        for ms in range(1, 2200):
            self.move(ms)
        self.assertEqual(overlap(1, 2200)["command_overlap"], "unknown")
        self.assertEqual(overlap(2199, 2200)["command_overlap"], "sent")
        self.tracker.disconnected()
        self.assertEqual(overlap(2199, 2200)["command_overlap"], "unknown")
        self.ms = 2500
        self.tracker.connected()
        self.assertEqual(overlap(2499, 2501)["command_overlap"], "unknown")
        self.assertEqual(overlap(2500, 2501)["command_overlap"], "none")
