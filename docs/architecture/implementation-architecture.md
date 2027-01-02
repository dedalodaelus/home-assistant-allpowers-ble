# Implementation architecture

This document is the concise, implementation-oriented architecture summary.

## Design goals

The integration is organized around five constraints:

1. use Home Assistant's Bluetooth routing instead of direct BlueZ access;
2. keep the vendor protocol reusable outside Home Assistant;
3. reject unsafe writes when state is incomplete or stale;
4. survive proxy changes, fragmented notifications, and transient disconnects;
5. expose immutable snapshots to entities with predictable availability.

## Component view

```mermaid
flowchart TB
    subgraph HA[Home Assistant]
        CF[Config flow and active probe]
        ENT[Entity platforms]
        DIA[Diagnostics]
    REP[Repairs]
        CO[AllpowersCoordinator]
        BT[Bluetooth integration]
    end

    subgraph INT[ALLPOWERS BLE integration]
        HAADAPTER[Home Assistant adapter: client.py]
        CL[AllpowersDeviceClient: device_client/core.py]
        DEC[NotificationStreamDecoder]
        ENC[Command encoders]
        MOD[Immutable state models]
        OPT[Validated connection options]
    end

    subgraph PATH[Connectable BLE routes]
        LOCAL[Local Bluetooth adapter]
        PROXY[ESPHome Bluetooth Proxy]
    end

    CF --> BT
    CF --> HAADAPTER
    CF --> DEC
    ENT --> CO
    DIA --> CO
    REP --> CO
    CO <--> HAADAPTER
    HAADAPTER -->|device, route, and lifecycle callbacks| CL
    HAADAPTER --> BT
    BT --> LOCAL
    BT --> PROXY
    CL --> DEC
    CL --> ENC
    DEC --> MOD
    ENC --> MOD
    OPT --> CL
```

## Package layout and dependency direction

```text
custom_components/allpowers_ble/
├── client.py                       # Home Assistant adapter and compatibility API
├── device_client/
│   ├── __init__.py                 # intentionally minimal
│   ├── core.py                     # sole live connection/state owner
│   ├── api.py, commands.py
│   ├── connection.py, gatt.py, notifications.py, probe.py
│   ├── identity.py, maintenance.py, session.py, supervision.py, transactions.py
│   ├── constants.py, model_profiles.py, model_support.py, models.py, observer.py, options.py
│   ├── setup.py, utils.py
│   ├── transport_release.py         # exclusive cleanup decisions and retry state
│   └── decisions/
│       ├── __init__.py              # intentionally minimal
│       ├── identity.py, maintenance.py, session.py, transactions.py
├── hil/
│   ├── __init__.py                 # intentionally minimal HA HIL package
│   ├── core.py, client.py            # HA-independent HIL capture and observer
│   ├── capabilities.py, probe.py
│   └── trace.py, write.py            # Home Assistant adapters
├── protocol/
└── Home Assistant integration modules, including route_attribution.py
```

Home Assistant-facing modules call into `device_client/`; that package depends
on its sibling modules and `protocol/`, plus Bleak and the Python standard
library. No `device_client` module imports an integration-root module. The
package can therefore move with `protocol/` into a standalone distribution
without changing its runtime dependency direction. `route_attribution.py`,
config entries, lifecycle, and entities stay in the integration adapter;
Home Assistant HIL authorization and observation live in the separate `hil/`
subpackage.

## Module responsibilities

| Module | Responsibility |
|---|---|
| `protocol/models.py` | Immutable decoded protocol values and enums. |
| `protocol/codec.py` | Frame validation, stream recovery, decoding, encoding, and safe settings mutation. |
| `client.py` | Home Assistant adapter. Resolves fresh `BLEDevice` instances and connected routes, supplies connector and lifecycle callbacks, provides the HIL candidate-policy lookup, and revokes entry-scoped HIL grants. It owns no BLE session state. |
| `device_client/core.py` | Sole owner of the active Bleak client, operation lock, session generation, transactions, tasks, and serialized GATT operations. Injected callbacks provide device discovery, route attribution, connector behavior, candidate policy, and grant cleanup. |
| `device_client/api.py`, `device_client/commands.py` | Public runtime operations and serialized output, settings, and keepalive commands operating on the single core owner. |
| `device_client/confirmation.py` | HA-independent one-shot listeners that wait outside the operation lock for the transaction owner to report a final telemetry, timeout, write, or session outcome. |
| `device_client/connection.py`, `device_client/notifications.py`, `device_client/maintenance.py`, `device_client/supervision.py`, `device_client/reconnect.py`, `device_client/transactions.py`, `device_client/session.py`, `device_client/identity.py` | Runtime connection, notification, maintenance, supervision, route-triggered retry, transaction, session, and identity operations. Each receives the core owner explicitly; none creates a second transport or lock. |
| `device_client/probe.py`, `device_client/gatt.py` | Read-only device probe and GATT topology validation using injected device, route, connector, and observer functions. |
| `device_client/models.py`, `device_client/options.py`, `device_client/model_support.py`, `device_client/model_profiles.py`, `device_client/constants.py` | HA-independent snapshots, counters, route values, domain errors, probe results, connection options, model policy and profile data, and runtime constants. |
| `device_client/decisions/transactions.py`, `device_client/decisions/session.py`, `device_client/decisions/identity.py`, `device_client/decisions/maintenance.py` | Pure typed decisions for confirmation, freshness, identity persistence, watchdog classification, and keepalive recovery. They own no transport state, callbacks, or side effects; monotonic deadline values are passed as data. |
| `device_client/observer.py`, `device_client/setup.py`, `device_client/utils.py` | Optional observer protocol, bounded setup deadline and session callback checks, and small runtime utilities. |
| `device_client/transport_release.py` | Frozen first-attempt link evidence, pure release decisions, and serialized retries while an uncertain transport remains exclusively reserved. |
| `hil/core.py`, `hil/client.py` | Home Assistant-independent bounded capture state, TX classification, and value-only observer formatting. These modules depend only on the standard library and the protocol/device-client value APIs. |
| `hil/capabilities.py`, `hil/probe.py`, `hil/trace.py`, `hil/write.py` | Home Assistant HIL capability endpoint, config-flow probe capture, WebSocket trace lifecycle, and experimental-write grants. The single BLE session owner remains in `device_client/core.py`. |
| `coordinator.py` | Push bridge from the BLE client to CoordinatorEntity consumers. |
| `config_flow.py` | Bluetooth setup, active protocol probe, duplicate prevention, and options flow. |
| `_config_flow/discovery.py`, `_config_flow/reconfigure.py` | Discovery matching/display helpers and the reconfiguration flow. |
| `entity.py` | Device metadata and freshness-based availability classes. |
| Platform modules | Home Assistant entities and service error translation. |
| `diagnostics.py` | Redacted entry/device diagnostics. |
| `repairs.py` | Entry-scoped Repairs with persistence thresholds, deduplication, and automatic dismissal. |

The HIL package separates reusable Python logic from Home Assistant adapters.
`hil/core.py` and `hil/client.py` contain no Home Assistant imports and use only
standard-library code plus protocol and device-client value APIs. They can move
with `protocol/` and `device_client/` into a standalone distribution. The
WebSocket, config-flow, capability, and write-grant endpoints stay in the HA
adapter modules. The device-client package does not import `hil/`; HIL observers
receive value-only snapshots through its observer protocol and never own a
connection, lock, session generation, or pending transaction state.

### Transaction boundary and future device-library seam

`AllpowersDeviceClient` in `device_client/core.py` is the only owner of the
live connection, operation
lock, active session generation, pending transaction instances, callbacks, and
serialized GATT writes. `AllpowersBLEClient` in `client.py` adapts Home
Assistant discovery and route attribution to that owner. It injects the fresh
device provider, connected-route provider, connector, timeout policy, HIL
candidate-policy provider, and entry-scoped HIL grant revoker. The core and its
operation modules contain no Home Assistant imports; they depend on Bleak, the
protocol package, sibling `device_client` modules, and plain Python types. The
pure decision in `device_client/decisions/transactions.py` owns only immutable
transaction data and pure decision functions. Confirmation accepts
a typed pending transaction plus the current generation, monotonic time,
packet version, semantic-validity result, and target-match result. Snapshot
readiness accepts connection status, a pending transaction deadline, version
barriers, snapshot availability and age, and the configured freshness bound.
The functions return typed decisions; the client applies timeout transitions,
emits observer events, and maps rejected states to HA-facing errors. They do
not acquire locks, inspect HA services, call a scanner, or write GATT.
The helper raises no HA or transport exceptions; transport errors remain owned
and translated by the integration.

`StateUnavailableError` carries the `StateRejectionReason` chosen by the
protocol/client guard; `entity.py` maps that value to an existing translation
key. Its message is diagnostic text only, and a missing or unknown reason falls
back to `command_stale_state`. Reconnect diagnostics carry the separate
`DisconnectReason` selected by maintenance or the caller through the guarded
and unguarded disconnect paths into the HIL observer. Later command work in
#388 and #389 should reuse `StateRejectionReason`; persistent no-route consumers
use the completed `ConnectionFailureOutcome` contract established for #566/#567.


The opt-in `allpowers_ble.set_switch_and_confirm` and
`allpowers_ble.select_option_and_confirm` actions use the platform entity
methods to call `DeviceClientPublicAPI.async_execute_confirmed`. That API
attaches a listener to the existing output or settings transaction. Notification,
timeout, disconnect, and write paths deliver the existing transaction's final
decision; the listener does not poll, retry, or own transaction state. The
caller waits after the serialized write releases the operation lock. Standard
entity actions retain their submission-only completion contract.

An uncertain BLE release retains its client and transport reservation. The
runtime retries cleanup with bounded exponential backoff and does not open a
replacement transport until cleanup succeeds or a `BleakError` is backed by a
link that was already down before the first release attempt. A later local
`is_connected` transition does not replace that frozen evidence. Timeouts and
other errors remain uncertain even when the flag is down; a transport still
reported connected is terminal. Shutdown keeps a single final cleanup attempt.

Temporary probes use the same release decision while keeping their own cleanup
and lease ownership. Each probe lease retains the client's first-attempt link
evidence before `disconnect()` can suspend. A pending notification-stop or
disconnect task blocks both another disconnect and any new transport. Before a
later probe or runtime acquisition, the adapter may make one bounded release
attempt using the retained evidence; it does not schedule background probe
retries. A probe trace's `disconnected` event means release was confirmed and
all cleanup tasks ended. A down local link without release proof is recorded as
unconfirmed instead.

Session identity and freshness decisions follow the same boundary. The core
continues to own the current generation, transport reference, connection state,
notification registration, and timestamps.
`device_client/decisions/session.py` compares the callback generation and
transport identity and evaluates supplied monotonic
timestamps against the existing configured freshness bounds. It does not
activate or invalidate a session, start or cancel a callback, or select a
timeout policy. This keeps the runtime initialization deadline and cleanup
ownership in `device_client/setup.py` and the core unchanged.

Model identity persistence eligibility follows the same boundary. The core
passes its stored identity, pending candidate and generation, active generation,
current-session settings freshness, passive status freshness, and hardware
revision to
`device_client/decisions/identity.py`. It evaluates candidate support and
selects whether to retain state, persist the current identity, or adopt the
pending candidate. The
client applies adoption, clears conflict state, and invokes persistence
callbacks; the helper owns none of those effects. The helper uses only
`device_client/model_support.py` and the Python standard library. The policy
module re-exports profile values from `device_client/model_profiles.py`; both
modules remain importable without the Home Assistant package.

Settings from the active GATT session can confirm an identity for any supported
profile. Profiles with passive telemetry can instead use a compatible status
frame received while that session is connected. A pending advertisement
candidate remains eligible for the next session after its original attempt has
ended, but it is adopted only after evidence from that next live session.

```mermaid
flowchart LR
    HA[HA config flow and Bluetooth routing] -->|connectable BLEDevice, route, and callbacks| ADAPTER[client.py: AllpowersBLEClient]
    ADAPTER -->|injected providers and lifecycle seams| CLIENT[device_client/core.py: AllpowersDeviceClient]
    CLIENT -->|generation, version, freshness result, target match| TX[device_client/decisions/transactions.py: pure typed decision]
    TX -->|transaction transition and event| CLIENT
    CLIENT -->|generation, transport identity, timestamps, configured age bounds| SESSION[device_client/decisions/session.py: pure identity and freshness decisions]
    SESSION -->|identity match and freshness flags| CLIENT
    CLIENT -->|stored and pending model identity, generation, freshness, hardware revision| ID[device_client/decisions/identity.py: pure persistence eligibility]
    ID -->|keep, persist current, or adopt pending| CLIENT
    CLIENT -->|session eligibility, capabilities, freshness, pending confirmation and timestamps| MAINT[device_client/decisions/maintenance.py: pure watchdog and keepalive recovery decisions]
    MAINT -->|watchdog kind, recovery action and deadlines| CLIENT
    CLIENT -->|serialized GATT and immutable snapshots| ADAPTER
    ADAPTER -->|coordinator updates| HA
```

Runtime import direction is one-way: Home Assistant-facing modules import
`device_client` modules, and the device-client package imports only its own
modules, `protocol`, Bleak, and standard-library types. Operation modules refer
to the owner only for type checking and receive its single live instance
explicitly. `route_attribution.py` stays in the HA adapter because it inspects
HA Bluetooth wrappers after connect. The package initializers stay minimal so
imports do not eagerly load the whole integration or create runtime cycles.

### Enforced dependency boundaries

`scripts/check_architecture.py` parses imports in the protected packages and
runs through `scripts/validate_repository.py`. It checks imports in every
function and conditional branch, resolves relative imports, and distinguishes
imports guarded by `TYPE_CHECKING`. Type-only imports still have to satisfy
the package's dependency contract; they are excluded only from runtime-cycle
detection. The checker reports the source line, imported module and boundary
rule, and includes the path through owned modules for indirect violations.

The enforced contracts are:

- `protocol/` depends only on the Python standard library and its own package.
  It does not import Home Assistant, BLE transports, `device_client/`,
  `hil/`, or integration modules.
- `device_client/` depends on its own package, `protocol/`, the standard
  library, Bleak and `bleak_retry_connector`. It does not import Home
  Assistant, HIL, or integration-root adapters.
- `device_client/__init__.py` may import only standard-library, protocol, and
  device-client value APIs. It cannot re-export the live client, GATT, BLE
  transport, Home Assistant, HIL, or integration-root adapters.
- `device_client/decisions/` uses standard-library code, protocol value APIs,
  sibling pure decisions and `device_client/model_support.py`. It does not
  import the live client, runtime orchestration, GATT, HIL, or Home Assistant.
  The type-only `SettingsData` protocol reference is permitted.
- The shared device-client value modules `constants.py`, `model_profiles.py`,
  `model_support.py`, `models.py`, and `observer.py` have small dependency
  contracts. `model_profiles.py` is dependency-free; `model_support.py` imports
  it and remains standard-library-only. Model and observer APIs cannot acquire
  live client or GATT dependencies transitively.
- `hil/core.py` and `hil/client.py` use standard-library code,
  `protocol/`, and the device-client `constants`, `models`, `observer`,
  and pure `model_support` APIs. They do not import the live client, GATT,
  Home Assistant, or HA-facing HIL adapters. HIL adapters may depend on these
  reusable modules, while `device_client/` never depends on HIL.
- `hil/__init__.py` may import only standard-library, protocol, reusable HIL,
  and device-client value APIs. It cannot load the live client, GATT, Home
  Assistant, or HA-facing HIL adapters during package initialization.

These rules cover the `device_client` and `hil` package initializers because
Python executes them before loading their child modules. The outer integration
`allpowers_ble/__init__.py` remains outside this protected graph because it is
the Home Assistant adapter entry point.

When every imported name in a `from package import ...` statement resolves to
an owned submodule, the graph records those submodule edges rather than a
redundant edge to their parent package. If any alias is unresolved as a
submodule (including a wildcard), the package edge is retained alongside the
resolved child edges so package re-exports cannot hide adapter dependencies.
Package self-edges remain suppressed while initializer re-export edges to
children are preserved. The device-client models contract also permits imports
from the protocol subtree, including its public package and protocol modules.

Runtime cycles are rejected within this protected graph. The existing
type-only references from device-client operation modules to
`AllpowersDeviceClient` remain valid and do not form runtime edges. This
static check covers Python import statements, not dynamic imports constructed
at runtime; the isolated core and HIL import/functional tests remain necessary
to verify those runtime paths.

The package boundary is ready to copy with `protocol/` into a separate Python
distribution when that work is approved. `client.py` remains the Home Assistant
adapter and keeps the established client-facing imports. Its route provider,
candidate-policy provider, grant revoker, and current device provider remain
injected seams; scanner ownership, config entries, lifecycle, entities, and HIL
authorization remain in Home Assistant.

The isolated core tests load the module graph under a synthetic package name,
reject any `homeassistant` import, and exercise both construction and a
fake-GATT connect, telemetry, and output-write sequence. The synthetic package
avoids executing the integration package initializer.

Maintenance helpers use the same explicit-input pattern. Watchdog
classification receives the packet, status, and connection timestamps plus the
configured timeout; it preserves transport-first priority and returns the
expired kind without reconnecting or changing statistics. After keepalive
state is unavailable, the recovery decision receives current-session
eligibility, capabilities, freshness and confirmation state, and monotonic
timestamps. It chooses no action, a status recovery poll, or session renewal;
the client still performs the poll/reconnect and schedules cooldowns. Deadline
helpers return deadlines or `None` from monotonic timestamps, configured
intervals, capability eligibility, and retry bounds. The client retains the
maintenance task, wait/cancel behavior, current model evidence, and all writes.
Isolated tests exercise these helpers without loading the integration package.

For a future library decision tracked in issue #56, the current
`device_client/` package and `protocol/` provide a
starting boundary for extracting protocol models/codecs, capability and
transaction decisions, and the single Bleak/GATT device client with its locks,
generations, and command serialization. Home Assistant must continue to
own discovery, scanner and adapter/proxy route selection, config entries,
entity/coordinator mapping, lifecycle, UI permissions, HIL grant management,
and the HIL candidate-policy registry, plus translation of library errors into
HA-facing errors. The adapter passes the selected
connectable device and verified route through injected providers; the core
does not launch a competing scanner. The seam uses typed callbacks, plain
results, and domain errors, with no HA-only exceptions crossing into the core.
This document records the current module boundary, not a separate published
package or an authorization to change BLE behavior.

## Setup sequence

```mermaid
sequenceDiagram
    participant D as ALLPOWERS device
    participant P as Adapter or proxy
    participant B as HA Bluetooth
    participant F as Config flow
    participant C as BLE client
    participant E as Entities

    D-->>P: BLE advertisement
    P-->>B: Discovery information
    B-->>F: bluetooth step
    F->>B: Resolve connectable BLEDevice
    F->>D: Connect through selected route
    F->>D: Subscribe FFF1
    F->>D: Write status request to FFF2
    D-->>F: Checksum-valid status notification
    F->>F: Create config entry
    F->>C: Start persistent client
    C->>B: Resolve current best route
    C->>D: Connect and subscribe
    C->>D: Request status
    D-->>C: Status/settings notifications
    C-->>E: Immutable coordinator snapshot
```

The config flow does not trust an advertisement alone. It establishes a temporary
connection, verifies the expected service and characteristics, and waits for a
valid decoded status response. Active profiles receive the known status request;
known passive devices wait for their pushed status without sending that request.

The reconfigure step follows the same active-probe contract before updating
mutable entry fields (Bluetooth address and display name). Model identity is
stored separately from the editable display name: only a genuinely observed BLE
family name can establish or replace it. A missing/generic advertisement or a
synthetic current-address fallback preserves identity on the same address; a
changed address never inherits the previous identity. Runtime observations are
persisted only when identity changes, including conservative downgrades for
contradictory families. Reconfigure updates the existing entry and aborts with
success, rather than creating a new entry.

Reconfigure carries an address-scoped passive acquisition hint when a known
passive device moves to a new address. The hint only suppresses status requests;
it does not establish model identity, resolve identity conflicts, or grant write
authority. Same-device changes transfer the hint. A replacement keeps the source
hint when the candidate is active or its stored passive model identity is enough
to select passive acquisition. Otherwise, a passive candidate that relies on the
hint takes the available slot. Reconfiguring a known passive identity at the same
address relies on its stored identity without creating a hint.

Only one passive address is stored. If a change back to A is itself rolled back
to B while B advertises no model name, B may be polled because the single hint can
no longer cover both addresses.

Schema 1.2 migrates a legacy display name to model identity only when it contains
a recognized family marker. Legacy storage cannot prove that such a name was not
manually edited, so the migrated value alone grants no write capability. The
client additionally requires a matching, fresh hardware-revision settings packet
from the current GATT session; cached settings from a previous connection remain
diagnostic-only until refreshed.

## Persistent connection state machine

```mermaid
stateDiagram-v2
    [*] --> Stopped
    Stopped --> Resolving: async_start
    Resolving --> Connecting: route available
    Resolving --> Backoff: no route
    Connecting --> Subscribed: GATT and notify ready
    Connecting --> Backoff: connection or GATT failure
    Subscribed --> Ready: valid status frame
    Ready --> Reconnecting: disconnect, write failure, watchdog, manual reconnect
    Subscribed --> Reconnecting: disconnect or watchdog
    Reconnecting --> Backoff: connection released
    Backoff --> Resolving: delay elapsed
    Ready --> Stopped: unload or HA stop
    Subscribed --> Stopped: unload or HA stop
    Backoff --> Stopped: unload or HA stop
```

Before each connection attempt the client asks Home Assistant for a fresh
connectable `BLEDevice`. This permits failover between local adapters and Bluetooth
proxies. Exponential backoff is capped by the configured maximum delay and adds
bounded jitter to reduce synchronized reconnect spikes across multiple devices.
Retry waits can end early when the selected connectable route becomes available or
changes. Across consecutive failed connection setups, the client enforces a
one-second minimum spacing between attempt starts. Route changes observed before
that floor are coalesced; once the floor is met, a newly observed route can trigger
an early retry. Without a route change, the complete jittered exponential fallback
is preserved, and an attempt starts only after both its fallback deadline and the
minimum floor have elapsed. Repeated advertisements selecting the same route do not
bypass this wait. A successful connection resets the failure backoff and the
unsuccessful-setup spacing floor; a healthy session's ordinary disconnect recovery
retains its separate short retry delay. This bounds integration-owned retries during
repeated route changes without imposing a physical BLE connection deadline.

## Runtime initialization deadlines and ownership

The tested Home Assistant stacks are 2026.11.3 and 2026.12.3, both with
Bleak 3.0.2, `bleak-retry-connector` 4.7.1, and `bleak-esphome` 4.0.0. Home Assistant selects
the current connectable route synchronously from its advertisement state; the
integration does not wait on a separate slot semaphore. On an ESPHome proxy,
`bleak-esphome` waits up to 2 seconds for a free connection slot. The connector
passes a 20-second connect timeout and places each backend `connect()` call,
including service-cache validation, inside its 60-second safety timeout. Before
that timeout starts, its BlueZ connected-device precheck can wait up to 8.5
seconds for BlueZ manager startup; ESPHome proxy devices skip that local lookup.
The connector can retry transient errors (up to 9 such errors), so 60 seconds is
a per-connect-call bound rather than a bound on the whole connector call. Its
post-error backoff and BlueZ disconnect/reappearance waits run outside the
per-connect-call timeout. The runtime keeps its existing continuous reconnect
loop; it has no lifetime deadline.

After the connector returns, required service and characteristic validation is
synchronous. The serialized GATT setup phase has one absolute 80-second
shared deadline:
up to 10 seconds for an existing serialized operation to finish, two 30-second
proxy operations for notification subscription and CCCD enablement, and the
existing 10-second initial status write. The deadline is checked against the
event loop's monotonic clock after awaited operations and before setup
notifications are consumed, as well as by the timeout callback. Expiration
invalidates the session, publishes the disconnected and unready snapshot, and
records the failed stage (operation lock, notification subscription, or initial
status request) once, even if a backend suppresses cancellation and its await
has not returned. This prevents late telemetry or a late backend return from
restoring session authority. The deadline requests cancellation of a stalled
local BlueZ `StartNotify`; Bleak 3.0.2's D-Bus call does not set its own timeout.
It does not guarantee that a cancellation-resistant backend call or the later
cleanup completes by the deadline, or that a physical adapter or proxy slot has
been released. The client retains transport ownership until disconnect is
confirmed.

Initial setup separately waits at most 25 seconds for a valid status frame from
the current GATT generation. The normal write helper bounds the initial status
request at 10 seconds. On an already-loaded client, the connected-state watchdog
initiates recovery after the configured `watchdog_timeout` (45 seconds by
default) if no valid status or packet arrives. These are separate readiness and
recovery contracts, not extensions of the GATT setup deadline. A readiness
timeout records `first_telemetry` only when the runtime is still connected, an
initial status-request timestamp exists, and the active session has accepted no
status notifications. A timeout after status telemetry was accepted does not by
itself establish a first-telemetry failure.

Failed-setup cleanup and normal disconnect each use the existing 10-second
write/disconnect bound. Logical session revocation is published after state is
cleared and before transport release begins. Cancellation is propagated to
Bleak or the proxy backend. The integration clears transport ownership only
after disconnect is confirmed, so a retained transport remains reserved while
consumers already see the session as ended. A locally down client after an
uncertain error remains reserved while cleanup is retried with bounded
exponential backoff. The link state is
sampled only before the first attempt; a later flag change cannot authorize
another transport. A `BleakError` confirms release only when the link was
already down at that first
sample. Timeouts and other errors remain uncertain, and a client still reported
connected remains terminal. Shutdown makes one final attempt.
A timeout or backend cancellation alone does not prove that a radio or proxy
slot was physically released. Backend behavior before `establish_connection()`
returns remains owned by the connector and selected backend. Since #596 was
closed by [PR #600](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/600),
the HA adapter reserves the normalized address synchronously before runtime
acquisition and retains that reservation while acquisition or cleanup remains
unresolved. Runtime and temporary-probe callers therefore cannot concurrently
claim that address through this adapter. The deterministic fake-GATT lifecycle
coverage is in [`test_probe_runtime_ownership.py`](../../tests/homeassistant/test_probe_runtime_ownership.py);
it proves integration behavior, not physical single-link enforcement or radio
slot release. Probe-release recovery and trace assertions are covered by the
runtime and HIL capture test suites; they likewise do not prove physical proxy
or station behavior.

## Runtime traffic contract and IoT class

AP S700 V2.0 uses passive status notifications; its runtime suppresses status
polls, refresh requests, and keepalive. It confirms identity from valid
same-session status. The integration is classified as `local_polling` because normal runtime behavior
combines periodic local status requests with asynchronous BLE notifications.
An address-scoped passive hint learned from a live model observation or
Reconfigure applies the same acquisition suppression after restart. The hint
does not participate in identity resolution or write authorization.

- Polling traffic: status requests are scheduled by `status_interval`.
- Push traffic: status/settings notifications update state whenever frames arrive.
- Recovery traffic: watchdog reconnects and reconnect backoff recover transport
  health and are separate from normal polling cadence.
- Automatic settings keepalive recovery: missing, stale, invalid, or unconfirmed
  settings may trigger a status refresh or bounded session renewal. A retry
  cooldown is anchored to the recovery attempt, independently of newer settings
  notification timestamps, while the normal keepalive deadline still applies.
  Current-session model and revision evidence is reevaluated before each write;
  confirmed read-only or incompatible profiles do not trigger keepalive recovery,
  while ordinary telemetry polling remains active.
- A successful manual or automatic settings write resets keepalive scheduling to
  its normal interval. Recovery writes and disconnects are scoped to the session
  generation that made the decision.

Evidence and rationale are documented in issue #55 and decision 0003.

| Operation | Trigger | Default | Lower bound |
|---|---|---:|---:|
| Status request loop | Connected and no request in `status_interval` | 20 s | 10 s |
| Settings keepalive loop | Enabled and due (plus one initial send with fresh settings) | 540 s | 60 s |
| Reconnect retry backoff | Connect/disconnect failure | 1 s initial, cap 60 s | 0 s jitter floor, 5 s minimum cap |
| Telemetry watchdog reconnect | No fresh status for `watchdog_timeout` | 45 s | `watchdog_timeout > stale_timeout` |
| Transport watchdog reconnect | No packet for `watchdog_timeout` | 45 s | `watchdog_timeout > stale_timeout` |

## Data freshness

A live GATT socket is not sufficient proof that telemetry is current. The client
tracks monotonic timestamps for status, settings, and the last valid packet.
Confirmation windows are separate from these snapshot freshness limits.

- Status entities and output controls require a connected session and status newer
  than `stale_timeout`.
- Settings entities and controls require a connected session and settings newer
  than `settings_stale_timeout`.
- The telemetry watchdog reconnects when no fresh status telemetry arrives
  within `watchdog_timeout`.
- The transport watchdog reconnects when no BLE packet arrives within
  `watchdog_timeout`.
- RSSI-only advertisement changes are debounced: updates publish immediately on the
  first value, when change magnitude is at least 3 dBm, or every 30 seconds as a
  maximum refresh interval.
- Freshness transitions are emitted even when no new BLE notification arrives.
- The maintenance loop reevaluates freshness after each awaited operation and
  before sleeping, using the same monotonic sample to publish expiry and
  calculate the next deadline.
- Cached data remains available to diagnostics, but cannot authorize writes after
  disconnect or expiry.
- Revision-based model write capabilities require fresh settings from the active
  GATT session; a status packet or cached settings from a prior session is not
  sufficient.
- Control platforms subscribe to coordinator updates and add newly authorized
  writable entities exactly once when revision-verified capabilities become
  available after setup.
- Capability downgrades do not remove registered entities; they transition to
  unavailable through normal availability checks.

## Command confirmation deadlines

After the GATT write returns successfully and the connection check passes, the
client starts a 30-second output confirmation window or a 60-second settings
window. Settings keepalive uses the settings window. These internal values are
provisional pending physical measurements, not user options or measured maxima.
A matching notification during the write remains provisional until successful
return. The exact deadline still accepts confirmation; a packet after it cannot
confirm, though a valid packet may establish a new base. Maintenance includes
only submitted transaction deadlines and expires them without new traffic. If
the maintenance loop is inside another serialized GATT operation, it records an
already-due timeout when that operation finishes; the deadline is unchanged.
Expiration emits one terminal event, blocks dependent writes until newer valid
group telemetry arrives, and never replays the requested target. The keepalive
interval and its session-recovery behavior do not change.

## Safe command construction

### Combined outputs

AC, DC, and light share one command byte. A command is built from the latest safe
snapshot, changing only the requested field. Each write opens a pending output
transaction tied to the active session generation, the source status version,
the runtime profile that authorized it, and a confirmation deadline.

This preserves the documented output state mapping for the verified profile. It
does not claim safe preservation of undocumented output-command semantics.

### Settings

ECO, work mode, car charger, and ECO timeout also share a settings frame. The
integration starts with the most recent raw settings flags, applies only the known
mask, and sends the complete value. Unknown bits are preserved. Settings writes
use the same pending-transaction model as output writes.

Before any write frame is built, the client enforces revision-aware model
capabilities and an explicit semantic contract for the runtime profile at the
transport boundary under the operation lock:

- output writes require `write_output_controls`;
- settings updates require `write_settings_controls`;
- settings keepalive requires `write_settings_keepalive`.

Output commands require an output contract; settings updates and keepalive
require a settings contract. Semantic validators check snapshot values, while
contract presence authorizes the validator to be used for production writes.
HIL candidates continue to use their candidate policy's own mandatory semantic
validator and do not pass through these production gates.

Entity availability remains a UI guard only. Runtime profile downgrades are
therefore enforced even for direct internal client calls.

Each output and settings control exposes the `command_readiness` state attribute
(`ready` or an existing state rejection reason). Diagnostics include one entry
for each of the eight public controls. Readiness is evaluated from one sampled
runtime instant in this precedence: revoked, disconnected, unsupported or
unauthorized capability (including missing experimental consent), stale evidence,
missing semantic contract, pending confirmation, timed-out confirmation, ambiguous
state, stale group telemetry, semantic validation, then ready. Capability evidence
and contract availability are resolved before transaction state; semantic snapshot
validation follows it. It has no side effects
and does not authorize or reserve a later write; the synchronized guards above
remain authoritative. A readiness sample may differ from a guard's rejection
when multiple causes coexist because guards retain their established order and
messages.

Telemetry readability, entity availability, command readiness, feature
authorization, HIL `runtime_ready`, and maintenance scheduling describe separate
conditions:

| Observation | What it answers |
| --- | --- |
| Telemetry readability | Is a cached status or settings value present? |
| Entity availability | Does the current UI entity's existing freshness and capability rule permit showing it? |
| Command readiness | Would one control's current group state pass the sampled write guards? |
| Feature authorization | Does the profile, evidence, and any required option permit this feature? |
| HIL `runtime_ready` | Are the candidate's session conditions ready for qualification? |
| Maintenance scheduling | When should recovery, polling, keepalive, or timeout work run? |

Output and settings readiness are group-specific; HIL `runtime_ready` remains a
session capability observation for candidates.

Confirmed snapshots and requested targets are separate. Pending targets cannot
authorize another combined output/settings write or a keepalive. Commands in a
pending group fail closed with `command_unconfirmed`, without automatic queuing.

Each client runtime also owns a one-way write-authority latch. Integration unload
and failed-setup cleanup set it before asking Core to remove platforms. The
serialized transaction boundary checks it under the operation lock before
publishing any output, settings, keepalive, or HIL transaction, so commands
already waiting for that lock are rejected too. Revocation makes write controls
unavailable and removes automatic keepalive deadlines; status requests and
telemetry continue. The latch cannot be cleared by applying options. A new
runtime after a successful reload or Home Assistant restart starts with its own
write authority.

A transaction is visible in `SENDING` before yielding to GATT. Matching, newer,
semantically safe same-session telemetry marks observed `CONFIRMED` convergence
during that await; contradictory telemetry revokes it. Only successful transport
return retires that provisional transaction. Otherwise it enters
`AWAITING_CONFIRMATION` until a matching notification arrives. Error or cancellation
clears the transaction and leaves an unknown group blocked until a newer snapshot;
cached pre-error telemetry cannot recover it. A timeout blocks until newer
telemetry arrives, except that a valid packet arriving after the deadline can
itself be the new base without confirming the expired command. Disconnect clears
session-scoped state.

Output telemetry confirms a command only while the active runtime profile is the
one that issued it and that profile's output contract accepts the status. A
profile without a contract is missing evidence, not a match. If an identity
conflict or hardware revision change removes the contract, including between a
provisional match and the GATT return, the group stays pending until valid
convergence or its existing deadline. After expiry, failure, or cancellation,
only a status accepted by the active output contract lifts the output block. HIL
candidates use their policy's own validator for confirmation. Telemetry parsing
for read-only profiles is unchanged.

Standard switch and select service completion represents submission, not physical
confirmation. Confirmed actions wait for validated convergence. Versions and
generation reject old state/session callbacks, but the protocol has no transaction
ID and matching telemetry does not establish causation. No-op commands return only
after freshness, capability, semantic, pending/unknown and session guards pass.
Explicit keepalive is not a no-op. Automatic maintenance keeps its existing
session-recovery behavior when settings are unsafe at the next keepalive interval;
the independent confirmation timeout does not move that interval. Early
initial-keepalive recovery can request status with bounded backoff;
status is never assumed to yield settings. New sessions require fresh `0x03` and
never replay a prior target. If settings remain absent, controls stay unavailable
and further session recovery is paced by that interval. No physical inactivity
cutoff prevention is guaranteed. Settings response timing and output behavior remain
subject to the [HIL checklist](../hil-qualification.md#transaction-safety-regression).

Any new safety claim must include matching protocol evidence and regression tests
before it is documented as guaranteed behavior.

## Session generation boundaries

Every connection attempt increments a session generation identifier. Notification
and disconnection callbacks capture that identifier, and callbacks from older
generations are ignored. This prevents stale callbacks from mutating state after
route failover or reconnect.

## Concurrency and ownership

One `AllpowersBLEClient` owns all tasks and one write lock for a config entry:

- connection loop;
- maintenance/status/watchdog loop;
- optional delayed command refresh;
- one active GATT client;
- one notification decoder;
- one serialized command stream.

`async_stop` cancels owned tasks, waits for them, disconnects the client, and clears
the coordinator callback. Entry unload and Home Assistant shutdown use the same
idempotent shutdown path.

## Error boundaries

- Stream recovery byte discards and malformed-frame candidates are counted
  separately by the pure decoder path.
- Expected BLE and timeout exceptions enter reconnect/backoff behavior.
- Unexpected transport exceptions are recorded, logged, and also retried at the
  outer connection boundary.
- Entity services translate safe-state and disconnected errors into
  `HomeAssistantError`.
- Initial setup raises `ConfigEntryNotReady` when a route exists but valid telemetry
  is not yet available, allowing Home Assistant to retry.
- Persistent actionable failures are surfaced through one Repair per
  config-entry and issue type, then dismissed automatically when the
  deterministic recovery condition is met.

## Persistence

Only config-entry data and options are persisted. Telemetry, protocol fragments,
pending transactions, counters, and connection state remain in memory. This avoids unnecessary
storage writes and prevents ephemeral state from being trusted after restart.

### Config-entry schema and migration baseline

The integration currently persists config entries at schema version `1.2`.

- `entry.data`
  - `address` (`str`, normalized uppercase Bluetooth MAC address)
  - `device_name` (`str`, mutable display label)
  - `device_identity` (`str`, model family established by the setup probe)
  - `device_identity_conflict` (`bool`, fail-closed identity state)
  - `passive_address` (optional uppercase address known to require pushed status;
    acquisition hint only, never model or write evidence)
  - `registry_id` (`str`, current registry namespace)
  - `previous_registry_id` and `replace_device` (temporary registry-transition
    markers, consumed after runtime readiness and successful registry transition,
    before platform forwarding completes)
  - `entity_id_prefix` (optional replacement entity namespace)
- `entry.options`
  - `status_interval` (`float`)
  - `stale_timeout` (`float`)
  - `watchdog_timeout` (`float`)
  - `reconnect_max_delay` (`float`)
  - `settings_stale_timeout` (`float`)
  - `settings_keepalive` (`bool`)
  - `settings_keepalive_interval` (`float`)
  - `enable_car_charger` (`bool`)

Migration runs through `async_migrate_entry` before setup. The current baseline
supports migration from `1.0` and `1.1` to `1.2`, separating a recognized legacy
model name from its mutable display label while preserving conservative
read-only behavior for generic names. Version `1.0` migration also normalizes
persisted options and fills any missing keys with safe defaults. Unsupported
future versions are rejected explicitly so setup fails cleanly instead of
partially initializing.

Migration does not perform network I/O, does not mutate unique IDs, and is
idempotent once an entry reaches the latest schema.

The address-change transition fields are not schema-version migration state:
they are written by the reconfigure flow. After runtime readiness, setup applies
the registry transition and consumes the markers before forwarding platforms;
a later platform-forwarding failure does not restore the markers or roll back
registry changes. Same-device migration preserves registry records and existing
user-facing entity IDs/customizations while changing internal unique IDs and
device identifiers to the new namespace. Replacement creates a new namespace,
sets the optional entity-ID prefix, and retires the prior registry records.
Entries without `registry_id` use the Bluetooth address fallback for entity and
device identifiers. See the owning
[`const.py`](../../custom_components/allpowers_ble/const.py),
[`reconfigure.py`](../../custom_components/allpowers_ble/_config_flow/reconfigure.py),
[`registry.py`](../../custom_components/allpowers_ble/registry.py),
[`entity.py`](../../custom_components/allpowers_ble/entity.py), and setup
ordering in [`__init__.py`](../../custom_components/allpowers_ble/__init__.py).


Experimental output authority is separate from production profile permissions. The reviewed per-profile policy defines a versioned scope, options persist consent independently for AC and DC, and the serialized BLE write boundary rechecks current-session HW/FW evidence, consent, fresh state, and the output semantic contract immediately before submission.
