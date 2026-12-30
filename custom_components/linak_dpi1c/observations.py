"""Per-desk diagnostic snapshots and delivery, independent of desk control."""

from __future__ import annotations

import logging
from collections import defaultdict, deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic_ns
from types import MappingProxyType
from typing import Literal

from .protocol import HEIGHT_SCALE, DeskStatus, ErrorReport, decode_error, error_meaning
from .rollback import RollbackDetector

_LOGGER = logging.getLogger(__name__)

Attribute = str | int | float | bool | None
Overlap = Callable[[int, int], Mapping[str, Attribute]]
Reception = Literal["pending", "receiving", "unsupported", "failed"]


@dataclass(frozen=True)
class DeskEvent:
    """Immutable flat attributes, captured before any listener runs."""

    key: str
    event_type: str
    observed_at: datetime
    attributes: Mapping[str, Attribute]

    def __post_init__(self) -> None:
        if self.observed_at.utcoffset() is None:
            raise ValueError("Observation time must include a time zone")
        if not all(isinstance(v, Attribute) for v in self.attributes.values()):
            raise TypeError("Event attributes must be scalar values")
        object.__setattr__(self, "observed_at", self.observed_at.astimezone(UTC))
        object.__setattr__(self, "attributes", MappingProxyType(dict(self.attributes)))


Listener = Callable[[DeskEvent], None]


class DeskObservations:
    """Collect live observations for one desk across connection changes."""

    def __init__(
        self,
        *,
        now_ms: Callable[[], int] = lambda: monotonic_ns() // 1_000_000,
        utcnow: Callable[[], datetime] = lambda: datetime.now(UTC),
        decoder: Callable[[bytes], ErrorReport] = decode_error,
        overlap: Overlap | None = None,
    ) -> None:
        self.now_ms = now_ms
        self.utcnow = utcnow
        self._decoder = decoder
        self.overlap = overlap
        self._listeners: dict[str, list[Listener]] = defaultdict(list)
        self._pending: deque[DeskEvent] = deque(maxlen=32)
        self._ready = False
        self.dropped_events = False
        self.reset_connection()

    def reset_connection(self) -> None:
        """Drop connection-local data, keeping entity subscriptions intact."""
        self.reset_motion()
        # Command requests and writes can span a reconnect during platform setup.
        self._pending = deque(
            (event for event in self._pending if event.key == "ha_motion_command"),
            maxlen=self._pending.maxlen,
        )
        if not self._pending:
            self.dropped_events = False
        self._warned = False
        self._notified = False
        self._active_code: str | None = None
        self._last_signal: tuple[bytes | int, int] | None = None
        self.reception: Reception = "pending"
        self.interpretation = "unknown"
        self.current_error: str | None = None
        if self._listeners.get("current_error"):
            self._publish_current(self.utcnow())

    def reset_motion(self) -> None:
        """Discard incomplete motion after a bad sample or recalibration."""
        self._detector = RollbackDetector()
        self._reversed_at: datetime | None = None

    def subscribe(self, key: str, callback: Listener) -> Callable[[], None]:
        """Register a synchronous listener. Schedule any I/O outside the callback."""
        listeners = self._listeners[key]
        listeners.append(callback)

        def unsubscribe() -> None:
            if callback in listeners:
                listeners.remove(callback)

        return unsubscribe

    def mark_ready(self) -> None:
        """Finish platform setup and deliver startup events once, in order."""
        self._ready = True
        while self._pending:
            self._deliver(self._pending.popleft())

    def emit(self, event: DeskEvent) -> None:
        """Buffer only during initial setup, including events from command tracking."""
        if self._ready:
            self._deliver(event)
        else:
            overflow = len(self._pending) == self._pending.maxlen
            self._pending.append(event)
            if overflow and not self.dropped_events:
                self.dropped_events = True
                self._publish_current(event.observed_at)

    def _deliver(self, event: DeskEvent) -> None:
        for callback in tuple(self._listeners.get(event.key, ())):
            try:
                callback(event)
            except Exception:  # noqa: BLE001 - isolate diagnostic callbacks from control
                self.warn_once()

    def warn_once(self) -> None:
        if not self._warned:
            self._warned = True
            _LOGGER.warning("A desk diagnostic callback failed")

    def _publish_current(self, at: datetime) -> None:
        # A sensor reads the latest value at setup. Never replay old states.
        self._deliver(
            DeskEvent(
                "current_error",
                "changed",
                at,
                {
                    "current_error": self.current_error,
                    "interpretation": self.interpretation,
                    "reception": self.reception,
                    "dropped_events": self.dropped_events,
                },
            )
        )

    def set_reception(self, reception: Reception) -> None:
        """Only a live subscription can sustain a current error state."""
        if self.reception != reception:
            self.reception = reception
            self.current_error = None
            self._publish_current(self.utcnow())

    def error(self, payload: bytes, source: Literal["read", "notification"]) -> None:
        """Apply a candidate signal. Notifications supersede the initial read."""
        if source == "read" and self._notified:
            return
        if source == "notification":
            self._notified = True
        now = self.now_ms()
        at = self.utcnow()
        report = self._decoder(payload)
        before = self.current_error, self.interpretation
        current = None
        kind = report.kind
        if kind == "current":
            current = report.code
        elif kind == "clear":
            current = "no_error"
        self.current_error = current if self.reception == "receiving" else None
        if kind == "unknown":
            self.interpretation = "unknown"
        elif kind in ("unparsed", "oversize"):
            self.interpretation = "unparsed"
        else:
            self.interpretation = "confirmed"

        self._record_error(report, payload, now, at, source)
        if before != (self.current_error, self.interpretation):
            self._publish_current(at)

    def _record_error(
        self, report: ErrorReport, payload: bytes, now: int, at: datetime, source: str
    ) -> None:
        """Keep the last confirmed occurrence separate from the live value."""
        kind = report.kind
        if kind in ("unparsed", "oversize", "occurrence"):
            if self._duplicate(payload, now):
                return
        else:
            self._last_signal = None

        if kind == "clear":
            self._active_code = None
        elif kind == "unparsed":
            self.emit(
                DeskEvent("unparsed_signal", kind, at, {"hex_value": report.hex_value})
            )
        elif kind == "oversize":
            self.emit(DeskEvent("unparsed_signal", kind, at, {"length": report.length}))
        elif kind in ("current", "occurrence") and report.code is not None:
            if kind == "current":
                if report.code == self._active_code:
                    return
                self._active_code = report.code
            event_type = "found_on_read" if source == "read" else "reported"
            self.emit(
                DeskEvent(
                    "last_error",
                    event_type,
                    at,
                    {
                        "code": report.code,
                        "meaning": error_meaning(report.code),
                    },
                )
            )

    def _duplicate(self, payload: bytes, now: int) -> bool:
        # Compare long signals without retaining their contents.
        identity = bytes(payload) if len(payload) <= 8 else hash(bytes(payload))
        if self._last_signal is not None:
            previous, emitted = self._last_signal
            if identity == previous and 0 <= now - emitted < 1000:
                return True
        self._last_signal = identity, now
        return False

    def status(self, status: DeskStatus) -> None:
        """Consume a validated live notification with its calibrated height."""
        now = self.now_ms()
        result = self._detector.feed(status.raw_height, status.speed, now)
        if result is None:
            if self._detector.reversal_ms is None:
                self._reversed_at = None
            elif self._reversed_at is None:
                self._reversed_at = self.utcnow()
            return

        at = self.utcnow()
        reversed_at = self._reversed_at
        self._reversed_at = None
        if reversed_at is None:
            return
        association: Mapping[str, Attribute] = {"command_overlap": "unknown"}
        if self.overlap is not None:
            try:
                fields = dict(self.overlap(result.start_ms - 2000, now))
                if not all(isinstance(v, Attribute) for v in fields.values()):
                    raise TypeError("Invalid command overlap attributes")
                association = fields
            except Exception:  # noqa: BLE001 - isolate diagnostic callbacks from control
                self.warn_once()
        base_raw = round(status.height_cm * HEIGHT_SCALE) - status.raw_height
        self.emit(
            DeskEvent(
                "suspected_rollback",
                "suspected",
                at,
                {
                    **association,
                    "reversed_at": reversed_at.isoformat(),
                    "stopped_at": at.isoformat(),
                    "direction": result.direction,
                    "peak_height_cm": (base_raw + result.peak_raw) / HEIGHT_SCALE,
                    "stop_height_cm": (base_raw + result.stop_raw) / HEIGHT_SCALE,
                    "distance_cm": result.distance_raw / HEIGHT_SCALE,
                },
            )
        )
