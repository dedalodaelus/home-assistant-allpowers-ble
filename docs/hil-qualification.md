# Hardware-in-the-loop qualification runbook

This runbook explains how to execute and document real hardware qualification for
verified profiles.

## Qualification matrix schema v3

`tests/hil/qualification_matrix.json` uses schema v3. A revision describes the
model and exact hardware revision; each run records firmware, observed BLE
route, run and session IDs, timestamp, verified build fingerprints, evidence,
and authorization provenance. `feature_presence` records `present`, `absent`,
or `unknown` separately from each write capability's outcome. Every declared
physical PASS requires a schema-validated review record with explicit assurance,
including during default structural validation. PASS/FAIL review records and reviewed absence bind a deterministic
`evidence_sha256` mapping from every referenced evidence path to its SHA-256.
An absent feature requires a reviewer and physical evidence; it does not require
a GATT operation for a control that is not present.

Result statuses have distinct meanings:

- `pending`: not yet evaluated;
- `fail`: evidence demonstrates a failed result;
- `not_applicable`: a feature is physically absent, with reviewed absence
  evidence referenced by both `feature_presence` and the capability outcome;
- `inconclusive`: evidence is missing, incomplete, or cannot establish an outcome;
- `pass`: the scoped result is supported by its linked evidence.

Strict per-feature mode selects one exact revision, firmware, observed route,
and feature. For example:

```bash
python scripts/validate_hil_qualification.py --require-pass \
  --revision r600-hw03 --firmware 1.1 --route active_proxy --feature ac_output
```

Only that feature/scope determines the requested verdict; pending results on
other features, routes, revisions, and firmware do not block it. A requested
`auto` route, scanner inventory, `mixed`, and `unverified` never qualify. A
later reviewed FAIL supersedes an earlier PASS for the same feature/scope.
Experimental HIL authorization and unknown provenance cannot qualify production
results. PASS evidence must bind route, firmware, run, session, timestamp, and
verified build fingerprint, and carry an explicit `operator_attested` or
`independently_reviewed` assurance record whose digest manifest matches every
referenced evidence file. Malformed JSONL capture lines invalidate strict
qualification. A ZIP import remains inconclusive until explicitly reviewed.
The no-scope `--require-pass` command remains the broader release gate.

The v1/v2 migration preserves prior outcomes verbatim as unqualified history.
V1 revisions and their route, scenario, and write-capability values remain under
`legacy_results`; v2 run records move to `legacy_v2_runs`. These records are marked
`unscoped_legacy`: v1 shared scenario/control results cannot be assigned to a
route or firmware after the fact. Historical `na` values are retained verbatim
in the source snapshot and normalized to `not_applicable` in the legacy outcome
summary. They remain unscoped and never satisfy the strict gate. Migration
creates no scoped runs and therefore cannot add qualification or make the strict
gate pass. To migrate another v1 matrix without overwriting it, write to a new
path:

```bash
python -m scripts.migrate_hil_qualification old-matrix.json migrated-matrix.json
```

The default validator checks structure and privacy while allowing unfinished
runs. `--require-pass` requires reviewed, fully scoped results and does not
expire them based on age. Add `--max-age-days N` for an explicit freshness
audit; evidence exactly N days old passes, while older evidence fails that
audit. Timestamps and provenance remain in the matrix.

Revalidate after a hardware revision change; firmware changes that affect BLE,
protocol, or controls; codec, output, or settings semantic changes; a safety
regression or substantiated failure; or a maintainer-directed risk review. New
or materially changed firmware needs scoped evidence of its own. Maintainers
may document equivalence and focused checks, but evidence does not transfer
automatically between firmware versions or routes. Stable promotion does not
require recurring 30-day HIL campaigns; reviewers can request a finite age
threshold for a focused release or reliability audit.

The runtime `verified` classification is a software model/revision decision, not a
claim that every physical scope is qualified. Track qualification separately in
the matrix and keep unsupported firmware, routes, scenarios, and capabilities
pending or unqualified. At the current `devel` tip, the tier evaluator reports
R600 Gold for hardware revision `0.3`, firmware `0.2`, on the observed
`local_adapter` and `active_proxy` routes; each tier has `operator_attested`
assurance. The Gold result excludes the unverified `car_charger` feature, which
is safely disabled, and does not meet Platinum's uninterrupted-soak requirement.
The VOLIX P1800 report covers one unit on firmware `0xF1` but does not identify
an observed route or establish scoped physical results; VOLIX remains
unqualified. Re-run the tier evaluator on the current matrix before documenting
later changes to these scopes.

The full matrix supports hardware support-tier and release-gate decisions. It is
not an all-or-nothing prerequisite for each individual production write. One
verified, actually observed route is sufficient to collect operation-specific
evidence for an individual control; record that route with the tested firmware.
Under [ADR 0017](architecture/decisions/0017-reconcile-hil-qualification-with-write-capability-policy.md),
physically validated controls require reviewed, operation-specific physical
evidence for the exact model/revision, firmware, and observed route. Bronze is
evidence-backed read-only; Silver is physically verified applicable basic output
control; Gold adds verified declared settings/functions and recovery. Platinum
is an optional tier; earning it requires Gold plus a verified, uninterrupted
86,400-second soak. The soak is not required for Bronze or Gold, or for
authorizing an individual control. These tiers classify coverage and never
authorize writes. Candidate testing is intended to use a separate
attended, temporary #275 grant and does not enable normal Home Assistant controls.
Review experimental production controls under [ADR 0018](architecture/decisions/0018-allow-reviewed-experimental-controls-from-community-evidence.md)
with the existing HIL tiers and qualification requirements continuing to apply.

For `soak_24h`, complete the [station stability preflight](hil-cli.md#qualify-station-stability-before-a-24-hour-soak)
before starting the 24-hour clock. Do not duplicate the process restart and
persistence guidance in that checklist; see the soak execution notes in
[hil-cli.md](hil-cli.md#guided-scenario-runner-230).

The v3 validator implements per-feature, per-revision, per-firmware, and
per-observed-route results. Run `python -m scripts.hil tiers` to calculate
evidence-backed tiers. Evidence age is an optional audit and does not revoke a
stable support qualification.

## Scope

The `onboard` orchestration gates the actual guided result, route, build, fresh
telemetry, physical observation, correlated status trace, and each applicable
Silver/Gold acquisition step before it offers privacy-safe report/export. The
minimum-output requirement stays pending until the applicable evidence review
is applied and is resolved by the matrix validator and tier evaluator. Bronze
and higher-tier evidence can use `operator_attested` or
`independently_reviewed` assurance; the latter requires a different reviewer.
The imported ZIP remains inconclusive until the Bronze and, for Silver/Gold,
matching higher-tier claims are applied. The handoff re-evaluates the
imported run in isolation so an older run in the same scope cannot complete a
new inconclusive acquisition. Only after schema-v3 validation and the existing
tier evaluator report the requested exact scope does `onboard` generate
`pr.md` and print `git add` commands containing the matrix and exact validated
public evidence files. It never commits, pushes, opens, or merges a PR.

Platinum remains explicitly blocked. The public archive/import schema does not
preserve enough information to verify a scoped, continuous 24-hour soak across
start, stop, and resume boundaries. A dedicated follow-up must version that
contract, add fail-closed continuity validation and fixtures, then integrate an
independent Platinum review. A standalone soak or a collection of resumed
segments is not Platinum evidence, and this onboarding change does not claim
Platinum support.

Use this process when you need to:

- promote or keep a profile in the verified lane;
- run a focused evidence freshness audit when requested for a release;
- qualify a new hardware revision for write-capable support.

For one physically validated control, collect operation-specific evidence on
one verified, actually observed route as required by ADR 0017. Use the broader
release gate when a release requires wider coverage.

Use the [guided HIL CLI](hil-cli.md) to collect a run and make a public evidence
ZIP. Read-only snapshots and guided software steps are useful review evidence;
they do not by themselves qualify a physical scenario or write capability.

The `report` and `export` commands described in [hil-cli.md](hil-cli.md) produce
a local, privacy-filtered ZIP. An imported ZIP becomes an `inconclusive` run
record until a physical evidence review supports each result. A
software step marked `pass`, a complete GATT API capture, or a verified route
must not be used to mark a physical qualification result `pass`.

For guided tier acquisitions, the deterministic pre-review report lists the
requested and executed tier, guided step outcomes, verified allowlisted physical
observations, and route/build context even when there are no correlated scenario
steps. Its archived report is a pre-review snapshot and is never rewritten by
review. After review, `onboard` prints the tier and assurance computed from the
validated matrix for that exact run and scope, including unmet conditions. This
summary does not change runtime write authorization.

Use `python -m scripts.hil review --run-id archive-... --interactive` for the
offline Bronze review wizard. Choose `operator_attested` to attest observations
made by the HIL operator, or `independently_reviewed` to declare that the
reviewer is a different person who inspected the evidence. The wizard never
infers independence from a name; neither choice is cryptographic attestation.
Each physical observation must be confirmed explicitly, and objective evidence
gates still apply. It displays
the verified imported scope and available public evidence, defaults claims to
inconclusive, and permits PASS only when the strict evidence contract supports
the claim. The schema-v2 audit copy is saved under the git-ignored
`hil-results/bronze-reviews/` directory. The wizard runs the existing reviewer
in dry-run mode first and requires the exact `APPLY REVIEW` confirmation before
updating the matrix. Its tier report is computed by the existing tier
evaluator. Use `--tier silver` or `--tier gold` with `--interactive` for the
offline higher-tier review. It separately records assurance, physical change,
restoration, production-authorization, and applicable independence decisions, then
dry-runs generated schema-v3 records through the validator and evaluator before
the exact `APPLY REVIEW` confirmation. Generated capture rows omit raw frame
bytes and bind each decision to the imported trace digest, validated frame digest and
sequence, hashed transaction identity and exact write/submission/confirmation
sequence numbers, source step, action phase, route, and session generation.
Raw transaction IDs and frame bytes are omitted. Incomplete or mismatched proof
remains inconclusive, and experimental HIL writes cannot qualify a production
capability. Bronze schema-v1 review files without captured assurance stay
unknown and cannot qualify. Legacy higher-tier schema-v1 records with a recorded
positive independence declaration remain independent; missing or negative
declarations stay unknown. The imported ZIP and its verified members remain unchanged.
Re-attestation appends review provenance to the run while retaining earlier
review records. The tier output reports assurance separately for Bronze,
Silver, and Gold. Silver requires reviewed on and off transitions with safe
restoration; Gold adds declared setting and restoration evidence. The offline
importer blocks Platinum because its public archive does
not preserve the scope-bound, uninterrupted 86,400-second soak. The legacy
`--review-file PATH` contract remains available for Bronze noninteractive
workflows. All review modes operate offline and do not upload evidence.

## Prerequisites

- One physical ALLPOWERS device for the target revision.
- For one control's evidence, one verified, actually observed route is sufficient.
- Select the target revision, firmware, observed route, and feature for strict
  per-feature qualification.
- A Home Assistant instance dedicated to testing (not production).
- A local checkout of this repository with test dependencies installed.

## 1. Prepare the environment

From repository root:

```bash
source .venv/bin/activate
USE_REAL_HOMEASSISTANT=0 pytest --ignore=tests/homeassistant
USE_REAL_HOMEASSISTANT=1 pytest tests/homeassistant
```

If either lane fails, fix that first. Do not start HIL capture with a broken base.

Enable temporary debug logs in Home Assistant while capturing evidence:

```yaml
logger:
  logs:
    custom_components.allpowers_ble: debug
    bleak_retry_connector: debug
```

## 2. Capture evidence for the selected qualification scope

Use the route that was actually connected and observed. Each feature result is
scoped independently; evidence from one route cannot qualify another route.

For each observed route, create a separate guided run and export its public ZIP
using the steps in the
[local archive review and PR handoff](#local-archive-review-and-pr-handoff).
The ZIP records available route/capture metadata but omits raw frame payloads.
It is an importable review record, not a physical qualification result.

The older `*.sample.jsonl` files under `tests/hil/fixtures/` are retained as
legacy examples. They are not independent hardware golden vectors and do not
qualify a route, scenario, or write capability. Do not turn their contents into
PASS results.

When independently reviewed physical byte captures are available, keep the
sanitized fixture files under:

- tests/hil/fixtures/<revision-id>/local-adapter-status.jsonl
- tests/hil/fixtures/<revision-id>/local-adapter-settings.jsonl
- tests/hil/fixtures/<revision-id>/proxy-status.jsonl
- tests/hil/fixtures/<revision-id>/proxy-settings.jsonl

Each independently sourced JSONL row should be a sanitized object with:

- route: local_adapter or active_proxy
- revision_id, firmware_version, run_id, session_id, and timezone-aware captured_at
- build_fingerprint: verified checkout/build SHA-256
- operation_id: exact scenario or capability key
- scenario: one required scenario name
- direction: write or notify
- frame_hex: payload bytes in hex
- verdict: ok, timeout, reconnect, or rejected
- physical_outcome: pass or fail for the captured operation
- capability: required for write-capability evidence; use the matrix key
- requested_state: required for capability writes; the requested boolean or
  numeric state that must match the corresponding frame bits/value

Use booleans for `ac_output`, `dc_output`, `light_output`, `eco_mode`, and
`car_charger`; use 0, 1, or 2 for `work_mode`; and 1, 2, 4, or 6 for
`eco_timeout`.

For strict qualification, each row must exactly match the matrix revision,
firmware, run ID, session ID, build fingerprint, capture timestamp, and observed
route. `operation_id` must match the scenario or capability key. A scenario row
must have a `write` or `notify` direction, a protocol-valid frame, and `verdict: "ok"`
plus `physical_outcome: "pass"`. A capability PASS row must match its
capability key, use `direction: "write"`, and include a `requested_state` that
matches the relevant field in the frame. The validator checks supported
work-mode values and ECO timeouts while allowing preserved unknown settings
flag bits. This binds the requested state to the frame, but does not prove a
transition or physical effect: explicit physical review remains authoritative
for the specific capability result and must examine the cited evidence. A
physically absent capability
does not need a GATT capture: record `feature_presence: "absent"` with reviewed
physical evidence, and cite that evidence from the `not_applicable` capability
result with a rationale. Changing the matrix timestamp cannot make an older
capture current because the capture row retains its own timestamp. These checks
bind a claim to a specific run and capture record. They do not cryptographically
authenticate where a file came from; an explicit physical review remains
authoritative for the specific capability result, using either accepted assurance.

The offline validator checks the `A5 65` header, complete-frame XOR checksum,
declared length, supported command, direction, and compatibility with the claimed
operation. Notifications use the documented envelope at offsets 5 and 6 and
known status (`0x01`), settings (`0x03`), or device-name (`0x35`) forms. Writes
use the documented outbound envelope for output control (`0x01`) and settings
control (`0x02`); the observed status request is checked against its exact known
bytes because that request form does not use the notification XOR envelope.
Strict protocol validation currently supports only R600 `r600-hw03` and VOLIX
P1800 `volix-p1800-hw03`, both hardware 0.3 / raw `0x03`; other profiles cannot
qualify until their protocol frames are documented.
Capability writes must also carry a requested state that matches the relevant
frame bit/value. Output writes may set only the documented AC/DC/light bits;
settings writes may preserve unknown flag bits but cannot request reserved work
mode 3 or an unsupported ECO timeout. These checks do not authenticate physical
provenance or replace a physical review with explicit assurance.

Example row with a documented output-control write frame:

```json
{"route":"local_adapter","revision_id":"r600-hw03","firmware_version":"1.1","run_id":"r600-hw03-fw11-local-20261109","session_id":"hil-session-20261109-a","build_fingerprint":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","captured_at":"2026-11-09T12:00:00+00:00","scenario":"rapid_consecutive_writes","operation_id":"rapid_consecutive_writes","direction":"write","frame_hex":"A56500B10101000372","verdict":"ok","physical_outcome":"pass"}
```

Do not describe a synthetic frame made with the project's checksum helper or a
legacy sample row as an independent hardware capture. A reviewed status/settings
pair may become an offline protocol regression vector when physical evidence is
available; otherwise leave that requirement pending.

## 3. Execute the required scenario set

Keep the full scenario inventory visible in the matrix. `vendor_app_contention`
is optional; it may remain pending or inconclusive without blocking qualification.

- golden_vector_replay
- reconnect_failover
- rapid_consecutive_writes
- stale_timeout_recovery
- soak_24h
- upgrade_reload
- vendor_app_contention

Recommended execution pattern:

1. Start with telemetry-only validation and verify stable status frames.
2. Exercise output and settings writes with fresh snapshots.
3. Force disconnects, route loss, and reconnect behavior.
4. Run a long soak test for at least 24h.
5. Repeat key writes after integration reload and Home Assistant restart.

## 4. Update the qualification matrix

Add one run record per firmware and observed route in
`tests/hil/qualification_matrix.json`. Prefer the archive importer for public
guided-run evidence, then review the generated record and add only physical
verdicts supported by the evidence and an explicit `operator_attested` or
`independently_reviewed` assurance:

- set `run_id`, `firmware_version`, and timezone-aware `captured_at`;
- record the observed `route`, capture completeness, tool/integration versions,
  build verification, and sanitized evidence paths;
- record each required scenario and write capability independently, with its
  status, explicit review assurance, and evidence links;
- leave statuses `inconclusive` when the ZIP lacks the physical observation,
  complete capture, or verified build needed to support a verdict;
- keep revision `privacy_review` as `pass`.

## 5. Validate matrix and fixture hygiene

Run:

```bash
python scripts/validate_hil_qualification.py
python scripts/validate_hil_qualification.py --require-pass
python scripts/validate_hil_qualification.py --require-pass --max-age-days 30  # optional freshness audit
```

The validator checks:

- required schema keys and status fields;
- required route/scenario/capability coverage;
- fixture file existence;
- stale evidence when an explicit freshness audit is requested;
- redaction failures such as raw Bluetooth MAC addresses.

The default command validates structure and privacy while allowing pending and
inconclusive results. It does not qualify hardware. The scoped command above
checks only the selected revision/firmware/route/feature result. It requires
explicit production provenance, complete captures, verified matching build
fingerprints, exact session-bound capture records, and a physical review with
explicit `operator_attested` or `independently_reviewed` assurance. N/A relies
on reviewed physical-absence evidence and never on an invented GATT capture.
The global `--require-pass` form remains a separate release-wide check of all
recorded revisions and scopes; a scoped tier result does not establish it.

## 6. Privacy and publication rules

Before committing evidence:

- remove MAC addresses, serial numbers, Home Assistant IDs, and local topology;
- replace sensitive values with REDACTED;
- keep only protocol-relevant payload and verdict context.

Do not publish raw packet captures that still contain identifying metadata.

## 7. PR expectations

For a qualification PR, include:

- updated tests/hil/qualification_matrix.json;
- sanitized fixtures under tests/hil/fixtures/<revision-id>/;
- validation command output from scripts/validate_hil_qualification.py;
- notes on any failed or not-applicable scenarios.

For stable promotion that requires strict HIL gating, ensure repository variable
REQUIRE_HIL_STABLE_GATE is true so CI enforces require-pass mode.

## Local archive review and PR handoff

Follow the [contributor quickstart](hil-contributor-quickstart.md) for the
standard local export, verified import, explicit review, and allowlisted PR
handoff. The contributor creates the public ZIP locally from the run directory:

```bash
python -m scripts.hil report hil-results/<run-directory>
python -m scripts.hil export hil-results/<run-directory>
```

The ZIP is written to `hil-results/<run-directory>/hil-evidence.zip`. Use it
locally for dry-run and apply import, then explicitly review the imported run
with `operator_attested` or `independently_reviewed` assurance. Sharing the ZIP
is optional and manual after privacy review; it is not a required or tracked PR
artifact. Inspect the proposed profile, firmware, observed route, capture
completeness, build provenance, guided step records, and evidence paths without
changing repository files:

```bash
python -m scripts.hil import /path/to/hil-evidence.zip --dry-run
```

After verifying the archive and proposed paths, explicitly apply the import and
validate the resulting matrix:

```bash
python -m scripts.hil import /path/to/hil-evidence.zip --apply
python scripts/validate_hil_qualification.py
```

The imported record remains `inconclusive` until explicit review. Verified
build provenance is available for review; mismatched or unverified builds
remain ineligible for qualification. A matching build alone does not establish
a PASS. Keep the original ZIP and its hashed report immutable. The PR should
stage only the matrix and exact verified public evidence files from the run,
never the original ZIP or private `hil-results/` data. The import is reviewable
evidence, not a physical qualification; a reviewed evidence record with an
accepted assurance can support a scoped per-route, per-firmware PASS.

## Transaction safety regression

Measure confirmation latency separately from freshness. For each physical run,
pair `elapsed_ms` on `transaction_submitted` and `transaction_confirmed` for the
same transaction and calculate the interval. Record route, build fingerprint,
firmware, command group, sample count, failures/timeouts, and the observed
latency distribution. Report matching notifications seen during `SENDING`
separately; they are provisional and do not measure post-submission confirmation
latency. Do not treat these samples as universal maxima or claim hardware timing
from simulation. Collect this evidence on both the local-adapter and active
ESPHome-proxy routes before finalizing the provisional 30-second output and
60-second settings windows.

Issue #197 has deterministic simulation coverage, not new physical qualification.
For R600 hardware 0.3 / raw `0x03`, execute this checklist on the route selected
for qualification with noncritical test loads. Do not mark matrix scenarios
passed without reviewed physical evidence, and do not automatically retry an
ambiguous power command.

- Send AC on followed immediately by DC on without intervening matching telemetry:
  verify rejection of DC and absence of a second combined write on the wire.
- After matching AC status, repeat DC and verify the AC/DC/light bitmap, including
  explicit off transitions and every documented sibling output state.
- Repeat ECO, work mode, timeout, and optional car-charger changes; verify that
  dependent settings writes remain blocked and unknown flag bits are preserved.
- Capture when the station emits settings `0x03` relative to command `0x02`, both
  for actual mutations and unchanged keepalive. Do not assume an acknowledgement
  cadence or promise a bounded physical-confirmation time without this evidence.
- While settings are pending, invoke manual and automatic keepalive and verify
  that no unconfirmed target is replayed. With only `0x01`, verify session renewal
  by the next keepalive interval, no write before the new session supplies `0x03`,
  and no rapid reconnect loop. Repeat multiple intervals and measure actual cutoff
  behavior; session renewal alone is not a qualified cutoff-prevention strategy.
- Capture contradictory, missing, and late telemetry, cancellation, route loss,
  and reload. Confirm recovery requires new session-appropriate safe telemetry.
- Repeat with vendor-app contention. A matching snapshot is convergence only;
  without transaction IDs the responsible actor cannot be authenticated.

### ESPHome comparison

The working reference [esphome-allpowers-ble at c0bfd88](https://github.com/dedalodaelus/esphome-allpowers-ble/blob/c0bfd88a78726087dc0c309bdb5b3a6faa4c7c01/components/allpowers_ble/allpowers_ble.cpp)
re-sends the last complete settings snapshot learned in the current connection
without requiring a new `0x03` after each keepalive. Its control paths also use
optimistic requested values. It avoids redundant ECO/work-mode/timeout/car-charger
commands and renews unhealthy sessions. Those implementation choices do not prove
that unchanged settings frames emit `0x03` or that status requests produce it.
This integration deliberately keeps confirmed and requested state separate and
requires fresh settings after session renewal instead of adopting optimistic
replay. Physical capture must compare both implementations on the same R600
revision and routes, including whether reconnect reacquires settings.

## Guided scenarios (#230 status)

The CLI exposes `run --list-suites` and side-effect-free dry-run planning.
Read-only collection is available, as are attended AC, DC and station-light
on/off scenarios, the opt-in gated car-charger cycle, and ECO-mode, work-mode
and ECO-timeout setting checks with per-action authorization and private trace
evidence. A
recovery guide lets the operator perform a route interruption/restoration,
vendor-app contention, or HA reload/upgrade while the CLI observes
reconnection and current route evidence. For the optional vendor-app branch,
the operator reports only could-not-connect, connected, or unable/unwilling to
test. The runner can classify observed HA evidence as `ha_stable` or
`ha_recovered`; a fresh decoded status packet plus complete, verified route
trace is required, and a resumed observation gap cannot pass. The app result
does not establish causality, nor does `ha_stable` claim continuity outside
the observed interval. No write, settings, or recovery scenario has been
piloted on hardware;
missing route or physical evidence remains inconclusive. Checkpoint resume is
available for interrupted recovery and soak observation on the same
fingerprinted device. Resume starts a new soak segment and records a
restart discontinuity; it never repeats the manual action. Output checkpoint
resume is refused because an interrupted write can be ambiguous. A bounded
24-hour soak collector is implemented with periodic telemetry, route traces,
gap detection, private storage limits, and restart-aware checkpoints. The
collector has offline simulation coverage, but no hardware soak has been run.
The output cycle can perform one separately authorized, traced restoration
after an ambiguous final write when fresh same-session telemetry confirms the
known intermediate state and no transaction is pending. Settings changes use
the same guarded restoration rule. If the changed state cannot be proven, the
session changed, or a transaction remains pending, the CLI does not issue
another write and instructs the operator to inspect and restore manually.
The CLI repeats the live preflight after arming the restoration trace, records
the last observed state and cleanup status in the private checkpoint, and
never retries a cleanup write whose acknowledgement is ambiguous. Settings
preflight also records the current value, requested value, proposed transition
and original-value restoration before authorization. ECO already at target
uses the currently supported reverse switch state; work mode and timeout
already at target are skipped with an explicit prerequisite rather than an
invented alternative. Missing or stale telemetry remains inconclusive. Write
checkpoints are deliberately not resumable: after interruption, inspect a new
read-only snapshot and the station before starting another write scenario.
Restoration never upgrades an inconclusive original action to a pass.

`run --suite transaction-safety --simulate` runs selected offline fake-GATT
regression cases against the production client for pending-write rejection,
same-generation confirmation, combined output-state preservation,
keepalive/settings non-replay, and ambiguous evidence without automatic
retries. Its private report contains test names and outcomes only, is explicitly
marked synthetic, and cannot qualify an integration build or hardware. Live
transaction-safety execution and all hardware qualification remain outstanding.
No build-level physical qualification is claimed.

### Installed integration build identity

`doctor`, `run`, and `trace` request the admin-only HIL WebSocket build fingerprint and compare it with the CLI checkout. The SHA-256 stream includes sorted relative paths and file bytes for the complete installed package, excluding `__pycache__` and `.pyc`. The checkout represents the HACS package by hashing its integration directory plus the authoritative repository-root `LICENSE` and `THIRD_PARTY_NOTICES.md` under those same relative names. A matching fingerprint is `verified` only when the tracked integration files and both root notices are clean in Git; the matching commit SHA is then recorded. Different fingerprints are `mismatch`, even when both manifests say `0.3.0`. A source-only deployment that copies just `custom_components/allpowers_ble/` omits the notice members and cannot establish a matching build until both notices are deployed to the installed integration root. Redeploy the complete candidate from the exact checkout and restart Home Assistant. Missing/unsupported endpoints, invalid responses, failed scans, or dirty checkouts are `unverified` with a reason. This metadata does not award a scenario PASS or prove that Home Assistant's already-loaded Python modules match its on-disk files. Confirm the exact `Installed integration commit` reported by the CLI. The CLI does not modify installed files or restart/reload HA.

## Calculated hardware support tiers

The project-specific Bronze, Silver, Gold, and Platinum tiers classify reviewed
physical evidence. They are separate from Home Assistant's Integration Quality
Scale and never authorize runtime writes. Calculate the current result as stable
JSON with:

```bash
python -m scripts.hil tiers --matrix tests/hil/qualification_matrix.json
```

Each result is isolated to one canonical model, exact hardware revision,
firmware, and actually observed BLE route. Runs on different devices, firmware,
or routes are never combined. The output includes `tier` (`unqualified` when no
scoped production evidence exists), evidence links, qualified features,
exclusions, feature presence, and unmet requirements. A later eligible reviewed
failure supersedes an earlier PASS for that feature and scope, regardless of
whether the accepted assurance is `operator_attested` or
`independently_reviewed`.

Bronze requires three file-hash-bound claims: confirmed identity, a
route/session/build-bound active protocol probe, and fresh plausible telemetry.
All three may come from one captured session and be covered by one explicit
physical review using either accepted assurance; they do not require separate
runs or reviews. The evidence records must
match the run's exact model/revision,
firmware, route, session, build fingerprint, and timestamp. The run itself must
have complete capture provenance and a verified matching installed/checkout
build. Incomplete captures and unverified builds cannot advance a tier.

Silver adds a reviewed reconnect and two separate AC/DC/light observations: each
output must be requested and physically observed both on and off, with each
action restored to its recorded initial state. A one-direction capture cannot
be promoted by a matrix checkbox. A reviewed absent feature is excluded;
unknown presence blocks advancement. At least one physical basic output must
pass.

Gold adds a reviewed feature inventory, a reviewed PASS for every declared
supported function or setting, safe restoration evidence for each, and the
reviewed physical reconnect/recovery check. Rapid-write concurrency and stale
timeout behavior are software regression gates run by repository CI through
`run --suite transaction-safety --simulate`; they are not Gold hardware
scenarios and their synthetic traces never count as device evidence. The tier
report names this offline regression gate, but does not claim it passed; CI
must pass it independently. An optional advanced feature can be excluded only
through a reviewed revision-level `feature_contract` artifact. For the R600
`car_charger` option, the guided Gold plan offers that review only when the
verified runtime option is OFF and the normal Home Assistant control is
unavailable. The import/review evidence binds both facts to the acquired run;
the operator must explicitly confirm the exclusion and its limits. An accepted
exclusion is reported as **excluded/unverified**, never as tested or physically
absent. It does not establish that the 12 V socket is independently switched
from the USB/DC group. Unknown inventory, an enabled option, a still-available
control, and free-form exclusion flags do not qualify. Mandatory basic outputs,
settings and recovery checks remain required.

Platinum adds only a reviewed `soak_24h` evidence artifact containing one
continuous, uninterrupted 86,400-second segment, at least 289 fresh telemetry
samples, at least 24 complete saved route traces, allowed sample gaps, and no
dropped traces, clock discontinuities, or restart. The runner stores the
checkpoint in `checkpoint.json`, samples and trace-window outcomes in
`soak_samples_*.jsonl`, and each saved trace under
`traces/soak_trace_*/trace.json`. Prepare the reviewed artifact with
`scripts.hil.tiers.normalize_soak_evidence(scope, checkpoint, sample_rows,
trace_windows, saved_traces)`, where the three row/metadata collections are
parsed from those runner files. It accepts only one completed passing segment
and returns JSONL rows for the existing tier validator. Include the source
runner files and normalized JSONL in the reviewed result's evidence and digest.
Short observations, resumed segments, and values copied only into matrix
`details` do not qualify.

An independently reviewed physical result from an `experimental_hil` run may
contribute to the scoped evidence after review. The temporary grant itself does
not count, cannot claim production qualification, and never authorizes normal
Home Assistant writes.
