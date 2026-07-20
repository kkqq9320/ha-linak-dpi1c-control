# LINAK DPI1C for Home Assistant

> **한국어:** [README.ko.md](README.ko.md)

An unofficial Home Assistant custom integration for Bluetooth control and
monitoring of a LINAK DPI1C sit-stand desk panel. For the panel's documented
hardware features and operating instructions, see the official
[LINAK DPI1C product page](https://www.linak.com/products/controls/dpi-with-display)
and [DPI user manual](https://cdn.linak.com/-/media/files/user-manual-source/en/deskline-dpi-desk-panels-and-desk-control-app-user-manual-eng.pdf).

This independent project is not affiliated with, endorsed by, or supported by
LINAK or the Home Assistant project.

## Safety warning

**This integration can move a physical desk. Keep people, pets, cables, chairs,
and other obstacles clear, remain close enough to stop the desk, and follow the
desk manufacturer's safety instructions.**

Changing **Target height**, pressing **Move up** or **Move down**, and pressing
an assigned **Preset 1–4** button start physical motion immediately. Do not use
these controls accidentally, and do not automate desk movement while the desk
is unattended. The integration does not replace the desk's safety systems or
responsible supervision.

## Compatibility and requirements

- Tested with Home Assistant **2026.7.2**. This is a tested version, not a
  guaranteed minimum supported version.
- A LINAK DPI1C desk panel with Bluetooth enabled.
- Home Assistant's
  [Bluetooth integration](https://www.home-assistant.io/integrations/bluetooth/)
  and either a local Bluetooth adapter or a Bluetooth proxy that supports
  active connections. The adapter or proxy must be online, connectable, in
  range, and have a free connection slot.
- The desk must be awake and advertising during setup. Another app holding the
  desk's Bluetooth connection can prevent Home Assistant from connecting.

## Manual installation

This repository documents manual installation only; it does not claim HACS
availability.

1. Download this repository or a release archive.
2. Copy `custom_components/linak_dpi1c` into the Home Assistant configuration
   directory as `/config/custom_components/linak_dpi1c`. Make sure
   `manifest.json` is directly inside that final directory, with no extra nested
   repository folder.
3. Restart Home Assistant.

This directory layout and restart follow Home Assistant's official
[`custom_components` installation guidance](https://developers.home-assistant.io/docs/development_tips/#test-core-integration-changes-in-your-production-home-assistant-environment).

## Pairing and setup

1. Wake the desk and place it within range of a connectable Home Assistant
   Bluetooth adapter or proxy.
2. In Home Assistant, go to **Settings → Devices & services**.
3. If **LINAK DPI1C** appears under discovered integrations, select
   **Configure**. Otherwise select **Add integration**, search for
   **LINAK DPI1C**, and open it.
4. Enter a Home Assistant device name and the desk's Bluetooth address when
   requested.
5. Submit the form. Setup validates reachability by connecting to and reading
   the desk. When current advertisement data is available, setup also checks
   that it identifies a compatible DPI1C before creating the device.

## Supported entities and features

Entity IDs include the configured device name and may differ from the labels
below.

| Entity type | Entities and behavior |
| --- | --- |
| Binary sensors | **Moving** and diagnostic **Connected** state |
| Numbers | **Target height** (setting it starts movement) and configuration-only **Measured height** |
| Movement buttons | **Move up**, **Move down**, and **Move stop** |
| Preset buttons | Move to **Preset 1–4**; save the current height to preset 1–4; delete preset 1–4 |
| Configuration buttons | **Apply measured height** and **Disconnect** |
| Sensors | Current **Height**, **Speed**, **Motor direction**, and stored heights for presets 1–4 |
| Switches | **Bluetooth connection**, **Key lock**, and **One-touch drive** |
| Selects | **Keylock mode** and **Keylock timeout** (3, 6, or 10 seconds) |
| Text | The controller's **Name**, using 1–12 printable ASCII characters |

Turning off **Bluetooth connection** or pressing **Disconnect** releases the
connection for another Bluetooth client. Turn **Bluetooth connection** on to
resume Home Assistant control.

## Correcting the displayed height

Use this workflow only while the desk is stopped:

1. Measure the desk's current physical height with a tape measure.
2. Set the **Measured height** entity to that physical measurement.
3. Press **Apply measured height**.

Setting **Measured height** stores a pending value; the correction is not
applied until the button is pressed. **Apply measured height changes the height
calibration used for displayed current, target, and preset heights. It does not
set or change upper or lower physical movement limits.**

## Limitations

- Configurable upper and lower movement limits are **not implemented** and
  remain under consideration.
- Only LINAK DPI1C behavior represented by the entities above is supported.
- Bluetooth range, radio interference, proxy capabilities, and competing
  connections can affect reliability.
- Compatibility has been tested with Home Assistant 2026.7.2; older or newer
  releases are not guaranteed solely by that test.

## Reminder automations

Use native
[Home Assistant automations](https://www.home-assistant.io/docs/automation/yaml/)
for sit/stand reminders. Prefer a notification or other attended prompt: this
project does not recommend unattended desk-movement automations.

Repository-local starting examples:

- [Target-height reminder](examples/desk_reminder_target_height.yaml)
- [Preset reminder](examples/desk_reminder_preset.yaml)

**Warning:** Both examples physically move the desk. Replace the example entity
IDs, verify that the target height or preset is safe, keep the movement path
clear, and choose and enable only one. Enabling both can issue two movement
commands from the same trigger. A notification-only reminder remains
recommended.

These examples are not an assertion of HACS support. If a reminder uses
`for: 30 minutes`, Home Assistant resets the pending `for` period across a
Home Assistant restart or automation reload, as documented in the official
[automation trigger documentation](https://www.home-assistant.io/docs/automation/trigger/#holding-a-state-or-attribute).
Use a persisted deadline such as an `input_datetime` if the timer must survive
those events.

## Troubleshooting

- **Integration is missing after copying:** confirm the final path is
  `/config/custom_components/linak_dpi1c/manifest.json`, restart Home Assistant,
  and hard-refresh the browser.
- **Desk is not discovered:** wake the desk, confirm it is advertising, and
  check **Settings → Bluetooth** for a connectable adapter or proxy in range.
- **Cannot connect:** close the LINAK app or other Bluetooth client, move the
  adapter/proxy closer, confirm it supports active connections, and try again.
- **Entities are unavailable:** turn on **Bluetooth connection**, verify the
  **Connected** entity and Bluetooth path, then reload the integration.
- **Movement does not begin or stops:** clear obstacles, stop issuing commands,
  verify the desk works from its physical panel, and review Home Assistant
  logs. Never bypass the desk's safety behavior.

For diagnosis, enable debug logging for
`custom_components.linak_dpi1c`, reproduce the issue once, then disable debug
logging. Before posting logs, redact Bluetooth MAC addresses, IP addresses,
proxy names/details, locations, account details, credentials, and any other
identifying information. Follow [SECURITY.md](SECURITY.md) for sensitive
reports.

## Brand assets and trademarks

Home Assistant supports local custom-integration images in a `brand/` directory
as described in its official
[brand-image documentation](https://developers.home-assistant.io/docs/core/integration/brand_images/).
The four bundled files (`icon.png`, `icon@2x.png`, `logo.png`, and
`logo@2x.png`) are SHA-256 byte-identical to the LINAK files in
`home-assistant/brands` at commit
[`fa9c9089973df410fd2abed51fa7d9b54617e913`](https://github.com/home-assistant/brands/tree/fa9c9089973df410fd2abed51fa7d9b54617e913/core_integrations/linak).

LINAK names, logos, trademarks, and brand assets remain the property of LINAK
A/S. They are included only to identify compatible hardware, do not imply
endorsement, and are not granted under this repository's MIT license. Home
Assistant names and marks remain the property of their respective owner. See
[NOTICE.md](NOTICE.md).

## License

Integration code is available under the [MIT License](LICENSE), subject to the
separate brand-asset notice above.
