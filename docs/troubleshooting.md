# Troubleshooting

## Device is discovered but setup says it is not connectable

The advertisement reached Home Assistant through a passive route, but no route can
open a GATT connection.

- Enable `bluetooth_proxy.active: true` on at least one ESPHome proxy.
- Confirm the local adapter is supported and not blocked.
- Move the device closer to a connectable proxy.
- Check that another application is not holding the device connection.

## No devices found

- Power on the station and open its Bluetooth function if the model requires it.
- Request setup while the device is advertising.
- Confirm Home Assistant sees the proxy or local adapter under Bluetooth diagnostics.
- Avoid relying only on a proxy that is isolated by VLAN or firewall rules.
- Restart the station's Bluetooth function before restarting all of Home Assistant.

## Device address or display name changed

Do not remove and recreate the entry unless recovery requires it.

- Use **Settings -> Devices & services -> ALLPOWERS BLE -> Reconfigure**.
- Reconfigure is for mutable entry data only: Bluetooth address and display name.
- The flow validates the candidate over GATT before applying changes. Known
  passive devices wait for pushed status and receive no status-request frame.
- If the selected address is already owned by another entry, the change is rejected.

Use **Options** only for runtime timing and keepalive values.

## An active station was announced as S700 V2.0

If the integration observed a supported S700 V2.0 advertisement, it keeps that
address in passive status mode across restarts. An active station with an
incorrect S700 advertisement therefore receives no status requests until it
advertises its correct model name. Keep the station advertising and wait for the
correct name to appear, then reload the integration so it can apply the corrected
identity. Editing the display label does not clear the hint. The passive hint does
not grant write authority.

## Setup times out after connecting

The GATT connection opened, but no checksum-valid status frame arrived.

Possible causes:

- unsupported protocol revision;
- weak or unstable link;
- another client connected to the station;
- notification subscription failure;
- a device that exposes FFF0/FFF1/FFF2 for a different payload format.

Collect debug logs and sanitized diagnostics. Do not bypass the active probe: it is
the barrier that prevents a false-positive device from receiving control frames.

Every unsuccessful startup after client initialization explicitly shuts down the
coordinator/client and releases the advertisement subscription before returning
to Core. This includes startup/readiness errors, option reconciliation failures,
registry transition errors, platform initialization failures, and cancellation.
Connection, maintenance, and refresh tasks are stopped; the BLE connection is
released. Partially initialized platforms are unloaded, failed runtime data is
removed, and Core processes the remaining entry unload callbacks.

If partial-platform cleanup fails, the error is reported rather than treated as
successful setup; restart Home Assistant as instructed in Repairs. A per-entry
block in the running Home Assistant instance prevents further setup, reload, or
retry from creating another BLE client or initializing platforms, even if Core
reports the recoverable `SETUP_ERROR` or `SETUP_RETRY` state. Reconfiguration is
also blocked. Reloading the integration does not clear this condition or its
persistent Repair. A genuinely fresh Home Assistant instance has no such block;
the Repair clears only after successful startup there, or entry removal.
Same-device registry records are not deleted by setup cleanup.

## Integration unload failed

Home Assistant puts an entry in the non-recoverable `FAILED_UNLOAD` state if
platform unloading returns `False` or platform/coordinator unloading raises an
exception. Resetting a reload flag cannot recover this Core state.
Core's own post-unload callbacks can also fail after the integration reports a
successful unload; the final-state observer reports that failure in Repairs too.

- Restart Home Assistant, not just the integration. Do not remove and recreate the
  entry: a restart retains registry IDs, user customizations, and references.
- Until restart, the integration suppresses update-triggered reloads, does not
  apply options to the partially unloaded runtime, and rejects reconfiguration
  without changing the entry. Options saved during this state remain pending.
- Write authority is revoked as soon as unloading starts. Output controls,
  settings changes, manual and automatic keepalive writes, and HIL writes stop
  for that runtime even if Core retains its entities. Status polling and
  telemetry may continue; saved options take effect after restart.
- These protections also apply while `UNLOAD_IN_PROGRESS`: concurrent configuration
  and options updates remain pending without touching the unloading client or
  scheduling an additional reload. Reconfiguration is rejected until unloading
  finishes.
- A persistent error in **Settings -> System -> Repairs** explains the restart
  requirement. It is not an automatic repair and clears only after a successful
  new setup; fresh telemetry alone does not dismiss it.
  If the entry is deleted, its persistent unload Repair is removed as well.
- Diagnostics include `entry.state` and `entry.restart_required`. Check the unload
  error in the Home Assistant logs if the problem repeats.

The runtime and registrations retained by Core after a failed unload are not
treated as a cleanly unloaded integration. No second BLE client is started.

## Entities become unavailable while Connected remains on

This is expected when the socket remains open but telemetry or settings have
expired. The distinction prevents stale values from being treated as live.

- Check RSSI and proxy placement.
- Review protocol-error and watchdog counters.
- Use **Refresh status** once.
- Use **Reconnect** if the station stopped responding.
- Do not increase timeouts until the link problem is understood.

## Output control is unavailable

AC, DC, and light writes require a fresh status snapshot. Wait for telemetry or use
**Refresh status**. A write is intentionally rejected after reconnect until the new
session has supplied state.

Ordinary entity actions report that the write was submitted. Automations that
need a bounded wait for validated state can use the
[confirmed actions](user-guide.md#confirmed-actions). A timeout, disconnect, or
send failure may mean the station applied the command; inspect its current state
before retrying.

## ECO or work-mode control is unavailable

Settings controls require a fresh settings notification, which may be less frequent
than status. Keepalive is off by default. Use the disabled-by-default **Send settings
keepalive** button only after a valid settings snapshot exists. The button sends a
settings write; read [Settings keepalive](user-guide.md#settings-keepalive) before
using it or enabling the automatic option.

## Car charger switch is unavailable

The control is experimental and disabled by default. Enable it in the integration
options only for hardware on which the bit has been verified. The entity also
requires fresh settings.

## Frequent reconnects

- Improve BLE signal and reduce radio obstruction.
- Ensure only one controller is actively connected to the station.
- Check whether the proxy is rebooting or roaming between network paths.
- Keep the status interval at or above 10 seconds.
- Keep `stale_timeout` above the status interval and the watchdog above both.
- Review `last_error`, `parser_discards`, `protocol_errors`, `write_errors`, `watchdog_resets`,
  `telemetry_watchdog_resets`, and `transport_watchdog_resets` in diagnostics.
  Counters in `snapshot.statistics` accumulate for the lifetime of the integration
  client. They survive BLE reconnects and reset when an entry reload or Home
  Assistant restart creates a new client.

### Reading the runtime diagnostics

| Field | Meaning and scope |
| --- | --- |
| `runtime.available` | Whether the entry has an integration client to sample. An unloaded entry can report entry details without runtime data. |
| `runtime.sampled_monotonic` | Same-process monotonic reference in seconds for the sample and the timestamps in `snapshot`. It has no wall-clock meaning. |
| `runtime.session` | Active GATT generation within this client, logical connection state, live transport state, and `status_notifications_in_session`. The notification count starts at zero for each new generation and is unavailable without an active generation. |
| `runtime.route` | `verified` for an attributed live connection, `unverified` when the live transport lacks verified current-session evidence, or `none` without a live transport. The observed route, backend and evidence category describe the effective connection when available. Requested or discovered candidates and adapter/proxy identifiers are omitted. |
| `runtime.telemetry.status` and `runtime.telemetry.settings` | `current_session_fresh` or `current_session_stale` according to the stream's timeout, `historical` for a cached value without a live current-session timestamp, or `absent` when there is no value. `age_s` is measured from the sample time, rounded to one decimal place, or null when the age is unknown. |
| `runtime.command_readiness` | Eight point-in-time control assessments. Each entry has `ready: true` or `false`; `reason` is null when ready and otherwise contains an existing rejection reason. A ready snapshot means the matching group currently passes command guards; it is not a reservation, and later changes can still cause rejection. |
| `runtime.pending_operation` | Whether a control transaction is awaiting an outcome, or a timed-out/failed same-session write is blocked until newer valid telemetry arrives. A disconnected session is not write-ready regardless of this field. |
| `runtime.recovery` | Whether bounded recovery is in progress or has stopped with a terminal failure, whether transport release is being retried, whether a transport remains owned after its session ended (`transport_retained`), whether the live session completed its functional health check, and how many functional recoveries this client completed. `transport_retained` also covers a stalled release before retry begins; `transport_release_pending` reports retries only. The count survives reconnects and resets with a new client. |

These are observations at download time. Cached status and settings describe
reported telemetry and do not establish write authorization or physical success.
Free-text model-support evidence and reasons still undergo name redaction.
When the terminal runtime reason is also the last error, the download reports
the generic `RuntimeError` category without the internal detail.

## Home Assistant Repairs

The integration creates low-noise Home Assistant Repairs only for persistent,
actionable conditions and dismisses them automatically after recovery:

- `unexpected_runtime_task_failure`: created when required connection or
  maintenance work fails repeatedly, or a BLE transport remains connected after
  cleanup. Uncertain release retries keep the original transport reserved, so
  the integration does not connect through another route until cleanup succeeds.
  Writes remain unavailable. Reload the entry to retry; if Home
  Assistant cannot unload it, restart Home Assistant. The Repair remains through
  failed setup/reload attempts and clears only after a complete status-poll and
  maintenance cycle succeeds, or after the entry is removed. Repeated failure
  details are logged by task and exception type; inspect sanitized diagnostics.
  This Repair is intentionally not fixable from the Repairs UI: dismissing it
  must not imply that reload or functional recovery happened. If the Home
  Assistant issue registry cannot create or update it, the integration logs that
  failure; a visible Repair cannot be guaranteed while the registry is unavailable.
  Functional recovery evidence requires a successful status write, validated
  current-session status observed after the poll is armed, and a completed
  maintenance cycle. Passive S700 telemetry instead requires fresh valid status
  across successive maintenance cycles; it does not imply a request/response.
  The protocol has no transaction ID, so an active-profile status cannot be
  proven to be causally associated with its poll.
- `persistent_no_route`: created after three consecutive completed connection
  attempts fail because there is no connectable Bluetooth route. Successful
  connection setup or a completed failure for another reason clears this warning.
- `repeated_watchdog_resets`: created only after repeated watchdog reconnects
  and dismissed once telemetry is fresh again.
- `invalid_migrated_options`: created when a legacy entry cannot be migrated due
  to invalid option relationships and dismissed after successful migration.
- `failed_unload`: created immediately after unsuccessful platform/coordinator
  unloading or Core post-unload cleanup, requires a Home Assistant restart, and
  is dismissed after successful new setup or entry deletion.
  See [Integration unload failed](#integration-unload-failed).

These Repairs provide guidance. Home Assistant's Ignore action hides the
current issue without fixing it. Successful recovery or entry cleanup clears
the relevant issue. If a route or watchdog issue is deleted while the fault
persists, a new completed no-route failure or watchdog reset can recreate it
once its threshold is met. Advertisements and ordinary state updates alone
cannot recreate it. Normal transient reconnects do not create Repairs.

## Proxy lost during a connected session

If Home Assistant loses the ESPHome proxy that carries the active session, the
integration retries an uncertain transport release with bounded exponential
backoff. It keeps the original address reserved and does not open a second BLE
transport while release is uncertain. Check that the proxy is online and
connected to Home Assistant. If the proxy does not return, or its entry is
reloaded while cleanup remains uncertain, recovery cannot safely move to another
proxy; a Home Assistant restart may be needed.

If the proxy is lost during device setup or Reconfigure, the probe keeps the
address reserved until release is confirmed. Restore the proxy and retry the
flow; the next probe or runtime connection makes one bounded cleanup attempt
using the original link evidence. If it remains blocked, restart Home Assistant
to clear the retained lease.

## Aggressive timing causes proxy instability

Very small status or keepalive intervals can saturate the local adapter or an
ESPHome Bluetooth Proxy when multiple devices compete for active BLE sessions.

- Keep `status_interval` at 20 seconds unless you have measured need.
- Keep settings keepalive disabled unless settings freshness is required.
- Increase intervals before increasing watchdog timeout.
- Prefer one stable connectable route over many marginal proxies.

## Enabling logs

```yaml
logger:
  logs:
    custom_components.allpowers_ble: debug
    bleak_retry_connector: debug
```

Reproduce one failure, download diagnostics, then disable debug logging.
Diagnostics already redact Bluetooth identifiers and device names recursively,
including nested strings and sanitized `last_error` details. Still review raw
debug logs for personal data before sharing.

<a id="hacs-installs-the-integration-but-it-does-not-appear"></a>

## Installed integration does not appear in Home Assistant

- Confirm Home Assistant meets the minimum version in `hacs.json`.
- On Home Assistant 2026.11+, Marketplace is available to administrators and
  does not load in recovery mode. Accept its community-content warning on first
  use, then check Marketplace for installation errors or a restart repair under
  **Settings → System → Repairs**. If you closed the setup flow, add the
  integration under **Settings → Devices & services**.
- If upgrading an existing HACS installation, Home Assistant migrates installed
  content to Marketplace on first startup after upgrading to 2026.11 or later.
  See the [installation guide](user-guide.md#installation) for details.
- Confirm `config/custom_components/allpowers_ble/manifest.json` exists.
- For a release asset, verify `manifest.json` is at the ZIP root rather than nested
  under another `custom_components/allpowers_ble` directory.
- Check Home Assistant startup logs for manifest or import errors.
