# Mypy rollout for tests

## Baseline

The test baseline was measured at `65acce684b49e9005b72343c191fa41a892db985`
in Python 3.14.10 with Mypy 2.4.1. The environment was
`/home/vscode/.venvs/allpowers-test`; Home Assistant 2026.10.4 and
`pytest-homeassistant-custom-component` 0.13.375 were installed from
`requirements_test.txt`. Their imports resolved from that environment's
`site-packages`.

The baseline copied `pyproject.toml` to a temporary config and removed only the
`[tool.mypy].files` and `exclude` selectors. It ran:

```bash
mypy --config-file /tmp/issue439-mypy-baseline.toml \
  --explicit-package-bases --no-incremental tests
```

Mypy checked 157 test source files and reported 2,442 diagnostics owned by 116
test files. It reported no imported-module diagnostics on this revision; the
scripts and integration had already been cleaned up by #438. The measured
diagnostic counts by error class were:

| Error class | Diagnostics |
| --- | ---: |
| `no-untyped-def` | 989 |
| `arg-type` | 511 |
| `call-arg` | 248 |
| `attr-defined` | 221 |
| `misc` | 139 |
| `index` | 73 |
| `assignment` | 66 |
| `union-attr` | 56 |
| `unreachable` | 43 |
| `call-overload` | 20 |
| `func-returns-value` | 16 |
| `var-annotated` | 13 |
| `unused-ignore` | 13 |
| `method-assign` | 10 |
| `import-untyped` | 7 |
| `operator` | 5 |
| `dict-item` | 5 |
| `list-item` | 3 |
| `has-type` | 2 |
| `return-value` | 1 |
| `override` | 1 |

The largest diagnostic concentrations were `test_config_flow.py` (241),
`tests/homeassistant/test_lifecycle_runtime.py` (132), `ha_stubs.py` (116),
`test_init.py` (106), and two HIL capture suites (`test_lifecycle.py`, 68;
`test_config_flow_probe.py`, 66). Seven `import-untyped` diagnostics came from
`pytest_homeassistant_custom_component.common`; keep that external boundary
narrow and documented rather than ignoring owned test modules.

## Staged scope

Mypy targets are listed in `[tool.mypy].files`; the local and CI gate both run
the single command `mypy`. The selector now includes the integration, scripts,
and the complete `tests` tree recursively. This removes the staged test-file
selector after all 202 Python test files passed the shared Mypy policy. The
following inventory records the files checked at rollout completion:

- `custom_components/allpowers_ble`
- `scripts`
- `tests/hil/support/cli_fixtures.py`
- `tests/hil/support/cli_trace_fixtures.py`
- `tests/hil/cli/conftest.py`
- `tests/hil/cli/test_probe.py`
- `tests/hil/cli/test_route_v2.py`
- `tests/hil/cli/test_offline.py`
- `tests/hil/cli/test_controls.py`
- `tests/hil/cli/test_environment.py`
- `tests/hil/cli/test_discovery.py`
- `tests/hil/cli/test_scanner.py`
- `tests/hil/cli/test_shell.py`
- `tests/conftest.py`
- `tests/homeassistant/test_device_registry_metadata.py`
- `tests/homeassistant/test_gatt_topology_real.py`
- `tests/homeassistant/test_route_attribution_real.py`
- `tests/homeassistant/test_hil_probe_e2e.py`
- `tests/homeassistant/test_import_smoke.py`
- `tests/homeassistant/test_hil_websocket.py`
- `tests/homeassistant/test_hil_write.py`
- `tests/homeassistant/_lifecycle/__init__.py`
- `tests/homeassistant/_lifecycle/conftest.py`
- `tests/homeassistant/_lifecycle/support.py`
- `tests/homeassistant/_lifecycle/test_lifecycle_entities.py`
- `tests/homeassistant/_lifecycle/test_lifecycle_setup.py`
- `tests/homeassistant/_lifecycle/test_lifecycle_migration.py`
- `tests/homeassistant/_lifecycle/test_lifecycle_reconfigure.py`
- `tests/homeassistant/_lifecycle/test_lifecycle_client_recovery.py`
- `tests/homeassistant/test_reconfigure_translation.py`
- `tests/homeassistant/test_repairs.py`
- `tests/homeassistant/test_runtime_initialization.py`
- `tests/_support/__init__.py`
- `tests/_support/bleak_types.py`
- `tests/_support/client_state.py`
- `tests/_client_runtime/test_connection.py`
- `tests/_client_runtime/test_recovery.py`
- `tests/_client_runtime/test_recovery_supervisor.py`
- `tests/_client_runtime/test_transactions.py`
- `tests/_client_runtime/test_maintenance.py`
- `tests/_client_runtime/test_keepalive.py`
- `tests/_client_runtime/test_scheduler.py`
- `tests/_client_runtime/test_connect_cleanup.py`
- `tests/client_runtime_probe_support.py`
- `tests/_client_logic/__init__.py`
- `tests/_client_logic/support.py`
- `tests/_client_logic/test_control_execution.py`
- `tests/_client_logic/test_transactions.py`
- `tests/_client_logic/test_command_safety.py`
- `tests/_client_logic/test_notifications.py`
- `tests/_client_logic/test_identity.py`
- `tests/_client_logic/test_lifecycle.py`
- `tests/_config_flow/__init__.py`
- `tests/_config_flow/support.py`
- `tests/_config_flow/test_discovery_options.py`
- `tests/_config_flow/test_reconfigure.py`
- `tests/_coordinator_entities/__init__.py`
- `tests/_coordinator_entities/support.py`
- `tests/_coordinator_entities/test_coordinator.py`
- `tests/_coordinator_entities/test_entities.py`
- `tests/test_route_attribution.py`
- `tests/test_init.py`
- `tests/test_registry.py`
- `tests/test_diagnostics.py`
- `tests/test_repairs.py`
- `tests/test_coverage_edges.py`
- `tests/hil/review/test_inventory.py`
- `tests/hil/review/test_provenance.py`
- `tests/hil/scenarios/test_tier_plan.py`
- `tests/hil/support/archives.py`
- `tests/hil/support/import_archive_fixtures.py`
- `tests/hil/support/import_review_fixtures.py`
- `tests/hil/support/guided_setting_archive.py`
- `tests/hil/support/standard_tier_archive.py`
- `tests/hil/capture/test_client_observer.py`
- `tests/test_git.py`
- `tests/test_github_api.py`
- `tests/test_sync_main_to_devel.py`
- `tests/hil/cli/test_tier_artifacts.py`
- `tests/hil/evidence/test_observations.py`
- `tests/hil/synthetic_hil.py`
- `tests/hil/review/test_bronze_e2e.py`
- `tests/hil/review/test_gold_e2e.py`
- `tests/hil/support/checkouts.py`
- `tests/hil/review/test_bronze.py`
- `tests/hil/review/test_operator_handoff.py`
- `tests/hil/evidence/test_report.py`
- `tests/hil/importer/test_archive_integrity.py`
- `tests/hil/support/write_grants.py`
- `tests/hil/authorization/test_write_authorization.py`
- `tests/hil/cli/test_execution.py`
- `tests/hil/cli/test_interaction.py`
- `tests/hil/cli/test_doctor.py`
- `tests/hil/evidence/test_archive.py`
- `tests/hil/support/capture_fixtures.py`
- `tests/hil/capture/test_observer_contract.py`
- `tests/hil/scenarios/test_planning.py`
- `tests/hil/cli/test_trace.py`
- `tests/hil/authorization/test_capability_endpoint.py`
- `tests/hil/authorization/test_grant_sessions.py`
- `tests/hil/scenarios/test_onboarding_gate.py`
- `tests/hil/authorization/test_guided_grants.py`
- `tests/hil/cli/test_onboarding.py`
- `tests/hil/cli/test_tier_dispatch.py`
- `tests/hil/cli/test_output_scenarios.py`
- `tests/hil/cli/test_eco_scenarios.py`
- `tests/hil/cli/test_bronze_evidence.py`
- `tests/hil/cli/test_vendor_app.py`
- `tests/hil/cli/test_capabilities.py`
- `tests/hil/capture/test_fingerprint.py`
- `tests/hil/capture/test_client_trace.py`
- `tests/hil/cli/test_soak.py`
- `tests/hil/cli/test_settings_scenarios.py`
- `tests/hil/authorization/test_grant_store.py`
- `tests/hil/authorization/test_websocket_grants.py`
- `tests/hil/capture/test_storage.py`
- `tests/hil/capture/test_transactions.py`
- `tests/hil/cli/test_reconnect.py`
- `tests/hil/cli/test_transport.py`
- `tests/hil/capture/test_config_flow_probe.py`
- `tests/hil/capture/test_lifecycle.py`
- `tests/hil/evidence/test_build.py`
- `tests/hil/scenarios/test_output_safety.py`
- `tests/hil/review/test_plan.py`
- `tests/hil/evidence/test_trace_proofs.py`
- `tests/hil/importer/test_trace_projection.py`
- `tests/ha_stubs.py`
- `tests/helpers.py`
- `tests/test_client_device_simulation.py`
- `tests/test_client_identity.py`
- `tests/test_client_identity_runtime.py`
- `tests/test_client_probe_runtime.py`
- `tests/test_gatt_topology.py`
- `tests/test_client_initialization.py`
- `tests/test_client_maintenance_loop.py`
- `tests/test_client_maintenance.py`
- `tests/test_client_session.py`
- `tests/test_client_transactions.py`
- `tests/test_route_runtime.py`
- `tests/test_protocol_codec.py`
- `tests/test_protocol_semantics.py`
- `tests/test_stream_decoder.py`
- `tests/test_devcontainer_doctor.py`
- `tests/test_pr_body.py`
- `tests/test_options.py`
- `tests/test_model_support.py`
- `tests/hil/qualification/boundaries/test_import_ownership.py`
- `tests/hil/qualification/context/test_repository_isolation.py`
- `tests/hil/qualification/routes/test_trace_route_binding.py`
- `tests/hil/qualification/tiers/test_platinum.py`
- `tests/hil/qualification/tiers/test_selection.py`
- `tests/hil/scenarios/test_transaction_safety.py`
- `tests/hil/support/qualification_evidence.py`
- `tests/hil/support/qualification_fixtures.py`
- `tests/hil/qualification/tiers/test_bronze.py`
- `tests/hil/qualification/tiers/test_silver.py`
- `tests/hil/qualification/tiers/test_gold.py`
- `tests/hil/qualification/validation/test_freshness.py`
- `tests/hil/qualification/validation/test_protocol.py`
- `tests/hil/qualification/validation/test_review.py`
- `tests/hil/qualification/validation/test_scope.py`
- `tests/hil/qualification/validation/test_selection.py`
- `tests/hil/support/qualification_validation_fixtures.py`
- `tests/_merge_gate/__init__.py`
- `tests/_merge_gate/test_release_policy.py`
- `tests/_merge_gate/test_workflow_evidence.py`
- `tests/_merge_gate/test_run_attempts.py`
- `tests/_merge_gate/test_gate_entrypoint.py`
- `tests/__init__.py`
- `tests/_client_runtime/__init__.py`
- `tests/_client_runtime/support.py`
- `tests/hil/__init__.py`
- `tests/hil/authorization/__init__.py`
- `tests/hil/capture/__init__.py`
- `tests/hil/cli/__init__.py`
- `tests/hil/cli/test_standalone.py`
- `tests/hil/evidence/__init__.py`
- `tests/hil/evidence/test_scenario_projection.py`
- `tests/hil/importer/__init__.py`
- `tests/hil/importer/test_bronze_evidence.py`
- `tests/hil/qualification/__init__.py`
- `tests/hil/qualification/boundaries/__init__.py`
- `tests/hil/qualification/context/__init__.py`
- `tests/hil/qualification/routes/__init__.py`
- `tests/hil/qualification/tiers/__init__.py`
- `tests/hil/qualification/validation/__init__.py`
- `tests/hil/review/__init__.py`
- `tests/hil/review/test_interactive.py`
- `tests/hil/review/test_standard_tier.py`
- `tests/hil/review/test_tier_handoff.py`
- `tests/hil/scenarios/__init__.py`
- `tests/hil/support/__init__.py`
- `tests/hil/support/export_archive_fixtures.py`
- `tests/hil/support/interactions.py`
- `tests/test_client_logic.py`
- `tests/test_client_runtime.py`
- `tests/test_config_flow.py`
- `tests/test_coordinator_entities.py`
- `tests/test_devcontainer_config.py`
- `tests/test_module_sizes.py`
- `tests/test_promote_devel.py`
- `tests/test_sync_ha_test_deps.py`
- `tests/test_validate_ha_candidate.py`

The HIL files define the shared CLI registry fixture and typed fake boundary.
The other files provide the dynamically installed HA/Bleak test stubs, typed
state builders, independent production-client station simulation, protocol
vectors, semantic state builders, and focused HIL probe/route CLI contracts.
These modules pass Mypy without test-specific overrides. The HIL suites use
runtime-validated dynamic HA payloads at the external boundary, typed fake
state, and explicit nullable-state checks; they retain their existing fixture
scope and independent assertions. The narrow import exception below applies
only to the external pytest fixture package.

Before typing the HA/Bleak stub, state builders, and station simulation, Mypy
reported 174 diagnostics across those three files: 116 in `ha_stubs.py`, 9 in
`helpers.py`, and 49 in `test_client_device_simulation.py`. The shared command
then checked 247 first-party source files with no diagnostics. Test-only Mypy
overrides are limited to the third-party import boundary described below; no
line-budget exception was added. Validation collected and
passed 2,087 unit/simulated-transport tests with 100% branch coverage and 105
real-Home-Assistant tests. These runs exercise fake and real-HA test paths;
they do not establish physical BLE behavior.

The protocol/HIL CLI cohort began with 56 diagnostics across protocol
semantics, the shared trace fake, and the probe and route CLI tests; the
protocol codec vector module was already clean. Those diagnostics are now
zero. The shared Mypy command checks all selected modules with no errors.

The protocol stream decoder module was the next compact cohort. It began with
12 diagnostics: nine missing fixture or monkeypatch annotations and three
byte-buffer inference errors. Explicit fixture types and separate mutable
temporaries reduced its diagnostics to zero without changing assertions or
decoder behavior. Its 35 cases pass alongside the seven GATT topology
regressions; Mypy also checks the runtime compatibility facade, which
re-exports the probe helper used by those GATT tests.

The focused unit GATT topology tests then joined the selection. Their four
diagnostics exposed three calls where a synthetic `FakeClient` exercised the
production `BleakClient` boundary, plus the compatibility facade's missing
probe helper export. The facade now re-exports that existing helper, and the
test marks the three synthetic-client boundaries with explicit `BleakClient`
casts. This keeps the same service hierarchy and assertions at runtime; all
seven topology regressions pass with the stream decoder cohort.

The offline HIL CLI boundary tests began with 12 Mypy diagnostics. Fixture
signatures now state their `Path`, monkeypatch, and capture contracts; the
handoff recorder has an explicit return type, and mutable review-matrix test
data is typed as dynamic JSON. These tests assert that unsafe checkouts preserve
archives and do not apply imports or reviews, while review changes remain
scoped to the target evidence. They use synthetic Git repositories and do not
exercise remote GitHub or hardware behavior. Their fixture commits explicitly
disable signing per Git invocation, keeping the result independent of the
workspace's user signing key.

The HIL control discovery and action tests then joined the stage. They began
with 13 diagnostics covering untyped test inputs and callbacks, a callback
that returned `list.extend`'s `None`, and the intentionally invalid raw string
sent to the refresh API. Typed callback functions preserve their returned
WebSocket acknowledgement; a narrow cast marks only that untrusted runtime
input. The 35 cases assert that actions use allow-listed services and exact
targets, and that only a discovered read-only refresh button can be pressed.
They exercise the synthetic API boundary, not a live Home Assistant instance
or hardware.

The environment fingerprint and checkpoint tests followed, with 17 initial
Mypy diagnostics. Explicit fixture types and the shared `RegistryData` type
removed them; mocked WebSocket replies and malformed JSON remain typed at their
dynamic boundaries. Sixteen cases cover secret redaction, fail-closed
fingerprint verification, run-bound private checkpoints, and rejection of
symlinked output. Their Git fixture commit disables signing for that invocation
so the test does not depend on a workstation key. Validation is local and
synthetic; it does not establish a live HA fingerprint or device behavior.

The small HIL registry-discovery suite began with six missing fixture or test
annotations and is now clean. Its six cases verify integration ownership,
reject contradictory or ambiguous registry rows, and ensure spoofed device
strings are not exposed as model or firmware values. The shared synthetic
registry fixture supplies the input; these tests do not observe a live HA
registry.

The scanner inventory boundary started with 20 Mypy diagnostics. Typed fake
WebSocket methods and explicit module-boundary dynamics removed them without
changing the protocol sequence. Six cases assert aggregate-only scanner
counts, secret redaction, fail-closed behavior on denial, and a bounded
unknown result when no initial scanner event arrives. The transport is
synthetic and does not establish Home Assistant scanner behavior on a live
instance.

The shell rendering and checkout handoff tests began with six missing fixture
or callback annotations and are now clean. Seven cases verify POSIX and
PowerShell quoting, including spaces, quotes, and shell metacharacters, plus
fail-closed branch checks. They use mocked Git process results and do not
perform a real PR handoff.

The BLE/client cohort began with 85 diagnostics across initialization (10),
maintenance-loop (7), session (15), maintenance (17), and transaction (36)
tests. Those diagnostics are now zero. Shared Bleak fake adapters validate
the aliases installed by `tests/conftest.py`; isolated client tests use
runtime-checked protocols and typed inputs. The existing station simulation
remains independent. No production behavior changed. Internal test packages use
the underscore-prefixed convention used by `scripts/hil/_api/` and
`scripts/hil/_cli/`.

The route attribution runtime suite joined this client cohort with 12 initial
Mypy diagnostics, all missing test and callback annotations. Seven cases now
pass with explicit callback and fake client types. They assert that failed
connections do not create route proof, generations remain distinct, capture
attachment causes no extra BLE writes, and truncated or private proxy evidence
cannot be promoted. The transport is synthetic and provides no physical BLE
evidence.

The first real-Home-Assistant typing cohort covers shared test setup and four
compact tests for device-registry metadata, installed Bleak GATT topology, real
dependency imports, and stalled-backend cancellation. Its selected files
started with 11 diagnostics: two in `tests/conftest.py`, seven in the device
registry test (including one untyped third-party fixture import), and two in
the GATT topology test. Those diagnostics are now zero. The only external
typing exception is `import-untyped` for
`pytest_homeassistant_custom_component.common`; it applies only to the five
selected HA tests that import its untyped `MockConfigEntry` fixture.
The changed tests collect 18 cases and pass with real Home Assistant and the
installed Bleak package. This cohort verifies test contracts and simulated
metadata; it provides no physical BLE evidence.

The repair and reconfigure tests added 11 more diagnostics before typing:
eight in `test_repairs.py` and three in `test_reconfigure_translation.py`.
The fake repair client now states its snapshot and Bluetooth-advertisement
contracts, and test fixtures use real Home Assistant and BLE device types.
Their diagnostics are zero under the same narrow external import exception.

The WebSocket and HIL write suites began with 28 diagnostics combined. Their
capture fake now exposes its observer and active-capture contract, while the
write transaction uses installed Bleak characteristic objects and isolates its
synthetic GATT transport at the client boundary. Their diagnostics are zero.

The 3,437-line HA lifecycle suite was split into private, behavior-focused
modules in `tests/homeassistant/_lifecycle/`. During rebase on merged PR #467,
the 35 test functions were consolidated into this single package rather than
retaining duplicate flat modules. The two `finally` write-count assertions
added by #467's M2 review remain in
`test_lifecycle_entities.py`; they expose forbidden writes even when a
rejection assertion fails. The suite retains all 67 collected cases and runs
in the real Home Assistant lane. Its shared fixtures and five test modules
are Mypy-clean, with a narrow import metadata exception for the external HA
fixture package. After #466's probe extraction, the remaining client runtime
suite was split into eight private behavior-focused modules in
`tests/_client_runtime/`; the 14 probe cases remain in the existing
`tests/test_client_probe_runtime.py` module to avoid duplication. The one
additional connection-cancellation case stays in the private connection
module. All eight private modules are below 1,000 lines; the removed
exact-path legacy exception remains removed. Collection parity is exact: 160
baseline cases and 160 final cases with identical test node suffixes, and all
160 pass. The full runtime and probe scope is selected by recursive Mypy.
Initial passes reported 25 diagnostics in connection/recovery and 35 across
the remaining runtime cohorts; all are now clean. Their shared fake support
uses narrow protocols and callback helpers at the synthetic BLE boundary. No
production behavior changed, and no new line-budget exception was added.

The 2,667-line client-logic suite was divided into six behavior-focused modules under `tests/_client_logic/`, with shared helpers and a five-line compatibility façade. Every module is below the 1,000-line default; the exact-path legacy exception was removed. Collection parity is exact: 160 baseline cases and 160 split cases with identical test node suffixes, and all 160 pass. The eight package files are included in strict Mypy selection and report zero diagnostics. This is a test organization and typing change; no production behavior changed. The suite uses synthetic BLE clients and provides no physical-device evidence.

The compact connection-options and model-support suites are now in strict Mypy selection. `test_options.py` had no diagnostics; `test_model_support.py` began with three: a heterogeneous `**kwargs` test fixture and an intentional frozen-dataclass mutation check. The fixture now expresses nullable revision pairs directly, while the mutation remains exercised through a dynamic test boundary. Both suites pass Mypy and all 49 behavior tests pass. The configured selection now
checks 249 first-party source files with no diagnostics.

The HIL qualification boundary, repository-isolation, route-binding, platinum, selection, and transaction-safety tests now join strict Mypy, together with their two shared evidence-fixture modules. The focused sample began with nine diagnostics: six missing test annotations, one datetime override mismatch, and two fixture data inference errors. They are now clean. These suites exercise synthetic qualification evidence and repository fixtures; they do not establish physical-device behavior.

The Bronze, Silver, and Gold tier tests and freshness, protocol, review, scope, and selection validators now join strict Mypy, together with the shared validation fixture builder. The sample began with 21 diagnostics: 19 missing test return annotations and two mixed JSON-fixture inference errors. Explicit return contracts and typed dynamic fixture containers clear them without changing qualification assertions. These tests use synthetic evidence.

The 1,342-line config-flow suite was split into discovery/options and reconfigure modules under `tests/_config_flow/`, with shared fixture helpers and a five-line compatibility facade for existing consumers. Each module is below the 1,000-line default, and its exact-path legacy exception was removed. The full split package began with 237 strict Mypy diagnostics across synthetic Home Assistant boundaries, incomplete `ConfigEntry` constructor metadata, callback annotations, and optional result fields. Explicit fixture types and dynamic casts isolate the synthetic HA boundary while preserving all assertions; the package now has zero diagnostics. Collection parity is exact: 58 baseline cases and 58 split cases with identical test node suffixes. All 58 cases pass, and the 10-case coverage-edge consumer suite also passes through the compatibility facade. The tests use fake config-flow state and do not establish physical BLE behavior.

The 1,010-line coordinator/entity suite was split by responsibility into coordinator and entity modules under `tests/_coordinator_entities/`, with shared registry fakes and a five-line compatibility facade. Both modules meet the 1,000-line default, and the exact-path exception was removed. The split began with 91 Mypy diagnostics; typed fake boundaries and callbacks now leave zero. Collection parity is exact: 26 baseline cases and 26 split cases with identical test node suffixes. All 26 behavior tests pass on the split tree. These Home Assistant paths use synthetic clients and provide no physical BLE evidence.

The route-attribution unit suite now joins strict Mypy. Its initial 18 diagnostics were missing fixture, fake-backend, and test annotations; those contracts are now explicit, including the fake backend properties. The suite asserts fail-closed route evidence, spoof resistance, optional imports, and data sanitization through synthetic HA/BLE wrappers; it does not prove a physical connection route.

The root integration lifecycle and registry migration suites now join strict Mypy. The dependent sample began with 143 diagnostics, mostly fake Home Assistant and `ConfigEntry` mismatches plus untyped setup callbacks. The mutable repository ConfigEntry stub and narrow integration-call wrappers now leave zero diagnostics. All 82 setup, unload, migration, and registry behavior tests pass with synthetic Home Assistant state; this is not physical-device evidence.

The diagnostics payload and redaction suite now joins strict Mypy. It began with 11 diagnostics around the synthetic HA entry, device, and state fixtures; the repository stubs now represent those objects, and the diagnostics adapter is marked dynamic only at calls that receive fake HA values. The suite passes Mypy and checks serialized state plus recursive address/name redaction without physical-device evidence.

The lifecycle migration module began with 30 diagnostics and is now clean.
Reconfigure fixtures and Home Assistant registry state use explicit callable
and concrete `DeviceEntry` contracts; mutable reload and unload assertions are
checked after those asynchronous operations. Recovery tests now annotate the
injected client, transport, task, and fixture contracts, and narrow registry
state reads before asserting behavior. At this rollout stage, the configured selection checked
247 first-party source files with no diagnostics. The route and probe tests
began with 28 Mypy diagnostics after the split and are now clean; only the
route test's `MockConfigEntry` import uses the narrow external `import-untyped`
exception. Their seven real-HA test cases pass. The GATT probe uses a simulated
transport and provides no physical BLE evidence.

The four rollout cohorts are complete. Every current `tests/**/*.py` file is
covered by the recursive `tests` target; the full Mypy command and repository
validator pass with no excluded test modules. The cohort records below preserve
the path-level diagnostics and behavioral evidence gathered during the rollout.

For every cohort, record its checked paths, diagnostics before and after,
third-party exceptions, collection parity, and behavioral validation. Do not
add Mypy suppressions to create a passing stage. Adding per-file line-budget
exceptions is forbidden. Every modified file must meet its applicable default
line budget. If a Python file needs splitting, use the same internal package
folder pattern as `scripts/hil/_api/` and `scripts/hil/_cli/`: an
underscore-prefixed package named for its function, such as
`tests/_client_runtime/`. Do not group these modules under a generic
`_private/` folder.


The root Repairs suite now joins strict Mypy. It began with 59 diagnostics at
the synthetic Home Assistant and issue-registry boundaries; typed test entries
and narrow dynamic casts reduced them to zero. All 12 repair lifecycle,
persistence, recovery, and coordinator-hook cases pass. These tests use fake
Home Assistant state and do not establish physical-device behavior.


The compact coverage-edge suite now joins strict Mypy. Its ten diagnostics
covered synthetic `ConfigEntry` constructor boundaries, deliberate invalid
option data, and cancellation values typed outside `Exception`; narrow dynamic
casts preserve those runtime edge cases, and all ten cases pass. The tests use
synthetic Home Assistant and BLE clients and provide no physical-device
evidence.


Three compact HIL review and tier-plan suites now join strict Mypy. Each had
one diagnostic: JSON archive-member mappings crossed a dynamically typed
verification API boundary, and a prompt lambda returned `list.append`'s None
instead of a string. Narrow casts and an explicitly typed prompt preserve the
existing assertions. The inventory, provenance, and tier-plan suites exercise
synthetic archives and policy fixtures; they are not physical-device evidence.

The shared client-logic and config-flow helpers expose concrete owned API
types (`AllpowersBLEClient` and `AllpowersConfigFlow`) instead of `Any`. The
normal `mypy` gate was also run against temporary wrong-argument calls through
`_connected_client()` and `new_flow()`; it rejected `str` passed to the
boolean AC setter and to the dictionary-valued confirm step. Those temporary
calls were removed, and the same gate passed on the restored tree. This
demonstrates type checking at the shared helper call sites, in addition to
recursive source selection. Synthetic transport and Home Assistant objects
are cast only where they enter the real production API boundary.

The WebSocket test bootstrap now imports `probatio` and Home Assistant schema
typing only for annotations, keeping runtime stubs installable before real HA
imports. Its compatibility adapter still extracts the command name from both
mapping schemas and `probatio.All` schemas after the upstream decorator rejects
the latter; focused tests cover each schema shape.


Typing those review suites exposed 22 diagnostics in their shared archive
builders. The builders now state their mutable payload contracts, preserve the
ZIP timestamp tuple shape, and use narrow casts at serialized JSON and synthetic
HA client boundaries. All four shared fixture modules are included directly in
the strict selection and are Mypy-clean. Their synthetic archive generation
does not model physical-device behavior. Test-created Git checkouts disable
commit signing in their local repository config so the fixture does not depend
on a developer key.


The bounded Git helper, GitHub REST adapter, and HIL client-observer tests now
join strict Mypy. Four diagnostics were resolved by narrowing the text-mode
subprocess result, constructing HTTPError with typed headers, and stating the
observer helper and malformed identifier contracts. The GitHub adapter tests
use mocked HTTP responses; Git tests use temporary local repositories; observer
tests use synthetic clients. None provide live GitHub or physical BLE evidence.


The tier-artifact, public-observation, and synthetic-HIL suites now join strict
Mypy. Six diagnostics covered missing fixture annotations, a verifier return
that is a dictionary or content tuple depending on its flag, and synthetic
fixture state initialized only on one branch. Explicit test annotations,
return-shape checks, and optional-state types preserve runtime behavior. These
tests exercise generated archives and fake HA responses, not physical hardware.


The synthetic Bronze/Silver and Gold onboarding end-to-end suites now join
strict Mypy with their shared HA simulator. Their 15 initial diagnostics were
synthetic capture payloads narrowed from object, archive verifier return-shape
branches, and simulator interaction state. The focused run exercises the actual
script pipeline with synthetic HA/GATT evidence; it does not demonstrate a
physical station or BLE adapter.


The main-to-devel synchronization contract suite now joins strict Mypy. Its two
diagnostics came from the monkeypatched Git wrapper forwarding untyped keyword
arguments; the wrapper now states the production `cwd` and timeout contract.
The suite uses temporary local Git repositories and a mocked GitHub adapter; it
does not contact the remote service.


The Bronze review and operator-handoff suites now join strict Mypy. Three
diagnostics were closed by narrowing verified archive contents to their byte
member mapping and storing legacy audit paths and bytes as a typed pair. The
tests exercise synthetic archive import and local review workflows only.


The public report privacy and archive-integrity suites now join strict Mypy.
Eight initial diagnostics involved intentionally heterogeneous JSON fixture
values and the archive verifier's dictionary-versus-content-tuple return. The
tests now type dynamic fixture payloads explicitly and narrow verified return
shapes before inspection. These are local synthetic archive tests.


The HIL candidate-write authorization suite now joins strict Mypy with its
shared grant harness. Sixteen initial diagnostics covered fake connection and
Home Assistant boundaries, executor callbacks, and missing fixture contracts.
The test explicitly crosses the dynamically decorated HA WebSocket boundary;
its denial and cancellation assertions remain unchanged. The suite is synthetic
and does not authorize or perform physical-device writes.


The CLI execution privacy tests and interaction-adapter tests now join strict
Mypy. Thirteen diagnostics covered missing fixture/callback annotations, the
archive verifier's optional content tuple, and a synthetic HA API boundary.
Explicit return-shape checks and a narrow fake API cast preserve the tested
privacy and no-write behavior. The runs use fake HA registries.


The tier review-plan suite now joins strict Mypy. Seven diagnostics covered
mutable JSON review payloads, two fake HA API boundaries, and the archive
verifier's optional content tuple. Explicit payload types, narrow fake-boundary
casts, and a return-shape assertion keep the fail-closed eligibility checks
unchanged. The suite uses synthetic archives and service fakes.


The exported trace and transaction-proof suite now joins strict Mypy. Nine
diagnostics came from the serialized trace's dynamic payload, the verifier's
optional return shape, and reusing a list variable name for a byte-member map.
The test now states the payload boundary, narrows verifier output, and keeps
archive names and members distinct. It exercises synthetic trace archives.


The imported trace-projection suite now joins strict Mypy. Its ten diagnostics
came from nested synthetic trace payloads and an untyped keyword-expanded
capture scope. The trace fixture is explicitly dynamic JSON, while the scope
uses a `TypedDict` matching the qualification helper's keyword contract. The
tests verify evidence binding and sanitization through synthetic archives.


The read-only HIL doctor suite now joins strict Mypy. Eleven initial diagnostics
covered missing fixture annotations, a fake HA API, and intentionally absent
entry data in one malformed fixture. The test casts those dynamic cases at the
HA boundary and keeps its no-write readiness assertions intact.


The public archive export suite now joins strict Mypy. Eleven diagnostics
involved optional decoded work-mode state, fake API/service boundaries, a
monkeypatched ZIP callback, an untyped plan payload, and conditional verifier
results. The tests now narrow those states and adapt only their synthetic
boundaries. They validate local generated archives.


The shared capture-test helpers and observer-contract suite now join strict
Mypy. Thirty initial diagnostics covered the fake observer/client helpers,
synthetic Bleak characteristics, and Home Assistant's decorated WebSocket
boundary. Explicit helper contracts and narrow casts preserve the test's real
client notification path and its fail-incomplete evidence assertions.


The scenario planning and evidence-verdict suite now joins strict Mypy. Fourteen
diagnostics involved intentionally dynamic evidence dictionaries expanded into
keyword-only verdict helpers and three missing test annotations. The runtime
validated JSON fixtures are cast only at those helper boundaries; fail-closed
verdict assertions remain unchanged.


The private HIL trace CLI suite now joins strict Mypy. Fourteen diagnostics
were missing pytest fixture/parameter contracts plus a fake-API type change
between route variants. The test parameters are explicit, and the variant fake
is dynamic only where the CLI factory swaps implementations. Malformed trace,
interrupted capture, partial-file cleanup, and route-reporting assertions stay
intact.
