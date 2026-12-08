import unittest
from pathlib import Path

CLIENT_PATH = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "linak_dpi1c"
    / "client.py"
)
COORDINATOR_PATH = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "linak_dpi1c"
    / "coordinator.py"
)
CONFIG_FLOW_PATH = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "linak_dpi1c"
    / "config_flow.py"
)


class LinakDpi1cClientSourceTest(unittest.TestCase):
    def test_release_connection_disconnects_and_marks_client_released(self) -> None:
        source = CLIENT_PATH.read_text()

        self.assertIn("async_release_connection", source)
        self.assertIn("self._released = True", source)
        release_source = source.split("async def async_release_connection", 1)[1].split(
            "async def async_resume_connection",
            1,
        )[0]
        self.assertIn("await self._async_disconnect_client()", release_source)

    def test_refresh_marks_released_connection_unavailable(self) -> None:
        source = CLIENT_PATH.read_text()

        self.assertIn("if self._released:", source)
        self.assertIn(
            'raise LinakDpi1cError("Bluetooth connection is disabled")', source
        )

    def test_user_commands_clear_released_state_before_connecting(self) -> None:
        source = CLIENT_PATH.read_text()

        self.assertIn("self._released = False", source)
        self.assertIn("async def _async_client", source)

    def test_target_height_loop_has_stall_and_duration_watchdogs(self) -> None:
        source = CLIENT_PATH.read_text()

        self.assertIn("MOVE_STALL_TIMEOUT", source)
        self.assertIn("MOVE_START_TIMEOUT", source)
        self.assertIn("Desk did not start moving", source)
        self.assertIn("MOVE_MAX_DURATION", source)
        self.assertIn("Desk made no height progress", source)
        self.assertIn("Timed out while moving", source)

    def test_ble_operations_are_serialized(self) -> None:
        source = CLIENT_PATH.read_text()

        self.assertIn("self._operation_lock = asyncio.Lock()", source)
        self.assertIn("async with self._operation_lock:", source)
        self.assertIn("await self._async_cancel_move_task()", source)

    def test_calibrated_height_base_is_used_for_raw_height_commands(self) -> None:
        source = CLIENT_PATH.read_text()

        self.assertIn("self._height_base_cm", source)
        self.assertIn("raw_height", source)
        self.assertIn(
            "decode_status_notification(payload, self._height_base_cm)", source
        )
        self.assertIn("command_target_height(target_cm, self._height_base_cm)", source)
        self.assertIn("base_height_cm = self._height_base_cm", source)
        self.assertIn("preset_raw = cm_to_raw(height, base_height_cm)", source)
        self.assertIn("command_save_preset(slot, height, base_height_cm)", source)
        self.assertIn(
            "raw_to_cm(notification.preset_raw, self._height_base_cm)", source
        )
        self.assertIn("notification.current_height_cm", source)
        self.assertIn("self._set_height_base(notification.current_height_cm)", source)
        self.assertIn("raw_to_cm(raw_height, self._height_base_cm)", source)
        self.assertNotIn(
            "notification.current_height_cm - raw_height / HEIGHT_SCALE", source
        )
        self.assertIn("measured_height_cm - raw_height / HEIGHT_SCALE", source)

    def test_measured_height_number_is_not_status_height(self) -> None:
        source = CLIENT_PATH.read_text()

        self.assertIn("measured_height_cm: float | None = None", source)
        self.assertIn("async def async_set_measured_height", source)
        self.assertIn("self.data.measured_height_cm = round(height_cm, 1)", source)
        self.assertNotIn(
            "await self._write_config(command_set_current_height(height_cm))", source
        )
        status_source = source.split("def _handle_status", 1)[1]
        self.assertNotIn("measured_height_cm", status_source)

    def test_apply_measured_height_button_calculates_base_before_writing(self) -> None:
        source = CLIENT_PATH.read_text()

        self.assertIn("async def async_apply_measured_height", source)
        self.assertIn("measured_height_cm = self.data.measured_height_cm", source)
        self.assertIn(
            "base_height_cm = measured_height_cm - raw_height / HEIGHT_SCALE", source
        )
        self.assertIn(
            "await self._write_config(command_set_current_height(base_height_cm))",
            source,
        )
        self.assertIn("self._set_height_base(base_height_cm)", source)
        self.assertIn("Current raw height is unknown", source)
        self.assertIn("Measured height is not set", source)

    def test_coordinator_shutdown_uses_plain_disconnect_not_release(self) -> None:
        source = COORDINATOR_PATH.read_text()

        self.assertIn("await self.client.async_disconnect()", source)
        self.assertNotIn("async_release_connection", source)

    def test_active_advertisement_wait_does_not_start_a_duplicate_scan(self) -> None:
        client_source = CLIENT_PATH.read_text()
        config_flow_source = CONFIG_FLOW_PATH.read_text()

        self.assertNotIn("async_request_active_scan", client_source)
        self.assertNotIn("async_request_active_scan", config_flow_source)

    def test_connection_unavailable_error_does_not_include_device_identity(
        self,
    ) -> None:
        source = CLIENT_PATH.read_text()
        unavailable_error = source.split("if ble_device is None:", 1)[1].split(
            "try:", 1
        )[0]

        self.assertNotIn("self.device_name", unavailable_error)
        self.assertNotIn("self.address", unavailable_error)

    def test_ble_error_boundaries_use_generic_messages_and_hide_chaining(
        self,
    ) -> None:
        source = CLIENT_PATH.read_text()
        refresh_source = source.split("async def async_refresh", 1)[1].split(
            "async def async_move_to_height", 1
        )[0]
        client_source = source.split("async def _async_client", 1)[1].split(
            "async def _async_ble_device", 1
        )[0]
        write_source = source.split("async def _write_with_client", 1)[1].split(
            "async def _async_disconnect_client", 1
        )[0]
        disconnect_source = source.split("async def _async_disconnect_client", 1)[
            1
        ].split("async def _async_cancel_move_task", 1)[0]

        self.assertIn(
            '"Failed to read desk status over Bluetooth"',
            refresh_source,
        )
        self.assertIn(
            '"Desk returned an invalid status payload"',
            refresh_source,
        )
        self.assertNotIn("redact_bluetooth_diagnostics", refresh_source)
        self.assertIn(
            "raise LinakDpi1cError(\n"
            '                    "Failed to initialize authenticated LINAK DPI1C Bluetooth session"\n'
            "                )",
            client_source,
        )
        self.assertIn(
            'raise LinakDpi1cError("Failed to write BLE command")',
            write_source,
        )
        self.assertIn(
            '_LOGGER.debug("Error while disconnecting LINAK DPI1C")',
            disconnect_source,
        )
        self.assertNotIn('f"{err}"', source)
        self.assertEqual(refresh_source.count("from None"), 2)
        self.assertEqual(client_source.count("from None"), 1)
        self.assertEqual(write_source.count("from None"), 1)

    def test_config_flow_uses_generic_errors_and_omits_advertisement_identity(
        self,
    ) -> None:
        source = CONFIG_FLOW_PATH.read_text()
        validation_source = source.split("async def _async_validate_connection", 1)[
            1
        ].split("async def _async_address_available", 1)[0]
        advertisement_source = source.split("def _advertisement_diagnostics", 1)[1]

        self.assertNotIn("async_address_reachability_diagnostics", source)
        self.assertNotIn("redact_bluetooth_diagnostics", validation_source)
        self.assertNotIn('f"{err}"', validation_source)
        self.assertNotIn("service_info.name", advertisement_source)
        self.assertNotIn("service_info.source", advertisement_source)
        self.assertIn("service_info.rssi", advertisement_source)
        self.assertIn("service_info.service_uuids", advertisement_source)
        self.assertIn("service_info.manufacturer_data", advertisement_source)


if __name__ == "__main__":
    unittest.main()
