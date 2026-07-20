"""Constants for the LINAK DPI1C integration."""

from homeassistant.const import Platform

DOMAIN = "linak_dpi1c"

CONF_ADDRESS = "address"
CONF_DEVICE_NAME = "device_name"

MANUFACTURER = "LINAK"
MODEL = "DPI1C"

PLATFORMS: tuple[Platform, ...] = (
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.TEXT,
)
