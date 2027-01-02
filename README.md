# ALLPOWERS BLE for Home Assistant

<!-- BEGIN HA BASELINE BADGE (managed by scripts/sync_ha_test_deps.py) -->
[![Tested Home Assistant version](https://img.shields.io/badge/Home%20Assistant-2026.12.3-41BDF5.svg)](https://www.home-assistant.io/)
<!-- END HA BASELINE BADGE -->

[![Marketplace](https://img.shields.io/badge/Marketplace-Listed-41BDF5.svg)](https://www.home-assistant.io/integrations/marketplace/)
[![CI](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/workflows/ci.yml/badge.svg)](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

[Español](README.es.md)

<p align="center"><img src="https://raw.githubusercontent.com/dedalodaelus/home-assistant-allpowers-ble/main/docs/assets/branding/readme-banner.png" alt="ALLPOWERS BLE community integration for Home Assistant" width="560"></p>

Monitor and control compatible ALLPOWERS portable power stations directly from
Home Assistant over local Bluetooth. No vendor cloud or account is required for
normal operation. Use a local Bluetooth adapter or an **active** ESPHome
Bluetooth Proxy.

## Features

- **Monitoring:** battery level, input and output power, remaining runtime,
  output states and device information.
- **Controls:** switch AC, DC and lighting outputs, and configure ECO mode,
  automatic shutdown time and charging modes where supported.
- **Automatic discovery:** configure stations directly from Home Assistant.
- **Multiple devices:** monitor and control several stations independently.
- **Automatic reconnection:** recover Bluetooth connections using available
  connectable adapters or proxies.
- **Diagnostics:** monitor connection health and receive actionable Home
  Assistant Repairs.
- **Languages:** English and Spanish, plus machine-assisted community
  translations (German, French, Ukrainian, Polish, Italian, Dutch, Portuguese
  (Brazil and Portugal), Simplified Chinese and Japanese).

Available features depend on the station model and hardware revision.

Translations other than English and Spanish are machine-assisted community
translations and may contain errors; missing texts are shown in English.
Corrections from native speakers are welcome: edit only the corresponding
`custom_components/allpowers_ble/translations/<language>.json` file and open a
pull request (see [Contributing](CONTRIBUTING.md#translations)).

## Compatibility

| Model | Monitoring | Controls | Hardware validation |
|---|:---:|:---:|---|
| R600 (HW 0.3) | ✅ | ✅ | 🥇 Gold¹ |
| VOLIX P1800 (HW 0.3) | ✅ | ✅ | Limited field evidence; not HIL-qualified |
| AP R1500 LITE | ✅² | 🟡³ | Experimental |
| AP S300 | ✅² | ❌ | Experimental⁶ |
| AP S700 V2.0 | ✅⁴ | 🟡⁵ | Experimental |
| Other candidate models / revisions | ✅² | ❌ | Experimental |
| AP S500 | ❌ | ❌ | Unsupported |
| Other AP S700 revisions | ❌ | ❌ | Unsupported |

✅ Available · 🟡 Partial: experimental AC and DC only · ❌ Not available

🟡 AC and DC are enabled separately and are off by default. No other controls
are exposed. See
[how to enable them and their limits](docs/user-guide.md#experimental-ac-and-dc-controls).

¹ Gold covers firmware 0.2 on the observed local-adapter and active-proxy
routes; operator-attested, excluding car-charger control. Other firmware and
routes are not automatically qualified.

² Requires Bluetooth discovery and successful active protocol validation.

³ Only AP R1500 LITE HW 0.1/raw `0x01`, FW 0.6/raw `0x06` from the current
Bluetooth session is eligible. This experimental scope has no current-build
physical qualification.

⁴ Uses spontaneous status notifications after FFF1 subscription; the integration
does not send status requests for this model. A compatible status frame is needed
for telemetry and control eligibility.

⁵ Based on one contributor-reported unit (label AP-SS-007 / S700 V2.0), unknown
firmware and local-adapter observations. Proxy behavior is unverified. A
submitted command does not prove its physical effect.

⁶ No physical AP S300 has been verified by this project. Setup still depends on
the protocol check, and tests use simulated frames. V2.0 and V3.0 are catalog
names, not tested units. Optional feedback: [#609](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/609).

Controls depend on the recognized hardware profile and runtime safety checks,
not the qualification tier. These are project hardware validation levels, not
Home Assistant quality ratings. See the [detailed compatibility guide](docs/compatibility.md)
for exact scope, available features and limitations.

**Your model is not listed?**

Try adding your station through Home Assistant. Compatible experimental devices
can provide monitoring without modifying the integration. The exact R1500 and
S700 V2.0 scopes above can expose AC and DC after separate opt-in and risk
acknowledgment; other experimental controls remain disabled.

**Help us expand compatibility**

If your station has limited or experimental support, help us enable more
features by [contributing hardware test results](docs/hil-contributor-quickstart.md).
If you already use an enabled experimental AC/DC control, optional feedback
about normal use is welcome; no formal HIL campaign is required. If telemetry
goes silent, a command appears not to take effect, or the observed state
conflicts with the request, stop sending output commands and do not blindly
retry. You can report sanitized model/revision, route, integration/HA versions,
and observations in [#248](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/248)
for R1500 LITE or [#608](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/608)
for S700 V2.0. Feedback is voluntary and does not qualify hardware or enable
additional controls. The [optional feedback checklist](docs/user-guide.md#optional-feedback-checklist)
has the steps, stop conditions, and a report template.

## Requirements & installation

<!-- BEGIN HA SUPPORT POLICY (managed by scripts/sync_ha_test_deps.py) -->
- Home Assistant **2026.12.3** is the selected release that passes the complete test suite.
- The HACS minimum (**2026.11.3**) is the installation floor; in CI, only the real HA suite runs against that version.
- Intermediate or later releases may work but are not claimed as tested; versions below the minimum are unsupported.
<!-- END HA SUPPORT POLICY -->

- A connectable local Bluetooth adapter or an **active** ESPHome Bluetooth Proxy.
  Passive-only proxies are not supported.
- Your station powered on and within reliable Bluetooth range.

<!-- ha-marketplace:exclude-start -->

### Install from Home Assistant Marketplace

Recommended for Home Assistant releases at or above the HACS installation
minimum; the selected release is the one run through the complete test suite.

Marketplace is available to administrators. The first time you open it, review
and accept the warning about community-published content; Home Assistant blocks
installs and updates until you accept it.

1. Open **Settings → Marketplace** and search for **ALLPOWERS BLE**.
2. Open its repository page, select **Install**, and confirm.
3. Complete setup when Home Assistant opens the integration flow. If Marketplace
   says a restart is required before setup, restart Home Assistant first.

For migration details when upgrading an existing HACS installation, see the
[installation guide](docs/user-guide.md#installation).

<!-- ha-marketplace:exclude-end -->

## Getting started

1. Turn on your power station.
2. Open **Settings → Devices & services**.
3. Accept the discovered device or select **Add integration → ALLPOWERS BLE**.
4. Select your station if prompted and complete setup.

The integration checks Bluetooth and protocol compatibility before completing
setup. Once configured, the available sensors and controls can be used in
dashboards and automations within the supported capabilities of your model.

See the [user guide](docs/user-guide.md) for configuration options.

## Safety & limitations

> **Warning:** Do not rely on this integration as a safety interlock for
> unattended critical loads. A successful service call means the command was
> submitted over BLE, not physically confirmed. The opt-in [confirmed actions](docs/user-guide.md#confirmed-actions)
> wait for matching telemetry, which still does not prove command causality or
> voltage at an outlet.

- Controls require verified capabilities, or an exact reviewed experimental
  scope with fresh identity and revision data from the current Bluetooth session.
- An experimental AC/DC switch can be called by automations. A successful call
  may mean only that the command was submitted; opting out cannot undo a command
  already sent.
- Entity states come from device telemetry, which may become stale or unavailable.
- Wait for matching device state before sending dependent commands. Matching
  telemetry does not establish command causality.
- Automations can opt in to a bounded telemetry wait with the
  [`allpowers_ble` confirmed actions](docs/user-guide.md#confirmed-actions).
- Some controls are experimental or disabled by default.

Read the [safety guidelines](docs/user-guide.md#safety-model) before enabling
controls or automations.

## Documentation & support

| Resource | Description |
|---|---|
| [User guide](docs/user-guide.md) | Configuration, entities and options |
| [Guía de usuario en español](docs/user-guide.es.md) | Spanish user documentation |
| [Compatibility](docs/compatibility.md) | Models and hardware validation |
| [Troubleshooting](docs/troubleshooting.md) | Common problems and recovery |
| [Report a bug or compatibility issue](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/new/choose) | Report a problem or new model |
| [Report a vulnerability](https://github.com/dedalodaelus/home-assistant-allpowers-ble/security/advisories/new) | Private security reporting |

## Contributing

Help expand hardware support with the [hardware testing quickstart](docs/hil-contributor-quickstart.md).
The guided toolkit helps collect, review and submit hardware evidence without
modifying integration code.

For developers:

- [Contributing and first-time contributor guide](CONTRIBUTING.md)
- [Development documentation](docs/development.md)
- [System architecture](docs/architecture/README.md)
- [BLE protocol documentation](docs/protocol.md)

Maintainers prepare Home Assistant baseline upgrades through the Actions
workflow. Its optional supersession input creates a separate versioned proposal
and preserves the older PR and its commits. Review and transfer any relevant
human fixes manually before merging; see the [development guide](docs/development.md).

## License

This is an independent, community-maintained custom integration, not affiliated
with ALLPOWERS and not part of or supported by Home Assistant Core.

Released under the [MIT License](LICENSE).
