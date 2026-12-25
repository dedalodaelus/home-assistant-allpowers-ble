# Quality and 1.0 readiness contract

This project applies current Home Assistant integration patterns but remains a
community custom integration. Home Assistant does not assign official Bronze,
Silver, Gold, or Platinum scores to this repository.

The readiness contract below is an internal release gate for this repository.
It documents measurable criteria for `devel` to `main` stable promotion and does
not claim Home Assistant Core certification.

## 1.0 readiness contract

Each criterion is measurable and links to evidence. Any unmet criterion must be
marked as `Blocked` with an issue reference, or `N/A` with an explicit rationale.

| Criterion | How it is measured | Evidence | Status | Blocking issues |
|---|---|---|---|---|
| IQS-01 custom integration scope is explicit | The landing page and roadmap state this is a community custom integration and not Home Assistant Core certification | [Roadmap quality flow](roadmap.md#release-and-quality-flow) | Done | None |
| IQS-02 rule-by-rule quality contract is maintained | This section exists with measurable criteria, evidence links, and explicit status per criterion | [Quality contract](#10-readiness-contract), [Repository validator](../scripts/validate_repository.py) | Done | None |
| IQS-03 lifecycle, reconfigure, and repairs behavior is regression-tested | CI executes lifecycle, config-flow, and repairs tests and enforces coverage thresholds | [Lifecycle setup tests](../tests/homeassistant/_lifecycle/test_lifecycle_setup.py), [Config flow reconfigure tests](../tests/_config_flow/test_reconfigure.py), [Repairs tests](../tests/_integration/test_repairs.py), [CI workflow](../.github/workflows/ci.yml) | Done | None |
| IQS-04 diagnostics redaction and repository safety checks are enforced | Diagnostics tests and repository checks verify redaction, required files, metadata, and static-analysis contracts | [Diagnostics tests](../tests/_integration/test_diagnostics.py), [Repository validator](../scripts/validate_repository.py) | Done | None |
| IQS-05 HIL qualification status and evidence scope are tracked for every verified code profile | Matrix records routes, scenarios, write capabilities, evidence scope, and pending results without implying completion | [Qualification matrix](../tests/hil/qualification_matrix.json), [HIL runbook](hil-qualification.md), [HIL validator](../scripts/validate_hil_qualification.py) | Done | None |
| IQS-06 stable promotion is blocked until release blockers are cleared | Stable milestone close requires zero open `release-blocker` issues and all criteria marked `Done` or justified `N/A` | [Release checklist](release-checklist.md), [Merge gate workflow](../.github/workflows/merge-gate.yml), [Issue #55](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/55) | Done | None |
| IQS-07 Home Assistant Core maintainership requirement | Not applicable to this repository because it is intentionally distributed as a custom integration through Marketplace or manual installation | [Roadmap quality flow](roadmap.md#release-and-quality-flow) | N/A | Not applicable by scope |

## Project hardware support tiers

Bronze, Silver, Gold, and Platinum are internal evidence classifications, not
Home Assistant Integration Quality Scale ratings or runtime permissions. The
HIL evaluator computes a result for each exact model, hardware revision,
firmware, and observed route from reviewed evidence; it reports `unqualified`
when the requirements are unmet. One route is sufficient for that scoped result.
Confirmed absent features are not applicable, while unknown or untested claimed
features do not count as absent. Platinum requires a reviewed, uninterrupted
86,400-second read-only soak in addition to Gold. See the
[compatibility guide](compatibility.md#write-authorization-and-hardware-support-tiers)
and [HIL runbook](hil-qualification.md).

## Stable release review cadence

The readiness contract is reviewed on every stable promotion PR from `devel` to
`main`.

Required review actions for each stable promotion:

- confirm every readiness criterion remains `Done` or justified `N/A`;
- verify no open `release-blocker` issues remain;
- update evidence links if files/tests/workflows moved;
- update roadmap release notes using the same criterion IDs.

## Roadmap alignment

Milestone completion and roadmap readiness statements must use the same criteria
defined in this document. If roadmap text claims readiness, it must reference
the matching `IQS-*` criterion and evidence.

## Automated test layers

| Layer | Coverage |
|---|---|
| Protocol vectors | Header, length, XOR, payload validation, known packets, unknown packets, versions, control frames, bit preservation |
| Stream decoder | Fragmentation, concatenation, noise, oversized payloads, invalid candidates, reset behavior |
| Options | Ranges, cross-field relationships, booleans, defaults, serialization |
| Client state | Freshness, versioned command transactions, disconnect invalidation, serialized writes, delayed refresh, status requests |
| Transport runtime | Route loss, connection retry, GATT validation, notification handling, watchdog, keepalive, shutdown, cancellation |
| Config flow | Discovery, duplicates, unsupported models, active probe outcomes, manual selection, options errors |
| Coordinator/entities | Fresh/stale/disconnected availability, values, controls, service errors, live options |
| Repairs | Persistence thresholds, deduplication, deterministic dismissal, reload/unload cleanup, multi-entry isolation |
| Diagnostics/setup | Redaction, serialization, initial readiness, entry unload, Home Assistant stop |
| Real HA lifecycle harness | Runs config-entry lifecycle, registry updates, diagnostics, and service/entity actions against the pinned Home Assistant package in CI |

Lifecycle tests also verify status-before-settings and settings-before-status
ordering, one-time dynamic control-entity registration, and capability downgrade
availability transitions.

Maintenance scheduler tests use monotonic-time fixtures to prove:

- status requests never run faster than `status_interval`;
- settings keepalive never runs faster than `settings_keepalive_interval`;
- watchdog and reconnect recovery traffic is isolated from normal polling cadence.

The repository sets a coverage failure threshold of 100 percent with branch coverage
enabled. New code should test behavior and failure modes rather than adding lines
only to satisfy the metric.

Config-flow readiness has an additional strict gate: CI runs
`tests/_config_flow/` with branch coverage scoped to
`custom_components.allpowers_ble.config_flow`, `custom_components.allpowers_ble._config_flow.options`, `custom_components.allpowers_ble._config_flow.reconfigure`, and `custom_components.allpowers_ble._config_flow.discovery`, and fails unless coverage is 100%.

## Static and repository checks

- Ruff formatting and linting.
- Mypy type checking for integration source.
- Pylint for integration source.
- Python compilation and custom repository invariant checks.
- HACS validation action.
- Home Assistant Hassfest action.
- CodeQL security analysis.
- Dependency review for pull requests.
- Dependabot for Python packages and GitHub Actions.
- Conventional pull-request titles.

The merge gate requires a `success` conclusion from every applicable required
check. `neutral` and `skipped` do not satisfy the gate; missing or pending
evidence continues to wait and fails closed if it does not become successful.
The title workflow may be omitted from the external check lookup only when the
PR title was edited in the triggering event, because the merge-gate workflow
validates that edited title itself. HIL is required only for a non-draft PR to
`main` when `REQUIRE_HIL_STABLE_GATE=true`, and its result must also be
`success`.

## Reliability practices

- Config flow and unique IDs prevent duplicate device entries.
- Initial setup waits for valid data and uses `ConfigEntryNotReady` semantics.
- Entity availability is based on data freshness, not socket state alone.
- Every active route is resolved through Home Assistant Bluetooth.
- All writes are serialized, require a safe snapshot, and complete through explicit transaction confirmation.
- Unknown settings bits are preserved.
- Background tasks are named, owned, canceled, and awaited.
- Diagnostics redact the Bluetooth address.
- Repairs are emitted only for persistent actionable states and are dismissed automatically on deterministic recovery.
- Translations and diagnostics are included from the initial release.

## Remaining validation boundary

Hardware qualification evidence is tracked in
`tests/hil/qualification_matrix.json` with sanitized captures under
`tests/hil/fixtures/`. CI validates schema and redaction via
`python scripts/validate_hil_qualification.py` so fixture regressions are visible
even when hardware is not attached. The default validator accepts `pending` results
and does not establish physical qualification; `--require-pass` is a separate
strict check.

The operational procedure for collecting real-device evidence is documented in
`docs/hil-qualification.md`.

For stable promotions that require HIL evidence, maintainers can enforce the
`HIL qualification (opt-in)` check by enabling
`REQUIRE_HIL_STABLE_GATE=true` in repository variables.
The strict gate validates reviewed, scoped evidence without an automatic age
limit. Reviewers can request `--max-age-days N` for a focused freshness audit;
routine `devel` to `main` promotions do not require recurring 30-day HIL runs.

## Deterministic sequence regression fixtures

Transport and command-transaction regressions use deterministic fixtures instead of
wall-clock sleeps. Stateful fakes can hold writes, release awaits, inject ordered
notifications, and model stale versus active session callbacks so tests can verify
event-order contracts directly.

Critical sequence scenarios include:

- late old-session disconnect and notification callbacks;
- reconnect, write, and shutdown interleavings;
- consecutive output/settings writes with delayed, duplicate, contradictory, and
  missing confirmations;
- cancellation while awaiting transport operations;
- independent clients for separate config entries.

Automated tests cannot prove radio behavior or command safety on an untested
hardware revision. Software code-profile classification, per-control production
authorization, attended HIL candidate testing, and physical support-tier
qualification are separate. Accepted [ADR 0017](architecture/decisions/0017-reconcile-hil-qualification-with-write-capability-policy.md)
supersedes [ADR 0008](architecture/decisions/0008-authorize-writes-with-verified-capabilities-and-semantic-state.md)
while retaining its five runtime safety gates. For a physically validated
control, require operation-specific reviewed physical
evidence, regression tests, fresh pre/post observations, preservation checks, and
transaction/reconnect safety checks. The complete HIL matrix, both routes, and a
24-hour soak are not prerequisites for each individual control.

Canonical R600 and VOLIX P1800 hardware revision 0.3 retain their existing
write-capable code profiles under a narrow transitional compatibility allowance.
The tier evaluator reports R600 Gold for firmware `0.2` on observed
`local_adapter` and `active_proxy` routes, each with `operator_attested`
assurance. The R600 `car_charger` feature remains excluded/unverified and safely
disabled; Platinum remains unqualified. These results do not transfer to other
firmware, routes, or profiles and do not grant write authorization. The VOLIX
P1800 matrix has no exact firmware/route production run, so its physical HIL
qualification remains unqualified; PR #183 reports one unit on firmware `0xF1`
without an identified route or per-control results. Existing profile permissions
remain under the transitional allowance; this status does not approve new
controls or a firmware allowlist. Follow-up evidence and implementation are
tracked by #206, #227, #248, #266–#269, #273, and #275.

Bronze is evidence-backed read-only support; Silver is physically verified
applicable basic output controls; Gold is verified declared settings/functions
and recovery. Platinum is an optional tier; earning it requires Gold plus a
verified, uninterrupted 86,400-second soak. The soak is not required for Bronze
or Gold, or for authorizing an individual control. These tiers classify support
evidence and never grant writes. The temporary, attended, single-use #275
authorization is reserved for separately reviewed candidate HIL testing.
[ADR 0018](architecture/decisions/0018-allow-reviewed-experimental-controls-from-community-evidence.md) defines the
separate experimental production path, with preliminary per-operation evidence,
the existing runtime guards and explicit default-off opt-in per entry and per
control.

## Python source-size guardrails

`python scripts/check_module_sizes.py` enforces physical module limits through
`[tool.module-size-budgets]` and AST function/method span limits through
`[tool.function-span-budgets]`. Ordinary module limits are 600 lines in
`custom_components/allpowers_ble` and `scripts`, and 1,000 lines in `tests`.
They count physical lines with Python's `str.splitlines()` over the existing
owned-source inventory. An oversized file fails unless it has an individually
approved exact-path exception. Exceptions are configured as a table beneath
`[tool.module-size-budgets.exceptions]`, with `max_lines` and `reason` fields:

```toml
[tool.module-size-budgets.exceptions."scripts/example.py"]
max_lines = 650
reason = "Approved cohesive responsibility; see the reviewed policy decision."
```

The example describes the schema only; the repository's delivered exception
table stays empty. An exception must identify one existing owned Python source
file, use an integer maximum greater than its ordinary limit and no greater
than the absolute ceiling (900 lines for integration and scripts, 1,500 for
tests), and include a nonempty technical rationale. Wildcards, directory or
global allowances, automatic increases, and old `legacy` entries are rejected.
An exception applies only to its named file; every other file keeps its normal
limit. The rationale should explain the cohesive responsibility, why a
meaningful extraction would increase design or maintenance cost, and why the
chosen maximum is the minimum justified size. Convenience, avoiding tests, or
being close to a limit are not sufficient reasons.

Only the maintainer may approve adding or increasing an exception through an
explicit reviewed policy decision, documented in the relevant issue or PR and
in the configuration rationale. The checker validates path, schema, and
numeric bounds; a configuration string does not prove that a human approved
it. Reassess and remove an exception when its file is touched and fits its
ordinary budget. No periodic job or automatic ratchet is used. Keep normal
limits fixed and prefer a cohesive extraction when it improves ownership or
reviewability.

Function limits are fixed at 200 lines in
`custom_components/allpowers_ble` and `scripts`, and 300 lines in `tests`.
Spans count from the `def` line through the final body line, including blank
lines, comments, multiline signatures, and docstrings; decorator lines are
excluded. Nested definitions are checked independently and remain part of the
enclosing definition's span. Module exceptions do not affect function spans or
the existing Ruff complexity, branch, and statement rules. TOML cannot change
these approved values. Parse and source-read errors fail validation.

### Function-span inventory and refactoring cost for #475

The baseline was measured from the exact `origin/devel` base commit
`dace35d9c449d0afc24cdb9ebe54f71e36fa2887` in 428 Python source files. The AST
walk found 4,178 functions and methods, with no parse or read errors. It found
28 spans above the proposed limits: 16 under `scripts` (204–357 lines) and 12
under `tests` (311–554 lines); the integration tree had none. The complete
baseline violations are listed below. Line ranges run from the `def` line
through `end_lineno`, inclusive.

| Scope | File and qualified name | Lines | Span |
|---|---|---:|---:|
| scripts | `scripts/hil/_evidence/schema/tiers.py::_valid_public_tier_artifact` | 33–389 | 357 |
| scripts | `scripts/hil/_cli/import_review.py::_onboard_import_review` | 36–322 | 287 |
| scripts | `scripts/hil/_review/tier_evidence.py::_tier_review_file` | 86–365 | 280 |
| scripts | `scripts/hil/_qualification/proofs/frames.py::_valid_public_frame_capture` | 16–295 | 280 |
| scripts | `scripts/hil/_tiers/probe.py::execute_bronze_read_only_probe` | 28–304 | 277 |
| scripts | `scripts/hil/_evidence/verification/tiers.py::_validate_bronze_member` | 189–465 | 277 |
| scripts | `scripts/hil/settings_write.py::_execute_settings_write` | 80–354 | 275 |
| scripts | `scripts/hil/_review/tier_apply.py::apply_tier_review_changes` | 12–285 | 274 |
| scripts | `scripts/hil/_tiers/execution.py::run_tier_suite` | 281–538 | 258 |
| scripts | `scripts/hil/recovery.py::_execute_recovery_suite` | 28–269 | 242 |
| scripts | `scripts/hil/output_restoration.py::_restore_output_state` | 325–556 | 232 |
| scripts | `scripts/hil/outputs.py::_execute_output_suite` | 262–490 | 229 |
| scripts | `scripts/hil/_review/wizard/tier_evidence.py::collect_tier_trace_evidence` | 203–413 | 211 |
| scripts | `scripts/hil/_tiers/execution.py::_execute_scenario_step` | 21–230 | 210 |
| scripts | `scripts/hil/_review/claim_support.py::_claim_support` | 77–282 | 206 |
| scripts | `scripts/hil/importer.py::_build_proposal` | 62–265 | 204 |
| tests | `tests/hil/support/standard_tier_archive.py::_standard_tier_suite_archive` | 20–573 | 554 |
| tests | `tests/hil/review/test_standard_tier.py::test_standard_tier_export_review_apply_reaches_silver_and_gold` | 15–539 | 525 |
| tests | `tests/hil/cli/test_bronze_evidence.py::test_bronze_protocol_probe_requires_status_data_through_public_export` | 267–770 | 504 |
| tests | `tests/hil/cli/test_soak.py::test_soak_fake_clock_preserves_scope_and_fails_closed` | 342–793 | 452 |
| tests | `tests/hil/review/test_gold_e2e.py::test_onboard_gold_runs_full_pipeline_and_reviews_gold_in_isolation` | 160–605 | 446 |
| tests | `tests/hil/evidence/test_trace_proofs.py::test_validated_private_trace_exports_allowlisted_events_and_frame_metadata` | 20–464 | 445 |
| tests | `tests/hil/support/archives.py::_captured_archive` | 47–432 | 386 |
| tests | `tests/hil/scenarios/test_output_safety.py::test_onboard_dispatches_candidate_through_separate_grant_consents` | 214–554 | 341 |
| tests | `tests/hil/support/guided_setting_archive.py::_guided_setting_review_archive` | 13–340 | 328 |
| tests | `tests/hil/authorization/test_guided_grants.py::test_guided_candidate_executor_uses_backend_grants_and_fake_ble` | 45–372 | 328 |
| tests | `tests/ha_stubs.py::install` | 676–994 | 319 |
| tests | `tests/hil/cli/test_eco_scenarios.py::test_eco_scenario_requires_real_validated_trace_and_matching_control_frame` | 24–334 | 311 |

On the final tree, the same AST inventory covers 4,237 definitions in the same
428 source files, with no parse or read errors and no violations. The largest
spans are 194 lines in the integration, 200 in scripts, and 298 in tests. The
refactors introduced 32 helper definitions in scripts and 27 in tests to give
the extracted responsibilities explicit owners; no integration functions
needed splitting. The before/after pytest node-ID comparison retained all 2,142
baseline unit IDs and all 107 real-Home-Assistant IDs. The 12 additional unit
IDs exercise the new function-span checker; two more IDs cover invalid output
session generations. The 2,156 current unit IDs therefore comprise the 2,142
baseline IDs and 14 additions. The full CI-equivalent suites and the synthetic
HIL transaction-safety simulation are recorded in the PR; the simulation is
not physical-device evidence.
