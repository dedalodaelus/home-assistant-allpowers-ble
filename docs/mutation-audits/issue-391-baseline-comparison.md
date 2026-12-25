# Issue #391 comparative baseline: #437 handoff and current `devel`

**Status:** partial evidence for issue #391, not completion of its acceptance criteria.

This report compares the repository state used for the December 2, 2026 #437 handoff with the current `devel` head. It concentrates on test inventory, selected mutation evidence, static structure, and a cautious test-cost snapshot. It does not complete the broader #391 audit, qualify a physical R600, or accept a final candidate.

## Revisions and evidence sources

| Role | Commit | Tree |
| --- | --- | --- |
| #437 baseline | `838a96c643db532560ccbfa4c8349ba0feeebe71` | `61cc644d385c458f713eb918307e48992451159b` |
| Current candidate | `ec7b5729a2a66777a00fb91ec73b0f917e41333b` | `e3aa9864f37989a50329f0b23adc4d1f6747fd01` |

The candidate is the fetched `origin/devel` head on December 25, 2026. Commits `3d6ce10`, `099aa57` and `ec7b572` landed after the earlier comparison point `ccc6d748`. They update translations and user documentation, add options-validation and documentation-assets tests, and refine repository quality tooling; they do not change integration behavior. All current test inventories, structural-audit output, full local runs and hosted CI results below use `ec7b572`.

The #437 handoff is documented in [issue #437](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/437) and its discussion. Its original `issue-437-evidence/` directory, including raw node IDs, exact historical mutation diffs, full runner/results logs, profiler output, typing inventories, dependency-resolution logs, CPU/memory snapshots, baseline JUnit, and the exact 67-test/4-test focused selections, was not available in the checked workspace. Historical figures below are therefore attributed to the handoff, not represented as independently reproduced raw artifacts. Current raw audit, test, timing and mutation artifacts were kept under `/tmp/bright-dragonfly-391-followup/` during this analysis and are not part of this documentation change.

The environment was Linux 7.0.14-12-pve, glibc 2.36, Intel Core i7-6700 at 3.40 GHz (8 logical CPUs); the memory snapshot reported 32,613,548 kB total and 17,372,240 kB available. Container detection was confirmed independently by `/.dockerenv`; Dev Container metadata was also confirmed independently (`REMOTE_CONTAINERS=true` and `REMOTE_CONTAINERS_IPC` present). Both checkouts used Python 3.14.10. The baseline venv used uv 0.13.5, Home Assistant 2026.10.4, pytest 9.0.3, pytest-cov 7.1.0, coverage 7.16.2, mypy 2.4.1, Radon 6.0.1, Vulture 2.16, Pylint 4.1.4 and Ruff 0.17.6. The candidate used uv 0.13.6, Home Assistant 2026.11.3, pytest 9.0.3, pytest-cov 7.1.0, coverage 7.18.0, mypy 2.4.1, Radon 6.0.1, Vulture 2.16, Pylint 4.2.0 and Ruff 0.17.7. `scripts.sync_ha_test_deps --check` passed for the candidate and confirmed its Home Assistant and fixture selections are synchronized. The baseline environment was installed from `requirements_test.txt` with the historical cutoff `2026-12-02T13:28:31Z`; the separately named `pytest-homeassistant-custom-component` distribution was not reported by candidate importlib metadata, so no candidate package version is asserted for it.

## Test inventory and coverage

Collections were regenerated with Python 3.14.10 and pytest 9.0.3. Unit/simulation collection used `USE_REAL_HOMEASSISTANT=0` and excluded `tests/homeassistant`; the real Home Assistant harness used `USE_REAL_HOMEASSISTANT=1` and collected `tests/homeassistant`. IDs were compared after normalizing historical module moves, retaining parametrization suffixes and multiplicity.

| Suite | #437 baseline collected | Current `devel` collected | Common normalized IDs | Baseline only | Current only |
| --- | ---: | ---: | ---: | ---: | ---: |
| Unit and simulation | 1,909 | 3,244 | 1,880 | 29 | 1,364 |
| Real Home Assistant harness | 106 | 311 | 102 | 4 | 209 |

The baseline had 1,187 test-function definitions; current `devel` has 1,891. Twenty-two baseline test functions no longer have a same-name counterpart after path normalization (18 unit/simulation and 4 Home Assistant). Of the 29 baseline-only unit IDs, 21 came from those 18 functions (two had parametrized IDs); the other eight are old parameter IDs from four retained functions whose cases were renamed or expanded. This distinction matters: a changed parameter ID is not by itself evidence that its behavior was dropped.

The 22 removed function names and the associated changes in history are:

| Change | Baseline-only test functions | Current test coverage or scope change |
| --- | --- | --- |
| [#455](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/455) (`3088dc5`) | `test_device_owner_check_prefers_modern_config_entry_id_and_has_lazy_fallback`; `test_failed_shared_replacement_can_roll_back_without_device_update`; `test_replacement_detaches_only_current_owner_from_shared_device`; `test_shared_identity_change_is_rejected_without_config_mutation`; `test_shared_migration_only_rejects_identity_changes`; `test_shared_owner_acquired_after_preflight_blocks_registry_migration` | Removed compatibility paths for shared-device ownership. Related replacement and same-device migration cases remain; removed obsolete compatibility behavior has no one-for-one equivalent. |
| [#472](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/472) (`93016c0`) | `test_check_rejects_a_fixture_not_selected_for_this_upgrade`; `test_sync_requires_explicit_ha_and_fixture_selections` | Replaced by checks against the official Home Assistant fixture/version selection. |
| [#533](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/533) (`4ed5e5b`) | `test_upgrade_path_guard_accepts_both_manifests`; `test_upgrade_path_guard_accepts_fixture_only_change` | Replaced by exact managed-baseline and individual managed-document change cases. |
| [#541](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/541) (`d2098a3`) | `test_upgrade_workflow_keeps_pytest_temporary_files_outside_checkout` | Duplicate compatibility checks were removed in favor of resolving the full stack in PR CI. |
| [#574](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/574) (`66d4bf9`) | `test_accepted_terminal_conclusions_remain_allowed` | Replaced by checks that reject non-success, missing, pending and stale required results. |
| [#582](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/582) (`62a39de`) | `test_probe_cleanup_skips_disconnected_temporary_client`; `test_connect_validation_skips_disconnected_unregistered_client` | Replaced by confirmed teardown and lease-ownership coverage. |
| [#591](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/591) (`a568516`) | `test_retry_wait_is_woken_by_a_fresh_advertisement` | Replaced by route reappearance/change, retry-floor and fallback coverage. |
| [#593](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/593) (`ee6c85a`) | `test_render_body_links_actual_commits_and_lists_changed_tests` | Replaced by grouped conventional-commit ordering and omission of empty categories. |
| [#612](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/612) (`bf4c212`) | `test_device_registry_metadata_refreshes_when_settings_arrive`; `test_gold_disabled_optional_control_is_pending_review_not_na`; `test_validated_registry_version_accepts_only_bcd_and_non_zero` | Replaced by decoded revision bindings, consistent revision identity, unusable-version omission and every-byte contract cases. |
| [#643](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/643) (`e512b34`) | `test_unverified_profiles_do_not_apply_r600_semantic_rules` | Replaced by explicit authorization of semantic validation. |
| [#644](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/644) (`4ddbd70`) | `test_compatibility_version_is_explicit` | Replaced by HACS minimum-version accept, reject and malformed-value cases. |
| [#652](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/652) (`54e1810`) | `test_s500_and_s700_are_rejected` | S700 v2 became passive/opt-in; current tests reject S500 and other S700 revisions and cover the passive/opt-in routes. |

The four retained functions with old parameter IDs are `test_capability_snapshot_is_strict_and_discards_unrecognized_fields` (formerly unparameterized, now 16 cases), `test_failed_connect_has_terminal_typed_event` (validation-stage label changed and more failure paths added), `test_loader_rejects_unsafe_or_unbounded_declarations` (error labels added to four IDs), and `test_onboard_dispatches_candidate_through_separate_grant_consents` (final boolean added to IDs and an inconclusive case added). The exact eight old IDs are: the unparameterized capability test; `test_failed_connect_has_terminal_typed_event[bad_services-gatt_setup-UnsupportedDeviceError]`; `test_loader_rejects_unsafe_or_unbounded_declarations[change0]` through `[change3]`; and `test_onboard_dispatches_candidate_through_separate-grant-consents[answers0-expected_writes0-pass]`, `[answers1-expected_writes1-pass]`, and `[answers2-expected_writes2-skipped]`. Current IDs retain the capability prefix with 16 explicit parameter suffixes, use `gatt_validation` and five additional connect-failure cases, include loader error labels, and include a final result boolean plus an inconclusive onboarding case. The path moves were normalized using the #516/#530 history, `tests/hil/nodeid-map-issue-336.txt`, and earlier git rename/name history; parametrization suffixes and multiplicity were preserved.

The four baseline-only real-Home-Assistant IDs are `test_device_registry_metadata_refreshes_when_settings_arrive`, `test_failed_shared_replacement_can_roll_back_without_device_update`, `test_shared_identity_change_is_rejected_without_config_mutation`, and `test_shared_owner_acquired_after_preflight_blocks_registry_migration`. These are tied to the shared-device compatibility paths removed in #455 (`3088dc5e`). Three of those historical cases were skipped in the baseline run; all three skip reasons were exactly `This Home Assistant version stores one device per config entry` (two at helper line 1518 and one at line 1784). The fourth was collected and passed. There are no skipped IDs among the 102 common HA identities.

Current canonical sorted node-ID inventories have SHA-256 values:

| Inventory | SHA-256 |
| --- | --- |
| Baseline unit/simulation, 1,909 IDs | `66bc2894639ee7d5f44bc79837697341b3138df5048ce55e31e5008efdacd5ac` |
| Current unit/simulation, 3,244 IDs | `d929b82168e1ac6cc0be19e840195637ed98de0c73b2dda11c9125024f92f01d` |
| Baseline Home Assistant, 106 IDs | `ab0b3249cd4b496d733e6e6f8ae8cbeef1f885df3c4cef056ff97e29d98f723e` |
| Current Home Assistant, 311 IDs | `9d01eda1aff1dcefa8599775ebeced1e68c5979c0b883589d02cf7d8ce60ddbc` |

Current local full-suite runs passed: 3,244 unit/simulation tests in 256.47 seconds and 311 Home Assistant harness tests in 54.73 seconds. Both showed five dependency deprecation warnings (Home Assistant's `HomeAssistantApplication` inheritance and `backoff` use of `asyncio.iscoroutinefunction`); neither had failures or skips. For the exact-head CI reconciliation, the current hosted run's 3,171 remaining-unit and 73 HIL-review JUnit identities were compared with local collection as `(classname, name)` pairs: the union has exactly 3,244 unique identities, and local current collection has zero missing and zero extra identities. The repository's shard-uniqueness validator passed. The baseline has no available JUnit artifact for this reconciliation.

Hosted CI run [51705542315](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/runs/51705542315) completed successfully for exact SHA `ec7b5729a2a66777a00fb91ec73b0f917e41333b`. Quality checks, Release validation, Short validation checks, the real Home Assistant lifecycle harness, both unit/simulation shards and the aggregate Python/tests/release job all succeeded. The two JUnit shards contain 3,171 and 73 cases; the repository shard validator accepted their union of 3,244 unique `(classname, name)` identities with no duplicates. The exact-head coverage artifact reports 6,173/6,173 statements and 1,718/1,718 branches (100%). This confirms coverage for the measured repository suite, not completeness of every conceivable behavior or physical BLE behavior.

### Test-cost snapshot

At the pinned baseline and current SHA `ec7b572`, timing was measured on the same container and Python 3.14.10. Runs were serialized, alternated baseline/candidate order, discarded one warm-up per revision and suite, then collected three complete passing repetitions per revision and suite. `pytest --durations=0 --durations-min=0` recorded call durations. The table gives medians; ranges are the three measured observations. “Common calls” sums pytest call time only for the common normalized IDs (1,880 unit/simulation and 102 HA IDs); it excludes fixture setup/teardown and is not end-to-end wall time.

| Suite / revision | Collected IDs | Pytest total median (range), seconds | Process wall median, seconds | Common-ID call median (range), seconds |
| --- | ---: | ---: | ---: | ---: |
| Unit/simulation baseline | 1,909 | 95.45 (95.00–96.87) | 99.915 | 76.61 (76.09–77.88) |
| Unit/simulation `ec7b572` | 3,244 | 246.63 (246.51–247.28) | 251.333 | 101.20 (101.15–101.83) |
| Home Assistant baseline | 106 (103 passed, 3 skipped) | 62.56 (62.35–62.81) | 66.701 | 58.63 (58.48–58.77) |
| Home Assistant `ec7b572` | 311 | 52.94 (52.46–62.55) | 57.428 (56.124–66.583) | 33.80 (33.65–39.84) |

The unit/simulation common-ID call median is about 32% higher at the candidate; the common HA call median is lower. This is descriptive only: dependency versions differ (notably Home Assistant 2026.10.4 vs 2026.11.3 and coverage 7.16.2 vs 7.18.0), common identities can exercise changed implementation, and setup/collection and workloads are not controlled independently. The final candidate HA repetition was notably slower than its first two; no cause was isolated. No causal speed or regression claim follows from these measurements.

The #437 handoff separately reports three runs of an exact 67-test codec/stream/synthetic-Gold selection at 12.00/11.96/12.12 seconds and four HA lifecycle/service cases at 9.13/9.19/9.33 seconds. It gives Gold call time 3.99–4.22 seconds, HA fixture setup 0.16–0.17 and call 0.17–0.18 seconds, and a focused HA probe call of 25.14 and 25.07 seconds. Logs describe waiting for first valid status and a readiness timeout, but exact selection evidence and raw artifacts were unavailable, so these numbers remain historical context, not part of this comparison. The handoff also labels its full run cold-cache; that sample is outside the repeated timing set.

## Selected mutation evidence

The mutations below were applied separately to baseline and current candidate source, only for the selected test invocation. Each selected test passed before mutation, detected the mutant where indicated, and passed after source restoration. The runner compiled each modified Python file, used per-invocation pytest basetemp/cache paths and confirmed a clean restoration. All 16 revision/mutation cases completed without timeout or incidental import/syntax failure. This was a targeted audit sample, not a general mutation score; the tests are synthetic and say nothing about physical R600 behavior.

| Mutation | Selected behavioral check | Baseline | Current candidate | What the test asserts |
| --- | --- | --- | --- | --- |
| M1: remove frame checksum rejection | `test_reject_checksum`; `test_invalid_checksum_is_discarded_and_next_frame_recovers` | Killed | Killed | Invalid packets must be rejected while decoding continues to a later valid frame. |
| M2: truncate settings flags to the low nibble | Existing flag-preservation cases; candidate also runs `test_settings_updates_exhaustively_preserve_untouched_bits` | Killed (2 checks) | Killed (3 checks) | Untouched/unknown flag bits survive settings changes; the candidate's exhaustive assertion detected expected values 160 and 16 becoming zero. |
| M3a: remove generation equality, retain client identity | `test_callback_factories_ignore_stale_generation_and_client_mismatch` | Killed | Killed | A stale callback from an earlier generation on the same client must not alter current notification state. |
| M3b: remove both generation and identity checks | Same selected callback test | Killed | Killed | Status/count assertions reject callbacks from a stale session. |
| M4: poll status before the snapshot/write guard | `test_noop_cannot_bypass_snapshot_guards[semantic-output]` | Killed | Killed | A semantic no-op must not trigger an extra GATT write; the mutant produced one where zero was expected. |
| M5: force final restoration to confirmed | `test_output_review_without_final_restoration_confirmation_stays_unqualified` | Killed | Killed | Without final restoration evidence, the synthetic result cannot be qualified as Silver. |
| M6: remove trace-metadata route comparison | Baseline: `test_higher_tier_review_rejects_trace_from_another_route`; candidate: `test_review_trace_operation_requires_matching_metadata_and_event_routes[metadata-only]`, `test_public_archive_metadata_only_route_mismatch_is_not_reviewable`, plus event-only and positive cases | **Survived** the baseline selected test, reproducing the historical #437 gap | Killed by both metadata-only checks; event-only and positive controls passed | Review requires metadata and event routes to match the selected route. |
| M7: remove evidence-digest comparison | `test_physical_review_binds_every_evidence_file` | Killed | Killed | A review cannot be reused after a bound evidence file changes. |

The #437 handoff reported six of its seven selected mutations detected and one route-metadata mutation survived. This rerun reproduces that baseline survivor and shows that current candidate tests detect it. The original prediction that a generation-only mutation might survive was not borne out: the callback test advances to generation three, then invokes a generation-two callback using the same client and checks that the current notification count remains zero.

Mutation edits were exact, one-at-a-time source changes. M1 deleted `if xor_checksum(frame) != 0: raise InvalidChecksumError("Notification XOR checksum is invalid")`. M2 changed `flags = current.raw_flags` to `flags = current.raw_flags & 0x0F`. M3a removed only the `generation != self._active_session_generation` return guard; M3b also removed the client identity guard (candidate callback predicate changed from `generation == client.active_session_generation and client._client is expected_client` to `True`). M4 inserted `await self.async_request_status()` before the output guard in baseline `client.py`, or `await owner.async_request_status()` before candidate AC/DC policy and snapshot checks in `device_client/commands.py`. M5 replaced the input-derived final restoration confirmation with `final_confirmed = True` (candidate replaced `_wizard._confirm(...)` with `True`). M6 deleted `or trace.get("observed_route") != route` in the baseline `scripts/hil/review_wizard.py` and candidate `scripts/hil/_review/wizard/core.py`. M7 deleted the `evidence_sha256` versus `digest_manifest` mismatch clause in baseline `scripts/validate_hil_qualification.py` and candidate `scripts/hil/_qualification/validation/review_core.py`.

M6's baseline survivor does not show that the incorrect route was qualified: its original fixture also mismatches the event route, so the remaining event-route guard refuses qualification and leaves the matrix unchanged. Candidate metadata-only and event-only checks isolate the two route bindings. M7 was initially aimed at a digest guard outside the selected execution path; investigation showed the test uses `scripts/validate_hil_qualification.py`. That first attempt was restored and excluded; the corrected M7 above was run against the actual validator path and detected on both revisions. The final 16-case campaign used the corrected target and had no timeout.

## Structural comparison

The repository's `scripts.quality_audit` policy was run locally against both pinned trees at current candidate SHA `ec7b572`, using the same Radon 6.0.1, Vulture 2.16 and Pylint 4.2.0 analyzers. The owned-source inventory contains 557 files (289 integration/scripts, 268 tests), SHA-256 `c111090b603a5f6f7e2b2ab9d6ddb3de44fb687812d0eb2b689f443d855193ea`.

Current approved source budgets are 600 physical lines per integration/scripts module and 1,000 per test module; inclusive AST function spans are limited to 200 lines in integration/scripts and 300 in tests. The candidate has no module or function over these budgets and the exception table is empty. Largest candidate modules are `custom_components/allpowers_ble/device_client/core.py` at 599/600, `scripts/repository/quality/validate_workflow_contracts.py` at 600/600 and `tests/ha_stubs.py` at 1,000/1,000. Largest candidate spans are 200/200 for `_write_hil_pr_handoff` and 299/300 in tests.

Applying today's size/span checker retroactively to the baseline is only a comparison aid: that revision had neither the current checker nor these budgets. It contains three integration modules, 15 script modules and 13 test modules above today's respective size defaults; five integration, 29 script and 11 test functions exceed today's span limits. The largest examples are baseline `client.py` at 3,204 lines, `scripts/hil/evidence.py` at 5,481 lines, `tests/test_hil_cli.py` at 9,987 lines, `async_probe_device` at 296 lines, `verify_public_archive` at 1,606 lines and `_standard_tier_suite_archive` at 554 lines. These are measurements under a later rule, not historical violations.

Static analyzer counts are advisory and do not have a target of zero. Radon C-or-higher blocks changed 184→436 (409 added, 157 removed by stable path/name/rank); Vulture candidates changed 121→108 (78 added, 91 removed); Pylint structural findings changed 320→629 (628 added, 319 removed). The Pylint integration/scripts subset changed 87→0, tests 36→49, and duplicate-code findings 197→580. Splitting cohesive responsibilities into packages increased discoverable blocks and can expose duplicated test patterns; dynamic Home Assistant/pytest registration also creates false positives. These counts do not establish that total complexity or maintainability improved. Candidate integration typing separately passed `mypy custom_components/allpowers_ble` across 61 source files with no diagnostics.

For the partial issue mapping: current source-size and span checks correct the baseline's retroactively measured over-budget modules/functions (candidate has no overages, and the exception table remains empty); current Pylint integration/scripts structural findings are zero versus 87 at baseline. The analyzer increases in Radon, test Pylint and duplicate-code findings remain advisory maintainability observations, not failures under a zero threshold. They merit human review, especially because test registration is dynamic and the candidate divides responsibilities across packages. The historical #437 handoff separately attributes 294 diagnostics to scripts (21 files) and 2,307 to tests (54 files) in distinct typing runs, with imported diagnostics excluded; exact per-run historical logs were not available, and this report does not regenerate those two inventories. Candidate integration mypy is a separate, current pass, not evidence that the historical scripts/tests findings are resolved.

The candidate evidence is pinned to `ec7b572`; it does not requalify later or future changes. Open BLE/runtime issues #414 (background task termination), #415 (GATT initialization/recovery), #564 (maintenance retries) and #565 (reconnect retries) remain outside this audit and may affect a future candidate. Issue #571 is closed and is outside this report's scope.

## Reproduction commands

Commands below were run from each pinned checkout with a Python 3.14.10 environment. Set `RUN_DIR` to a new empty directory for each pytest invocation; the runner used distinct basetemp and cache directories for every collection, test, mutation and timing call.

```sh
RUN_DIR="$(mktemp -d)"
USE_REAL_HOMEASSISTANT=0 pytest --ignore=tests/homeassistant --collect-only -q \
  --basetemp="$RUN_DIR/tmp" -o "cache_dir=$RUN_DIR/cache"
RUN_DIR="$(mktemp -d)"
USE_REAL_HOMEASSISTANT=1 pytest tests/homeassistant --collect-only -q \
  --basetemp="$RUN_DIR/tmp" -o "cache_dir=$RUN_DIR/cache"
RUN_DIR="$(mktemp -d)"
USE_REAL_HOMEASSISTANT=0 pytest --ignore=tests/homeassistant \
  --basetemp="$RUN_DIR/tmp" -o "cache_dir=$RUN_DIR/cache"
RUN_DIR="$(mktemp -d)"
USE_REAL_HOMEASSISTANT=1 pytest tests/homeassistant \
  --basetemp="$RUN_DIR/tmp" -o "cache_dir=$RUN_DIR/cache"
python -m scripts.quality_audit run --source-root . \
  --audit-sha ec7b5729a2a66777a00fb91ec73b0f917e41333b \
  --baseline-sha 838a96c643db532560ccbfa4c8349ba0feeebe71 \
  --output-dir "$RUN_DIR/structural-audit"
python scripts/check_module_sizes.py --root .
python -m mypy custom_components/allpowers_ble
python -m scripts.sync_ha_test_deps --check
```

The inventory comparison sorts the raw collected node IDs, applies the recorded path-move map, preserves parametrization suffixes/multiplicity, then hashes the canonical newline-delimited lists. For each mutation, run the selected fully qualified node IDs listed in the matrix (their revision-specific paths are recorded in the raw campaign logs), first unchanged, then with only that mutation, then unchanged again, always setting `USE_REAL_HOMEASSISTANT=0` and unique `--basetemp="$RUN_DIR/tmp" -o "cache_dir=$RUN_DIR/cache"`. Each modified file was compiled with `python -m py_compile` before the mutant test invocation. Each invocation had a 120-second limit; source was restored in a `finally` path and git status verified clean after each case. Timing used the full-suite commands above plus `--durations=0 --durations-min=0`; each repetition had a new basetemp/cache, one discarded warm-up, then three measured runs per suite/revision in alternating order.

## Historical #437 context and limits

The #437 handoff records Python 3.14.10, uv 0.13.5, Home Assistant 2026.10.4, pytest 9.0.3 and the Home Assistant fixture 0.13.375. It reports 1,909 unit/simulation passes with 4,652/4,652 statements and 1,416/1,416 branches; 103 real Home Assistant passes and three skips due to that HA version's one-device-per-config-entry limitation; 58 configuration tests; 121 merge-gate tests; and clean integration mypy across 30 files. It also records historical diagnostics from separate scripts/test typing runs. These are handoff-reported historical outcomes, not re-executed values in this report.

No physical device was connected or exercised. HIL mutation cases are synthetic. CI artifacts and local tests establish only the assertions and test identities they contain; they do not prove BLE transport behavior, device firmware behavior, live Home Assistant operation, complete #391 acceptance, or final-candidate safety. There is no overall mutation score here, and static findings need human review.

This document contributes partial evidence to #391's comparative-structure, selected behavioral-assurance and inventory/cost areas. It does not close #391 or certify an R600 candidate.
