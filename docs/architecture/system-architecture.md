# System architecture

## 1. Purpose

ALLPOWERS BLE is a Home Assistant custom integration for selected ALLPOWERS power
stations. It discovers a station, validates that it speaks the expected BLE
protocol, maintains a local GATT session, converts protocol notifications into
Home Assistant entities, and exposes a deliberately constrained set of controls.

This document describes the as-is architecture observed on `devel` at
`fc4fe66ef9a407dcf4532030f264c831ff69d522` on 2026-12-13. The architecture
documentation target release is `0.3.1`.

## 2. Scope and non-goals

### In scope

- Home Assistant discovery, config entries, entities, diagnostics, and options.
- Home Assistant Repairs for persistent, actionable transport/configuration failures.
- Home Assistant Bluetooth routing through a local adapter or a connectable
  ESPHome Bluetooth Proxy.
- GATT session ownership, reconnection, watchdogs, and notification handling.
- Pure-Python protocol framing, incremental decoding, immutable protocol models,
  command construction, and semantic write validation.
- Model classification and per-profile capability authorization.

### Out of scope

- Vendor cloud APIs or credentials.
- Direct BlueZ ownership outside Home Assistant.
- Firmware updates, pairing management, or device authentication.
- A general-purpose standalone protocol package with independent releases.
- Safety-interlock guarantees for unattended critical loads.
- Write support for hardware revisions without device-specific evidence.

## 3. Architectural drivers

| Driver | Architectural response |
|---|---|
| BLE routes may move between adapters and proxies | Resolve a fresh connectable route before every connection attempt. |
| Automations may need observed completion without changing standard entity latency | Provide separate bounded switch/select actions that await the existing versioned transaction outcome. |
| Notifications may be fragmented, concatenated, or noisy | Use a bounded incremental stream decoder with resynchronization. |
| A connected socket can still carry stale data | Track status, settings, and packet freshness independently. |
| Several controls share command bytes | Build commands from fresh state, preserve unrelated bits, serialize writes, and observe expected state convergence where supported. |
| Product names and UUIDs overlap across revisions | Require an active GATT and protocol probe before creating an entry. |
| The protocol is reverse engineered | Keep unknown data observable and deny writes when semantics are not proved. |
| Home Assistant can host multiple stations | Give each config entry one isolated client, task set, write lock, and session generation. |
| Diagnostics may expose household identifiers | Recursively redact BLE addresses and device/user names. |

## 4. System context

```mermaid
flowchart LR
    U[Home Assistant user or automation]
    HA[Home Assistant Core]
    INT[ALLPOWERS BLE integration]
    BT[Home Assistant Bluetooth]
    LA[Local Bluetooth adapter]
    PX[Connectable ESPHome Bluetooth Proxy]
    PS[Compatible ALLPOWERS power station]

    U -->|read entities and invoke controls| HA
    HA --> INT
    INT -->|resolve connectable route| BT
    BT --> LA
    BT --> PX
    LA <-->|BLE advertisements and GATT| PS
    PX <-->|BLE advertisements and GATT| PS
    INT -->|redacted diagnostics| HA
```

There is no vendor-cloud dependency. Home Assistant is both the user-facing
control plane and the owner of Bluetooth route selection.

Standard switch and select actions finish after GATT submission. The opt-in
confirmed actions in the `actions.py` Home Assistant adapter return a per-entity
response only after the device client reports matching current-session telemetry
or a fresh no-op. Their confirmation waits do not hold the GATT operation lock;
uncertain timeout, disconnect, and post-submission failure outcomes stop the
automation with a translated error.

## 5. Trust boundaries

```mermaid
flowchart TB
    subgraph TrustedHA[Trusted Home Assistant environment]
        USER[Authorized HA user or automation]
        CORE[Home Assistant Core]
        INTEG[ALLPOWERS BLE integration]
        HBT[HA Bluetooth routing]
    end

    subgraph TrustedInfra[Trusted local infrastructure]
        PROXY[ESPHome Bluetooth Proxy]
        ADAPTER[Local BLE adapter]
    end

    subgraph Radio[BLE proximity boundary]
        DEVICE[Power station]
        NEARBY[Nearby radio participant]
    end

    USER --> CORE --> INTEG --> HBT
    HBT --> PROXY
    HBT --> ADAPTER
    PROXY <-->|BLE| DEVICE
    ADAPTER <-->|BLE| DEVICE
    NEARBY -. radio access .-> DEVICE
```

- Home Assistant authorization controls who can invoke entity services.
- Adapters and ESPHome proxies are trusted transport infrastructure.
- BLE proximity is a risk boundary, not authentication.
- The device protocol is treated as untrusted input until framing and semantics
  are validated.
- Diagnostics cross from runtime state to a user-downloadable artifact and are
  sanitized before that boundary.

## 6. Component view

```mermaid
flowchart TB
    subgraph HA[Home Assistant APIs]
        DISC[Bluetooth discovery and route resolution]
        CE[Config entry lifecycle]
        ENT[CoordinatorEntity platforms]
        DIAGAPI[Diagnostics API]
        REPAIRSAPI[Issue registry and Repairs]
    end

    subgraph INTEGRATION[custom_components/allpowers_ble]
        FLOW[config_flow.py]
        DISCOVERY[_config_flow/discovery.py]
        RECONFIGURE[_config_flow/reconfigure.py]
        SETUP[__init__.py]
        COORD[coordinator.py]
        CLIENT[client.py]
        DEVICE[device_client package]
        POLICY[device_client/model_support.py]
        PROFILES[device_client/model_profiles.py]
        OPTIONS[device_client/options.py]
        DIAG[diagnostics.py]
        REPAIRS[repairs.py]
        BASE[entity.py and platform modules]

        subgraph PROTOCOL[protocol package]
            CODEC[codec.py]
            PMODELS[models.py]
            SEM[semantics.py]
        end

        SNAP[device_client/models.py snapshots]
    end

    DISC --> FLOW
    FLOW -->|active probe| CODEC
    CE --> SETUP
    SETUP --> CLIENT
    OPTIONS --> CLIENT
    CLIENT --> DEVICE
    CLIENT --> CODEC
    DEVICE --> CODEC
    CODEC --> PMODELS
    CLIENT --> SEM
    CLIENT --> POLICY
    CLIENT --> SNAP
    SNAP --> COORD
    COORD --> BASE
    BASE --> ENT
    COORD --> DIAG
    COORD --> REPAIRS
    POLICY --> DIAG
    DIAG --> DIAGAPI
    REPAIRS --> REPAIRSAPI
```

## 7. Module responsibilities

| Path | Responsibility |
|---|---|
| `custom_components/allpowers_ble/__init__.py` | Config-entry migration, setup, platform forwarding, live option listener, and shutdown. |
| `config_flow.py` | Bluetooth setup flow, active probe, manual selection, and options UI. |
| `_config_flow/discovery.py` | Service matching and display-name helpers shared by setup and reconfiguration. |
| `_config_flow/reconfigure.py` | Reconfiguration flow and registry transition decisions. |
| `client.py` | Home Assistant Bluetooth adapter. Resolves fresh routes, injects route and lifecycle callbacks, and preserves the established client-facing API. |
| `device_client/core.py` and `device_client/` | Sole owner of the live GATT session, lock, generation, transactions, runtime tasks, and serialized operations. The package contains HA-independent models, options, capabilities, GATT helpers, observer/setup support, runtime operations, and pure decisions. |
| `coordinator.py` | Push bridge from client snapshots to Home Assistant entities; initial readiness gate. |
| `entity.py` and platform modules | Entity metadata, freshness/capability availability, values, and service-error translation. |
| `device_client/model_support.py` | Device identity, classification, feature lookup, and runtime compatibility policy. |
| `device_client/model_profiles.py` | Standard-library-only model types, evidence/profile data, and support result constants. |
| `device_client/options.py` | Home Assistant-independent defaults, types, range checks, and cross-field validation. |
| `device_client/models.py` | Immutable snapshots, connection statistics, route/policy values, and client errors. |
| `hil/core.py`, `hil/client.py` | HA-independent bounded capture state, TX classification, and value-only observer formatting; movable with `protocol/` and `device_client/`. |
| `hil/` adapters | Home Assistant capability and grant endpoints, config-flow probe capture, WebSocket trace lifecycle, and observer registration. They consume snapshots from the single device-client owner and own no BLE connection state. |
| `repairs.py` | Entry-scoped persistent/debounced Repairs for actionable no-route, repeated watchdog, and invalid-migration states. |
| `protocol/codec.py` | Frame validation, incremental stream recovery, packet decoding, command encoding, and bit-preserving mutation. |
| `protocol/models.py` | Immutable protocol values and enums. |
| `protocol/semantics.py` | Runtime-profile output and settings contracts plus checks that decide whether decoded state is safe for a write. |
| `diagnostics.py` | Structured runtime diagnostics and recursive identifier sanitization. |

## 8. Deployment view

```mermaid
flowchart LR
    subgraph HAHOST[Home Assistant host]
        CORE[Home Assistant Core]
        INTEG[ALLPOWERS BLE integration]
        LOCAL[Optional local BLE adapter]
        CORE --> INTEG
        INTEG --> LOCAL
    end

    subgraph LAN[Trusted local network]
        ESP[Optional ESPHome Bluetooth Proxy]
    end

    DEVICE[ALLPOWERS station]

    INTEG -->|HA Bluetooth route abstraction| ESP
    LOCAL <-->|BLE GATT| DEVICE
    ESP <-->|BLE GATT| DEVICE
```

The integration is route-agnostic after asking Home Assistant for a connectable
`BLEDevice`. A passive-only proxy can contribute advertisements but cannot satisfy
the active GATT requirement.

## 9. Discovery and setup flow

```mermaid
sequenceDiagram
    participant D as Power station
    participant B as HA Bluetooth
    participant F as Config flow
    participant P as Protocol decoder
    participant E as Config entry
    participant C as Persistent client

    D-->>B: Advertisement
    B-->>F: Discovery information
    F->>F: Apply name and UUID candidate policy
    F->>B: Resolve connectable route
    F->>D: Open temporary GATT connection
    F->>D: Validate FFF0, FFF1 notify, and FFF2 write
    F->>D: Subscribe and request status
    D-->>F: Notification bytes
    F->>P: Incrementally decode and validate frame
    P-->>F: Valid status packet
    F->>E: Create one entry for the BLE address
    E->>C: Start persistent runtime
    C->>B: Resolve current route again
```

An advertisement is only a candidate signal. Entry creation requires a real
connectable route, the expected GATT contract, and a checksum-valid status frame.

## 10. Runtime connection lifecycle

```mermaid
stateDiagram-v2
    [*] --> Stopped
    Stopped --> Resolving: start
    Resolving --> Connecting: connectable route found
    Resolving --> Backoff: no route
    Connecting --> Subscribed: GATT contract valid
    Connecting --> Backoff: connect or GATT failure
    Subscribed --> Ready: valid status received
    Ready --> Reconnecting: disconnect, watchdog, write failure, or manual request
    Subscribed --> Reconnecting: disconnect or watchdog
    Reconnecting --> Backoff: release session
    Backoff --> Resolving: capped delay plus jitter elapsed
    Ready --> Stopped: unload or Home Assistant stop
    Subscribed --> Stopped: unload or Home Assistant stop
    Backoff --> Stopped: unload or Home Assistant stop
```

Before each new attempt, the client resolves the current best route through Home
Assistant. Every successful GATT setup creates a new session generation. Callback
closures carry that generation, so late notifications or disconnect callbacks
from an earlier connection cannot mutate the current session.

## 11. Notification and publication flow

```mermaid
flowchart LR
    N[FFF1 notification bytes]
    D[Bounded incremental decoder]
    V[Validated protocol packet]
    S[Immutable status or settings model]
    C[Client state and versions]
    I[Immutable integration snapshot]
    CO[Push coordinator]
    E[Entities]
    X[Redacted diagnostics]

    N --> D --> V --> S --> C --> I --> CO --> E
    I --> X
    D -->|discard and protocol counters| C
```

The coordinator has no periodic Home Assistant refresh interval. The client
publishes immutable snapshots when state or freshness changes. The manifest still
uses `local_polling` because the client periodically sends an explicit local status
request; transport publication remains push-oriented.

### Freshness domains

- Status freshness controls telemetry entities and output commands.
- Settings freshness controls settings entities and settings commands.
- Last-valid-packet freshness detects a connected but silent transport.
- Cached values remain diagnostic evidence but cannot authorize commands after
  disconnect or expiry.

## 12. Safe write transaction

```mermaid
sequenceDiagram
    participant U as HA entity service
    participant C as BLE client
    participant P as Capability and semantic policy
    participant D as Power station
    participant N as Notification decoder

    U->>C: Request one control change
    C->>C: Acquire per-entry write lock
    C->>P: Check model capability
    P-->>C: Authorized or rejected
    C->>C: Require connected, fresh, semantically safe snapshot
    C->>C: Copy raw/shared state and change only known bits
    alt Requested target already matches (guarded no-op)
        C-->>U: Return without GATT submission or refresh
    else State change
        C->>C: Open transaction with session and source version
        C->>D: Submit complete command frame to FFF2
        D-->>C: GATT write returns
        C->>C: Retire provisional match or enter AWAITING_CONFIRMATION
        C->>C: Schedule delayed status-refresh task
        C-->>U: Return after submission, without waiting for convergence
        Note over C,N: Notifications may arrive independently, including while the write is pending
        C->>D: Refresh task requests status later
        D-->>N: Status or settings notification
        N-->>C: Decoded state and incremented version
        C->>C: Matching current-session telemetry may resolve the transaction
    end
```

The guarded no-op returns without a frame or refresh. For a state change, the
service call completes after the GATT write returns and the delayed refresh is
scheduled; it does not wait for refreshed telemetry or physical confirmation.
Notifications may arrive independently at any point, including before the write
returns. A matching newer notification during submission is provisional: a
successful write return retires that transaction, while absent matching telemetry
leaves it awaiting confirmation. Later matching current-session telemetry can
resolve it. Contradictory telemetry, timeout, or submission failure can block
reuse until a newer valid snapshot. Matching telemetry records observed
convergence but does not prove the command caused it. Connection/setup readiness,
telemetry freshness, and command-specific readiness remain separate runtime
conditions; the public `command_readiness` sample is advisory and does not reserve
the command. Intended physical effects remain distinct from transport and
telemetry evidence.

Snapshot freshness and command confirmation have separate limits. Confirmation
starts after a successful GATT return: 30 seconds for output commands and 60
seconds for settings and keepalive. These are provisional internal values, not
measured physical maxima. The exact deadline accepts a matching notification;
after it, a valid packet may establish a new base but cannot confirm the old
command. Maintenance schedules expiration even without traffic. Expiration
records one timeout and blocks dependent writes until valid newer group state is
available; it never replays the target. A timeout that becomes due while another
serialized GATT operation is running is recorded when that operation returns,
without moving the deadline. Settings keepalive's interval and recovery policy
remain independent.

## 13. Capability and compatibility model

```mermaid
flowchart TD
    CAND[Advertisement or service UUID candidate]
    PROBE[Active GATT and protocol probe]
    PROFILE[Model and hardware profile]
    VERIFIED[Verified capabilities]
    EXP[Experimental read-only capabilities]
    REJECT[Rejected protocol family]

    CAND --> PROBE
    PROBE --> PROFILE
    PROFILE -->|recognized R600 or VOLIX P1800 identity, hw 0.3, raw 0x03| VERIFIED
    PROFILE -->|unrecognized R600/VOLIX identity or revision, AP S, generic| EXP
    PROFILE -->|known incompatible S500 or unsupported S700 revision| REJECT
```

Capability flags are data, not scattered name checks. Only recognized R600 and
VOLIX P1800 identities with the hardware 0.3 / raw 0x03 signature share the
verified code profile and can read telemetry and use output/settings writes.
Broad discovery matching is only a candidate filter: R600 names such as `R6000`
or `AP R1500`, and VOLIX names such as `VOLIX P1800-ABCD`, may be discovered
without matching a canonical identity. Unrecognized identities and
unverified/missing hardware revisions remain telemetry-only. Persisted canonical
identity survives generic or missing advertisements, while a conflicting specific
identity blocks writes until resolved using a later identity observation and
current-session settings telemetry, or a compatible status frame from the
current connected GATT session for passive telemetry profiles. This software
classification is distinct from physical HIL qualification; see the qualification
matrix for route and control evidence.
Known incompatible families are rejected explicitly before broad name or
service-UUID matches.

## 14. Concurrency and ownership

One `AllpowersBLEClient` is created per config entry and owns:

- one active GATT client;
- one connection/retry loop;
- one maintenance, status-request, and watchdog loop;
- one incremental decoder;
- one session generation counter;
- one write lock and serialized command stream;
- zero or one pending output transaction;
- zero or one pending settings transaction;
- optional delayed refresh work;
- the callback used to publish coordinator snapshots.

Shutdown is idempotent. Owned tasks are canceled and awaited before the connection
is released and the coordinator callback is cleared.

## 15. Persistence and data lifecycle

```mermaid
flowchart TB
    subgraph Persisted[Home Assistant config entry]
        DATA[address, mutable device label, and model identity]
        OPT[validated runtime options]
    end

    subgraph Memory[Per-entry volatile runtime]
        CONN[connection and session state]
        DEC[decoder fragments]
        SNAP[status and settings snapshots]
        TX[pending command transactions]
        CNT[counters and timestamps]
    end

    Persisted -->|setup| Memory
    Memory -->|never restored as authoritative state| X[discard on restart or unload]
```

The current config-entry schema is `1.2`. Model identity is stored separately
from the mutable display label. Migration from `1.0` and `1.1` recognizes only
known family markers in legacy labels; migrated identity alone never grants
write capability. Runtime writes require a matching hardware revision observed
in the active GATT session. Telemetry, parser fragments, transactions, counters,
and freshness timestamps are not persisted, so a restart cannot accidentally
trust old device state.

Identity conflict is a persisted fail-closed marker. `registry_id` is the
current entity/device-registry namespace. `previous_registry_id` and
`replace_device` are temporary transition markers consumed after runtime
readiness and successful application of the registry transition, before platform
forwarding completes. A later platform-forwarding failure does not restore those
markers or roll back the registry transition. Same-device migration preserves
the existing registry records and user-facing entity IDs/customizations while
updating internal unique IDs and device identifiers to the new namespace; a
replacement gets a new namespace and retires the old registry records.
`entity_id_prefix` is an optional replacement namespace; `device_change` is
config-flow input, not persisted state. These names are owned by
[`const.py`](../../custom_components/allpowers_ble/const.py), transition
selection by
[`reconfigure.py`](../../custom_components/allpowers_ble/_config_flow/reconfigure.py),
and registry effects by [`registry.py`](../../custom_components/allpowers_ble/registry.py).
For legacy entries without `registry_id`, entities fall back to the Bluetooth
address namespace ([`entity.py`](../../custom_components/allpowers_ble/entity.py)).
The transition preserves Home Assistant registry records; it cannot prove
physical identity. The formerly open acquisition-ownership gap tracked by
[#596](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/596)
was addressed in merged [PR #600](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/600):
the HA adapter reserves an address before runtime acquisition and retains the
reservation through late handoff and cleanup, coordinating runtime and probe
callers ([`client.py`](../../custom_components/allpowers_ble/client.py),
[`test_probe_runtime_ownership.py`](../../tests/homeassistant/test_probe_runtime_ownership.py)).
This establishes integration-level same-address exclusion; it does not prove a
BLE backend or radio can establish only one physical link, or that a physical
adapter/proxy slot was released. Those limits and the session-generation
contract are detailed in the [implementation architecture](implementation-architecture.md)
and retain the historical context of [ADR 0007](decisions/0007-publish-immutable-snapshots-and-gate-operations-by-freshness.md)
and [ADR 0008](decisions/0008-authorize-writes-with-verified-capabilities-and-semantic-state.md).
Identity and registry behavior is owned by the linked reconfigure and registry
code and covered by
[`test_reconfigure.py`](../../tests/_config_flow/test_reconfigure.py) and
[`test_lifecycle_migration.py`](../../tests/homeassistant/_lifecycle/test_lifecycle_migration.py).
Related lifecycle issues have distinct contracts: [#556 / PR #582](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/582)
cover the absolute read-only probe deadline, late results that cannot report
success, and cleanup reported as confirmed or unresolved; [#558 / PR #588](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/588)
cover deferred disconnect callbacks rechecking generation and client identity,
plus point-in-time readiness requiring a connected current session with accepted
status telemetry. Their deterministic transport tests and real-Home-Assistant
tests establish integration behavior only, not physical BLE behavior or device
identity. The separate runtime/probe address reservation from #596/#600 is
described above.

## 16. Options

`ConnectionOptions` is immutable and independent of Home Assistant internals. It
is the sole semantic validator for individual timing ranges and relationships;
the options flow owns parsing and presents its field-specific reasons:

- telemetry stale timeout must exceed the status-request interval;
- watchdog timeout must exceed the telemetry stale timeout;
- when settings keepalive is enabled, settings stale timeout must exceed the
  keepalive interval;
- booleans accept only real booleans or the integer values zero and one.

The Home Assistant form marks fields as required but supplies each current
option as its default, so omitted submissions use the current value. Its schema
coerces timing input to floats and rejects malformed, nonfinite, or out-of-range
values before the submit handler; boolean fields must be literal booleans. The
submit handler's parser reports all malformed fields and skips semantic
validation when parsing fails if it receives such input directly. Stored
options use defaults for missing keys and accept integer zero or one for
booleans. Runtime mapping validation raises on the first invalid value,
including `ValueError` for nonfinite timing values.

Valid option changes are applied to the running client without forcing a BLE
reload. Existing entities recalculate availability from the new thresholds.

## 17. Error and recovery boundaries

| Failure | Boundary and response |
|---|---|
| No connectable route | Stay out of GATT setup and retry with capped exponential backoff and jitter. |
| Connect or GATT validation failure | Release the partial session and retry through a newly resolved route. |
| Malformed or noisy notification stream | Discard bounded bytes, count parser/protocol errors, and continue resynchronization. |
| Connected but stale telemetry | Mark affected entities unavailable; watchdog forces reconnection. |
| Connected but silent transport | Transport watchdog forces reconnection. |
| Unsafe, stale, unsupported, or unconfirmed write state | Reject the service call rather than guess a command. |
| Late callback from old session | Ignore it by generation comparison. |
| Initial route exists but no valid status arrives | Raise `ConfigEntryNotReady` so Home Assistant can retry setup. |
| Unload or Home Assistant stop | Cancel and await owned tasks, disconnect, and clear runtime callbacks. |

## 18. Observability and privacy

Diagnostics include connection counters, freshness, active options, model
classification, current cached protocol state, parser and write errors, and safety
flags. Before export, the integration removes or replaces:

- BLE addresses in structured fields and nested strings;
- device-provided names;
- config-entry titles and stored device labels;
- sensitive details embedded in the last error while retaining an error category.

Repairs complement diagnostics with low-noise, persistent, user-actionable
issues for conditions that are both deterministic and recoverable. Transient BLE
events are intentionally excluded.

The test strategy covers protocol vectors, stream recovery, option relationships,
client transactions, route loss, session races, watchdogs, config flow, entities,
diagnostics, setup, and real Home Assistant imports. The configured branch
coverage threshold is 98 percent. Automated tests do not replace hardware-in-the-
loop evidence for a new model or writable command.

## 19. Architecture fitness functions

| Decision boundary | Current evidence |
|---|---|
| Protocol code remains independent from Home Assistant | Protocol modules and protocol-focused tests import pure Python models/codecs rather than HA runtime APIs. |
| Discovery alone cannot create an entry | Config-flow tests cover active-probe outcomes and unsupported candidates. |
| Standard service completion means GATT submission; confirmed actions report observed convergence separately | Client and real-HA tests cover fresh-state authorization, serialization, transaction versions, disconnect invalidation, and delayed/contradictory telemetry. |
| Session callbacks cannot cross reconnect boundaries | Deterministic runtime tests inject old-session callbacks and reconnect interleavings. |
| Unknown bits are preserved | Protocol vectors and command tests exercise raw flag preservation. |
| Sensitive identifiers do not leave diagnostics | Diagnostics tests cover recursive redaction and serialization. |
| Options cannot form unsafe timing relationships | Unit tests validate ranges, defaults, booleans, and cross-field constraints. |
| Repository quality remains measurable | CI runs formatting, linting, typing, tests, coverage, HACS, Hassfest, CodeQL, and dependency checks. |

## 20. Known limits and review triggers

The following are not resolved by documentation and should trigger an ADR review:

1. A second independent consumer needs the protocol package, or protocol families
   require independent release cadence.
2. Home Assistant changes Bluetooth route, coordinator, config-entry, or IoT-class
   guidance in a way that changes the current integration contract.
3. A device revision is proposed for writable capabilities.
4. The vendor protocol introduces pairing, authentication, encryption, firmware
   updates, or materially different GATT services.
5. Durable history or state restoration is proposed for telemetry, counters, or
   command transactions.
6. Diagnostics add new free-form fields that may contain identifiers.
7. Multiple concurrent commands or multiple GATT connections per station are
   proposed.

## 21. Decision map

The architecture contract is decomposed into the records in
[the architecture decision log](decisions/README.md). The original
`docs/design-decisions.md` remains useful source evidence, while the ADRs add
status, alternatives, consequences, fitness functions, and supersession rules.
