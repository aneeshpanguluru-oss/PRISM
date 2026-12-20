"""Bounded, explicit diagnostic collection for controlled experiments."""

from backend.collection.profiles import COLLECTION_PROFILES
from backend.collection.runner import (
    CollectionLimits,
    CollectionRunner,
    CollectionSafetyError,
    CollectionTargets,
)

__all__ = [
    "COLLECTION_PROFILES",
    "CollectionLimits",
    "CollectionRunner",
    "CollectionSafetyError",
    "CollectionTargets",
]
