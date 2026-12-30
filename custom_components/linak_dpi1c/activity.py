"""Localize selected desk observations for Home Assistant Activity."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from homeassistant.core import HomeAssistant
from homeassistant.helpers.translation import async_get_translations
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .observations import Attribute, DeskEvent, DeskObservations


def _command_summary(
    fields: Mapping[str, Attribute], label: Callable[[str], str], ko: bool
) -> str:
    kind = fields["command_type"]
    parts = [label("command_type")]
    if kind == "preset":
        parts[0] += f" {fields['preset']}"
    target = fields.get("target_height_cm", fields.get("requested_height_cm"))
    if target is not None:
        parts[0] += f" {target:.2f} cm"

    if kind not in ("stop", "internal") or target is not None or fields["target_count"]:
        if fields["target_count"]:
            parts.append("목표 전송" if ko else "Target sent")
        if fields["target_result"] in ("cancelled", "failed"):
            parts.append(
                "마지막 목표 전송 불명" if ko else "Last target transmission uncertain"
            )
        elif not fields["target_count"]:
            parts.append("목표 미전송" if ko else "Target not sent")

    for key, result in fields.items():
        stop = key == "stop_result" or key.endswith("_stop_result")
        auxiliary = key.endswith(("_heartbeat_result", "_stop_target_result"))
        if stop or (auxiliary and result in ("failed", "cancelled")):
            parts.append(label(key))
    if kind == "internal" and len(parts) == 1:
        parts.append(label("transmission"))
    parts.append(label("reason"))
    return " · ".join(parts)


async def async_log_activity(
    hass: HomeAssistant,
    entity_id: str,
    event: DeskEvent,
    observations: DeskObservations,
) -> None:
    """Send one summary without exposing raw signals, request IDs or exceptions."""
    try:
        if not hass.services.has_service("logbook", "log"):
            return
        language = hass.config.language
        ko = language == "ko"
        strings = await async_get_translations(hass, language, "entity", {DOMAIN})
        prefix = f"component.{DOMAIN}.entity.event.{event.key}"
        fields = event.attributes

        def label(key: str) -> str:
            value = event.event_type if key == "event_type" else fields[key]
            path = f"{prefix}.state_attributes.{key}"
            translated = strings[f"{path}.state.{value}"]
            if key.endswith("_result"):
                name = strings[f"{path}.name"]
                return f"{name} {translated}" if ko else f"{name} {translated.lower()}"
            return translated

        if event.key == "last_error":
            message = f"{label('event_type')} · {fields['code']} {label('meaning')}"
        elif event.key == "suspected_rollback":
            distance = f"{fields['distance_cm']:.2f} cm"
            returned = f"{distance} 복귀" if ko else f"Returned {distance}"
            message = (
                f"{label('direction')} {fields['peak_height_cm']:.2f} → "
                f"{fields['stop_height_cm']:.2f} cm · {returned} · {label('command_overlap')}"
            )
        elif event.key == "ha_motion_command" and event.event_type == "finished":
            message = _command_summary(fields, label, ko)
        else:
            return

        observed = dt_util.as_local(event.observed_at).isoformat(
            " ", timespec="milliseconds"
        )
        await hass.services.async_call(
            "logbook",
            "log",
            {
                "entity_id": entity_id,
                "name": strings[f"{prefix}.name"],
                "message": f"{message} · {'관찰' if ko else 'Observed'} {observed}",
            },
            blocking=True,
        )
    except Exception:  # noqa: BLE001 - Activity is optional and can fail independently
        observations.warn_once()
