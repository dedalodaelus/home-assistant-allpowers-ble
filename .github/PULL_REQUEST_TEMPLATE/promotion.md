:robot: I have prepared the promotion from `devel` to `main` *beep* *boop*
---

## Summary

This PR promotes the current `devel` changes to `main`.

### Changes

<!-- GENERATED_COMMITS -->

### Tests

Changed test files, not test results:

<!-- GENERATED_TESTS -->

## Promotion review

- BLE protocol and safety impact:
- Transport and connection-management changes:
- Writable-control changes:
- Home Assistant compatibility:
- Supported hardware and HIL qualification status:
- Documentation and translation changes:
- Release Please impact and expected handoff:

### Validation

Do not mark checks as passed before they finish.

- [ ] CI, HACS validation, Hassfest, CodeQL, dependency review, and Merge gate
- [ ] Review the structural quality audit; record fix, defer, or accept rationale for material findings.

### Manual pre-merge checklist

- [ ] Review all included changes and confirm release metadata/history is not downgraded or lost.
- [ ] If GitHub requires approval for workflows from this `GITHUB_TOKEN`-created PR, a user with write access selects **Approve workflows to run**.
- [ ] Mark ready for review and wait for required checks to pass.
- [ ] Merge manually after review; this PR does not publish a release.
