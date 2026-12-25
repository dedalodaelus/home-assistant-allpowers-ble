# Issue #391 comparative baseline: #437 handoff and current `devel`

**Status:** partial evidence for issue #391, not completion of its acceptance criteria.

This report compares the repository state used for the December 2, 2026 #437 handoff with the current `devel` head. It concentrates on test inventory, selected mutation evidence, static structure, and a cautious test-cost snapshot. It does not complete the broader #391 audit, qualify a physical R600, or accept a final candidate.

## Revisions and evidence sources

| Role | Commit | Tree |
| --- | --- | --- |
| #437 baseline | `838a96c643db532560ccbfa4c8349ba0feeebe71` | `61cc644d385c458f713eb918307e48992451159b` |
| Current candidate | `ec7b5729a2a66777a00fb91ec73b0f917e41333b` | `e3aa9864f37989a50329f0b23adc4d1f6747fd01` |

The candidate is the fetched `origin/devel` head on December 25, 2026. Commits `3d6ce10`, `099aa57` and `ec7b572` landed after the earlier comparison point `ccc6d748`. They update translations and user documentation, add options-validation and documentation-assets tests, and refine repository quality tooling; they do not change integration behavior. All current test inventories, structural-audit output, full local runs and hosted CI results below use `ec7b572`.

The #437 handoff is documented in [issue #437](https://github.com/dedalodaelus/home-assistant-allpowers-ble/issues/437) and its discussion. Its original `issue-437-evidence/` directory, including raw node IDs, validation/profile/typing output, dependency logs and mutation result JSON, was not available in the checked workspace. Historical figures below are therefore attributed to the handoff, not represented as independently reproduced raw artifacts. Current raw audit, test, timing and mutation artifacts were kept under `/tmp/bright-dragonfly-391/` during this analysis and are not part of this documentation change.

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
| [#455](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/455) | `test_device_owner_check_prefers_modern_config_entry_id_and_has_lazy_fallback`; `test_failed_shared_replacement_can_roll_back_without_device_update`; `test_replacement_detaches_only_current_owner_from_shared_device`; `test_shared_identity_change_is_rejected_without_config_mutation`; `test_shared_migration_only_rejects_identity_changes`; `test_shared_owner_acquired_after_preflight_blocks_registry_migration` | Removed compatibility paths for shared-device ownership. Related replacement and same-device migration cases remain; removed obsolete compatibility behavior has no one-for-one equivalent. |
| [#472](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/472) | `test_check_rejects_a_fixture_not_selected_for_this_upgrade`; `test_sync_requires_explicit_ha_and_fixture_selections` | Replaced by checks against the official Home Assistant fixture/version selection. |
| [#533](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/533) | `test_upgrade_path_guard_accepts_both_manifests`; `test_upgrade_path_guard_accepts_fixture_only_change` | Replaced by exact managed-baseline and individual managed-document change cases. |
| [#541](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/541) | `test_upgrade_workflow_keeps_pytest_temporary_files_outside_checkout` | Duplicate compatibility checks were removed in favor of resolving the full stack in PR CI. |
| [#574](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/574) | `test_accepted_terminal_conclusions_remain_allowed` | Replaced by checks that reject non-success, missing, pending and stale required results. |
| [#582](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/582) | `test_probe_cleanup_skips_disconnected_temporary_client`; `test_connect_validation_skips_disconnected_unregistered_client` | Replaced by confirmed teardown and lease-ownership coverage. |
| [#591](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/591) | `test_retry_wait_is_woken_by_a_fresh_advertisement` | Replaced by route reappearance/change, retry-floor and fallback coverage. |
| [#593](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/593) | `test_render_body_links_actual_commits_and_lists_changed_tests` | Replaced by grouped conventional-commit ordering and omission of empty categories. |
| [#612](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/612) | `test_device_registry_metadata_refreshes_when_settings_arrive`; `test_gold_disabled_optional_control_is_pending_review_not_na`; `test_validated_registry_version_accepts_only_bcd_and_non_zero` | Replaced by decoded revision bindings, consistent revision identity, unusable-version omission and every-byte contract cases. |
| [#643](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/643) | `test_unverified_profiles_do_not_apply_r600_semantic_rules` | Replaced by explicit authorization of semantic validation. |
| [#644](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/644) | `test_compatibility_version_is_explicit` | Replaced by HACS minimum-version accept, reject and malformed-value cases. |
| [#652](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/652) | `test_s500_and_s700_are_rejected` | S700 v2 became passive/opt-in; current tests reject S500 and other S700 revisions and cover the passive/opt-in routes. |

The four retained functions with old parameter IDs are `test_capability_snapshot_is_strict_and_discards_unrecognized_fields` (formerly unparameterized, now 16 cases), `test_failed_connect_has_terminal_typed_event` (validation-stage label changed and more failure paths added), `test_loader_rejects_unsafe_or_unbounded_declarations` (error labels added to four IDs), and `test_onboard_dispatches_candidate_through_separate_grant_consents` (final boolean added to IDs and an inconclusive case added).

Current canonical sorted node-ID inventories have SHA-256 values:

| Inventory | SHA-256 |
| --- | --- |
| Baseline unit/simulation, 1,909 IDs | `66bc2894639ee7d5f44bc79837697341b3138df5048ce55e31e5008efdacd5ac` |
| Current unit/simulation, 3,244 IDs | `d929b82168e1ac6cc0be19e840195637ed98de0c73b2dda11c9125024f92f01d` |
| Baseline Home Assistant, 106 IDs | `ab0b3249cd4b496d733e6e6f8ae8cbeef1f885df3c4cef056ff97e29d98f723e` |
| Current Home Assistant, 311 IDs | `9d01eda1aff1dcefa8599775ebeced1e68c5979c0b883589d02cf7d8ce60ddbc` |

Current local full-suite runs passed: 3,244 unit/simulation tests in 256.47 seconds and 311 Home Assistant harness tests in 54.73 seconds. Both showed five dependency deprecation warnings (Home Assistant's `HomeAssistantApplication` inheritance and `backoff` use of `asyncio.iscoroutinefunction`); neither had failures or skips.

Hosted CI run [51705542315](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/runs/51705542315) completed successfully for exact SHA `ec7b5729a2a66777a00fb91ec73b0f917e41333b`. Quality checks, Release validation, Short validation checks, the real Home Assistant lifecycle harness, both unit/simulation shards and the aggregate Python/tests/release job all succeeded. The two JUnit shards contain 3,171 and 73 cases; the repository shard validator accepted their union of 3,244 unique `(classname, name)` identities with no duplicates. The exact-head coverage artifact reports 6,173/6,173 statements and 1,718/1,718 branches (100%). This confirms coverage for the measured repository suite, not completeness of every conceivable behavior or physical BLE behavior.

### Test-cost snapshot

The original controlled timing set used the same Linux container and Python 3.14.10 for both revisions, serialized runs, one discarded warm-up per suite/revision and three measured repetitions. Its candidate was `ccc6d748`, before later current-head commits expanded options and documentation-assets tests. Pytest-reported medians were 96.50 seconds for baseline unit/simulation (1,909 tests), 245.40 seconds for that earlier candidate (3,190 tests), 62.04 seconds for baseline Home Assistant (103 passed, 3 skipped) and 52.73 seconds for that earlier candidate (311 passed). Those repeated-run figures are retained as a historical controlled sample, not relabeled as measurements of `ec7b572`.

At current SHA `ec7b572`, one full run measured 256.47 seconds for 3,244 unit/simulation tests and 54.73 seconds for 311 Home Assistant tests. These single observations sit near the earlier candidate timings, but are not a balanced three-run benchmark. The unit total rose as the inventory grew; the Home Assistant total fell despite a larger suite. Dependency versions differed between baseline and candidate environments (notably Home Assistant 2026.10.4 versus 2026.11.3), and test count, fixture behavior, pytest overhead and workload are not isolated causes. Timing cannot establish that either implementation is faster or slower.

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

## Structural comparison

The repository's `scripts.quality_audit` policy was run locally against both pinned trees at current candidate SHA `ec7b572`, using the same Radon 6.0.1, Vulture 2.16 and Pylint 4.2.0 analyzers. The owned-source inventory contains 557 files (289 integration/scripts, 268 tests), SHA-256 `c111090b603a5f6f7e2b2ab9d6ddb3de44fb687812d0eb2b689f443d855193ea`.

Current approved source budgets are 600 physical lines per integration/scripts module and 1,000 per test module; inclusive AST function spans are limited to 200 lines in integration/scripts and 300 in tests. The candidate has no module or function over these budgets and the exception table is empty. Largest candidate modules are `custom_components/allpowers_ble/device_client/core.py` at 599/600, `scripts/repository/quality/validate_workflow_contracts.py` at 600/600 and `tests/ha_stubs.py` at 1,000/1,000. Largest candidate spans are 200/200 for `_write_hil_pr_handoff` and 299/300 in tests.

Applying today's size/span checker retroactively to the baseline is only a comparison aid: that revision had neither the current checker nor these budgets. It contains three integration modules, 15 script modules and 13 test modules above today's respective size defaults; five integration, 29 script and 11 test functions exceed today's span limits. The largest examples are baseline `client.py` at 3,204 lines, `scripts/hil/evidence.py` at 5,481 lines, `tests/test_hil_cli.py` at 9,987 lines, `async_probe_device` at 296 lines, `verify_public_archive` at 1,606 lines and `_standard_tier_suite_archive` at 554 lines. These are measurements under a later rule, not historical violations.

Static analyzer counts are advisory and do not have a target of zero. Radon C-or-higher blocks changed 184→436 (409 added, 157 removed by stable path/name/rank); Vulture candidates changed 121→108 (78 added, 91 removed); Pylint structural findings changed 320→629 (628 added, 319 removed). The Pylint integration/scripts subset changed 87→0, tests 36→49, and duplicate-code findings 197→580. Splitting cohesive responsibilities into packages increased discoverable blocks and can expose duplicated test patterns; dynamic Home Assistant/pytest registration also creates false positives. These counts do not establish that total complexity or maintainability improved. Candidate integration typing separately passed `mypy custom_components/allpowers_ble` across 61 source files with no diagnostics.

## Historical #437 context and limits

The #437 handoff records Python 3.14.10, uv 0.13.5, Home Assistant 2026.10.4, pytest 9.0.3 and the Home Assistant fixture 0.13.375. It reports 1,909 unit/simulation passes with 4,652/4,652 statements and 1,416/1,416 branches; 103 real Home Assistant passes and three skips due to that HA version's one-device-per-config-entry limitation; 58 configuration tests; 121 merge-gate tests; and clean integration mypy across 30 files. It also records historical diagnostics from separate scripts/test typing runs. These are handoff-reported historical outcomes, not re-executed values in this report.

No physical device was connected or exercised. HIL mutation cases are synthetic. CI artifacts and local tests establish only the assertions and test identities they contain; they do not prove BLE transport behavior, device firmware behavior, live Home Assistant operation, complete #391 acceptance, or final-candidate safety. There is no overall mutation score here, and static findings need human review.

This document contributes partial evidence to #391's comparative-structure, selected behavioral-assurance and inventory/cost areas. It does not close #391 or certify an R600 candidate.
