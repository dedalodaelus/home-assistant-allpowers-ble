# Roadmap and known risks

## Release status

**Published stable:** 1.3.2 (2026-11-30). **Next intended public release:**
1.4.0 — Experimental R1500 LITE Support. The planned release also includes
experimental AP S700 V2.0 controls and AP S300 telemetry. 1.3.3 is an internal structural
stabilization milestone; it is not a planned public release. The last public
release remains 1.3.2 until 1.4.0 is published. Accepted code may be promoted
from `devel` to `main` through the normal reviewed process. Promotion does not
authorize publication: any intermediate Release Please PR stays unmerged, and
no 1.3.3 tag or release is created. Release Please owns published versions,
changelog updates and tags.

The product roadmap is maintained in [issue #57](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/57),
with cross-version HIL program scope and evidence history in [issue #227](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/227).
The structural stabilization plan is [#391](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/391).
The primary 1.4.0 implementation issue is [#433](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/433),
with contributor evidence in [#248](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/248).
The deferred presentation and Platinum epics are [#392](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/392)
(1.6.0) and [#393](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/393)
(1.7.0). These issues carry detailed acceptance criteria. Later allocations
are plans, not dates or release commitments.

## Planned releases

| Target | Focus | Planning and scope |
|---|---|---|
| **1.3.0** | HIL Gold and physical R600 qualification | #227 and [#353](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/353). The matrix now reports R600 HW 0.3 / firmware `0.2` Gold on both observed `local_adapter` and `active_proxy` routes, with `operator_attested` assurance. That evidence is scoped to these two routes and this firmware; `car_charger` remains excluded/unverified and Platinum remains pending. Bronze and Silver results are also present in these exact scopes. VOLIX P1800 remains unqualified because no exact firmware/route production run is recorded. These tiers do not grant write authorization. The simplified promotion workflow implementation merged into `devel` in [PR #244](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/244) on 2026-11-07; [#239](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/239) was its implementation/scope-correction subtask, and [PR #222](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/222) closed without merging. Deployment and live validation remain unscheduled under parent [#211](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/211), and are not a 1.3.0 prerequisite. No Platinum or structural refactor is required for this release. |
| **1.3.1** | Bug fixes and reliability | [#384](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/384), [#385](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/385), [#140](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/140), and [#240](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/240). Fix demonstrated defects, preserve valid fragmented frames, classify watchdog states correctly, and validate affected BLE paths. |
| **1.3.2** | Marketplace and documentation (published) | Published 2026-11-30. [#431](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/431) shipped through PRs #432, #434 and #436. The issue closed after catalog presence and maintainer-confirmed Marketplace availability; clean-instance UI search and independent rendering checks were not performed and remain documented limitations, not open release blockers. |
| **1.3.3** | Structural stabilization (internal; no public release) | Epic [#391](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/391). Completed work includes #145, #437, #339, #250, #334, #333, #336, #335, #386, #438, #439, #448 and #482 (merged PR #483). #415 implementation landed in [PR #452](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/452); #414 and #415 retain physical R600 regressions. Reuse one two-route R600 campaign for overlapping #391/#414/#415 criteria; #391 also retains final comparative quality evidence and candidate-specific Gold regression. #465 implementation landed in PR #472 and #476 in PR #489; both require workflows on main and successful maintainer-authorized dispatches. #419 is removed from this milestone and deferred. Close the milestone only when required criteria pass or the maintainer explicitly defers them with documented justification. |
| **1.4.0** | Experimental R1500 LITE Support (next public release) | Primary implementation [#433](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/433), with contributor evidence and coordination [#248](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/248) (healixx). Start early with enabling local-validation issue [#490](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/490) to reduce iteration cost while retaining unchanged full assurance for critical BLE/write-safety changes and all hosted checks. This is developer tooling, not additional user-facing 1.4.0 scope. Review AC/DC individually for exact AP R1500 LITE HW 0.1/raw 0x01, FW 0.6 under [#499](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/499) and AP S700 V2.0 under [#608](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/608). AP S300 is telemetry-only under [#609](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/609). Follow [#498](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/498) and [ADR 0018](architecture/decisions/0018-allow-reviewed-experimental-controls-from-community-evidence.md) on any compatible supported BLE route, with the observed route recorded as provenance. Require native HA opt-in per entry and control, disabled by default, risk acknowledgment, actual BLE write-boundary enforcement, current-session freshness, serialization and unknown-bit preservation. Exclude light, frequency changes, settings, keepalive, ECO, work mode, car charger, unreviewed firmware or revisions, and other models. Each control may ship independently when its own evidence is sufficient. Include accepted stabilization changes; applicable CI/archive checks and candidate-specific R600 regressions remain required. |
| **1.5.0** | Command reliability and transaction safety | [#387](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/387), [#388](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/388), and [#389](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/389). Preserve independent confirmation deadlines, bounded opt-in telemetry-confirmed automation, actionable readiness/rejection reasons, and the independent simulated station/fault scenarios. |
| **1.6.0** | Community hardware qualification and HIL contributor experience | Epic [#392](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/392). Retain advanced CLI presentation [#495](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/495) and concrete operator fixes #402, and add an optional native HA path for ordinary users: diagnostics and sanitized evidence download [#491](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/491), guided attended AC/DC tests [#492](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/492), maintainer archive review [#493](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/493), and independently deferrable passive evidence [#494](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/494). Priority order: #491; #495 and #402 (advanced CLI); #492; #493; then #494. Reuse the production BLE session, #275 temporary authorization, ADR 0017 and existing HIL evidence/import contracts. Disabled by default, administrator-opted-in, authenticated, bounded, privacy-safe; report download never writes or uploads. Complete HA/Marketplace, download/auth, task lifecycle and privacy design review before implementation. No second integration, BLE client or evidence model. Platinum remains 1.7.0. |
| **1.7.0** | HIL Platinum | Epic [#393](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/393). Preserve continuity, evidence, long-duration testing, review, restoration and qualification requirements. Platinum is not part of 1.4.0 and does not authorize writes. |
| **2.0.0** | Provisional future architecture | Retain #56 and #91 where applicable. Keep this version provisional; architecture work alone does not justify a major release without incompatible public changes. #207 and other BLE protocol/model expansion remain unscheduled until separately justified by evidence. |

Unscheduled technical backlog includes #419 (CI performance benchmarking),
the general-purpose evidence-to-authorization framework in #356, #207 (BLE V2
profiles), unrelated scopes in community backlog #355–#358, power-management
requests #137–#143, and
other unrelated enhancements. The R1500 LITE pilot uses only the minimum
evidence-review and authorization work needed for #433; it does not pull the
general #356 framework, Community Hardware Qualification, or the full scopes
of #387–#389 or #402 into 1.4.0.
No dates or speculative deadlines are assigned. Shipping a release
does not by itself close an umbrella or planning issue; only verified criteria
can do that.

Release preparation remains mandatory independently of the promotion
automation: reconcile `main` and `devel` through a reviewed synchronization,
preserve Release Please metadata, published versions, and changelog history,
and perform a reviewed promotion to `main`. For the internal 1.3.3 cycle,
review and merge the accepted promotion PR without merging the resulting
Release Please publication PR. Do not create a tag or publish 1.3.3. Release
Please remains the only writer of manifest versions, changelog entries and
release tags; its publication PR is reviewed and merged separately for 1.4.0.
The promotion workflow's PR checks and the post-promotion #465/#476 manual
workflow dispatches are required operational checks, not publication actions.
The first promotion may need a manual bootstrap before the workflow is
available on default `main`.

Across releases, continue collecting sanitized compatibility reports, expand
HIL reconnect and proxy-failover regression, decode telemetry only when its
meaning is verified, add Repairs only for persistent actionable conditions
with deterministic dismissal, consider a pure protocol extraction when a
second consumer exists, and track Bluetooth connection-slot coordination as
Home Assistant APIs evolve.

## HIL evidence, write authorization, and support

Synthetic tests validate software behavior and evidence-processing logic; they
do not demonstrate device behavior or qualify hardware. Physical qualification
requires reviewed evidence tied to the exact model, hardware revision, firmware,
build, session, and observed route. Application-level GATT traces are not
independent RF captures. Missing hardware or incomplete evidence stays
unqualified rather than being inferred from CI.

HIL support tiers describe reviewed evidence scope: Bronze is read-only, Silver
covers applicable basic output controls, Gold covers applicable settings and
functions plus recovery, and Platinum adds an uninterrupted 86,400-second
observation. Tier and write authorization are separate: a tier does not grant
runtime permission. Production writes require per-feature authorization and
fresh authoritative state from the current GATT session. Experimental production
controls require operation-specific review and explicit default-off opt-in under
[ADR 0018](architecture/decisions/0018-allow-reviewed-experimental-controls-from-community-evidence.md). Attended
HIL candidate testing uses the separate temporary #275 grant. Existing
transaction, freshness, session, and restoration gates apply. See the [HIL program](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/227),
[compatibility guide](compatibility.md#write-authorization-and-hardware-support-tiers),
and [HIL runbook](hil-qualification.md).

## Known risks

### Hardware revision ambiguity

The same commercial name may use another controller or firmware. The active
probe reduces false positives but cannot prove every write field is identical.

### Single active BLE client behavior

Some stations may allow only one active connection. The vendor app or another
Home Assistant instance can cause connection churn.

### Reverse-engineered settings semantics

Unknown bits are preserved, but undocumented interactions may still exist. The
car charger and periodic settings keepalive remain opt-in.

### Proxy and radio variability

Wi-Fi quality, BLE placement, USB interference, and controller limits can
dominate reliability independently of code. Diagnostics expose counters but
cannot repair a poor RF path.

### Home Assistant API evolution

The integration pins a minimum Home Assistant version and runs a real-package
test harness in CI. Behavioral API changes may still require adaptation.

## Release and quality flow

- Changes land on `devel` with the current CI, lint, typing, and repository checks.
- Stable releases are promoted through reviewed pull requests; Release Please owns published versions, tags, and changelog updates.
- Version 1.0 readiness is evaluated against the [quality contract](quality.md) (`IQS-*` criteria). A milestone is not complete while a criterion is `Blocked` or a `release-blocker` remains open.
- Update documentation guarantees only after matching implementation and tests are merged. Roadmap readiness claims must cite the same criteria and evidence used by the quality contract.
- This project tracks practical quality targets for a community integration; it does not claim official Home Assistant Core certification tiers.

## Non-goals

- cloud account integration;
- direct BlueZ management;
- bypassing Home Assistant Bluetooth routing;
- guessed support based only on product name;
- arbitrary raw command services;
- persistent storage of high-frequency telemetry;
- silently issuing writes from stale or assumed state.
