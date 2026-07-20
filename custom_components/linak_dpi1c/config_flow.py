"""Config flow for LINAK DPI1C."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak

try:
    from homeassistant.components.bluetooth import BluetoothScanningMode
except ImportError:
    BluetoothScanningMode = None  # type: ignore[assignment]

from homeassistant.helpers import device_registry as dr

from .bluetooth_helpers import (
    bluetooth_address_for_matcher,
    bluetooth_address_matches,
    looks_like_linak_advertisement,
)
from .client import ADDITIONAL_DISCOVERY_TIMEOUT, LinakDpi1cClient, LinakDpi1cError
from .const import CONF_ADDRESS, CONF_DEVICE_NAME, DOMAIN

_LOGGER = logging.getLogger(__name__)


class LinakDpi1cConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for LINAK DPI1C."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._discovered_address: str | None = None
        self._discovered_name: str | None = None

    async def async_step_user(
        self,
        user_input: dict[str, Any] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Handle manual setup."""
        errors: dict[str, str] = {}

        if user_input is not None:
            device_name = str(user_input[CONF_DEVICE_NAME]).strip()
            address = str(user_input[CONF_ADDRESS]).strip()
            if not device_name:
                errors[CONF_DEVICE_NAME] = "required"
            try:
                address = dr.format_mac(address)
            except ValueError:
                errors[CONF_ADDRESS] = "invalid_address"

            if not errors:
                error = await self._async_validate_connection(
                    address,
                    device_name,
                )
                if error is not None:
                    errors["base"] = error

            if not errors:
                await self.async_set_unique_id(address)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=device_name,
                    data={
                        CONF_ADDRESS: address,
                        CONF_DEVICE_NAME: device_name,
                    },
                )

        return self.async_show_form(
            step_id="user",
            data_schema=self._user_schema(),
            errors=errors,
        )

    async def async_step_bluetooth(
        self,
        discovery_info: BluetoothServiceInfoBleak,
    ) -> config_entries.ConfigFlowResult:
        """Handle Bluetooth discovery."""
        if not looks_like_linak_advertisement(
            discovery_info.name,
            discovery_info.service_uuids,
            discovery_info.manufacturer_data,
        ):
            return self.async_abort(reason="not_linak_dpi1c")
        if not discovery_info.connectable:
            return self.async_abort(reason="not_connectable")
        self._discovered_address = dr.format_mac(discovery_info.address)
        self._discovered_name = discovery_info.name or "Desk"
        await self.async_set_unique_id(self._discovered_address)
        self._abort_if_unique_id_configured()
        self.context["title_placeholders"] = {"name": self._discovered_name}
        return await self.async_step_user()

    def _user_schema(self) -> vol.Schema:
        return vol.Schema(
            {
                vol.Required(
                    CONF_DEVICE_NAME,
                    default=self._discovered_name or "",
                ): str,
                vol.Required(
                    CONF_ADDRESS,
                    default=self._discovered_address or "",
                ): str,
            }
        )

    async def _async_validate_connection(
        self,
        address: str,
        device_name: str,
    ) -> str | None:
        """Validate that the desk can be reached and read over Bluetooth."""
        if not await self._async_address_available(address):
            _LOGGER.error("LINAK DPI1C setup could not connect to a Bluetooth adapter")
            return "cannot_connect"

        if not self._address_looks_like_dpi1c(address):
            _LOGGER.error(
                "Latest Bluetooth advertisement does not match LINAK DPI1C: %s",
                self._advertisement_diagnostics(address),
            )
            return "not_linak_dpi1c"

        client = LinakDpi1cClient(self.hass, address, device_name)
        try:
            await client.async_refresh()
        except LinakDpi1cError:
            _LOGGER.error("Unable to validate LINAK DPI1C desk")
            return "cannot_connect"
        finally:
            await client.async_disconnect()

        return None

    async def _async_address_available(self, address: str) -> bool:
        """Return true if HA has a connectable BLE path to the address."""
        if bluetooth.async_ble_device_from_address(
            self.hass, address, connectable=True
        ):
            return True

        process_advertisements = getattr(
            bluetooth, "async_process_advertisements", None
        )
        if process_advertisements is None or BluetoothScanningMode is None:
            return False

        try:
            await process_advertisements(
                self.hass,
                lambda service_info: bluetooth_address_matches(service_info, address),
                {
                    "address": bluetooth_address_for_matcher(address),
                    "connectable": True,
                },
                BluetoothScanningMode.ACTIVE,
                ADDITIONAL_DISCOVERY_TIMEOUT,
            )
        except TimeoutError:
            return False

        return True

    def _address_looks_like_dpi1c(self, address: str) -> bool:
        """Return true if cached advertisement data matches DPI1C, or is absent."""
        last_service_info = getattr(bluetooth, "async_last_service_info", None)
        if last_service_info is None:
            return True

        service_info = last_service_info(self.hass, address, connectable=True)
        if service_info is None:
            return True

        return looks_like_linak_advertisement(
            service_info.name,
            service_info.service_uuids,
            service_info.manufacturer_data,
        )

    def _advertisement_diagnostics(self, address: str) -> str:
        """Return a compact latest-advertisement summary for logs."""
        last_service_info = getattr(bluetooth, "async_last_service_info", None)
        if last_service_info is None:
            return "latest advertisement API is not available"

        service_info = last_service_info(self.hass, address, connectable=True)
        if service_info is None:
            return "no latest connectable advertisement"

        return (
            f"rssi={service_info.rssi}, service_uuids={service_info.service_uuids}, "
            f"manufacturer_ids={list(service_info.manufacturer_data)}"
        )
