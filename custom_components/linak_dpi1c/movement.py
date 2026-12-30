"""Target intent, calibration and write eligibility for one desk movement."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from .protocol import (
    has_arrived_at_target,
    is_opposing_physical_motion,
    raw_to_cm,
    target_max_height_cm,
    target_min_height_cm,
)

MOVE_TARGET_GAP_NS = 200_000_000


@dataclass(frozen=True)
class Target:
    """Absolute height, or a fixed raw position for a preset or travel limit."""

    kind: Literal["height", "raw"]
    value: float

    def resolve(self, base_cm: float) -> float:
        height = (
            self.value if self.kind == "height" else raw_to_cm(int(self.value), base_cm)
        )
        return min(
            max(height, target_min_height_cm(base_cm)), target_max_height_cm(base_cm)
        )


@dataclass
class Movement:
    """Recheck provisional evidence until handoff, then latch any completion."""

    target: Target
    base_cm: float
    last_start_ns: int | None = None
    gap_detected: bool = False
    arrived: bool = False
    closed: bool = False
    _latest: tuple[int, float] | None = None
    _up: int | None = None
    _down: int | None = None
    _stopped: set[int] = field(default_factory=set)
    _reason: str | None = None

    @property
    def target_cm(self) -> float:
        return self.target.resolve(self.base_cm)

    def _remaining(self, raw: int) -> float:
        # Remove floating-point noise at the exact tolerance boundary. Desk
        # positions and calibration are both measured in hundredths of a cm.
        return round(self.target_cm - raw_to_cm(raw, self.base_cm), 10)

    def _opposes(self, raw: int, speed: float) -> bool:
        return is_opposing_physical_motion(0, self._remaining(raw), speed)

    def _at_target(self, raw: int) -> bool:
        return has_arrived_at_target(0, self._remaining(raw), 0)

    def discard_samples(self) -> None:
        """Do not carry an offline position into the first live connection."""
        self._latest = None
        self.arrived = False
        self._clear_candidates()

    def observe(self, raw: int, speed: float) -> None:
        self._latest = raw, speed
        self.arrived = not speed and self._at_target(raw)
        opposing = self._opposes(raw, speed)
        if self.last_start_ns is not None or self.closed:
            if opposing:
                self._reason = "physical_override"
            elif self.arrived and self._reason is None:
                self._reason = "arrived"
            return

        # Only qualifying samples become candidates. Among moving samples the
        # farthest in each direction remains opposing for the widest base range.
        if self.arrived:
            self._stopped.add(raw)
        elif opposing and speed > 0:
            self._up = raw if self._up is None else max(raw, self._up)
        elif opposing:
            self._down = raw if self._down is None else min(raw, self._down)

    def recalibrate(self, base_cm: float) -> None:
        self.base_cm = base_cm
        if self._latest is not None:
            self.observe(*self._latest)

    @property
    def completion(self) -> str | None:
        if self._reason is not None:
            return self._reason
        if (self._up is not None and self._opposes(self._up, 1)) or (
            self._down is not None and self._opposes(self._down, -1)
        ):
            return "physical_override"
        if any(self._at_target(raw) for raw in self._stopped):
            return "arrived"
        return None

    def _clear_candidates(self) -> None:
        self._up = self._down = None
        self._stopped.clear()

    def retire(self) -> None:
        """End target writes while still watching for manual intervention."""
        self._reason = self.completion
        self._clear_candidates()
        self.closed = True

    def expired(self, now_ns: int) -> bool:
        if (
            self.last_start_ns is not None
            and now_ns - self.last_start_ns >= MOVE_TARGET_GAP_NS
        ):
            self.gap_detected = True
        return self.gap_detected

    def start_target(self, now_ns: int) -> bool:
        """Consume permission for one target immediately before the BLE call."""
        if self.closed or self.completion is not None or self.expired(now_ns):
            return False
        self.last_start_ns = now_ns
        self._clear_candidates()
        return True
