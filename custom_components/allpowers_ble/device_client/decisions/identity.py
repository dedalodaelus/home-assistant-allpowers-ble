"""Pure decisions for persisting runtime model identity observations."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, auto

from ..model_support import has_specific_model_identity, identify_model


class ModelIdentityPersistenceAction(Enum):
    """Persistence operation selected from current-session identity evidence."""

    NONE = auto()
    PERSIST_CURRENT = auto()
    ADOPT_PENDING = auto()


@dataclass(frozen=True, slots=True)
class ModelIdentityPersistenceDecision:
    """Requested identity persistence action; the client applies its effects."""

    action: ModelIdentityPersistenceAction
    identity: str | None = None


def decide_model_identity_persistence(
    *,
    current_identity: str,
    pending_identity: str | None,
    pending_generation: int | None,
    active_generation: int | None,
    settings_fresh: bool,
    hardware_version: str | None,
    raw_hardware_version: int | None,
    passive_evidence: bool = False,
) -> ModelIdentityPersistenceDecision:
    """Choose whether current-session evidence may persist a model identity.

    A pending candidate is only eligible when it belongs to the active GATT
    generation and either confirms the stored identity or initializes an empty
    identity. A candidate cannot be adopted when no GATT generation is active,
    even when its generation marker is also absent. The caller retains all
    mutable state and persistence callbacks.
    """
    if not settings_fresh and not passive_evidence:
        return ModelIdentityPersistenceDecision(ModelIdentityPersistenceAction.NONE)

    if pending_identity is not None:
        if active_generation is None:
            return ModelIdentityPersistenceDecision(ModelIdentityPersistenceAction.NONE)
        if pending_generation is not None and pending_generation != active_generation:
            return ModelIdentityPersistenceDecision(ModelIdentityPersistenceAction.NONE)
        pending_support = identify_model(
            pending_identity,
            hardware_version=hardware_version,
            raw_hardware_version=raw_hardware_version,
        )
        confirms_current = pending_identity == current_identity
        initializes_identity = not current_identity
        if not (confirms_current or initializes_identity):
            return ModelIdentityPersistenceDecision(ModelIdentityPersistenceAction.NONE)
        if not (
            pending_support.verified
            or (confirms_current and pending_support.supported)
            or (initializes_identity and pending_support.supported)
        ):
            return ModelIdentityPersistenceDecision(ModelIdentityPersistenceAction.NONE)
        return ModelIdentityPersistenceDecision(
            ModelIdentityPersistenceAction.ADOPT_PENDING,
            pending_identity,
        )

    if has_specific_model_identity(current_identity):
        return ModelIdentityPersistenceDecision(
            ModelIdentityPersistenceAction.PERSIST_CURRENT,
            current_identity,
        )
    return ModelIdentityPersistenceDecision(ModelIdentityPersistenceAction.NONE)
