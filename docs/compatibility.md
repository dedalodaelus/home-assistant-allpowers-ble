# Compatibility

## Home Assistant version

<!-- BEGIN HA VERSION POLICY (managed by scripts/sync_ha_test_deps.py) -->
The selected Home Assistant Core test release is
**2026.12.3**, recorded in [`requirements_test.txt`](../requirements_test.txt), and it passes the complete test suite. The HACS minimum is
**2026.11.3**, recorded in [`hacs.json`](../hacs.json), and is the installation floor; in CI, only the real HA suite runs against it. These are automated tests and do not validate physical BLE behavior. Intermediate or later releases may work but are not claimed as tested; versions below the minimum are unsupported.
<!-- END HA VERSION POLICY -->

Every live HIL command enforces the Home Assistant minimum declared in its
checkout's [`hacs.json`](../hacs.json) before discovery; see the
[HIL CLI guide](hil-cli.md). Offline evidence import and review are unaffected
by this live preflight.

## Support levels

The repository distinguishes three runtime code-profile levels:

- **Verified code profile**: the model identity and hardware revision match a
  supported profile, so the integration can expose its capabilities after the
  runtime safety checks. This label does not mean that the full physical HIL
  qualification is complete.
- **Experimental**: the device advertises a candidate name and passes the active
  GATT/protocol probe, but the exact hardware revision has not been fully
  validated. These devices run in read-only mode, except for individually
  reviewed AC and DC controls that the user enables. See
  [Experimental access is not qualification](#experimental-access-is-not-qualification).
- **Rejected**: available evidence indicates another protocol revision; setup is
  stopped before a persistent entry is created.

Physical HIL qualification is tracked separately in
[`tests/hil/qualification_matrix.json`](../tests/hil/qualification_matrix.json).
Schema v3 keeps results scoped to a model/hardware revision, firmware, observed
route, and run. A `pass` requires linked physical evidence with explicit
`operator_attested` or `independently_reviewed` assurance; default matrix
validation checks structure, privacy, and review records, not physical
qualification. The strict per-feature command
qualifies one exact revision, firmware, observed route, and capability. The
broader `--require-pass` gate checks every reported firmware and every route
with eligible runs; it does not require both supported routes when only one has
eligible evidence. Support qualification does not expire due to age. Use
`--max-age-days N` only for an explicit freshness audit; the threshold is
inclusive, so evidence exactly N days old passes. The gate selects the newest eligible run per firmware and
route, so a later complete failure supersedes an older pass while an
inconclusive archive import does not. Scenario results must pass; a write
capability may be `not_applicable` only with reviewed absence evidence and a
rationale. Capture records must also match the matrix revision, firmware, run,
session, build, route, and timestamp. Every PASS also needs a physical review
record with explicit `operator_attested` or `independently_reviewed` assurance;
the selected assurance does not change the evidence or scope requirements.

Revalidate when hardware revision changes, firmware changes affect BLE,
protocol, or controls, codec/output/settings semantics change, a safety
regression or substantiated failure appears, or a maintainer requests a focused
risk review. New or materially changed firmware requires scoped evidence;
another firmware's result does not transfer unless maintainers explicitly
document equivalence and the focused checks that support it.

## Write authorization and hardware support tiers

The project also publishes **project-specific hardware support tiers**. These
are evidence summaries, separate from Home Assistant's Integration Quality
Scale, code-profile recognition, and production write authorization. Bronze
means reviewed identity, active protocol probe, and plausible fresh telemetry
(read-only). Silver adds a reviewed feature inventory, supervised physical
on/off confirmation for every claimed, physically present basic output (AC/DC/
light), a basic reconnect, and at least one real output PASS. Gold adds reviewed
checks for all declared supported functions/settings and relevant recovery and
reconnect evidence. Gold's transaction-safety regression checks run separately
in repository CI (`run --suite transaction-safety --simulate`); simulated
results are not physical Gold evidence. Platinum adds Gold plus a reviewed, uninterrupted
86,400-second read-only soak. Durations in guided contributor plans are
estimates; one observed route is sufficient for a scoped result. A confirmed
absent feature is not applicable; unknown or untested claimed features remain
unqualified. Optional features outside the supported contract must be declared
as excluded and safely disabled.

The exact R600 run records include the tested Home Assistant version, verified
integration build fingerprints, and linked evidence in the
[qualification matrix](../tests/hil/qualification_matrix.json); see the
[two-route R600 campaign](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/353).

The `python -m scripts.hil tiers --matrix tests/hil/qualification_matrix.json`
command computes the highest evidence-backed tier independently for exact
model, hardware revision, firmware, and observed route. Output reports the
scope, qualified features, exclusions, and unmet requirements; without
qualifying reviewed evidence it reports `unqualified`. A requested tier,
operator consent, CI simulation, imported archive, or code-profile label cannot
create a physical PASS. See the [HIL CLI guide](hil-cli.md) for Bronze, Silver,
and Gold guided plans and the [qualification runbook](hil-qualification.md) for
evidence review.

Production write authorization is reviewed per model/revision and individual
control. For physically validated controls, require an understood command
frame and masks, representative read/write vectors and negative regression tests,
fresh pre/post GATT observations, operator-confirmed physical effect in both
directions (or a safe reversible change and restoration), preservation of
unrelated/unknown bits, and transaction/reconnect checks. Record the tested
firmware and observed BLE route. Evidence does not automatically generalize to
other firmware or routes; maintainers must review an equivalence rationale.
Full matrix completion, both routes, vendor-app contention, and a 24-hour soak
are not prerequisites for each individual control.

[ADR 0018](architecture/decisions/0018-allow-reviewed-experimental-controls-from-community-evidence.md) defines three
access categories: read-only candidates, individually reviewed experimental
production controls with default-off opt-in per entry and per control, and
physically validated controls. Experimental review uses preliminary physical
observations and retains the production runtime guards. HIL support tiers and
the attended #275 test grant have separate criteria and purposes.

The per-feature qualification validator and evidence-backed tier evaluator
(#268/#269) are implemented. The per-feature production authorization guards
(#266/#267) and experimental HIL grant infrastructure (#275) are also
implemented. Legacy grouped R600/VOLIX flags remain in the code for
compatibility; their presence does not mean individual authorization checks are
missing. The #275 candidate grants use a separate attended, temporary path and do not
expose normal Home Assistant write entities or authorize production writes.
The scoped qualification validator does not itself authorize Home Assistant
writes. A support tier never grants a write capability. Unknown, absent,
conflicting, or unsafe operations remain blocked. See accepted
[ADR 0017](architecture/decisions/0017-reconcile-hil-qualification-with-write-capability-policy.md)
and [ADR 0012](architecture/decisions/0012-keep-unverified-controls-read-only-or-opt-in.md).

### Transitional inventory: currently writable code profiles

| Profile | Current code permissions | Evidence status and compatibility impact |
|---|---|---|
| Canonical R600, hardware 0.3 / raw `0x03` | Output and settings controls enabled; settings keepalive supported; experimental car-charger control is separately opt-in and defaults off. | The tier evaluator reports Gold for firmware `0.2` on observed `local_adapter` and `active_proxy` routes, with `operator_attested` assurance. `car_charger` remains excluded/unverified and safely disabled; Platinum remains unqualified. Other firmware and routes are not covered. Existing controls remain enabled under the documented transitional allowance; these tiers do not grant writes. |
| Canonical VOLIX P1800, hardware 0.3 / raw `0x03` | Same R600 profile permissions. | PR #183 reports one unit on firmware `0xF1`, without observed route or per-control results. The matrix has no exact firmware/route production run, so this profile remains unqualified for physical HIL. Current access remains transitional; the report does not qualify any control, firmware, or route. |

This allowance describes current shipped behavior; it does not approve
additional write capabilities. Runtime authorization still applies the five
safety gates in ADR 0008/0017. HIL tiers summarize scoped evidence and do not
change runtime authorization. Follow-up: #206, #227, #248, #266–#269, #273, and #275.

## Current matrix

| Model or advertised family | Level | Setup behavior |
|---|---|---|
| Canonical R600 identity recognized by the integration with revision signature (`hardware_version=0.3`, `raw_hardware_version=0x03`) | Verified code profile; HIL Gold for firmware `0.2` on `local_adapter` and `active_proxy` (`operator_attested`) | Accepted after active probe with writable controls enabled. Output writes are rejected if status includes unknown output-related bits; settings writes are rejected when semantic safety checks fail. The scoped tiers do not qualify another firmware/route or authorize writes. |
| R600 discovery candidate with an unrecognized identity (for example, `R6000`) | Experimental | A discovery-prefix match is not canonical identity verification. Accepted candidates remain telemetry-only; writable entities are not created. |
| Canonical VOLIX P1800 identity with verified revision signature (`hardware_version=0.3`, `raw_hardware_version=0x03`) | Verified code profile; physical HIL unqualified | Accepted after active probe using the R600 protocol profile and the same runtime write safety checks. PR #183 reports one physical unit with firmware `0xF1`, but no observed route or per-control results. |
| AP R1500 LITE HW 0.1/raw `0x01`, FW 0.6/raw `0x06` from the current GATT session | Experimental AC/DC, each disabled by default and independently opted in | Scope-bound consent and serialized output contract apply. Contributor evidence #248 supports preliminary eligibility; no current-build physical qualification is claimed. Other revisions, firmware, light, settings, and keepalive remain unavailable. |
| AP R1500 LITE with other or missing hardware/firmware facts | Experimental | Telemetry only. AC and DC opt-ins are not offered and stored consent does not authorize writes. |
| VOLIX P1800 discovery candidate with an unrecognized identity or missing/unverified revision | Experimental | A broad discovery match is not identity verification. Accepted candidates remain telemetry-only; writable entities are not created. |
| AP S300 | Experimental | Accepted only if FFF0/FFF1/FFF2 and a valid status response are confirmed. Telemetry only; car-charger and settings-keepalive options are not offered, no writable entities are created, and physical compatibility is unverified. |
| Other AP S* candidates | Experimental | Accepted only after the active protocol probe. Telemetry only; writable entities are not created. |
| AP S500 / other AP S700 revisions | Rejected | Aborted as a known different or unsupported protocol revision. |
| AP S700 V2.0 | Experimental passive telemetry; AC and DC each require a separate opt-in | Exact S700 V2.0 identity and a fresh status frame with baseline bit `0x08` set and no unknown status bits. No hardware/firmware version is required. One contributor/unit, firmware unavailable; only local adapter observed. Proxy behavior is unverified. No current-build or physical qualification. No status request, light, frequency, settings, or keepalive. |
| Generic `ALLPOWERS*` | Experimental candidate | Requires active probe. Telemetry only; writable entities are not created. |
| Service UUID FFF0 without a useful name | Experimental candidate | Requires active probe. Telemetry only; writable entities are not created. |

### AP S300 evidence scope

Catalog names listed in #207 identify advertisements; they do not prove protocol
compatibility. Synthetic status frames exercise software parsing and lifecycle
behavior, but they are not captures from an AP S300. This project has no physical
AP S300 evidence and has not assigned an HIL tier to the model.

The accepted setup path sends the known status request, which requests state and
does not change device state. AC, DC, and light values are interpretations of
the shared status protocol and have not been confirmed on an AP S300. The model
has no output/settings controls or experimental opt-ins. The options form does
not offer settings keepalive.

### Experimental access is not qualification

Experimental access lets a user try one reviewed control. Qualification records
physical evidence for an exact model, revision, firmware, and route. One does not
imply the other, and user feedback changes neither automatically.

| Model | Access in this version | Evidence | HIL qualification |
|---|---|---|---|
| AP R1500 LITE HW 0.1, FW 0.6 | Separate AC and DC opt-ins, off by default | Contributor report [#248](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/248): one unit, active ESPHome proxy, locally modified earlier build. Unresolved telemetry silence and one lost command. | None |
| AP S700 V2.0 | Separate AC and DC opt-ins, off by default, after a fresh compatible status frame | Contributor report [#608](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/608): one unit, local adapter, independent client, firmware unknown. "AP-SS-007" is a label, not a revision observed over BLE. Proxy route unverified. | None |
| AP S300 | Telemetry only | No physical report; verification is tracked in [#609](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/609). | None |

The observed route is provenance, not a restriction. A compatible local adapter or
active ESPHome proxy can be used, but a route without a report is physically
untested. The [qualification matrix](../tests/hil/qualification_matrix.json) has no
entries for these models. For steps, risks, and limits, see the
[user guide](user-guide.md#experimental-ac-and-dc-controls).

## Why advertisement matching is broad

Bluetooth advertisements can vary by firmware and proxy. Broad discovery filters
such as `R600*`, `AP R*`, and `VOLIX P1800*`, together with the FFF0 service UUID,
route candidates to the config flow. This is only the first filter: names such as
`R6000`, `AP R1500`, and `VOLIX P1800-ABCD` can match discovery without establishing
a canonical model identity.

Model identity is resolved separately with stricter canonical-name matching.
Writable R600 and VOLIX P1800 profiles require a recognized canonical identity and
the exact verified hardware signature. Unrecognized identities and other or
missing revisions stay experimental/read-only, even if they match a discovery
prefix or pass the probe. AP R1500 LITE requires its exact current-session HW/FW
scope. S700 V2.0 instead requires its exact identity and a fresh compatible status
frame; hardware and firmware versions are not reported or required. A persisted canonical identity can survive generic or
missing advertisements; a conflicting specific identity blocks writes until the
conflict is resolved using a later identity observation and current-session
settings telemetry.

For active-poll profiles, the final protocol filter is the active probe, which
requires:

1. a connectable route selected by Home Assistant;
2. service FFF0;
3. notify characteristic FFF1;
4. write characteristic FFF2;
5. a valid status response after the known request;
6. a frame that passes header, length, checksum, and payload validation.

S700 V2.0 is passive: it waits for spontaneous status notifications after
subscribing and does not send status requests.

## Hardware revisions

A commercial model name can cover more than one controller, BLE module, or firmware
family. A report must include the exact label/revision and advertised name. Do not
change a rejected family to supported merely because it exposes one matching UUID.

## Verified revision evidence lane

Every profile classified as a **Verified code profile** must have a revision
record in `tests/hil/qualification_matrix.json`. Each physical run is recorded
separately for one firmware and one observed route. The matrix supports scoped
support-tier and release-gate decisions; it is not an all-or-nothing prerequisite
for each individual production write authorization. A newly enabled control
instead requires the operation-specific evidence above. A run records:

- route results for the routes actually observed (`local_adapter` and/or
  `active_proxy`);
- scenario status for replay, reconnect/failover, rapid writes, stale/timeout,
  upgrade/reload, vendor-app contention, and soak;
- write-capability status for every exposed writable control.

Capture artifacts must stay sanitized and stored under
`tests/hil/fixtures/<revision-id>/`. Review public archives with:

```bash
python -m scripts.hil import <zip> --dry-run
```

Add one only with `--apply`. Imported archives remain inconclusive until
physical results have an explicit `operator_attested` or
`independently_reviewed` review record. Both assurance types use the same
evidence, scope, and failure-precedence rules.
Do not publish Bluetooth addresses, serial numbers, Home Assistant identifiers,
or topology details.

The matrix records qualification progress, not the software classifier result.
Unexecuted results remain pending; missing or incomplete evidence is inconclusive.
Neither status counts as a strict pass, and legacy v1 results remain unscoped.
Do not infer coverage from unit tests, an undifferentiated hardware report, or a
result for another firmware or route. The current VOLIX P1800 evidence scope and
its missing route-specific captures are recorded under
`tests/hil/fixtures/volix-p1800-hw03/`.

Use the [HIL qualification runbook](hil-qualification.md) for the end-to-end
capture, matrix update, and validation flow.

## Reporting a result

Use the public issue forms to report compatibility and bugs:

- Compatibility reports:
  <https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/new/choose>
- Bug reports:
  <https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/new/choose>
- Security reports (private):
  <https://github.com/dedalodaelus/home-assistant-allpowers-ble/security/advisories/new>

For a compatibility report, provide:

- product model and revision from the physical label;
- advertised Bluetooth name;
- Home Assistant and integration versions;
- adapter/proxy model and ESPHome version when relevant;
- whether discovery, probe, telemetry, and each control succeeded;
- sanitized diagnostics;
- packet evidence only after removing addresses and identifying information.

A positive status probe does not automatically make write features safe. Each
shared bit field and hardware revision must be verified independently before
write controls are enabled.

For verified profiles, the hardware revision must be observed in the active GATT
session. That verification remains valid for the session even when no new settings
notification arrives; a disconnect or new session invalidates it. Output writes
still require a fresh status snapshot and semantic validation. Settings mutations
still require a fresh settings snapshot and semantic validation. Structurally valid
packets can still be shown for diagnostics even when they are not trusted for writes.

Model identities are persisted as canonical family names, while the latest
advertised name remains available separately for diagnostics. A conflicting
specific identity latches the entry into read-only mode without replacing its last
known identity. MAC-only advertisements do not clear that state. Recovery requires
a later identifying observation and current-session settings telemetry that either
verify the observed revision or confirm the preserved supported identity. A
persisted rejected-family identity that conflicts with the entry's original model
name is allowed to reconnect for telemetry, but remains read-only until that
recovery check succeeds.

## Security and trust model

- Home Assistant decides which users, automations, and scripts can call entity
  actions, including through remote access.
- An experimental opt-in allows one reviewed control for one entry. It is not a user
  permission and does not require anyone to be present.
- BLE range limits radio reach. It does not prove device identity.
- ESPHome proxies and local adapters are trusted transport, not authentication.
- Telemetry and successful actions do not replace physical observation.
- Experimental profiles create only individually consented entities when their exact live scope is eligible; other experimental profiles remain read-only.

For safety, avoid unattended automation of critical loads. Prefer notifications,
manual acknowledgements, and explicit conditions for connectivity, telemetry
freshness, and battery thresholds before issuing non-critical control actions.

## Entity semantics

Binary sensors for power flow use measured power direction only:

- `Input active`: `input_power_w > 0`
- `Output active`: `output_power_w > 0`

These entities do not claim battery charging/discharging direction because the
current protocol evidence does not provide a verified battery-flow field.

### Why profile verification matters for write access

The BLE protocol used by ALLPOWERS devices does not provide cryptographic device
authentication. Write authorization therefore depends on:

1. **Hardware identity verification**: The canonical model identity and exact
  hardware revision must match a supported code profile. For the verified R600
  and VOLIX P1800 profiles, firmware version is recorded as qualification
  evidence and is not enforced at runtime. The experimental AP R1500 LITE scope
  also requires its exact reviewed firmware.
2. **Protocol stability**: Flag bits, reserved fields, and payload structure must
   be fully understood to perform safe read-modify-write operations without
   corrupting device state.
3. **Semantic validation**: Detected inconsistencies in state (e.g., unknown flag
   bits in status) trigger write rejection rather than guessing at safe behavior.

For VOLIX P1800, the only reported physical evidence is one unit running firmware
`0xF1` (PR #183). Other firmware versions are not physically qualified by that
report, but the code does not enforce a firmware allowlist for this profile: the
shipped transitional profile may grant existing writes when canonical identity and the
current-session hardware revision match. This is an evidence-scope limitation,
not evidence that other firmware is qualified or a newly approved firmware policy.

### Read-only mode for experimental devices

Devices that pass bounded protocol validation but lack a reviewed production
or exact experimental control scope operate in read-only mode. This includes:

- R600 devices with an unverified hardware revision signature.
- AP S* protocol family candidates.
- Generic ALLPOWERS advertisements without a specific model match.

Even if such a device successfully responds to status requests, writable control
entities are not created. Telemetry collection continues, allowing long-term
monitoring and data gathering to support future hardware verification.

### Adding a new profile with write capabilities

To add or newly enable a physically validated production control:

1. Capturing representative traffic from the exact hardware revision on your
   physical device.
2. Documenting all behavior: status flag bit meanings, settings byte layout,
   output command encoding.
3. Adding regression tests that validate the protocol behavior for that revision.
4. Fresh pre/post GATT observations and operator-confirmed physical effect for
   both directions (or a safe reversible change and restoration), preserving
   unrelated and unknown bits.
5. Recording tested firmware and observed route, with an explicit reviewed
   rationale before generalizing to other firmware or routes.
6. Explicit maintainer review of the evidence, profile policy, and regression
   tests before enabling the control.

Completing every HIL route, scenario, or 24-hour soak is not required to authorize
one individually evidenced control. Qualification and support-tier claims remain
separately scoped to the matrix. For experimental access, follow
[ADR 0018](architecture/decisions/0018-allow-reviewed-experimental-controls-from-community-evidence.md)'s
operation-specific checklist and explicit, default-off opt-in policy.

Contributing a new unverified device that merely exposes the FFF0 service will
not enable writes. The integration distinguishes between "device is working" and
"device is safe to write to."

When a verified capability profile is discovered later from settings telemetry,
the integration adds writable control entities exactly once without requiring a
config-entry reload. If capabilities later downgrade to read-only, existing
control entities remain in the registry but become unavailable.

### Trust boundary assumptions

Write authorization assumes:

- **Radio proximity**: BLE range limits who can reach the station by radio. An
  authorized Home Assistant user or automation can still send commands remotely.
- **Trusted transport**: Home Assistant and its adapters and proxies are managed by
  trusted administrators.
- **Home Assistant access control**: Home Assistant authenticates users and applies
  entity permissions.
- **Unauthenticated protocol**: The station protocol has no key or signature.
  Matching names, UUIDs, and reported revisions show compatibility, not authenticity.

See the [security policy](../SECURITY.md#ble-trust-model-and-authentication-boundaries).
