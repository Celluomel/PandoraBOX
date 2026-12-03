"""
MemoryIntrusionSystem — Spontaneous Memory Surfacing
=====================================================
Passive memory doesn't make an organism — intrusive memory does.

In a human brain, memories surface without being asked.
A smell triggers a childhood memory. A word pattern resurfaces a conversation
from last week. This is not retrieval — it's intrusion.

This module watches current cognitive context and searches only memories
owned by the active user. A surfaced memory is held in that user's private
pending queue and can enter only that user's next response prompt.

How it works:
1. Every slow cycle, encode the current context into a query vector
2. Search memory by embedding similarity
3. Score each candidate by: similarity × recency_weight × emotional_weight
4. If score > INTRUSION_THRESHOLD: queue it for its owner and emit redacted provenance
5. The next response for that owner may use it as historical prompt evidence

Connections:
    - Reads  : memory_system (embedding search)
    - Reads  : workspace (query construction only)
    - Writes : owner-scoped pending recall queue
    - Emits  : redacted CognitiveEventBus provenance (MEMORY_INTRUSION)

The intrusion system does NOT write to memory — only reads.
It does not publish private memory content into shared workspace, curiosity,
or ThoughtStream state.

Requires: shared_embedder (already in utils/)
"""

import logging
import math
import time
import datetime
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


@dataclass
class MemoryCandidate:
    content:    str
    topic:      str
    similarity: float
    recency:    float    # 0–1, 1 = very recent
    emotional:  float    # 0–1, emotional salience
    score:      float    # combined
    timestamp:  float = field(default_factory=time.time)
    source_ref: str = ""
    owner_user_id: str = ""
    source_event_id: str = ""


class MemoryIntrusionSystem:
    """
    Watches current context and injects emotionally / semantically
    similar memories into the workspace spontaneously.
    """

    INTRUSION_THRESHOLD = 0.58    # minimum combined score to intrude
    RECENCY_HALFLIFE    = 86400   # 1 day in seconds — recency decay
    COOLDOWN_SECONDS    = 120     # minimum gap between intrusions (avoid spam)
    MAX_PER_CYCLE       = 2       # max intrusions per slow cycle

    def __init__(self, organism: Any):
        self._o             = organism
        self._last_intrusion = 0.0
        self._total_intrusions = 0
        self._pending_lock = threading.RLock()
        self._pending_by_user: Dict[str, List[MemoryCandidate]] = {}
        self._last_intrusion_by_user: Dict[str, float] = {}
        self._recent_intruded_by_user: Dict[str, List[str]] = {}

    # ── Public API ────────────────────────────────────────────────────────────

    def tick(
        self, context_text: Optional[str] = None,
        owner_user_id: Optional[str] = None,
    ) -> List[MemoryCandidate]:
        """
        Called during slow cycle. Returns list of memories that intruded.
        Side effects: queues owner-scoped recall and emits redacted provenance.
        """
        ai = getattr(self._o, "ai_system", None)
        owner_user_id = str(
            owner_user_id or getattr(ai, "_active_user_id", "") or ""
        ).strip()
        # Episodic rows are conversation-owned. The autonomous loop must not
        # turn a missing identity into an unscoped search across every user.
        if not owner_user_id:
            return []

        now = time.time()
        with self._pending_lock:
            if now - self._last_intrusion_by_user.get(owner_user_id, 0.0) < self.COOLDOWN_SECONDS:
                return []

        # Build context query from current cognitive state
        query = context_text or self._build_context_query()
        if not query or len(query) < 10:
            return []

        candidates = self._search_memories(query, owner_user_id=owner_user_id)
        if not candidates:
            return []

        intruded = []
        recent_intruded = self._recent_intruded_by_user.setdefault(owner_user_id, [])
        for candidate in candidates[:self.MAX_PER_CYCLE]:
            if candidate.score >= self.INTRUSION_THRESHOLD:
                if candidate.content[:50] not in recent_intruded:
                    self._intrude(candidate)
                    intruded.append(candidate)

        if intruded:
            with self._pending_lock:
                self._last_intrusion = now
                self._last_intrusion_by_user[owner_user_id] = now
                self._total_intrusions += len(intruded)
                # Keep per-user deduplication bounded and isolated.
                recent_intruded.extend(c.content[:50] for c in intruded)
                self._recent_intruded_by_user[owner_user_id] = recent_intruded[-30:]

        return intruded

    def summary(self) -> Dict:
        return {
            "total_intrusions": self._total_intrusions,
            "cooldown_remaining": max(
                0, self.COOLDOWN_SECONDS - (time.time() - self._last_intrusion)
            ),
        }

    def consume_for_user(self, user_id: str, limit: int = 2) -> List[MemoryCandidate]:
        """Consume only memories surfaced for this user's next response."""
        user_id = str(user_id or "").strip()
        if not user_id:
            return []
        with self._pending_lock:
            pending = self._pending_by_user.get(user_id, [])
            count = max(0, min(int(limit), len(pending)))
            consumed, remaining = pending[:count], pending[count:]
            if remaining:
                self._pending_by_user[user_id] = remaining
            else:
                self._pending_by_user.pop(user_id, None)
            return list(consumed)

    # ── Memory Search ─────────────────────────────────────────────────────────

    def _search_memories(
        self, query: str, owner_user_id: Optional[str] = None,
    ) -> List[MemoryCandidate]:
        """
        Search memory by embedding similarity. Falls back gracefully
        if embedder or memory system unavailable.
        """
        candidates = []
        owner_user_id = str(owner_user_id or "").strip()
        if not owner_user_id:
            return candidates

        try:
            ai = getattr(self._o, 'ai_system', None)
            if not ai:
                return []
            mem = getattr(ai, 'memory_system', None)
            if not mem:
                return []

            # Try vector search first (FAISS)
            if hasattr(mem, 'retrieve_memories'):
                try:
                    memories = mem.retrieve_memories(
                        query, limit=8, owner_user_id=owner_user_id,
                    )
                except TypeError:
                    # Legacy adapters may not accept the scope parameter.
                    # Filter their rows before any candidate can be scored or
                    # published; ownerless rows are not presumed shared.
                    memories = mem.retrieve_memories(query, limit=8)
                    memories = [
                        memory for memory in (memories or [])
                        if self._memory_owner(memory) == owner_user_id
                    ]
                else:
                    # Verify the adapter honored the requested scope. This is
                    # intentionally fail-closed for old/partial row schemas.
                    memories = [
                        memory for memory in (memories or [])
                        if self._memory_owner(memory) == owner_user_id
                    ]
                if memories:
                    for m in memories:
                        c = self._score_candidate(m, query)
                        if c:
                            candidates.append(c)

        except Exception as e:
            logger.debug(f"[MemoryIntrusion] search error: {e}")

        # Sort by score descending
        candidates.sort(key=lambda c: c.score, reverse=True)
        return candidates

    @staticmethod
    def _memory_owner(memory: Any) -> str:
        if isinstance(memory, dict):
            value = memory.get("owner_user_id", "")
        else:
            value = getattr(memory, "owner_user_id", "")
        return str(value or "").strip()

    def _score_candidate(self, memory: Any, query: str) -> Optional[MemoryCandidate]:
        """Compute the combined intrusion score for a memory candidate."""
        try:
            if isinstance(memory, dict):
                content = str(memory.get("text", ""))
                relevance = memory.get("relevance", 0.5)
                timestamp = memory.get("timestamp", time.time())
                valence = memory.get("emotional_valence", "Neutral")
                arousal = memory.get("arousal_level", "Medium")
                source_ref = memory.get("id", memory.get("memory_id", memory.get("faiss_id", "")))
                owner_user_id = memory.get("owner_user_id", "")
            else:
                content = str(getattr(memory, "content", memory))
                relevance = getattr(memory, "relevance", 0.5)
                timestamp = getattr(memory, "timestamp", time.time())
                valence = getattr(memory, "emotional_valence", 0.0)
                arousal = getattr(memory, "arousal", 0.0)
                source_ref = getattr(memory, "id", getattr(memory, "memory_id", getattr(memory, "faiss_id", "")))
                owner_user_id = getattr(memory, "owner_user_id", "")
            if len(content) < 10:
                return None

            # Estimate semantic similarity from the retrieval score if available
            similarity = float(relevance)
            if similarity < 0.1:
                return None

            if isinstance(timestamp, str):
                try:
                    mem_time = datetime.datetime.fromisoformat(timestamp).timestamp()
                except ValueError:
                    mem_time = time.time()
            else:
                mem_time = float(timestamp)
            age_secs = max(0.0, time.time() - mem_time)
            recency  = 2 ** (-age_secs / self.RECENCY_HALFLIFE)

            # Emotional salience
            if isinstance(valence, str):
                valence_score = {"positive": 1.0, "negative": 1.0}.get(valence.lower(), 0.0)
            else:
                valence_score = min(1.0, abs(float(valence)))
            if isinstance(arousal, str):
                arousal_score = {"low": 0.25, "medium": 0.55, "high": 1.0}.get(arousal.lower(), 0.0)
            else:
                arousal_score = min(1.0, abs(float(arousal)))
            emotional = (valence_score + arousal_score) / 2.0

            # Combined score
            # Retrieval relevance is the strongest evidence.  Recency and
            # affect modulate an already relevant memory rather than drowning
            # it out after a few days, which made reliable recall look weak.
            score = (
                similarity * 0.90 +
                recency    * 0.07 +
                emotional  * 0.03
            )

            # Topic extraction (simple: first 3 content words)
            words = content.split()
            topic = " ".join(w.strip(".,!?") for w in words[:3] if len(w) > 3)

            return MemoryCandidate(
                content    = content[:200],
                topic      = topic,
                similarity = round(similarity, 3),
                recency    = round(recency, 3),
                emotional  = round(emotional, 3),
                score      = round(score, 3),
                timestamp  = mem_time,
                source_ref = str(source_ref or "").strip(),
                owner_user_id = str(owner_user_id or "").strip(),
            )
        except Exception as e:
            logger.debug(f"[MemoryIntrusion] score error: {e}")
            return None

    # ── Owner-scoped queue ────────────────────────────────────────────────────

    def _intrude(self, candidate: MemoryCandidate) -> None:
        """Queue a private memory for its owner and emit redacted provenance."""

        # A user-owned recollection must not enter the shared workspace,
        # curiosity pool, or thought stream. It is consumed only while
        # assembling that same user's next response.
        if not candidate.owner_user_id:
            return

        bus = getattr(self._o, 'event_bus', None)
        if bus:
            try:
                from core.cognitive_event_bus import MEMORY_INTRUSION
                emit = getattr(bus, "emit_with_receipt", None)
                if callable(emit):
                    event, _ = emit(MEMORY_INTRUSION, {
                        "scope": "user",
                        "score": candidate.score,
                        "similarity": candidate.similarity,
                        "source_ref": candidate.source_ref,
                        "owner_user_id": candidate.owner_user_id,
                    }, source="memory_intrusion")
                    candidate.source_event_id = str(getattr(event, "event_id", "") or "")
            except Exception:
                pass

        with self._pending_lock:
            pending = self._pending_by_user.setdefault(candidate.owner_user_id, [])
            pending.append(candidate)
            self._pending_by_user[candidate.owner_user_id] = pending[-6:]

        logger.debug(
            f"[MemoryIntrusion] intruded: score={candidate.score:.2f} "
            f"topic={candidate.topic!r}"
        )

    # ── Context Builder ───────────────────────────────────────────────────────

    def _build_context_query(self) -> str:
        """
        Build a context string from current organism state
        to use as the memory search query.
        """
        parts = []

        # Top workspace items
        ws = getattr(self._o, 'workspace', None)
        if ws:
            try:
                items = ws.recent(3)
                for item in items:
                    content = getattr(item, 'content', str(item))
                    if isinstance(content, str) and len(content) > 5:
                        parts.append(content[:60])
            except Exception:
                pass

        # Current curiosity topic
        cu = getattr(self._o, 'curiosity', None)
        if cu:
            try:
                top = cu.top_topic()
                if top:
                    parts.append(top)
            except Exception:
                pass

        # Recent thought from ThoughtStream
        ts = getattr(self._o, 'thought_stream', None)
        if ts:
            try:
                recent = ts.recent(1)
                if recent:
                    parts.append(recent[-1].content[:60])
            except Exception:
                pass

        return " ".join(parts)[:300]
