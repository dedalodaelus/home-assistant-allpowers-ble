"""Independent SemVer 2.0.0 cases shared by repository entrypoint tests."""

VALID_SEMVER = (
    "0.0.0",
    "1.4.0",
    "1.4.0-rc.1",
    "1.4.0+build.1",
    "1.4.0-rc.1+build.5",
    "1.4.0-01a",
    "1.4.0+001",
)

INVALID_SEMVER = (
    "01.4.0",
    "1.4",
    "1.4.0-rc.01",
    "1.4.0-rc..1",
    "1.4.0+build..5",
    "1.4.0-beta_test",
    "1.4.1\u0660",
    "1.4.0-\u0661",
)

PRECEDENCE_ORDER = (
    "1.0.0-alpha",
    "1.0.0-alpha.1",
    "1.0.0-alpha.beta",
    "1.0.0-beta",
    "1.0.0-beta.2",
    "1.0.0-beta.11",
    "1.0.0-rc.1",
    "1.0.0",
)
