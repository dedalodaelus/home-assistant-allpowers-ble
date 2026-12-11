# HA test dependency synchronizer fixtures

`old/components` is the recorded pre-migration dependency snapshot for Home
Assistant 2026.10.4. It remains so tests can cover upgrading from the former
stack to the current 2026.11.3 baseline; it is not the active test baseline.
`new/components` is a synthetic second release used to prove the generator
reacts to changed manifest pins and dependency topology; it does not claim to
represent a published Home Assistant release. Its USB manifest represents
renames only as an old distribution removed and a new distribution added. The
synchronizer must not infer alias mappings.
