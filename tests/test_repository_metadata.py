"""Release-boundary metadata tests."""

from pathlib import Path
import shutil

# Fixed-argument Git checks validate repository ignore behavior.
import subprocess  # nosec B404
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
GIT_EXECUTABLE = shutil.which("git")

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


class RepositoryMetadataTests(unittest.TestCase):
    def test_required_release_documents_exist(self) -> None:
        for filename in ("LICENSE", "NOTICE.md", "SECURITY.md", ".gitignore"):
            with self.subTest(filename=filename):
                self.assertTrue((ROOT / filename).is_file())

    def test_gitignore_denies_the_repository_root_by_default(self) -> None:
        lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        root_deny_index = lines.index("/*")
        unignore_indexes = [
            index for index, line in enumerate(lines) if line.startswith("!")
        ]
        self.assertLess(root_deny_index, min(unignore_indexes))

    def test_gitignore_allows_only_the_planned_public_roots(self) -> None:
        lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        expected_allow_rules = {
            "!/.gitignore",
            "!/README.md",
            "!/README.ko.md",
            "!/LICENSE",
            "!/NOTICE.md",
            "!/SECURITY.md",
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
        }
        for path, expected_ignored in cases.items():
            with self.subTest(path=path):
                # The executable is resolved to an absolute path and arguments are fixed.
                result = subprocess.run(  # nosec B603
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
                self.assertIn(result.returncode, (0, 1), result.stderr)
                self.assertEqual(expected_ignored, result.returncode == 0)

    def test_gitignore_excludes_python_and_tool_caches(self) -> None:
        lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        for rule in ("__pycache__/", "*.pyc", ".ruff_cache/", ".pytest_cache/"):
            with self.subTest(rule=rule):
                self.assertIn(rule, lines)

    def test_notice_records_linak_brand_asset_provenance(self) -> None:
        notice = (ROOT / "NOTICE.md").read_text(encoding="utf-8")
        self.assertIn(
            "https://github.com/home-assistant/brands/tree/"
            "fa9c9089973df410fd2abed51fa7d9b54617e913/"
            "core_integrations/linak",
            notice,
        )
        self.assertIn("LINAK A/S", notice)
        self.assertIn("not granted under the MIT license", notice)

    def test_security_policy_requests_private_reporting_and_log_redaction(self) -> None:
        security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
        normalized_security = " ".join(security.split())
        self.assertIn("private vulnerability reporting", normalized_security.lower())
        self.assertIn(
            "public issue containing no vulnerability details or logs",
            normalized_security,
        )
        self.assertIn("Do not send sensitive details", normalized_security)
        for detail in ("MAC", "IP", "proxy", "location", "account"):
            with self.subTest(detail=detail):
                self.assertIn(detail, security)

    def test_test_dependencies_are_reproducibly_pinned(self) -> None:
        requirements = (ROOT / "tests" / "requirements.txt").read_text(encoding="utf-8")
        self.assertEqual("PyYAML==6.0.3\n", requirements)

    def test_required_native_reminder_examples_exist(self) -> None:
        for filename in EXPECTED_REMINDER_AUTOMATIONS:
            with self.subTest(filename=filename):
                self.assertTrue((ROOT / "examples" / filename).is_file())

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
            "desk motion starts immediately",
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
        for filename in EXPECTED_REMINDER_AUTOMATIONS:
            link = f"(examples/{filename})"
            with self.subTest(filename=filename, language="English"):
                self.assertIn(link, english)
            with self.subTest(filename=filename, language="Korean"):
                self.assertIn(link, korean)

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

        self.assertNotIn("Planned, repository-local", english)
        self.assertNotIn("planned examples", english)
        self.assertNotIn("추가할 예정", korean)
        self.assertNotIn("예정된 예제", korean)
        self.assertIn(
            "Home Assistant restart or automation reload",
            english,
        )
        self.assertIn(
            "Home Assistant를 다시 시작하거나 자동화를 다시 불러올 때",
            korean,
        )


if __name__ == "__main__":
    unittest.main()
