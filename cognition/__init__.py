"""Core AI system package with lazy public exports.

Importing a leaf module such as ``cognition.self_description`` must not load
the complete AI system, FAISS, sentence-transformers, and their native runtime
dependencies as a side effect. Public package-level names remain compatible
and are imported only when a caller asks for them.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any


_EXPORT_MODULES = {
    # Main system and its public support types
    "EnhancedAISystem": "ai_system",
    "ExternalLLMAdapter": "ai_system",
    "SystemConfig": "ai_system",
    "PersonalityState": "ai_system",
    "validate_trait_value": "ai_system",
    "DreamType": "ai_system",
    "LifeEventDreamSystem": "ai_system",
    "EnhancedLLM": "ai_system",
    "EnhancedMemorySystem": "ai_system",
    "EnhancedPersistence": "ai_system",
    "DatabaseConfig": "ai_system",
    "FAISSConfig": "ai_system",
    "LLMConfig": "ai_system",
    "AISystemError": "ai_system",
    "DatabaseError": "ai_system",
    "LLMError": "ai_system",
    "MemorySystemError": "ai_system",
    "ConfigurationError": "ai_system",
    # Identity
    "IdentitySystem": "ai_identity",
    "AIIdentity": "ai_identity",
    "IdentityComponent": "ai_identity",
    "CoreValues": "ai_identity",
    "SelfNarrative": "ai_identity",
    "IdentityAnalyzer": "ai_identity",
    # Other public cognitive subsystems
    "PersonalityEvolutionEngine": "personality_evolution",
    "EmotionalStateManager": "emotional_state",
    "RelationalMemorySystem": "relational_memory",
    "UserRelationship": "relational_memory",
    "SelfConceptSystem": "self_concept",
    "SelfBelief": "self_concept",
    "BehavioralConditioningSystem": "behavioral_conditioning",
    "ConditioningSignal": "behavioral_conditioning",
    # Life-stage prompting
    "build_stage_system_block": "life_stage_prompting",
    "get_stage_profile": "life_stage_prompting",
    "STAGE_PROFILES": "life_stage_prompting",
    "StageProfile": "life_stage_prompting",
}

__all__ = list(_EXPORT_MODULES)


def __getattr__(name: str) -> Any:
    module_name = _EXPORT_MODULES.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = import_module(f".{module_name}", __name__)
    value = getattr(module, name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


if TYPE_CHECKING:
    # Keep static tooling aware of the historical package-level API without
    # evaluating these imports at runtime.
    from .ai_identity import AIIdentity, CoreValues, IdentityAnalyzer, IdentityComponent, IdentitySystem, SelfNarrative
    from .ai_system import (
        AISystemError, ConfigurationError, DatabaseConfig, DatabaseError,
        DreamType, EnhancedAISystem, EnhancedLLM, EnhancedMemorySystem,
        EnhancedPersistence, ExternalLLMAdapter, FAISSConfig, LLMConfig,
        LLMError, LifeEventDreamSystem, MemorySystemError, PersonalityState,
        SystemConfig, validate_trait_value,
    )
    from .behavioral_conditioning import BehavioralConditioningSystem, ConditioningSignal
    from .emotional_state import EmotionalStateManager
    from .life_stage_prompting import STAGE_PROFILES, StageProfile, build_stage_system_block, get_stage_profile
    from .personality_evolution import PersonalityEvolutionEngine
    from .relational_memory import RelationalMemorySystem, UserRelationship
    from .self_concept import SelfBelief, SelfConceptSystem
