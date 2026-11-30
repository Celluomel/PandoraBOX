"""Semantic action routing regressions; no lexical matching is involved."""
from pathlib import Path
import sys
from types import ModuleType
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
package = ModuleType("cognition")
package.__path__ = [str(ROOT / "cognition")]
sys.modules.setdefault("cognition", package)

from cognition import action_semantics
from cognition.predictive_consequence_model import PredictiveConsequenceModel
from cognition.temporal_projection import PATH_ARCHETYPES, TemporalProjection


class PrototypeEmbedder:
    embedding_space_id = "test-action-semantics-v1"

    def __init__(self, query_vectors=None, *, fail=False, actual_space_id=None):
        self.query_vectors = query_vectors or {}
        self.fail = fail
        self.actual_space_id = actual_space_id or self.embedding_space_id
        self.calls = []

    def encode_interactive_with_metadata(self, texts):
        if self.fail:
            raise TimeoutError("semantic endpoint unavailable")
        single = isinstance(texts, str)
        values = [texts] if single else list(texts)
        self.calls.append(values)
        vectors = []
        for value in values:
            prototype = next(
                (kind for kind, examples in action_semantics._ACTION_EXAMPLES.items()
                 if value in examples),
                None,
            )
            kind = prototype or self.query_vectors.get(value)
            if kind is None:
                vectors.append(np.zeros(8, dtype=float))
            else:
                vector = np.zeros(8, dtype=float)
                vector[list(action_semantics._ACTION_EXAMPLES).index(kind)] = 1.0
                vectors.append(vector)
        matrix = np.asarray(vectors, dtype=float)
        return (matrix[0] if single else matrix), self.actual_space_id


def _clear_router_cache():
    action_semantics._CENTROIDS.clear()
    action_semantics._SPACE_ALIASES.clear()
    action_semantics._RESULTS.clear()


def test_cross_lingual_semantic_result_is_cached_without_word_matching():
    _clear_router_cache()
    embedder = PrototypeEmbedder({"Quelle est la situation actuelle ?": "analytical"})

    result = action_semantics.classify_cognitive_action(
        "Quelle est la situation actuelle ?", embedder=embedder,
    )
    repeated = action_semantics.classify_cognitive_action(
        "Quelle est la situation actuelle ?", embedder=embedder,
    )

    assert result["status"] == "classified"
    assert result["action_type"] == "analytical"
    assert result["embedding_space"] == embedder.embedding_space_id
    assert "not a probability" in result["score_semantics"]
    assert repeated == result
    assert len(embedder.calls) == 1


def test_semantic_ambiguity_and_embedder_failure_abstain():
    _clear_router_cache()
    ambiguous = PrototypeEmbedder({"unclassified request": None})
    result = action_semantics.classify_cognitive_action(
        "unclassified request", embedder=ambiguous,
    )
    assert result["status"] == "uncertain"
    assert result["action_type"] is None

    unavailable = action_semantics.classify_cognitive_action(
        "another request", embedder=PrototypeEmbedder(fail=True),
    )
    assert unavailable["status"] == "router_unavailable"
    assert unavailable["action_type"] is None
    assert unavailable["reason_code"] == "TimeoutError"


def test_centroid_cache_uses_actual_embedding_space_identity():
    _clear_router_cache()
    embedder = PrototypeEmbedder(
        {"que fait le système ?": "analytical"},
        actual_space_id="sentence-transformers:fast-fallback-v1",
    )

    first = action_semantics.classify_cognitive_action(
        "que fait le système ?", embedder=embedder,
    )
    second = action_semantics.classify_cognitive_action(
        "que fait le système ?", embedder=embedder,
    )

    assert first["action_type"] == "analytical"
    assert first["embedding_space"] == "sentence-transformers:fast-fallback-v1"
    assert second == first
    assert len(embedder.calls) == 1


def test_pcm_does_not_invent_social_category_when_semantics_unavailable():
    model = PredictiveConsequenceModel.__new__(PredictiveConsequenceModel)
    assert model.classify("une demande quelconque", {}) is None


def test_temporal_projection_keeps_general_archetypes_when_domain_is_uncertain():
    projection = TemporalProjection.__new__(TemporalProjection)
    projection._organism = None
    projection._ai = None
    projection._path = Path("unused")
    result = projection._simulate_path(
        "distributed", PATH_ARCHETYPES["distributed"], None, None,
        [0.75, 0.75, 0.75, 0.65, 0.45], None,
    )

    assert result.action_sequence
    assert set(result.action_sequence).issubset(PATH_ARCHETYPES["distributed"])
    # A missing semantic domain does not get relabelled as an arbitrary action.
    assert "social" not in result.action_sequence[:1]


def test_temporal_projection_does_not_choose_a_path_without_semantic_alignment():
    projection = TemporalProjection.__new__(TemporalProjection)
    projection._organism = SimpleNamespace(_loop=None)
    projection._ai = None
    projection._path = Path("unused")
    aspiration = SimpleNamespace(description="broad aspiration", domain="general")

    with patch.object(projection, "_classify_action_type", return_value={
        "status": "uncertain", "action_type": None,
        "reason_code": "semantic_centroid_margin",
    }):
        result = projection._project_aspiration(aspiration, slow_cycle=50)

    assert result is not None
    assert len(result.paths) == len(PATH_ARCHETYPES)
    assert result.preferred_path is None
    assert result.preferred_action is None
    assert "alignment is unknown" in result.rationale
    assert result.domain_action_classification["status"] == "uncertain"
