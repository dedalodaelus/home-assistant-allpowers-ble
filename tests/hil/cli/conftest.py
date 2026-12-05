"""Fixtures shared only by the HIL CLI behavior suites."""

import pytest

from tests.hil.support.cli_fixtures import allpowers_registry as _registry_fixture


@pytest.fixture
def allpowers_registry():
    """Return a fresh realistic Home Assistant registry for each CLI test."""
    return _registry_fixture.__wrapped__()
