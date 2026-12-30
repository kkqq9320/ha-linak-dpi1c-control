"""Recognize a short return to rest using only live motion samples."""

from __future__ import annotations

from dataclasses import dataclass

_MAX_GAP_MS = 500
_MAX_PAUSE_MS = 300
_MAX_RETURN_MS = 2000
_MIN_TRAVEL_RAW = 100
_MIN_RETURN_RAW = 350
_MAX_RETURN_RAW = 450


def is_rollback_distance(distance_raw: float) -> bool:
    """Check the raw return distance without rounding fractional units."""
    return _MIN_RETURN_RAW <= distance_raw <= _MAX_RETURN_RAW


@dataclass(frozen=True)
class Rollback:
    """One completed candidate, in monotonic milliseconds and 0.01 cm."""

    start_ms: int
    reversal_ms: int
    direction: str
    peak_raw: int
    stop_raw: int
    distance_raw: int


@dataclass
class _Movement:
    sign: int
    start_ms: int
    start_raw: int
    peak_raw: int
    pause_ms: int | None = None


class RollbackDetector:
    """Track the original movement until the first stop after a reversal."""

    def __init__(self) -> None:
        self._last_ms: int | None = None
        self._movement: _Movement | None = None
        self.reversal_ms: int | None = None

    def feed(self, raw_height: int, speed: float, now_ms: int) -> Rollback | None:
        """Consume a validated status. A gap breaks continuity between samples."""
        previous = self._last_ms
        if previous is not None and not 0 <= now_ms - previous <= _MAX_GAP_MS:
            self._movement = None
            self.reversal_ms = None
            if now_ms < previous:
                return None
        self._last_ms = now_ms
        sign = (speed > 0) - (speed < 0)
        move = self._movement
        if move is not None and self.reversal_ms is not None:
            reversal = self.reversal_ms
            if now_ms - reversal <= _MAX_RETURN_MS and sign == -move.sign:
                return None
            self.reversal_ms = None
            self._movement = None
            if not sign and now_ms - reversal <= _MAX_RETURN_MS:
                distance = (move.peak_raw - raw_height) * move.sign
                if is_rollback_distance(distance):
                    return Rollback(
                        move.start_ms,
                        reversal,
                        "up" if move.sign > 0 else "down",
                        move.peak_raw,
                        raw_height,
                        distance,
                    )
                return None
            # A second reversal or timeout can only start a new movement.
            move = None

        if move is not None:
            if (raw_height - move.peak_raw) * move.sign > 0:
                move.peak_raw = raw_height
            if not sign:
                if move.pause_ms is None:
                    move.pause_ms = now_ms
                elif now_ms - move.pause_ms > _MAX_PAUSE_MS:
                    self._movement = None
                return None
            if sign == move.sign and move.pause_ms is None:
                return None
            if sign != move.sign and previous is not None:
                # Without a zero sample, time from the last forward sample.
                reference = move.pause_ms if move.pause_ms is not None else previous
                travel = (move.peak_raw - move.start_raw) * move.sign
                if now_ms - reference <= _MAX_PAUSE_MS and travel >= _MIN_TRAVEL_RAW:
                    self.reversal_ms = now_ms
                    return None

        if sign:
            self._movement = _Movement(sign, now_ms, raw_height, raw_height)
        return None
