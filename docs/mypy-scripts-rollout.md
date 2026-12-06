# Mypy rollout for repository scripts

## Baseline

The refreshed baseline was measured from `origin/devel` at
`3088dc5e6351049a7ea463e5925b0a4b0fa85e95` in Python 3.14.10 with Mypy 2.4.1.
The baseline `pyproject.toml` selected only the integration and excluded
`scripts`, so the audit used a temporary copy of its Mypy configuration with
only those file and exclusion selectors removed, plus
`--explicit-package-bases --no-incremental scripts`.

That audit checked 109 script source files and reported 286 diagnostics owned by
47 script files. A further 187 diagnostics came from three test modules imported
by the disabled-trace benchmark; they were transitive test debt, not script
diagnostics. The benchmark now owns a small local harness and no longer imports
test modules.

| Error class | Diagnostics |
| --- | ---: |
| `arg-type` | 107 |
| `union-attr` | 56 |
| `index` | 43 |
| `operator` | 29 |
| `assignment` | 17 |
| `no-untyped-def` | 7 |
| `var-annotated` | 6 |
| `misc` | 6 |
| `call-overload` | 4 |
| `list-item` | 3 |
| `import-not-found` | 3 |
| `type-var` | 2 |
| `unreachable` | 1 |
| `attr-defined` | 1 |
| `return-value` | 1 |
| **Total owned by scripts** | **286** |

## Rollout and checked scope

The rollout used three reviewable passes: type the shared API and transport
boundaries; validate JSON, evidence, and qualification schemas before narrowing
their values; then type the CLI, orchestration, and repository automation. The
final gate includes all 143 files under `scripts`, including nested HIL,
qualification, evidence, and standalone tooling modules.

The shared Mypy configuration sets `explicit_package_bases = true` so scripts
resolved from the repository root have one module name, including when a module
is reached through both the CLI and the integration. The CI and documented local
command is:

```bash
mypy custom_components/allpowers_ble scripts
```

The integration remains checked by the same command. The final tree selects
143 script modules and 34 integration modules (177 first-party source files).
The earlier 109-script/286-diagnostic count above is the historical baseline,
not the final checked scope. `tests` remains outside this issue's checked scope
for coordination with the separate test typing workstream; no files under
`scripts` are excluded. There are no temporary or permanent script exclusions
and no broad import-following or
`ignore_missing_imports` overrides for owned modules. The existing narrow
third-party metadata exceptions in `pyproject.toml` remain limited to Bleak,
Home Assistant, and Voluptuous packages. `websockets` is installed from
`requirements_hil.txt` in the CI Mypy environment; the standalone HIL smoke uses
its own environment from that same requirements file.

## Milestones

1. Establish and retain the revision-specific baseline and error inventory.
2. Keep the existing integration gate intact while typing script-owned domain,
   transport, and validation boundaries.
3. Remove the script debt and make the full assigned tree part of the existing
   local and CI Mypy command.
4. Keep every checked script in the shared command on future changes; coordinate
   test-only typing scope with its owning workstream.

At the completed implementation revision, rebased on current `devel`, the
configured CI command checks 177 files (143 scripts and 34 integration modules)
with no Mypy diagnostics. A temporary invalid return annotation in a newly
checked script module failed this exact command with a `return-value` diagnostic;
the probe file was removed and the unchanged command passed again. No hardware
behavior or authorization claim is
inferred from static analysis.
