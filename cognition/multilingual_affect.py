"""Cross-lingual affect valence using a local multilingual sentence encoder."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, Optional

import numpy as np

logger = logging.getLogger(__name__)

MODEL_ID = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"

_PROTOTYPES = {
    "positive": (
        "I feel calm, content, and emotionally well.",
        "I feel happy, relieved, and hopeful.",
        "I am grateful and pleased with how things are going.",
        "I feel connected, safe, and at ease.",
        "I feel excited and full of energy.",
    ),
    "negative": (
        "I feel sad, disappointed, and emotionally low.",
        "I feel worried, anxious, or afraid.",
        "I feel frustrated, angry, and overwhelmed.",
        "I feel lonely, exhausted, and discouraged.",
        "I feel unsafe and distressed.",
    ),
    "neutral": (
        "I feel neutral, neither good nor bad.",
        "I am describing facts without expressing an emotion.",
        "I feel calm and emotionally unchanged.",
    ),
}

# Valence is meaningful for Lumina's own interaction appraisal only when the
# text is about the speaker's affect. Similarity to feeling words alone cannot
# distinguish "I feel relieved" from "How do you feel?" or a report about
# another person. These are sentence-level semantic examples, not word rules.
_SCOPE_PROTOTYPES = {
    "self": (
        "I am expressing my own feelings about my own current state.",
        "I feel relieved right now.",
        "I feel calm and content myself.",
        "I feel angry and upset about what happened to me.",
        "I am sharing how I personally feel, not asking you.",
        "Je décris mon ressenti personnel et mon état émotionnel actuel.",
        "Je me sens triste en ce moment.",
        "Je vais bien.",
        "Describo cómo me siento personalmente en este momento.",
        "Me siento triste ahora mismo.",
    ),
    "other": (
        "I am asking you how you feel, not expressing my own mood.",
        "How do you feel right now?",
        "I am describing another person's feelings.",
        "The message says that the user felt relieved.",
        "The person in the report is relieved; I am not describing my own feeling.",
        "Someone else feels sad; I am not saying I feel sad.",
        "This is a question about your emotional state.",
        "Je te demande comment tu te sens, sans exprimer mon propre état.",
        "Je rapporte que cette personne se sent triste; je ne parle pas de moi.",
        "Pregunto cómo te sientes, no expreso mi propio estado.",
        "La persona del informe se sintió aliviada.",
        "Otra persona está triste; no digo que yo me sienta triste.",
    ),
}


@dataclass(frozen=True)
class AffectClassification:
    valence: str
    confidence: float
    scores: Dict[str, float]
    scope: str = "unassessed"
    scope_margin: float = 0.0


class MultilingualAffectClassifier:
    """Compare affect and speaker scope to semantic prototypes.

    The encoder aligns semantically similar sentences across its supported
    languages. It estimates expressed valence and whether the text concerns the
    speaker; it does not establish a person's internal state. Low-margin or
    non-speaker cases deliberately abstain from updating user affect.
    """

    def __init__(self, model_id: str = MODEL_ID, encoder: Optional[Any] = None):
        if encoder is None:
            from sentence_transformers import SentenceTransformer

            try:
                encoder = SentenceTransformer(model_id or MODEL_ID, local_files_only=True)
            except Exception as exc:
                raise RuntimeError(
                    "multilingual affect model is not cached. Fetch it once with: "
                    f"python -c \"from sentence_transformers import SentenceTransformer; "
                    f"SentenceTransformer('{model_id or MODEL_ID}')\""
                ) from exc
        self._encoder = encoder
        flat = [(label, text) for label, texts in _PROTOTYPES.items() for text in texts]
        affect_texts = [text for _, text in flat]
        scope_texts = [
            text for examples in _SCOPE_PROTOTYPES.values() for text in examples
        ]
        encoded_prototypes = np.asarray(
            self._encoder.encode(
                affect_texts + scope_texts, normalize_embeddings=True,
                convert_to_numpy=True, show_progress_bar=False,
            ),
            dtype=np.float32,
        )
        vectors = encoded_prototypes[:len(affect_texts)]
        self._prototype_vectors = {
            label: vectors[[i for i, (candidate, _) in enumerate(flat) if candidate == label]].mean(axis=0)
            for label in _PROTOTYPES
        }
        for label, vector in self._prototype_vectors.items():
            norm = float(np.linalg.norm(vector))
            self._prototype_vectors[label] = vector / norm if norm else vector
        self._scope_vectors = encoded_prototypes[len(affect_texts):]
        self._scope_labels = [
            label for label, examples in _SCOPE_PROTOTYPES.items()
            for _ in examples
        ]

    def classify(self, text: str) -> AffectClassification:
        if not str(text or "").strip():
            return AffectClassification("neutral", 0.0, {}, "unassessed", 0.0)
        encoded = np.asarray(
            self._encoder.encode(
                [str(text)[:1200]], normalize_embeddings=True,
                convert_to_numpy=True, show_progress_bar=False,
            ),
            dtype=np.float32,
        ).reshape(-1)
        scores = {
            label: float(np.dot(encoded, prototype))
            for label, prototype in self._prototype_vectors.items()
        }
        scope_scores = {
            label: max(
                float(np.dot(encoded, self._scope_vectors[index]))
                for index, candidate in enumerate(self._scope_labels)
                if candidate == label
            )
            for label in _SCOPE_PROTOTYPES
        }
        ranked_scope = sorted(scope_scores, key=scope_scores.get, reverse=True)
        scope_margin = scope_scores[ranked_scope[0]] - scope_scores[ranked_scope[1]]
        scope = "unassessed"
        # Require both semantic fit and separation. The multilingual encoder's
        # cosine similarities are not calibrated probabilities.
        if scope_scores[ranked_scope[0]] >= 0.52 and scope_margin >= 0.10:
            scope = ranked_scope[0]
        ranked = sorted(scores, key=scores.get, reverse=True)
        margin = scores[ranked[0]] - scores[ranked[1]]
        # Similarity scores are not calibrated probabilities. Use conservative
        # margins and cap confidence instead of presenting them as certainty.
        if scores[ranked[0]] < 0.30 or (ranked[0] != "neutral" and margin < 0.035):
            return AffectClassification("neutral", 0.0, scores, scope, scope_margin)
        confidence = min(0.78, max(0.52, 0.52 + margin * 3.0))
        if ranked[0] == "neutral":
            confidence = min(confidence, 0.62)
        return AffectClassification(ranked[0], confidence, scores, scope, scope_margin)
