# Issue 335: package-layout safety mutation replay

This audit records behavioral mutation checks on two revisions. M2, M3, and
M7 were replayed on the combined tree after #468 was incorporated. M8 and M9
are retained as historical evidence from the earlier package-layout commit;
they were not rerun as part of the focused review correction.

## M2, M3, and M7 on the combined tree

- Base branch revision: `6bb508182b5d9fb73e641e776206c7e70f1b71ef`
- Audited head revision: `238919c89a25a4e4b4fbec28e32eef612a66c190`
- Environment: Python 3.14.10, `USE_REAL_HOMEASSISTANT=0`
- No physical device was used.

Before mutation, all three current nodes passed together. Each production
mutation was then applied alone, tested against its owning regression, and
restored immediately. The corresponding restored node passed after each
mutation. The three-node baseline passed again after all restorations.

| ID | Exact mutation | Current regression node | Detection |
| --- | --- | --- | --- |
| M2 | In `device_client/transactions.py::_safe_output_snapshot`, pass `None` instead of `owner._pending_output_transaction` as `pending_transaction`. | `tests/_client_logic/test_transactions.py::test_transaction_rejects_unconfirmed_dependent_write[output]` | **Killed by the forbidden TX assertion.** The trace had two frames: initial AC-on `a56500b10101002253`, followed by the prohibited dependent DC-on `a56500b10101002150`. The test reported `pending transaction caused an extra GATT write`. The test passed after restoring the pending-transaction argument. |
| M3 | In `device_client/transactions.py::_safe_settings_snapshot`, pass `None` for `pending_transaction` when `control_kind == "keepalive"`. | `tests/_client_logic/test_transactions.py::test_transaction_keepalive_rejects_pending_settings` | **Killed by the forbidden TX assertion.** The trace had the requested settings target `a56500b1010202a102d3`, followed by the prohibited stale keepalive replay `a56500b1010202a002d2`. The test reported `keepalive replayed an unconfirmed settings target`. It passed after restoring the guard. |
| M7 | In `device_client/transactions.py::_runtime_model_support`, reuse the stored settings revision whenever `owner._settings` exists, omitting the `_settings_are_fresh()` requirement. | `tests/_client_runtime/test_connection.py::test_reconnect_requires_current_session_settings_for_write_capability` | **Killed by the forbidden TX assertion.** After the status request `a565b100010601000000000000`, the trace contained the prohibited AC-on control frame `a56500b10101002253`, authorized from stale prior-session settings. The test reported `stale prior-session settings authorized an output GATT write`. It passed after restoring the current-session freshness check. |

These observations show that each current regression detects its specific
prohibited fake-GATT write, not merely that the mutant causes a test failure.
The results are synthetic evidence and do not establish physical BLE behavior
or HIL qualification.

## M8 and M9 historical replay

These two results were recorded at the earlier package-layout revision
`af7d92e8b5101547c8a1070615710aa850540617`, before #468's test reorganization.
They are preserved as historical evidence and were not rerun for this review
correction.

| ID | Mutation and historical regression nodes | Detection |
| --- | --- | --- |
| M8 | In `device_client/gatt.py::required_characteristics`, use collection-wide UUID lookups instead of service-scoped lookups. Historical node: `tests/test_gatt_topology.py::test_probe_rejects_misplaced_characteristics_before_io` (`members0`, `members1`, `members2`). | **Killed: 3 cases.** The `finally` trace assertions observed the misplaced notification/write targets and status-request write. |
| M9 | Disable the `notify`/`indicate` property guard in `device_client/gatt.py::required_characteristics`. Historical nodes: `tests/test_client_probe_runtime.py::test_probe_rejects_invalid_gatt_properties_before_io` (`notify-properties0`, `notify-properties1`). | **Killed: 2 cases.** Each `finally` trace assertion observed the invalid notification target, write target, and status-request write. |

The #466 historical source path is documented separately in
[the probe-extraction audit](issue-335-probe-extraction.md). The current GATT
owner is `device_client/gatt.py`; that current ownership is not retroactively
applied to the historical #466 evidence.

No mutation tooling or mutant production code remains.
