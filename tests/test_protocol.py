import unittest

from custom_components.linak_dpi1c.protocol import (
    END_STOP_MARGIN_RAW,
    KEYLOCK_MODE_CONNECT_DOUBLE_TAP_TILT,
    KEYLOCK_MODE_DOUBLE_TAP,
    KEYLOCK_MODE_DOUBLE_TAP_SECOND_PRESS,
    MAX_DESK_NAME_LENGTH,
    MAX_HEIGHT_RAW,
    ConfigNotification,
    cm_to_raw,
    command_delete_preset,
    command_heartbeat,
    command_name_read,
    command_name_write,
    command_preset_read,
    command_save_preset,
    command_set_current_height,
    command_set_keylock,
    command_set_one_touch,
    command_stop,
    command_target_height,
    decode_config_notification,
    decode_status_notification,
    has_arrived_at_target,
    is_opposing_physical_motion,
    normalize_desk_name,
    physical_stop_target_height,
    raw_to_cm,
)


class LinakDpi1cProtocolTest(unittest.TestCase):
    def test_stop_and_heartbeat_commands_match_app_capture(self) -> None:
        self.assertEqual(command_stop(), bytes.fromhex("ff00"))
        self.assertEqual(command_heartbeat(), bytes.fromhex("0180"))

    def test_height_conversion_keeps_protocol_precision(self) -> None:
        self.assertEqual(cm_to_raw(83.0), 2300)
        self.assertAlmostEqual(raw_to_cm(2300), 83.0)
        self.assertEqual(command_target_height(83.0), bytes.fromhex("fc08"))
        self.assertEqual(cm_to_raw(80.0, base_height_cm=80.0), 0)
        self.assertAlmostEqual(raw_to_cm(0, base_height_cm=80.0), 80.0)
        self.assertEqual(
            command_target_height(100.0, base_height_cm=80.0), bytes.fromhex("d007")
        )

    def test_status_notification_decodes_height_and_signed_speed(self) -> None:
        status = decode_status_notification(bytes.fromhex("d104d0ff"))

        self.assertAlmostEqual(status.height_cm, 72.33)
        self.assertEqual(status.raw_height, 1233)
        self.assertEqual(status.speed, -0.29296875)
        self.assertTrue(status.moving)
        self.assertEqual(status.direction, "down")
        # Captured mid-move while the height changed by about 60 mm per second.
        full_speed = decode_status_notification(bytes.fromhex("51026026"))
        self.assertEqual(full_speed.speed, 59.9609375)

        calibrated_status = decode_status_notification(
            bytes.fromhex("00000000"), base_height_cm=80.0
        )
        self.assertAlmostEqual(calibrated_status.height_cm, 80.0)
        self.assertEqual(calibrated_status.raw_height, 0)

    def test_status_flags_are_not_read_as_speed(self) -> None:
        for flags in range(1, 16):
            with self.subTest(flags=flags):
                status = decode_status_notification(bytes((0xD1, 0x04, flags, 0x00)))
                self.assertEqual(
                    (status.speed, status.moving, status.direction),
                    (0.0, False, "stopped"),
                )

    def test_status_notification_accepts_a_rest_just_past_the_end_stops(self) -> None:
        # The desk reports -2 when it rests on the lower end stop.
        lower = decode_status_notification(bytes.fromhex("feff0000"))
        self.assertEqual(lower.raw_height, -2)
        self.assertAlmostEqual(lower.height_cm, 59.98)

        for raw_height in (
            -END_STOP_MARGIN_RAW,
            MAX_HEIGHT_RAW + END_STOP_MARGIN_RAW,
        ):
            payload = raw_height.to_bytes(2, "little", signed=True) + bytes(2)
            self.assertEqual(decode_status_notification(payload).raw_height, raw_height)

    def test_status_notification_rejects_height_outside_desk_travel(self) -> None:
        for raw_height in (
            -END_STOP_MARGIN_RAW - 1,
            MAX_HEIGHT_RAW + END_STOP_MARGIN_RAW + 1,
        ):
            payload = raw_height.to_bytes(2, "little", signed=True) + bytes(2)
            with self.subTest(raw_height=raw_height), self.assertRaises(ValueError):
                decode_status_notification(payload)

    def test_preset_commands_are_slot_zero_based(self) -> None:
        self.assertEqual(command_preset_read(2), bytes.fromhex("7f990002"))
        self.assertEqual(
            command_save_preset(2, 83.0), bytes.fromhex("7f9980020101fc08")
        )
        self.assertEqual(command_delete_preset(2), bytes.fromhex("7f9980020100"))

    def test_name_commands_use_ascii_payload(self) -> None:
        self.assertEqual(command_name_read(), bytes.fromhex("7f2600"))
        self.assertEqual(command_name_write("DESK"), bytes.fromhex("7f26804445534b"))
        self.assertEqual(normalize_desk_name(" DESK "), "DESK")
        with self.assertRaises(ValueError):
            normalize_desk_name("책상")
        with self.assertRaises(ValueError):
            normalize_desk_name("1234567890123")

    def test_current_height_and_keylock_commands(self) -> None:
        self.assertEqual(
            command_set_current_height(80.0), bytes.fromhex("7f818001401f")
        )
        self.assertEqual(
            command_set_current_height(83.0), bytes.fromhex("7f8180016c20")
        )
        self.assertEqual(
            command_set_keylock(KEYLOCK_MODE_DOUBLE_TAP_SECOND_PRESS, 6),
            bytes.fromhex("7f3f80000106"),
        )
        self.assertEqual(
            command_set_keylock(KEYLOCK_MODE_DOUBLE_TAP, 10),
            bytes.fromhex("7f3f8000020a"),
        )
        self.assertEqual(
            command_set_keylock(KEYLOCK_MODE_CONNECT_DOUBLE_TAP_TILT, 3),
            bytes.fromhex("7f3f80000403"),
        )
        with self.assertRaises(ValueError):
            command_set_current_height(-0.1)
        with self.assertRaises(ValueError):
            command_set_current_height(250.1)

    def test_one_touch_commands(self) -> None:
        self.assertEqual(
            command_set_one_touch(True), bytes.fromhex("7f888018010203040506")
        )
        self.assertEqual(
            command_set_one_touch(False), bytes.fromhex("7f888000010203040506")
        )

    def test_config_notification_decodes_known_values(self) -> None:
        self.assertEqual(
            decode_config_notification(bytes.fromhex("01064445534b4552")).name, "DESKER"
        )
        self.assertEqual(
            decode_config_notification(bytes.fromhex("0103020100")).preset_slot, 2
        )
        self.assertIsNone(
            decode_config_notification(bytes.fromhex("0103020100")).preset_raw
        )
        self.assertAlmostEqual(
            decode_config_notification(bytes.fromhex("0103017017")).current_height_cm,
            60.0,
        )
        self.assertAlmostEqual(
            decode_config_notification(bytes.fromhex("010301401f")).current_height_cm,
            80.0,
        )
        for payload, height_cm in (("0103010000", 0.0), ("0103016400", 1.0)):
            with self.subTest(payload=payload):
                notification = decode_config_notification(bytes.fromhex(payload))
                self.assertEqual(notification.current_height_cm, height_cm)
                self.assertIsNone(notification.preset_slot)
        self.assertEqual(
            decode_config_notification(bytes.fromhex("01040101068f")).keylock_mode, 1
        )
        self.assertEqual(
            decode_config_notification(bytes.fromhex("01040101068f")).keylock_timeout, 6
        )

    def test_config_notification_rejects_out_of_range_known_values(self) -> None:
        maximum_base = bytes((0x01, 0x03, 0x01)) + (25000).to_bytes(2, "little")
        self.assertAlmostEqual(
            decode_config_notification(maximum_base).current_height_cm,
            250.0,
        )

        invalid_payloads = (
            bytes((0x01, 0x03, 0x01)) + (25001).to_bytes(2, "little"),
            bytes((0x01, 0x05, 0x00, 0x00, 0x00))
            + (MAX_HEIGHT_RAW + END_STOP_MARGIN_RAW + 1).to_bytes(2, "little"),
            bytes((0x01, 0x05, 0x04, 0x00, 0x00))
            + MAX_HEIGHT_RAW.to_bytes(2, "little"),
            bytes((0x01, 0x04, 0x01, 0x05, 0x06, 0x8F)),
            bytes((0x01, 0x04, 0x01, 0x01, 0x04, 0x8F)),
            bytes((0x01, 0x0B, 0x01, 0x00)),
            bytes((0x01, 0x0D)) + b"A" * 13,
        )

        for payload in invalid_payloads:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                decode_config_notification(payload)

    def test_name_reply_of_any_length_is_a_name(self) -> None:
        for length in range(1, MAX_DESK_NAME_LENGTH + 1):
            name = "Standing Desk"[:length]
            with self.subTest(name=name):
                notification = decode_config_notification(
                    bytes((0x01, length)) + name.encode("ascii")
                )
                self.assertEqual(notification, ConfigNotification(name=name))

    def test_motion_guard_detects_physical_override_direction(self) -> None:
        self.assertTrue(
            is_opposing_physical_motion(
                current_height_cm=83.0, target_height_cm=100.0, speed=-1.2
            )
        )
        self.assertTrue(
            is_opposing_physical_motion(
                current_height_cm=83.0, target_height_cm=70.0, speed=1.2
            )
        )
        self.assertFalse(
            is_opposing_physical_motion(
                current_height_cm=83.0, target_height_cm=100.0, speed=1.2
            )
        )
        self.assertFalse(
            is_opposing_physical_motion(
                current_height_cm=83.0, target_height_cm=83.2, speed=-1.2
            )
        )

    def test_motion_guard_recognizes_arrival(self) -> None:
        self.assertTrue(
            has_arrived_at_target(
                current_height_cm=99.7, target_height_cm=100.0, speed=0.0
            )
        )
        self.assertFalse(
            has_arrived_at_target(
                current_height_cm=99.7, target_height_cm=100.0, speed=0.2
            )
        )
        self.assertFalse(
            has_arrived_at_target(
                current_height_cm=98.0, target_height_cm=100.0, speed=0.0
            )
        )

    def test_physical_stop_target_follows_current_motion_direction(self) -> None:
        self.assertAlmostEqual(physical_stop_target_height(83.0, 1.2), 83.5)
        self.assertAlmostEqual(physical_stop_target_height(83.0, -1.2), 82.5)
        self.assertAlmostEqual(physical_stop_target_height(83.0, 0.0), 83.0)
        self.assertAlmostEqual(physical_stop_target_height(124.8, 1.2), 125.0)
        self.assertAlmostEqual(physical_stop_target_height(60.2, -1.2), 60.0)
