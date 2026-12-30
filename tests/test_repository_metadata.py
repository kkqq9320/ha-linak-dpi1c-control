"""Release-boundary metadata tests."""

from pathlib import Path
import re
import shutil
import subprocess
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
GIT_EXECUTABLE = shutil.which("git")
README_PATHS = (ROOT / "README.md", ROOT / "README.ko.md")
HACS_REPOSITORY_URL = "https://github.com/kkqq9320/ha-linak-dpi1c-control"
MARKETPLACE_MY_URL = (
    "https://my.home-assistant.io/redirect/marketplace_repository/"
    "?owner=kkqq9320&repository=ha-linak-dpi1c-control&category=integration"
)
EXPECTED_KOREAN_ENTITY_TYPES = (
    "Binary sensor",
    "Number",
    "Button (Movement)",
    "Button (Preset)",
    "Button (Configuration)",
    "Sensor",
    "Event",
    "Switch",
    "Select",
    "Text",
)

EXPECTED_REMINDER_TRIGGER = {
    "trigger": "state",
    "entity_id": "binary_sensor.desk_pressure_sensor",
    "to": "on",
    "for": {"minutes": 30},
}

EXPECTED_REMINDER_AUTOMATIONS = {
    "desk_reminder_target_height.yaml": {
        "alias": "Desk - raise after 30 minutes seated",
        "description": (
            "Raise the desk after the pressure sensor remains on for 30 minutes."
        ),
        "triggers": [EXPECTED_REMINDER_TRIGGER],
        "actions": [
            {
                "action": "number.set_value",
                "target": {"entity_id": "number.desk_target_height"},
                "data": {"value": 110.0},
            }
        ],
        "mode": "single",
    },
    "desk_reminder_preset.yaml": {
        "alias": "Desk - move to preset 2 after 30 minutes seated",
        "description": (
            "Move the desk to preset 2 after the pressure sensor remains on "
            "for 30 minutes."
        ),
        "triggers": [EXPECTED_REMINDER_TRIGGER],
        "actions": [
            {
                "action": "button.press",
                "target": {"entity_id": "button.desk_preset_2"},
            }
        ],
        "mode": "single",
    },
}


def _extract_inline_example(readme: str, filename: str) -> str:
    pattern = (
        rf"\]\(examples/{re.escape(filename)}\)\n\n"
        rf"```yaml\n(?P<yaml>.*?)\n```"
    )
    match = re.search(pattern, readme, flags=re.DOTALL)
    if match is None:
        raise AssertionError(f"Missing inline YAML immediately after {filename}")
    return f"{match.group('yaml')}\n"


class RepositoryMetadataTests(unittest.TestCase):
    def test_required_release_documents_exist(self) -> None:
        for filename in ("LICENSE", "NOTICE.md", "SECURITY.md", ".gitignore"):
            with self.subTest(filename=filename):
                self.assertTrue((ROOT / filename).is_file())

    def test_gitignore_allows_only_the_planned_public_roots(self) -> None:
        lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        expected_allow_rules = {
            "!/.gitignore",
            "!/README.md",
            "!/README.ko.md",
            "!/LICENSE",
            "!/NOTICE.md",
            "!/SECURITY.md",
            "!/.github/",
            "!/.github/workflows/",
            "!/.github/workflows/validate.yml",
            "!/hacs.json",
            "!/custom_components/",
            "!/custom_components/linak_dpi1c/",
            "!/custom_components/linak_dpi1c/**",
            "!/examples/",
            "!/examples/**",
            "!/tests/",
            "!/tests/**",
        }
        actual_allow_rules = {line for line in lines if line.startswith("!")}
        self.assertEqual(expected_allow_rules, actual_allow_rules)

    def test_gitignore_behavior_rejects_unplanned_public_paths(self) -> None:
        if GIT_EXECUTABLE is None:
            self.skipTest("Git is required to verify ignore behavior")

        cases = {
            "custom_components/linak_dpi1c/client.py": False,
            "custom_components/other_integration/secret.txt": True,
            "unplanned_root_canary/secret.txt": True,
            "another_unplanned_root/nested.txt": True,
            "hacs.json": False,
            ".github/workflows/validate.yml": False,
            ".github/workflows/unplanned.yml": True,
            ".github/unplanned.txt": True,
            "README.md": False,
            "custom_components/linak_dpi1c/__pycache__/entry": True,
            "tests/example.pyc": True,
            "tests/.ruff_cache/entry": True,
            "tests/.pytest_cache/entry": True,
        }
        for path, expected_ignored in cases.items():
            with self.subTest(path=path):
                result = subprocess.run(
                    [
                        GIT_EXECUTABLE,
                        "check-ignore",
                        "--quiet",
                        "--no-index",
                        path,
                    ],
                    cwd=ROOT,
                    check=False,
                )
                self.assertIn(result.returncode, (0, 1))
                self.assertEqual(expected_ignored, result.returncode == 0)

    def test_validation_workflow_uses_pinned_official_actions(self) -> None:
        path = ROOT / ".github" / "workflows" / "validate.yml"
        self.assertTrue(path.is_file())
        workflow = path.read_text(encoding="utf-8")
        self.assertIn("permissions: {}", workflow)
        references = [
            reference.strip("\"'")
            for reference in re.findall(r"\buses:\s*(\S+)", workflow)
        ]
        for reference in references:
            with self.subTest(uses=reference):
                self.assertRegex(reference, r"^[^@]+@[0-9a-f]{40}$")
        used_actions = {reference.split("@")[0] for reference in references}
        for action in (
            "hacs/action",
            "actions/checkout",
            "home-assistant/actions/hassfest",
        ):
            with self.subTest(action=action):
                self.assertIn(action, used_actions)
        self.assertIn('category: "integration"', workflow)
        for event in ("push:", "pull_request:", "schedule:", "workflow_dispatch:"):
            with self.subTest(event=event):
                self.assertIn(event, workflow)

    def test_native_reminder_examples_have_expected_yaml_shape(self) -> None:
        for filename, expected_automation in EXPECTED_REMINDER_AUTOMATIONS.items():
            with self.subTest(filename=filename):
                path = ROOT / "examples" / filename
                self.assertTrue(path.is_file(), f"Missing {path}")
                source = path.read_text(encoding="utf-8")
                document = yaml.safe_load(source)
                self.assertIsInstance(document, list)
                self.assertEqual(1, len(document))
                self.assertEqual(expected_automation, document[0])
                self.assertNotIn("device_id:", source)
                self.assertNotIn("{{", source)

    def test_native_reminder_examples_include_safety_guidance(self) -> None:
        variant_guidance = {
            "desk_reminder_target_height.yaml": "safe height",
            "desk_reminder_preset.yaml": ("preset 2 already exists and is safe"),
        }
        common_guidance = (
            "replace both example entity ids",
            "desk motion can start right away or several seconds after this action runs",
            "stay with the desk",
            "keep the movement path clear",
            "pressure sensor does not prove the movement path is clear",
        )
        for filename, variant_phrase in variant_guidance.items():
            with self.subTest(filename=filename):
                path = ROOT / "examples" / filename
                self.assertTrue(path.is_file(), f"Missing {path}")
                source = path.read_text(encoding="utf-8")
                comments = " ".join(
                    line.lstrip()[1:].strip().casefold()
                    for line in source.splitlines()
                    if line.lstrip().startswith("#")
                )
                for phrase in (*common_guidance, variant_phrase):
                    self.assertIn(phrase, comments)

    def test_readmes_publish_native_reminder_examples(self) -> None:
        english = (ROOT / "README.md").read_text(encoding="utf-8")
        korean = (ROOT / "README.ko.md").read_text(encoding="utf-8")

        english_words = " ".join(english.split())
        korean_words = " ".join(korean.split())
        english_warnings = (
            "Both examples physically move the desk.",
            "choose and enable only one",
            "Enabling both can issue two movement commands from the same trigger.",
            "A notification-only reminder remains recommended.",
        )
        korean_warnings = (
            "두 예제 모두 책상을 실제로 움직입니다.",
            "둘 중 하나만 선택해 활성화하십시오.",
            (
                "두 예제를 모두 활성화하면 같은 트리거에서 두 개의 이동 명령이 "
                "실행될 수 있습니다."
            ),
            "알림만 보내는 자동화가 여전히 권장됩니다.",
        )
        for warning in english_warnings:
            self.assertIn(warning, english_words)
        for warning in korean_warnings:
            self.assertIn(warning, korean_words)

    def test_readmes_document_marketplace_and_hacs_installation(self) -> None:
        for path in README_PATHS:
            with self.subTest(readme=path.name):
                readme = path.read_text(encoding="utf-8")
                self.assertIn("HACS", readme)
                self.assertIn("Custom repositories", readme)
                self.assertIn(HACS_REPOSITORY_URL, readme)
                self.assertIn(MARKETPLACE_MY_URL, readme)
                self.assertIn("Add from link", readme)

    def test_readmes_inline_the_exact_linked_automation_yaml(self) -> None:
        for path in README_PATHS:
            readme = path.read_text(encoding="utf-8")
            for filename in EXPECTED_REMINDER_AUTOMATIONS:
                with self.subTest(readme=path.name, filename=filename):
                    expected = (ROOT / "examples" / filename).read_text(
                        encoding="utf-8"
                    )
                    self.assertEqual(
                        expected,
                        _extract_inline_example(readme, filename),
                    )

    def test_readmes_document_every_key_lock_option(self) -> None:
        modes = (
            "**Double tap**",
            "**Double tap, second press to drive**",
            "**Press connect button, double-tap the DPI, then tilt**",
        )
        cases = (
            ("README.md", "## Key lock options", "3, 6, or 10 seconds"),
            ("README.ko.md", "## Key lock 옵션", "3초, 6초 또는 10초"),
        )
        for filename, heading, timeouts in cases:
            with self.subTest(readme=filename):
                readme = (ROOT / filename).read_text(encoding="utf-8")
                section = readme.split(heading, 1)[1].split("\n## ", 1)[0]
                section = " ".join(section.split())
                for text in (*modes, timeouts, "access-control"):
                    self.assertIn(text, section)

    def test_korean_supported_entity_platform_types_remain_english(self) -> None:
        korean = (ROOT / "README.ko.md").read_text(encoding="utf-8")
        section = korean.split("## 지원 엔티티와 기능", 1)[1].split("\n## ", 1)[0]
        first_cells = [
            line.split("|")[1].strip()
            for line in section.splitlines()
            if line.startswith("| ") and not line.startswith("| ---")
        ]
        self.assertEqual(
            list(EXPECTED_KOREAN_ENTITY_TYPES),
            first_cells[1:],
        )
