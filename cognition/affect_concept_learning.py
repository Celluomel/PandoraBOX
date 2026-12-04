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
MAX_EPISODE_IDS = 256
MAX_EPISODE_LEDGER = 64
MAX_INTERPRETATIONS = 12


def format_learned_affect_context(
    channels: Mapping[str, Any], limit: int = 8, *, include_hypotheses: bool = False,
) -> str:
    """Render learned patterns; unaccepted interpretations require explicit context."""
    rendered = {}
    if isinstance(channels, Mapping):
        for channel_id, raw in list(channels.items())[: max(0, min(8, int(limit)))]:
            if not isinstance(raw, Mapping) or raw.get("status") != "consolidated":
                continue
            safe_id = _safe_id(channel_id, 48)
            if not safe_id.startswith("affect_"):
                continue
            # Keep the learner's full-precision centroid in persistent state,
            # but present the same precision used by the audit-safe receipt.
            # Extra binary-float digits are not meaningful to the model and
            # can make a grounded self-report look falsely precise.
            dimensions = {
                name: round(value, 4)
                for name, value in AffectConceptLearner._validate_vector(
                    raw.get("dimensions")
                ).items()
            }
            if len(dimensions) < 2:
                continue
            raw_interpretations = raw.get("interpretations", [])
            interpretation = None
            if (isinstance(raw_interpretations, (list, tuple)) and raw_interpretations
                    and isinstance(raw_interpretations[-1], Mapping)):
                candidate = raw_interpretations[-1]
                status = candidate.get("status")
                if status == "accepted" or (include_hypotheses and status == "hypothesis"):
                    interpretation = candidate
            safe_interpretation = None
            if interpretation:
                text = " ".join(str(interpretation.get("text") or "").split())[:180]
                quote = " ".join(str(interpretation.get("evidence_quote") or "").split())[:180]
                if text and quote:
                    safe_interpretation = {
                        "text": text,
                        "language": _safe_id(interpretation.get("language") or "und", 16),
                        "status": str(interpretation.get("status")),
                        "evidence_quote": quote,
                        "source_turn_id": _safe_id(interpretation.get("source_turn_id"), 96),
                        "review": dict(interpretation["review"])
                        if isinstance(interpretation.get("review"), Mapping) else None,
                    }
            rendered[safe_id] = {
                "pattern_strength": round(
                    AffectConceptLearner._unit(raw.get("pattern_strength", 0.0)), 3
                ),
                "episodes": AffectConceptLearner._count(raw.get("episodes", 0)),
                "appraisal_dimensions": dimensions,
                "measurement_refs": {
                    _safe_id(name, 40): _safe_id(ref, 96)
                    for name, ref in raw.get("measurement_refs", {}).items()
                    if _safe_id(name, 40) and _safe_id(ref, 96)
                } if isinstance(raw.get("measurement_refs"), Mapping) else {},
                "independent_measurements": len(raw.get("measurement_refs", {}))
                if isinstance(raw.get("measurement_refs"), Mapping) else 0,
                "interpretation": safe_interpretation,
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
            measurement_refs = item.get("measurement_refs", {})
            episode_ledger = item.get("episode_ledger", [])
            interpretations = item.get("interpretations", [])
            contexts = contexts if isinstance(contexts, (list, tuple, set)) else []
            sources = sources if isinstance(sources, (list, tuple, set)) else []
            episode_ids = episode_ids if isinstance(episode_ids, (list, tuple, set)) else []
            measurement_refs = measurement_refs if isinstance(measurement_refs, Mapping) else {}
            episode_ledger = episode_ledger if isinstance(episode_ledger, (list, tuple)) else []
            safe_refs = {
                _safe_id(name, 40): _safe_id(ref, 96)
                for name, ref in list(measurement_refs.items())[:12]
                if _safe_id(name, 40) and _safe_id(ref, 96)
            }
            safe_ledger = []
            for entry in episode_ledger[-MAX_EPISODE_LEDGER:]:
                if not isinstance(entry, Mapping):
                    continue
                episode_vector = self._validate_vector(entry.get("vector"))
                episode_refs_raw = entry.get("measurement_refs", {})
                if not isinstance(episode_refs_raw, Mapping):
                    continue
                episode_refs = {
                    _safe_id(name, 40): _safe_id(ref, 96)
                    for name, ref in list(episode_refs_raw.items())[:12]
                    if _safe_id(name, 40) and _safe_id(ref, 96)
                }
                if (len(episode_vector) < 2 or set(episode_vector) != set(episode_refs)
                        or len(set(episode_refs.values())) < 2):
                    continue
                safe_ledger.append({
                    "event_id": _safe_id(entry.get("event_id"), 128),
                    "turn_id": _safe_id(entry.get("turn_id"), 96),
                    "cycle_id": _safe_id(entry.get("cycle_id"), 96),
                    "source": _safe_id(entry.get("source"), 80),
                    "timestamp": self._finite(entry.get("timestamp", 0.0)),
                    "vector": episode_vector,
                    "measurement_refs": episode_refs,
                })
            legacy_unverifiable = (
                len(safe_refs) < 2 or len(set(safe_refs.values())) < 2 or not safe_ledger
            )
            legacy_pressure_scope_ambiguous = (
                "pressure_system" in {_safe_id(x, 80) for x in sources}
                and safe_refs.get("drive_pressure_before") == "pressure_reservoir.level_before"
                and safe_refs.get("drive_pressure_reduction") == "pressure_reservoir.level_delta"
            )
            self.concepts[concept_id] = {
                "centroid": centroid,
                "episodes": self._count(item.get("episodes", 1), minimum=1),
                "contexts": sorted({_safe_id(x, 96) for x in contexts if _safe_id(x, 96)})[-12:],
                "sources": sorted({_safe_id(x, 80) for x in sources if _safe_id(x, 80)})[-12:],
                "episode_ids": sorted({_safe_id(x, 128) for x in episode_ids if _safe_id(x, 128)})[-MAX_EPISODE_IDS:],
                "measurement_refs": safe_refs,
                "episode_ledger": safe_ledger,
                "interpretations": self._validate_interpretations(
                    interpretations, {entry["event_id"] for entry in safe_ledger}
                ),
                # Older snapshots called this activation. It is a recurrence /
                # match score, never emotional intensity or arousal.
                "pattern_strength": self._unit(
                    item.get("pattern_strength", item.get("activation", 0.0))
                ),
                "last_updated": self._finite(item.get("last_updated", 0.0)),
                "status": (
                    "needs_revalidation" if legacy_unverifiable or legacy_pressure_scope_ambiguous else
                    ("consolidated" if item.get("status") == "consolidated" else "provisional")
                ),
                "quarantine_reason": (
                    "legacy_pressure_pattern_missing_drive_scope"
                    if legacy_pressure_scope_ambiguous else
                    ("legacy_pattern_missing_independent_measurement_provenance"
                     if legacy_unverifiable else "")
                ),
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
        # A centroid is meaningful only for the same measured axes. Partial
        # overlap would silently blend different appraisal spaces.
        if set(left) != set(right) or len(left) < 2:
            return None
        return math.sqrt(sum((left[key] - right[key]) ** 2 for key in left) / len(left))

    def observe(
        self,
        appraisal: Mapping[str, Any],
        *,
        source: str,
        turn_id: str = "",
        cycle_id: str = "",
        source_event_id: str = "",
        timestamp: float = 0.0,
        measurement_refs: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        vector = self._validate_vector(appraisal)
        refs_raw = measurement_refs if isinstance(measurement_refs, Mapping) else {}
        refs = {
            _safe_id(name, 40): _safe_id(ref, 96)
            for name, ref in list(refs_raw.items())[:12]
            if _safe_id(name, 40) and _safe_id(ref, 96)
        }
        source_id = _safe_id(source, 80)
        episode_id = _safe_id(source_event_id)
        context_id = _safe_id(cycle_id or turn_id, 96)
        if len(vector) < 2:
            return {"status": "insufficient_dimensions"}
        if not source_id or not episode_id or not context_id:
            return {"status": "missing_provenance"}
        if set(vector) != set(refs) or len(set(refs.values())) < 2:
            return {"status": "insufficient_independent_measurements"}

        ranked = []
        for concept_id, concept in self.concepts.items():
            if concept.get("status") == "needs_revalidation":
                continue
            if episode_id in concept["episode_ids"]:
                return {"status": "duplicate_episode", "concept_id": concept_id}
            if concept.get("measurement_refs") != refs:
                continue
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
            concept["measurement_refs"] = dict(refs)
            concept["episode_ledger"] = (concept["episode_ledger"] + [{
                "event_id": episode_id, "turn_id": _safe_id(turn_id, 96),
                "cycle_id": _safe_id(cycle_id, 96), "source": source_id,
                "timestamp": self._finite(timestamp), "vector": dict(vector),
                "measurement_refs": dict(refs),
            }])[-MAX_EPISODE_LEDGER:]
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
                "measurement_refs": dict(refs),
                "episode_ledger": [{
                    "event_id": episode_id, "turn_id": _safe_id(turn_id, 96),
                    "cycle_id": _safe_id(cycle_id, 96), "source": source_id,
                    "timestamp": self._finite(timestamp), "vector": dict(vector),
                    "measurement_refs": dict(refs),
                }],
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

    @classmethod
    def _validate_interpretations(cls, items: Any, known_event_ids: set[str]) -> list[dict[str, Any]]:
        """Load bounded interpretation history without trusting persisted prose."""
        if not isinstance(items, (list, tuple)):
            return []
        result = []
        valid_statuses = {"hypothesis", "accepted", "rejected", "superseded"}
        for item in items[-MAX_INTERPRETATIONS:]:
            if not isinstance(item, Mapping):
                continue
            # The source ledger is intentionally rolling. Keep the bounded
            # episode references captured with a validated interpretation
            # even after those episodes age out of the 64-entry live ledger.
            evidence_ids = [
                _safe_id(value, 128) for value in item.get("episode_ids", [])
                if _safe_id(value, 128)
            ] if isinstance(item.get("episode_ids"), (list, tuple)) else []
            evidence_quote = str(item.get("evidence_quote") or "").strip()[:240]
            text = str(item.get("text") or "").strip()[:180]
            status = str(item.get("status") or "").casefold()
            source_turn_id = _safe_id(item.get("source_turn_id"), 96)
            if (not text or not evidence_quote or not evidence_ids or not source_turn_id
                    or status not in valid_statuses):
                continue
            result.append({
                "text": text,
                "language": _safe_id(item.get("language") or "und", 16),
                "status": status,
                "source_turn_id": source_turn_id,
                "evidence_quote": evidence_quote,
                "episode_ids": list(dict.fromkeys(evidence_ids))[:MAX_EPISODE_LEDGER],
                "created_at": cls._finite(item.get("created_at", 0.0)),
                "feedback": cls._validate_interpretation_feedback(item.get("feedback", [])),
                "review": cls._validate_interpretation_review(item.get("review")),
            })
        return result

    @classmethod
    def _validate_interpretation_review(cls, item: Any) -> dict[str, Any] | None:
        if not isinstance(item, Mapping):
            return None
        status = str(item.get("status") or "").casefold()
        evidence_support = str(item.get("evidence_support") or "").casefold()
        causal_assessment = str(item.get("causal_claim_assessment") or "").casefold()
        turn_id = _safe_id(item.get("source_turn_id"), 96)
        if status not in {"reviewed_advisory", "flagged_advisory"} or not turn_id:
            return None
        allowed_evidence = {"supported", "partially_supported", "unsupported", "insufficient_evidence", "not_assessed"}
        allowed_causal = {"supported", "unsupported", "not_present", "not_assessed"}
        return {
            "status": status,
            "evidence_support": evidence_support if evidence_support in allowed_evidence else "not_assessed",
            "causal_claim_assessment": causal_assessment if causal_assessment in allowed_causal else "not_assessed",
            "source_turn_id": turn_id,
        }

    @staticmethod
    def _validate_interpretation_feedback(items: Any) -> list[dict[str, Any]]:
        if not isinstance(items, (list, tuple)):
            return []
        result = []
        for item in items[-MAX_INTERPRETATIONS:]:
            if not isinstance(item, Mapping):
                continue
            action = str(item.get("action") or "").casefold()
            quote = str(item.get("evidence_quote") or "").strip()[:240]
            turn_id = _safe_id(item.get("source_turn_id"), 96)
            if action not in {"endorse", "revise", "reject"} or not quote or not turn_id:
                continue
            result.append({
                "action": action,
                "source_turn_id": turn_id,
                "evidence_quote": quote,
                "timestamp": AffectConceptLearner._finite(item.get("timestamp", 0.0)),
            })
        return result

    def record_interpretation_hypothesis(
        self, concept_id: str, *, text: str, language: str,
        evidence_quote: str, episode_ids: list[str], source_turn_id: str,
        timestamp: float,
    ) -> dict[str, Any]:
        """Store a model-generated meaning as a sourced, revisable hypothesis."""
        key = _safe_id(concept_id, 48)
        concept = self.concepts.get(key)
        safe_text = " ".join(str(text or "").split())[:180]
        quote = " ".join(str(evidence_quote or "").split())[:240]
        turn_id = _safe_id(source_turn_id, 96)
        known_events = {entry["event_id"] for entry in concept.get("episode_ledger", [])} if concept else set()
        evidence = list(dict.fromkeys(
            _safe_id(value, 128) for value in (episode_ids or [])
            if _safe_id(value, 128) in known_events
        ))[:MAX_EPISODE_LEDGER]
        if not concept or concept.get("status") != "consolidated":
            return {"status": "channel_not_consolidated"}
        if not safe_text or not quote or not turn_id or not evidence:
            return {"status": "insufficient_interpretation_provenance"}
        interpretations = concept.setdefault("interpretations", [])
        if any(
            item.get("status") == "rejected"
            and str(item.get("text") or "").casefold() == safe_text.casefold()
            for item in interpretations if isinstance(item, dict)
        ):
            return {"status": "previously_rejected_interpretation", "concept_id": key}
        latest = interpretations[-1] if interpretations else None
        if (isinstance(latest, dict) and latest.get("text", "").casefold() == safe_text.casefold()
                and latest.get("status") in {"hypothesis", "accepted"}):
            return {"status": "duplicate_interpretation", "concept_id": key}
        if isinstance(latest, dict) and latest.get("status") == "hypothesis":
            latest["status"] = "superseded"
        item = {
            "text": safe_text,
            "language": _safe_id(language or "und", 16),
            "status": "hypothesis",
            "source_turn_id": turn_id,
            "evidence_quote": quote,
            "episode_ids": evidence,
            "created_at": self._finite(timestamp),
            "feedback": [],
        }
        interpretations.append(item)
        concept["interpretations"] = interpretations[-MAX_INTERPRETATIONS:]
        return {"status": "hypothesis_recorded", "concept_id": key}

    def apply_interpretation_feedback(
        self, concept_id: str, *, action: str, text: str = "",
        evidence_quote: str, user_message: str, source_turn_id: str,
        timestamp: float,
    ) -> dict[str, Any]:
        """Apply an explicitly evidenced human correction without a word list."""
        key = _safe_id(concept_id, 48)
        concept = self.concepts.get(key)
        if not concept or concept.get("status") != "consolidated":
            return {"status": "channel_not_consolidated"}
        interpretations = concept.get("interpretations", [])
        current = interpretations[-1] if interpretations else None
        if not isinstance(current, dict) or current.get("status") not in {"hypothesis", "accepted"}:
            return {"status": "no_pending_hypothesis"}
        action = str(action or "").casefold()
        if current.get("status") == "accepted" and action == "endorse":
            return {"status": "interpretation_already_accepted", "concept_id": key}
        quote = " ".join(str(evidence_quote or "").split())
        source = " ".join(str(user_message or "").casefold().split())
        normalized_quote = " ".join(quote.casefold().split())
        if (action not in {"endorse", "revise", "reject"} or not quote
                or not normalized_quote or normalized_quote not in source
                or not _safe_id(source_turn_id, 96)):
            return {"status": "feedback_not_grounded"}
        if action == "revise":
            revised_text = " ".join(str(text or "").split())[:180]
            if not revised_text:
                return {"status": "revised_interpretation_missing"}
            current["status"] = "superseded"
            concept["interpretations"].append({
                "text": revised_text,
                "language": current.get("language", "und"),
                "status": "hypothesis",
                "source_turn_id": _safe_id(source_turn_id, 96),
                "evidence_quote": quote[:240],
                "episode_ids": list(current.get("episode_ids", [])),
                "created_at": self._finite(timestamp),
                "feedback": [],
            })
        else:
            current["status"] = "accepted" if action == "endorse" else "rejected"
        current.setdefault("feedback", []).append({
            "action": action,
            "source_turn_id": _safe_id(source_turn_id, 96),
            "evidence_quote": quote[:240],
            "timestamp": self._finite(timestamp),
        })
        concept["interpretations"] = concept["interpretations"][-MAX_INTERPRETATIONS:]
        return {"status": f"interpretation_{action}", "concept_id": key}

    def record_interpretation_review(
        self, concept_id: str, *, source_turn_id: str, status: str,
        evidence_support: str = "", causal_claim_assessment: str = "",
    ) -> dict[str, Any]:
        """Attach a non-authoritative response-review receipt to its hypotheses."""
        key = _safe_id(concept_id, 48)
        turn_id = _safe_id(source_turn_id, 96)
        concept = self.concepts.get(key)
        if not concept or not turn_id:
            return {"status": "source_not_found", "updated": 0}
        review = self._validate_interpretation_review({
            "status": status,
            "evidence_support": evidence_support,
            "causal_claim_assessment": causal_claim_assessment,
            "source_turn_id": turn_id,
        })
        if not review:
            return {"status": "invalid_review_receipt", "updated": 0}
        updated = 0
        for interpretation in concept.get("interpretations", []):
            if (isinstance(interpretation, dict)
                    and interpretation.get("source_turn_id") == turn_id):
                interpretation["review"] = dict(review)
                updated += 1
        return {
            "status": "review_attached" if updated else "source_turn_not_found",
            "concept_id": key,
            "updated": updated,
            "review": review,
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
                    "measurement_refs": dict(value.get("measurement_refs", {})),
                    "episode_ledger": list(value.get("episode_ledger", []))[-MAX_EPISODE_LEDGER:],
                    "pattern_strength": round(value["pattern_strength"], 4),
                    "last_updated": value["last_updated"],
                    "status": value["status"],
                    "quarantine_reason": value.get("quarantine_reason", ""),
                    "interpretations": list(value.get("interpretations", []))[-MAX_INTERPRETATIONS:],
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
                "measurement_refs": dict(item.get("measurement_refs", {})),
                "episode_ledger": list(item.get("episode_ledger", []))[-MAX_EPISODE_LEDGER:],
                "interpretations": list(item.get("interpretations", []))[-MAX_INTERPRETATIONS:],
            }
            for key, item in self.concepts.items()
            if item["status"] == "consolidated"
        }
