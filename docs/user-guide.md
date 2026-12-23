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
| AP S700 V2.0 | Experimental telemetry; AC/DC opt-ins | Status is pushed spontaneously after notification subscription. The name selects the candidate profile, but output consent also requires a fresh status frame with the S700 baseline and no unknown status bits. One contributor-reported unit, unknown firmware, local-adapter route; proxy behavior is unverified. |
| AP S500 / other AP S700 revisions | Rejected | Known to use a different protocol revision or an unsupported S700 revision. |
| Generic `ALLPOWERS*` or FFF0 advertisement | Experimental read-only | Setup proceeds only after protocol validation. Telemetry is exposed, but writable controls remain disabled. |

See [Compatibility](compatibility.md) before reporting another model as
supported.

For real hardware qualification workflow, see
[HIL qualification runbook](hil-qualification.md).

## Requirements

<!-- BEGIN HA SUPPORT BASELINE (managed by scripts/sync_ha_test_deps.py) -->
- Project support baseline: Home Assistant **2026.11.3** is the exact tested release. Later releases may work but are not claimed as tested; older releases are outside declared support.
- The HACS minimum (**2026.11.3**) is an installation floor, not a compatibility guarantee for later releases.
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
for other HACS changes. Home Assistant releases below the selected support
baseline listed above are outside this project's support policy.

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

This integration assumes a trusted local Home Assistant environment:

- write commands are accepted only from Home Assistant users who can control entities;
- capability checks use an observed BLE model identity stored separately from the editable display name and entry title; placeholders and synthetic reconfigure entries cannot establish or replace it;
- legacy entries migrate only recognizable model-family names, but their history cannot prove that a family-looking display name was never edited; writes still require matching hardware-revision settings received in the current GATT session;
- a later contradictory model-family observation is persisted as a conservative downgrade rather than being forgotten across restarts;
- BLE proximity limits command reach, but nearby radio access is still part of the risk model;
- ESPHome proxies are transport relays and must be managed like trusted local infrastructure;
- there is no cloud credential boundary to rotate if local access is compromised.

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
integration options. Experimental profiles are telemetry-only and do not create
write entities until a reviewed scope is eligible and separately enabled. For
S700 V2.0, Refresh status is unavailable because its profile uses spontaneous
notifications and the integration does not send status requests to it.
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

Service completion means transport submission, not physical confirmation. Entity
state changes only from device telemetry. A matching notification establishes
observed convergence, not command causality: the protocol has no transaction ID.
Notifications received during the GATT await are tracked, but a failed or canceled
write still leaves the group blocked until a new safe snapshot is received.
Confirmation timeout also requires a new snapshot, not reuse of cached state.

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

## Conservative automation examples

Use automations that fail safe when telemetry is stale or unavailable, and avoid
autonomous control of critical loads.

Example 1: notify when telemetry drops instead of forcing output writes.

```yaml
automation:
  - alias: allpowers_telemetry_unavailable
    triggers:
      - trigger: state
        entity_id: binary_sensor.allpowers_telemetry_available
        to: "off"
        for: "00:01:00"
    actions:
      - action: persistent_notification.create
        data:
          title: ALLPOWERS telemetry unavailable
          message: Check BLE route, proxy availability, and station power state.
```

Example 2: gate a non-critical AC enable action behind explicit conditions.

```yaml
automation:
  - alias: allpowers_enable_ac_non_critical
    triggers:
      - trigger: state
        entity_id: binary_sensor.allpowers_connected
        to: "on"
    conditions:
      - condition: state
        entity_id: binary_sensor.allpowers_telemetry_available
        state: "on"
      - condition: numeric_state
        entity_id: sensor.allpowers_battery
        above: 40
    actions:
      - action: switch.turn_on
        target:
          entity_id: switch.allpowers_ac_output
```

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

Defaults are deliberately conservative and match observed R600 behavior.

| Option | Default | Valid range / behavior |
|---|---:|---|
| Status request interval | 20 s | 10–120 s |
| Telemetry stale timeout | 30 s | 15–300 s |
| Telemetry and transport watchdog timeout | 45 s | 25–600 s |
| Maximum reconnect delay | 60 s | 5–300 s |
| Settings stale timeout | 600 s | 60–3600 s |
| Settings keepalive | Off | Experimental; disabled unless explicitly enabled and not offered for telemetry-only `AP S*` models |
| Settings keepalive interval | 540 s | 60–540 s; not in the options form for telemetry-only `AP S*` models. Their disabled-by-default number entity has no effect. |
| Car charger control | Off | Experimental; not offered for telemetry-only `AP S*` models |

The strict ordering is `status_interval < stale_timeout < watchdog_timeout`.
When settings keepalive is enabled, `settings_keepalive_interval` must be less
than `settings_stale_timeout`. Each timing range applies even when keepalive is
disabled.

Options are applied live, including changes saved during initialization, without
restarting the Bluetooth client. A full integration reload is not required.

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
- Reconfigure performs an active probe before applying changes.
- If Core reports `FAILED_UNLOAD`, restart Home Assistant rather than reloading.
  Reconfiguration is blocked and saved options remain pending until restart.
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
