"""Bluetooth helper functions for LINAK DPI1C."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from .protocol import LINAK_DPI1C_SERVICE_UUID, LINAK_LOCAL_NAMES

LINAK_CONNECTION_TIMEOUT = 30.0


def has_linak_service(service_uuids: Iterable[str]) -> bool:
    """Return true if an advertisement includes the LINAK DPI1C service UUID."""
    return any(uuid.lower() == LINAK_DPI1C_SERVICE_UUID for uuid in service_uuids)


def looks_like_linak_advertisement(
    name: str | None,
    service_uuids: Iterable[str],
    manufacturer_data: Mapping[int, bytes],
) -> bool:
    """Return true if advertisement data matches known DPI1C/LINAK desk signals."""
    if has_linak_service(service_uuids):
        return True
    if name and name.upper() in LINAK_LOCAL_NAMES:
        return True
    return False


def bluetooth_address_matches(service_info: Any, address: str) -> bool:
    """Return true if a Bluetooth service_info object matches the requested address."""
    return _normalize_bluetooth_address(
        getattr(service_info, "address", "")
    ) == _normalize_bluetooth_address(address)


def bluetooth_address_for_matcher(address: str) -> str:
    """Return a Bluetooth MAC address in the format Home Assistant matchers use."""
    normalized = _normalize_bluetooth_address(address)
    if len(normalized) != 12:
        return str(address)
    return ":".join(normalized[index : index + 2] for index in range(0, 12, 2)).upper()


def linak_connection_options() -> dict[str, object]:
    """Return Bleak connection options required by authenticated LINAK GATT operations."""
    return {
        "pair": True,
        "timeout": LINAK_CONNECTION_TIMEOUT,
    }


def _normalize_bluetooth_address(address: str) -> str:
    """Normalize a Bluetooth MAC address for comparisons."""
    return str(address).replace(":", "").replace("-", "").lower()
