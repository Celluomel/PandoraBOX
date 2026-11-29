"""
WorldModel — Extended World Representation
===========================================
Extensions over the minimal version:
  1. Topic extraction : TF-IDF over real interaction history + bigrams
  2. Expertise scoring: evolving score with decay and confirmation
  3. Topic co-occurrence graph (not treated as causal evidence)
  4. Temporal patterns: active hours, rhythm, silence gaps
  5. Relational dynamics: engagement trajectory
  6. predict_from_context: only intervention-recorded causal links
  7. Enriched prompt_fragment

Persists to: data/world_model.json
"""

import json
import logging
import math
import re
import time
from managers.settings_manager import get_persona_name as _gpn

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Any, Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

# FR + EN stop words
_STOP_WORDS = {
    "the","a","an","is","are","was","were","be","been","being","have","has","had",
    "do","does","did","will","would","could","should","may","might","can","need",
    "i","you","he","she","it","we","they","me","him","her","us","them","my","your",
    "his","its","our","their","this","that","these","those","and","but","or","nor",
    "for","yet","so","if","then","when","where","why","how","what","who","which",
    "in","on","at","by","with","about","into","through","from","up","down","of",
    "to","not","no","yes","just","also","than","as","very","here","there","now",
    "get","got","make","like","know","think","want","come","look","see","feel",
    # Common conversational words that leak through as false topics
    "concept","without","inner","some","more","other","any","all","each","both",
    "few","many","much","most","own","such","same","because","while","after",
    "before","between","during","against","since","until","would","could","really",
    "something","anything","everything","nothing","someone","thing","things",
    "way","ways","lot","kind","type","part","point","time","times","place","use",
    "used","using","say","said","says","tell","told","ask","asked","asking","mean",
    "means","give","take","let","put","try","tried","though","even","rather","quite",
    "well","already","always","never","still","often","sometimes","maybe","perhaps",
    "sure","actually","usually","especially","instead","however","therefore",
    "response","lumina","user","system","message","chat","said","okay","okay",
    # French
    "le","la","les","un","une","des","du","de","et","en","a","au","aux","je","tu",
    "il","elle","nous","vous","ils","elles","me","te","se","lui","mon","ma","mes",
    "ton","ta","tes","son","sa","ses","notre","votre","leur","ce","cet","cette",
    "ces","qui","que","quoi","dont","ou","si","ne","pas","plus","tres","bien",
    "aussi","meme","encore","toujours","jamais","etre","avoir","faire","dire",
    "voir","vouloir","pouvoir","aller","venir","est","sont","etait","ont","avec",
    "dans","sur","sous","par","pour","mais","donc","car","ni","quand","comme",
    "puis","alors","ainsi","tout","tous","toute","toutes","autre","autres",
    "cela","ceci","ca","ici","la","ya","peu","beaucoup","trop","assez","tres",
}


@dataclass
class TopicEntry:
    name:        str
    raw_count:   int   = 0
    tfidf_score: float = 0.0
    last_seen:   float = field(default_factory=time.time)
    first_seen:  float = field(default_factory=time.time)
    evidence_kind: str = "legacy_surface"
    source_turn_ids: List[str] = field(default_factory=list)


@dataclass
class ExpertiseSignal:
    domain:        str
    score:         float = 0.30
    confirmations: int   = 0
    last_signal:   float = field(default_factory=time.time)
    evidence:      List[str] = field(default_factory=list)

    def strengthen(self, amount: float = 0.08, phrase: str = "") -> None:
        self.score = min(0.95, self.score + amount * (1.0 - self.score))
        self.confirmations += 1
        self.last_signal = time.time()
        if phrase:
            self.evidence.append(phrase[:60])
            self.evidence = self.evidence[-5:]

    def decay(self, rate: float = 0.015) -> None:
        age_days = (time.time() - self.last_signal) / 86400
        if age_days > 7:
            self.score = max(0.10, self.score - rate * age_days)

    def label(self) -> str:
        if self.score > 0.75: return "expert"
        if self.score > 0.55: return "proficient"
        if self.score > 0.35: return "familiar"
        return "novice"


@dataclass
class TemporalPattern:
    active_hours:    Dict[int, int]   = field(default_factory=dict)
    active_days:     Dict[int, int]   = field(default_factory=dict)
    avg_gap_seconds: float            = 0.0
    last_active:     float            = field(default_factory=time.time)
    _gap_samples:    List[float]      = field(default_factory=list)

    def record(self, now: float) -> None:
        dt = datetime.fromtimestamp(now)
        self.active_hours[dt.hour]     = self.active_hours.get(dt.hour, 0) + 1
        self.active_days[dt.weekday()] = self.active_days.get(dt.weekday(), 0) + 1
        if self.last_active > 0:
            gap = now - self.last_active
            if gap < 3600:
                self._gap_samples.append(gap)
                self._gap_samples = self._gap_samples[-20:]
                if self._gap_samples:
                    self.avg_gap_seconds = sum(self._gap_samples) / len(self._gap_samples)
        self.last_active = now

    def peak_hour(self) -> Optional[int]:
        if not self.active_hours:
            return None
        return max(self.active_hours, key=self.active_hours.get)


@dataclass
class RelationalDynamic:
    engagement_scores:   List[float] = field(default_factory=list)
    avg_message_length:  float = 0.0
    question_ratio:      float = 0.0
    formality_score:     float = 0.5
    trust_signals:       int   = 0
    frustration_signals: int   = 0

    def record_interaction(self, user_text: str, response_len: int) -> None:
        n = len(user_text.split())
        engagement = min(1.0, n / 30.0 + (0.2 if "?" in user_text else 0))
        self.engagement_scores.append(engagement)
        self.engagement_scores = self.engagement_scores[-20:]
        self.avg_message_length = self.avg_message_length * 0.85 + n * 0.15
        self.question_ratio     = self.question_ratio * 0.9 + (0.1 if "?" in user_text else 0)

        text_l = user_text.lower()
        formal  = sum(1 for m in ("please","thank","could you","merci","veuillez") if m in text_l)
        casual  = sum(1 for m in ("hey","yeah","ok","ouais","salut","cool") if m in text_l)
        if formal > casual:
            self.formality_score = min(1.0, self.formality_score + 0.05)
        elif casual > formal:
            self.formality_score = max(0.0, self.formality_score - 0.05)

        trust = sum(1 for w in ("thanks","merci","great","parfait","excellent") if w in text_l)
        frust = sum(1 for w in ("wrong","incorrect","broken","ne fonctionne","erreur") if w in text_l)
        self.trust_signals       += trust
        self.frustration_signals += frust

    def engagement_trend(self) -> str:
        if len(self.engagement_scores) < 4:
            return "unknown"
        mid = len(self.engagement_scores) // 2
        first  = sum(self.engagement_scores[:mid]) / mid
        second = sum(self.engagement_scores[mid:]) / (len(self.engagement_scores) - mid)
        if second - first > 0.08:  return "rising"
        if first - second > 0.08:  return "declining"
        return "stable"

    def relationship_label(self) -> str:
        recent = self.engagement_scores[-5:] if self.engagement_scores else []
        avg = sum(recent) / max(1, len(recent))
        if self.trust_signals > 5 and avg > 0.5: return "close"
        if avg > 0.4:  return "engaged"
        if avg < 0.15: return "distant"
        return "neutral"


@dataclass
class CausalBelief:
    antecedent:   str
    consequent:   str
    confidence:   float = 0.5
    count:        int   = 1
    last_seen:    float = field(default_factory=time.time)
    auto_learned: bool  = False
    evidence_status: str = "unverified"
    evidence_method: str = ""
    evidence_source: str = ""
    evidence_ref: str = ""
    evidence_intervention: str = ""
    evidence_comparison: str = ""
    evidence_outcome: str = ""
    evidence_comparison_outcome: str = ""

    def strengthen(self, amount: float = 0.06) -> None:
        self.confidence = min(0.95, self.confidence + amount * (1.0 - self.confidence))
        self.count     += 1
        self.last_seen  = time.time()

    def weaken(self, amount: float = 0.04) -> None:
        self.confidence = max(0.05, self.confidence - amount)


def causal_belief_has_intervention_evidence(belief: Any) -> bool:
    """True only when a causal record carries a reported intervention comparison."""
    def value(name: str, default: str = "") -> str:
        raw = belief.get(name, default) if isinstance(belief, dict) else getattr(belief, name, default)
        return str(raw).strip()

    required = (
        "evidence_source", "evidence_ref", "evidence_intervention",
        "evidence_comparison", "evidence_outcome", "evidence_comparison_outcome",
    )
    return (
        value("evidence_status") == "intervention_reported"
        and value("evidence_method") == "controlled_intervention"
        and all(value(name) for name in required)
    )


@dataclass
class UserProfile:
    user_id:            str
    display_name:       str   = ""
    first_seen:         float = field(default_factory=time.time)
    last_seen:          float = field(default_factory=time.time)
    interaction_count:  int   = 0
    topic_entries:      Dict[str, TopicEntry]    = field(default_factory=dict)
    expertise:          Dict[str, ExpertiseSignal] = field(default_factory=dict)
    preferred_depth:    str   = "medium"
    formality:          str   = "neutral"
    avg_message_words:  float = 0.0
    temporal:           Optional[TemporalPattern]   = field(default=None)
    relational:         Optional[RelationalDynamic] = field(default=None)
    _recent_topic_windows: List[List[str]]          = field(default_factory=list)
    _topic_quality:        float                     = 1.0   # 0–1, semantic vs surface
    # Emergent vocabulary map — learned per-user, per-tier
    # {tier: {phrase: weight}}  e.g. {"visual": {"la pièce": 1.4, "what you see": 0.9}}
    vocab_map: Dict[str, Dict[str, float]]           = field(default_factory=lambda: {
        "visual":      {},
        "event":       {},
        "cognitive":   {},
        "interaction": {},
    })

    def __post_init__(self):
        if self.temporal  is None: self.temporal  = TemporalPattern()
        if self.relational is None: self.relational = RelationalDynamic()

    def top_topics(self, n: int = 5) -> List[str]:
        now = time.time()
        scored = []
        for name, entry in self.topic_entries.items():
            recency = math.exp(-(now - entry.last_seen) / (14 * 86400))
            scored.append((name, entry.tfidf_score * recency + entry.raw_count * 0.05))
        return [t for t, _ in sorted(scored, key=lambda x: x[1], reverse=True)[:n]]

    def top_grounded_topics(self, n: int = 5) -> List[str]:
        """Return only topics selected by semantic extraction from user turns."""
        now = time.time()
        scored = []
        for name, entry in self.topic_entries.items():
            if entry.evidence_kind != "grounded_semantic" or not entry.source_turn_ids:
                continue
            recency = math.exp(-(now - entry.last_seen) / (14 * 86400))
            scored.append((name, len(entry.source_turn_ids) * 0.05 * recency))
        return [topic for topic, _ in sorted(scored, key=lambda item: item[1], reverse=True)[:n]]

    def top_expertise(self, n: int = 3) -> List[Tuple[str, str]]:
        return [
            (d, e.label())
            for d, e in sorted(self.expertise.items(), key=lambda kv: kv[1].score, reverse=True)[:n]
            if e.score > 0.35
        ]

    def prompt_fragment(self) -> str:
        # This profile is a lightweight behavioural aid, not an authoritative
        # record of user facts. Keep its prompt form compact enough to survive
        # the shared context budget instead of silently dropping a long block.
        parts = [
            "Inferred interaction model; not explicit user-stated facts."
        ]

        topics = [
            str(topic).strip()[:32]
            for topic in self.top_grounded_topics(2)
            if str(topic).strip()
        ]
        if topics:
            parts.append("Topics only (not preferences): " + ", ".join(topics))

        style = []
        if self.preferred_depth != "medium":
            style.append(str(self.preferred_depth)[:12])
        if self.formality != "neutral":
            style.append(str(self.formality)[:12])
        if style:
            parts.append("Possible reply style (inferred): " + ", ".join(style))

        # PromptContextBudget estimates four characters per token and reserves
        # 60 tokens for this category. Inputs above are structurally bounded so
        # admission never cuts a clause off mid-sentence.
        return " | ".join(parts)


class WorldModel:

    MAX_USERS          = 50
    MAX_CAUSAL_BELIEFS = 200
    TOPIC_MAX_PER_USER = 80
    TFIDF_UPDATE_EVERY = 5
    TOPIC_GRAPH_SCHEMA_VERSION = 2

    _DOMAIN_VOCAB: Dict[str, List[str]] = {
        "programming":    ["function","class","method","variable","loop","array","algorithm",
                           "debug","compile","runtime","syntax","library","framework","api",
                           "async","thread","memory","recursion","inheritance","python",
                           "javascript","typescript","rust","golang","kotlin","def ","import "],
        "machine_learning":["training","inference","dataset","overfitting","gradient",
                            "backprop","neural","embedding","transformer","attention","loss",
                            "batch","epoch","weight","activation","layer","convolution","lstm",
                            "fine-tuning","rag","tokenizer","supervised","unsupervised"],
        "mathematics":    ["theorem","proof","integral","derivative","matrix","vector","tensor",
                           "eigenvalue","topology","manifold","probability","distribution",
                           "variance","stochastic","linear algebra","differential","polynomial"],
        "philosophy":     ["consciousness","qualia","ontology","epistemology","phenomenology",
                           "determinism","free will","ethics","moral","existential","metaphysics",
                           "empiricism","rationalism","dialectic","intentionality","emergence"],
        "science":        ["hypothesis","experiment","empirical","falsifiable","quantum",
                           "relativity","entropy","thermodynamics","evolution","dna","protein",
                           "neuron","photon","electron","nucleus"],
        "systems_design": ["architecture","microservice","monolith","scaling","latency",
                           "throughput","cache","sharding","replication","load balancer",
                           "container","kubernetes","docker","ci/cd","serverless","cloud"],
    }

    def __init__(self, organism: Any, path: str = "data/world_model.json"):
        self._o    = organism
        self._path = Path(path)
        self._lock = Lock()

        self.user_profiles:  Dict[str, UserProfile] = {}
        self.topic_graph:    Dict[str, Counter]     = defaultdict(Counter)
        self._legacy_topic_graph_unverified: Dict[str, Dict[str, int]] = {}
        self.causal_beliefs: List[CausalBelief]     = []
        self._global_topic_df: Counter              = Counter()
        self._total_docs: int                       = 0

        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._load()
        logger.info(
            f"[WorldModel] loaded: {len(self.user_profiles)} users, "
            f"{len(self.causal_beliefs)} causal records "
            f"({sum(1 for b in self.causal_beliefs if causal_belief_has_intervention_evidence(b))} "
            "with reported intervention records)"
        )

    # ── Public API ────────────────────────────────────────────────────────────

    def update_from_interaction(
        self, user_id: str, user_text: str, response: str,
        emotion: str = "neutral", *, learn_semantic_profile: bool = False,
    ) -> UserProfile:
        profile, _receipt = self.update_from_interaction_with_receipt(
            user_id, user_text, response, emotion,
            learn_semantic_profile=learn_semantic_profile,
        )
        return profile

    def update_from_interaction_with_receipt(
        self, user_id: str, user_text: str, response: str,
        emotion: str = "neutral", *, learn_semantic_profile: bool = False,
    ) -> tuple[UserProfile | None, dict[str, Any]]:
        """Update a profile and return a redacted, measurable change receipt."""
        now = time.time()
        with self._lock:
            profile = self.user_profiles.setdefault(user_id, UserProfile(user_id=user_id))
            old_expertise = {
                domain: (signal.score, signal.confirmations)
                for domain, signal in profile.expertise.items()
            }
            old_style = (
                profile.preferred_depth, profile.formality, profile.avg_message_words,
            )
            profile.interaction_count += 1
            profile.last_seen          = now

            user_topics = self._extract_topics(user_text) if learn_semantic_profile else []

            # The per-user interaction model must be grounded in what the
            # user actually wrote. Assistant-only topics can be verbose or
            # mistaken and must not become evidence about the user's interests.
            self._update_topic_entries(profile, user_topics)

            self._total_docs += 1
            # IDF is calculated for user-authored profile topics, so its
            # document frequency must use the same source boundary.
            for t in set(user_topics):
                self._global_topic_df[t] += 1

            if profile.interaction_count % self.TFIDF_UPDATE_EVERY == 0:
                self._recalculate_tfidf(profile)

            if learn_semantic_profile:
                # Retained only for explicit legacy callers. The live
                # cognitive path now supplies semantically selected concepts
                # through update_semantic_topics_with_receipt instead.
                self._update_expertise(profile, user_text)
            self._update_style(profile, user_text)

            profile.temporal.record(now)
            profile.relational.record_interaction(user_text, len(response.split()))

            # This graph describes topics the user brought up together. The
            # assistant response can introduce unsupported or merely
            # illustrative subjects, so it must not create user-topic links.
            if len(user_topics) >= 2:
                for i, t1 in enumerate(user_topics):
                    for t2 in user_topics[i+1:]:
                        self.topic_graph[t1][t2] += 1
                        self.topic_graph[t2][t1] += 1

            profile._recent_topic_windows.append(user_topics)
            profile._recent_topic_windows = profile._recent_topic_windows[-10:]
            # Topic adjacency is already retained in topic_graph above. It is
            # association evidence only; it must never manufacture causality.

            if len(self.user_profiles) > self.MAX_USERS:
                oldest = min(self.user_profiles.items(), key=lambda kv: kv[1].last_seen)
                del self.user_profiles[oldest[0]]

            if profile.interaction_count % 10 == 0:
                for exp in profile.expertise.values():
                    exp.decay()

            categories_updated = ["interaction_dynamics"]
            if user_topics:
                categories_updated.append("topic_profile")
            if any(
                (signal.score, signal.confirmations) != old_expertise.get(domain)
                for domain, signal in profile.expertise.items()
            ):
                categories_updated.append("expertise")
            if (
                profile.preferred_depth != old_style[0]
                or profile.formality != old_style[1]
                or profile.avg_message_words != old_style[2]
            ):
                categories_updated.append("interaction_style")

            persisted = self._save()
            receipt = {
                "status": "updated" if persisted else "persistence_failed",
                "changed": True,
                "persisted": bool(persisted),
                "categories_updated": categories_updated if persisted else [],
                "extracted_count": len(user_topics),
                "learning_scope": (
                    "content_and_interaction" if learn_semantic_profile
                    else "interaction_dynamics_and_style_only"
                ),
                "interaction_count": profile.interaction_count,
            }
            return (profile if persisted else None), receipt

    def update_semantic_topics_with_receipt(
        self, user_id: str, concepts: List[str], *, source_turn_id: str,
    ) -> dict[str, Any]:
        """Persist concepts selected and source-grounded by SemanticExtractor.

        This path deliberately accepts semantic concept labels instead of
        re-tokenizing the original utterance with a language-specific word
        list. The caller must verify the source-turn and message fingerprints.
        """
        uid = str(user_id or "default").strip() or "default"
        turn_id = str(source_turn_id or "").strip()
        if not turn_id:
            return {
                "status": "missing_source_turn_id", "changed": False,
                "persisted": False, "concepts_added": 0,
            }
        normalized: list[str] = []
        seen: set[str] = set()
        for raw in concepts if isinstance(concepts, list) else []:
            if not isinstance(raw, str):
                continue
            label = " ".join(raw.split()).strip().casefold()
            if not label or len(label) > 120 or any(ord(ch) < 32 for ch in label):
                continue
            if label not in seen:
                seen.add(label)
                normalized.append(label)
        if not normalized:
            return {
                "status": "no_grounded_concepts", "changed": False,
                "persisted": False, "concepts_added": 0,
            }

        now = time.time()
        with self._lock:
            profile = self.user_profiles.setdefault(uid, UserProfile(user_id=uid))
            additions = 0
            for concept in normalized[:8]:
                entry = profile.topic_entries.get(concept)
                if entry is None:
                    entry = TopicEntry(
                        name=concept, first_seen=now,
                        evidence_kind="grounded_semantic",
                    )
                    profile.topic_entries[concept] = entry
                elif turn_id not in entry.source_turn_ids:
                    entry.evidence_kind = "grounded_semantic"
                if turn_id in entry.source_turn_ids:
                    continue
                entry.source_turn_ids = [*entry.source_turn_ids[-49:], turn_id]
                entry.evidence_kind = "grounded_semantic"
                entry.raw_count += 1
                entry.last_seen = now
                additions += 1
                self._global_topic_df[concept] += 1
            if additions:
                co_topics = [
                    name for name in normalized[:8]
                    if (profile.topic_entries.get(name) is not None
                        and turn_id in profile.topic_entries[name].source_turn_ids)
                ]
                for index, first in enumerate(co_topics):
                    for second in co_topics[index + 1:]:
                        self.topic_graph[first][second] += 1
                        self.topic_graph[second][first] += 1
            profile._recent_topic_windows.append(normalized[:8])
            profile._recent_topic_windows = profile._recent_topic_windows[-10:]
            self._recalculate_tfidf(profile)
            if len(profile.topic_entries) > self.TOPIC_MAX_PER_USER:
                removable = sorted(
                    (
                        (name, entry) for name, entry in profile.topic_entries.items()
                        if entry.evidence_kind != "grounded_semantic"
                    ),
                    key=lambda pair: (pair[1].last_seen, pair[1].raw_count),
                )
                for name, _entry in removable[:len(profile.topic_entries) - self.TOPIC_MAX_PER_USER]:
                    profile.topic_entries.pop(name, None)
            if additions == 0:
                in_memory_source_records = sum(
                    1 for entry in profile.topic_entries.values()
                    if turn_id in entry.source_turn_ids
                )
                persisted_source_records = 0
                try:
                    saved = json.loads(self._path.read_text(encoding="utf-8"))
                    for saved_profile in (saved.get("user_profiles") or {}).values():
                        for saved_entry in (saved_profile.get("topic_entries") or {}).values():
                            if turn_id in (saved_entry.get("source_turn_ids") or []):
                                persisted_source_records += 1
                except Exception:
                    pass
                persisted = persisted_source_records >= len(normalized[:8])
                return {
                    "status": "already_recorded" if persisted else "persistence_failed",
                    "changed": False, "persisted": bool(persisted),
                    "concepts_received": len(normalized[:8]),
                    "concepts_added": 0, "source_turn_id": turn_id,
                    "source_turn_records_in_memory": in_memory_source_records,
                    "source_turn_records_persisted": persisted_source_records,
                    "categories_updated": [],
                }
            in_memory_source_records = sum(
                1 for entry in profile.topic_entries.values()
                if turn_id in entry.source_turn_ids
            )
            persisted = self._save()
            persisted_source_records = 0
            if persisted:
                try:
                    saved = json.loads(self._path.read_text(encoding="utf-8"))
                    for saved_profile in (saved.get("user_profiles") or {}).values():
                        for saved_entry in (saved_profile.get("topic_entries") or {}).values():
                            if turn_id in (saved_entry.get("source_turn_ids") or []):
                                persisted_source_records += 1
                    # _save() verifies a file write, but this additional
                    # readback verifies the specific causal evidence survived
                    # pruning and serialization.
                    persisted = persisted_source_records >= additions
                except Exception:
                    persisted = False
            return {
                "status": "updated" if persisted else "persistence_failed",
                "changed": bool(additions), "persisted": bool(persisted),
                "concepts_received": len(normalized[:8]),
                "concepts_added": additions, "source_turn_id": turn_id,
                "source_turn_records_in_memory": in_memory_source_records,
                "source_turn_records_persisted": persisted_source_records,
                "categories_updated": ["semantic_topic_profile"] if persisted and additions else [],
            }

    def learn_vocab(
        self,
        user_id:   str,
        phrases:   List[str],
        tier:      str,
        strength:  float = 0.3,
    ):
        """
        Reinforce that these phrases (from user's message) are associated
        with memory tier 'tier'. Called when a retrieval for that tier
        succeeds and produces a used memory.
        strength: how much to boost (0.1 weak signal, 0.5 strong correction)
        """
        with self._lock:
            profile = self.user_profiles.get(user_id)
            if not profile:
                return
            tier_map = profile.vocab_map.setdefault(tier, {})
            for phrase in phrases:
                phrase = phrase.lower().strip()
                if len(phrase) < 3:
                    continue
                current = tier_map.get(phrase, 0.0)
                # EMA update — existing weight anchors new signal
                tier_map[phrase] = min(2.0, current * 0.8 + strength)
            # Decay all weights slightly — unused phrases fade
            for p in list(tier_map.keys()):
                tier_map[p] *= 0.995
                if tier_map[p] < 0.05:
                    del tier_map[p]
            self._save()

    def get_vocab_tier(self, user_id: str, text: str) -> Optional[str]:
        """
        Given a user's message, return the most likely memory tier
        based on their learned vocabulary, or None if no signal.
        Threshold: combined weight > 0.4 to avoid false positives.
        """
        profile = self.user_profiles.get(user_id)
        if not profile:
            return None
        text_lower = text.lower()
        scores: Dict[str, float] = {}
        for tier, vocab in profile.vocab_map.items():
            total = sum(
                weight for phrase, weight in vocab.items()
                if phrase in text_lower
            )
            if total > 0:
                scores[tier] = total
        if not scores:
            return None
        best_tier  = max(scores, key=lambda k: scores[k])
        best_score = scores[best_tier]
        return best_tier if best_score >= 0.4 else None

    def get_user(self, user_id: str) -> Optional[UserProfile]:
        return self.user_profiles.get(user_id)

    def user_prompt_fragment(self, user_id: str) -> str:
        profile = self.get_user(user_id)
        if not profile or profile.interaction_count < 2:
            return ""
        return f"[User model] {profile.prompt_fragment()}"

    def predict_from_context(self, context: str) -> List[Tuple[str, float]]:
        context_tokens = set(self._tokenize(context))
        if not context_tokens:
            return []
        matches = []
        for belief in self.causal_beliefs:
            if not causal_belief_has_intervention_evidence(belief):
                continue
            ant_tokens = set(self._tokenize(belief.antecedent))
            if not ant_tokens:
                continue
            overlap = len(context_tokens & ant_tokens) / len(ant_tokens)
            if overlap >= 0.4:
                matches.append((belief.consequent, round(overlap * belief.confidence, 3)))
        return sorted(matches, key=lambda x: x[1], reverse=True)[:4]

    def related_topics(self, topic: str, n: int = 4) -> List[str]:
        if topic not in self.topic_graph:
            return []
        return [t for t, _ in self.topic_graph[topic].most_common(n)]

    def learn_causal(
        self,
        antecedent: str,
        consequent: str,
        confidence: float = 0.5,
        *,
        evidence: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Store a causal claim only with a traceable reported intervention comparison.

        Conversation co-occurrence, analogy, and belief/evidence pairing do
        not satisfy this contract. This records evidence supplied by the
        caller; it does not independently verify that experiment or establish
        causation. Existing records are retained but treated as unverified.
        """
        if not antecedent.strip() or not consequent.strip():
            return {"status": "rejected_empty_claim", "persisted": False}
        evidence = evidence or {}
        required = ("source", "evidence_ref", "intervention", "comparison",
                    "outcome", "comparison_outcome")
        if evidence.get("method") != "controlled_intervention" or any(
            not str(evidence.get(key, "")).strip() for key in required
        ):
            return {
                "status": "rejected_missing_intervention_evidence",
                "persisted": False,
            }
        try:
            confidence = float(confidence)
            if not math.isfinite(confidence):
                raise ValueError("confidence must be finite")
        except (TypeError, ValueError):
            return {"status": "rejected_invalid_confidence", "persisted": False}

        with self._lock:
            for b in self.causal_beliefs:
                if (causal_belief_has_intervention_evidence(b)
                        and b.antecedent.lower() == antecedent.lower()
                        and b.consequent.lower() == consequent.lower()):
                    previous = (
                        b.confidence, b.count, b.last_seen, b.evidence_ref,
                        b.evidence_source, b.evidence_intervention,
                        b.evidence_comparison, b.evidence_outcome,
                        b.evidence_comparison_outcome,
                    )
                    b.strengthen()
                    b.evidence_ref = str(evidence["evidence_ref"])
                    b.evidence_source = str(evidence["source"])
                    b.evidence_intervention = str(evidence["intervention"])
                    b.evidence_comparison = str(evidence["comparison"])
                    b.evidence_outcome = str(evidence["outcome"])
                    b.evidence_comparison_outcome = str(evidence["comparison_outcome"])
                    if not self._save():
                        (b.confidence, b.count, b.last_seen, b.evidence_ref,
                         b.evidence_source, b.evidence_intervention,
                         b.evidence_comparison, b.evidence_outcome,
                         b.evidence_comparison_outcome) = previous
                        return {"status": "persistence_failed", "persisted": False}
                    return {"status": "strengthened", "persisted": True}
            if len(self.causal_beliefs) < self.MAX_CAUSAL_BELIEFS:
                self.causal_beliefs.append(CausalBelief(
                    antecedent=antecedent,
                    consequent=consequent,
                    confidence=max(0.0, min(0.95, confidence)),
                    evidence_status="intervention_reported",
                    evidence_method="controlled_intervention",
                    evidence_source=str(evidence["source"]),
                    evidence_ref=str(evidence["evidence_ref"]),
                    evidence_intervention=str(evidence["intervention"]),
                    evidence_comparison=str(evidence["comparison"]),
                    evidence_outcome=str(evidence["outcome"]),
                    evidence_comparison_outcome=str(evidence["comparison_outcome"]),
                ))
                persisted = self._save()
                if not persisted:
                    self.causal_beliefs.pop()
                    return {"status": "persistence_failed", "persisted": False}
                return {"status": "stored_with_intervention_evidence", "persisted": True}
            return {"status": "capacity_reached", "persisted": False}

    def has_contradiction(self, goal_or_topic: str, confidence_threshold: float = 0.4) -> bool:
        """
        Gemini's detect_friction integration: check whether any causal belief
        contradicts the given goal/topic. A contradiction exists when a belief
        asserts a consequent that is semantically opposite to the goal.

        Simple token-overlap heuristic — returns True if a belief's antecedent
        overlaps with the goal AND its confidence is below threshold (uncertain
        or contested belief that conflicts with proposed action).

        Used by contradiction_handler.detect_contradiction() to score
        world-model-level friction, not just text-pattern friction.
        """
        goal_tokens = set(goal_or_topic.lower().split())
        negation_words = {"not", "never", "no", "cannot", "cant", "wont", "avoid",
                          "dislike", "reject", "refuse", "impossible", "unable"}

        with self._lock:
            for belief in self.causal_beliefs:
                if not causal_belief_has_intervention_evidence(belief):
                    continue
                ant_tokens = set(belief.antecedent.lower().split())
                overlap = goal_tokens & ant_tokens

                if not overlap:
                    continue

                # If belief contains negation AND overlaps with goal → contradiction
                if negation_words & ant_tokens and belief.confidence >= confidence_threshold:
                    return True

                # Low-confidence belief about this topic → epistemic friction
                if belief.confidence < 0.25 and len(overlap) >= 2:
                    return True

        return False

    def summary(self) -> Dict:
        intervention_records = sum(
            1 for b in self.causal_beliefs if causal_belief_has_intervention_evidence(b)
        )
        return {
            "users":           len(self.user_profiles),
            "causal_beliefs":  intervention_records,
            "causal_records_total": len(self.causal_beliefs),
            "causal_unverified": len(self.causal_beliefs) - intervention_records,
            "topic_nodes":     len(self.topic_graph),
            "total_docs_seen": self._total_docs,
        }

    # ── Topic Extraction ──────────────────────────────────────────────────────

    def _tokenize(self, text: str) -> List[str]:
        tokens = re.findall(r"[a-zA-ZÀ-ÿ’']{3,}", text.lower())
        return [t for t in tokens if t not in _STOP_WORDS]

    def _extract_topics(self, text: str) -> List[str]:
        topics = []
        tokens = self._tokenize(text)
        for t in tokens:
            if len(t) >= 4:
                topics.append(t)
        for i in range(len(tokens) - 1):
            bigram = tokens[i] + "_" + tokens[i+1]
            if len(bigram) > 8:
                topics.append(bigram)
        # Capitalised proper nouns
        for w in text.split():
            clean = w.strip('.,!?"()[]:-')
            if len(clean) > 3 and clean[0].isupper() and clean.lower() not in _STOP_WORDS and clean not in (_gpn(),"I","The","A","An","Je","La","Le"):
                topics.append(clean.lower())
        seen, result = set(), []
        for t in topics:
            if t not in seen:
                seen.add(t)
                result.append(t)
        return result[:12]

    def _update_topic_entries(self, profile: UserProfile, user_topics: List[str]) -> None:
        now = time.time()
        for t in user_topics:
            if t not in profile.topic_entries:
                profile.topic_entries[t] = TopicEntry(name=t, first_seen=now)
            profile.topic_entries[t].raw_count += 2
            profile.topic_entries[t].last_seen  = now
        if len(profile.topic_entries) > self.TOPIC_MAX_PER_USER:
            sorted_e = sorted(profile.topic_entries.items(), key=lambda kv: (kv[1].last_seen, kv[1].raw_count))
            for name, _ in sorted_e[:10]:
                del profile.topic_entries[name]

    # Topics with TF-IDF below this are pruned as noise
    TFIDF_PRUNE_THRESHOLD = 0.002
    # Max topics per user profile
    MAX_PROFILE_TOPICS    = 300

    def _recalculate_tfidf(self, profile: UserProfile) -> None:
        # ── Active forgetting: decay counts so stale topics fade ──────────
        now = time.time()
        decay_per_hour = 0.997  # lose 0.3% per hour → forgotten in ~14 days
        for entry in profile.topic_entries.values():
            age_hours = (now - entry.last_seen) / 3600.0
            if age_hours > 1:
                entry.raw_count = max(1, entry.raw_count * (decay_per_hour ** age_hours))

        # ── TF-IDF scoring ─────────────────────────────────────────────────
        total = max(1, sum(e.raw_count for e in profile.topic_entries.values()))
        for name, entry in profile.topic_entries.items():
            tf  = entry.raw_count / total
            df  = self._global_topic_df.get(name, 1)
            idf = math.log((self._total_docs + 1) / (df + 1)) + 1.0
            entry.tfidf_score = round(tf * idf, 4)

        # ── Prune noise topics ─────────────────────────────────────────────
        # TF-IDF frequency is a ranking heuristic, not an evidence-quality
        # signal. Preserve source-linked concepts even when they occur once;
        # only legacy surface-token entries may be pruned as lexical noise.
        noise = [
            n for n, e in profile.topic_entries.items()
            if e.evidence_kind != "grounded_semantic"
            and e.tfidf_score < self.TFIDF_PRUNE_THRESHOLD
            and e.raw_count < 3
        ]
        for n in noise:
            del profile.topic_entries[n]

        # ── Trim to MAX_PROFILE_TOPICS if needed ───────────────────────────
        if len(profile.topic_entries) > self.MAX_PROFILE_TOPICS:
            grounded = sorted(
                (
                    (name, entry) for name, entry in profile.topic_entries.items()
                    if entry.evidence_kind == "grounded_semantic"
                    and entry.source_turn_ids
                ),
                key=lambda kv: (kv[1].last_seen, kv[1].raw_count),
                reverse=True,
            )
            legacy = sorted(
                (
                    (name, entry) for name, entry in profile.topic_entries.items()
                    if not (
                        entry.evidence_kind == "grounded_semantic"
                        and entry.source_turn_ids
                    )
                ),
                key=lambda kv: kv[1].tfidf_score, reverse=True,
            )
            keep = {
                name for name, _entry in
                (grounded + legacy)[:self.MAX_PROFILE_TOPICS]
            }
            for k in list(profile.topic_entries.keys()):
                if k not in keep:
                    del profile.topic_entries[k]

        # Profile quality reflects only source-linked semantic concepts;
        # legacy surface entries remain stored but are not trusted.
        total_t  = len(profile.topic_entries)
        grounded = sum(
            1 for entry in profile.topic_entries.values()
            if entry.evidence_kind == "grounded_semantic" and entry.source_turn_ids
        )
        profile._topic_quality = round(grounded / max(1, total_t), 3)

    def _update_expertise(self, profile: UserProfile, user_text: str) -> None:
        text_lower = user_text.lower()
        for domain, vocab in self._DOMAIN_VOCAB.items():
            hits    = sum(1 for v in vocab if v in text_lower)
            density = hits / max(1, len(user_text.split()))
            if hits == 0:
                continue
            exp = profile.expertise.setdefault(domain, ExpertiseSignal(domain=domain))
            amount = 0.12 if hits >= 4 else 0.07 if hits >= 2 else 0.03
            if density > 0.10:
                amount = min(0.15, amount * 1.5)
            phrase = ""
            for v in vocab:
                if v in text_lower:
                    idx = text_lower.find(v)
                    phrase = user_text[max(0, idx-10):idx+len(v)+10].strip()
                    break
            exp.strengthen(amount=amount, phrase=phrase)

    def _update_style(self, profile: UserProfile, user_text: str) -> None:
        n = len(user_text.split())
        if profile.interaction_count <= 1 or profile.avg_message_words <= 0:
            profile.avg_message_words = float(n)
        else:
            profile.avg_message_words = profile.avg_message_words * 0.85 + n * 0.15
        avg = profile.avg_message_words
        profile.preferred_depth = "brief" if avg < 8 else "deep" if avg > 35 else "medium"
        if profile.relational:
            fs = profile.relational.formality_score
            profile.formality = "formal" if fs > 0.6 else "casual" if fs < 0.35 else "neutral"

    # ── Persistence ───────────────────────────────────────────────────────────

    def _save(self) -> bool:
        temporary_path = None
        try:
            profiles_data = {}
            for uid, p in self.user_profiles.items():
                # Keep source-linked concepts ahead of legacy topics when
                # serializing. Profiles may contain more than the old
                # 60-entry persistence slice; newly learned grounded topics
                # are appended and would otherwise be silently omitted.
                persisted_topics = sorted(
                    p.topic_entries.items(),
                    key=lambda pair: (
                        pair[1].evidence_kind == "grounded_semantic"
                        and bool(pair[1].source_turn_ids),
                        pair[1].last_seen,
                        pair[1].raw_count,
                        pair[1].tfidf_score,
                    ),
                    reverse=True,
                )[:self.TOPIC_MAX_PER_USER]
                profiles_data[uid] = {
                    "user_id": p.user_id, "display_name": p.display_name,
                    "first_seen": p.first_seen, "last_seen": p.last_seen,
                    "interaction_count": p.interaction_count,
                    "preferred_depth": p.preferred_depth, "formality": p.formality,
                    "avg_message_words": p.avg_message_words,
                    "topic_entries": {
                        n: {"name": e.name, "raw_count": e.raw_count, "tfidf_score": e.tfidf_score,
                            "last_seen": e.last_seen, "first_seen": e.first_seen,
                            "evidence_kind": e.evidence_kind,
                            "source_turn_ids": e.source_turn_ids[-50:]}
                        for n, e in persisted_topics
                    },
                    "expertise": {
                        d: {"domain": ex.domain, "score": ex.score, "confirmations": ex.confirmations,
                            "last_signal": ex.last_signal, "evidence": ex.evidence}
                        for d, ex in p.expertise.items()
                    },
                    "temporal": {
                        "active_hours": p.temporal.active_hours if p.temporal else {},
                        "active_days": p.temporal.active_days if p.temporal else {},
                        "avg_gap_seconds": p.temporal.avg_gap_seconds if p.temporal else 0.0,
                        "last_active": p.temporal.last_active if p.temporal else 0.0,
                        "_gap_samples": p.temporal._gap_samples if p.temporal else [],
                    },
                    "relational": {
                        "engagement_scores": (p.relational.engagement_scores[-20:] if p.relational else []),
                        "avg_message_length": (p.relational.avg_message_length if p.relational else 0.0),
                        "question_ratio": (p.relational.question_ratio if p.relational else 0.0),
                        "formality_score": (p.relational.formality_score if p.relational else 0.5),
                        "trust_signals": (p.relational.trust_signals if p.relational else 0),
                        "frustration_signals": (p.relational.frustration_signals if p.relational else 0),
                    },
                    "_recent_topic_windows": p._recent_topic_windows[-10:],
                    "vocab_map": p.vocab_map,
                }
            data = {
                "user_profiles": profiles_data,
                "causal_beliefs": [asdict(b) for b in self.causal_beliefs[-100:]],
                "topic_graph": {k: dict(v.most_common(20)) for k, v in list(self.topic_graph.items())[:100]},
                "topic_graph_schema_version": self.TOPIC_GRAPH_SCHEMA_VERSION,
                "legacy_topic_graph_unverified": self._legacy_topic_graph_unverified,
                "global_topic_df": dict(self._global_topic_df.most_common(200)),
                "total_docs": self._total_docs,
            }
            self._path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path = self._path.with_name(self._path.name + ".tmp")
            serialized = json.dumps(data, indent=2, ensure_ascii=False)
            temporary_path.write_text(
                serialized, encoding="utf-8"
            )
            temporary_path.replace(self._path)
            persisted = json.loads(self._path.read_text(encoding="utf-8"))
            return persisted == json.loads(serialized)
        except Exception as e:
            if temporary_path is not None:
                try:
                    temporary_path.unlink(missing_ok=True)
                except Exception:
                    pass
            logger.debug(f"[WorldModel] save error: {e}")
            return False

    def _load(self) -> None:
        # Migration (re-applied — regressed after mid-session recovery from
        # an older zip snapshot): the path bug fixed in cognitive_organism.py
        # meant this file was previously written one directory up (e.g.
        # data/world_model.json instead of data/persona/world_model.json).
        # On first load after the fix, if the new path doesn't exist yet but
        # the old mis-pathed file does, copy it forward once so accumulated
        # causal beliefs and user profiles aren't silently lost. Harmless
        # no-op once migration has happened (new path exists from then on).
        if not self._path.exists():
            try:
                _old_path = self._path.parent.parent / self._path.name
                if _old_path.exists() and _old_path != self._path:
                    import shutil
                    self._path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(_old_path, self._path)
                    logger.info(
                        f"[WorldModel] Migrated existing data from old path "
                        f"{_old_path} → {self._path}"
                    )
            except Exception as _mig_e:
                logger.debug(f"[WorldModel] migration check failed: {_mig_e}")

        if not self._path.exists():
            return
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            for uid, pd in data.get("user_profiles", {}).items():
                p = UserProfile(
                    user_id=pd["user_id"], display_name=pd.get("display_name",""),
                    first_seen=pd.get("first_seen", time.time()), last_seen=pd.get("last_seen", time.time()),
                    interaction_count=pd.get("interaction_count", 0),
                    vocab_map=pd.get("vocab_map", {"visual":{},"event":{},"cognitive":{},"interaction":{}}),
                    preferred_depth=pd.get("preferred_depth","medium"),
                    formality=pd.get("formality","neutral"),
                    avg_message_words=pd.get("avg_message_words", 0.0),
                )
                for name, ed in pd.get("topic_entries", {}).items():
                    # Legacy entries were tokenized from exchanges and have
                    # no semantic source receipt. Keep them in storage for
                    # migration/audit, but never present them as grounded
                    # topics in the prompt.
                    ed.setdefault("evidence_kind", "legacy_surface")
                    ed.setdefault("source_turn_ids", [])
                    p.topic_entries[name] = TopicEntry(**ed)
                for domain, exd in pd.get("expertise", {}).items():
                    p.expertise[domain] = ExpertiseSignal(**exd)
                td = pd.get("temporal", {})
                p.temporal = TemporalPattern(
                    active_hours={int(k): v for k, v in td.get("active_hours", {}).items()},
                    active_days={int(k): v for k, v in td.get("active_days", {}).items()},
                    avg_gap_seconds=td.get("avg_gap_seconds", 0.0),
                    last_active=td.get("last_active", time.time()),
                    _gap_samples=td.get("_gap_samples", []),
                )
                rd = pd.get("relational", {})
                p.relational = RelationalDynamic(
                    engagement_scores=rd.get("engagement_scores", []),
                    avg_message_length=rd.get("avg_message_length", 0.0),
                    question_ratio=rd.get("question_ratio", 0.0),
                    formality_score=rd.get("formality_score", 0.5),
                    trust_signals=rd.get("trust_signals", 0),
                    frustration_signals=rd.get("frustration_signals", 0),
                )
                p._recent_topic_windows = pd.get("_recent_topic_windows", [])
                self.user_profiles[uid] = p
            for bd in data.get("causal_beliefs", []):
                # Historical records lacked an evidence contract. Preserve
                # them for audit/inspection, but never treat them as verified.
                bd.setdefault("evidence_status", "legacy_unverified")
                self.causal_beliefs.append(CausalBelief(**bd))
            stored_graph = data.get("topic_graph", {})
            graph_version = int(data.get("topic_graph_schema_version", 1) or 1)
            self._legacy_topic_graph_unverified = data.get(
                "legacy_topic_graph_unverified", {},
            ) or {}
            migrated_topic_graph = graph_version < self.TOPIC_GRAPH_SCHEMA_VERSION
            if migrated_topic_graph:
                # The previous graph mixed user topics with topics introduced
                # by assistant replies. Preserve that data for audit/recovery,
                # but rebuild the active graph from user-authored windows.
                self._legacy_topic_graph_unverified = stored_graph or self._legacy_topic_graph_unverified
                self.topic_graph = defaultdict(Counter)
                for profile in self.user_profiles.values():
                    for window in profile._recent_topic_windows[-10:]:
                        if not isinstance(window, list):
                            continue
                        topics = list(dict.fromkeys(
                            str(topic).strip() for topic in window if str(topic).strip()
                        ))
                        for index, topic in enumerate(topics):
                            for related in topics[index + 1:]:
                                self.topic_graph[topic][related] += 1
                                self.topic_graph[related][topic] += 1
            else:
                for topic, links in stored_graph.items():
                    self.topic_graph[topic] = Counter(links)
            self._global_topic_df = Counter(data.get("global_topic_df", {}))
            self._total_docs      = data.get("total_docs", 0)
            if migrated_topic_graph and not self._save():
                logger.warning("[WorldModel] topic graph provenance migration could not be persisted")
        except Exception as e:
            logger.warning(f"[WorldModel] load error: {e}")
