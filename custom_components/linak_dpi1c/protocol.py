"""LINAK DPI1C BLE protocol helpers.

The command bytes in this module are based on the verified ESPHome YAML and
the captured Desk Connect Bluetooth traffic.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

BASE_HEIGHT_CM = 60.0
MIN_HEIGHT_CM = 60.0
MAX_HEIGHT_CM = 125.0
HEIGHT_TRAVEL_CM = MAX_HEIGHT_CM - MIN_HEIGHT_CM
CURRENT_HEIGHT_MIN_CM = 0.0
CURRENT_HEIGHT_MAX_CM = 250.0
MAX_DESK_NAME_LENGTH = 12
HEIGHT_SCALE = 100
MIN_HEIGHT_RAW = 0
MAX_HEIGHT_RAW = int(round(HEIGHT_TRAVEL_CM * HEIGHT_SCALE))
# The desk reports heights slightly past its travel when it rests on an end stop.
# Keep this below ARRIVAL_TOLERANCE_CM, so that such a rest counts as an arrival.
END_STOP_MARGIN_RAW = 40
# Speed uses the upper 12 bits of its field. The lower four are status flags.
SPEED_SCALE_MM_S = 0.09765625
ARRIVAL_TOLERANCE_CM = 0.5
PHYSICAL_STOP_OFFSET_CM = 0.5

LINAK_DPI1C_SERVICE_UUID = "99fa0001-338a-1024-8a49-009c0215f78a"
LINAK_LOCAL_NAMES = ("DESKER",)
CTRL_CHAR_UUID = "99fa0002-338a-1024-8a49-009c0215f78a"
ERROR_CHAR_UUID = "99fa0003-338a-1024-8a49-009c0215f78a"
CONFIG_CHAR_UUID = "99fa0011-338a-1024-8a49-009c0215f78a"
STATUS_CHAR_UUID = "99fa0021-338a-1024-8a49-009c0215f78a"
MOVE_CHAR_UUID = "99fa0031-338a-1024-8a49-009c0215f78a"

KEYLOCK_MODE_DOUBLE_TAP_SECOND_PRESS = 0x01
KEYLOCK_MODE_DOUBLE_TAP = 0x02
KEYLOCK_MODE_CONNECT_DOUBLE_TAP_TILT = 0x04
# The desk can report that its panel is locked for good. The app never sets this.
KEYLOCK_MODE_UNIT_LOCKED = 0x03
KEYLOCK_TIMEOUTS = (3, 6, 10)
KEYLOCK_MODES = (
    0,
    KEYLOCK_MODE_DOUBLE_TAP_SECOND_PRESS,
    KEYLOCK_MODE_DOUBLE_TAP,
    KEYLOCK_MODE_CONNECT_DOUBLE_TAP_TILT,
)

# The settings byte also holds the display unit (0x04 inch, 0x80 mm) and a timer flag.
SETTINGS_ONE_TOUCH = 0x18


@dataclass(frozen=True)
class ErrorReport:
    """Interpretation of 0003, independent of subscription state."""

    kind: Literal["unknown", "unparsed", "oversize", "current", "occurrence", "clear"]
    code: str | None = None
    hex_value: str | None = None
    length: int | None = None


def decode_error(payload: bytes) -> ErrorReport:
    """No DPI1C packet format for an active or cleared error is verified yet."""
    if not payload:
        return ErrorReport("unknown")
    if len(payload) > 8:
        return ErrorReport("oversize", length=len(payload))
    return ErrorReport("unparsed", hex_value=payload.hex().upper())


def error_meaning(code: str) -> str:
    """Return a translation key for an independently verified panel code."""
    return {
        "E01": "position_unknown",
        "E02": "overload_up",
        "E03": "overload_down",
        "E09": "internal_communication",
        "E53": "anti_collision_channel_1",
        "E54": "anti_collision_channel_2",
        "E55": "anti_collision_channel_3",
        "E56": "anti_collision_channel_4",
    }.get(code, "unknown")


@dataclass(frozen=True)
class DeskStatus:
    """Decoded height/status notification from characteristic 0021."""

    height_cm: float
    raw_height: int
    speed: float
    moving: bool
    direction: str


@dataclass(frozen=True)
class ConfigNotification:
    """Decoded configuration notification from characteristic 0011."""

    name: str | None = None
    preset_slot: int | None = None
    preset_raw: int | None = None
    current_height_cm: float | None = None
    keylock_mode: int | None = None
    keylock_timeout: int | None = None
    settings: int | None = None

    @property
    def one_touch_enabled(self) -> bool | None:
        if self.settings is None:
            return None
        return self.settings & SETTINGS_ONE_TOUCH == SETTINGS_ONE_TOUCH

    @property
    def keylock_enabled(self) -> bool | None:
        if self.keylock_mode is None:
            return None
        return self.keylock_mode != 0


def target_min_height_cm(base_height_cm: float) -> float:
    """Return the displayed minimum target height for the calibrated base."""
    return base_height_cm


def target_max_height_cm(base_height_cm: float) -> float:
    """Return the displayed maximum target height for the calibrated base."""
    return base_height_cm + HEIGHT_TRAVEL_CM


def cm_to_raw(height_cm: float, base_height_cm: float = BASE_HEIGHT_CM) -> int:
    raw_height = int(round((height_cm - base_height_cm) * HEIGHT_SCALE))
    return min(max(raw_height, MIN_HEIGHT_RAW), MAX_HEIGHT_RAW)


def raw_to_cm(raw_height: int, base_height_cm: float = BASE_HEIGHT_CM) -> float:
    return base_height_cm + raw_height / HEIGHT_SCALE


def _raw_bytes(height_cm: float, base_height_cm: float) -> bytes:
    return cm_to_raw(height_cm, base_height_cm).to_bytes(2, "little")


def command_stop() -> bytes:
    return bytes((0xFF, 0x00))


def command_heartbeat() -> bytes:
    """Return the move characteristic command that ends a target movement.

    Desk Connect sends it with every stop command, also after an arrival.
    """
    return bytes((0x01, 0x80))


def command_target_height(
    height_cm: float, base_height_cm: float = BASE_HEIGHT_CM
) -> bytes:
    return _raw_bytes(height_cm, base_height_cm)


def has_arrived_at_target(
    current_height_cm: float, target_height_cm: float, speed: float | None
) -> bool:
    return (
        not speed and abs(target_height_cm - current_height_cm) < ARRIVAL_TOLERANCE_CM
    )


def is_opposing_physical_motion(
    current_height_cm: float, target_height_cm: float, speed: float | None
) -> bool:
    """Return true if physical motion is opposite to the active HA target."""
    if not speed:
        return False
    remaining = target_height_cm - current_height_cm
    if abs(remaining) < ARRIVAL_TOLERANCE_CM:
        return False
    return (remaining > 0 and speed < 0) or (remaining < 0 and speed > 0)


def physical_stop_target_height(
    current_height_cm: float,
    speed: float | None,
    base_height_cm: float = BASE_HEIGHT_CM,
) -> float:
    """Return the near-current target used to stop a physical panel movement."""
    speed_value = speed or 0.0
    if speed_value > 0:
        target = current_height_cm + PHYSICAL_STOP_OFFSET_CM
    elif speed_value < 0:
        target = current_height_cm - PHYSICAL_STOP_OFFSET_CM
    else:
        target = current_height_cm
    return min(
        max(target, target_min_height_cm(base_height_cm)),
        target_max_height_cm(base_height_cm),
    )


def command_name_read() -> bytes:
    return bytes.fromhex("7f2600")


def command_name_write(name: str) -> bytes:
    return bytes((0x7F, 0x26, 0x80)) + name.encode("ascii")


def normalize_desk_name(name: str) -> str:
    """Validate and normalize a desk name accepted by the controller."""
    normalized = name.strip()
    if not normalized:
        raise ValueError("Desk name must not be empty")
    try:
        encoded = normalized.encode("ascii")
    except UnicodeEncodeError as err:
        raise ValueError("Desk name must contain only ASCII characters") from err
    if len(encoded) > MAX_DESK_NAME_LENGTH:
        raise ValueError(f"Desk name must be at most {MAX_DESK_NAME_LENGTH} characters")
    return normalized


def command_set_current_height(height_cm: float) -> bytes:
    if not CURRENT_HEIGHT_MIN_CM <= height_cm <= CURRENT_HEIGHT_MAX_CM:
        raise ValueError(
            f"Current-height calibration must be between {CURRENT_HEIGHT_MIN_CM:.1f} "
            f"and {CURRENT_HEIGHT_MAX_CM:.1f} cm"
        )
    return bytes((0x7F, 0x81, 0x80, 0x01)) + int(
        round(height_cm * HEIGHT_SCALE)
    ).to_bytes(2, "little")


def command_current_height_read() -> bytes:
    return bytes.fromhex("7f8100")


def command_preset_read(slot: int) -> bytes:
    """Return a preset read command for a zero-based slot."""
    _validate_slot(slot)
    return bytes((0x7F, 0x99, 0x00, slot))


def command_save_preset(
    slot: int, height_cm: float, base_height_cm: float = BASE_HEIGHT_CM
) -> bytes:
    """Return a preset save command for a zero-based slot."""
    _validate_slot(slot)
    return bytes((0x7F, 0x99, 0x80, slot, 0x01, 0x01)) + _raw_bytes(
        height_cm, base_height_cm
    )


def command_delete_preset(slot: int) -> bytes:
    """Return a preset delete command for a zero-based slot."""
    _validate_slot(slot)
    return bytes((0x7F, 0x99, 0x80, slot, 0x01, 0x00))


def command_keylock_read() -> bytes:
    return bytes.fromhex("7f3f00")


def command_set_keylock(mode: int, timeout: int) -> bytes:
    if mode not in KEYLOCK_MODES:
        raise ValueError(f"Unsupported keylock mode: {mode}")
    if mode == 0:
        timeout = 0
    elif timeout not in KEYLOCK_TIMEOUTS:
        raise ValueError(f"Unsupported keylock timeout: {timeout}")
    return bytes((0x7F, 0x3F, 0x80, 0x00, mode, timeout))


def command_one_touch_read() -> bytes:
    return bytes.fromhex("7f8800")


def command_set_one_touch(enabled: bool, settings: int = 0) -> bytes:
    """Return a command that changes one-touch drive and keeps the other settings."""
    value = settings & ~SETTINGS_ONE_TOUCH | (SETTINGS_ONE_TOUCH if enabled else 0)
    return bytes((0x7F, 0x88, 0x80, value, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06))


def decode_status_notification(
    payload: bytes | bytearray, base_height_cm: float = BASE_HEIGHT_CM
) -> DeskStatus:
    """Decode a 0021 notification into height and speed."""
    if len(payload) < 4:
        raise ValueError("Status notification must be at least 4 bytes")
    raw_height = _decode_raw_height(payload[0:2])
    speed = (
        int.from_bytes(payload[2:4], "little", signed=True) >> 4
    ) * SPEED_SCALE_MM_S
    if speed > 0:
        direction = "up"
    elif speed < 0:
        direction = "down"
    else:
        direction = "stopped"
    return DeskStatus(
        height_cm=raw_to_cm(raw_height, base_height_cm),
        raw_height=raw_height,
        speed=speed,
        moving=abs(speed) > 0,
        direction=direction,
    )


def decode_config_notification(payload: bytes | bytearray) -> ConfigNotification:
    """Decode a 0011 configuration notification."""
    data = bytes(payload)
    if len(data) < 2 or data[0] != 0x01:
        return ConfigNotification()

    msg_type = data[1]
    # A name can be as long as another reply. Only a name is all printable.
    is_name_length = len(data) > 2 and msg_type == len(data) - 2
    if (
        is_name_length
        and msg_type <= MAX_DESK_NAME_LENGTH
        and _is_printable_ascii(data[2:])
    ):
        return ConfigNotification(name=data[2:].decode("ascii"))

    if msg_type == 0x04 and len(data) == 6 and data[2] == 0x01 and data[5] == 0x8F:
        mode = data[3]
        timeout = data[4]
        if mode not in KEYLOCK_MODES and mode != KEYLOCK_MODE_UNIT_LOCKED:
            raise ValueError("Configuration notification has an invalid keylock mode")
        # With the lock off the desk still reports the timeout it remembers.
        if timeout not in KEYLOCK_TIMEOUTS and (
            mode not in (0, KEYLOCK_MODE_UNIT_LOCKED) or timeout != 0
        ):
            raise ValueError(
                "Configuration notification has an invalid keylock timeout"
            )
        return ConfigNotification(keylock_mode=mode, keylock_timeout=timeout)

    if msg_type == 0x05 and len(data) >= 7:
        preset_slot = data[2]
        _validate_slot(preset_slot)
        preset_raw = _decode_raw_height(data[5:7])
        return ConfigNotification(preset_slot=preset_slot, preset_raw=preset_raw)

    if msg_type == 0x03 and data[3:5] == b"\x01\x00":
        preset_slot = data[2]
        _validate_slot(preset_slot)
        return ConfigNotification(preset_slot=preset_slot, preset_raw=None)

    if msg_type == 0x03 and len(data) == 5 and data[2] == 0x01:
        current_height_cm = int.from_bytes(data[3:5], "little") / HEIGHT_SCALE
        if not CURRENT_HEIGHT_MIN_CM <= current_height_cm <= CURRENT_HEIGHT_MAX_CM:
            raise ValueError(
                "Configuration notification current height is outside valid range"
            )
        return ConfigNotification(current_height_cm=current_height_cm)

    if msg_type == 0x0B:
        if not is_name_length:
            raise ValueError("Configuration notification has invalid desk settings")
        return ConfigNotification(settings=data[2])

    if is_name_length:
        raise ValueError("Configuration notification has an invalid desk name")

    return ConfigNotification()


def _decode_raw_height(data: bytes | bytearray) -> int:
    raw_height = int.from_bytes(data, "little", signed=True)
    if not (
        MIN_HEIGHT_RAW - END_STOP_MARGIN_RAW
        <= raw_height
        <= MAX_HEIGHT_RAW + END_STOP_MARGIN_RAW
    ):
        raise ValueError("Reported height is outside desk travel")
    return raw_height


def _validate_slot(slot: int) -> None:
    if slot < 0 or slot > 3:
        raise ValueError("Preset slot must be between 0 and 3")


def _is_printable_ascii(data: bytes) -> bool:
    return all(0x20 <= byte <= 0x7E for byte in data)
