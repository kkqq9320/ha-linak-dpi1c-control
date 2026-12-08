import hashlib
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPONENT_PATH = ROOT / "custom_components" / "linak_dpi1c"
REPOSITORY_URL = "https://github.com/kkqq9320/ha-linak-dpi1c-control"
BRAND_SHA256 = {
    "icon.png": "f8fbbda6fc50d326abeb6a52923cd79bfb20f087cd7f7f45090cb2bb342f5ce1",
    "icon@2x.png": "ad89791f9b481d8e39b162336a2fa7ae427469de0b3457c03e9dcb53b3c0fc48",
    "logo.png": "5fd6fb7f9fa034da7776b3337f440ddadad61f149dc5fc09fe5062c98d251ffa",
    "logo@2x.png": "b3569839f7aed0dfe8aabcca791e4f769903af117310fa8ed8a199e6abb06c95",
}


class LinakDpi1cMetadataTest(unittest.TestCase):
    def test_manifest_uses_core_bluetooth_dependency(self) -> None:
        manifest = json.loads(
            (COMPONENT_PATH / "manifest.json").read_text(encoding="utf-8")
        )

        self.assertEqual(manifest["domain"], "linak_dpi1c")
        self.assertEqual(manifest["integration_type"], "device")
        self.assertEqual(manifest["version"], "0.0.2")
        self.assertEqual(manifest["requirements"], [])
        self.assertEqual(manifest["documentation"], REPOSITORY_URL)
        self.assertEqual(manifest["issue_tracker"], f"{REPOSITORY_URL}/issues")
        self.assertIn("bluetooth_adapters", manifest["dependencies"])
        self.assertNotIn(
            {"manufacturer_id": 164, "connectable": True},
            manifest["bluetooth"],
        )

    def test_english_and_korean_readmes_exist(self) -> None:
        for filename in ("README.md", "README.ko.md"):
            with self.subTest(filename=filename):
                self.assertTrue((ROOT / filename).is_file())

    def test_manifest_keys_follow_home_assistant_order(self) -> None:
        manifest = json.loads(
            (COMPONENT_PATH / "manifest.json").read_text(encoding="utf-8")
        )

        self.assertEqual(
            list(manifest),
            [
                "domain",
                "name",
                "bluetooth",
                "codeowners",
                "config_flow",
                "dependencies",
                "documentation",
                "integration_type",
                "iot_class",
                "issue_tracker",
                "requirements",
                "version",
            ],
        )

    def test_custom_integration_uses_translation_files(self) -> None:
        self.assertFalse((COMPONENT_PATH / "strings.json").exists())
        english = json.loads(
            (COMPONENT_PATH / "translations" / "en.json").read_text(encoding="utf-8")
        )
        korean = json.loads(
            (COMPONENT_PATH / "translations" / "ko.json").read_text(encoding="utf-8")
        )

        self.assertEqual(_key_tree(english), _key_tree(korean))
        self.assertEqual(
            english["entity"]["switch"]["bluetooth_connection"]["name"],
            "Bluetooth connection",
        )

    def test_official_linak_brand_images_are_bundled(self) -> None:
        brand_path = COMPONENT_PATH / "brand"

        self.assertTrue(brand_path.is_dir())
        self.assertEqual(
            {path.name for path in brand_path.iterdir() if path.is_file()},
            set(BRAND_SHA256),
        )
        for filename, expected_hash in BRAND_SHA256.items():
            image = brand_path / filename
            self.assertEqual(
                hashlib.sha256(image.read_bytes()).hexdigest(),
                expected_hash,
            )


def _key_tree(value):
    if isinstance(value, dict):
        return {key: _key_tree(item) for key, item in value.items()}
    return None


if __name__ == "__main__":
    unittest.main()
