import unittest
from types import SimpleNamespace

from custom_components.linak_dpi1c.bluetooth_helpers import (
    bluetooth_address_for_matcher,
    bluetooth_address_matches,
    has_linak_service,
    linak_connection_options,
    looks_like_linak_advertisement,
)


class LinakDpi1cBluetoothHelpersTest(unittest.TestCase):
    def test_has_linak_service_matches_case_insensitively(self) -> None:
        self.assertTrue(
            has_linak_service(
                [
                    "1800",
                    "99FA0001-338A-1024-8A49-009C0215F78A",
                ]
            )
        )

    def test_has_linak_service_rejects_other_devices(self) -> None:
        self.assertFalse(has_linak_service(["1800", "1801"]))

    def test_desker_advertisement_matches_without_service_uuid(self) -> None:
        self.assertTrue(looks_like_linak_advertisement("DESKER", [], {}))
        self.assertFalse(
            looks_like_linak_advertisement(
                None,
                [],
                {164: b"\x05\x00\x90(\x02\x06"},
            )
        )

    def test_bluetooth_address_matches_normalized_address(self) -> None:
        service_info = SimpleNamespace(address="02:00:00:00:aa:01")

        self.assertTrue(bluetooth_address_matches(service_info, "02:00:00:00:AA:01"))
        self.assertFalse(bluetooth_address_matches(service_info, "02:00:00:00:AA:02"))

    def test_bluetooth_address_for_matcher_uses_uppercase_colons(self) -> None:
        self.assertEqual(
            bluetooth_address_for_matcher("02:00:00:00:aa:01"),
            "02:00:00:00:AA:01",
        )
        self.assertEqual(
            bluetooth_address_for_matcher("02-00-00-00-aa-01"),
            "02:00:00:00:AA:01",
        )

    def test_linak_connection_options_request_pairing(self) -> None:
        options = linak_connection_options()

        self.assertIs(options["pair"], True)
        self.assertGreaterEqual(options["timeout"], 30.0)


if __name__ == "__main__":
    unittest.main()
