# Release checklist

## Repository settings

- Public GitHub repository with a concise description.
- Topics: `home-assistant`, `hacs`, `custom-component`, `bluetooth`, `ble`,
  `esphome-bluetooth-proxy`, and `allpowers`.
- Vulnerability reporting enabled.
- Branch protection/ruleset requires exactly one status check: `Gate all required checks`.
- The `Merge gate` workflow's `Gate all required checks` job transitively
  enforces CI, HACS, Hassfest, title, dependency review, and CodeQL checks.
- Every applicable required check must have a successful conclusion tied to the
  current PR revision and workflow attempt. `neutral`, `skipped`, missing, and
  pending results do not pass; the optional HIL check is required only for
  non-draft PRs to `main` when `REQUIRE_HIL_STABLE_GATE=true`.
- The HIL check binds evidence to the PR revision and workflow attempt, but does
  not record whether strict mode was enabled for that run. If maintainers enable
  `REQUIRE_HIL_STABLE_GATE` while a qualifying PR is already open, rerun HIL in
  strict mode and rerun Gate all required checks before relying on its result as strict
  qualification. A prior green metadata-validation run may have completed while
  the setting was disabled.
- The [repository Actions settings](https://github.com/dedalodaelus/home-assistant-allpowers-ble/settings/actions)
  reported `default_workflow_permissions: write` and permission for Actions to
  create and approve pull requests when checked on 2026-12-13. These settings are
  mutable observations, not required defaults; verify them when operating the
  workflows. Repository workflows declare top-level `permissions: {}` and grant
  token scopes at job level.
- All third-party GitHub Actions are pinned to full immutable commit SHAs with
  version comments and updated via Dependabot pull requests.
- Write access is not limited to release publication: promotion and return-sync
  jobs grant `contents: read` and `pull-requests: write`; Release Please grants
  `contents: write` and `pull-requests: write`; other workflows have their own
  scoped permissions. Review the active workflow files when scopes change.

## Branch workflow and promotion

- Day-to-day work merges into `devel` through reviewed pull requests.
- Promotion into `main` happens through reviewed pull requests from `devel`.
- Urgent production fixes may target `main` only from `hotfix/*` branches cut
  from `main`, then must be propagated back to `devel`.
- Release Please runs only on `main` and remains the single writer for
  `CHANGELOG.md` and release tags.
- Dependabot pull requests target `devel`.
- Direct commits into `devel` and `main` are not permitted. Pull requests into `main` are only allowed from `devel` or from `hotfix/*` branches cut from `main`.
- Prepare routine promotion by manually dispatching **Promote devel to main** on
  `main`. It creates or reuses a draft PR and never merges or publishes.
- After **Sync main to devel** reaches default `main`, pushes to `main` prepare
  or reuse a reviewed return-sync PR when `main` is not already an ancestor of
  `devel`. A manual dispatch from `main` recovers missed events. Enable **Allow
  GitHub Actions to create and approve pull requests**; a maintainer may need to
  approve the created PR's workflow runs before required checks execute.
- Review the exact `main` → `devel` PR and merge with a merge commit. The sync
  carries production commits and Release Please metadata; it neither publishes
  nor verifies a release. Confirm publication and HACS assets through the
  Release Please workflow separately.
- The active `devel` ruleset permits squash merges for ordinary PRs. The deployed
  return-sync process is an explicitly reviewed ancestry-preserving merge
  exception and does not waive required checks. The merge-method rule's
  configured repository-role bypass is available only in pull requests; an
  authorized actor must use it for an explicitly maintainer-authorized
  return-sync merge commit. This does not bypass the independent required-check
  ruleset, which has no bypass actor. Do not infer the mechanism used by historic
  merges. See the [development guide](development.md#returning-production-changes-from-main-to-devel).
  **Gate all required checks** requires
  an Actions run display title that binds each required check to its workflow/job
  identity, PR number, repository, exact base/head SHAs, tested `github.sha`
  merge revision. The latest run attempt is read from Actions and tied to the
  named job through that attempt's jobs endpoint and matching check-run ID;
  the display title does not claim to identify a rerun attempt. Mutable PR
  association fields do not establish this evidence. If `devel` advances, close and reopen the PR to trigger fresh
  `reopened` runs; verify each required check links to a successful run with the
  current revision evidence and confirm **Gate all required checks** completed for that merge
  revision. This current-base procedure is manual, not enforced by the active
  ruleset; no required-check bypass actor is configured.
- If the sync PR conflicts, branch protection requires updating `main` from
  `devel`, or linear history prevents an ancestry-preserving merge, stop for a
  maintainer-reviewed recovery. Do not update the `main` head from `devel`,
  bypass protection, or resolve conflicts automatically. Identical trees do not
  prove synchronized histories.
- Enable **Allow GitHub Actions to create and approve pull requests**. A
  maintainer with write access may need to select **Approve workflows to run**
  for CI on the `GITHUB_TOKEN`-created PR.
- The workflow is deployed on `main`. The observed return-sync run
  [48836972900](https://github.com/dedalodaelus/home-assistant-allpowers-ble/actions/runs/48836972900)
  followed reviewed PRs [#551](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/551),
  [#552](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/552),
  and [#553](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/553).
  At refs `main=f88dcaff` and `devel=fc4fe66` on 2026-12-13, `main` is an
  ancestor of `devel`; equal trees alone do not establish this.
- Approval of a `GITHUB_TOKEN`-created PR's workflow runs may require a
  maintainer to select **Approve workflows to run**. Repository permission for
  Actions to create and approve PRs does not approve each run. If concurrent
  changes invalidate current-base evidence or cause conflicts, stop for
  maintainer-reviewed recovery; never merge unreleased `devel` work into `main`
  solely to unblock synchronization.

### Internal stabilization promotion without publication

For the 1.3.3 structural stabilization cycle, the reviewed `devel` to `main`
promotion may be merged while 1.3.2 remains the latest public release. The
promotion PR carries accepted code; it does not authorize a release. Release
Please may open or update a publication PR from the commits on `main`, but any
intermediate 1.3.3 PR must remain unmerged. Do not create a 1.3.3 tag or
release. The next intended public release is 1.4.0, whose reviewed Release
Please PR owns the version/changelog update and publication tag. Keep the
promotion, return-sync and release-publication workflows separate; do not
bypass branch protection or edit release metadata manually.

After the promotion workflow is available on default `main`, verify its
maintainer-authorized dispatch and the structural audit's manual dispatch on
`main`. Record the exact workflow run and result in their existing issue
acceptance evidence. A successful dispatch verifies workflow operation; it is
not a release and does not satisfy physical HIL criteria.

## Code and metadata

- `manifest.json` version is valid SemVer.
- Release tags use plain `X.Y.Z` (no `v` prefix).
- Minimum Home Assistant version is still justified.
- Spanish translation tree matches the keys and placeholders of `translations/en.json`.
- Compatibility documentation distinguishes code-profile recognition, feature
  inventory, per-feature evidence, and project hardware support tiers. Tier
  claims are scoped to model, hardware revision, firmware, and observed route;
  they are not Home Assistant IQS ratings or write permissions.
- Changelog describes user-visible and protocol-safety changes.

## Validation

```bash
make clean
make all
python scripts/build_release.py --clean
python scripts/validate_release_metadata.py --tag X.Y.Z --zip-path dist/allpowers_ble.zip --checksum-path dist/allpowers_ble.zip.sha256 --write-checksum --verify-checksum
python scripts/validate_repository.py
python scripts/check_version.py X.Y.Z
```

Inspect the archive:

```bash
unzip -l dist/allpowers_ble.zip
sha256sum dist/allpowers_ble.zip
sha256sum --check dist/allpowers_ble.zip.sha256
```

`manifest.json` must be at archive root and no cache file may be present.
The builder's `--clean` option replaces only the requested archive after a
successful build; it leaves other output-directory contents intact. Custom
destinations must end in `.zip`, be outside the integration source tree, and
cannot use parent traversal (`..`) or a symlinked path component. The source
integration path and tree also cannot contain symlinks. A failed build must
preserve an existing archive.

## Hardware

The current qualification matrix uses schema v3. Its completed two-route R600
Gold campaign (#353) is scoped to hardware revision `0.3`, firmware `0.2`, and
observed `local_adapter` and `active_proxy` routes, with `operator_attested`
assurance. The exact run records and build provenance are in the
[qualification matrix](../tests/hil/qualification_matrix.json). This scoped
campaign does not establish the broader no-scope
`python scripts/validate_hil_qualification.py --require-pass` release gate;
evaluate that gate separately before claiming it passes. This checklist update
does not enable or weaken the stable HIL gate.

- Re-test discovery and setup.
- Re-test status refresh and stale availability.
- Re-test AC, DC, and light preservation.
- Re-test settings preservation when settings changed.
- Re-test reconnect, Home Assistant restart, and proxy route change.
- Run without unexplained protocol or watchdog errors for a representative period.
- Keep a schema-v3 revision record for every verified hardware revision and separate run
  records for each firmware and observed route. Do not share results across
  firmware versions or routes.
- Review physically validated controls against ADR 0017's per-control
  physical evidence and runtime safety requirements. A support tier never grants
  write access; the complete matrix and 24-hour soak are separate release/support
  evidence gates.
- Review experimental production controls under [ADR 0018](architecture/decisions/0018-allow-reviewed-experimental-controls-from-community-evidence.md).
  The existing HIL tiers and qualification requirements continue to apply.
- Import verified public guided-run evidence with
  `python -m scripts.hil import <zip> --dry-run`, inspect the proposed profile,
  scope, evidence paths, and limitations, then use `--apply` to write it.
- Keep the original ZIP and hashed report immutable. Import is not physical
  review; apply an explicit review record only after inspecting the imported
  evidence.
- Keep imported results inconclusive until the supporting physical evidence
  has been reviewed and the applicable review record with explicit
  `operator_attested` or `independently_reviewed` assurance has been applied.
  Store sanitized imported evidence under
  `tests/hil/fixtures/<revision-id>/`.
- Run `python scripts/validate_hil_qualification.py` before opening the release PR.
- For stable promotion where HIL is mandatory, enforce the gate with
  `REQUIRE_HIL_STABLE_GATE=true` and run
  `python scripts/validate_hil_qualification.py --require-pass`. Add
  `--max-age-days N` only when the reviewer requests a finite freshness audit.
- The ordinary CI validator checks matrix structure and evidence reviews offline.
  The no-scope strict gate checks the newest eligible, complete, verified-build
  result for every reported firmware and every route with eligible evidence; it
  does not itself require both supported routes. If this release requires both
  routes, verify that each firmware has eligible results on `local_adapter` and
  `active_proxy` before approval. A newer eligible failure supersedes an older
  pass; incomplete and inconclusive imports do not. Scenarios require PASS;
  write capabilities may use evidence-backed `not_applicable` with a rationale.
  Legacy results do not qualify.

## Curated release notes

Release Please generates only the technical commit list. Before merging its
release PR into `main`, add a short summary for users to the PR body. When the
PR is merged, Release Please publishes the version block of that body as the
GitHub release body, which users also see through HACS. The summary is not
written to `CHANGELOG.md`, which contains only the generated entries.

1. Edit the PR body last, when no other change to `main` is pending. While the
   release PR is open, a later Release Please run on `main` regenerates the body
   and discards manual edits. Keep a copy of the text, and confirm that it is
   still in the PR body immediately before merging.
2. Add a `### Release notes` section directly below the `## [X.Y.Z]` version
   heading and above the generated sections, such as `### Features` and
   `### Bug Fixes`. Leave the PR title, the version heading, the `---`
   separators, and the generated entries unchanged.
3. Write in English for users of the integration. Include whichever of these
   apply:
   - what users gain, such as new models or controls and notable fixes;
   - breaking changes and required actions, such as reinstalling, reconfiguring,
     or a new minimum Home Assistant version;
   - experimental status and safety caveats;
   - links to the relevant documentation, as absolute URLs because the text is
     also shown outside GitHub.
4. Keep it short, and leave out internal tooling unless it affects users. The
   generated list below remains the technical detail.
5. The maintainer writes or approves this section before merging the release PR.
   An agent may draft it. Do not edit `CHANGELOG.md` by hand; Release Please
   owns it.

Use 1.3.2 as the reference example. The maintainer added the section to the body
of [release PR #436](https://github.com/dedalodaelus/home-assistant-allpowers-ble/pull/436)
before merging it. The
[published 1.3.2 release](https://github.com/dedalodaelus/home-assistant-allpowers-ble/releases/tag/1.3.2)
shows it above the generated `### Bug Fixes` entry, and `CHANGELOG.md` contains
only that generated entry.

## Publishing

Release Please creates the public release and tag from `main`. The Release
workflow checks that the tag commit is on `main`, then builds the HACS archive
at that commit and validates its version, metadata, checksum, installed-archive
smoke test, and layout. The candidate summary records the tag, commit, tree,
and SHA-256. The publishing job uses that candidate and reports completion
after downloading and verifying both published assets against the approved digest.

The public release can appear before `allpowers_ble.zip` and
`allpowers_ble.zip.sha256` are available. Treat a failed Release run as
incomplete until a publishing run verifies the pair.

### Release asset recovery

1. Inspect the existing release with `gh release view TAG --json assets`.
2. From `main`, run **Actions → Release → Run workflow** with `tag=TAG` and
   `dry_run=true`. Review the candidate summary and upload plan. The tag must
   already have a release, point to a commit on `main`, and contain the build
   and installed-archive smoke tooling.
3. Run again with the same tag and `dry_run=false`. Recovery uploads only
   missing assets, rechecks both remote files, and leaves matching assets in
   place on subsequent runs. The tagged dispatch skips Release Please.
4. If recovery detects conflicting bytes, the maintainer must establish which
   bytes are correct before removing an asset. After confirming the bad asset,
   use `gh release delete-asset TAG ASSET_NAME` for that asset and repeat
   recovery. A different Python or zlib build can change ZIP bytes and trigger
   this review.
5. Keep the existing tag and version during recovery. If the validated content
   itself is defective, ship a fix through the ordinary Release Please path.
