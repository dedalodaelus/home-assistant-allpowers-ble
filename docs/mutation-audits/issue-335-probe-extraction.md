# Issue 335: probe-test extraction mutation follow-up

This focused offline check covers the GATT capability and service-ownership
guards exercised by tests moved in PR #466. At historical revision
`675bcee6df8d508c58d6ece30fd9d0b42f76d49a`, each mutant was applied alone to
`custom_components/allpowers_ble/client.py`, tested, and immediately reverted.
No mutant production code or mutation tooling remains. No physical device was
used.

The mutation runs used a disposable detached worktree at PR head
`675bcee6df8d508c58d6ece30fd9d0b42f76d49a`, with only the proposed test changes
copied into it. The original source was restored before the final baseline run;
the disposable worktree was then removed.

Environment: Python 3.14.10 in a confirmed Dev Container. Each pytest process
used its own `--basetemp` and `cache_dir`; those directories were removed after
the process exited, and logs were kept outside the repository.

| ID | Exact historical mutation | Historical test nodes | Mutant result and behavioral evidence |
| --- | --- | --- | --- |
| M8 | In `client.py::_required_characteristics`, replace both service-scoped `service.get_characteristic(UUID)` lookups with collection-wide `services.get_characteristic(UUID)`. | `tests/test_gatt_topology.py::test_probe_rejects_misplaced_characteristics_before_io[members0]`, `[members1]`, `[members2]` | **Killed: 3 failed.** The `finally` trace assertion reported non-null notify and write targets and one status-request write (`a5 65 b1 00 01 06 01 00 00 00 00 00`). Misplaced characteristics reached fake notification setup and GATT write. |
| M9 | In `client.py::_required_characteristics`, remove the notify/indicate property guard. | `tests/test_client_probe_runtime.py::test_probe_rejects_invalid_gatt_properties_before_io[notify-properties0]`, `[notify-properties1]` | **Killed: 2 failed.** The `finally` trace assertion reported non-null notify and write targets and one status-request write (`a5 65 b1 00 01 06 01 00 00 00 00 00`). Characteristics without notify/indicate capability reached fake notification setup and GATT write. |

The baseline and final restored-code run of the combined seven nodes passed. The
two M9 nodes also passed immediately after restoring the M9 guard. The mutant
runs were counted as killed because the direct `finally` assertions observed
the forbidden fake-GATT setup and write; the later status timeout alone was not
counted as detection. These results validate test behavior against the two
mutations, not physical BLE behavior.

Reproduce the historical restored baseline at
`675bcee6df8d508c58d6ece30fd9d0b42f76d49a` with:

```bash
USE_REAL_HOMEASSISTANT=0 pytest -vv \
  tests/test_client_probe_runtime.py::test_probe_rejects_invalid_gatt_properties_before_io \
  tests/test_gatt_topology.py::test_probe_rejects_misplaced_characteristics_before_io
```

For the historical mutations, edit
`custom_components/allpowers_ble/client.py::_required_characteristics` as
described above, then run only the listed nodes and restore the original file.
At the current head, GATT validation lives in
`custom_components/allpowers_ble/device_client/gatt.py`; see the
[package-layout audit](issue-335-package-layout.md) for the recorded M8/M9
package-layout replay. This historical audit intentionally keeps the source
path that existed at its recorded revision.
