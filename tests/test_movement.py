"""Compare movement decisions with all qualifying observations kept verbatim."""

import unittest
from itertools import product

from custom_components.linak_dpi1c.movement import Movement, Target


class MovementTest(unittest.TestCase):
    def test_calibration_candidates(self):
        def classify(raw, speed, base):
            remaining = 10000 - base - raw
            if speed and abs(remaining) >= 50 and remaining * speed < 0:
                return "physical_override"
            if not speed and abs(remaining) < 50:
                return "arrived"
            return None

        samples = list(product((3910, 3950, 3951, 4000, 4049, 4050, 4090), (-1, 0, 1)))
        for observations in product(samples, repeat=2):
            move = Movement(Target("height", 100), 60)
            candidates = []
            for base, sample in (
                (6000, observations[0]),
                (6000, observations[1]),
                (5970, None),
                (6030, None),
                (6200, None),
                (6000, None),
            ):
                if sample is not None:
                    latest = sample
                    move.observe(*latest)
                else:
                    move.recalibrate(base / 100)
                if classify(*latest, base):
                    candidates.append(latest)
                reasons = {classify(*item, base) for item in candidates}
                expected = next(
                    (r for r in ("physical_override", "arrived") if r in reasons),
                    None,
                )
                self.assertEqual(move.completion, expected, (observations, base))
                self.assertEqual(
                    move.arrived, classify(*latest, base) == "arrived", (latest, base)
                )

        for raw, speed, reason in (
            (3800, 0, "arrived"),
            (3890, 1, "physical_override"),
            (3950, -1, "physical_override"),
        ):
            move = Movement(Target("height", 100), 60)
            self.assertTrue(move.start_target(0))
            move.observe(raw, speed)
            move.recalibrate(62)
            move.observe(3700, 0)
            move.recalibrate(60)
            self.assertEqual(move.completion, reason)
            self.assertFalse(move.arrived)
            self.assertFalse(move.start_target(50_000_000))

    def test_expiration_is_permanent_and_starts_at_handoff(self):
        move = Movement(Target("raw", 3200), 60)
        self.assertFalse(move.expired(500_000_000))
        self.assertTrue(move.start_target(500_000_000))
        self.assertTrue(move.start_target(699_999_999))
        move.recalibrate(62)
        self.assertTrue(move.expired(899_999_999))
        self.assertFalse(move.start_target(899_999_999))
        self.assertEqual(move.last_start_ns, 699_999_999)
        self.assertFalse(move.start_target(700_000_000))
