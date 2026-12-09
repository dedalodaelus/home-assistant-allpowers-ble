# Issue 245: targeted BLE safety mutation audit

This is a bounded offline audit of existing BLE safety assertions. Mutations
were applied one at a time to production code, tested, and reverted before the
next mutation. No mutation tooling or production changes remain.

Baseline on Python 3.14, before and after the assertion changes:

- `USE_REAL_HOMEASSISTANT=0 pytest tests/test_protocol_codec.py tests/test_client_logic.py tests/test_client_runtime.py tests/test_gatt_topology.py` — 312 passed.
- Historical command before the lifecycle test split: `USE_REAL_HOMEASSISTANT=1 pytest tests/homeassistant/test_lifecycle_runtime.py` — 61 passed. The scenarios now live in [setup](../../tests/homeassistant/_lifecycle/test_lifecycle_setup.py), [reconfigure](../../tests/homeassistant/_lifecycle/test_lifecycle_reconfigure.py), [migration](../../tests/homeassistant/_lifecycle/test_lifecycle_migration.py), [client recovery](../../tests/homeassistant/_lifecycle/test_lifecycle_client_recovery.py), and [entity](../../tests/homeassistant/_lifecycle/test_lifecycle_entities.py) tests; shared fixtures are in [support.py](../../tests/homeassistant/_lifecycle/support.py).

## Mutations

All nine mutants below were already detected by the original tests before this
PR. This audit therefore does not claim that the new assertions newly kill
these mutants. For M2, M3, M6, M8, and M9, the original `pytest.raises`
expectations detected the missing rejection; the added `finally` assertions
make the forbidden GATT write or notification setup directly observable. For
M7, the original capability assertion detected the mutant, while this PR also
moves the attempted write before that assertion and verifies the GATT trace,
providing direct behavioral evidence for stale-session safety.

| ID | Invariant and precise mutation | Original test and outcome | What this PR adds |
| --- | --- | --- | --- |
| M1 | Combined output bitmap: change `codec.py::encode_output_control` from `flags |= OUTPUT_LIGHT_MASK` to `flags |= OUTPUT_AC_MASK`. | `tests/test_protocol_codec.py::test_encode_output_vectors[False-False-True-32-81]`; `...[True-True-True-35-82]` — already killed by the original exact-frame/checksum assertions; flags changed from `0x20`/`0x23` to `0x02`/`0x03`, with corresponding checksum changes. | No new assertion; existing exact-frame and XOR-checksum coverage remains the detector. |
| M2 | Transaction ordering: in `client.py::_safe_output_snapshot`, replace `pending = self._pending_output_transaction` with `pending = None`. | Historical node before the private-package split: `tests/test_client_logic.py::test_transaction_rejects_unconfirmed_dependent_write[output]` — bypassing the guard emitted a second DC frame (`0x21`). | Current node: `tests/_client_logic/test_transactions.py::test_transaction_rejects_unconfirmed_dependent_write[output]`. Its `finally` assertion requires exactly one GATT write. |
| M3 | Keepalive replay: in `client.py::_safe_settings_snapshot`, bypass the pending-transaction guard when `control_kind == "keepalive"`. | Historical node before the private-package split: `tests/test_client_logic.py::test_transaction_keepalive_rejects_pending_settings` — bypassing the guard emitted a second stale-settings frame (`0xA0`) while target (`0xA1`) was pending. | Current node: `tests/_client_logic/test_transactions.py::test_transaction_keepalive_rejects_pending_settings`. Its `finally` assertion requires exactly one GATT write. |
| M4 | Contradictory confirmation: in the output notification match, omit `packet.dc_enabled == pending_output.target_dc`. | `tests/test_client_logic.py::test_consecutive_output_commands_handle_delayed_and_duplicate_confirmations` — already killed by the original transaction-state assertion when contradictory DC-off telemetry cleared a DC-on target. | No new assertion; existing pending-transaction state check remains the detector. |
| M5 | Late confirmation: replace the output notification deadline decision `elif now > pending_output.confirm_deadline_monotonic` with `elif False`. | `tests/test_client_logic.py::test_transaction_expiration_during_write_keeps_group_ambiguous[False-output]` — already killed by the original expected block-version and subsequent-write assertions. | No new assertion; existing ambiguity/recovery checks remain the detector. |
| M6 | Read-only capability: replace the production capability/presence guard in `client.py::_require_feature_write_capability_unlocked` with an unconditional return. | `tests/test_client_logic.py::test_write_commands_are_rejected_for_read_only_profiles` — already killed by the original missing-rejection expectation; bypassing the guard allows the output command to attempt a write. | Added a `finally` assertion requiring zero GATT writes, explicitly attributing the side effect to an unauthorized control attempt. |
| M7 | Session freshness: in `client.py::_runtime_model_support`, allow stored settings revision reuse whenever `_settings` exists, without requiring `_settings_are_fresh()`. | Historical node before the private-package split: `tests/test_client_runtime.py::test_reconnect_requires_current_session_settings_for_write_capability`. With the mutation, prior-session revision evidence also allows an output frame after reconnect. | Current node: `tests/_client_runtime/test_connection.py::test_reconnect_requires_current_session_settings_for_write_capability`. Its trace assertion requires only the initial status request. |
| M8 | GATT ownership: in `client.py::_required_characteristics`, replace service-scoped characteristic lookup with collection-wide lookup. | `tests/test_gatt_topology.py::test_runtime_rejects_misplaced_characteristics_before_io[members0]`, `[members1]`, `[members2]` — already killed by the original missing-rejection expectation; the bypass lets misplaced characteristics reach setup. | Added `finally` assertions requiring no notification target and no GATT writes, explicitly attributing the forbidden setup/I/O effects. |
| M9 | GATT properties: remove the `notify`/`indicate` property check in `client.py::_required_characteristics`. | `tests/test_client_runtime.py::test_connection_rejects_invalid_gatt_properties_before_io[notify-properties0]`, `[notify-properties1]` — already killed by the original missing-rejection expectation; without the check, a characteristic lacking notification capability reaches setup. | Added `finally` assertions requiring no notification callback or GATT write, explicitly attributing the forbidden setup/I/O effects. |

## Unusable attempt

The M3 guard bypass was first run against
`test_automatic_keepalive_does_not_replay_pending_settings`. With the guard
removed, the expected recovery reconnect did not occur and the maintenance loop
did not terminate. That attempt was interrupted and is **not counted as a
kill**. The same mutation was then run against the direct keepalive test in M3,
which completed and recorded the extra GATT write. The original rejection
expectation already detected this mutation; the attempt confirmed the side
effect used to describe it in M3.

All mutation outcomes above are deterministic fake-BLE regression evidence.
They do not establish physical device behavior or HIL qualification.

## Replay on the current split test tree

For PR #468 review, the M2, M3, and M7 mutants were replayed against the
current nodes named above, one production mutation at a time, then restored.
The focused runtime baseline passed all three nodes; the real-Home-Assistant
M2 baseline passed its service node. The same four nodes passed again after
restoration. No production mutation remains in the working tree.

| Mutant | Exact behavioral replay and result |
| --- | --- |
| M2 | Set `_pending_output_transaction` to `None` in `_safe_output_snapshot`. `tests/_client_logic/test_transactions.py::test_transaction_rejects_unconfirmed_dependent_write[output]` failed because the expected `StateUnavailableError` was absent and the trace had two frames: initial AC (`0x22`) followed by the forbidden dependent DC (`0x21`). `tests/homeassistant/_lifecycle/test_lifecycle_entities.py::test_pending_transaction_blocks_real_service_until_notification[output]` also failed because the expected `HomeAssistantError` was absent and the real-HA service path recorded a second GATT write. This verifies the actual entity-service regression as well as the lower-level guard. |
| M3 | Bypass the pending-settings guard for `control_kind == "keepalive"`. `tests/_client_logic/test_transactions.py::test_transaction_keepalive_rejects_pending_settings` failed because `StateUnavailableError` was absent and the trace contained the requested settings frame (`0xA1`) followed by the forbidden stale replay (`0xA0`). |
| M7 | Reuse a stored settings revision without checking `_settings_are_fresh()`. `tests/_client_runtime/test_connection.py::test_reconnect_requires_current_session_settings_for_write_capability` failed because `StateUnavailableError` was absent and the GATT trace contained an output frame after the reconnect's status request. |

These are behavioral kills: each mutant triggers the test's rejection or
forbidden-write assertion. The real-HA case exercises a synthetic BLE
transport inside Home Assistant; it is not evidence from a physical device.
The audit does not claim that these three replays newly kill the mutants; it
records that the moved tests still detect them and that the M2 service
regression is covered at its real-HA integration boundary.
