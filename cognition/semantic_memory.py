"""
semantic_memory.py — PandoraBOX Semantic Memory
============================================

Two-level knowledge structure:

  SemanticMemory   — SQLite-backed concept graph with relations and weights
  CognitiveMemory  — capability map with confidence + trend tracking

Both are written by:
  - SemanticExtractor  (real-time, called from GW post-response hook)
  - SemanticConsolidator (offline, called from Dream Cycle)

Schema
------
  concepts   (id, name, strength, last_used, use_count, created_at)
  relations  (id, source_id, target_id, relation_type, weight, last_used)
  aliases    (concept_id, alias)   — populated during consolidation
  capabilities (name, confidence, trend, last_updated, sample_count)
"""

import json
import logging
import math
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# ── Schema ─────────────────────────────────────────────────────────────────────
_SCHEMA = """
CREATE TABLE IF NOT EXISTS concepts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    UNIQUE NOT NULL,
    strength    REAL    DEFAULT 0.5,
    last_used   REAL    DEFAULT 0,
    use_count   INTEGER DEFAULT 1,
    created_at  REAL    DEFAULT 0
);
CREATE TABLE IF NOT EXISTS relations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id   INTEGER NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
    target_id   INTEGER NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
    rel_type    TEXT    NOT NULL,
    weight      REAL    DEFAULT 0.5,
    last_used   REAL    DEFAULT 0,
    UNIQUE(source_id, target_id, rel_type)
);
CREATE TABLE IF NOT EXISTS aliases (
    concept_id  INTEGER NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
    alias       TEXT    NOT NULL,
    UNIQUE(concept_id, alias)
);
CREATE TABLE IF NOT EXISTS capabilities (
    name         TEXT PRIMARY KEY,
    confidence   REAL DEFAULT 0.5,
    trend        REAL DEFAULT 0.0,
    sample_count INTEGER DEFAULT 0,
    validated_sample_count INTEGER DEFAULT 0,
    last_updated REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_rel_source ON relations(source_id);
CREATE INDEX IF NOT EXISTS idx_rel_target ON relations(target_id);
CREATE INDEX IF NOT EXISTS idx_concept_name ON concepts(name);
CREATE TABLE IF NOT EXISTS concept_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    concept_id INTEGER NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
    source TEXT NOT NULL,
    role TEXT NOT NULL,
    confidence REAL DEFAULT 0.5,
    observed_at REAL NOT NULL,
    turn_id TEXT NOT NULL DEFAULT '',
    goal_signal TEXT NOT NULL DEFAULT 'topic_only',
    goal_signal_evidence TEXT NOT NULL DEFAULT '',
    user_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_observation_role ON concept_observations(role, observed_at);
"""

# Capability names that mirror the Self-Model
CAPABILITY_NAMES = [
    "conversation", "reasoning", "memory_analysis", "research",
    "creativity", "emotional_support", "code_analysis", "self_reflection",
]

# Concept pruning thresholds
PRUNE_STRENGTH_MIN  = 0.08    # concepts weaker than this get removed
PRUNE_AGE_DAYS      = 30      # concepts not used in 30 days get weakened
MERGE_SIM_THRESHOLD = 0.85    # string similarity to trigger alias merging
RELATION_DECAY      = 0.97    # per-consolidation decay on unused relations
CONCEPT_DECAY       = 0.96    # per-consolidation decay on unused concepts


@dataclass
class Concept:
    id:        int
    name:      str
    strength:  float
    use_count: int
    last_used: float


@dataclass
class Relation:
    source: str
    target: str
    rel_type: str
    weight: float


class SemanticMemory:
    """
    Persistent SQLite-backed concept graph.
    Thread-safe via connection-per-call pattern.
    """

    def __init__(self, db_path: str):
        self._path = str(db_path)
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
        logger.info(f"[SemanticMemory] Loaded — {self.concept_count()} concepts")

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self._path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self):
        with self._conn() as conn:
            conn.executescript(_SCHEMA)
            capability_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(capabilities)")
            }
            if "validated_sample_count" not in capability_columns:
                # Additive migration: retain historical proxy scores and mark
                # them unvalidated rather than deleting or relabelling them.
                conn.execute(
                    "ALTER TABLE capabilities ADD COLUMN validated_sample_count INTEGER DEFAULT 0"
                )
            observation_columns = {
                row["name"] for row in conn.execute("PRAGMA table_info(concept_observations)")
            }
            if "turn_id" not in observation_columns:
                conn.execute(
                    "ALTER TABLE concept_observations ADD COLUMN turn_id TEXT NOT NULL DEFAULT ''"
                )
            if "goal_signal" not in observation_columns:
                conn.execute(
                    "ALTER TABLE concept_observations "
                    "ADD COLUMN goal_signal TEXT NOT NULL DEFAULT 'topic_only'"
                )
            if "goal_signal_evidence" not in observation_columns:
                conn.execute(
                    "ALTER TABLE concept_observations "
                    "ADD COLUMN goal_signal_evidence TEXT NOT NULL DEFAULT ''"
                )
            if "user_id" not in observation_columns:
                # Legacy evidence remains ownerless; never infer an owner from
                # whichever user happens to be active after a restart.
                conn.execute(
                    "ALTER TABLE concept_observations ADD COLUMN user_id TEXT NOT NULL DEFAULT ''"
                )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_observation_owner_role "
                "ON concept_observations(user_id, role, observed_at)"
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_observation_turn_concept "
                "ON concept_observations(concept_id, role, turn_id) WHERE turn_id <> ''"
            )
            # Seed capabilities if empty
            cur = conn.execute("SELECT COUNT(*) FROM capabilities")
            if cur.fetchone()[0] == 0:
                now = time.time()
                conn.executemany(
                    "INSERT OR IGNORE INTO capabilities (name, confidence, trend, last_updated) VALUES (?,0.5,0.0,?)",
                    [(n, now) for n in CAPABILITY_NAMES]
                )

    # ── Concepts ────────────────────────────────────────────────────────────

    def upsert_concept(self, name: str, strength_boost: float = 0.05) -> int:
        """Add or reinforce a concept. Returns concept id."""
        name = name.lower().strip()[:80]
        if not name: return -1
        now = time.time()
        with self._conn() as conn:
            conn.execute("""
                INSERT INTO concepts (name, strength, last_used, use_count, created_at)
                VALUES (?, ?, ?, 1, ?)
                ON CONFLICT(name) DO UPDATE SET
                    strength  = MIN(1.0, strength + ?),
                    last_used = ?,
                    use_count = use_count + 1
            """, (name, 0.5 + strength_boost, now, now, strength_boost, now))
            row = conn.execute("SELECT id FROM concepts WHERE name=?", (name,)).fetchone()
            return row[0] if row else -1

    def record_observation(self, name: str, source: str = "unknown",
                           role: str = "context", confidence: float = 0.5,
                           turn_id: str = "", goal_signal: str = "topic_only",
                           goal_signal_evidence: str = "", user_id: str = "") -> bool:
        """Persist provenance separately from the shared concept graph.

        True is returned only after the observation transaction commits.
        """
        concept_id = self.upsert_concept(name, strength_boost=0.0)
        if concept_id < 0:
            return
        try:
            confidence = max(0.0, min(1.0, float(confidence)))
        except (TypeError, ValueError):
            confidence = 0.5
        goal_signal = str(goal_signal or "topic_only").strip().casefold()
        if goal_signal not in {"continuing_commitment", "topic_only", "none"}:
            goal_signal = "none"
        goal_signal_evidence = " ".join(
            str(goal_signal_evidence or "").split()
        )[:500]
        owner_user_id = " ".join(str(user_id or "").split())[:160]
        if goal_signal == "continuing_commitment" and not goal_signal_evidence:
            goal_signal = "topic_only"
        with self._conn() as conn:
            conn.execute(
                """INSERT INTO concept_observations
                   (concept_id, source, role, confidence, observed_at, turn_id,
                    goal_signal, goal_signal_evidence, user_id)
                   VALUES (?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(concept_id, role, turn_id) WHERE turn_id <> ''
                   DO UPDATE SET confidence=MAX(confidence, excluded.confidence),
                                 observed_at=MAX(observed_at, excluded.observed_at),
                                 source=excluded.source,
                                 user_id=CASE WHEN user_id='' THEN excluded.user_id ELSE user_id END,
                                 goal_signal=CASE
                                   WHEN goal_signal='continuing_commitment'
                                     AND goal_signal_evidence<>'' THEN goal_signal
                                   ELSE excluded.goal_signal END,
                                 goal_signal_evidence=CASE
                                   WHEN goal_signal='continuing_commitment'
                                     AND goal_signal_evidence<>'' THEN goal_signal_evidence
                                   ELSE excluded.goal_signal_evidence END""",
                (concept_id, str(source)[:80], str(role)[:40], confidence,
                 time.time(), str(turn_id or "").strip()[:160], goal_signal,
                  goal_signal_evidence if goal_signal == "continuing_commitment" else "",
                  owner_user_id),
            )
        return True

    def recent_user_topic_evidence(self, limit: int = 15, min_strength: float = 0.5,
                                   min_observations: int = 2,
                                   user_id: str = "") -> List[Dict[str, object]]:
        """Return repeated user concepts with distinct, attributable source turns.

        Only explicit continuing-commitment signals qualify. Merely discussing a
        topic is retained as semantic memory but is not evidence of a durable goal.
        """
        owner_user_id = " ".join(str(user_id or "").split())[:160]
        if not owner_user_id:
            return []
        with self._conn() as conn:
            rows = conn.execute(
                """SELECT c.id AS concept_id, c.name, MAX(o.observed_at) AS observed_at,
                          MAX(o.confidence) AS confidence, c.strength,
                          COUNT(DISTINCT o.turn_id) AS turn_count
                   FROM concept_observations o JOIN concepts c ON c.id = o.concept_id
                    WHERE o.role = 'user_topic' AND o.user_id = ?
                      AND c.strength >= ? AND o.turn_id <> ''
                     AND o.goal_signal='continuing_commitment'
                     AND o.goal_signal_evidence <> ''
                   GROUP BY c.id
                   HAVING COUNT(DISTINCT o.turn_id) >= ?
                   ORDER BY MAX(o.confidence) DESC, MAX(o.observed_at) DESC, c.strength DESC
                    LIMIT ?""", (owner_user_id, min_strength, max(1, int(min_observations)), limit)
            ).fetchall()
        evidence = []
        for row in rows:
            with self._conn() as conn:
                turns = conn.execute(
                    """SELECT turn_id FROM concept_observations
                       WHERE concept_id=? AND role='user_topic' AND user_id=? AND turn_id <> ''
                         AND goal_signal='continuing_commitment'
                         AND goal_signal_evidence <> ''
                       GROUP BY turn_id ORDER BY MAX(observed_at), MIN(id)""",
                    (row["concept_id"], owner_user_id),
                ).fetchall()
            evidence.append({
                "topic": row["name"],
                "concept_id": int(row["concept_id"]),
                "observed_at": float(row["observed_at"] or 0),
                "confidence": float(row["confidence"] or 0),
                "strength": float(row["strength"] or 0),
                "turn_count": int(row["turn_count"] or 0),
                "turn_ids": [item["turn_id"] for item in turns],
                "user_id": owner_user_id,
            })
        return evidence

    def recent_user_topics(self, limit: int = 15, min_strength: float = 0.5,
                           min_observations: int = 2, user_id: str = "") -> List[str]:
        """Return repeated concepts grounded in human-authored turns.

        A one-off utterance can guide an immediate response, but is insufficient
        evidence for promoting a persistent autonomous goal.
        """
        return [item["topic"] for item in self.recent_user_topic_evidence(
            limit=limit, min_strength=min_strength,
            min_observations=min_observations, user_id=user_id,
        )]

    def upsert_relation(self, source: str, target: str, rel_type: str,
                        weight_boost: float = 0.05) -> bool:
        """Add or reinforce a directed relation between two concepts."""
        now = time.time()
        sid = self.upsert_concept(source)
        tid = self.upsert_concept(target)
        if sid < 0 or tid < 0 or sid == tid:
            return False
        with self._conn() as conn:
            conn.execute("""
                INSERT INTO relations (source_id, target_id, rel_type, weight, last_used)
                VALUES (?,?,?,?,?)
                ON CONFLICT(source_id, target_id, rel_type) DO UPDATE SET
                    weight    = MIN(1.0, weight + ?),
                    last_used = ?
            """, (sid, tid, rel_type, 0.4 + weight_boost, now, weight_boost, now))
        return True

    def get_related(self, concept: str, limit: int = 10) -> List[Relation]:
        """Return concepts related to the given concept."""
        concept = concept.lower().strip()
        with self._conn() as conn:
            rows = conn.execute("""
                SELECT c1.name as src, c2.name as tgt, r.rel_type, r.weight
                FROM relations r
                JOIN concepts c1 ON r.source_id = c1.id
                JOIN concepts c2 ON r.target_id = c2.id
                WHERE c1.name = ? OR c2.name = ?
                ORDER BY r.weight DESC LIMIT ?
            """, (concept, concept, limit)).fetchall()
        return [Relation(r["src"], r["tgt"], r["rel_type"], r["weight"]) for r in rows]

    def top_concepts(self, n: int = 20) -> List[Concept]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT id, name, strength, use_count, last_used FROM concepts "
                "ORDER BY strength DESC LIMIT ?", (n,)).fetchall()
        return [Concept(r["id"], r["name"], r["strength"], r["use_count"], r["last_used"]) for r in rows]

    def concept_count(self) -> int:
        with self._conn() as conn:
            return conn.execute("SELECT COUNT(*) FROM concepts").fetchone()[0]

    def relation_count(self) -> int:
        with self._conn() as conn:
            return conn.execute("SELECT COUNT(*) FROM relations").fetchone()[0]

    # ── Capabilities ────────────────────────────────────────────────────────

    def update_capability(self, name: str, new_confidence: float):
        """EMA update of a capability confidence score and trend."""
        now = time.time()
        with self._conn() as conn:
            row = conn.execute(
                "SELECT confidence, trend, sample_count FROM capabilities WHERE name=?", (name,)
            ).fetchone()
            if row:
                old_conf  = row["confidence"]
                old_trend = row["trend"]
                samples   = row["sample_count"]
                alpha     = max(0.1, 1.0 / (samples + 1))  # shrinking alpha
                new_conf  = old_conf + alpha * (new_confidence - old_conf)
                new_trend = 0.8 * old_trend + 0.2 * (new_confidence - old_conf)
                conn.execute("""
                    UPDATE capabilities
                    SET confidence=?, trend=?, sample_count=sample_count+1, last_updated=?
                    WHERE name=?
                """, (new_conf, new_trend, now, name))
            else:
                conn.execute("""
                    INSERT INTO capabilities (name, confidence, trend, sample_count, last_updated)
                    VALUES (?,?,0.0,1,?)
                """, (name, new_confidence, now))

    def get_capabilities(self) -> Dict[str, Dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT name, confidence, trend, sample_count, validated_sample_count FROM capabilities"
            ).fetchall()
        return {
            r["name"]: {
                "confidence":   round(r["confidence"], 3),
                "trend":        round(r["trend"], 4),
                "sample_count": r["sample_count"],
                "validated_sample_count": r["validated_sample_count"],
                "measurement_status": "measured" if r["validated_sample_count"] > 0 else "unmeasured_legacy_or_proxy_updates",
            }
            for r in rows
        }

    # ── Summary (for dashboard / bridge) ────────────────────────────────────

    def summary(self) -> Dict:
        caps = self.get_capabilities()
        top  = self.top_concepts(8)
        return {
            "concepts":      self.concept_count(),
            "relations":     self.relation_count(),
            "top_concepts":  [c.name for c in top],
            "capabilities":  {k: round(v["confidence"], 2) for k, v in caps.items()},
            "capability_measurement_status": {
                k: v["measurement_status"] for k, v in caps.items()
            },
        }

    # ── Pruning (called by consolidator) ────────────────────────────────────

    def apply_decay(self):
        """Decay unused concepts/relations. Called during Dream Cycle."""
        now  = time.time()
        age_threshold = now - PRUNE_AGE_DAYS * 86400
        with self._conn() as conn:
            # Decay concepts not used recently
            conn.execute("""
                UPDATE concepts SET strength = strength * ?
                WHERE last_used < ?
            """, (CONCEPT_DECAY, age_threshold))
            # Decay all relation weights slightly each cycle
            conn.execute("UPDATE relations SET weight = weight * ?", (RELATION_DECAY,))
            # Prune very weak concepts (cascade deletes their relations + aliases)
            conn.execute("DELETE FROM concepts WHERE strength < ?", (PRUNE_STRENGTH_MIN,))
            # Prune dead relations
            conn.execute("DELETE FROM relations WHERE weight < 0.05")
        logger.debug("[SemanticMemory] Decay applied")

    def merge_aliases(self, alias: str, canonical: str):
        """Merge 'alias' concept into 'canonical' — called during consolidation."""
        with self._conn() as conn:
            alias_row = conn.execute(
                "SELECT id FROM concepts WHERE name=?", (alias,)).fetchone()
            canon_row = conn.execute(
                "SELECT id FROM concepts WHERE name=?", (canonical,)).fetchone()
            if not alias_row or not canon_row:
                return
            aid, cid = alias_row["id"], canon_row["id"]
            # Redirect all relations from alias to canonical
            conn.execute(
                "UPDATE OR IGNORE relations SET source_id=? WHERE source_id=?", (cid, aid))
            conn.execute(
                "UPDATE OR IGNORE relations SET target_id=? WHERE target_id=?", (cid, aid))
            # Record alias
            conn.execute(
                "INSERT OR IGNORE INTO aliases (concept_id, alias) VALUES (?,?)", (cid, alias))
            # Merge strength
            conn.execute("""
                UPDATE concepts SET
                    strength  = MIN(1.0, strength + (SELECT strength FROM concepts WHERE id=?)),
                    use_count = use_count + (SELECT use_count FROM concepts WHERE id=?)
                WHERE id=?
            """, (aid, aid, cid))
            conn.execute("DELETE FROM concepts WHERE id=?", (aid,))
        logger.debug(f"[SemanticMemory] Merged '{alias}' → '{canonical}'")
