"""HA-independent device client identity for the device state owner."""

from __future__ import annotations
from .decisions.identity import (
    ModelIdentityPersistenceAction,
    decide_model_identity_persistence,
)
from .model_support import canonical_model_identity, identify_model
from . import acquisition
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .core import AllpowersDeviceClient


def _observe_model_identity(owner: AllpowersDeviceClient, name: str) -> bool:
    """Track the latest specific model observation without replacing conflicts."""
    observed_identity = canonical_model_identity(name)
    if observed_identity is None:
        return False
    if not owner._device_identity:
        observed_support = identify_model(observed_identity)
        if not observed_support.supported:
            owner._pending_model_identity = None
            owner._pending_model_identity_generation = None
            if not owner._identity_conflicted:
                owner._identity_conflicted = True
                if owner._identity_conflict_callback is not None:
                    owner._identity_conflict_callback(True)
                return True
            return False
        if owner._identity_conflicted:
            owner._pending_model_identity = observed_identity
            owner._pending_model_identity_generation = owner._active_session_generation
            owner._persist_model_identity_if_validated()
            return owner._identity_conflicted is False
        owner._device_identity = observed_identity
        owner._persist_model_identity_if_validated()
        return True
    if observed_identity == owner._device_identity and not owner._identity_conflicted:
        return False

    previous_identity = owner._device_identity
    previous_conflict = owner._identity_conflicted
    owner._revoke_hil_grants()
    owner._pending_model_identity = observed_identity
    owner._pending_model_identity_generation = owner._active_session_generation
    if not owner._identity_conflicted:
        owner._identity_conflicted = True
    owner._persist_model_identity_if_validated()
    if (
        not previous_conflict
        and owner._identity_conflicted
        and owner._identity_conflict_callback is not None
    ):
        owner._identity_conflict_callback(True)
    return (
        owner._device_identity != previous_identity
        or owner._identity_conflicted != previous_conflict
    )


def _persist_model_identity_if_validated(owner: AllpowersDeviceClient) -> None:
    """Persist the latest candidate only with matching current-session settings."""
    pending_identity = owner._pending_model_identity
    settings = owner._settings if owner._settings_are_fresh() else None
    decision = decide_model_identity_persistence(
        current_identity=owner._device_identity,
        pending_identity=pending_identity,
        pending_generation=owner._pending_model_identity_generation,
        active_generation=owner._active_session_generation,
        settings_fresh=settings is not None,
        passive_evidence=acquisition.has_passive_identity_evidence(owner),
        hardware_version=settings.hardware_version if settings is not None else None,
        raw_hardware_version=(
            settings.raw_hardware_version if settings is not None else None
        ),
    )
    if decision.action is ModelIdentityPersistenceAction.ADOPT_PENDING:
        assert decision.identity is not None
        owner._device_identity = decision.identity
        owner._pending_model_identity = None
        owner._pending_model_identity_generation = None
        owner._identity_conflicted = False
        if owner._identity_conflict_callback is not None:
            owner._identity_conflict_callback(False)
        if owner._model_identity_callback is not None:
            owner._model_identity_callback(decision.identity)
    elif (
        decision.action is ModelIdentityPersistenceAction.PERSIST_CURRENT
        and owner._model_identity_callback
    ):
        assert decision.identity is not None
        owner._model_identity_callback(decision.identity)
