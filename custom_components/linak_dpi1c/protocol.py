"""LINAK DPI1C BLE protocol helpers.

The command bytes in this module are based on the verified ESPHome YAML and
the captured Desk Connect Bluetooth traffic.
"""

from __future__ import annotations

from dataclasses import dataclass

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
ARRIVAL_TOLERANCE_CM = 0.5
PHYSICAL_STOP_OFFSET_CM = 0.5
STOPPED_SPEED_THRESHOLD = 0.1

LINAK_DPI1C_SERVICE_UUID = "99fa0001-338a-1024-8a49-009c0215f78a"
LINAK_MANUFACTURER_ID = 0x00A4
LINAK_LOCAL_NAMES = ("DESKER",)
CTRL_CHAR_UUID = "99fa0002-338a-1024-8a49-009c0215f78a"
CONFIG_CHAR_UUID = "99fa0011-338a-1024-8a49-009c0215f78a"
STATUS_CHAR_UUID = "99fa0021-338a-1024-8a49-009c0215f78a"
MOVE_CHAR_UUID = "99fa0031-338a-1024-8a49-009c0215f78a"

KEYLOCK_MODE_DOUBLE_TAP_SECOND_PRESS = 0x01
KEYLOCK_MODE_DOUBLE_TAP = 0x02
KEYLOCK_MODE_CONNECT_DOUBLE_TAP_TILT = 0x04
KEYLOCK_TIMEOUTS = (3, 6, 10)
KEYLOCK_MODES = (
    0,
    KEYLOCK_MODE_DOUBLE_TAP_SECOND_PRESS,
    KEYLOCK_MODE_DOUBLE_TAP,
    KEYLOCK_MODE_CONNECT_DOUBLE_TAP_TILT,
)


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
    one_touch_enabled: bool | None = None

    @property
    def preset_height_cm(self) -> float | None:
        """Return preset height in centimeters if the notification has one."""
        if self.preset_raw is None:
            return None
        return raw_to_cm(self.preset_raw)

    @property
    def keylock_enabled(self) -> bool | None:
        """Return keylock state if present."""
        if self.keylock_mode is None:
            return None
        return self.keylock_mode != 0


def target_min_height_cm(base_height_cm: float = BASE_HEIGHT_CM) -> float:
    """Return the displayed minimum target height for the calibrated base."""
    return base_height_cm


def target_max_height_cm(base_height_cm: float = BASE_HEIGHT_CM) -> float:
    """Return the displayed maximum target height for the calibrated base."""
    return base_height_cm + HEIGHT_TRAVEL_CM


def cm_to_raw(height_cm: float, base_height_cm: float = BASE_HEIGHT_CM) -> int:
    """Convert a centimeter height to the DPI1C raw height value."""
    raw_height = int(round((height_cm - base_height_cm) * HEIGHT_SCALE))
    return min(max(raw_height, MIN_HEIGHT_RAW), MAX_HEIGHT_RAW)


def raw_to_cm(raw_height: int, base_height_cm: float = BASE_HEIGHT_CM) -> float:
    """Convert a DPI1C raw height value to centimeters."""
    return base_height_cm + raw_height / HEIGHT_SCALE


def current_height_cm_to_raw(height_cm: float) -> int:
    """Convert a display height calibration value to the DPI1C raw value."""
    bounded = min(max(height_cm, CURRENT_HEIGHT_MIN_CM), CURRENT_HEIGHT_MAX_CM)
    return int(round(bounded * HEIGHT_SCALE))


def _raw_bytes(height_cm: float, base_height_cm: float = BASE_HEIGHT_CM) -> bytes:
    return cm_to_raw(height_cm, base_height_cm).to_bytes(2, "little")


def command_manual_up() -> bytes:
    """Return the app-style manual up command."""
    return bytes((0x47, 0x00))


def command_manual_down() -> bytes:
    """Return the app-style manual down command."""
    return bytes((0x46, 0x00))


def command_stop() -> bytes:
    """Return the stop command."""
    return bytes((0xFF, 0x00))


def command_heartbeat() -> bytes:
    """Return the move characteristic heartbeat command."""
    return bytes((0x01, 0x80))


def command_target_height(
    height_cm: float, base_height_cm: float = BASE_HEIGHT_CM
) -> bytes:
    """Return the target height command payload."""
    return _raw_bytes(height_cm, base_height_cm)


def has_arrived_at_target(
    current_height_cm: float, target_height_cm: float, speed: float | None
) -> bool:
    """Return true when the desk has stopped close enough to the target."""
    return (
        abs((speed or 0.0)) < STOPPED_SPEED_THRESHOLD
        and abs(target_height_cm - current_height_cm) < ARRIVAL_TOLERANCE_CM
    )


def is_opposing_physical_motion(
    current_height_cm: float, target_height_cm: float, speed: float | None
) -> bool:
    """Return true if physical motion is opposite to the active HA target."""
    speed_value = speed or 0.0
    if abs(speed_value) < STOPPED_SPEED_THRESHOLD:
        return False
    remaining = target_height_cm - current_height_cm
    if abs(remaining) < ARRIVAL_TOLERANCE_CM:
        return False
    return (remaining > 0 and speed_value < 0) or (remaining < 0 and speed_value > 0)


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
    """Return the desk name read command."""
    return bytes.fromhex("7f2600")


def command_name_write(name: str) -> bytes:
    """Return the desk name write command."""
    encoded = normalize_desk_name(name).encode("ascii")
    return bytes((0x7F, 0x26, 0x80)) + encoded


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
    """Return the set-current-height command."""
    if not CURRENT_HEIGHT_MIN_CM <= height_cm <= CURRENT_HEIGHT_MAX_CM:
        raise ValueError(
            f"Current-height calibration must be between {CURRENT_HEIGHT_MIN_CM:.1f} "
            f"and {CURRENT_HEIGHT_MAX_CM:.1f} cm"
        )
    return bytes((0x7F, 0x81, 0x80, 0x01)) + current_height_cm_to_raw(
        height_cm
    ).to_bytes(2, "little")


def command_current_height_read() -> bytes:
    """Return the current height read command."""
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
    """Return the keylock settings read command."""
    return bytes.fromhex("7f3f00")


def command_set_keylock(mode: int, timeout: int) -> bytes:
    """Return the keylock settings write command."""
    if mode not in {
        0,
        KEYLOCK_MODE_DOUBLE_TAP_SECOND_PRESS,
        KEYLOCK_MODE_DOUBLE_TAP,
        KEYLOCK_MODE_CONNECT_DOUBLE_TAP_TILT,
    }:
        raise ValueError(f"Unsupported keylock mode: {mode}")
    if mode == 0:
        timeout = 0
    elif timeout not in KEYLOCK_TIMEOUTS:
        raise ValueError(f"Unsupported keylock timeout: {timeout}")
    return bytes((0x7F, 0x3F, 0x80, 0x00, mode, timeout))


def command_one_touch_read() -> bytes:
    """Return the one-touch drive settings read command."""
    return bytes.fromhex("7f8800")


def command_set_one_touch(enabled: bool) -> bytes:
    """Return the one-touch drive write command."""
    value = 0x18 if enabled else 0x00
    return bytes((0x7F, 0x88, 0x80, value, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06))


def decode_status_notification(
    payload: bytes | bytearray, base_height_cm: float = BASE_HEIGHT_CM
) -> DeskStatus:
    """Decode a 0021 notification into height and speed."""
    if len(payload) < 4:
        raise ValueError("Status notification must be at least 4 bytes")
    raw_height = int.from_bytes(payload[0:2], "little")
    if raw_height > MAX_HEIGHT_RAW:
        raise ValueError("Status notification height is outside desk travel")
    raw_speed = int.from_bytes(payload[2:4], "little", signed=True)
    speed = raw_speed / 100.0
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
    if msg_type == 0x04 and len(data) == 6 and data[2] == 0x01 and data[5] == 0x8F:
        mode = data[3]
        timeout = data[4]
        if mode not in KEYLOCK_MODES:
            raise ValueError("Configuration notification has an invalid keylock mode")
        if (mode == 0 and timeout != 0) or (
            mode != 0 and timeout not in KEYLOCK_TIMEOUTS
        ):
            raise ValueError(
                "Configuration notification has an invalid keylock timeout"
            )
        return ConfigNotification(keylock_mode=mode, keylock_timeout=timeout)

    if msg_type == 0x05 and len(data) >= 7:
        preset_slot = data[2]
        preset_raw = int.from_bytes(data[5:7], "little")
        _validate_slot(preset_slot)
        if preset_raw > MAX_HEIGHT_RAW:
            raise ValueError("Configuration notification preset is outside desk travel")
        return ConfigNotification(preset_slot=preset_slot, preset_raw=preset_raw)

    if msg_type == 0x03 and len(data) >= 5 and data[4] == 0x00:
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

    if msg_type == 0x0B and len(data) >= 4:
        if data[2] not in (0x00, 0x18):
            raise ValueError(
                "Configuration notification has an invalid one-touch value"
            )
        return ConfigNotification(one_touch_enabled=data[2] == 0x18)

    if len(data) > 2 and msg_type == len(data) - 2:
        encoded_name = data[2:]
        if len(encoded_name) > MAX_DESK_NAME_LENGTH or not _is_printable_ascii(
            encoded_name
        ):
            raise ValueError("Configuration notification has an invalid desk name")
        return ConfigNotification(name=encoded_name.decode("ascii"))

    return ConfigNotification()


def _validate_slot(slot: int) -> None:
    if slot < 0 or slot > 3:
        raise ValueError("Preset slot must be between 0 and 3")


def _is_printable_ascii(data: bytes) -> bool:
    return all(0x20 <= byte <= 0x7E for byte in data)
