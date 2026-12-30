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
an assigned **Preset 1–4** button start physical motion, usually at once and
sometimes several seconds later over a slow Bluetooth link. Do not use these
controls accidentally, and do not automate desk movement while the desk
is unattended. The integration does not replace the desk's safety systems or
responsible supervision.

## Compatibility and requirements

- Last tested with Home Assistant **2026.12.2** on 2026-12-29. There is no
  confirmed minimum version.
- A LINAK DPI1C desk panel with Bluetooth enabled.
- Home Assistant's
  [Bluetooth integration](https://www.home-assistant.io/integrations/bluetooth/).
- The tested connection path uses a Home Assistant Bluetooth Proxy that
  supports active connections. The proxy must be online, connectable, in
  range, and have a free connection slot.
- Connecting through the Home Assistant host's own Bluetooth adapter, without a
  Bluetooth Proxy, has not been tested.
- The desk must be awake and advertising during setup. Another app holding the
  desk's Bluetooth connection can prevent Home Assistant from connecting.

## Installation

### Home Assistant Marketplace

[![Open this repository in the Marketplace of your Home Assistant instance.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=kkqq9320&repository=ha-linak-dpi1c-control&category=integration)

Home Assistant 2026.11 replaced HACS with the built-in **Marketplace**. This
repository is not in its catalog, so add it from its link. The Marketplace asks
you to connect a GitHub account if you have not done so yet.

1. Go to **Settings → Marketplace** and select **Add from link**.
2. Under **GitHub link**, enter
   `https://github.com/kkqq9320/ha-linak-dpi1c-control` and select **Add**.
3. Open **LINAK DPI1C** in the list and select **Install**.
4. Restart Home Assistant if it asks you to.
5. Continue with [Pairing and setup](#pairing-and-setup).

New versions appear under **Settings → Updates**. Restart Home Assistant after
each update.

On Home Assistant 2026.10 or older, open [HACS](https://hacs.xyz/), select
**Custom repositories** in the top-right menu, and add the same address with the
category **Integration**. Then select **Download** and restart Home Assistant.

### Manual installation

1. Download this repository or the latest release archive.
2. Copy `custom_components/linak_dpi1c` into the Home Assistant configuration
   directory as `/config/custom_components/linak_dpi1c`. Make sure
   `manifest.json` is directly inside that final directory, with no extra nested
   repository folder.
3. Restart Home Assistant.

This directory layout and restart follow Home Assistant's official
[`custom_components` installation guidance](https://developers.home-assistant.io/docs/development_tips/#test-core-integration-changes-in-your-production-home-assistant-environment).

## Pairing and setup

1. Wake the desk and place it within range of a connectable Home Assistant
   Bluetooth Proxy that supports active connections.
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
| Sensors | Current **Height**, **Speed** (mm/s), **Motor direction**, stored heights for presets 1–4, and diagnostic **Current error** |
| Events | **Last error**, **Unparsed signal**, **Suspected anti-collision reversal**, and **HA motion command** |
| Switches | **Bluetooth connection**, **Key lock**, and **One-touch drive** |
| Selects | **Keylock mode** and **Keylock timeout** (3, 6, or 10 seconds) |
| Text | The controller's **Name**, using 1–12 printable ASCII characters |

Turning off **Bluetooth connection** or pressing **Disconnect** releases the
connection for another Bluetooth client. Turn **Bluetooth connection** on to
resume Home Assistant control.

### Stopping and changing direction

After **Move stop** the desk coasts for about half a second. **Moving** stays on
until the desk reports that it stands still.

The desk ignores a new target until it has stood still for a moment. A move
requested right after **Move stop**, or a new target set during a movement,
therefore starts about two seconds later.

During a move, Home Assistant repeats the target about every 50 ms. If 200 ms
or more have passed since the previous target write started, the integration
ends the repetitions and tries to send a stop over the same connection. It
cannot recall writes already handed to Bluetooth or prevent the desk from
coasting. Check that the desk has stopped and the path is clear before sending
a new move request. The integration never resumes the expired request. A
separate automation call starts a new request too.

## Investigating a stop

Open **Settings → Devices & services → LINAK DPI1C**, select the desk and
look under **Diagnostics**. **Current error** is unavailable while disconnected.
Check reception and interpretation separately. The panel may not support error
notifications, or subscription may fail while control still works. No DPI1C
signal format for an active or cleared error has been verified yet. An empty
or unrecognized signal leaves the state unknown. **Last error** requires a
confirmed code. An error found on connection gives the time HA read it, which
may be later than the fault.

- **Suspected anti-collision reversal** marks a quick change of direction
  followed by a return of 3.5–4.5 cm to a stop. Manual movement can look
  similar, and gaps in notifications can hide a reversal. A nearby HA command
  does not establish the cause. Detection never stops or retries a move and
  cannot replace the desk's safety systems.
- **HA motion command** groups requests, Bluetooth writes and outcomes by
  request ID. A successful write only means Bluetooth accepted the command.
  Check the outcome for arrival or cancellation. HA may send a stop even
  without sending a height target.

In **Activity**, filter by the desk's event entities. The integration adds a
summary for each confirmed error, suspected reversal and finished command,
including any internal stops. Filters or an unavailable Activity service can
hide summaries. Startup overflow, disconnects, restarts or recording failures
can leave gaps. Missing records do not rule out a command.

**History** may omit past attributes. For a detailed comparison, use the
[history API](https://developers.home-assistant.io/docs/api/rest/#get-apihistoryperiodtimestamp)
with the desk's entity IDs, time range and full attributes. Match the UTC
observation times to height, speed and connection changes. Event states show
publication times. HA can restore the last events across restarts.

**Unparsed signal** can contain identifying data. HA stores 1–8 bytes as hexadecimal or
only the length for larger signals.
Anyone with access to history or backups may see it. The integration omits
raw signals from its logs and Activity summaries. HA Core or Bluetooth debug
logs may include attributes or traffic. Redact sensitive data before sharing.

## Key lock options

These controls configure the physical DPI panel; they are not Home Assistant
authentication or an access-control feature.

- **Key lock** enables or disables the DPI panel's key lock.
- **Keylock timeout** selects whether the lock activates 3, 6, or 10 seconds
  after the last physical panel input.
- Selecting a **Keylock mode** or **Keylock timeout** also turns **Key lock** on.
- **Double tap** requires a double tap to unlock the DPI, followed by tilting
  the panel to move the desk.
- **Double tap, second press to drive** unlocks with the double tap and uses
  the second press to begin adjustment.
- **Press connect button, double-tap the DPI, then tilt** requires pressing
  Connect, double-tapping the DPI, and then tilting it to adjust the desk.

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
- Desks set to show inches or millimeters have not been tested.

## Reminder automations

This integration does not implement the DPI/Desk Connect sit-stand Reminder
feature. It provides no built-in Reminder entity or scheduler. Use native Home
Assistant automations as the replacement provided by this project. See the
[Home Assistant automation documentation](https://www.home-assistant.io/docs/automation/yaml/)
for configuration syntax.

Prefer a notification or other attended prompt. This project does not recommend
unattended desk-movement automations.

### Target-height example

[Target-height reminder](examples/desk_reminder_target_height.yaml)

```yaml
# Replace both example entity IDs with your own.
# Verify that 110.0 is a safe height within your desk's range before enabling.
# Desk motion can start right away or several seconds after this action runs; stay with the desk and
# keep the movement path clear.
# The pressure sensor does not prove the movement path is clear.
- alias: "Desk - raise after 30 minutes seated"
  description: "Raise the desk after the pressure sensor remains on for 30 minutes."
  triggers:
    - trigger: state
      entity_id: binary_sensor.desk_pressure_sensor
      to: "on"
      for:
        minutes: 30
  actions:
    - action: number.set_value
      target:
        entity_id: number.desk_target_height
      data:
        value: 110.0
  mode: single
```

### Preset example

[Preset reminder](examples/desk_reminder_preset.yaml)

```yaml
# Replace both example entity IDs with your own.
# Verify preset 2 already exists and is safe before enabling this automation.
# Desk motion can start right away or several seconds after this action runs; stay with the desk and
# keep the movement path clear.
# The pressure sensor does not prove the movement path is clear.
- alias: "Desk - move to preset 2 after 30 minutes seated"
  description: "Move the desk to preset 2 after the pressure sensor remains on for 30 minutes."
  triggers:
    - trigger: state
      entity_id: binary_sensor.desk_pressure_sensor
      to: "on"
      for:
        minutes: 30
  actions:
    - action: button.press
      target:
        entity_id: button.desk_preset_2
  mode: single
```

**Warning:** Both examples physically move the desk. Replace the example entity
IDs, verify that the target height or preset is safe, keep the movement path
clear, and choose and enable only one. Enabling both can issue two movement
commands from the same trigger. A notification-only reminder remains
recommended.

If a reminder uses `for: 30 minutes`, Home Assistant resets the pending `for`
period across a Home Assistant restart or automation reload, as documented in
the official
[automation trigger documentation](https://www.home-assistant.io/docs/automation/trigger/#holding-a-state-or-attribute).
Use a persisted deadline such as an `input_datetime` if the timer must survive
those events.

## Troubleshooting

- **Integration is missing after copying:** confirm the final path is
  `/config/custom_components/linak_dpi1c/manifest.json`, restart Home Assistant,
  and hard-refresh the browser.
- **Desk is not discovered:** wake the desk, confirm it is advertising, and
  check **Settings → Bluetooth** for a connectable active-connection Proxy in
  range.
- **Cannot connect:** close the LINAK app or other Bluetooth client, move the
  Proxy closer, confirm it supports active connections, and try again.
- **Entities are unavailable:** turn on **Bluetooth connection** and check that
  the Bluetooth Proxy is online and in range. After losing the connection, the
  integration tries again after 10 seconds and then every 5 minutes. Reload the
  integration to try at once.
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
