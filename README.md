# ALLPOWERS BLE for Home Assistant

[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-2026.10.4%2B-41BDF5.svg)](https://www.home-assistant.io/)
[![HACS](https://img.shields.io/badge/HACS-Default-41BDF5.svg)](https://www.hacs.xyz/)
[![CI](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/workflows/ci.yml/badge.svg)](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

[Español](README.es.md)

<p align="center"><img src="https://raw.githubusercontent.com/dedalodaelus/home-assistant-allpowers-ble/main/docs/assets/branding/readme-banner.png" alt="ALLPOWERS BLE community integration for Home Assistant" width="560"></p>

Connect compatible ALLPOWERS power stations to Home Assistant over local
Bluetooth, using a local adapter or an **active** ESPHome Bluetooth Proxy.
Home Assistant selects and refreshes the BLE route when a reconnect is needed.
No vendor cloud or device-side ESPHome component is required.

## Features

- Automatic discovery and UI-based setup; supports multiple stations.
- Battery, power, remaining-time, output, settings, version, signal, and health
  entities.
- Local status polling with push notifications, reconnection, and route recovery.
- Freshness-gated controls that preserve documented output states and unrelated
  settings bits.
- Redacted diagnostics and Home Assistant Repairs for persistent actionable problems.

## Compatibility

| Model | HW version | Firmware | Route | Qualification | Write commands |
|---|---|---|---|---|:---:|
| R600 | 0.3 | 0.2 | Local adapter | 🥇 Gold | ✅ |
| R600 | 0.3 | 0.2 | Active proxy | 🥇 Gold | ✅ |
| VOLIX P1800 | 0.3 | 0xF1 (1) | — | Unqualified | ✅ |
| AP S500 | — | — | — | Unsupported | ❌ |
| AP S700 V2 | — | — | — | Unsupported | ❌ |
| Other models / revisions | — | — | — | Experimental (2) | ❌ |

**Notes**

1. Firmware reported in [PR #183](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/183), without route-specific HIL qualification.
2. Experimental read-only support requires a successful active GATT and protocol probe.

Qualification applies only to the exact model, hardware version, firmware and observed BLE route. Write availability depends on the recognized profile and runtime safety checks, not the qualification tier. Unlisted firmware and routes remain unqualified. A dash indicates unrecorded or inapplicable information. These are project-specific hardware support tiers, not Home Assistant Integration Quality Scale ratings.

Gold qualification is operator-attested. See the [full compatibility matrix and hardware support tiers](docs/compatibility.md#write-authorization-and-hardware-support-tiers) for scope and exclusions.

Contributors can start with the
[HIL evidence contributor quickstart](docs/hil-contributor-quickstart.md),
which follows `python -m scripts.hil onboard` from acquisition through reviewed
PR handoff.
The wizard stops before export when required results, route, build, or evidence
are missing. A successful run remains unqualified until physical observations
are reviewed with explicit `operator_attested` or `independently_reviewed`
provenance. The guided handoff offers operator attestation or review by a
different person; a second person is not required for operator attestation.
The ZIP remains a pre-review evidence snapshot, and
neither route changes runtime write authorization. See the
[HIL CLI guide](docs/hil-cli.md).

## Requirements & installation

- Project support minimum: Home Assistant **2026.10.4**. This matches the
  pinned release used by the real-Core compatibility tests; earlier releases
  are outside the declared support policy, not asserted to be technically
  incompatible.
- A connectable local Bluetooth adapter or an **active** ESPHome Bluetooth Proxy.
  Passive-only proxies cannot maintain the required GATT connection.
- Device powered on and within reliable BLE range.

Recommended HACS installation (default catalog):

1. Open **HACS** from the Home Assistant sidebar.
2. Search for **ALLPOWERS BLE** and open its repository.
3. Select **Download**, confirm the download, and restart Home Assistant.
4. Open **Settings → Devices & services** and accept discovery, or select
   **Add integration → ALLPOWERS BLE**.

**Optional custom repository fallback:**

If ALLPOWERS BLE is not yet visible in HACS (for example, while the catalog
update propagates), clear any search filters and try again later. Alternatively,
open the three-dot menu in HACS, select **Custom repositories**, and add
`https://github.com/dedalodaelus/home-assistant-allpowers-ble` as an
**Integration** repository. Then follow the installation steps above.

Existing installations do not need to be removed or reinstalled just because
the integration is now included in the default HACS catalog.

For manual installation, copy only this directory into the Home Assistant
configuration directory, then restart:

```text
custom_components/allpowers_ble/
```

Home Assistant selects an available Bluetooth route. After a disconnect, the
integration resolves the route again and can reconnect through another available
adapter or active proxy.

## Safety & limitations

> **Warning:** Do not use this integration as a hard safety interlock for
> unattended critical loads. A successful service call means the command was
> submitted over BLE, not physically confirmed. Entity state changes only from
> device telemetry, and telemetry can become stale or unavailable.

Writes require fresh same-session snapshots and verified capabilities.
Experimental profiles are read-only. A matching notification shows observed
convergence but cannot prove command causality; the protocol has no transaction
ID. R600's scoped HIL tiers do not qualify another firmware, route, or profile,
and do not grant write authorization. Review the
[full safety model](docs/user-guide.md#safety-model) before enabling controls or
automations.

## Documentation & support

- **[HIL evidence contributor quickstart](docs/hil-contributor-quickstart.md)**
  — collect, review, and submit route-scoped hardware evidence.
- [Contributing and first-time contributor guide](CONTRIBUTING.md)
  · [Compare changes on GitHub (select `devel` as the base)](https://github.com/dedalodaelus/home-assistant-allpowers-ble/compare)
- [Full user guide](docs/user-guide.md)
  · [Guía de usuario en español](docs/user-guide.es.md)
- [Compatibility](docs/compatibility.md)
  ·
  [Troubleshooting](docs/troubleshooting.md)
- [Architecture](docs/architecture/README.md)
  ·
  [Protocol](docs/protocol.md)
  ·
  [Development](docs/development.md)
- [Report a bug or compatibility issue](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/new/choose)
  · [Report a vulnerability](https://github.com/dedalodaelus/home-assistant-allpowers-ble/security/advisories/new)
- Community-maintained custom integration; not part of or supported by Home
  Assistant Core. [MIT License](LICENSE).
