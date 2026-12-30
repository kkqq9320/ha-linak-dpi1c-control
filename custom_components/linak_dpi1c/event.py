"""Publish desk observations and validate Home Assistant's saved snapshots."""

from __future__ import annotations

import re
from datetime import datetime

from homeassistant.components.event import (
    EventEntity,
    EventEntityDescription,
    EventExtraStoredData,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .activity import async_log_activity
from .commands import STOP_PARTS, STOP_PURPOSES, write_name
from .entity import LinakDpi1cEntity
from .observations import DeskEvent
from .protocol import (
    CURRENT_HEIGHT_MAX_CM,
    END_STOP_MARGIN_RAW,
    HEIGHT_SCALE,
    HEIGHT_TRAVEL_CM,
    error_meaning,
)
from .rollback import is_rollback_distance

EVENTS = (
    ("last_error", "Last error", ["reported", "found_on_read"]),
    ("unparsed_signal", "Unparsed signal", ["unparsed", "oversize"]),
    ("suspected_rollback", "Suspected anti-collision reversal", ["suspected"]),
    ("ha_motion_command", "HA motion command", ["requested", "sent", "finished"]),
)
_COMMANDS = ("height", "up", "down", "preset", "stop", "internal")
_RESULTS = ("not_attempted", "sent", "failed", "cancelled")
_REASONS = (
    "arrived",
    "stopped",
    "not_sent",
    "replaced",
    "cancelled",
    "physical_override",
    "timeout",
    "target_gap",
    "communication_failure",
    "unknown",
    "disconnected",
    "sent",
)
_MARGIN = END_STOP_MARGIN_RAW / HEIGHT_SCALE


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities(
        LinakDeskEvent(
            entry.runtime_data,
            EventEntityDescription(
                key=key,
                translation_key=key,
                name=name,
                entity_category=EntityCategory.DIAGNOSTIC,
                event_types=types,
            ),
        )
        for key, name, types in EVENTS
    )


def _utc(value: object) -> bool:
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?\+00:00",
        value,
    ):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _height(value: object) -> bool:
    return (
        type(value) in (int, float)
        and -_MARGIN <= value <= CURRENT_HEIGHT_MAX_CM + HEIGHT_TRAVEL_CM + _MARGIN
    )


def _identity(fields: dict) -> bool:
    request_id = fields.get("request_id")
    return (
        isinstance(request_id, str)
        and re.fullmatch("[0-9a-f]{32}", request_id) is not None
        and fields.get("command_type") in _COMMANDS
    )


def _write_fields(fields: dict, expected: set[str], sent: bool) -> bool:
    expected.update(("write_type", "attempted_at"))
    if sent:
        expected.add("sent_at")
    if "stop_reason" in fields:
        expected.add("stop_reason")
        if (
            fields["stop_reason"] not in STOP_PURPOSES
            or fields.get("write_type") == "target"
        ):
            return False
    return (
        fields.get("write_type") in ("target", *STOP_PARTS)
        and fields.keys() == expected
    )


def _rollback(fields: dict) -> bool:
    expected = {
        "observed_at",
        "reversed_at",
        "stopped_at",
        "direction",
        "peak_height_cm",
        "stop_height_cm",
        "distance_cm",
        "command_overlap",
    }
    distance = fields.get("distance_cm")
    if not (
        fields.get("direction") in ("up", "down")
        and _height(fields.get("peak_height_cm"))
        and _height(fields.get("stop_height_cm"))
        and type(distance) in (float, int)
        and is_rollback_distance(distance * HEIGHT_SCALE)
        and fields.get("stopped_at") == fields["observed_at"]
    ):
        return False
    overlap = fields.get("command_overlap")
    if overlap in ("none", "unknown"):
        return fields.keys() == expected
    if not _identity(fields):
        return False
    expected.update(("request_id", "command_type"))
    if overlap == "requested":
        return fields.keys() == expected | {"requested_at"}
    return overlap in ("sent", "uncertain") and _write_fields(
        fields, expected, overlap == "sent"
    )


def _finished(fields: dict, expected: set[str]) -> bool:
    expected.update(("reason", "target_count", "transmission"))
    count = fields.get("target_count")
    if not (
        type(count) is int
        and 0 <= count <= 2**31 - 1
        and fields.get("reason") in _REASONS
        and fields.get("transmission") in ("not_attempted", "sent", "unknown")
    ):
        return False
    if count:
        expected.add("last_target_sent_at")
    writes = ["target"]
    for purpose in STOP_PURPOSES:
        if f"{write_name(purpose, 'stop')}_result" in fields:
            writes.extend(write_name(purpose, part) for part in STOP_PARTS)
    # Standalone internal writes can have no stop purpose.
    writes.extend(part for part in STOP_PARTS if f"{part}_result" in fields)
    for part in writes:
        result = fields.get(f"{part}_result")
        if result not in _RESULTS:
            return False
        expected.add(f"{part}_result")
        if result != "not_attempted":
            expected.update((f"{part}_attempted_at", f"{part}_completed_at"))
    return fields.keys() == expected


def _command(stage: str, fields: dict) -> bool:
    if not _identity(fields):
        return False
    expected = {"command_type", "request_id", "observed_at"}
    kind = fields["command_type"]
    if kind != "internal":
        expected.add("requested_at")
    if kind == "preset":
        preset = fields.get("preset")
        if type(preset) is not int or not 1 <= preset <= 4:
            return False
        expected.add("preset")
    if kind == "height":
        if not _height(fields.get("requested_height_cm")):
            return False
        expected.add("requested_height_cm")
    if stage == "requested":
        return kind != "internal" and fields.keys() == expected
    for name in ("target_height_cm", "stop_target_cm"):
        if name in fields:
            if not _height(fields[name]):
                return False
            expected.add(name)
    if stage == "sent":
        return _write_fields(fields, expected, True)
    return _finished(fields, expected)


def _valid_snapshot(key: str, stage: str, fields: dict) -> bool:
    if not isinstance(fields, dict) or "observed_at" not in fields:
        return False
    if any(
        not isinstance(k, str) or (k.endswith("_at") and not _utc(v))
        for k, v in fields.items()
    ):
        return False
    if key == "last_error":
        code = fields.get("code")
        return (
            fields.keys() == {"observed_at", "code", "meaning"}
            and isinstance(code, str)
            and re.fullmatch("E[0-9]{2}", code) is not None
            and fields["meaning"] == error_meaning(code)
        )
    if key == "unparsed_signal":
        if stage == "oversize":
            size = fields.get("length")
            return (
                fields.keys() == {"observed_at", "length"}
                and type(size) is int
                and 8 < size <= 2**31 - 1
            )
        value = fields.get("hex_value")
        return (
            fields.keys() == {"observed_at", "hex_value"}
            and isinstance(value, str)
            and re.fullmatch("(?:[0-9A-F]{2}){1,8}", value) is not None
        )
    if key == "suspected_rollback":
        return _rollback(fields)
    return key == "ha_motion_command" and _command(stage, fields)


class LinakDeskEvent(LinakDpi1cEntity, EventEntity):
    """Keep the last event visible even when the desk is offline."""

    @property
    def available(self) -> bool:
        return True

    @callback
    def _handle_coordinator_update(self) -> None:
        """Only a new observation should write event state."""

    async def async_get_last_state(self):
        state = await super().async_get_last_state()
        return state if state and _utc(state.state) else None

    async def async_get_last_event_data(self) -> EventExtraStoredData | None:
        try:
            data = await super().async_get_last_event_data()
        except (TypeError, ValueError, AttributeError):
            return None
        if (
            data
            and data.last_event_type in self.event_types
            and _valid_snapshot(
                self.entity_description.key,
                data.last_event_type,
                data.last_event_attributes,
            )
        ):
            return data
        return None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.client.observations.subscribe(
                self.entity_description.key, self._publish
            )
        )

    @callback
    def _publish(self, event: DeskEvent) -> None:
        attributes = dict(event.attributes, observed_at=event.observed_at.isoformat())
        if event.event_type not in self.event_types or not _valid_snapshot(
            event.key, event.event_type, attributes
        ):
            self.coordinator.client.observations.warn_once()
            return
        self._trigger_event(event.event_type, attributes)
        self.async_write_ha_state()
        if event.key == "unparsed_signal" or (
            event.key == "ha_motion_command" and event.event_type != "finished"
        ):
            return
        self.hass.async_create_task(
            async_log_activity(
                self.hass, self.entity_id, event, self.coordinator.client.observations
            ),
            eager_start=False,
        )
