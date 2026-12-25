# Issue #391 comparative baseline: #437 handoff and current `devel`

**Status:** partial evidence for issue #391, not completion of its acceptance criteria.

This report compares the repository state used for the December 2, 2026 #437 handoff with the exact software reference selected for this comparison, `ec7b572`. It covers test inventory, selected mutation evidence, static structure, risk-to-test mapping, a cautious test-cost snapshot, and exact-revision validation. It does not complete the broader #391 audit, qualify a physical R600, or accept a final hardware candidate.

## Revisions and evidence sources

| Role | Commit | Tree |
| --- | --- | --- |
| #437 baseline | `838a96c643db532560ccbfa4c8349ba0feeebe71` | `61cc644d385c458f713eb918307e48992451159b` |
| Software reference (user-selected) | `ec7b5729a2a66777a00fb91ec73b0f917e41333b` | `e3aa9864f37989a50329f0b23adc4d1f6747fd01` |

The software reference is `ec7b5729a2a66777a00fb91ec73b0f917e41333b`, tree `e3aa9864f37989a50329f0b23adc4d1f6747fd01`, parent `099aa57031cc5facab1e63a4635a5f17ca6c2dd0`. The user selected this revision as a software evidence reference. Commits `3d6ce10`, `099aa57` and `ec7b572` landed after comparison point `ccc6d748`; they update translations and user documentation, add options-validation and documentation-assets tests, and refine repository quality tooling. All current inventories, structural audit, local checks and CI results below are pinned to this revision. It is not a claim that `ec7b572` is a final public release or a physically qualified R600 candidate.

The #437 handoff is documented in [issue #437](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/437) and its discussion. Its original `issue-437-evidence/` directory, including raw node IDs, exact historical mutation diffs, full runner/results logs, profiler output, typing inventories, dependency-resolution logs, CPU/memory snapshots, baseline JUnit, and the exact 67-test/4-test focused selections, was not available in the checked workspace. Historical figures below are therefore attributed to the handoff, not represented as independently reproduced raw artifacts. Current raw audit, test, timing and mutation artifacts were kept under `/tmp/bright-dragonfly-391-followup/` during this analysis and are not part of this documentation change.

| Historical evidence item | What was available and regenerated here | What remains unavailable |
| --- | --- | --- |
| Raw node-ID inventories | Both revisions and both pytest modes were recollected; exact counts, lost IDs, parameter mappings and canonical hashes are in this report. | Original `issue-437-evidence` inventory files were absent. |
| Mutation source/results | All selected mutations were reconstructed from their stated behavior and rerun on both trees; the exact source edits and node IDs are recorded below. | Original mutation runner and `results.json` could not be recovered. The rerun does not establish that its edits byte-for-byte match the lost historical mutations. |
| Profile output | New pytest `--durations=0` call-time measurements were collected for the controlled suite comparison. | Historical `profile.json` and focused-profile raw logs are unavailable; call-time sums are not a replacement for a profiler trace. |
| Typing inventories | Plain candidate mypy was rerun separately over integration (61 files) and `scripts tests` (496 files); both passed without diagnostics. | Historical `typing.json` and its separate scripts/tests inventories are unavailable; the reported 294/2,307 diagnostics remain handoff-only and are not represented as fixed by the candidate run. |
| Dependencies | Baseline environment was reconstructed from `requirements_test.txt` at the handoff cutoff; candidate HA/fixture synchronization and package versions were checked. | Original `dependencies.log` is unavailable. |
| Machine evidence | Current CPU, OS, memory, container and Dev Container indicators were measured/recorded. | Historical CPU/memory records from #437 are absent. |
| JUnit and focused timing selections | Current unit-shard JUnit artifacts were downloaded/reconciled; HA counts were checked against job logs and local IDs. | No baseline JUnit is available; current HA JUnit is generated but not retained as a downloadable artifact; exact old 67/4 test selections cannot be reconstructed. |

The environment was Linux 7.0.14-12-pve, glibc 2.36, Intel Core i7-6700 at 3.40 GHz (8 logical CPUs); the memory snapshot reported 32,613,548 kB total and 17,372,240 kB available. Container detection was confirmed independently by `/.dockerenv`; Dev Container metadata was also confirmed independently (`REMOTE_CONTAINERS=true` and `REMOTE_CONTAINERS_IPC` present). Both checkouts used Python 3.14.10. The baseline venv used uv 0.13.5, Home Assistant 2026.10.4, pytest 9.0.3, pytest-cov 7.1.0, coverage 7.16.2, mypy 2.4.1, Radon 6.0.1, Vulture 2.16, Pylint 4.1.4 and Ruff 0.17.6. The candidate used uv 0.13.6, Home Assistant 2026.11.3, pytest 9.0.3, pytest-cov 7.1.0, coverage 7.18.0, mypy 2.4.1, Radon 6.0.1, Vulture 2.16, Pylint 4.2.0 and Ruff 0.17.7. `scripts.sync_ha_test_deps --check` passed for the candidate and confirmed its Home Assistant and fixture selections are synchronized. The baseline environment was installed from `requirements_test.txt` with the historical cutoff `2026-12-02T13:28:31Z`; the separately named `pytest-homeassistant-custom-component` distribution was not reported by candidate importlib metadata, so no candidate package version is asserted for it.

## Test inventory and coverage

Collections were regenerated with Python 3.14.10 and pytest 9.0.3. Unit/simulation collection used `USE_REAL_HOMEASSISTANT=0` and excluded `tests/homeassistant`; the real Home Assistant harness used `USE_REAL_HOMEASSISTANT=1` and collected `tests/homeassistant`. IDs were compared after normalizing historical module moves, retaining parametrization suffixes and multiplicity.

| Suite | #437 baseline collected | Current `devel` collected | Common normalized IDs | Baseline only | Current only |
| --- | ---: | ---: | ---: | ---: | ---: |
| Unit and simulation | 1,909 | 3,244 | 1,880 | 29 | 1,364 |
| Real Home Assistant harness | 106 | 311 | 102 | 4 | 209 |

The baseline had 1,187 test-function definitions; current `devel` has 1,891. Twenty-two baseline test functions no longer have a same-name counterpart after path normalization (18 unit/simulation and 4 Home Assistant). Of the 29 baseline-only unit IDs, 21 came from those 18 functions (two had parametrized IDs); the other eight are old parameter IDs from four retained functions whose cases were renamed or expanded. This distinction matters: a changed parameter ID is not by itself evidence that its behavior was dropped. The collection arithmetic reconciles exactly: 1,880 + 29 = 1,909; 1,880 + 1,364 = 3,244; 102 + 4 = 106; and 102 + 209 = 311.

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

The eight baseline-only IDs from four retained functions are listed with their exact candidate cases below. This corrects the old-ID interpretation: baseline onboarding had two IDs, not three, and `bad_services` is the one connect case whose stage label changed (the other five IDs are unchanged). The capability test changed from one unparameterized ID to 16 explicit cases; the loader retained all four `changeN` cases with explanatory IDs; onboarding retained its two cases and added an inconclusive one.

| Function | Baseline-only ID(s) | Current candidate ID(s) |
| --- | --- | --- |
| `test_capability_snapshot_is_strict_and_discards_unrecognized_fields` | `tests/test_hil_cli.py::test_capability_snapshot_is_strict_and_discards_unrecognized_fields` | Prefix `tests/hil/cli/test_capabilities.py::test_capability_snapshot_is_strict_and_discards_unrecognized_fields` with suffixes `[0.2-2-True-True-expected0]`, `[0xF1-241-True-True-expected1]`, `[None-241-True-True-expected2]`, `[0.0-0-True-True-expected3]`, `[None-None-True-True-expected4]`, `[0xF1-241-False-True-expected5]`, `[0xF1-241-True-False-expected6]`, `[0xF1-242-True-True-None]`, `[2.1-21-True-True-None]`, `[0x01-1-True-True-None]`, `[0.1-True-True-True-None]`, `[0.1-1.0-True-True-None]`, `[0.1-256-True-True-None]`, `[0.1-None-True-True-None]`, `[0xf1-241-True-True-None]`, `[192.168.1.25-241-True-True-None]`.
| `test_failed_connect_has_terminal_typed_event` | `tests/test_hil_capture.py::test_failed_connect_has_terminal_typed_event[bad_services-gatt_setup-UnsupportedDeviceError]` | `tests/hil/capture/test_client_trace.py::test_failed_connect_has_terminal_typed_event[bad_services-gatt_validation-UnsupportedDeviceError]`. The other five suffixes, unchanged, are `missing-device_selection-DeviceNotFoundError`, `unsupported-model_support-UnsupportedDeviceError`, `bleak-gatt_connection-FakeBleakError`, `timeout-gatt_connection-TimeoutError`, and `cancel-gatt_connection-CancelledError`.
| `test_loader_rejects_unsafe_or_unbounded_declarations` | `tests/test_hil_scenarios.py::test_loader_rejects_unsafe_or_unbounded_declarations[change0]`; `[change1]`; `[change2]`; `[change3]` | Prefix `tests/hil/scenarios/test_planning.py::test_loader_rejects_unsafe_or_unbounded_declarations` with suffixes `[change0-Unsupported scenario schema version]`, `[change1-Invalid scenario suite or mode]`, `[change2-Scenario timeout must be bounded to 1-86400 seconds]`, `[change3-Unsupported scenario action]`.
| `test_onboard_dispatches_candidate_through_separate_grant_consents` | `tests/test_hil_cli.py::test_onboard_dispatches_candidate_through_separate_grant_consents[answers0-expected_writes0-pass]`; `[answers1-expected_writes1-skipped]` | Prefix `tests/hil/scenarios/test_output_safety.py::test_onboard_dispatches_candidate_through_separate_grant_consents` with suffixes `[answers0-expected_writes0-pass-False]`, `[answers1-expected_writes1-skipped-False]`, `[answers2-expected_writes2-inconclusive-True]`.

The path moves were normalized using the #516/#530 history, `tests/hil/nodeid-map-issue-336.txt`, and earlier git rename/name history; parametrization suffixes and multiplicity were preserved.

The four baseline-only real-Home-Assistant IDs are `test_device_registry_metadata_refreshes_when_settings_arrive`, `test_failed_shared_replacement_can_roll_back_without_device_update`, `test_shared_identity_change_is_rejected_without_config_mutation`, and `test_shared_owner_acquired_after_preflight_blocks_registry_migration`. The three shared-device compatibility tests were removed with #455 (`3088dc5e`); the metadata-refresh case is tied to #612 (`bf4c212`). In the baseline HA rerun, the three #455 cases each skipped under the one-device-per-entry constraint: the two tests that call `_setup_cross_entry_device` skipped at helper line 1518 and `test_shared_owner_acquired_after_preflight_blocks_registry_migration` skipped at line 1784. The metadata-refresh ID passed. All three skip messages were exactly `This Home Assistant version stores one device per config entry`. There are no skipped IDs among the 102 common HA identities.

Current canonical sorted node-ID inventories have SHA-256 values:

| Inventory | SHA-256 |
| --- | --- |
| Baseline unit/simulation, 1,909 IDs | `66bc2894639ee7d5f44bc79837697341b3138df5048ce55e31e5008efdacd5ac` |
| Current unit/simulation, 3,244 IDs | `d929b82168e1ac6cc0be19e840195637ed98de0c73b2dda11c9125024f92f01d` |
| Baseline Home Assistant, 106 IDs | `ab0b3249cd4b496d733e6e6f8ae8cbeef1f885df3c4cef056ff97e29d98f723e` |
| Current Home Assistant, 311 IDs | `9d01eda1aff1dcefa8599775ebeced1e68c5979c0b883589d02cf7d8ce60ddbc` |

Current local full-suite runs passed: 3,244 unit/simulation tests in 256.47 seconds and 311 Home Assistant harness tests in 54.73 seconds. Both showed five dependency deprecation warnings (Home Assistant's `HomeAssistantApplication` inheritance and `backoff` use of `asyncio.iscoroutinefunction`); neither had failures or skips. The baseline HA suite was rerun to identify the skip IDs: 106 collected, 103 passed, 3 skipped in 62.04 seconds. This supplemental run is outside the three-run timing sample. For the exact-head CI reconciliation, the current hosted run's 3,171 remaining-unit and 73 HIL-review JUnit identities were compared with local collection as `(classname, name)` pairs: the union has exactly 3,244 unique identities, and local current collection has zero missing and zero extra identities. The repository's shard-uniqueness validator passed. The real-HA CI job collected 311 and reported 311 passed in 45.08 seconds. It wrote `junit-real-ha.xml` during the job, but the run exposes no HA JUnit artifact; downloadable artifacts are the two unit shards and coverage. Therefore its run count was reconciled with the 311 locally collected IDs, while exact remote HA IDs could not be compared. The baseline has no JUnit artifact either.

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

Hosted timings are context, not part of the comparable local sample. The #437 handoff reports that [PR #443 checks](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/443/checks) passed on merge revision `e04837ba893499b5967974ff7673b2b4958d2e36`, whose tree matched the audit; the resulting `devel` SHA had no check runs of its own. The #437 tree workflow ran its parallel test/lint steps within one job, while current `devel` uses separate unit-shard jobs (`pytest -n 4 --dist=loadfile`) and a dedicated real-HA job. Current hosted job times therefore include different runner scheduling and parallelism. The current HA job time above is reported for traceability, not compared as a speed claim against the historical local 69.63-second process time or the single earlier PR #435 CI lane durations (63.93 seconds unit, 60.69 seconds HA).

## Selected mutation evidence

The mutations below were applied separately to baseline and current candidate source, only for the selected test invocation. Each selected test passed before mutation, detected the mutant where indicated, and passed after source restoration. The runner compiled each modified Python file, used per-invocation pytest basetemp/cache paths and confirmed a clean restoration. All 16 revision/mutation cases completed without timeout or incidental import/syntax failure. This was a targeted audit sample, not a general mutation score; the tests are synthetic and say nothing about physical R600 behavior.

| Mutation | Selected behavioral check | Baseline | Current candidate | What the test asserts |
| --- | --- | --- | --- | --- |
| M1: remove frame checksum rejection | Base: `tests/test_protocol_codec.py::test_reject_checksum`; `tests/test_stream_decoder.py::test_invalid_checksum_is_discarded_and_next_frame_recovers`. Candidate: `tests/protocol/test_protocol_codec.py::test_reject_checksum`; `tests/protocol/test_stream_decoder.py::test_invalid_checksum_is_discarded_and_next_frame_recovers`. | Killed | Killed | Invalid packets must be rejected while decoding continues to a later valid frame. |
| M2: truncate settings flags to the low nibble | Base: `tests/test_protocol_codec.py::test_settings_update_preserves_unknown_bits`; `tests/test_client_logic.py::test_sequential_settings_commands_preserve_unknown_bits`. Candidate: `tests/protocol/test_protocol_codec.py::test_settings_update_preserves_unknown_bits`; `tests/protocol/test_protocol_codec.py::test_settings_updates_exhaustively_preserve_untouched_bits`; `tests/_client_logic/test_command_safety.py::test_sequential_settings_commands_preserve_unknown_bits`. | Killed (2 checks) | Killed (3 checks) | Untouched/unknown flag bits survive settings changes; candidate exhaustive assertions detect expected values 160 and 16 becoming zero. |
| M3a: remove generation equality, retain client identity | Base: `tests/test_client_runtime.py::test_session_generation_rejects_stale_disconnect_and_notifications`; candidate: `tests/_client_runtime/test_transactions.py::test_session_generation_rejects_stale_disconnect_and_notifications`. | Killed; final count assertion observed `1`, expected `0` | Killed; final count assertion observed `1`, expected `0` | A stale callback from an earlier generation on the same client must not alter current notification state. |
| M3b: remove both generation and identity checks | Same exact test IDs as M3a above. | Killed; stale status assertion observed a status, expected none | Killed; stale status assertion observed a status, expected none | Stale-session notifications and disconnect callbacks cannot affect the active session. |
| M4: poll status before the snapshot/write guard | Base: `tests/test_client_logic.py::test_noop_cannot_bypass_snapshot_guards[semantic-output]`; candidate: `tests/_client_logic/test_transactions.py::test_noop_cannot_bypass_snapshot_guards[semantic-output]`. | Killed | Killed | A semantic no-op must not trigger an extra GATT write; the mutant produced one where zero was expected. |
| M5: force final restoration to confirmed | Base: `tests/test_hil_import.py::test_output_review_without_final_restoration_confirmation_stays_unqualified`; candidate: `tests/hil/review/test_provenance.py::test_output_review_without_final_restoration_confirmation_stays_unqualified`. | Killed | Killed | Without final restoration evidence, the synthetic result cannot be qualified as Silver. |
| M6: remove trace-metadata route comparison | Base selected ID: `tests/test_hil_import.py::test_higher_tier_review_rejects_trace_from_another_route`. Candidate mutant IDs: `tests/hil/qualification/routes/test_trace_route_binding.py::test_review_trace_operation_requires_matching_metadata_and_event_routes[metadata-only]` and `tests/hil/review/test_provenance.py::test_public_archive_metadata_only_route_mismatch_is_not_reviewable`; event-only control `tests/hil/qualification/routes/test_trace_route_binding.py::test_review_trace_operation_requires_matching_metadata_and_event_routes[events-only]` and positive control `tests/hil/qualification/routes/test_trace_route_binding.py::test_review_trace_operation_requires_matching_metadata_and_event_routes[positive]` were run separately. | **Survived** the baseline selected test, reproducing the historical #437 gap | Killed by both metadata-only checks; event-only and positive controls passed | Review requires metadata and event routes to match the selected route. |
| M7: remove evidence-digest comparison | Base: `tests/test_hil_qualification_validator.py::test_physical_review_binds_every_evidence_file`; candidate: `tests/hil/qualification/validation/test_review.py::test_physical_review_binds_every_evidence_file`. | Killed | Killed | A review cannot be reused after a bound evidence file changes. |

The #437 handoff reported six of its seven selected mutations detected and one route-metadata mutation survived. This rerun reproduces that baseline survivor and shows that current candidate tests detect it. The first M3 test named in the handoff mapping was the wrong callback-factory test and did not contain the reported generation-three/count assertion. M3a and M3b were therefore rerun against the original #437 session-generation test on both revisions. Both mutants were detected: M3a fails the final notification-count assertion (`1`, expected `0`); M3b fails the stale-notification status assertion. The original prediction text about a generation-only mutant surviving has been removed. Before and after controls passed, the edited source byte digest was restored, and the unchanged test passed again. Detailed raw logs remain in the temporary audit workspace and are not part of this documentation change.

The following source diffs record the exact mutation forms applied independently in the baseline and candidate trees. For M3a/b and M4–M7, the paths differ by revision as stated in the labels; no diff was committed.

M1 (both revisions, `custom_components/allpowers_ble/protocol/codec.py`):
```diff
-    if xor_checksum(frame) != 0:
-        raise InvalidChecksumError("Notification XOR checksum is invalid")
```

M2 (both revisions, same file):
```diff
-    flags = current.raw_flags
+    flags = current.raw_flags & 0x0F
```

M3a, baseline (`custom_components/allpowers_ble/client.py`):
```diff
-            if generation != self._active_session_generation:
-                return
```

M3a, candidate (`custom_components/allpowers_ble/device_client/decisions/session.py`):
```diff
-    return (
-        generation == client.active_session_generation
-        and client._client is expected_client
-    )
+    return client._client is expected_client
```

M3b, baseline (`custom_components/allpowers_ble/client.py`), also removes the client identity guard:
```diff
-            if self._client is not expected_client:
-                return
```

M3b, candidate (`custom_components/allpowers_ble/device_client/decisions/session.py`):
```diff
-    return (
-        generation == client.active_session_generation
-        and client._client is expected_client
-    )
+    return True
```

M4 (baseline `custom_components/allpowers_ble/client.py`; candidate `custom_components/allpowers_ble/device_client/commands.py`):
```diff
+        await self.async_request_status()
         async with self._operation_lock:
```

```diff
+    await owner.async_request_status()
     if feature in {ModelFeature.AC_OUTPUT, ModelFeature.DC_OUTPUT}:
```

M5, baseline (`scripts/hil/review_wizard.py`):
```diff
-            final_confirmed = (
-                input(
-                    "  Did you physically confirm the unit returned "
-                    "to its original safe state after this final action? "
-                    "[no/yes] (default no): "
-                )
-                .strip()
-                .lower()
-                == "yes"
-            )
+            final_confirmed = True
```

M5, candidate (`scripts/hil/_review/wizard/tier.py`):
```diff
-        final_confirmed = _wizard._confirm(
-            "  Did you physically confirm the unit returned "
-            "to its original safe state after this final action? "
-            "[no/yes] (default no): "
-        )
+        final_confirmed = True
```

M6 (baseline `scripts/hil/review_wizard.py`; candidate `scripts/hil/_review/wizard/core.py`):
```diff
-            or trace.get("observed_route") != route
```

M7 (baseline `scripts/validate_hil_qualification.py`; candidate `scripts/hil/_qualification/validation/review_core.py`):
```diff
-        or (
-            "evidence_sha256" in review
-            and review.get("evidence_sha256") != digest_manifest
-        )
```

M6's baseline survivor does not show that the incorrect route was qualified: its original fixture also mismatches the event route, so the remaining event-route guard refuses qualification and leaves the matrix unchanged. Candidate metadata-only and event-only checks isolate the two route bindings. M7 was initially aimed at a digest guard outside the selected execution path; investigation showed the test uses `scripts/validate_hil_qualification.py`. That first attempt was restored and excluded; the corrected M7 above was run against the actual validator path and detected on both revisions. The final 16-case campaign used the corrected target and had no timeout.

## Structural comparison

The repository's `scripts.quality_audit` policy was run locally against both pinned trees at current candidate SHA `ec7b572`, using the same Radon 6.0.1, Vulture 2.16 and Pylint 4.2.0 analyzers. The owned-source inventory contains 557 files (289 integration/scripts, 268 tests), SHA-256 `c111090b603a5f6f7e2b2ab9d6ddb3de44fb687812d0eb2b689f443d855193ea`.

Current approved source budgets are 600 physical lines per integration/scripts module and 1,000 per test module; inclusive AST function spans are limited to 200 lines in integration/scripts and 300 in tests. The candidate has no module or function over these budgets and the exception table is empty. Largest candidate modules are `custom_components/allpowers_ble/device_client/core.py` at 599/600, `scripts/repository/quality/validate_workflow_contracts.py` at 600/600 and `tests/ha_stubs.py` at 1,000/1,000. Largest candidate spans are 200/200 for `_write_hil_pr_handoff` and 299/300 in tests.

Applying today's size/span checker retroactively to the baseline is only a comparison aid: that revision had neither the current checker nor these budgets. It contains three integration modules, 15 script modules and 13 test modules above today's respective size defaults; five integration, 29 script and 11 test functions exceed today's span limits. The largest examples are baseline `client.py` at 3,204 lines, `scripts/hil/evidence.py` at 5,481 lines, `tests/test_hil_cli.py` at 9,987 lines, `async_probe_device` at 296 lines, `verify_public_archive` at 1,606 lines and `_standard_tier_suite_archive` at 554 lines. These are measurements under a later rule, not historical violations.

Static analyzer counts are advisory and do not have a target of zero. Radon C-or-higher blocks changed 184→436 (409 added, 157 removed by stable path/name/rank); Vulture candidates changed 121→108 (78 added, 91 removed); Pylint structural findings changed 320→629 (628 added, 319 removed). The Pylint integration/scripts subset changed 87→0, tests 36→49, and duplicate-code findings 197→580. Splitting cohesive responsibilities into packages increased discoverable blocks and can expose duplicated test patterns; dynamic Home Assistant/pytest registration also creates false positives. These counts do not establish that total complexity or maintainability improved. Plain candidate mypy passed over `custom_components/allpowers_ble` (61 files), then separately over `scripts tests` (496 files), with no diagnostics in either invocation. Historical 294 scripts and 2,307 tests diagnostics remain handoff-only because those old inventories were unavailable; the current pass does not reproduce or prove those historical diagnostics resolved.

For the partial issue mapping: current source-size and span checks correct the baseline's retroactively measured over-budget modules/functions (candidate has no overages, and the exception table remains empty); current Pylint integration/scripts structural findings are zero versus 87 at baseline. The analyzer increases in Radon, test Pylint and duplicate-code findings remain advisory maintainability observations, not failures under a zero threshold. They merit human review, especially because test registration is dynamic and the candidate divides responsibilities across packages. The historical #437 handoff separately attributes 294 diagnostics to scripts (21 files) and 2,307 to tests (54 files) in distinct typing runs, with imported diagnostics excluded; exact per-run historical logs were not available, and this report does not regenerate those two inventories. Candidate integration mypy is a separate, current pass, not evidence that the historical scripts/tests findings are resolved.

| Finding | Classification and evidence | Follow-up status |
| --- | --- | --- |
| Baseline modules/functions above current size/span defaults | Corrected in the measured candidate: no overages, empty exception table; this is a current-policy comparison, not a retroactive baseline failure. | No exception requested. |
| Pylint integration/scripts structural findings (87 to 0) | Corrected in the current audited source under the same analyzer policy. | Current integration typing also passes; this does not cover scripts/tests typing. |
| Higher Radon complexity counts and Pylint test/duplicate-code findings | Accepted as advisory observations, with package boundaries and dynamic pytest/HA registration noted as context; no zero-count policy exists and these are not proof of quality regression. | Human review remains appropriate; no numeric target is imposed. |
| Historical scripts/tests typing counts | Unverified historical diagnostics, not claimed fixed by historical comparison. Issues [#438](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/438) and [#439](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/439) are closed; this report does not reopen or re-audit them. | Current plain mypy also passes on 496 candidate script/test source files; historical inventories were unavailable and not regenerated. |

The candidate evidence is pinned to `ec7b572`; it does not requalify later or future changes. Open BLE/runtime issues #414 (background task termination), #415 (GATT initialization/recovery), #564 (maintenance retries) and #565 (reconnect retries) remain outside this audit and may affect a future candidate. Issue #571 is closed and is outside this report's scope.

## Behavioral risk-to-test map

The expected outcomes below come from fixed vectors, explicit state/byte assertions, or deliberately invalid inputs. “Negative path” names a test that asserts rejection, no write, no qualification, or recovery. These are software assertions; simulated GATT and synthetic evidence do not demonstrate device firmware behavior or radio reliability.

| Risk and production boundary | Independent expected result | Negative-path evidence in the software reference | Material gap / owner |
| --- | --- | --- | --- |
| Protocol framing and stream decoding (`protocol.codec`, `protocol.stream_decoder`) | Literal packet vectors validate framing/checksum and expected decoded fields; a corrupt candidate is discarded and a later valid frame is recovered. | `tests/protocol/test_protocol_codec.py::test_reject_checksum`; `tests/protocol/test_stream_decoder.py::test_invalid_checksum_is_discarded_and_next_frame_recovers`, `test_incomplete_admissible_length_recovers_after_two_valid_frames`, `test_oversized_noise_chunk_is_bounded_and_recovers`. M1 is killed on baseline and candidate. | The vectors and generated streams establish software parser behavior only; physical packet timing and firmware dialect coverage remain unqualified. |
| Sibling settings and unknown flag bits (`protocol.codec`, settings command builder) | Expected flag values and command bytes are independently asserted; untouched bits and timeout values survive unrelated setting updates. | `tests/protocol/test_protocol_codec.py::test_settings_update_preserves_unknown_bits`, `test_settings_updates_exhaustively_preserve_untouched_bits`, `test_non_timeout_settings_updates_preserve_existing_timeout`; `tests/_client_logic/test_command_safety.py::test_sequential_settings_commands_preserve_unknown_bits`. Current M2 low-nibble mutation is killed. In #559, the previous 64 focused codec tests survived each independent mutant (`flags = current.raw_flags & ~0x40` and `flags = current.raw_flags & ~0x08`). The merged exhaustive test evaluates 2,816 input/operation combinations (256 flag bytes × 11 operations) against independent expected bytes/flags and kills both mutants (1,408 violating cases per mutant). The separate `timeout=2` mutation is killed by the timeout-preservation assertion (initial timeout 1, ECO false). | This is encoded-input coverage, not observed hardware write/readback. #559 was delivered by merged PR #585 (`92974439d6bc3bf86887682107b8ad66095ff427`). |
| Fresh state, current session, stale callbacks, and ambiguous transactions (`device_client` session decisions and command execution) | Session generation and client identity must both match; unresolved/stale state causes zero GATT writes, and only authoritative current-session status can settle a transaction. | `tests/_client_runtime/test_transactions.py::test_session_generation_rejects_stale_disconnect_and_notifications`; `tests/_client_logic/test_transactions.py::test_noop_cannot_bypass_snapshot_guards[semantic-output]`, `test_output_timeout_blocks_dependent_writes_until_fresh_status`; M3a and M3b killed on both revisions with the failing assertions recorded above. | Simulated callbacks/transport cannot prove real peripheral ordering or firmware acknowledgment semantics. |
| BLE connect, notification, timeout, cancellation, and recovery (`device_client.connection`, recovery supervisor) | Cleanup relinquishes the active client/session; late work cannot restore authority; a retry/reconnect establishes a new generation before commands resume. | `tests/_client_runtime/test_connect_cleanup.py::test_connect_cancellation_during_setup_disconnects`; `tests/_client_runtime/test_client_initialization.py::test_runtime_late_subscription_cannot_restore_authority_and_retries`; `tests/_client_runtime/test_recovery_supervisor.py::test_supervisor_recovers_unexpected_loop_exit_or_cancellation`; `tests/_client_runtime/test_scheduler.py::test_watchdog_reconnects_disconnects_and_invalidates_session`. | Physical routes and radio conditions remain outside this synthetic audit; open follow-up issues #414, #415 and #565 own those runtime/reconnect gaps. |
| Home Assistant setup, reload, registry, and rollback lifecycle (integration lifecycle) | Entries expose entities only after readiness; failed setup/reload unwinds owned runtime state; real HA registry and unload/reload behavior is exercised against HA libraries. | Exact `ec7b572` hosted run 51705542315 ran the real HA harness: 311 passed, 5 warnings. Representative cases: `tests/homeassistant/_lifecycle/test_lifecycle_entities.py::test_real_setup_waits_for_current_session_readiness`, `tests/homeassistant/_lifecycle/test_lifecycle_options.py::test_real_options_flow_rejects_then_applies_without_reload`, and `tests/homeassistant/test_repairs.py::test_runtime_failure_repair_survives_failed_reload_and_setup_retry`. | The harness uses real Home Assistant with simulated BLE boundaries; it is not an installed user system or physical radio test. |
| HIL consent, restoration, privacy, and installed-build identity (HIL APIs, exporter, diagnostics, archive) | Declined consent emits no output/archive; missing final restoration confirmation cannot qualify; public diagnostics redact nested identifiers; installed build fingerprint matches extracted archive. | `tests/hil/cli/test_onboarding.py::test_onboard_export_decline_never_creates_archive`; `tests/hil/review/test_provenance.py::test_output_review_without_final_restoration_confirmation_stays_unqualified`; `tests/_integration/test_diagnostics.py::test_diagnostics_recursively_redact_nested_identifiers`; `tests/homeassistant/test_hil_websocket.py::test_installed_build_fingerprint_matches_extracted_archive`. M5 is killed on both revisions. | Synthetic evidence tests consent and validation logic, not operator execution or physical restoration; independent qualification and physical campaign remain separate. |
| Route binding and independent qualification (HIL evidence verifier) | Review binds selected route, events, and evidence digests; metadata-only or event-only route mismatch cannot be accepted, and changed evidence invalidates its review. | `tests/hil/qualification/routes/test_trace_route_binding.py::test_review_trace_operation_requires_matching_metadata_and_event_routes`; `tests/hil/qualification/validation/test_review.py::test_physical_review_binds_every_evidence_file`. Candidate kills M6 and M7. | The verifier checks provenance structure, not truth of a physical measurement. #546 is closed; physical R600 qualification remains outstanding and outside this PR. |

## Exact software-reference validation

The reference selected by the user is `ec7b5729a2a66777a00fb91ec73b0f917e41333b` (tree `e3aa9864f37989a50329f0b23adc4d1f6747fd01`, parent `099aa57031cc5facab1e63a4635a5f17ca6c2dd0`). PR #657 merged this exact commit into `devel`. PR #657's required-check gate passed on its pre-merge head `01bc05dceef6e74c80e3b9a93cbd8c8bf53f1ffe` ([gate run](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/runs/51705056275)); that is a different SHA and is not conflated with post-merge evidence. On the exact `ec7b572` SHA, hosted push workflow run [51705542315, attempt 1](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/runs/51705542315) concluded success, including quality, simulated unit/transport shards, real-HA lifecycle, release validation, and aggregate coverage. The logs report 3,244 unique unit/simulation IDs, 311 real Home Assistant passes (5 warnings), and 100% integration coverage under the repository gate. This is post-merge CI evidence, not an exact-SHA PR merge-gate run.

Local checks at that exact tree included the repository structural audit (`scripts.quality_audit`, baseline `838a96c`, candidate clean, completed in 85.19 seconds), plain mypy for integration (61 source files) and for `scripts tests` (496 source files), both with no issues. The standalone HIL review/qualification paths and Bronze/Silver/Gold scenarios are synthetic software cases within the selected test shards; no physical HIL session or simulated-station-to-R600 campaign was run for this report. Thus they support only the named software assertions.

The exact run produced a non-published `allpowers_ble.zip` candidate artifact (SHA-256 `50aad7700184821fae9a07adafe9b1c16b7bfb15b905ff7e8fa94abc13af8005`, 82 entries). Its embedded manifest is version `1.3.2`, matching `custom_components/allpowers_ble/manifest.json` at this tree; the release-metadata dry-run derives its proposed tag from this manifest version. The release-validation job passed build, non-publishing release-metadata dry-run, real-Home-Assistant installed-archive smoke test, archive-layout check, and artifact upload. The artifact name/metadata and smoke test do not imply that a GitHub release or tag was published. Issues #569 and #570 are closed through merged PRs #576 (`fbf0ce7`) and #618 (`8ec49fd`) respectively; this exact run supplies the archived-build and installed-smoke outcomes for the selected software reference, while no claim is made here about a physical R600 campaign.

This establishes an exact software reference only. The physical-device run, final candidate approval, follow-up disposition and completion of #391 remain maintainer work; this report does not close #391 or qualify hardware.

## Reproduction commands

The collection, suite, size, typing and dependency commands below are run in each pinned checkout with a Python 3.14.10 environment. The structural audit is run once from the candidate checkout with `BASELINE_ROOT` pointing to the separate, clean baseline checkout. Set `RUN_DIR` to a new empty directory for each pytest invocation; the runner used distinct basetemp and cache directories for every collection, test, mutation and timing call.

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
  --baseline-root "$BASELINE_ROOT" \
  --baseline-sha 838a96c643db532560ccbfa4c8349ba0feeebe71 \
  --output-dir "$RUN_DIR/structural-audit"
python scripts/check_module_sizes.py --root .
python -m mypy custom_components/allpowers_ble
python -m mypy scripts tests
python -m scripts.sync_ha_test_deps --check
```

The inventory comparison sorts raw collected node IDs, applies the path-move map, preserves parametrization suffixes/multiplicity, then hashes the canonical newline-delimited lists. For each mutation, the runner first ran the selected unchanged IDs, applied only that mutation, compiled the changed module, ran the same IDs with a 120-second process timeout, restored the source in a `finally` path, and reran the unchanged IDs. Unique `--basetemp` and cache directories were used for every invocation; clean `git status` was checked after restoration. The selected, revision-specific node IDs are in the mutation table above.

Example exact M1 commands (replace `RUN_DIR` with a fresh directory on every invocation; apply or restore only the M1 source diff shown above between the before/mutant/after calls):

```sh
RUN_DIR="$(mktemp -d)"
USE_REAL_HOMEASSISTANT=0 pytest -q \
  tests/test_protocol_codec.py::test_reject_checksum \
  tests/test_stream_decoder.py::test_invalid_checksum_is_discarded_and_next_frame_recovers \
  --basetemp="$RUN_DIR/tmp" -o "cache_dir=$RUN_DIR/cache"
RUN_DIR="$(mktemp -d)"
USE_REAL_HOMEASSISTANT=0 pytest -q \
  tests/protocol/test_protocol_codec.py::test_reject_checksum \
  tests/protocol/test_stream_decoder.py::test_invalid_checksum_is_discarded_and_next_frame_recovers \
  --basetemp="$RUN_DIR/tmp" -o "cache_dir=$RUN_DIR/cache"
```

Timing repetitions used the full unit/HA commands above with `--durations=0 --durations-min=0`; each complete invocation had a new basetemp/cache. One warm-up was discarded, then three measured runs per revision and suite were alternated in serial order. Common-ID call totals were calculated from those duration reports after path normalization.

## Historical #437 context and limits

The #437 handoff records Python 3.14.10, uv 0.13.5, Home Assistant 2026.10.4, pytest 9.0.3 and the Home Assistant fixture 0.13.375. It reports 1,909 unit/simulation passes with 4,652/4,652 statements and 1,416/1,416 branches; 103 real Home Assistant passes and three skips due to that HA version's one-device-per-config-entry limitation; 58 configuration tests; 121 merge-gate tests; and clean integration mypy across 30 files. It also records historical diagnostics from separate scripts/test typing runs. These are handoff-reported historical outcomes, not re-executed values in this report.

No physical device was connected or exercised. HIL mutation cases are synthetic. CI artifacts and local tests establish only the assertions and test identities they contain; they do not prove BLE transport behavior, device firmware behavior, live Home Assistant operation, complete #391 acceptance, or final-candidate safety. There is no overall mutation score here, and static findings need human review.

This document contributes partial evidence to #391's comparative-structure, selected behavioral-assurance and inventory/cost areas. It does not close #391 or certify an R600 candidate.
