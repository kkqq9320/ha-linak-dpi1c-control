import unittest
from pathlib import Path

ENTITY_PATH = (
    Path(__file__).resolve().parents[1]
    / "custom_components"
    / "linak_dpi1c"
    / "entity.py"
)
COMPONENT_PATH = ENTITY_PATH.parent
STRINGS_PATH = COMPONENT_PATH / "translations" / "en.json"


class LinakDpi1cEntitySourceTest(unittest.TestCase):
    def test_base_entity_sets_translation_key(self) -> None:
        source = ENTITY_PATH.read_text()

        self.assertIn(
            "self._attr_translation_key = description.translation_key", source
        )

    def test_base_entity_does_not_build_entity_ids_manually(self) -> None:
        source = ENTITY_PATH.read_text()

        self.assertNotIn("self.entity_id", source)
        self.assertNotIn("_linak_entity_domain", source)
        self.assertNotIn("slugify(coordinator.device_name)", source)

    def test_preset_button_object_id_suffixes_are_user_facing(self) -> None:
        source = (COMPONENT_PATH / "button.py").read_text()
        strings = STRINGS_PATH.read_text()

        self.assertIn('name=f"Preset save {human_slot}"', source)
        self.assertIn('name=f"Preset delete {human_slot}"', source)
        self.assertIn('"name": "Preset save 1"', strings)
        self.assertIn('"name": "Preset delete 1"', strings)

    def test_stop_button_entity_id_suffix_is_move_stop(self) -> None:
        source = (COMPONENT_PATH / "button.py").read_text()
        strings = STRINGS_PATH.read_text()

        self.assertIn('key="move_stop"', source)
        self.assertIn('translation_key="move_stop"', source)
        self.assertIn('name="Move stop"', source)
        self.assertIn('"move_stop"', strings)
        self.assertIn('"name": "Move stop"', strings)

    def test_disconnect_button_releases_bluetooth_connection(self) -> None:
        source = (COMPONENT_PATH / "button.py").read_text()
        strings = STRINGS_PATH.read_text()

        self.assertIn('key="disconnect"', source)
        self.assertIn('name="Disconnect"', source)
        self.assertIn("coordinator.client.async_release_connection()", source)
        self.assertIn('"disconnect"', strings)
        self.assertIn('"name": "Disconnect"', strings)

    def test_connection_switch_can_resume_a_released_connection(self) -> None:
        source = (COMPONENT_PATH / "switch.py").read_text()
        strings = STRINGS_PATH.read_text()

        self.assertIn('key="bluetooth_connection"', source)
        self.assertIn("async_resume_connection()", source)
        self.assertIn("async_release_connection()", source)
        self.assertIn('"bluetooth_connection"', strings)

    def test_measured_height_number_only_stores_pending_value(self) -> None:
        source = (COMPONENT_PATH / "number.py").read_text()
        strings = STRINGS_PATH.read_text()

        self.assertIn('key="measured_height"', source)
        self.assertIn('name="Measured height"', source)
        self.assertIn("LinakDpi1cMeasuredHeightNumber", source)
        self.assertIn("CURRENT_HEIGHT_MIN_CM", source)
        self.assertIn("CURRENT_HEIGHT_MAX_CM", source)
        self.assertIn("native_min_value=CURRENT_HEIGHT_MIN_CM", source)
        self.assertIn("native_max_value=CURRENT_HEIGHT_MAX_CM", source)
        measured_height_source = source.split(
            "class LinakDpi1cMeasuredHeightNumber", 1
        )[1]
        self.assertIn("measured_height_cm", measured_height_source)
        self.assertNotIn("data.height_cm", measured_height_source)
        self.assertIn("async_set_measured_height(value)", source)
        self.assertNotIn("async_set_current_height(value)", source)
        self.assertIn('"measured_height"', strings)
        self.assertIn('"name": "Measured height"', strings)

    def test_apply_measured_height_button_sends_pending_value(self) -> None:
        source = (COMPONENT_PATH / "button.py").read_text()
        strings = STRINGS_PATH.read_text()

        self.assertIn('key="apply_measured_height"', source)
        self.assertIn('translation_key="apply_measured_height"', source)
        self.assertIn('name="Apply measured height"', source)
        self.assertIn("coordinator.client.async_apply_measured_height()", source)
        self.assertIn('"apply_measured_height"', strings)
        self.assertIn('"name": "Apply measured height"', strings)

    def test_desk_name_object_id_suffix_avoids_duplicate_desk(self) -> None:
        source = (COMPONENT_PATH / "text.py").read_text()
        strings = STRINGS_PATH.read_text()

        self.assertIn('name="Name"', source)
        self.assertIn('"name": "Name"', strings)

    def test_platform_entities_do_not_define_entity_domains(self) -> None:
        filenames = (
            "binary_sensor.py",
            "button.py",
            "number.py",
            "select.py",
            "sensor.py",
            "switch.py",
            "text.py",
        )

        for filename in filenames:
            with self.subTest(filename=filename):
                source = (COMPONENT_PATH / filename).read_text()
                self.assertNotIn("_linak_entity_domain", source)


if __name__ == "__main__":
    unittest.main()
