"""Compatibility exports for shared client runtime test helpers.

Behavioral tests live in ``tests._client_runtime``.
"""

from tests._client_runtime.support import (
    AutoStatusClient,
    IterationStop,
    Services,
    connect_client_with_fake_transport,
    connect_fake,
    make_client,
)
from tests.client_runtime_probe_support import (
    ProbeClient,
    ProbeClientWithStopNotify,
    _probe_for_cleanup_test,
)

__all__ = (
    "AutoStatusClient",
    "IterationStop",
    "ProbeClient",
    "ProbeClientWithStopNotify",
    "Services",
    "_probe_for_cleanup_test",
    "connect_client_with_fake_transport",
    "connect_fake",
    "make_client",
)
