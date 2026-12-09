"""Fixtures shared only by the HIL CLI behavior suites."""

import pytest

from tests.hil.support.cli_fixtures import (
    RegistryData,
    build_allpowers_registry,
)


@pytest.fixture
def allpowers_registry() -> RegistryData:
    """Return a fresh realistic Home Assistant registry for each CLI test."""
    return build_allpowers_registry()
