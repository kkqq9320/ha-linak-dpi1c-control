"""Per-desk motion requests and evidence of writes handed to Bluetooth."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from uuid import uuid4

from .observations import Attribute, DeskEvent, DeskObservations

STOP_PURPOSES = ("manual", "arrival", "timeout", "restart", "interrupted")
STOP_PARTS = ("stop", "stop_target", "heartbeat")


def write_name(purpose: str | None, part: str) -> str:
    """Return the shared prefix for a write's result and timestamps."""
    return f"{purpose}_{part}" if purpose else part


@dataclass
class Command:
    """One request, including any stops performed on its behalf."""

    identity: dict[str, Attribute]
    target_height_cm: float | None = None
    stop_target_cm: float | None = None
    target_count: int = 0
    reason: str = "not_sent"
    stop_reason: str | None = None
    results: dict[str, Attribute] = field(
        default_factory=lambda: {
            "transmission": "not_attempted",
            "target_result": "not_attempted",
        }
    )
    first_attempt_ms: int | None = None
    delegated: bool = False
    finished_ms: int | None = None

    def attributes(self) -> dict[str, Attribute]:
        attrs = self.identity.copy()
        if self.target_height_cm is not None:
            attrs["target_height_cm"] = self.target_height_cm
        if self.stop_target_cm is not None:
            attrs["stop_target_cm"] = self.stop_target_cm
        return attrs

    def stop(self, purpose: str) -> None:
        self.stop_reason = purpose
        for part in STOP_PARTS:
            self.results[f"{write_name(purpose, part)}_result"] = "not_attempted"


@dataclass
class _Evidence:
    """A request or a write interval. Never retain the control payload."""

    command: Command
    start_ms: int
    at: datetime
    write_type: str | None = None
    stop_reason: str | None = None
    completed_ms: int | None = None
    sent_at: datetime | None = None
    skipped: bool = False

    def fields(self, end_ms: int) -> dict[str, Attribute]:
        attrs = self.command.identity
        fields = {key: attrs[key] for key in ("command_type", "request_id")}
        if not self.write_type:
            return fields | {"requested_at": self.at.isoformat()}
        fields.update(write_type=self.write_type, attempted_at=self.at.isoformat())
        if self.stop_reason:
            fields["stop_reason"] = self.stop_reason
        if (
            self.sent_at
            and self.completed_ms is not None
            and self.completed_ms <= end_ms
        ):
            fields["sent_at"] = self.sent_at.isoformat()
        return fields


class CommandTracker:
    """Follow a request from setup into its move task, without a control lock."""

    def __init__(self, observations: DeskObservations) -> None:
        self._obs = observations
        self._current: ContextVar[Command | None] = ContextVar("command", default=None)
        self._moves: dict[asyncio.Task, Command] = {}
        # More than two full 45 s moves at a 50 ms interval.
        self._history: deque[_Evidence] = deque(maxlen=2048)
        self._since: int | None = None

    def current(self) -> Command:
        command = self._current.get()
        assert command is not None
        return command

    def connected(self) -> None:
        self._since = self._obs.now_ms()
        # A reconnect may share a clock tick with the previous disconnect.
        self._history = deque(
            (item for item in self._history if item.command.finished_ms is None),
            maxlen=self._history.maxlen,
        )

    def disconnected(self) -> None:
        # Requests can span a reconnect. Only continuity of observation is lost.
        self._since = None

    def _remember(self, evidence: _Evidence) -> None:
        if len(self._history) == self._history.maxlen and self._since is not None:
            oldest = self._history[0]
            cutoff = oldest.completed_ms
            if oldest.write_type is None:
                cutoff = oldest.command.first_attempt_ms
            if cutoff is None:
                cutoff = oldest.command.finished_ms
            self._since = max(
                self._since, (cutoff if cutoff is not None else evidence.start_ms) + 1
            )
        self._history.append(evidence)

    def overlap(self, start_ms: int, end_ms: int) -> dict[str, Attribute]:
        """Find the latest overlapping write, falling back to a request alone."""
        if self._since is None or start_ms < self._since:
            return {"command_overlap": "unknown"}
        pending = None
        for item in reversed(self._history):
            if item.start_ms > end_ms:
                continue
            finished = item.command.finished_ms
            if finished is not None and finished < start_ms:
                continue
            if item.write_type is None:
                first = item.command.first_attempt_ms
                if pending is None and (first is None or first > end_ms):
                    pending = item
            elif (
                item.write_type == "target"
                or item.completed_ms is None
                or item.completed_ms >= start_ms
            ):
                fields = item.fields(end_ms)
                fields["command_overlap"] = (
                    "sent" if "sent_at" in fields else "uncertain"
                )
                return fields
        if pending is not None:
            return pending.fields(end_ms) | {"command_overlap": "requested"}
        return {"command_overlap": "none"}

    def _emit(self, stage: str, at: datetime, attrs: dict[str, Attribute]) -> None:
        try:
            self._obs.emit(DeskEvent("ha_motion_command", stage, at, attrs))
        except Exception:  # noqa: BLE001 - a diagnostic sink must never break control
            self._obs.warn_once()

    @contextmanager
    def request(self, kind: str, **details: Attribute) -> Iterator[Command]:
        """Internal operations share the calling request or get their own ID."""
        current = self._current.get()
        if kind == "internal" and current is not None and current.finished_ms is None:
            yield current
            return

        command = Command({"request_id": uuid4().hex, "command_type": kind, **details})
        token = self._current.set(command)
        try:
            if kind != "internal":
                at = self._obs.utcnow()
                command.identity["requested_at"] = at.isoformat()
                self._remember(_Evidence(command, self._obs.now_ms(), at))
                self._emit("requested", at, command.identity)
            yield command
        except asyncio.CancelledError:
            command.reason = "cancelled"
            raise
        except Exception:
            command.reason = (
                "not_sent"
                if kind == "preset" and command.target_height_cm is None
                else "communication_failure"
            )
            raise
        finally:
            self._current.reset(token)
            if not command.delegated:
                self._finish(command)

    def follow(self, task: asyncio.Task, command: Command) -> None:
        """The task inherits the context. Its callback also sees pre-start cancellation."""
        command.delegated = True
        command.reason = "cancelled"
        self._moves[task] = command
        task.add_done_callback(self._done)

    def cancelling(self, task: asyncio.Task, reason: str) -> None:
        if (command := self._moves.get(task)) and command.reason != "target_gap":
            command.reason = reason

    def _done(self, task: asyncio.Task) -> None:
        self._finish(self._moves.pop(task))

    def _finish(self, command: Command) -> None:
        command.finished_ms = self._obs.now_ms()
        reason = command.reason
        if command.results["transmission"] == "unknown" and reason in (
            "communication_failure",
            "cancelled",
            "arrived",
        ):
            reason = "unknown"
        self._emit(
            "finished",
            self._obs.utcnow(),
            command.attributes()
            | command.results
            | {
                "reason": reason,
                "target_count": command.target_count,
            },
        )

    @contextmanager
    def write(self, wire: str) -> Iterator[_Evidence]:
        """Capture an attempt immediately before the write, then its actual return."""
        with self.request("internal") as command:
            purpose = command.stop_reason
            if wire == "target":
                if purpose == "manual":
                    wire = "stop_target"
                else:
                    purpose = None
            part = write_name(purpose, wire)
            attempt = _Evidence(
                command, self._obs.now_ms(), self._obs.utcnow(), wire, purpose
            )
            if command.first_attempt_ms is None:
                command.first_attempt_ms = attempt.start_ms
            self._remember(attempt)
            results = command.results
            outcome = "failed"
            try:
                yield attempt
                if attempt.skipped:
                    # A repeat can expire during preparation, before yielding to BLE.
                    self._history.pop()
                    return
                outcome = "sent"
            except asyncio.CancelledError:
                outcome = "cancelled"
                raise
            finally:
                if not attempt.skipped:
                    attempt.completed_ms = self._obs.now_ms()
                    at = self._obs.utcnow()
                    results[f"{part}_attempted_at"] = attempt.at.isoformat()
                    results[f"{part}_result"] = outcome
                    results[f"{part}_completed_at"] = at.isoformat()
                    if outcome != "sent":
                        results["transmission"] = "unknown"

            attempt.sent_at = at
            results["transmission"] = "sent"
            if command.reason == "not_sent":
                command.reason = "sent"
            if wire == "target":
                command.target_count += 1
                results["last_target_sent_at"] = at.isoformat()
                if command.target_count > 1:
                    return
            fields = attempt.fields(attempt.completed_ms)
            self._emit("sent", at, command.attributes() | fields)
