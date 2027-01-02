# ALLPOWERS BLE user guide

This guide contains the full setup, operation, safety, and recovery details for the integration. For a quick overview, see the [English README](../README.md) or [Resumen en español](../README.es.md).

## Contents

- [Compatibility](#compatibility)
- [Requirements](#requirements)
- [Installation](#installation)
- [Bluetooth Proxy](#bluetooth-proxy)
- [BLE trust boundary](#ble-trust-boundary)
- [Entities](#entities)
- [Safety model](#safety-model)
- [Experimental AC and DC controls](#experimental-ac-and-dc-controls)
- [Confirmed actions](#confirmed-actions)
- [Conservative automation examples](#conservative-automation-examples)
- [Removal and recovery](#removal-and-recovery)
- [Communication contract and IoT class](#communication-contract-and-iot-class)
- [Runtime options](#runtime-options)
- [Reconfigure entry data](#reconfigure-entry-data)
- [Languages](#languages)
- [Diagnostics and logging](#diagnostics-and-logging)
- [Home Assistant Repairs](#home-assistant-repairs)

## Compatibility

| Model / advertisement | Status | Notes |
|---|---:|---|
| Canonical R600 identity recognized by the integration with revision signature (`hardware_version=0.3`, `raw_hardware_version=0x03`) | Verified code profile; HIL Gold for firmware `0.2` on observed `local_adapter` and `active_proxy` routes (`operator_attested`) | Primary development and protocol target. Gold excludes `car_charger`, safely disabled during qualification and still unverified. These scoped tiers do not qualify another firmware or route and do not grant write authorization; see [scope details](compatibility.md#write-authorization-and-hardware-support-tiers). |
| R600 discovery candidate with an unrecognized identity (for example, `R6000` or `AP R1500`) | Experimental read-only | Broad discovery matching alone does not grant verified identity or writable capabilities. |
| Canonical VOLIX P1800 identity with revision signature (`hardware_version=0.3`, `raw_hardware_version=0x03`) | Verified code profile; physical HIL unqualified | Uses the R600 protocol profile. PR #183 reports one unit on firmware `0xF1` without an observed route or per-control results; firmware is not a runtime allowlist. |
| VOLIX P1800 discovery candidate with unrecognized identity or revision | Experimental read-only | Discovery matching alone does not grant verified identity or writable capabilities. |
| AP S300 and similar `AP S*` units | Experimental read-only | Accepted only after an active GATT and protocol probe. Telemetry entities are exposed, but writable controls remain disabled. No physical AP S300 has been verified; tests use simulated frames, and V2.0/V3.0 are catalog names rather than tested units. See [#609](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/609). |
| AP R1500 LITE, hardware `0.1` (raw `0x01`) and firmware `0.6` (raw `0x06`) | Experimental | Telemetry, plus separate AC and DC controls that are off by default. Not physically validated. See [Experimental AC and DC controls](#experimental-ac-and-dc-controls). |
| AP R1500 LITE with other or unknown hardware or firmware | Experimental read-only | Telemetry only. |
| AP S700 V2.0 | Experimental passive telemetry; AC/DC opt-ins | Status is pushed spontaneously after notification subscription. Exact S700 V2.0 identity and a fresh status frame with baseline bit `0x08` set and no unknown status bits are required for output consent. Hardware/firmware versions are not required. One contributor-reported unit, firmware unknown, local-adapter route; proxy behavior is unverified. |
| AP S500 / other AP S700 revisions | Rejected | Known different or unsupported protocol revision. |
| Generic `ALLPOWERS*` or FFF0 advertisement | Experimental read-only | Setup proceeds only after protocol validation. Telemetry is exposed, but writable controls remain disabled. |

See [Compatibility](compatibility.md) before reporting another model as
supported.

For real hardware qualification workflow, see
[HIL qualification runbook](hil-qualification.md).

## Requirements

<!-- BEGIN HA SUPPORT BASELINE (managed by scripts/sync_ha_test_deps.py) -->
- Home Assistant **2026.12.3** is the selected release that passes the complete test suite.
- The HACS minimum (**2026.11.3**) is the installation floor; in CI, only the real HA suite runs against that version.
- Intermediate or later releases may work but are not claimed as tested; versions below the minimum are unsupported.
<!-- END HA SUPPORT BASELINE -->

- Marketplace (built into Home Assistant 2026.11 and later) for the recommended
  installation method.
- A connectable Bluetooth route:
  - a Bluetooth adapter available to Home Assistant, or
  - an ESPHome Bluetooth Proxy with active connections enabled.
- The ALLPOWERS device powered on and within reliable BLE range.

A passive-only proxy can advertise a device but cannot maintain the GATT connection
required by this integration.

## Installation

### Marketplace (recommended, Home Assistant 2026.11+)

Home Assistant 2026.11 replaced the separately installed HACS integration with
the built-in Marketplace. HACS is no longer installed separately on supported
releases. The Marketplace is available to administrators. The first time you
open it, review and accept its warning about community-published content. Home
Assistant blocks Marketplace installs and updates until you accept the warning.
Catalog installs do not require a GitHub account; adding a custom repository
does.

1. Go to **Settings → Marketplace** and search for **ALLPOWERS BLE**.
2. Open its repository page, select **Install**, review the community-content
   notice, and confirm.
3. If Marketplace says a restart is required before setup, restart Home
   Assistant first. Otherwise, complete setup when Home Assistant opens the
   integration flow. If you close it, open **Settings → Devices & services**
   and accept discovery or select **Add integration → ALLPOWERS BLE**.

### Existing HACS installations

Home Assistant migrates installed HACS content to Marketplace on first startup
after an upgrade to 2026.11 or later, removing the old HACS integration and its
files. Installed integrations remain installed; custom repositories and their
update entities carry over. A custom repository without a `hacs.json` file
remains installed but cannot be updated by Marketplace. Do not remove or
reinstall a working ALLPOWERS BLE integration because of catalog inclusion or
migration. See the [official Marketplace migration
notes](https://www.home-assistant.io/integrations/marketplace/#coming-from-hacs)
for other HACS changes. Home Assistant releases below the HACS minimum listed
above are outside this project's support policy.

### Custom repository fallback (optional)

ALLPOWERS BLE is listed in the Marketplace catalog. If it is not visible yet,
clear search filters and allow the catalog to refresh. You can optionally add
the repository directly if it is still missing.

#### Marketplace custom repository

1. Open **Settings → Marketplace** and select **Add from link**.
2. Connect GitHub if requested; a GitHub connection is required to add custom
   repositories.
3. Enter `https://github.com/dedalodaelus/home-assistant-allpowers-ble` and
   select **Add**. Choose **Integration** if prompted for the type.
4. Follow the Marketplace installation steps above.

### Manual installation

Copy the integration directory into the Home Assistant configuration directory:

```text
custom_components/allpowers_ble/
```

Restart Home Assistant, then add **ALLPOWERS BLE** from **Devices & services**.
Do not copy the whole source repository into `custom_components`.

## Bluetooth Proxy

A typical ESPHome proxy configuration is:

```yaml
esp32_ble_tracker:

bluetooth_proxy:
  active: true
```

Home Assistant chooses the best currently available connectable route. The
integration resolves that route again before each reconnection rather than pinning
it permanently to one proxy.

## BLE trust boundary

- Home Assistant decides who can send commands: users who can control the entities, and automations or scripts. This includes remote use if you have set up remote access;
- capability checks use an observed BLE model identity stored separately from the editable display name and entry title; placeholders and synthetic reconfigure entries cannot establish or replace it;
- legacy entries migrate only recognizable model-family names, but their history cannot prove that a family-looking display name was never edited; writes still require matching hardware-revision settings received in the current GATT session;
- a later contradictory model-family observation is persisted as a conservative downgrade rather than being forgotten across restarts;
- the model name, service UUID, and reported hardware and firmware versions identify a compatible protocol. They do not prove that the station is genuine, because another Bluetooth device could imitate them;
- the XOR checksum detects some accidental corruption. It does not show who sent a message;
- fresh telemetry from the same session keeps a command from being built on old state. It does not protect against captured and replayed Bluetooth messages;
- the integration does not request Bluetooth pairing or bonding and does not check whether the link is encrypted;
- BLE range limits who can reach the station by radio, but nearby radio access is still part of the risk, and being nearby does not prove identity;
- ESPHome proxies are transport relays and must be managed like trusted local infrastructure;
- the integration needs no ALLPOWERS cloud account or credentials. The separate HIL developer CLI does need a Home Assistant access token.

See the [security policy](../SECURITY.md#ble-trust-model-and-authentication-boundaries) for details.
Do not treat this integration as a hard safety interlock for unattended critical loads.

## Entities

Entities become unavailable when the underlying data is stale. This prevents a
connected-but-silent BLE session from presenting old values as current or using
old state to construct a write.

| Platform | Entities |
|---|---|
| Sensor | Battery, input power, output power, remaining time, RSSI, hardware version, firmware version, reconnects, protocol errors, watchdog resets |
| Binary sensor | Connected, telemetry available, settings available, input active, output active, AC output, DC output, light output |
| Switch | AC output, DC output, light, ECO mode, experimental car charger |
| Select | Work mode, ECO shutdown time |
| Button | Refresh status, reconnect, send settings keepalive |
| Number | Status request interval, settings keepalive interval |

Diagnostic and advanced tuning entities are disabled by default where appropriate.
The car-charger control is unavailable until it is explicitly enabled in the
integration options. Experimental profiles provide telemetry only, except for the
independently opted-in AC/DC controls for eligible R1500 LITE and S700 V2.0 scopes.
For S700 V2.0, Refresh status is unavailable because its profile uses spontaneous
notifications and the integration sends no status requests.
Diagnostic counter entities accumulate over the client lifetime, including
reconnects, and intentionally do not expose a long-term statistics state class.

## Safety model

The vendor protocol combines several controls into single bit fields. Sending only
the bit that changed can unintentionally alter another output. This integration
therefore applies the following invariants:

1. AC, DC, and light changes require a fresh status snapshot and emit one combined
   command preserving the other output states.
   Preservation is guaranteed for documented output states only; undocumented
   output-command semantics are not claimed safe.
2. ECO, work mode, car charger, and ECO timeout changes require a fresh settings
   snapshot and preserve every unrelated raw flag bit.
3. Each write publishes a versioned transaction before awaiting GATT. A newer,
   matching notification from the same session is required before another write
   in that control group. Dependent commands are rejected, not queued, while
   confirmation is pending; requested targets never become write snapshots.
4. Pending transactions and freshness are invalidated on every disconnect and
   new GATT session.
5. The BLE client enforces revision-aware write capabilities at the transport
   boundary for output, settings, and settings keepalive commands.
6. Writes are rejected rather than guessed when the required snapshot is missing,
   stale, disconnected, or unauthorized for the active profile.

Any future write-safety guarantee must be supported by captured evidence from the
target hardware revision and a matching regression test.

Standard switch and select action completion means transport submission, not
physical confirmation. Confirmed actions return after validated observed
convergence; this does not prove command causality. Entity state changes only
from device telemetry. A matching notification establishes
observed convergence, not command causality: the protocol has no transaction ID.
Notifications received during the GATT await are tracked, but a failed or canceled
write still leaves the group blocked until a new safe snapshot is received.
Confirmation timeout also requires a new snapshot, not reuse of cached state.
Output confirmation has a separate 30-second internal deadline; settings and
settings keepalive use 60 seconds. Each starts when its GATT write succeeds. The
deadline is provisional until measurements are collected on physical R600
hardware through the local adapter and ESPHome proxy. A late valid packet can
become the new state base without confirming the expired command. Expiration
does not resend a command, and dependent writes wait for eligible new telemetry.

Sequential automations must wait for matching device state before changing another
output or setting. Settings keepalive never re-sends a pending user target: manual
keepalive is rejected while pending. Automatic maintenance renews the BLE session
if settings are still unsafe at the next keepalive interval, rather than waiting
indefinitely for a status request to produce settings. The new session must receive
fresh `0x03` before any settings write; cached targets are never replayed.
If the device supplies only `0x01` across new sessions, settings controls stay
unavailable and session recovery remains bounded by the keepalive interval.
This cannot guarantee prevention of the physical inactivity cutoff. Settings
`0x03` response timing remains unqualified on physical R600 hardware; simulation
tests do not demonstrate a physical safety fix.

Commands already matching a fresh, validated snapshot are no-ops: no frame or
transaction is created. All guards still apply, including pending or ambiguous
transactions. Explicit settings keepalive intentionally remains a write.

See [Architecture](architecture/README.md) and [Protocol](protocol.md).

## Experimental AC and DC controls

Some stations can offer AC and DC switches before those controls are physically
validated. Each switch stays off the list of entities until you enable it.
Experimental access is not hardware validation or a Bronze, Silver, or Gold tier.
See [Compatibility](compatibility.md#experimental-access-is-not-qualification).

### Which stations are eligible

| Station | AC and DC controls in this version |
|---|---|
| AP R1500 LITE, hardware `0.1` (raw `0x01`) and firmware `0.6` (raw `0x06`) | Available. One option for AC and another for DC, both off by default. |
| AP R1500 LITE with other or unknown hardware or firmware | Not available. Telemetry only. |
| AP S700 V2.0 | Available after exact identity and a fresh status frame with baseline bit `0x08` set and no unknown status bits. AC and DC opt-ins are independent and off by default. Hardware/firmware versions are not required. |
| AP S300 | Not available. Telemetry only. |

For AP R1500 LITE, the station must report hardware `0.1`/raw `0x01` and
firmware `0.6`/raw `0x06` in the current Bluetooth session. For S700 V2.0, the
exact identity and a fresh status frame with baseline bit `0x08` set and no
unknown status bits are required; hardware and firmware versions are not reported
or required. A product label or stale data from an earlier session is not enough.

You can use a local Bluetooth adapter or an active ESPHome proxy. Changing the
route does not cancel your choice. The R1500 LITE report used only an ESPHome
proxy, so a local adapter is allowed but has not been physically tested. The S700
report used a local adapter; proxy behavior is unverified. The integration does
not send status requests to S700 V2.0 and waits for spontaneous notifications.

Light, ECO mode, work mode, ECO shutdown time, car charger, and settings keepalive
stay blocked on the R1500 LITE, even if you turn on their general options.

### Before you enable a control

> **Warning:** AC or DC power can turn on or off unexpectedly, and a command may
> have no effect. Never use these controls for medical, safety, or other critical
> loads.

- Disconnect important loads. Test first with no load or a non-critical one.
- Stay next to the station so you can use its buttons.
- Power Home Assistant and the Bluetooth proxy from another source. If the station
  powers them, turning off AC can also cut the Bluetooth connection.
- Check that the telemetry is current and matches the station's display.
- Close the ALLPOWERS app. The R1500 LITE report says that the station accepts only
  one Bluetooth connection.
- Pause automations that could use the new switches until you have tested by hand.

### Enable a control

1. Open **Settings → Devices & services → ALLPOWERS BLE** and select **Configure**
   for your station.
2. Expand **Experimental controls**.
3. Select **Enable experimental AC output control**, **Enable experimental DC
   output control**, or both. Enable only what you need.
4. Select **I understand and accept the experimental control risks** and submit.

![Home Assistant options form with the Experimental controls section open. The separate AC and DC options and the risk acknowledgment are all off.](assets/home-assistant/experimental-ac-dc-options.png)

*Test UI only: the real Home Assistant form, shown with a simulated AP R1500 LITE
and no physical station. It is not evidence of discovery, control, or hardware
validation. AP S700 V2.0 uses the same options.*

The options appear without a restart when a scope is eligible. R1500 LITE requires
matching hardware and firmware facts from the current Bluetooth session. S700 V2.0
requires its exact identity and a fresh compatible status frame with baseline bit
`0x08` set and no unknown status bits. If the station is disconnected or the
required current-session data is not fresh, the options are unavailable. A stored
consent remains visible so you can withdraw it even when the scope is not eligible.

Your choice is saved for this station and survives restarts and reconnections. If
a later release changes the reviewed scope, the control stays blocked until you
accept the risks again.

### Disable a control

1. Set the output to the state you want.
2. Open the same options, clear the AC or DC option, and submit.
3. Remove the switch from your automations and dashboards.

The change applies immediately, and the switch becomes unavailable. A command that
is still waiting is not sent. The other output keeps its own setting. Disabling a
control does not change the output or undo a command that was already sent.

### What a successful action means

- A successful action can mean only that the command was sent over Bluetooth. It
  does not confirm that the station applied it.
- The switch changes only when the station reports a new state. Wait for that state
  before you send another command. The integration does not resend commands.
- A reported state is not proof of power at the socket. The R1500 LITE has no light
  but still reports a light state.
- If the state does not change, contradicts your request, or telemetry stops, do not
  repeat the command. Check the station itself and wait for current telemetry.
- An enabled control is a normal Home Assistant switch. Automations, scripts, and
  users who can control it can use it at any time, even when nobody is near the
  station. The warning does not prevent this.

The integration rejects output commands when status is stale, a previous output
command is unresolved, or status flags are unknown. R1500 LITE also requires its
current-session hardware and firmware values to match the reviewed scope. S700 V2.0
does not report or require those versions; its output checks require exact identity
and fresh compatible status with baseline bit `0x08` set and no unknown bits.

### Evidence and known limits

Both reports come from community contributors. They are not tests of the current
version of this integration and do not qualify any hardware.

**AP R1500 LITE ([#248](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/248)).**
One station with hardware `0.1` and firmware `0.6`, an ESPHome proxy, and a locally
modified earlier version of the integration.

- The station reported AC and DC turning off and on.
- The physical effect was seen only indirectly, for AC off: the proxy powered by the
  station lost power.
- After a power cycle, the station went silent for about 20 seconds after settings
  changes and after one DC command, until the integration reconnected.
- One AC-off action succeeded in Home Assistant, but AC stayed on. The same action
  worked after reconnecting.
- The cause of the silence and the lost command is unknown.

**AP S700 V2.0 ([#608](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/608)).**
One station, a local Bluetooth adapter, and a different client.

- The contributor saw AC and DC turn on and off at 50 Hz with no load.
- The firmware version is unknown. "AP-SS-007" is a model number on the product
  label, not a version reported over Bluetooth.
- The station sent telemetry without being asked. Its messages use the same XOR
  checksum as the R600, which corrects the first description in the report, but the
  flags have different positions. R600 commands cannot be reused.
- The current S700 V2.0 profile provides passive telemetry and separate AC/DC
  opt-ins. It sends no status requests. An output requires exact identity and fresh
  status with baseline bit `0x08` set and no unknown bits. Firmware is unavailable,
  and proxy behavior has not been verified. This implementation uses the observed
  output contract; this version has no physical qualification.

To share your own observations, use the
[optional feedback checklist](#optional-feedback-checklist).

### Optional feedback checklist

If you already use one of these controls, you can check it once and tell us what
you saw. This is voluntary, and you can stop at any time. You do not need Git,
Python, or a HIL campaign. Your report does not qualify hardware or enable more
controls, and you can keep using the control without sending one.

This project has no physical test results for the current version of these controls
on either model. No report covers an AP R1500 LITE with a local Bluetooth adapter.
No report covers an AP S700 V2.0 with an ESPHome proxy or a connected load, or AC and
DC switching at 60 Hz on that model.
See [Evidence and known limits](#evidence-and-known-limits).

#### Before you start the check

- Follow [Before you enable a control](#before-you-enable-a-control): no critical
  loads, someone next to the station, automations paused, and Home Assistant and the
  Bluetooth equipment powered from another source.
- Choose one control, AC or DC. Leave the other output alone.
- Check that **Telemetry available** is on and that Home Assistant and the station's
  display show the same output states.
- Write down the initial state of both outputs.
- Make sure that you can switch the output with the station's own buttons.

If you cannot meet one of these conditions, do not run the check.

#### Check one control

1. In Home Assistant, switch the output to the opposite of its initial state. Send
   the action only once.
2. Watch the station and Home Assistant for up to one minute. Write down separately:
   - whether Home Assistant completed the action or showed an error;
   - whether the switch reached the requested state, and after about how many seconds;
   - what you saw on the station's display or on a connected non-critical load;
   - whether the other output changed.
3. If everything matched, switch the output back to its initial state, once, and write
   down the same details. The two actions cover both on and off.
4. Check on the station that both outputs are back in their initial state.

To check the other control, start again from the beginning. One minute is a limit for
this check, not a specification of the station. If you request a state that the
station already reports, the integration sends no command, so that is not a test.

#### When to stop

Stop sending commands from Home Assistant if:

- Home Assistant shows an error;
- the switch does not reach the requested state within one minute, or changes back;
- the station and Home Assistant show different states;
- the other output changes;
- telemetry stops, or the station disconnects or reconnects;
- anything else unexpected happens, such as a fault code.

Do not repeat the command, even if the error message suggests a retry. The first
command may still have taken effect. Use the station's buttons to restore the initial
state, and confirm it on the station's display. If you notice heat, smoke, or an
unusual smell or noise, move to safety and follow the manufacturer's instructions.

Do not restart the station, interrupt Bluetooth, or repeat the check to reproduce a
problem. A single incomplete observation is still useful.

#### What each observation shows

| Observation | What it shows | What it does not show |
|---|---|---|
| The action completed in Home Assistant | The action was accepted; a command may have been sent over Bluetooth | That the station applied it |
| The switch reached the requested state | New telemetry from the station reports that state | That your command caused it, or that the output has power |
| You saw a connected load turn on or off | The physical effect on that station, in that check | That other stations, firmware, Bluetooth routes, or loads behave the same way |

None of these is a HIL qualification. That is a separate, reviewed process for an exact
model, revision, firmware, and route.

#### Share what you saw

Post your report in one of these places:

- AP R1500 LITE: [#248](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/248)
- AP S700 V2.0: [#608](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/608)
- Another model or revision, or a separate report:
  [compatibility report form](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/new?template=compatibility_report.yml)

Copy this template. Write `unknown` instead of guessing, and do not copy versions from
this guide. An AP S700 V2.0 does not report its hardware or firmware version.

```text
Model on the label:
Hardware / firmware shown in Home Assistant:
Integration version (add the commit or local changes if it is not a release):
Home Assistant version:
Bluetooth route: local adapter / ESPHome proxy / unknown
Control checked: AC / DC
Initial state: AC on/off, DC on/off
Connected load: none / type
Station restarted shortly before the check: yes / no / unknown

First action: ON / OFF
- Home Assistant: completed / error message
- Switch reached the requested state: yes, after about __ seconds / no
- Seen on the display or load: what happened / not observed
- Other output changed: yes / no

Second action: ON / OFF / not sent
- Home Assistant: completed / error message
- Switch reached the requested state: yes, after about __ seconds / no
- Seen on the display or load: what happened / not observed
- Other output changed: yes / no

Telemetry silence, disconnect, or reconnect: none / what happened
Stopped early: no / reason
Final state, and how you restored it: Home Assistant / station buttons / not restored
```

Issues are public. The integration does not upload anything, so you decide what to
post, and the text template is enough. Remove Bluetooth addresses, serial numbers,
credentials, network names, locations, personal data, and exact times. Downloaded
diagnostics hide Bluetooth addresses and device names but include connection times.
Logs can contain the Bluetooth address. Check every file, screenshot, and photo before
you attach it.

## Confirmed actions

The opt-in `allpowers_ble.set_switch_and_confirm` and
`allpowers_ble.select_option_and_confirm` actions wait for validated telemetry
from the current GATT session. The response is per entity:
`{"outcome": "confirmed"}` after a newer matching state, or
`{"outcome": "already_satisfied"}` when fresh state already matches and no
write is needed. A successful GATT return alone never succeeds this action.

Output actions cover AC, DC, and light switches. Settings actions cover ECO,
car charger, work mode, and ECO timeout controls, subject to the same current
capability, freshness, semantic, and opt-in guards as ordinary controls. Use one
target entity per call. AC, DC, and light share one protocol group, so a second
output command is rejected while the first is pending; separate sequential
actions work after the first has been observed. Settings controls likewise
share their settings group.

| Error outcome | Meaning |
|---|---|
| `confirmation_timeout` | No matching telemetry arrived within 30 seconds for outputs or 60 seconds for settings. |
| `confirmation_contradicted` | Valid newer telemetry disagreed; the action still waited until its deadline. |
| `confirmation_disconnected` | The session ended while the command outcome was uncertain. |
| `confirmation_send_failed` | GATT submission failed after the command may have reached the station. |
| Other command errors | A guard rejected the operation before transmission. |

For all four uncertain outcomes, the command may have been applied. Check the
entity and station state before repeating it. These actions require a response
variable. Use one target entity per call. If several targets are provided, Home
Assistant can omit unavailable entities from the response without failing the
whole call; account for partial responses. With one target, an unavailable
entity causes an error, so the next automation step does not run.

Observed convergence is not proof that this command caused the state, and it
does not prove voltage at an outlet. The protocol has no command transaction ID.
The timeout values are provisional pending physical timing observations on both
the local adapter and an active ESPHome proxy.

```yaml
sequence:
  - action: allpowers_ble.set_switch_and_confirm
    target:
      entity_id: switch.replace_me_ac_output
    data:
      enabled: true
    response_variable: ac_result
  - action: allpowers_ble.set_switch_and_confirm
    target:
      entity_id: switch.replace_me_dc_output
    data:
      enabled: true
    response_variable: dc_result
```

Each call above targets one switch. The second runs only after the AC action
returns with an observed outcome.

## Conservative automation examples

Use automations that fail safe when telemetry is stale or unavailable, and avoid
autonomous control of critical loads.

### Before you copy an example

The examples use placeholder entity IDs that contain `replace_me`. Home Assistant
creates the real IDs from the station name, the language, and earlier entries in its
registry, so they differ between installations and between stations.

1. Open **Settings → Devices & services → ALLPOWERS BLE** and select your station.
2. Find **Telemetry available** among the diagnostic entities. It is disabled by
   default: open its settings, enable it, and wait for Home Assistant to reload the
   integration.
3. Open the settings of each entity in the table, copy its entity ID, and replace the
   placeholder everywhere in the example. Repeat this for each station.

| Placeholder | Entity | Enabled by default | Example |
|---|---|---|---|
| `binary_sensor.replace_me_telemetry_available` | Telemetry available | No | 1 and 2 |
| `sensor.replace_me_battery` | Battery | Yes | 2 |
| `switch.replace_me_ac_output` | AC output (the switch, not the binary sensor) | Yes, if your model offers this control | 2 |
| `input_button.replace_me_ac_request` | A button helper that you create | Not applicable | 2 |

If an entity ID is wrong or its entity is disabled, Home Assistant can still load the
automation without an error, but example 1 never notifies and example 2 never sends a
command. On experimental models, the AC switch appears only after you
[enable the control](#experimental-ac-and-dc-controls).

### What each state tells you

| What you see | What it means | What it does not mean |
|---|---|---|
| **Connected** is on | The Bluetooth connection is open. | That the station has sent valid data. |
| **Telemetry available** is on | A recent status message arrived in this connection. | That commands are allowed. |
| The AC switch is available | Telemetry is recent and the integration allows this control for your station. | That the next command will be accepted. |
| The action finishes without an error | Home Assistant finished processing the action. | That a command was sent, or that the output changed. |
| The AC switch changes to on | The station reported AC as on. | That there is power at the socket. |

Output and settings controls show a `command_readiness` attribute. Its value is
`ready` or a reason such as `confirmation_pending`, `ambiguous_state`,
`stale_telemetry`, or `unsupported_capability`. It is a point-in-time observation,
not a reservation: the station or connection can change before a command runs, and
the integration checks its guards again. The attribute is omitted while its entity
is unavailable. A state trigger without `from`, `to`, or `attribute` filters also
runs when this attribute changes. Home
Assistant skips a switch that is unavailable, and the integration sends nothing if the
output already has the requested state.

Do not retry automatically after an error or when the state does not change. Check the
station and wait for current telemetry first. See [Safety model](#safety-model).

### Example 1: notify when telemetry stops

This example only creates a notification. It never sends a command to the station.

```yaml
automation:
  - alias: allpowers_telemetry_unavailable
    triggers:
      - trigger: state
        entity_id: binary_sensor.replace_me_telemetry_available
        to: "off"
        for: "00:01:00"
    actions:
      - action: persistent_notification.create
        data:
          title: ALLPOWERS telemetry unavailable
          message: Check BLE route, proxy availability, and station power state.
```

It notifies after **Telemetry available** has been off for one minute. If telemetry
returns sooner, there is no notification. It also does not notify when the entity itself
is `unavailable`, for example because the integration is not loaded, or when the entity
is disabled.

### Example 2: turn on AC when you press a button

This example sends a command only after someone presses a button. A station that
reconnects does not turn on AC. Use it only with a non-critical load that is safe to
energize, and make sure that only people who may do so can press the button.

First create the button: open **Settings → Devices & services → Helpers**, select
**Create helper → Button**, and copy its entity ID.

```yaml
automation:
  - alias: allpowers_enable_ac_on_request
    triggers:
      - trigger: button.pressed
        target:
          entity_id: input_button.replace_me_ac_request
    conditions:
      - condition: state
        entity_id: binary_sensor.replace_me_telemetry_available
        state: "on"
      - condition: numeric_state
        entity_id: sensor.replace_me_battery
        above: 40
      - condition: state
        entity_id: switch.replace_me_ac_output
        state: "off"
    actions:
      - action: switch.turn_on
        target:
          entity_id: switch.replace_me_ac_output
```

Each press is checked once. If telemetry is not available, the battery is at 40% or
less, or the AC switch is not off, the press is discarded. It is not saved for later, so
AC does not turn on when telemetry returns. After a press, wait for the AC switch to
report the new state and check the load itself.

Any automation or script that can press the button can also start this example. Do not
press it from a trigger that reacts to the station connecting.

Always test automations manually with non-critical loads before enabling them.

## Removal and recovery

To remove the integration cleanly:

1. Disable or remove automations that reference ALLPOWERS entities.
2. Remove the ALLPOWERS BLE config entry from Home Assistant Devices and services.
3. If installed through Marketplace, uninstall ALLPOWERS BLE from Marketplace
   and restart Home Assistant.
4. If installed manually, delete `custom_components/allpowers_ble` and restart.
5. Confirm that entity and device records are gone; remove orphaned helpers if present.

If you plan to reinstall, keep a sanitized diagnostics export before removal so
route and model-detection history can be compared after recovery.

## Communication contract and IoT class

The manifest declares `iot_class: local_polling` because normal operation for
active-poll profiles depends on periodic local status requests while still
consuming push notifications. AP S700 V2.0 is a passive exception: it relies on
spontaneous FFF1 status notifications and receives no status-request writes.

- Polling path: active-poll profiles send a status-request frame every configured
  `status_interval`; S700 V2.0 does not.
- Push path: status and settings notifications can arrive at any time and update
   entity state without waiting for the next request.
- Recovery path: watchdog and reconnect traffic exists only to recover transport
   health, not to increase normal polling cadence.

The rationale and evidence baseline for this classification is tracked in issue
#55 and architecture decision 0003.

Every periodic operation has an explicit trigger and lower bound:

| Periodic operation | Trigger | Default | Lower bound |
|---|---|---:|---:|
| Status request | Connected session and no request in interval | 20 s | 10 s |
| Settings keepalive (optional) | Enabled and no keepalive in interval (plus one initial send after fresh settings) | 540 s | 60 s |
| Reconnect backoff retry | Connection failure or disconnect | 1 s initial, capped at 60 s | 0 s jitter floor, 5 s configurable cap minimum |
| Telemetry watchdog reconnect | No fresh status telemetry in watchdog window | 45 s | Must be greater than stale timeout |
| Transport watchdog reconnect | No BLE packet in watchdog window | 45 s | Must be greater than stale timeout |

Aggressive intervals can overload local adapters or Bluetooth Proxy connection
capacity, especially with multiple devices. Keep defaults unless you have a
measured reason to tune them.

## Runtime options

User-configurable defaults remain conservative. The internal confirmation
windows below are provisional until measured on physical hardware.

| Option | Default | Valid range / behavior |
|---|---:|---|
| Status request interval | 20 s | 10–120 s |
| Telemetry stale timeout | 30 s | 15–300 s |
| Telemetry and transport watchdog timeout | 45 s | 25–600 s |
| Maximum reconnect delay | 60 s | 5–300 s |
| Settings stale timeout | 600 s | 60–3600 s |
| Output command confirmation | 30 s | Internal, provisional; separate from status freshness |
| Settings/keepalive confirmation | 60 s | Internal, provisional; separate from settings freshness |
| Settings keepalive | Off | Hidden for telemetry-only `AP S*` profiles unless already enabled. On an unidentified candidate it never sends settings writes, but may request status or renew the connection. See [Settings keepalive](#settings-keepalive). |
| Settings keepalive interval | 540 s | 60–540 s; must be less than settings stale timeout while enabled. Not offered on telemetry-only `AP S*` profiles; their disabled-by-default interval number entity has no effect. |
| Car charger control | Off | Experimental; not offered for telemetry-only `AP S*` models |
| Experimental AC output control | Off | Shown only for an [eligible station](#experimental-ac-and-dc-controls); requires accepting the risks |
| Experimental DC output control | Off | Same conditions, independent of AC |

The strict ordering is `status_interval < stale_timeout < watchdog_timeout`.
When settings keepalive is enabled, `settings_keepalive_interval` must be less
than `settings_stale_timeout`. Each timing range applies even when keepalive is
disabled.

Options are applied live, including changes saved during initialization, without
restarting the Bluetooth client. A full integration reload is not required.

### Settings keepalive

Three kinds of traffic are easy to confuse:

| Traffic | What it sends | When |
|---|---|---|
| Status polling | A status request; it does not change settings | Every status request interval, on stations that use polling. Not affected by the keepalive option. |
| Automatic settings keepalive | A settings write that repeats the station's current settings | Only while the option is on: once after fresh settings arrive on each Bluetooth connection, then whenever the interval passes without a settings write |
| **Send settings keepalive** button | The same write, once | Only when you press it, even if the automatic option is off. The button entity is disabled by default. |

Both keepalive writes require a supported profile (R600 or VOLIX P1800, hardware
`0.3`) and fresh settings from the current Bluetooth session. They are blocked while
another settings change is awaiting confirmation. The option can appear for other
stations, such as AP R1500 LITE or AP S700 V2.0, but never sends settings writes on
profiles without that write support. If the model or write authorization is
unconfirmed, automatic maintenance may request status. If settings remain missing or
unsafe at the configured interval, it may renew the Bluetooth connection. This can
happen on an unidentified candidate; the automatic option can also cause recovery
traffic.

If an R600 keepalive write is not followed by a fresh settings notification, the
integration renews the Bluetooth session at the next keepalive interval. The next
session must provide fresh settings before another write. On a supported profile, the
initial keepalive write is sent once after fresh settings arrive on each Bluetooth
connection.

Consider the automatic option only if ECO, work mode, or ECO shutdown time controls
become unavailable because settings data goes stale. It may help keep that data
fresh, but this is not guaranteed.

> **Before you enable it:** depending on model, firmware, and conditions, the station
> may beep, stay awake or change its auto-off behavior, and use more battery. These
> effects are possible, not confirmed for every station. Enabling keepalive is not
> guaranteed to prevent shutdown, and disabling it does not guarantee silence,
> standby, or lower battery use.

To turn it on or off:

1. Open **Settings → Devices & services → ALLPOWERS BLE** and select **Configure**
   for your station.
2. Expand **Advanced timing**.
3. Select or clear **Enable settings keepalive** and submit.

The change applies without a restart. Turning it off stops automatic writes that have
not been sent yet; it cannot undo one already sent. Connection-loss Repairs work the
same way whether keepalive is on or off.

## Reconfigure entry data

Use **Settings -> Devices & services -> ALLPOWERS BLE -> Reconfigure** when you
need to update entry-level setup data without removing the integration entry.

Unsuccessful startup shuts down the BLE client before handing the failure back
to Core, including unexpected errors and cancellation. Partially initialized
platforms are unloaded and failed runtime data is removed before a retry.
If partial-platform cleanup fails, further setup attempts are blocked for that
entry until Home Assistant restarts; an integration reload is not sufficient.

- Supported reconfigure fields: Bluetooth address and display name.
- Changing the address requires an explicit physical-device choice:
  - **Same physical device:** migrate registry identities while preserving entity
    IDs, the device ID, names, areas, and other user customizations. After the first
    address change, a stable opaque registry identity is independent of Bluetooth.
  - **Replacement device:** remove the entity and device records owned by this
    entry and create fresh identities. Automations and dashboards are not
    transferred automatically. Returning to a previously used address does not
    restore the replaced device's customizations or default entity IDs. New
    default entity IDs include a persistent generation prefix; existing migrated
    or customized IDs are not renamed.
- If a replacement fails before touching the source registries, returning to the
  registered source address with **Same physical device** cancels the pending
  replacement and preserves the original records and references.
- A pending transition can be recovered at its current target address: choose
  **Same physical device** to retry migration or **Replacement device** to discard
  this entry's old records. Already migrated records are recognized on retry.
- Physical identity cannot be verified by the BLE protocol; choose the relationship
  yourself. Registry transitions occur only after valid startup telemetry and
  never modify records belonging to other config entries. Registry collisions
  reject conflicting same-device migration before it starts. If an unexpected
  registry update fails mid-migration, the pending transition remains retryable;
  no source records are deleted by same-device migration.
- Reconfigure validates the candidate over GATT before applying changes. Active
  profiles request status; known passive devices wait for pushed status.
- A known passive station keeps passive status acquisition across Home Assistant
  restarts and same-address Reconfigure. Choosing **Same physical device** carries
  the hint to its new address; **Replacement device** does not carry it to the
  replacement.
- The hint only suppresses status requests. It does not establish model identity
  or enable writes.
- If Core reports `FAILED_UNLOAD`, restart Home Assistant rather than reloading.
  Reconfiguration is blocked and saved options remain pending until restart.
  Output and settings writes, including keepalive, stop when unloading starts;
  status polling and telemetry may continue until restart.
  Repairs and diagnostics expose the requirement; registry identities are kept.
  During `UNLOAD_IN_PROGRESS`, updates also stay pending and reconfiguration is
  blocked. Core cleanup failures are reported even after listeners are removed;
  deleting the entry removes its persistent unload Repair.
  See [unload recovery](troubleshooting.md#integration-unload-failed).
- Duplicate targets are rejected to preserve one-entry-per-device behavior.
- If you cancel the flow, no entry data is changed.
- Changed setup data triggers one reload; unchanged reconfiguration does not.
  An unchanged reconfiguration retries setup immediately when the entry is in
  `SETUP_RETRY` or `SETUP_ERROR`, but does not start an explicitly unloaded entry.
- Setup reconciles data changes received during initialization. If the obsolete
  Bluetooth client times out, the new configuration is initialized in the same
  setup attempt instead of waiting for Home Assistant's retry timer.

Use **Options** for runtime tuning (`status_interval`, watchdog and keepalive
settings). Do not use reconfigure for those option values.

## Languages

Translations other than English and Spanish are machine-assisted community
translations and may contain errors; missing texts are shown in English.
Corrections from native speakers are welcome: edit only the corresponding
`custom_components/allpowers_ble/translations/<language>.json` file and open a
pull request (see [Contributing](../CONTRIBUTING.md#translations)).

## Diagnostics and logging

Download diagnostics from the integration or device page in Home Assistant. The
payload includes:

- connection attempts, successful connections, disconnects, and reconnects;
- notification, valid-packet, parser-discard, protocol-error, write-error, and watchdog counters
   (total, telemetry, and transport);
- last connection, disconnection, packet, and error information;
- current cached protocol state and freshness metadata;
- active options and model-support classification.

The [runtime summary](troubleshooting.md#reading-the-runtime-diagnostics)
reports the effective route, session, telemetry freshness and recovery state.
Validated public model, profile and category values remain visible even when
they overlap a redacted name.

Bluetooth identifiers are redacted recursively across structured fields and
nested strings. Device-provided names and user entry names are replaced with a
stable redaction marker in diagnostics payloads. The `last_error` field keeps an
error category with sanitized detail and is reported in diagnostics payloads.
No cloud credentials exist.

For temporary debug logging:

```yaml
logger:
  logs:
    custom_components.allpowers_ble: debug
    bleak_retry_connector: debug
```

Remove verbose logging after collecting the relevant failure because Bluetooth
logs can be large. See [Troubleshooting](troubleshooting.md).

## Home Assistant Repairs

The integration creates Repairs only for persistent actionable conditions and
dismisses them automatically on recovery:

- `persistent_no_route` after repeated no-route failures.
- `repeated_watchdog_resets` after repeated watchdog reconnects.
- `invalid_migrated_options` when legacy options cannot be migrated safely.

Transient reconnects do not create Repairs.

## Further documentation

- [Compatibility matrix](compatibility.md) and [HIL qualification runbook](hil-qualification.md).
- [Troubleshooting](troubleshooting.md).
- [Protocol](protocol.md) and [architecture](architecture/README.md), including the system diagram and trust boundaries.
- [Development workflow](development.md), [quality strategy](quality.md), and [roadmap](roadmap.md).
- [Contributing](../CONTRIBUTING.md), [security policy](../SECURITY.md), and [MIT license](../LICENSE).
