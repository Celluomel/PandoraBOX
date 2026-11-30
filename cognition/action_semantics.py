"""Cross-lingual semantic action categories for cognitive cost projection.

This module uses the configured quality embedder and abstains when its
semantic evidence is weak. It does not classify by matching words or phrases.
"""
from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Any

import numpy as np


_ACTION_EXAMPLES = {
    "analytical": (
        "Explain the evidence and analyze how the measurements relate.",
        "Explique les éléments disponibles et analyse les relations entre les mesures.",
        "Compare the observations and draw a supported conclusion.",
        "Compare les observations et tire une conclusion étayée.",
    ),
    "technical": (
        "Implement a software change and debug the failing component.",
        "Implémente une modification logicielle et corrige le composant défaillant.",
        "Configure the system and verify the code change.",
        "Configure le système et vérifie la modification du code.",
    ),
    "emotional": (
        "Help me understand my feelings and a difficult personal relationship.",
        "Aide-moi à comprendre mes émotions et une relation personnelle difficile.",
        "I want to talk about how this situation affects me emotionally.",
        "Je veux parler de l'effet émotionnel que cette situation a sur moi.",
    ),
    "creative": (
        "Write an imaginative story with an original character and scene.",
        "Écris une histoire imaginative avec un personnage et une scène originaux.",
        "Create a poem or metaphor using a vivid artistic style.",
        "Crée un poème ou une métaphore dans un style artistique vivant.",
    ),
    "social": (
        "Say hello and ask how the other person is doing.",
        "Salue la personne et demande-lui comment elle va.",
        "Respond to a friendly greeting or casual check-in.",
        "Réponds à une salutation amicale ou à une prise de nouvelles.",
    ),
    "philosophical": (
        "Explore the meaning of consciousness, identity, and existence.",
        "Explore le sens de la conscience, de l’identité et de l’existence.",
        "Discuss fundamental questions about reality, values, and free will.",
        "Discute des questions fondamentales sur la réalité, les valeurs et le libre arbitre.",
    ),
    "deep_reasoning": (
        "Construct a rigorous multi-step argument and derive its conclusion.",
        "Construis un raisonnement rigoureux en plusieurs étapes et dérive sa conclusion.",
        "Prove the claim by checking premises and following logical implications.",
        "Démontre cette proposition en vérifiant les prémisses et les conséquences logiques.",
    ),
}
_MIN_SIMILARITY = 0.55
_MIN_MARGIN = 0.025
_CACHE_LOCK = threading.RLock()
_CENTROIDS: dict[str, dict[str, np.ndarray]] = {}
_SPACE_ALIASES: dict[str, str] = {}
_RESULTS: OrderedDict[tuple[str, str], dict[str, Any]] = OrderedDict()
_RESULT_CACHE_LIMIT = 512


def classify_cognitive_action(text: str, *, embedder=None) -> dict[str, Any]:
    """Return a semantic category and evidence, or an explicit abstention."""
    value = " ".join(str(text or "").split()).strip()
    if not value:
        return {"status": "empty_input", "action_type": None, "reason_code": "empty_input"}
    try:
        if embedder is None:
            from utils.shared_embedder import get_quality_embedder
            embedder = get_quality_embedder()
        encoder = getattr(embedder, "encode_interactive_with_metadata", None)
        if not callable(encoder):
            encoder = getattr(embedder, "encode_with_metadata", None)
        if not callable(encoder):
            raise RuntimeError("quality semantic embedder unavailable")

        space_hint = str(
            getattr(embedder, "embedding_space_id", "")
            or getattr(embedder, "model_name", "")
            or type(embedder).__qualname__
        )
        with _CACHE_LOCK:
            space_key = _SPACE_ALIASES.get(space_hint, space_hint)
            cache_key = (space_key, value)
            cached_result = _RESULTS.get(cache_key)
            centroids = _CENTROIDS.get(space_key)
        if cached_result is not None:
            _RESULTS.move_to_end(cache_key)
            return dict(cached_result)

        if centroids is None:
            category_names = list(_ACTION_EXAMPLES)
            examples = [
                example
                for category in category_names
                for example in _ACTION_EXAMPLES[category]
            ]
            vectors, space_id = encoder([*examples, value])
            actual_space = str(space_id)
            matrix = np.asarray(vectors, dtype=np.float64)
            expected = len(examples) + 1
            if matrix.ndim != 2 or matrix.shape[0] != expected or not np.isfinite(matrix).all():
                raise ValueError("action semantic router received invalid embeddings")
            normalized = matrix / np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12)
            centroids = {}
            offset = 0
            for category in category_names:
                count = len(_ACTION_EXAMPLES[category])
                center = normalized[offset:offset + count].mean(axis=0)
                center /= max(float(np.linalg.norm(center)), 1e-12)
                centroids[category] = center
                offset += count
            query = normalized[-1]
            with _CACHE_LOCK:
                _CENTROIDS[actual_space] = centroids
                _SPACE_ALIASES[space_hint] = actual_space
        else:
            vectors, actual_space = encoder(value)
            actual_space = str(actual_space)
            if actual_space != space_key:
                with _CACHE_LOCK:
                    centroids = _CENTROIDS.get(actual_space)
                if centroids is None:
                    category_names = list(_ACTION_EXAMPLES)
                    examples = [
                        example
                        for category in category_names
                        for example in _ACTION_EXAMPLES[category]
                    ]
                    vectors, actual_space = encoder([*examples, value])
                    actual_space = str(actual_space)
                    matrix = np.asarray(vectors, dtype=np.float64)
                    if matrix.ndim != 2 or matrix.shape[0] != len(examples) + 1 or not np.isfinite(matrix).all():
                        raise ValueError("fallback action semantic batch is invalid")
                    normalized = matrix / np.maximum(np.linalg.norm(matrix, axis=1, keepdims=True), 1e-12)
                    centroids = {}
                    offset = 0
                    for category in category_names:
                        count = len(_ACTION_EXAMPLES[category])
                        center = normalized[offset:offset + count].mean(axis=0)
                        center /= max(float(np.linalg.norm(center)), 1e-12)
                        centroids[category] = center
                        offset += count
                    query = normalized[-1]
                    with _CACHE_LOCK:
                        _CENTROIDS[actual_space] = centroids
                        _SPACE_ALIASES[space_hint] = actual_space
                    space_key = actual_space
                else:
                    matrix = np.asarray(vectors, dtype=np.float64).reshape(-1)
                    dimension = next(iter(centroids.values())).size
                    if matrix.size != dimension or not np.isfinite(matrix).all():
                        raise ValueError("fallback action query embedding is incompatible")
                    query = matrix / max(float(np.linalg.norm(matrix)), 1e-12)
            else:
                matrix = np.asarray(vectors, dtype=np.float64).reshape(-1)
                dimension = next(iter(centroids.values())).size
                if matrix.size != dimension or not np.isfinite(matrix).all():
                    raise ValueError("action semantic query embedding is incompatible")
                query = matrix / max(float(np.linalg.norm(matrix)), 1e-12)

        scores = {name: float(query @ center) for name, center in centroids.items()}
        ranked = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        top_name, top_score = ranked[0]
        margin = top_score - ranked[1][1]
        classified = top_score >= _MIN_SIMILARITY and margin >= _MIN_MARGIN
        result = {
            "status": "classified" if classified else "uncertain",
            "action_type": top_name if classified else None,
            "top_similarity": round(top_score, 4),
            "margin": round(margin, 4),
            "scores": {name: round(score, 4) for name, score in ranked},
            "embedding_space": actual_space,
            "score_semantics": "uncalibrated cosine routing score; not a probability",
            "reason_code": "semantic_centroid_margin",
        }
        with _CACHE_LOCK:
            _RESULTS[(actual_space, value)] = dict(result)
            _RESULTS.move_to_end((actual_space, value))
            while len(_RESULTS) > _RESULT_CACHE_LIMIT:
                _RESULTS.popitem(last=False)
        return result
    except Exception as exc:
        return {
            "status": "router_unavailable",
            "action_type": None,
            "reason_code": type(exc).__name__,
            "score_semantics": "unavailable; no lexical fallback",
        }
