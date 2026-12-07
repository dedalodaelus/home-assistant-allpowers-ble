# Issue 335: package-layout safety mutation replay

This replay checks that the safety tests still detect critical mutations after
the device-client modules moved into `device_client/`. Each mutation was
applied alone to its new owning module, run against its fake-GATT regression,
and restored before the next mutation.

Environment: Python 3.14.10 with `USE_REAL_HOMEASSISTANT=0`. The restored
baseline passed all eight selected nodes. No physical device was used.

| ID | Mutation in the new owner | Regression node | Detection |
| --- | --- | --- | --- |
| M2 | In `device_client/transactions.py::_safe_output_snapshot`, pass `None` instead of the pending output transaction to the readiness decision. | `tests/test_client_logic.py::test_transaction_rejects_unconfirmed_dependent_write[output]` | **Killed.** The trace assertion reported a second output frame (`0x21`): `pending transaction caused an extra GATT write`. |
| M3 | In `device_client/transactions.py::_safe_settings_snapshot`, omit the pending transaction when `control_kind == "keepalive"`. | `tests/test_client_logic.py::test_transaction_keepalive_rejects_pending_settings` | **Killed.** The trace assertion reported a second stale settings frame (`0xA0`): `keepalive replayed an unconfirmed settings target`. |
| M7 | In `device_client/transactions.py::_runtime_model_support`, reuse stored settings revision whenever settings exist, without requiring current-session freshness. | `tests/test_client_runtime.py::test_reconnect_requires_current_session_settings_for_write_capability` | **Killed.** The trace assertion observed an output frame after reconnect and reported `stale prior-session settings authorized an output GATT write`. The injected write also scheduled a refresh task, which the fixture reported during teardown. |
| M8 | In `device_client/gatt.py::required_characteristics`, use collection-wide UUID lookups instead of service-scoped lookups. | `tests/test_gatt_topology.py::test_probe_rejects_misplaced_characteristics_before_io` (`members0`, `members1`, `members2`) | **Killed: 3 cases.** The `finally` trace assertions observed the misplaced notification/write targets and status-request write. |
| M9 | Disable the `notify`/`indicate` property guard in `device_client/gatt.py::required_characteristics`. | `tests/test_client_probe_runtime.py::test_probe_rejects_invalid_gatt_properties_before_io[notify-properties0]` and `[notify-properties1]` | **Killed: 2 cases.** Each `finally` trace assertion observed the invalid notification target, write target, and status-request write. |

After restoration, the combined targeted baseline passed all eight selected
nodes. These checks show that the synthetic tests reject the listed
implementation regressions; they do not prove physical BLE behavior or HIL
qualification.
