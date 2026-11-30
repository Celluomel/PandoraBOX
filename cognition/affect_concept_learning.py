"""Learn recurring affect patterns from sourced, language-neutral appraisals.

This model learns numeric appraisal configurations, not emotion words. It keeps
new patterns provisional until distinct cognitive episodes recur, and requires
turn/cycle provenance so repeated delivery of one event cannot create a concept.
"""
from __future__ import annotations

import math
import json
import re
from typing import Any, Mapping


MIN_EPISODES = 3
MIN_CONTEXTS = 2
MAX_CONCEPTS = 128
MATCH_DISTANCE = 0.22
MAX_EPISODE_IDS = 24


def format_learned_affect_context(channels: Mapping[str, Any], limit: int = 8) -> str:
    """Render numeric learned patterns for the model without inventing labels."""
    rendered = {}
    if isinstance(channels, Mapping):
        for channel_id, raw in list(channels.items())[: max(0, min(8, int(limit)))]:
            if not isinstance(raw, Mapping) or raw.get("status") != "consolidated":
                continue
            safe_id = _safe_id(channel_id, 48)
            if not safe_id.startswith("affect_"):
                continue
            dimensions = AffectConceptLearner._validate_vector(raw.get("dimensions"))
            if len(dimensions) < 2:
                continue
            rendered[safe_id] = {
                "pattern_strength": round(
                    AffectConceptLearner._unit(raw.get("pattern_strength", 0.0)), 3
                ),
                "episodes": AffectConceptLearner._count(raw.get("episodes", 0)),
                "appraisal_dimensions": dimensions,
            }
    return json.dumps(rendered, sort_keys=True, separators=(",", ":")) if rendered else "none"


def _safe_id(value: Any, limit: int = 128) -> str:
    return re.sub(r"[^a-zA-Z0-9_.:-]", "_", str(value or "").strip())[:limit]


class AffectConceptLearner:
    """Cluster repeatable numeric appraisals into additional affect channels."""

    def __init__(self, state: Mapping[str, Any] | None = None):
        raw = state if isinstance(state, Mapping) else {}
        self._next_id = self._count(raw.get("next_id", 1), minimum=1)
        self.concepts: dict[str, dict[str, Any]] = {}
        for key, item in (raw.get("concepts", {}) or {}).items():
            if not isinstance(item, Mapping):
                continue
            concept_id = _safe_id(key, 48)
            centroid = self._validate_vector(item.get("centroid"))
            if not concept_id or len(centroid) < 2:
                continue
            contexts = item.get("contexts", [])
            sources = item.get("sources", [])
            episode_ids = item.get("episode_ids", [])
            contexts = contexts if isinstance(contexts, (list, tuple, set)) else []
            sources = sources if isinstance(sources, (list, tuple, set)) else []
            episode_ids = episode_ids if isinstance(episode_ids, (list, tuple, set)) else []
            self.concepts[concept_id] = {
                "centroid": centroid,
                "episodes": self._count(item.get("episodes", 1), minimum=1),
                "contexts": sorted({_safe_id(x, 96) for x in contexts if _safe_id(x, 96)})[-12:],
                "sources": sorted({_safe_id(x, 80) for x in sources if _safe_id(x, 80)})[-12:],
                "episode_ids": sorted({_safe_id(x, 128) for x in episode_ids if _safe_id(x, 128)})[-MAX_EPISODE_IDS:],
                # Older snapshots called this activation. It is a recurrence /
                # match score, never emotional intensity or arousal.
                "pattern_strength": self._unit(
                    item.get("pattern_strength", item.get("activation", 0.0))
                ),
                "last_updated": self._finite(item.get("last_updated", 0.0)),
                "status": "consolidated" if item.get("status") == "consolidated" else "provisional",
            }
        existing_ids = [
            self._count(match.group(1))
            for concept_id in self.concepts
            if (match := re.fullmatch(r"affect_(\d+)", concept_id))
        ]
        if existing_ids:
            self._next_id = max(self._next_id, max(existing_ids) + 1)

    @staticmethod
    def _finite(value: Any) -> float:
        try:
            result = float(value)
        except (TypeError, ValueError, OverflowError):
            return 0.0
        return result if math.isfinite(result) else 0.0

    @staticmethod
    def _count(value: Any, *, minimum: int = 0) -> int:
        try:
            return max(minimum, min(1_000_000, int(value)))
        except (TypeError, ValueError, OverflowError):
            return minimum

    @classmethod
    def _unit(cls, value: Any) -> float:
        return max(0.0, min(1.0, cls._finite(value)))

    @classmethod
    def _validate_vector(cls, vector: Any) -> dict[str, float]:
        if not isinstance(vector, Mapping):
            return {}
        result: dict[str, float] = {}
        for raw_name, raw_value in list(vector.items())[:12]:
            name = _safe_id(raw_name, 40)
            if not name:
                continue
            try:
                value = float(raw_value)
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(value) and -1.0 <= value <= 1.0:
                result[name] = value
        return result

    @staticmethod
    def _distance(left: Mapping[str, float], right: Mapping[str, float]) -> float | None:
        shared = set(left).intersection(right)
        if len(shared) < 2:
            return None
        return math.sqrt(sum((left[key] - right[key]) ** 2 for key in shared) / len(shared))

    def observe(
        self,
        appraisal: Mapping[str, Any],
        *,
        source: str,
        turn_id: str = "",
        cycle_id: str = "",
        source_event_id: str = "",
        timestamp: float = 0.0,
    ) -> dict[str, Any]:
        vector = self._validate_vector(appraisal)
        source_id = _safe_id(source, 80)
        episode_id = _safe_id(source_event_id)
        context_id = _safe_id(cycle_id or turn_id, 96)
        if len(vector) < 2:
            return {"status": "insufficient_dimensions"}
        if not source_id or not episode_id or not context_id:
            return {"status": "missing_provenance"}

        ranked = []
        for concept_id, concept in self.concepts.items():
            if episode_id in concept["episode_ids"]:
                return {"status": "duplicate_episode", "concept_id": concept_id}
            distance = self._distance(vector, concept["centroid"])
            if distance is not None:
                ranked.append((distance, concept_id))
        ranked.sort()
        if ranked and ranked[0][0] <= MATCH_DISTANCE:
            distance, concept_id = ranked[0]
            concept = self.concepts[concept_id]
            count = int(concept["episodes"])
            for dimension, value in vector.items():
                previous = concept["centroid"].get(dimension)
                concept["centroid"][dimension] = value if previous is None else previous + (value - previous) / (count + 1)
            concept["episodes"] = count + 1
            concept["contexts"] = sorted(set(concept["contexts"]) | {context_id})[-12:]
            concept["sources"] = sorted(set(concept["sources"]) | {source_id})[-12:]
            concept["episode_ids"] = (concept["episode_ids"] + [episode_id])[-MAX_EPISODE_IDS:]
            concept["pattern_strength"] = self._unit(max(
                concept["pattern_strength"] * 0.65,
                1.0 - distance / MATCH_DISTANCE,
            ))
            concept["last_updated"] = self._finite(timestamp)
        else:
            if len(self.concepts) >= MAX_CONCEPTS:
                provisional = [
                    (self._finite(item.get("last_updated")), concept_key)
                    for concept_key, item in self.concepts.items()
                    if item.get("status") != "consolidated"
                ]
                if not provisional:
                    return {"status": "capacity_reached"}
                _, expired_id = min(provisional)
                del self.concepts[expired_id]
            concept_id = f"affect_{self._next_id:04d}"
            self._next_id += 1
            concept = {
                "centroid": vector,
                "episodes": 1,
                "contexts": [context_id],
                "sources": [source_id],
                "episode_ids": [episode_id],
                "pattern_strength": 0.0,
                "last_updated": self._finite(timestamp),
                "status": "provisional",
            }
            self.concepts[concept_id] = concept
            distance = 0.0

        if concept["episodes"] >= MIN_EPISODES and len(concept["contexts"]) >= MIN_CONTEXTS:
            concept["status"] = "consolidated"
            concept["pattern_strength"] = max(concept["pattern_strength"], 0.25)
            status = "channel_learned"
        else:
            status = "episode_recorded"
        return {
            "status": status,
            "concept_id": concept_id,
            "concept_status": concept["status"],
            "episodes": concept["episodes"],
            "independent_contexts": len(concept["contexts"]),
            "distance": round(distance, 4),
        }

    def decay(self, now: float, half_life_hours: float = 8.0) -> bool:
        now = self._finite(now)
        half_life_hours = max(0.1, self._finite(half_life_hours))
        changed = False
        for concept in self.concepts.values():
            updated = self._finite(concept.get("last_updated", 0.0))
            if updated > 0 and now > updated:
                elapsed_hours = (now - updated) / 3600.0
                old_strength = concept["pattern_strength"]
                concept["pattern_strength"] *= 0.5 ** (elapsed_hours / half_life_hours)
                changed = changed or abs(old_strength - concept["pattern_strength"]) >= 0.00005
                concept["last_updated"] = now
        return changed

    def snapshot(self) -> dict[str, Any]:
        return {
            "next_id": self._next_id,
            "concepts": {
                key: {
                    "centroid": dict(value["centroid"]),
                    "episodes": value["episodes"],
                    "contexts": list(value["contexts"]),
                    "sources": list(value["sources"]),
                    "episode_ids": list(value["episode_ids"]),
                    "pattern_strength": round(value["pattern_strength"], 4),
                    "last_updated": value["last_updated"],
                    "status": value["status"],
                }
                for key, value in self.concepts.items()
            },
        }

    def active_channels(self) -> dict[str, dict[str, Any]]:
        return {
            key: {
                "pattern_strength": round(float(item["pattern_strength"]), 4),
                "status": item["status"],
                "episodes": item["episodes"],
                "source_count": len(item["sources"]),
                "dimensions": dict(item["centroid"]),
            }
            for key, item in self.concepts.items()
            if item["status"] == "consolidated"
        }
