import json
import unittest
from pathlib import Path

COMPONENT_PATH = (
    Path(__file__).resolve().parents[1] / "custom_components" / "linak_dpi1c"
)
STRINGS_PATH = COMPONENT_PATH / "translations" / "en.json"


class LinakDpi1cEntitySourceTest(unittest.TestCase):
    def test_entity_names_match_english_translations(self) -> None:
        translations = json.loads(STRINGS_PATH.read_text())["entity"]
        cases = (
            ("button", "move_stop", "Move stop"),
            ("button", "disconnect", "Disconnect"),
            ("button", "apply_measured_height", "Apply measured height"),
            ("number", "measured_height", "Measured height"),
            ("text", "desk_name", "Name"),
        )
        for platform, key, name in cases:
            with self.subTest(platform=platform, key=key):
                source = (COMPONENT_PATH / f"{platform}.py").read_text()
                self.assertRegex(source, rf'\bkey="{key}"')
                self.assertIn(f'translation_key="{key}"', source)
                self.assertIn(f'name="{name}"', source)
                self.assertEqual(name, translations[platform][key]["name"])

        self.assertNotIn("self.entity_id", (COMPONENT_PATH / "entity.py").read_text())

        buttons = (COMPONENT_PATH / "button.py").read_text()
        for action in ("save", "delete"):
            key = f"{action}_preset_1"
            with self.subTest(platform="button", key=key):
                self.assertIn(f'name=f"Preset {action} {{human_slot}}"', buttons)
                self.assertEqual(
                    f"Preset {action} 1", translations["button"][key]["name"]
                )

    def test_connection_and_measured_height_wiring(self) -> None:
        buttons = (COMPONENT_PATH / "button.py").read_text()
        self.assertIn("coordinator.client.async_release_connection()", buttons)
        self.assertIn("coordinator.client.async_apply_measured_height()", buttons)

        numbers = (COMPONENT_PATH / "number.py").read_text()
        measured_height_source = numbers.split(
            "class LinakDpi1cMeasuredHeightNumber", 1
        )[1]
        self.assertIn("measured_height_cm", measured_height_source)
        self.assertIn("async_set_measured_height(value)", measured_height_source)
        self.assertNotIn("data.height_cm", measured_height_source)
        self.assertIn("native_min_value=CURRENT_HEIGHT_MIN_CM", numbers)
        self.assertIn("native_max_value=CURRENT_HEIGHT_MAX_CM", numbers)

    def test_connection_switch_can_resume_a_released_connection(self) -> None:
        source = (COMPONENT_PATH / "switch.py").read_text()
        strings = STRINGS_PATH.read_text()

        self.assertIn('key="bluetooth_connection"', source)
        self.assertIn("async_resume_connection()", source)
        self.assertIn("async_release_connection()", source)
        self.assertIn('"bluetooth_connection"', strings)
