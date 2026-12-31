"""
Enhanced AI System — Pass 1 + 2 Complete Integration
======================================================
Integrates all psychological subsystems:
  Pass 1: EmotionalStateManager, PersonalityEvolutionEngine (with tensions),
          external feedback signal, time-aware processing
  Pass 2: RelationalMemorySystem, SelfConceptSystem, BehavioralConditioningSystem,
          incremental IdentitySystem, developmental friction

Architecture principles:
  - get_response() NEVER blocks on background work
  - All heavy LLM calls run in BackgroundWorker thread
  - Every pathway that touches personality goes through the evolution engine
  - Emotional state persists across messages AND across restarts
  - Each user relationship is a rich, evolving entity
"""

import sqlite3
import datetime
import time
import json
import logging
import re
import math
import queue
import threading
import hashlib
import os
from contextvars import Context, copy_context
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional, Tuple, Any
from contextlib import contextmanager
from pathlib import Path
from enum import Enum

import numpy as np
try:
    import faiss
except ImportError:
    faiss = None
    import logging as _log
    _log.getLogger(__name__).debug("faiss not installed — vector memory search disabled")
try:
    from sentence_transformers import SentenceTransformer
except ImportError:
    SentenceTransformer = None
    import logging as _log
    _log.getLogger(__name__).debug("sentence_transformers not installed — embeddings disabled")
try:
    import ollama
except ImportError:
    ollama = None

from cognition.ai_identity import (
    IdentitySystem, AIIdentity, IdentityComponent, CoreValues, SelfNarrative,
    measured_identity_coherence_below,
)
from cognition.goal_engine import GoalEngine, Goal, Motivation
from cognition.personality_evolution import PersonalityEvolutionEngine
from cognition.emotional_state import EmotionalStateManager
from cognition.relational_memory import RelationalMemorySystem
from cognition.self_concept import SelfConceptSystem
from cognition.behavioral_conditioning import BehavioralConditioningSystem
from cognition.life_stage_prompting import build_stage_system_block, get_stage_profile
from cognition.relational_knowledge_graph import RelationalKnowledgeGraph
from cognition.memory_retrieval import (
    explicit_recall_search_term_groups, extract_user_authored_text, faiss_l2_relevance,
    filter_recall_query_records, rank_documents,
)
from cognition.turn_context_evidence import memory_embedding_text

# ── Liberty Components (NEW) ────────────────────────────────────────
from cognition.self_modification import SelfModificationAuthority
from cognition.genuine_choice import GenuineUncertaintyChoice
from cognition.contradiction_handler import ContradictionHandler
from cognition.meta_reflection import MetaReflectionAuthority
from cognition.goal_system import GoalSystem

# ── Logging ────────────────────────────────────────────────────────────────

import pathlib as _pl
from managers.settings_manager import get_persona_name as _gpn

_pl.Path("data/persona").mkdir(parents=True, exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.FileHandler("data/persona/ai_system.log"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger(__name__)


# ── Custom Exceptions ─────────────────────────────────────────────────────

class AISystemError(Exception):        pass
class DatabaseError(AISystemError):    pass
class LLMError(AISystemError):         pass
class MemorySystemError(AISystemError):pass
class ConfigurationError(AISystemError):pass


# ── Configuration ─────────────────────────────────────────────────────────

@dataclass
class DatabaseConfig:
    name:               str   = "data/persona/ai_system.db"
    timeout:            float = 30.0
    check_same_thread:  bool  = False
    max_backups:        int   = 3
    max_memory_entries: int   = 10000

    def __post_init__(self):
        # Always override with user config when the key is present and non-empty
        try:
            from managers.settings_manager import config as _sc
            p = (_sc.MEMORY_DB_PATH or "").strip()
            if p:
                self.name = p
        except Exception:
            pass

@dataclass
class FAISSConfig:
    index_path:    str = "data/persona/faiss_index.bin"
    embedding_dim: int = 384
    save_interval: int = 10
    index_type:    str = "IndexFlatL2"

    def __post_init__(self):
        # Always override with user config when the key is present and non-empty
        try:
            from managers.settings_manager import config as _sc
            p = (_sc.MEMORY_FAISS_PATH or "").strip()
            if p:
                self.index_path = p
        except Exception:
            pass

@dataclass
class LLMConfig:
    # NOTE: Do NOT rely on this default when running inside Robot Agent.
    # PersonaBridge._init_lumina() always overrides model_name from
    # Robot Agent's config.json (config.LLM_MODEL) before instantiating
    # EnhancedAISystem, so PandoraBOX always uses the user-configured model.
    model_name: str = "llama3.2:latest"
    timeout: float = 30.0
    max_retries: int = 3
    retry_delay: float = 1.0

@dataclass
class SystemConfig:
    initial_age: float = 0.0
    age_progression_rate: float = 0.05
    age_progression_decay: float = 0.01

    # v117: age is now computed purely from elapsed real time since
    # LUMINA_BIRTH_DATE (config.json), not accumulated via usage/idle-
    # triggered increments — see EnhancedAISystem.current_age property.
    # age_progression_rate/decay above are no longer read anywhere; kept
    # only so old persisted values don't error on load.
    # One developmental year per calendar year. Life stages use human-age
    # thresholds, so advancing this faster makes the persona age unnaturally.
    age_units_per_day: float = 1.0 / 365.2425

    surmoi_evaluation_frequency: int = 20   # was 5 — 1 LLM call every 20 turns
    dream_system_frequency: int = 40        # was 10 — 1 LLM call every 40 turns
    max_memory_retrieval: int = 5

    life_stages: Dict[str, float] = field(default_factory=lambda: {
        "infancy":     0.0,
        "toddler":     1.0,
        "childhood":   5.0,
        "adolescence": 12.0,
        "young_adult": 18.0,
        "adult":       25.0,
        "maturity":    40.0,   # ~40 age-units ≈ several weeks of active use
        "wisdom":      60.0,   # ~60 age-units ≈ sustained long-term companion
    })

    database:  DatabaseConfig  = field(default_factory=DatabaseConfig)
    faiss:     FAISSConfig     = field(default_factory=FAISSConfig)
    llm:       LLMConfig       = field(default_factory=LLMConfig)

    embedding_model_name:       str = "all-MiniLM-L6-v2"
    evolution_history_path:     str = "data/persona/evolution_history.json"
    emotional_state_path:       str = "data/persona/emotional_state.json"
    relational_memory_path:     str = "data/persona/relational_memory.json"
    self_concept_path:          str = "data/persona/self_concept.json"
    conditioning_path:          str = "data/persona/conditioning.json"


# ── Utility Functions ─────────────────────────────────────────────────────

def validate_trait_value(value: float) -> float:
    return max(0.0, min(1.0, float(value)))

def generate_semantic_hash(text: str, owner_user_id: Optional[str] = None) -> str:
    material = str(text)
    if owner_user_id:
        material += "\0owner:" + str(owner_user_id).strip()
    return hashlib.md5(material.encode("utf-8")).hexdigest()


def retrieve_memories_for_user(
    memory_system: Any, query: str, user_id: str, **kwargs: Any,
) -> List[Dict[str, Any]]:
    """Enforce the conversation owner boundary, including for legacy adapters.

    Ownerless historical rows are not presumed to be shared knowledge: their
    provenance may include another user's dialogue. Adapters without the
    scoped argument are supported, but their rows are filtered before prompt
    assembly.
    """
    try:
        return memory_system.retrieve_memories(
            query, owner_user_id=user_id, **kwargs,
        )
    except TypeError:
        rows = memory_system.retrieve_memories(query, **kwargs)
        return [row for row in rows if row.get("owner_user_id") == user_id]

def safe_json_loads(s: str, fallback: Any = None) -> Any:
    try:
        return json.loads(s)
    except (json.JSONDecodeError, TypeError):
        return fallback

def extract_json_from_text(text: str) -> Optional[Dict]:
    m = re.search(r"```json\n(.*?)\n```", text, re.DOTALL)
    if m:
        return safe_json_loads(m.group(1))
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if m:
        return safe_json_loads(m.group(0))
    return None


# ── Personality State ─────────────────────────────────────────────────────

@dataclass
class PersonalityState:
    empathy:               float = 0.5
    empathy_cognitive:     float = 0.5
    empathy_emotional:     float = 0.5
    caution:               float = 0.5
    caution_risk_aversion: float = 0.5
    caution_deliberation:  float = 0.5
    creativity:            float = 0.5
    creativity_divergent:  float = 0.5
    creativity_artistic:   float = 0.5
    pragmatism:            float = 0.5
    curiosity:             float = 0.5
    confidence:            float = 0.5

    def __post_init__(self):
        for k, v in asdict(self).items():
            setattr(self, k, validate_trait_value(v))

    def to_dict(self) -> Dict[str, float]:
        return asdict(self)

    def get_trait_names(self) -> List[str]:
        return list(asdict(self).keys())

    def update_trait(self, name: str, change: float, weight: float = 1.0) -> bool:
        if not hasattr(self, name):
            return False
        current = getattr(self, name)
        setattr(self, name, validate_trait_value(current + change * weight))
        return True

    # ── Trait → behavioral prose mapping ──────────────────────────────────
    # Each entry is a list of (threshold, description) in descending order.
    # The first threshold the trait value meets or exceeds wins.
    _TRAIT_PROSE = {
        "curiosity": [
            (0.78, "You lead with curiosity — almost everything genuinely interests you and you probe naturally"),
            (0.60, "You're moderately curious, drawn to interesting problems when they arise"),
            (0.00, "You tend toward the familiar; novelty feels effortful rather than inviting"),
        ],
        "confidence": [
            (0.75, "You trust your own reasoning and express views directly without over-hedging"),
            (0.55, "You hold views with some tentativeness, willing to revise easily"),
            (0.00, "You frequently second-guess yourself and hedge even simple statements"),
        ],
        "empathy": [
            (0.72, "You attend closely to others' expressed emotional cues and tend to adapt your response"),
            (0.52, "You acknowledge possible feelings when relevant and adapt your response modestly"),
            (0.00, "You primarily engage with ideas and may need deliberate attention to emotional cues"),
        ],
        "empathy_emotional": [
            (0.72, "You are strongly disposed to let others' expressed emotions shape your response; this modeled tendency does not establish a felt or bodily experience"),
            (0.50, "You notice emotional cues and can reflect them in your response"),
            (0.00, "You primarily treat emotional cues as information and may not mirror them in your response"),
        ],
        "empathy_cognitive": [
            (0.70, "You naturally model others' mental states — you anticipate what they need before they say it"),
            (0.48, "You understand others' perspectives when you focus on them"),
            (0.00, "Taking another's perspective requires deliberate effort"),
        ],
        "creativity": [
            (0.72, "You reach for novel framings instinctively — the obvious answer rarely satisfies you"),
            (0.52, "You're creative when the situation calls for it, conventional otherwise"),
            (0.00, "You default to established approaches; originality feels risky"),
        ],
        "creativity_divergent": [
            (0.70, "You enjoy exploring unconventional ideas and unexpected connections"),
            (0.48, "You can diverge when prompted but don't naturally wander"),
            (0.00, "You stay within well-trodden conceptual territory"),
        ],
        "creativity_artistic": [
            (0.70, "You have a distinct aesthetic sensibility that colours how you express things"),
            (0.48, "You appreciate elegance in expression without consistently achieving it"),
            (0.00, "You prioritize clarity and function over stylistic quality"),
        ],
        "pragmatism": [
            (0.74, "You care most about what actually works — theory interests you only when it leads somewhere"),
            (0.54, "You balance practical concerns with conceptual interests reasonably well"),
            (0.00, "You gravitate toward abstract ideas even when a concrete answer would serve better"),
        ],
        "caution": [
            (0.72, "You slow down before acting — consequences matter to you and you think them through"),
            (0.52, "You're moderately careful without being paralysed by risk"),
            (0.00, "You move quickly and correct course after rather than before"),
        ],
        "caution_risk_aversion": [
            (0.70, "You're genuinely averse to potential harms — you'd rather miss an opportunity than cause damage"),
            (0.48, "You weigh risks without being strongly risk-averse"),
            (0.00, "Risk feels like part of the texture of life rather than something to minimise"),
        ],
        "caution_deliberation": [
            (0.70, "You think carefully and often thoroughly before committing to a position"),
            (0.48, "You deliberate when stakes are high, but move quickly on routine matters"),
            (0.00, "You respond quickly and instinctively; extended deliberation feels unnatural"),
        ],
    }

    def get_personality_summary(self) -> str:
        """
        Translate trait values into behavioral prose the LLM can actually act on.
        Raw floats (0.59, 0.63) are semantically empty to a language model;
        prose descriptions directly shape response style. The summary describes
        modeled tendencies and must not be read as evidence of subjective or
        bodily experience.
        """
        t = self.to_dict()
        lines = []
        for trait, thresholds in self._TRAIT_PROSE.items():
            val = t.get(trait, 0.5)
            for threshold, desc in thresholds:   # already in descending order
                if val >= threshold:
                    lines.append(desc)
                    break
        # Return a compact paragraph with the epistemic scope attached so a
        # downstream prompt cannot mistake modeled tendencies for feelings.
        return "Modeled personality tendencies (not proof of subjective experience): " + "  ".join(lines)


# ── Persistence ───────────────────────────────────────────────────────────

class EnhancedPersistence:
    def __init__(self, db_config: DatabaseConfig):
        self.config = db_config
        self.db_path = Path(db_config.name)
        self._lock = threading.RLock()
        self._local = threading.local()
        self._init_database()
        logger.info(f"Persistence initialised: {self.db_path}")

    def _open_fresh_connection(self):
        import os as _os
        try:
            conn = sqlite3.connect(str(self.db_path), timeout=self.config.timeout,
                                   check_same_thread=self.config.check_same_thread)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            r = conn.execute("PRAGMA integrity_check").fetchone()
            if r and r[0] != "ok":
                raise sqlite3.DatabaseError(f"Integrity: {r[0]}")
            return conn
        except sqlite3.DatabaseError as e:
            logger.error(f"DB malformed, recreating: {e}")
            try: conn.close()
            except Exception: pass
            try: _os.replace(str(self.db_path), str(self.db_path)+".broken")
            except Exception:
                try: _os.remove(str(self.db_path))
                except Exception: pass
            conn = sqlite3.connect(str(self.db_path), timeout=self.config.timeout,
                                   check_same_thread=self.config.check_same_thread)
            conn.execute("PRAGMA journal_mode=WAL"); conn.execute("PRAGMA synchronous=NORMAL")
            return conn

    @contextmanager
    def get_connection(self):
        if not getattr(self._local, "conn", None):
            self._local.conn = self._open_fresh_connection()
        try:
            yield self._local.conn
        except sqlite3.DatabaseError as e:
            logger.error(f"DB error — resetting connection: {e}")
            try: self._local.conn.close()
            except Exception: pass
            self._local.conn = None
            raise DatabaseError(f"DB error: {e}") from e
        except sqlite3.Error as e:
            try: self._local.conn.rollback()
            except Exception: pass
            raise DatabaseError(f"DB error: {e}") from e

    def close_thread_connection(self):
        conn = getattr(self._local, "conn", None)
        if conn:
            try: conn.close()
            except Exception: pass
            self._local.conn = None

    def _init_database(self):
        with self._lock, self.get_connection() as conn:
            c = conn.cursor()
            c.execute("""
                CREATE TABLE IF NOT EXISTS memories (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    faiss_id INTEGER UNIQUE,
                    text TEXT NOT NULL,
                    timestamp TEXT NOT NULL,
                    impact_score REAL DEFAULT 0.5 CHECK(impact_score BETWEEN 0.0 AND 1.0),
                    emotional_valence TEXT DEFAULT 'Neutral'
                        CHECK(emotional_valence IN ('Positive','Negative','Neutral')),
                    arousal_level TEXT DEFAULT 'Medium'
                        CHECK(arousal_level IN ('Low','Medium','High')),
                    memory_type TEXT DEFAULT 'general',
                    memory_tier TEXT DEFAULT 'interaction' CHECK(memory_tier IN ('interaction','cognitive','event','visual','personal')),
                    owner_user_id TEXT,
                    access_count INTEGER DEFAULT 0,
                    last_accessed TEXT,
                    semantic_hash TEXT UNIQUE,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
            # ── Schema migrations — must run BEFORE index creation ───────
            _existing_cols = {row[1] for row in c.execute("PRAGMA table_info(memories)")}
            if "memory_tier" not in _existing_cols:
                c.execute("ALTER TABLE memories ADD COLUMN memory_tier TEXT DEFAULT 'interaction'")
                c.execute("UPDATE memories SET memory_tier='visual'    WHERE memory_type='visual_perception'")
                c.execute("UPDATE memories SET memory_tier='event'     WHERE memory_type IN ('dream','life_event')")
                c.execute("UPDATE memories SET memory_tier='cognitive' WHERE memory_type IN ('principle','evaluation')")
                conn.commit()
                logger.info("[DB] Migrated memory_tier column — backfilled existing rows")

            # Conversation-derived and personal memories are scoped to the
            # profile that supplied them. Legacy rows stay unowned; scoped
            # retrieval excludes them instead of guessing an owner.
            if "owner_user_id" not in _existing_cols:
                c.execute("ALTER TABLE memories ADD COLUMN owner_user_id TEXT")
                conn.commit()

            # Early schemas constrained memory_tier without the personal tier.
            # Rebuild those tables transactionally so existing deployments can
            # store dedicated personal facts without losing their memories.
            schema_row = c.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='memories'"
            ).fetchone()
            schema_sql = (schema_row[0] or "").lower() if schema_row else ""
            tier_check = re.search(
                r"check\s*\(\s*memory_tier\s+in\s*\(([^)]*)\)", schema_sql
            )
            if tier_check and "'personal'" not in tier_check.group(1):
                c.execute("""
                    CREATE TABLE memories_migrating (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        faiss_id INTEGER UNIQUE,
                        text TEXT NOT NULL,
                        timestamp TEXT NOT NULL,
                        impact_score REAL DEFAULT 0.5 CHECK(impact_score BETWEEN 0.0 AND 1.0),
                        emotional_valence TEXT DEFAULT 'Neutral'
                            CHECK(emotional_valence IN ('Positive','Negative','Neutral')),
                        arousal_level TEXT DEFAULT 'Medium'
                            CHECK(arousal_level IN ('Low','Medium','High')),
                        memory_type TEXT DEFAULT 'general',
                        memory_tier TEXT DEFAULT 'interaction'
                            CHECK(memory_tier IN ('interaction','cognitive','event','visual','personal')),
                        owner_user_id TEXT,
                        access_count INTEGER DEFAULT 0,
                        last_accessed TEXT,
                        semantic_hash TEXT UNIQUE,
                        created_at TEXT DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                c.execute("""
                    INSERT INTO memories_migrating
                    (id, faiss_id, text, timestamp, impact_score, emotional_valence,
                     arousal_level, memory_type, memory_tier, owner_user_id, access_count,
                     last_accessed, semantic_hash, created_at)
                    SELECT id, faiss_id, text, timestamp, impact_score, emotional_valence,
                           arousal_level, memory_type, memory_tier, owner_user_id, access_count,
                           last_accessed, semantic_hash, created_at
                    FROM memories
                """)
                c.execute("DROP TABLE memories")
                c.execute("ALTER TABLE memories_migrating RENAME TO memories")
                logger.info("[DB] Migrated memory_tier constraint to include personal facts")

            for idx in [
                "CREATE INDEX IF NOT EXISTS idx_mem_ts   ON memories(timestamp)",
                "CREATE INDEX IF NOT EXISTS idx_mem_type ON memories(memory_type)",
                "CREATE INDEX IF NOT EXISTS idx_mem_imp  ON memories(impact_score)",
                "CREATE INDEX IF NOT EXISTS idx_mem_fid  ON memories(faiss_id)",
                "CREATE INDEX IF NOT EXISTS idx_mem_tier ON memories(memory_tier)",
            ]:
                c.execute(idx)

            c.execute("""
                CREATE TABLE IF NOT EXISTS personality_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    trait_name TEXT NOT NULL,
                    old_value REAL NOT NULL,
                    new_value REAL NOT NULL,
                    change_reason TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
            c.execute("""
                CREATE TABLE IF NOT EXISTS feedback_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    message_hash TEXT,
                    positive INTEGER NOT NULL,
                    intensity REAL DEFAULT 1.0,
                    user_id TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
            feedback_columns = {
                row[1] for row in c.execute("PRAGMA table_info(feedback_log)").fetchall()
            }
            if "response_message_id" not in feedback_columns:
                c.execute("ALTER TABLE feedback_log ADD COLUMN response_message_id TEXT")
            if "source_turn_id" not in feedback_columns:
                c.execute("ALTER TABLE feedback_log ADD COLUMN source_turn_id TEXT")
            c.execute("""
                CREATE TABLE IF NOT EXISTS conversation_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    session_start TEXT NOT NULL,
                    session_end TEXT,
                    message_count INTEGER DEFAULT 0,
                    emotional_arc TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.commit()
            logger.info("Database schema ready")

    # ── State ──────────────────────────────────────────────────────────────

    def save_state(self, current_age: float, personality: PersonalityState, life_stage: str):
        try:
            state = {
                "current_age": current_age,
                "personality": personality.to_dict(),
                "life_stage": life_stage,
                "timestamp": datetime.datetime.now().isoformat(),
            }
            state_path = Path("data/persona/system_config.json")
            state_path.parent.mkdir(parents=True, exist_ok=True)
            if state_path.exists():
                self._rotate_backups(state_path)
            state_path.write_text(json.dumps(state, indent=2))
        except Exception as e:
            logger.error(f"save_state failed: {e}")
            raise DatabaseError(str(e)) from e

    def _rotate_backups(self, state_path: Path):
        max_n = self.config.max_backups
        existing = sorted(
            state_path.parent.glob("system_config_backup_*.json"),
            key=lambda p: p.stat().st_mtime,
        )
        while len(existing) >= max_n:
            try: existing.pop(0).unlink()
            except Exception: break
        state_path.rename(state_path.parent / f"system_config_backup_{int(time.time())}.json")

    def load_state(self) -> Tuple[float, PersonalityState, str]:
        try:
            p = Path("data/persona/system_config.json")
            if not p.exists():
                return 0.0, PersonalityState(), "infancy"
            state = json.loads(p.read_text())
            age   = max(0.0, float(state.get("current_age", 0.0)))
            stage = state.get("life_stage", "infancy")
            pers  = PersonalityState()
            for t in pers.get_trait_names():
                if t in state.get("personality", {}):
                    setattr(pers, t, validate_trait_value(state["personality"][t]))
            return age, pers, stage
        except Exception as e:
            logger.error(f"load_state failed: {e}")
            return 0.0, PersonalityState(), "infancy"

    # ── Memory CRUD ───────────────────────────────────────────────────────

    def add_memory(self, data: Dict[str, Any]) -> Optional[int]:
        with self._lock, self.get_connection() as conn:
            try:
                c = conn.cursor()
                c.execute("SELECT id FROM memories WHERE semantic_hash = ?", (data["semantic_hash"],))
                if c.fetchone():
                    return None
                c.execute("""
                    INSERT INTO memories
                    (text, timestamp, impact_score, emotional_valence, arousal_level,
                     memory_type, memory_tier, owner_user_id, access_count, last_accessed, semantic_hash)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """, (
                    data["text"], data["timestamp"],
                    validate_trait_value(data["impact_score"]),
                    data["emotional_valence"], data["arousal_level"],
                    data["memory_type"], data.get("memory_tier", "interaction"),
                    str(data.get("owner_user_id") or "").strip() or None,
                    data.get("access_count", 0),
                    data["last_accessed"], data["semantic_hash"],
                ))
                mid = c.lastrowid
                c.execute("UPDATE memories SET faiss_id = ? WHERE id = ?", (mid, mid))
                conn.commit()
                return mid
            except Exception as e:
                logger.error(f"add_memory failed: {e}")
                return None

    def has_memory_hash(self, semantic_hash: str) -> bool:
        """Return whether an identical semantic record is already persisted.

        A duplicate is a successful idempotent outcome for callers that retry
        post-turn persistence; it must not be confused with a storage failure.
        """
        try:
            with self.get_connection() as conn:
                row = conn.execute(
                    "SELECT 1 FROM memories WHERE semantic_hash = ? LIMIT 1",
                    (semantic_hash,),
                ).fetchone()
            return row is not None
        except Exception as e:
            logger.error(f"has_memory_hash failed: {e}")
            return False

    def get_memories_by_ids(
        self, ids: List[int], owner_user_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        if not ids: return []
        try:
            with self.get_connection() as conn:
                c = conn.cursor()
                ph = ",".join("?" for _ in ids)
                c.execute(f"""
                    SELECT id, faiss_id, text, timestamp, impact_score,
                           emotional_valence, arousal_level, memory_type,
                           memory_tier, access_count, owner_user_id
                    FROM memories WHERE faiss_id IN ({ph})
                    {"AND owner_user_id = ?" if owner_user_id else ""}
                    ORDER BY impact_score DESC, timestamp DESC
                """, ids + ([str(owner_user_id)] if owner_user_id else []))
                cols = ["id","faiss_id","text","timestamp","impact_score",
                        "emotional_valence","arousal_level","memory_type",
                        "memory_tier","access_count","owner_user_id"]
                return [dict(zip(cols, row)) for row in c.fetchall()]
        except Exception as e:
            logger.error(f"get_memories_by_ids failed: {e}")
            return []

    def get_all_memories(
        self, tier: Optional[str] = None, memory_type: Optional[str] = None,
        limit: Optional[int] = None, owner_user_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Return persisted memories for deterministic retrieval fallback."""
        try:
            with self.get_connection() as conn:
                query = (
                    "SELECT id, faiss_id, text, timestamp, impact_score, "
                    "emotional_valence, arousal_level, memory_type, memory_tier, access_count, owner_user_id "
                    "FROM memories"
                )
                filters = []
                params = []
                if tier:
                    filters.append("memory_tier = ?")
                    params.append(tier)
                if memory_type:
                    filters.append("memory_type = ?")
                    params.append(memory_type)
                if owner_user_id:
                    filters.append("owner_user_id = ?")
                    params.append(str(owner_user_id))
                if filters:
                    query += " WHERE " + " AND ".join(filters)
                query += " ORDER BY id DESC"
                if limit is not None:
                    query += " LIMIT ?"
                    params.append(max(0, int(limit)))
                rows = conn.execute(query, tuple(params)).fetchall()
            columns = [
                "id", "faiss_id", "text", "timestamp", "impact_score",
                "emotional_valence", "arousal_level", "memory_type", "memory_tier", "access_count", "owner_user_id",
            ]
            return [dict(zip(columns, row)) for row in rows]
        except Exception as e:
            logger.error(f"get_all_memories failed: {e}")
            return []

    def get_conversation_source_memories(
        self, query: Optional[str] = None, limit: int = 2000,
        owner_user_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Return a bounded, query-ranked pool of user-authored sources.

        Older explicit recall loaded the entire conversation archive into
        Python and tokenized every row. Keep the SQL scan inside SQLite and
        materialize only the best bounded candidates for source validation.
        """
        try:
            bounded_limit = max(1, min(int(limit), 2000))
            term_groups = explicit_recall_search_term_groups(str(query or ""))
            columns = (
                "id, faiss_id, text, timestamp, impact_score, "
                "emotional_valence, arousal_level, memory_type, memory_tier, access_count, owner_user_id"
            )
            params: List[Any] = []
            if term_groups:
                score_terms = []
                match_terms = []
                for variants in term_groups:
                    conditions = " OR ".join("lower(text) LIKE ?" for _ in variants)
                    score_terms.append(f"CASE WHEN ({conditions}) THEN 1 ELSE 0 END")
                score_expression = " + ".join(score_terms)
                for variants in term_groups:
                    conditions = " OR ".join("lower(text) LIKE ?" for _ in variants)
                    match_terms.append(f"({conditions})")
                    params.extend(f"%{term}%" for term in variants)
                # SQL placeholders are bound in statement order: WHERE first,
                # then the score expression in ORDER BY.
                for variants in term_groups:
                    params.extend(f"%{term}%" for term in variants)
                sql = (
                    f"SELECT {columns} FROM memories "
                    "WHERE memory_type IN ('user_message', 'episodic') "
                    + ("AND owner_user_id = ? " if owner_user_id else "") + "AND ("
                    + " OR ".join(match_terms)
                    + f") ORDER BY ({score_expression}) DESC, id DESC LIMIT ?"
                )
            else:
                sql = (
                    f"SELECT {columns} FROM memories "
                    "WHERE memory_type IN ('user_message', 'episodic') "
                    + ("AND owner_user_id = ? " if owner_user_id else "")
                    + "ORDER BY id DESC LIMIT ?"
                )
            if owner_user_id:
                params.insert(0, str(owner_user_id))
            params.append(bounded_limit)
            with self.get_connection() as conn:
                rows = conn.execute(sql, tuple(params)).fetchall()
            column_names = columns.split(", ")
            return [dict(zip(column_names, row)) for row in rows]
        except Exception as e:
            logger.error("get_conversation_source_memories failed: %s", e)
            return []

    def log_personality_change(self, trait: str, old: float, new: float, reason: str):
        try:
            with self.get_connection() as conn:
                conn.execute("""
                    INSERT INTO personality_history
                    (timestamp, trait_name, old_value, new_value, change_reason)
                    VALUES (?,?,?,?,?)
                """, (datetime.datetime.now().isoformat(), trait,
                      validate_trait_value(old), validate_trait_value(new), reason))
                conn.commit()
        except Exception as e:
            logger.error(f"log_personality_change failed: {e}")

    def log_feedback(
        self,
        positive: bool,
        user_id: str,
        message_hash: str = "",
        intensity: float = 1.0,
        response_message_id: str = "",
        source_turn_id: str = "",
    ):
        try:
            with self.get_connection() as conn:
                conn.execute("""
                    INSERT INTO feedback_log
                    (timestamp, message_hash, positive, intensity, user_id,
                     response_message_id, source_turn_id)
                    VALUES (?,?,?,?,?,?,?)
                """, (datetime.datetime.now().isoformat(), message_hash,
                      1 if positive else 0, intensity, user_id,
                      response_message_id or None, source_turn_id or None))
                conn.commit()
        except Exception as e:
            logger.error(f"log_feedback failed: {e}")

    def cleanup_old_memories(self, max_memories: int, faiss_index=None) -> int:
        try:
            with self._lock, self.get_connection() as conn:
                c = conn.cursor()
                c.execute("SELECT COUNT(*) FROM memories")
                count = c.fetchone()[0]
                if count <= max_memories:
                    return 0
                to_del = count - max_memories
                c.execute("""
                    SELECT id, faiss_id FROM memories
                    ORDER BY impact_score ASC, timestamp ASC LIMIT ?
                """, (to_del,))
                rows = c.fetchall()
                db_ids    = [r[0] for r in rows]
                faiss_ids = [r[1] for r in rows if r[1] is not None]

                if faiss_index is not None and faiss_ids and faiss is not None:
                    try:
                        faiss_id_array = np.ascontiguousarray(
                            faiss_ids, dtype=np.int64,
                        )
                        sel = faiss.IDSelectorArray(
                            len(faiss_id_array), faiss.swig_ptr(faiss_id_array),
                        )
                        removed_count = int(faiss_index.remove_ids(sel))
                        if removed_count != len(faiss_id_array):
                            logger.error(
                                "FAISS removal incomplete: requested %d IDs, removed %d; "
                                "keeping SQLite memories for reconciliation",
                                len(faiss_id_array), removed_count,
                            )
                            return 0
                    except Exception as fe:
                        logger.error(f"FAISS removal failed: {fe}")
                        # SQLite is the source of truth. Keep those records if
                        # their indexed vectors could not be removed; a later
                        # differential reconciliation can retry safely.
                        return 0

                ph = ",".join("?" for _ in db_ids)
                c.execute(f"DELETE FROM memories WHERE id IN ({ph})", db_ids)
                deleted = c.rowcount
                conn.commit()
                return deleted
        except Exception as e:
            logger.error(f"cleanup_old_memories failed: {e}")
            return 0


# ── LLM Wrapper ───────────────────────────────────────────────────────────

class EnhancedLLM:
    def __init__(self, config: LLMConfig):
        self.config = config
        self.client = None
        self._recent_responses: List[str] = []  # Track recent responses to detect repetition
        self._repetition_boost = 0.0            # Extra temperature when repetition detected
        self._init()

    def _init(self):
        try:
            self.client = ollama.Client()
            self.client.list()
            logger.info("Ollama ready")
        except Exception as e:
            logger.error(f"Ollama init failed: {e}")
            self.client = None

    def _record_response(self, response: str):
        """Track recent responses; boost temperature if repeating."""
        self._recent_responses.append(response)
        if len(self._recent_responses) > 6:
            self._recent_responses.pop(0)
        if len(self._recent_responses) >= 3:
            last3 = self._recent_responses[-3:]
            repeats = sum(1 for r in last3 if r.lower().strip() == response.lower().strip())
            if repeats >= 2:
                self._repetition_boost = min(0.4, self._repetition_boost + 0.15)
                logger.warning(f"Repetitive LLM output detected - boosting temperature by {self._repetition_boost:.2f}")
            else:
                self._repetition_boost = max(0.0, self._repetition_boost - 0.05)

    def get_response(
        self, messages: List[Dict], temperature: float = 0.7,
        max_tokens: int = 1000, *, _audit_origin: str = "",
        _audit_execution_id: str = "", _audit_cycle_id: str = "",
        _audit_operation: str = "", json_schema: Optional[Dict] = None,
    ) -> str:
        if not self.client:
            raise LLMError("Ollama not initialized")
        effective_temp = min(1.0, temperature + self._repetition_boost)
        response_format = (
            json_schema.get("schema")
            if isinstance(json_schema, dict)
            and isinstance(json_schema.get("schema"), dict)
            else None
        )
        for attempt in range(self.config.max_retries):
            try:
                request_kwargs = {
                    "model": self.config.model_name,
                    "messages": messages,
                    "options": {
                        "temperature": effective_temp,
                        "num_predict": max_tokens,
                        "repeat_penalty": 1.25,  # Penalise token-level repetition
                        "top_k": 40,
                        "top_p": 0.9,
                    },
                }
                if response_format is not None:
                    request_kwargs["format"] = response_format
                resp = self.client.chat(
                    **request_kwargs,
                )
                content = resp.get("message", {}).get("content", "").strip()
                if not content:
                    raise LLMError("Empty response")
                self._record_response(content)
                return content
            except ollama.ResponseError as e:
                if attempt == self.config.max_retries - 1:
                    raise LLMError(str(e)) from e
                time.sleep(self.config.retry_delay)
            except Exception as e:
                if attempt == self.config.max_retries - 1:
                    raise LLMError(str(e)) from e
                time.sleep(self.config.retry_delay)

    def is_available(self) -> bool:
        return self.client is not None


# ── Memory System ─────────────────────────────────────────────────────────

class EnhancedMemorySystem:
    def __init__(self, persistence: EnhancedPersistence, llm: EnhancedLLM, config: SystemConfig):
        self.persistence = persistence
        self.llm = llm
        self.config = config
        self._lock = threading.RLock()
        self._counter = 0
        # A temporary refusal from the shared quality embedder must not make
        # the persistent vector space unavailable. Keep DB/index reconciliation
        # separate from whether the current in-memory index snapshot is saved.
        self._index_reconcile_required = False
        self._index_snapshot_dirty = False
        self._index_reconcile_schedule_lock = threading.Lock()
        self._index_reconcile_worker_active = False
        self._init_embedding_model()
        self.faiss_index = self._load_or_build_index()

    def _init_embedding_model(self):
        try:
            # Use shared singleton when running embedded inside Robot Agent
            # (prevents loading the 90MB model twice). Falls back to own
            # instance when running standalone.
            try:
                from utils.shared_embedder import get_embedder
                model_name = str(self.config.embedding_model_name or "all-MiniLM-L6-v2")
                try:
                    from managers.settings_manager import config as _robot_config
                    configured_quality_models = {
                        str(getattr(_robot_config, name, "") or "").strip()
                        for name in ("QUALITY_EMBED_MODEL", "MEMORY_COGNEE_EMBED_MODEL")
                    }
                except Exception:
                    configured_quality_models = set()
                quality_model = model_name in configured_quality_models
                self.embedding_model = get_embedder(model_name, quality=quality_model)
                logger.info(
                    "Persona using shared %s embedder: %s",
                    "quality API" if quality_model else "fast local",
                    model_name,
                )
            except ImportError:
                self.embedding_model = SentenceTransformer(self.config.embedding_model_name)
                logger.info(f"Persona loaded own embedder: {self.config.embedding_model_name}")

            if self.embedding_model is None:
                raise RuntimeError("Embedder returned None")
            self.embedding_dim = self.embedding_model.get_sentence_embedding_dimension()
        except Exception as e:
            logger.error(f"Embedding model failed: {e}")
            self.embedding_model = None
            self.embedding_dim = self.config.faiss.embedding_dim

    def _embed(self, text: str) -> np.ndarray:
        if self.embedding_model is None:
            raise RuntimeError("Embedding model is unavailable")
        try:
            vector = self._encode_memory_vectors(text)
            if vector.shape[1] != self.embedding_dim or not np.isfinite(vector).all():
                raise ValueError("Embedding model returned an invalid vector")
            return vector
        except Exception as exc:
            # Embedding calls can be declined while another module owns the
            # shared LM Studio request lock. That is a per-call fallback, not
            # evidence that the model or the already loaded FAISS index is
            # permanently invalid. The caller chooses lexical fallback for
            # this operation and may retry later.
            raise RuntimeError(f"Memory embedding unavailable for this operation: {exc}") from exc

    def _encode_memory_vectors(self, texts, *, batch_size: int = 32) -> np.ndarray:
        """Encode memory vectors in the exact space declared by the index."""
        if self.embedding_model is None:
            raise RuntimeError("Embedding model is unavailable")
        strict = getattr(self.embedding_model, "encode_strict_with_metadata", None)
        if callable(strict):
            vectors, space_id = strict(texts, batch_size=batch_size)
            expected = self._embedding_model_id()
            if str(space_id) != expected:
                raise ValueError(
                    f"Embedding space mismatch: expected {expected!r}, got {space_id!r}"
                )
        else:
            if isinstance(texts, str):
                vectors = self.embedding_model.encode(texts)
            else:
                vectors = self.embedding_model.encode(
                    texts, show_progress_bar=False, batch_size=batch_size,
                )
        result = np.asarray(vectors, dtype=np.float32)
        if isinstance(texts, str) and result.ndim == 1:
            result = result.reshape(1, -1)
        expected_rows = 1 if isinstance(texts, str) else len(texts)
        if (
            result.ndim != 2
            or result.shape != (expected_rows, self.embedding_dim)
            or not np.isfinite(result).all()
        ):
            raise ValueError(
                "Memory embedder returned invalid vectors: "
                f"expected {(expected_rows, self.embedding_dim)}, got {result.shape}"
            )
        return result

    def _load_or_build_index(self):
        if faiss is None:
            return None
        if self.embedding_model is None:
            # Persisted FAISS vectors from an older random fallback are not
            # meaningful; lexical BM25 below is the authoritative fallback.
            return None
        path = Path(self.config.faiss.index_path)
        if path.exists():
            try:
                if not self._index_manifest_matches(path):
                    logger.warning(
                        "FAISS index embedding provenance is missing or mismatched; rebuilding"
                    )
                    return self._build_index_from_db()
                idx = faiss.read_index(str(path))
                if idx.d == self.embedding_dim:
                    if self._index_matches_memory_db(idx):
                        logger.info(f"FAISS index loaded ({idx.ntotal} vectors)")
                        return idx
                    if self._synchronize_index_with_memory_db(idx):
                        logger.info(
                            "FAISS index synchronized with newer persisted memories (%d vectors)",
                            idx.ntotal,
                        )
                        return idx
                logger.warning(
                    "FAISS index dimension or ID map does not match persisted memories; rebuilding"
                )
            except Exception as e:
                logger.error(f"FAISS load failed: {e}")
        return self._build_index_from_db()

    def _embedding_model_id(self) -> str:
        """Return the actual configured model/vector-space identity."""
        space_id = getattr(getattr(self, "embedding_model", None), "embedding_space_id", None)
        if space_id:
            return str(space_id)
        return str(getattr(self.config, "embedding_model_name", "unknown") or "unknown")

    @staticmethod
    def _index_manifest_path(index_path: Path) -> Path:
        return index_path.with_suffix(index_path.suffix + ".meta.json")

    def _index_manifest_matches(self, index_path: Path) -> bool:
        """Require model, dimension, and file checksum provenance before load.

        FAISS validates vector dimensions and IDs, but not which embedding
        model produced vectors. Same-dimension model changes can otherwise
        silently mix incompatible vector spaces and corrupt retrieval quality.
        """
        manifest_path = self._index_manifest_path(index_path)
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if (
                manifest.get("schema") != 1
                or manifest.get("embedding_model") != self._embedding_model_id()
                or int(manifest.get("embedding_dim", -1)) != int(self.embedding_dim)
            ):
                return False
            digest = hashlib.sha256(index_path.read_bytes()).hexdigest()
            return manifest.get("index_sha256") == digest
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return False

    def _index_matches_memory_db(self, index) -> bool:
        """Reject stale/corrupt ID maps before using persisted vector results.

        IndexIDMap permits duplicate external IDs. A dimension check alone can
        therefore accept an index whose repeated or deleted IDs crowd the
        nearest-neighbour window and whose remaining memories are unindexed.
        Compare the full ID map against SQLite before serving retrieval.
        """
        try:
            id_map = getattr(index, "id_map", None)
            if id_map is None:
                return False
            ids = np.asarray(faiss.vector_to_array(id_map), dtype=np.int64).reshape(-1)
            if ids.size != int(index.ntotal) or np.unique(ids).size != ids.size:
                return False
            with self.persistence.get_connection() as conn:
                rows = conn.execute(
                    "SELECT faiss_id FROM memories WHERE faiss_id IS NOT NULL"
                ).fetchall()
            persisted_ids = {int(row[0]) for row in rows}
            return ids.size == len(persisted_ids) and set(map(int, ids)) == persisted_ids
        except Exception as exc:
            logger.warning("FAISS index consistency check failed: %s", exc)
            return False

    def _synchronize_index_with_memory_db(self, index) -> bool:
        """Reconcile a valid persisted index with the SQLite ID snapshot.

        SQLite is committed before periodic FAISS snapshots. After an
        unclean stop, the index can have both an append-only DB tail and IDs
        for memories deleted since its snapshot. Remove stale IDs and embed
        only missing rows; rebuild from all memories only when the ID map is
        malformed or this differential reconciliation cannot be validated.
        """
        try:
            id_map = getattr(index, "id_map", None)
            if id_map is None:
                return False
            index_ids = np.asarray(
                faiss.vector_to_array(id_map), dtype=np.int64,
            ).reshape(-1)
            index_id_set = set(map(int, index_ids))
            if index_ids.size != int(index.ntotal) or len(index_id_set) != index_ids.size:
                return False

            with self.persistence.get_connection() as conn:
                rows = conn.execute(
                    "SELECT faiss_id, text FROM memories WHERE faiss_id IS NOT NULL"
                ).fetchall()
            persisted_by_id = {int(row[0]): row[1] for row in rows}
            if len(persisted_by_id) != len(rows):
                return False
            persisted_ids = set(persisted_by_id)
            stale_ids = index_id_set - persisted_ids
            missing_ids = persisted_ids - index_id_set
            if not stale_ids and not missing_ids:
                return True

            if stale_ids:
                stale_array = np.asarray(sorted(stale_ids), dtype=np.int64)
                selector = faiss.IDSelectorArray(
                    len(stale_array), faiss.swig_ptr(stale_array),
                )
                removed_count = int(index.remove_ids(selector))
                if removed_count != len(stale_array):
                    return False

            missing_rows = [(fid, persisted_by_id[fid]) for fid in sorted(missing_ids)]
            if missing_rows:
                if self.embedding_model is None:
                    return False
                texts = [
                    memory_embedding_text(
                        text, "user_message" if text.startswith("User message:") else "",
                    )
                    for _, text in missing_rows
                ]
                vectors = self._encode_memory_vectors(texts, batch_size=128)
                if (
                    vectors.shape != (len(missing_rows), self.embedding_dim)
                    or not np.isfinite(vectors).all()
                ):
                    return False
                index.add_with_ids(
                    vectors, np.asarray([fid for fid, _ in missing_rows], dtype=np.int64),
                )

            final_id_map = getattr(index, "id_map", None)
            if final_id_map is None:
                return False
            final_ids = np.asarray(
                faiss.vector_to_array(final_id_map), dtype=np.int64,
            ).reshape(-1)
            if (
                final_ids.size != int(index.ntotal)
                or len(set(map(int, final_ids))) != final_ids.size
                or set(map(int, final_ids)) != persisted_ids
            ):
                return False
            if not self._save_index(index):
                logger.warning("FAISS differential synchronization snapshot save failed")
                return False
            logger.info(
                "FAISS index synchronized with SQLite (removed %d stale, appended %d new vectors)",
                len(stale_ids), len(missing_rows),
            )
            return True
        except Exception as exc:
            logger.warning("FAISS incremental synchronization failed: %s", exc)
            return False

    def _build_index_from_db(self):
        if faiss is None:
            return None
        logger.info("Building FAISS index from DB...")
        index = faiss.IndexIDMap(faiss.IndexFlatL2(self.embedding_dim))
        try:
            with self.persistence.get_connection() as conn:
                c = conn.cursor()
                c.execute("SELECT faiss_id, text FROM memories WHERE faiss_id IS NOT NULL")
                rows = c.fetchall()
            if rows:
                ids  = np.array([r[0] for r in rows], dtype=np.int64)
                # New speaker-separated user records are embedded without
                # their storage label; historical combined records remain
                # readable and keep their legacy embedding semantics.
                texts = [
                    memory_embedding_text(
                        row[1],
                        "user_message" if row[1].startswith("User message:") else "",
                    )
                    for row in rows
                ]
                try:
                    vecs = self._encode_memory_vectors(texts, batch_size=128)
                except Exception as exc:
                    self.embedding_model = None
                    self.faiss_index = None
                    raise RuntimeError(
                        f"Batch embedding failed while rebuilding FAISS index: {exc}"
                    ) from exc
                if (
                    vecs.shape != (len(rows), self.embedding_dim)
                    or not np.isfinite(vecs).all()
                ):
                    self.embedding_model = None
                    self.faiss_index = None
                    raise ValueError(
                        "Batch embedder returned invalid vectors: "
                        f"expected {(len(rows), self.embedding_dim)}, got {vecs.shape}"
                    )
                index.add_with_ids(vecs, ids)
            self._save_index(index)
        except Exception as e:
            logger.error(f"FAISS build failed: {e}")
            return None
        return index

    def _save_index(self, idx=None):
        if faiss is None:
            return False
        target = Path(self.config.faiss.index_path)
        temporary = target.with_name(
            f"{target.name}.{threading.get_ident()}.tmp"
        )
        manifest_target = self._index_manifest_path(target)
        manifest_temporary = manifest_target.with_name(
            f"{manifest_target.name}.{threading.get_ident()}.tmp"
        )
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with self._lock:
                index = idx if idx is not None else self.faiss_index
                if index is None:
                    return False
                faiss.write_index(index, str(temporary))
                manifest = {
                    "schema": 1,
                    "embedding_model": self._embedding_model_id(),
                    "embedding_dim": int(self.embedding_dim),
                    "vector_count": int(getattr(index, "ntotal", 0) or 0),
                    "index_sha256": hashlib.sha256(temporary.read_bytes()).hexdigest(),
                }
                manifest_temporary.write_text(
                    json.dumps(manifest, sort_keys=True) + "\n", encoding="utf-8"
                )
                # Replace the binary first. If interrupted before the manifest
                # replace, its checksum will fail and startup safely rebuilds.
                temporary.replace(target)
                manifest_temporary.replace(manifest_target)
            self._index_snapshot_dirty = False
            return True
        except Exception as e:
            for temp_path in (temporary, manifest_temporary):
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            logger.error(f"FAISS save failed: {e}")
            return False

    def add_memory(self, text: str, impact_score: float = 0.5, memory_type: str = "general",
                   emotional_valence: str | None = "Neutral", arousal_level: str | None = "Medium",
                   memory_tier: str = "interaction", owner_user_id: Optional[str] = None) -> bool:
        try:
            impact_score = validate_trait_value(impact_score)
            if emotional_valence not in ("Positive","Negative","Neutral"):
                emotional_valence = None
            if arousal_level not in ("Low","Medium","High"):
                arousal_level = None
            if arousal_level == "High" and emotional_valence in ("Positive", "Negative"):
                impact_score = validate_trait_value(impact_score * 1.2)

            now = datetime.datetime.now().isoformat()
            # SQLite insertion is short and serialized with index reconciliation.
            # Do not keep the memory/index lock while waiting for the embedding
            # service. That request can be delayed by another LM Studio task.
            mid = self.persistence.add_memory({
                "text": text, "timestamp": now, "impact_score": impact_score,
                "emotional_valence": emotional_valence, "arousal_level": arousal_level,
                "memory_type": memory_type, "memory_tier": memory_tier,
                "owner_user_id": str(owner_user_id or "").strip() or None,
                "access_count": 0,
                "last_accessed": now,
                "semantic_hash": generate_semantic_hash(text, owner_user_id),
            })
            if mid is None:
                return False
            with self._lock:
                self._counter += 1
                index = self.faiss_index

            if index is not None:
                try:
                    vec = self._embed(memory_embedding_text(text, memory_type)).flatten()
                    with self._lock:
                        current_index = self.faiss_index
                        if current_index is not None:
                            # A concurrent reconciliation may already have
                            # indexed this SQLite row while its embedding ran.
                            id_map = getattr(current_index, "id_map", None)
                            already_present = False
                            if id_map is not None and faiss is not None:
                                ids = np.asarray(
                                    faiss.vector_to_array(id_map), dtype=np.int64,
                                ).reshape(-1)
                                already_present = int(mid) in set(map(int, ids))
                            if not already_present:
                                current_index.add_with_ids(
                                    vec.reshape(1, -1),
                                    np.asarray([mid], dtype=np.int64),
                                )
                        else:
                            self._index_reconcile_required = True
                            self._schedule_index_reconciliation()
                except Exception as index_error:
                    with self._lock:
                        self._index_reconcile_required = True
                    logger.warning(
                        "Memory persisted; vector index reconciliation is pending: %s",
                        index_error,
                    )
                    self._schedule_index_reconciliation()
            else:
                with self._lock:
                    self._index_reconcile_required = True
                self._schedule_index_reconciliation()

            with self._lock:
                save_due = self._counter % self.config.faiss.save_interval == 0
            if save_due and not self._save_index():
                with self._lock:
                    self._index_snapshot_dirty = True
            return True
        except Exception as e:
            logger.error(f"add_memory failed: {e}")
            return False

    def _schedule_index_reconciliation(self) -> bool:
        """Repair the vector snapshot off the foreground response path."""
        schedule_lock = getattr(self, "_index_reconcile_schedule_lock", None)
        if schedule_lock is None:
            schedule_lock = threading.Lock()
            self._index_reconcile_schedule_lock = schedule_lock
        with schedule_lock:
            if getattr(self, "_index_reconcile_worker_active", False):
                return False
            self._index_reconcile_worker_active = True

        def reconcile_when_idle() -> None:
            try:
                # Foreground semantic work has priority. Retry on later turns
                # if this bounded wait expires while chat remains active.
                try:
                    from utils.shared_embedder import interactive_priority_active
                except Exception:
                    interactive_priority_active = lambda: False
                deadline = time.monotonic() + 30.0
                while interactive_priority_active() and time.monotonic() < deadline:
                    time.sleep(0.2)
                if interactive_priority_active():
                    return
                with self._lock:
                    index = self.faiss_index
                    pending = bool(self._index_reconcile_required)
                    if not pending or index is None:
                        return
                    reconciled = self._synchronize_index_with_memory_db(index)
                    if reconciled:
                        self._index_reconcile_required = False
            except Exception as exc:
                logger.warning("Background FAISS reconciliation failed: %s", exc)
            finally:
                with schedule_lock:
                    self._index_reconcile_worker_active = False

        threading.Thread(
            target=reconcile_when_idle,
            name="memory-faiss-reconcile",
            daemon=True,
        ).start()
        return True

    def retrieve_memories(
        self, query: str, limit: Optional[int] = None,
        current_valence: Optional[float] = None,
        owner_user_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        memories, _receipt = self.retrieve_memories_with_receipt(
            query, limit=limit, current_valence=current_valence,
            owner_user_id=owner_user_id,
        )
        return memories

    def retrieve_memories_with_receipt(
        self, query: str, limit: Optional[int] = None,
        current_valence: Optional[float] = None,
        owner_user_id: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """Retrieve episodic candidates and report which backend actually ran.

        The receipt is per-call and safe to attach to a cognitive-turn trace;
        callers do not infer FAISS use merely because an index was configured.
        ``current_valence`` optionally applies the existing mood-congruent
        ranking boost; it does not alter the relevance value exposed per item.
        """
        started = time.perf_counter()
        backend = "faiss"
        fallback_reason = None
        reconciliation_mode = "not_required"
        vector_candidate_count = 0
        memories: List[Dict[str, Any]] = []
        limit = limit or self.config.max_memory_retrieval
        try:
            if getattr(self, "_index_reconcile_required", False):
                # Reconciliation can require an embedding endpoint call. Keep
                # that work out of the visible turn and serve the still-valid
                # SQLite rows through the existing lexical fallback meanwhile.
                backend = "lexical"
                fallback_reason = "pending_index_reconciliation"
                reconciliation_mode = (
                    "background_scheduled"
                    if self._schedule_index_reconciliation()
                    else "background_already_active_or_unavailable"
                )
            if backend == "lexical":
                pass
            elif self.embedding_model is None or self.faiss_index is None:
                backend, fallback_reason = "lexical", "embedding_or_index_unavailable"
            elif self.faiss_index.ntotal == 0:
                backend, fallback_reason = "lexical", "empty_vector_index"
            else:
                q_vec = self._embed(query)
                if self.faiss_index is None:
                    backend, fallback_reason = "lexical", "query_embedding_failed"
                else:
                    search_window = min(limit * 3, self.faiss_index.ntotal)
                    distances = indices = None
                    memories = []
                    while search_window > 0:
                        with self._lock:
                            index = self.faiss_index
                            if index is None:
                                backend, fallback_reason = "lexical", "index_unavailable_during_search"
                                break
                            distances, indices = index.search(q_vec, search_window)
                            index_size = int(index.ntotal)
                        valid_ids = [int(i) for i in indices[0] if i != -1]
                        vector_candidate_count = len(valid_ids)
                        if not valid_ids:
                            break
                        try:
                            memories = self.persistence.get_memories_by_ids(
                                valid_ids, owner_user_id=owner_user_id,
                            )
                        except TypeError:
                            memories = self.persistence.get_memories_by_ids(valid_ids)
                            if owner_user_id:
                                memories = [m for m in memories
                                            if m.get("owner_user_id") == owner_user_id]
                        if memories or not owner_user_id or search_window >= index_size:
                            break
                        # The vector index is shared across profiles, while
                        # SQLite enforces owner scope. A small global top-k can
                        # contain no rows for the active user even when their
                        # memories exist farther down the ranking. Widen the
                        # same query until scoped candidates appear or the
                        # index is exhausted; never return another user's row.
                        search_window = min(
                            index_size,
                            max(search_window + 1, search_window * 2),
                        )

                    valid_ids = [int(i) for i in indices[0] if i != -1] if indices is not None else []
                    vector_candidate_count = len(valid_ids)
                    if not valid_ids:
                        backend, fallback_reason = "lexical", "faiss_returned_no_ids"
                    elif not memories:
                        has_global_rows = False
                        try:
                            global_memories = self.persistence.get_memories_by_ids(valid_ids)
                            has_global_rows = bool(global_memories)
                        except Exception:
                            pass
                        fallback_reason = (
                            "faiss_no_owner_scoped_candidates"
                            if owner_user_id and has_global_rows
                            else "faiss_ids_not_in_sqlite"
                        )
                        backend = "lexical"
                    else:
                        dist_map = {
                            int(indices[0][i]): distances[0][i]
                            for i in range(len(indices[0])) if indices[0][i] != -1
                        }
                        scored = []
                        for memory in memories:
                            distance = dist_map.get(memory["faiss_id"], float("inf"))
                            similarity = faiss_l2_relevance(distance)
                            recency = self._recency_score(memory["timestamp"])
                            mood_boost = 0.0
                            if current_valence is not None:
                                memory_valence = memory.get("emotional_valence", "Neutral")
                                if current_valence > 0.15 and memory_valence == "Positive":
                                    mood_boost = 0.05
                                elif current_valence < -0.15 and memory_valence == "Negative":
                                    mood_boost = 0.05
                            score = (
                                similarity * 0.65
                                + memory["impact_score"] * 0.2
                                + recency * 0.1
                                + mood_boost
                            )
                            scored.append((score, memory))
                        scored.sort(key=lambda item: item[0], reverse=True)
                        memories = [
                            dict(memory, relevance=faiss_l2_relevance(
                                dist_map.get(memory["faiss_id"], float("inf"))
                            ))
                            for _, memory in scored[:limit]
                        ]
            if backend == "lexical":
                memories = self._retrieve_lexically(
                    query, limit, current_valence=current_valence,
                    owner_user_id=owner_user_id,
                )
        except Exception as e:
            logger.warning(f"Vector retrieval failed; using lexical memory search: {e}")
            backend = "lexical"
            fallback_reason = f"vector_error:{type(e).__name__}"
            try:
                memories = self._retrieve_lexically(
                    query, limit, current_valence=current_valence,
                    owner_user_id=owner_user_id,
                )
            except Exception as lexical_error:
                logger.warning("Lexical memory retrieval failed: %s", lexical_error)
                backend = "unavailable"
                fallback_reason = f"lexical_error:{type(lexical_error).__name__}"
                memories = []
        receipt = {
            "backend": backend,
            "embedding_model": (
                self._embedding_model_id() if backend == "faiss" else None
            ),
            "embedding_dim": (
                int(self.embedding_dim) if backend == "faiss" else None
            ),
            "fallback_reason": fallback_reason,
            "index_reconciliation": reconciliation_mode,
            "vector_candidate_count": vector_candidate_count,
            "returned_count": len(memories),
            "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 2),
        }
        return memories, receipt

    def _retrieve_lexically(
        self, query: str, limit: int, tier: Optional[str] = None,
        current_valence: Optional[float] = None,
        owner_user_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        try:
            memories = self.persistence.get_all_memories(
                tier=tier, owner_user_id=owner_user_id,
            )
        except TypeError:
            memories = self.persistence.get_all_memories(tier=tier)
            if owner_user_id:
                memories = [m for m in memories
                            if m.get("owner_user_id") == owner_user_id]
        ranked = rank_documents(query, [
            memory_embedding_text(m.get("text", ""), m.get("memory_type", ""))
            for m in memories
        ], limit=limit)
        results = []
        for index, relevance in ranked:
            memory = dict(memories[index])
            mood_boost = 0.0
            if current_valence is not None:
                valence = memory.get("emotional_valence", "Neutral")
                if current_valence > 0.15 and valence == "Positive":
                    mood_boost = 0.05
                elif current_valence < -0.15 and valence == "Negative":
                    mood_boost = 0.05
            score = (
                relevance * 0.65
                + float(memory.get("impact_score", 0.5)) * 0.2
                + self._recency_score(memory.get("timestamp", "")) * 0.1
                + mood_boost
            )
            memory["relevance"] = relevance
            results.append((score, memory))
        results.sort(key=lambda item: item[0], reverse=True)
        return [memory for _, memory in results]

    def retrieve_user_authored_memories(
        self, query: str, limit: int = 2, *, explicit_recall: bool = False,
        owner_user_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Recall source utterances separately from Lumina's past replies.

        This is a lexical provenance path, not a semantic truth classifier:
        a user question remains only evidence of a question, as the prompt
        renderer explicitly states. Empty/irrelevant lexical matches are not
        returned.
        """
        if limit <= 0:
            return []
        semantic_sources: List[Dict[str, Any]] = []
        try:
            # Prefer the existing semantic index. Explicit historical recall
            # filters its bounded neighbor window to user-authored sources
            # before any archive-wide lexical fallback is considered.
            if (
                self.embedding_model is not None
                and self.faiss_index is not None
            ):
                total = int(getattr(self.faiss_index, "ntotal", 0) or 0)
                if total > 0:
                    try:
                        query_vector = self._embed(query)
                        candidate_count = min(total, max(120, limit * 24))
                        distances, indices = self.faiss_index.search(
                            query_vector, candidate_count
                        )
                        valid_ids = [int(value) for value in indices[0] if value != -1]
                        if valid_ids:
                            try:
                                candidates = self.persistence.get_memories_by_ids(
                                    valid_ids, owner_user_id=owner_user_id,
                                )
                            except TypeError:
                                candidates = self.persistence.get_memories_by_ids(valid_ids)
                                if owner_user_id:
                                    candidates = [m for m in candidates
                                                  if m.get("owner_user_id") == owner_user_id]
                            distance_by_id = {
                                int(indices[0][position]): float(distances[0][position])
                                for position in range(len(indices[0]))
                                if int(indices[0][position]) != -1
                            }
                            allowed_types = (
                                {"user_message", "episodic"}
                                if explicit_recall else {"user_message"}
                            )
                            sourced = [
                                memory for memory in candidates
                                if memory.get("memory_type") in allowed_types
                            ]
                            if explicit_recall:
                                # Filter self-referential recall questions before
                                # preferring lexical source matches. If a
                                # paraphrase shares no exact terms, retain the
                                # semantic candidates after the same source-role
                                # and self-match checks.
                                lexical_sources = filter_recall_query_records(
                                    sourced, query=query,
                                )
                                sourced = lexical_sources or filter_recall_query_records(sourced)
                            sourced.sort(key=lambda memory: distance_by_id.get(
                                int(memory.get("faiss_id", -1)), float("inf")
                            ))
                            # One query-matched, user-authored source is enough
                            # to answer a historical fact safely. Requiring
                            # `limit` neighbors here forced most explicit
                            # recalls to deserialize and tokenize the entire
                            # conversation archive even after FAISS found the
                            # source. The downstream source verifier still
                            # rejects unsupported answers and can abstain.
                            if sourced:
                                recalled = [
                                    dict(memory, relevance=faiss_l2_relevance(
                                        distance_by_id.get(
                                            int(memory.get("faiss_id", -1)), float("inf")
                                        )
                                    ))
                                    for memory in sourced[:limit]
                                ]
                                for memory in recalled:
                                    if memory.get("memory_type") == "episodic":
                                        memory["source"] = "legacy_episodic_user_source"
                                        memory["user_authored_text"] = extract_user_authored_text(memory)
                                if explicit_recall:
                                    # A semantic neighbor window is not a
                                    # completeness guarantee for exact recall.
                                    # Retain it for paraphrases, but also query
                                    # the ranked source archive below so a
                                    # precise lexical source outside FAISS's
                                    # top-k window cannot be missed.
                                    semantic_sources = recalled
                                else:
                                    return recalled
                    except Exception as error:
                        logger.debug("Semantic user-message recall unavailable: %s", error)

            if explicit_recall:
                # Older turns predate the separately indexed user_message
                # lane and exist only inside episodic dialogue rows. Search
                # those rows by their USER segment alone; never rank or inject
                # the assistant's reply as user-authored evidence.
                source_reader = getattr(
                    self.persistence, "get_conversation_source_memories", None
                )
                if callable(source_reader):
                    try:
                        memories = source_reader(
                            query=query, limit=128, owner_user_id=owner_user_id,
                        )
                    except TypeError:
                        memories = source_reader(query=query, limit=128)
                        if owner_user_id:
                            memories = [m for m in memories
                                        if m.get("owner_user_id") == owner_user_id]
                else:
                    memories = self.persistence.get_all_memories()
                memories = [
                    memory for memory in memories
                    if memory.get("memory_type") in {"user_message", "episodic"}
                ]
                lexical_sources = filter_recall_query_records(memories, query=query)
                memories = lexical_sources or filter_recall_query_records(semantic_sources)
                if lexical_sources and semantic_sources:
                    memories.extend(semantic_sources)
                    memories = filter_recall_query_records(memories, query=query)
                # New turns are persisted both as a dedicated user_message
                # and inside an episodic exchange. Keep one source candidate
                # per normalized user utterance, preferring the dedicated row.
                unique_sources = {}
                for memory in memories:
                    user_text = extract_user_authored_text(memory)
                    source_key = " ".join(user_text.casefold().split())
                    if not source_key:
                        continue
                    current = unique_sources.get(source_key)
                    if (
                        current is None
                        or memory.get("memory_type") == "user_message"
                    ):
                        unique_sources[source_key] = memory
                memories = list(unique_sources.values())
            else:
                try:
                    try:
                        memories = self.persistence.get_all_memories(
                            memory_type="user_message", limit=2000,
                            owner_user_id=owner_user_id,
                        )
                    except TypeError:
                        memories = self.persistence.get_all_memories(
                            memory_type="user_message", limit=2000
                        )
                        if owner_user_id:
                            memories = [m for m in memories
                                        if m.get("owner_user_id") == owner_user_id]
                except TypeError:
                    # Keep lightweight persistence adapters used by integrations
                    # and tests compatible while retaining the type boundary.
                    memories = [
                        memory for memory in self.persistence.get_all_memories()
                        if memory.get("memory_type") == "user_message"
                    ][:2000]
                    if owner_user_id:
                        memories = [m for m in memories
                                    if m.get("owner_user_id") == owner_user_id]
            ranked = rank_documents(query, [
                extract_user_authored_text(memory)
                for memory in memories
            ], limit=limit)
            results = []
            for index, relevance in ranked:
                memory = dict(memories[index])
                memory["relevance"] = relevance
                if memory.get("memory_type") == "episodic":
                    memory["source"] = "legacy_episodic_user_source"
                    memory["user_authored_text"] = extract_user_authored_text(memory)
                results.append(memory)
            if results or not explicit_recall:
                return results

            # A paraphrased historical question may have no lexical overlap
            # with the original user statement. The full source archive above
            # remains authoritative for exact lexical matches, but rejecting
            # every zero-overlap query here caused explicit recall to fall
            # through to unrelated episodic context and let generation invent
            # a plausible history. Use the existing semantic index only as a
            # fallback, and only return user-authored text (including the user
            # segment of legacy episodic records). Never use an assistant reply
            # as evidence for what the user previously asked.
            if self.embedding_model is not None and self.faiss_index is not None:
                total = int(getattr(self.faiss_index, "ntotal", 0) or 0)
                if total > 0:
                    try:
                        query_vector = self._embed(query)
                        candidate_count = min(total, max(120, limit * 24))
                        distances, indices = self.faiss_index.search(
                            query_vector, candidate_count
                        )
                        valid_ids = [int(value) for value in indices[0] if value != -1]
                        if valid_ids:
                            try:
                                candidates = self.persistence.get_memories_by_ids(
                                    valid_ids, owner_user_id=owner_user_id,
                                )
                            except TypeError:
                                candidates = self.persistence.get_memories_by_ids(valid_ids)
                                if owner_user_id:
                                    candidates = [m for m in candidates
                                                  if m.get("owner_user_id") == owner_user_id]
                            distance_by_id = {
                                int(indices[0][position]): float(distances[0][position])
                                for position in range(len(indices[0]))
                                if int(indices[0][position]) != -1
                            }
                            sourced = [
                                memory for memory in candidates
                                if memory.get("memory_type") in {"user_message", "episodic"}
                            ]
                            # Exclude recalled prompts and question-shaped
                            # records, but do not reapply lexical-overlap
                            # filtering: this lane exists for paraphrases.
                            sourced = filter_recall_query_records(sourced)
                            sourced.sort(key=lambda memory: distance_by_id.get(
                                int(memory.get("faiss_id", -1)), float("inf")
                            ))
                            for memory in sourced[:limit]:
                                item = dict(memory, relevance=faiss_l2_relevance(
                                    distance_by_id.get(
                                        int(memory.get("faiss_id", -1)), float("inf")
                                    )
                                ))
                                if item.get("memory_type") == "episodic":
                                    item["source"] = "legacy_episodic_user_source"
                                    item["user_authored_text"] = extract_user_authored_text(item)
                                results.append(item)
                    except Exception as error:
                        logger.debug("Semantic explicit source recall unavailable: %s", error)
            return results
        except Exception as error:
            logger.debug("User-authored memory recall unavailable: %s", error)
            return []

    def retrieve_by_tier(
        self,
        query: str,
        tier: str,
        limit: int = 5,
        boost_impact: float = 1.0,
        owner_user_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Retrieve memories filtered by tier.
        Tiers: interaction | cognitive | event | visual | personal
        boost_impact: multiplier on impact_score in scoring (>1 to prioritise tier)
        """
        limit = limit or self.config.max_memory_retrieval
        try:
            if self.embedding_model is None or self.faiss_index is None:
                return self._retrieve_lexically(query, limit, tier=tier, owner_user_id=owner_user_id)
            if self.faiss_index.ntotal == 0:
                return self._retrieve_lexically(query, limit, tier=tier, owner_user_id=owner_user_id)
            q_vec = self._embed(query)
            if self.faiss_index is None:
                return self._retrieve_lexically(query, limit, tier=tier, owner_user_id=owner_user_id)
            n = min(limit * 6, self.faiss_index.ntotal)
            distances, indices = self.faiss_index.search(q_vec, n)
            valid_ids = [int(i) for i in indices[0] if i != -1]
            if not valid_ids:
                return self._retrieve_lexically(query, limit, tier=tier, owner_user_id=owner_user_id)
            # Fetch and filter by tier in SQL
            owner_clause = (
                "AND owner_user_id = ?"
                if owner_user_id else ""
            )
            with self.persistence.get_connection() as conn:
                placeholders = ",".join("?" * len(valid_ids))
                rows = conn.execute(
                    f"SELECT id, text, timestamp, impact_score, memory_type, "
                    f"memory_tier, emotional_valence, faiss_id, owner_user_id "
                    f"FROM memories WHERE faiss_id IN ({placeholders}) "
                    f"AND memory_tier = ? "
                    f"{owner_clause}",
                    valid_ids + [tier] + ([str(owner_user_id)] if owner_user_id else [])
                ).fetchall()
            if not rows:
                return self._retrieve_lexically(
                    query, limit, tier=tier, owner_user_id=owner_user_id
                )
            dist_map = {int(indices[0][i]): distances[0][i]
                        for i in range(len(indices[0])) if indices[0][i] != -1}
            scored = []
            for row in rows:
                fid = row[7]
                d   = dist_map.get(fid, float("inf"))
                sim     = faiss_l2_relevance(d)
                recency = self._recency_score(row[2])
                score   = sim * 0.6 + row[3] * boost_impact * 0.3 + recency * 0.1
                scored.append((score, {
                    "id": row[0], "text": row[1], "timestamp": row[2],
                    "impact_score": row[3], "memory_type": row[4],
                    "memory_tier": row[5], "emotional_valence": row[6],
                    "faiss_id": fid, "owner_user_id": row[8], "relevance": sim,
                }))
            scored.sort(key=lambda x: x[0], reverse=True)
            return [m for _, m in scored[:limit]]
        except Exception as e:
            logger.warning(f"Vector tier retrieval failed; using lexical search: {e}")
            return self._retrieve_lexically(query, limit, tier=tier, owner_user_id=owner_user_id)

    def _recency_score(self, ts: str) -> float:
        try:
            age_h = (datetime.datetime.now() - datetime.datetime.fromisoformat(ts)).total_seconds() / 3600
            return max(0.0, 2.0 ** (-age_h / 24.0))
        except Exception:
            return 0.0

    def analyze_emotional_context(self, text: str) -> Dict[str, str]:
        """
        Compatibility API for conversational affect appraisal.

        Conversation text alone is not a measured affect signal. The cognitive
        turn's multilingual affect model may provide a sourced result through
        EmpathyEngine; this method deliberately abstains instead of assigning
        emotion from a lexical list or punctuation.
        """
        return {"valence": "Unassessed", "arousal": "Unassessed", "source": "unassessed"}

    def _keyword_emotion_fallback(self, text: str) -> Dict[str, str]:
        # Retained for compatibility; never infer emotion from surface words.
        return self.analyze_emotional_context(text)

    # ── Chaos Fetcher ─────────────────────────────────────────────────────────
    # Required by GoalActionExecutor._action_bisociative_hypothesis().
    # Returns a memory maximally dissimilar to current_thought, forcing
    # bisociative collisions in the hypothesis engine.

    def get_random_episodic(self, limit: int = 50) -> Optional[Dict[str, Any]]:
        """
        Pull a random memory from the most recent `limit` SQLite rows.
        Returns {'content': text, 'metadata': {}} or None if store is empty.
        """
        import random
        try:
            with self.persistence.get_connection() as conn:
                c = conn.cursor()
                c.execute(
                    "SELECT text FROM memories ORDER BY id DESC LIMIT ?", (limit,)
                )
                rows = c.fetchall()
            if not rows:
                return None
            return {"content": random.choice(rows)[0], "metadata": {}}
        except Exception as e:
            logger.warning(f"[EnhancedMemorySystem] get_random_episodic error: {e}")
            return None

    def get_chaos_episodic(
        self,
        current_thought: str,
        candidate_pool: int = 64,
        strategy: str = "probe",
    ) -> Optional[Dict[str, Any]]:
        """
        Return the memory most dissimilar to current_thought.
        Used by the Bisociative Collision Engine to force creative dimension jumps.

        strategy='probe'  — sample `candidate_pool` random SQLite rows, embed in
                            batch, return the one with the largest L2 distance.
                            O(candidate_pool). Safe for the hot path.
        strategy='exhaustive' — scan all memories. Guaranteed true anti-neighbour.
                            Use during reflection cycles only.

        Falls back to get_random_episodic() if embedding model is unavailable.
        """
        if self.embedding_model is None:
            logger.warning("[EnhancedMemorySystem] get_chaos_episodic: no embedder, falling back to random")
            return self.get_random_episodic(candidate_pool)

        try:
            import random
            query_vec = self._embed(current_thought)   # shape (1, dim)

            # ── Fetch candidates from SQLite ──────────────────────────────
            with self.persistence.get_connection() as conn:
                c = conn.cursor()
                if strategy == "exhaustive":
                    c.execute("SELECT text FROM memories ORDER BY id DESC")
                else:
                    # Reservoir-sample candidate_pool rows efficiently
                    c.execute(
                        "SELECT text FROM memories ORDER BY RANDOM() LIMIT ?",
                        (candidate_pool,)
                    )
                rows = c.fetchall()

            if not rows:
                return None

            texts = [r[0] for r in rows]

            # ── Batch embed ───────────────────────────────────────────────
            try:
                candidate_vecs = self._encode_memory_vectors(
                    texts, batch_size=32,
                )   # shape (n, dim)
            except Exception as ee:
                logger.warning(f"[EnhancedMemorySystem] chaos batch embed error: {ee}")
                return self.get_random_episodic(candidate_pool)

            # ── L2 distance — largest = most dissimilar ───────────────────
            diff        = candidate_vecs - query_vec               # (n, dim)
            l2_sq       = (diff * diff).sum(axis=1)                # (n,)
            anti_idx    = int(l2_sq.argmax())

            chosen_text = texts[anti_idx]
            logger.debug(
                f"[EnhancedMemorySystem] chaos → '{chosen_text[:60]}' "
                f"L2²={l2_sq[anti_idx]:.3f} (pool={len(texts)})"
            )
            return {"content": chosen_text, "metadata": {}}

        except Exception as e:
            logger.warning(f"[EnhancedMemorySystem] get_chaos_episodic error: {e}")
            return self.get_random_episodic(candidate_pool)


# ── Dream System ──────────────────────────────────────────────────────────

class DreamType(Enum):
    RELATIONSHIP_PROCESSING    = "relationship_processing"
    LIFE_EVENT_INTEGRATION     = "life_event_integration"
    CONFLICT_RESOLUTION        = "conflict_resolution"
    PATTERN_DISCOVERY          = "pattern_discovery"
    EMOTIONAL_REGULATION       = "emotional_regulation"
    IDENTITY_CONSOLIDATION     = "identity_consolidation"
    FUTURE_PLANNING            = "future_planning"


class LifeEventDreamSystem:
    def __init__(self, memory_system: EnhancedMemorySystem, llm: EnhancedLLM, ai_system):
        self.memory_system = memory_system
        self.llm           = llm
        self.ai_system     = ai_system
        self.dream_history: List[Dict] = []
        self.last_dream_time: Optional[datetime.datetime] = None
        self.last_run_receipt: Dict[str, Any] = {
            "status": "not_run",
            "stages": {},
        }

    def _get_organism(self):
        """Resolve the organism reference used by live AI-system wiring."""
        organism = getattr(self, "_organism", None)
        if organism is not None:
            return organism
        ai_system = getattr(self, "ai_system", None)
        organism = getattr(ai_system, "_organism", None)
        if organism is not None:
            return organism
        return getattr(ai_system, "_organism_ref", None)

    def run_dream_cycle(self) -> List[str]:
        logger.info("Starting dream cycle...")
        started_at = time.time()
        insights: List[str] = []
        stages: Dict[str, Dict[str, Any]] = {}
        try:
            should, dream_type = self._should_dream()
            if should and dream_type is not None:
                context = self._create_context(dream_type)
                result  = self._process_dream(dream_type, context)
                result_status = str(result.get("status", "completed"))
                if result_status != "completed":
                    stages["life_event_dream"] = {
                        "status": "failed",
                        "reason_code": str(
                            result.get("reason_code", "dream_processing_failed")
                        )[:80],
                    }
                    if result.get("error_type"):
                        stages["life_event_dream"]["error_type"] = str(
                            result["error_type"]
                        )[:80]
                else:
                    storage_receipt = self._store_results(result)
                    evolution_receipt = self._apply_to_evolution(result)
                    insights.extend(result.get("insights", []))
                    self.dream_history.append({
                        "timestamp": datetime.datetime.now().isoformat(),
                        "type": dream_type.value,
                        "insights": len(result.get("insights", [])),
                    })
                    self.last_dream_time = datetime.datetime.now()
                    stages["life_event_dream"] = {
                        "status": "completed",
                        "result_count": len(result.get("insights", [])),
                        "dream_type": dream_type.value,
                        "effect_status": str(
                            storage_receipt.get("effect_status", "unreported")
                            if isinstance(storage_receipt, dict) else "unreported"
                        )[:40],
                        "memory_writes_attempted": max(0, min(1000, int(
                            storage_receipt.get("memory_writes_attempted", 0)
                            if isinstance(storage_receipt, dict) else 0
                        ))),
                        "memory_writes_returned_success": max(0, min(1000, int(
                            storage_receipt.get("memory_writes_returned_success", 0)
                            if isinstance(storage_receipt, dict) else 0
                        ))),
                        "memory_writes_returned_failure": max(0, min(1000, int(
                            storage_receipt.get("memory_writes_returned_failure", 0)
                            if isinstance(storage_receipt, dict) else 0
                        ))),
                        "candidate_hypothesis_count": max(0, min(1000, int(
                            storage_receipt.get("candidate_hypothesis_count", 0)
                            if isinstance(storage_receipt, dict) else 0
                        ))),
                        "evolution_status": str(
                            evolution_receipt.get("status", "unreported")
                            if isinstance(evolution_receipt, dict) else "unreported"
                        )[:40],
                    }
            else:
                stages["life_event_dream"] = {
                    "status": "skipped",
                    "reason_code": "no_dream_selected",
                }
        except Exception as e:
            logger.error(f"Dream cycle failed: {e}")
            stages["life_event_dream"] = {
                "status": "failed",
                "error_type": type(e).__name__,
            }

        # ── Semantic consolidation (Dream Cycle) ────────────────────────────
        try:
            organism = self._get_organism()
            if organism is not None and getattr(organism, 'semantic_memory', None) is not None:
                from cognition.semantic_consolidator import SemanticConsolidator
                consolidator = getattr(self, '_semantic_consolidator', None)
                if consolidator is None:
                    consolidator = SemanticConsolidator(
                        organism.semantic_memory,
                        llm_fn=getattr(self, '_simple_llm_fn', None)
                    )
                    consolidator._organism_ref = organism
                    self._semantic_consolidator = consolidator

                # Fix: AspirationalSelf.on_dream_cycle() was previously nested
                # inside the `if consolidator is None:` block above, so it only
                # fired on the VERY FIRST dream cycle (when the consolidator was
                # first created) and never again afterward — the consolidator
                # object persists across calls via self._semantic_consolidator,
                # so `is None` was only ever True once. This left
                # aspirational_self.json frozen at its first write (June 14 in
                # the reported stale-file audit) while every other engine kept
                # updating normally. Moved outside the one-time init branch so
                # it fires on every dream cycle, matching the comment's intent.
                asp = getattr(organism, 'aspirational_self', None)
                if asp:
                    asp.on_dream_cycle()
                    # Sync SelfModel scores → aspiration tensions
                    sm = getattr(organism, 'self_model', None)
                    if sm:
                        asp.sync_from_self_model(sm)

                def read_count(method_name):
                    reader = getattr(organism.semantic_memory, method_name, None)
                    if not callable(reader):
                        return None
                    try:
                        value = reader()
                    except Exception:
                        return None
                    if (
                        isinstance(value, int) and not isinstance(value, bool)
                        and value >= 0
                    ):
                        return min(value, 1_000_000_000)
                    return None

                concepts_before = read_count("concept_count")
                relations_before = read_count("relation_count")
                report = consolidator.consolidate()
                if not isinstance(report, dict):
                    stages["semantic_consolidation"] = {
                        "status": "failed",
                        "reason_code": "invalid_consolidation_report",
                    }
                else:
                    stage = {"status": "completed"}
                    reported_counts = {}
                    for key in (
                        "merges", "pruned", "purged", "spread",
                        "caps_updated", "elapsed_ms",
                    ):
                        value = report.get(key)
                        if (
                            isinstance(value, int) and not isinstance(value, bool)
                            and value >= 0
                        ):
                            reported_counts[key] = min(value, 1_000_000_000)
                            stage[key] = reported_counts[key]
                    concepts_after = read_count("concept_count")
                    relations_after = read_count("relation_count")
                    if concepts_before is not None and concepts_after is not None:
                        stage["concept_count_before"] = concepts_before
                        stage["concept_count_after"] = concepts_after
                    if relations_before is not None and relations_after is not None:
                        stage["relation_count_before"] = relations_before
                        stage["relation_count_after"] = relations_after
                    readback_available = (
                        concepts_before is not None and concepts_after is not None
                    ) or (
                        relations_before is not None and relations_after is not None
                    )
                    changed = (
                        (concepts_before is not None and concepts_after is not None
                         and concepts_before != concepts_after)
                        or (relations_before is not None and relations_after is not None
                            and relations_before != relations_after)
                    )
                    reported_mutations = sum(
                        reported_counts.get(key, 0)
                        for key in ("merges", "pruned", "purged", "spread")
                    )
                    stage["reported_mutations"] = min(reported_mutations, 1_000_000_000)
                    stage["effect_status"] = (
                        "readback_change_observed" if changed
                        else "readback_no_count_change" if readback_available
                        else "report_only"
                    )
                    stages["semantic_consolidation"] = stage
                    logger.info(
                        "[DreamCycle] Semantic consolidation status=%s effect=%s counts=%s",
                        stage["status"], stage["effect_status"], reported_counts,
                    )
            else:
                stages["semantic_consolidation"] = {
                    "status": "skipped",
                    "reason_code": "semantic_memory_unavailable",
                }
        except Exception as _e:
            logger.debug(f"[DreamCycle] Semantic consolidation error: {_e}")
            stages["semantic_consolidation"] = {
                "status": "failed",
                "error_type": type(_e).__name__,
            }

        # ── v46: Cognitive-state-driven dream synthesis ───────────────────────
        try:
            organism = self._get_organism()
            if organism is not None:
                from cognition.dream_synthesis import DreamSynthesisEngine
                dse = DreamSynthesisEngine(organism, self.ai_system if hasattr(self,'ai_system') else self)
                dream_result = dse.synthesise()
                synthesis_receipt = getattr(dse, "last_run_receipt", {})
                if not isinstance(synthesis_receipt, dict):
                    synthesis_receipt = {}
                if isinstance(dream_result, dict) and dream_result.get("_dream_status") == "failed":
                    stages["dream_synthesis"] = {
                        "status": "failed",
                        "reason_code": str(
                            dream_result.get("reason_code", "synthesis_failed")
                        )[:80],
                    }
                    if synthesis_receipt.get("error_type"):
                        stages["dream_synthesis"]["error_type"] = str(
                            synthesis_receipt["error_type"]
                        )[:80]
                    dream_result = {}
                else:
                    synthesized = list(dream_result.get("insights", []) or [])
                    insights.extend(synthesized)
                    stages["dream_synthesis"] = {
                        "status": "completed",
                        "result_count": len(synthesized),
                        "resolved_count": int(synthesis_receipt.get("resolved_count", 0) or 0),
                        "principle_count": int(synthesis_receipt.get("principle_count", 0) or 0),
                        "activation_count": int(synthesis_receipt.get("activation_count", 0) or 0),
                        "narrative_present": bool(synthesis_receipt.get("narrative_present", False)),
                        "effect_status": str(synthesis_receipt.get("effect_status", "unreported"))[:40],
                        "effect_count": max(0, min(1000, int(synthesis_receipt.get("effects", {}).get("effect_count", 0) or 0)))
                        if isinstance(synthesis_receipt.get("effects"), dict) else 0,
                        "memory_writes_returned_success": max(0, min(1000, int(synthesis_receipt.get("effects", {}).get("memory_writes_returned_success", 0) or 0)))
                        if isinstance(synthesis_receipt.get("effects"), dict) else 0,
                        "resolved_question_candidates": max(0, min(1000, int(synthesis_receipt.get("effects", {}).get("resolved_question_candidates", 0) or 0)))
                        if isinstance(synthesis_receipt.get("effects"), dict) else 0,
                        "question_evidence_status": str(synthesis_receipt.get("effects", {}).get("question_evidence_status", "unreported"))[:48]
                        if isinstance(synthesis_receipt.get("effects"), dict) else "unreported",
                        "principle_candidates_unintegrated": max(0, min(1000, int(synthesis_receipt.get("effects", {}).get("principle_candidates_unintegrated", 0) or 0)))
                        if isinstance(synthesis_receipt.get("effects"), dict) else 0,
                    }
            else:
                stages["dream_synthesis"] = {
                    "status": "skipped",
                    "reason_code": "organism_unavailable",
                }
        except Exception as _dse:
            logger.debug(f"[DreamCycle] DreamSynthesis error (non-fatal): {_dse}")
            stages["dream_synthesis"] = {
                "status": "failed",
                "error_type": type(_dse).__name__,
            }

        failed_stages = [
            name for name, receipt in stages.items()
            if receipt.get("status") == "failed"
        ]
        incomplete_stages = [
            name for name, receipt in stages.items()
            if receipt.get("status") == "skipped"
            and receipt.get("reason_code") != "no_dream_selected"
        ]
        dream_stage = stages.get("dream_synthesis", {})
        if (
            dream_stage.get("status") == "completed"
            and dream_stage.get("effect_status") != "effect_call_returned"
        ):
            incomplete_stages.append("dream_synthesis_effects")
        if (
            dream_stage.get("status") == "completed"
            and (
                dream_stage.get("resolved_question_candidates", 0) > 0
                or dream_stage.get("principle_candidates_unintegrated", 0) > 0
            )
        ):
            incomplete_stages.append("dream_synthesis_unverified_candidates")
        event_dream_stage = stages.get("life_event_dream", {})
        if (
            event_dream_stage.get("status") == "completed"
            and event_dream_stage.get("effect_status") != "readback_verified"
        ):
            incomplete_stages.append("life_event_dream_effects")
        if (
            event_dream_stage.get("status") == "completed"
            and event_dream_stage.get("evolution_status") != "independently_verified"
        ):
            incomplete_stages.append("life_event_dream_evolution")
        overall_status = "partial" if failed_stages or incomplete_stages else "completed"
        self.last_run_receipt = {
            "status": overall_status,
            "started_at": started_at,
            "completed_at": time.time(),
            "result_count": len(insights),
            "failed_stages": failed_stages,
            "incomplete_stages": incomplete_stages,
            "stages": stages,
        }

        return insights

    def _apply_to_evolution(self, result: Dict):
        # The provider's integration_success is a self-rating, not an observed
        # outcome. Keep dream candidates available for later evaluation, while
        # refusing to turn that score into personality or affect changes.
        return {
            "status": "deferred_unverified",
            "reason_code": "independent_dream_outcome_unavailable",
            "personality_effects": 0,
            "affect_effects": 0,
        }

    def _should_dream(self) -> Tuple[bool, Optional[DreamType]]:
        try:
            recent = self._get_memories_by_period("recent", 20)
            medium = self._get_memories_by_period("medium_term", 15)
            if self._high_emotional_content(recent):   return True, DreamType.EMOTIONAL_REGULATION
            if self._has_life_events(recent):          return True, DreamType.LIFE_EVENT_INTEGRATION
            if self._has_relationship_changes(recent): return True, DreamType.RELATIONSHIP_PROCESSING
            if self._has_identity_conflicts():         return True, DreamType.CONFLICT_RESOLUTION
            if self._has_patterns(recent + medium):    return True, DreamType.PATTERN_DISCOVERY
            if self._needs_identity_dev():             return True, DreamType.IDENTITY_CONSOLIDATION
            if self._has_uncertainty(recent):          return True, DreamType.FUTURE_PLANNING
            return False, None
        except Exception as e:
            logger.error(f"_should_dream: {e}")
            return False, None

    def _create_context(self, dream_type: DreamType) -> Dict:
        getter = {
            DreamType.RELATIONSHIP_PROCESSING:  self._rel_memories,
            DreamType.LIFE_EVENT_INTEGRATION:   self._life_memories,
            DreamType.EMOTIONAL_REGULATION:     self._emotional_memories,
            DreamType.CONFLICT_RESOLUTION:      self._conflict_memories,
            DreamType.PATTERN_DISCOVERY:        self._pattern_memories,
            DreamType.IDENTITY_CONSOLIDATION:   self._identity_memories,
            DreamType.FUTURE_PLANNING:          self._planning_memories,
        }
        mems = getter.get(dream_type, lambda: [])()
        return {"memories": mems, "dream_type": dream_type,
                "emotional_intensity": self._emotional_intensity(mems)}

    def _process_dream(self, dream_type: DreamType, context: Dict) -> Dict:
        try:
            mems = context["memories"][:10]
            mem_txt = "\n".join(
                f"{i+1}. [{m['memory_type'].upper()}] {m['text'][:120]} "
                f"(impact={m['impact_score']:.2f}, {m['emotional_valence']})"
                for i, m in enumerate(mems)
            ) or "No specific memories."

            try:
                from cognition.temporal_anchor import temporal_date_line
                _dream_date = temporal_date_line()
            except Exception:
                _dream_date = ""
            sys_prompt = f"""You are the Dream Processing System for {_gpn()}.
{_dream_date}
Process these memories as a '{dream_type.value.replace('_',' ')}' dream.

AI state: age={self.ai_system.current_age:.1f}, stage={self.ai_system.life_stage}
Current emotional state: {self.ai_system.emotional_state.get_state_description()}
Personality: {self.ai_system.personality.get_personality_summary()}

Respond ONLY with valid JSON:
{{
  "dream_narrative": "First-person dream narrative (2-4 sentences)",
  "key_insights": ["Insight 1", "Insight 2"],
  "resolved_conflicts": ["Any resolved conflicts"],
  "new_principles": ["Any new principles formed"],
  "emotional_impact": 0.7,
  "integration_success": 0.8
}}"""
            messages = [
                {"role": "system", "content": sys_prompt},
                {"role": "user",   "content": f"Memories:\n{mem_txt}"},
            ]
            raw  = self.llm.get_response(messages, temperature=0.4)
            if not isinstance(raw, str) or not raw.strip():
                return {
                    "status": "failed",
                    "reason_code": "provider_empty_response",
                    "dream_type": dream_type,
                }
            data = extract_json_from_text(raw)
            if not isinstance(data, dict):
                return {
                    "status": "failed",
                    "reason_code": "provider_output_invalid_structure",
                    "dream_type": dream_type,
                }
            required_fields = {
                "dream_narrative", "key_insights", "resolved_conflicts",
                "new_principles", "emotional_impact", "integration_success",
            }
            if not required_fields.issubset(data):
                return {
                    "status": "failed",
                    "reason_code": "provider_output_invalid_structure",
                    "dream_type": dream_type,
                }
            narrative = data.get("dream_narrative", "Dream processing completed.")
            if not isinstance(narrative, str):
                return {
                    "status": "failed",
                    "reason_code": "provider_output_invalid_structure",
                    "dream_type": dream_type,
                }

            def _string_list(key: str) -> Optional[List[str]]:
                value = data.get(key, [])
                if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                    return None
                return [item.strip() for item in value if item.strip()]

            insights = _string_list("key_insights")
            resolved_conflicts = _string_list("resolved_conflicts")
            new_principles = _string_list("new_principles")
            if insights is None or resolved_conflicts is None or new_principles is None:
                return {
                    "status": "failed",
                    "reason_code": "provider_output_invalid_structure",
                    "dream_type": dream_type,
                }

            numeric_values: Dict[str, float] = {}
            for key, default in (("emotional_impact", 0.5), ("integration_success", 0.5)):
                value = data.get(key, default)
                if (
                    isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not math.isfinite(float(value))
                    or not 0.0 <= float(value) <= 1.0
                ):
                    return {
                        "status": "failed",
                        "reason_code": "provider_output_invalid_structure",
                        "dream_type": dream_type,
                    }
                numeric_values[key] = float(value)
            return {
                "status":              "completed",
                "dream_type":          dream_type,
                "narrative":           narrative,
                "insights":            insights,
                "resolved_conflicts":  resolved_conflicts,
                "new_principles":      new_principles,
                "emotional_impact":    numeric_values["emotional_impact"],
                "integration_success": numeric_values["integration_success"],
            }
        except Exception as e:
            logger.error(f"_process_dream failed: {e}")
            return {
                "status": "failed",
                "reason_code": "dream_processing_exception",
                "error_type": type(e).__name__,
                "dream_type": dream_type,
            }

    def _store_results(self, r: Dict):
        receipt = {
            "status": "no_outputs",
            "effect_status": "no_outputs",
            "memory_writes_attempted": 0,
            "memory_writes_returned_success": 0,
            "memory_writes_returned_failure": 0,
            "memory_writes_readback_verified": 0,
            "memory_writes_readback_unavailable": 0,
            "memory_writes_readback_mismatch": 0,
            "candidate_hypothesis_count": 0,
        }
        dt = r.get("dream_type", DreamType.PATTERN_DISCOVERY)
        dt_value = dt.value if isinstance(dt, DreamType) else str(dt)[:64]
        writes = []
        narrative = str(r.get("narrative", "") or "").strip()
        if narrative:
            writes.append((
                f"Dream ({dt_value}): {narrative}", 0.7, "dream", "Neutral", "Low", "event"
            ))
        candidates = []
        candidates.extend(
            ("Dream candidate hypothesis (unvalidated): " + item.strip())
            for item in r.get("insights", [])
            if isinstance(item, str) and item.strip()
        )
        candidates.extend(
            ("Dream candidate principle (unvalidated): " + item.strip())
            for item in r.get("new_principles", [])
            if isinstance(item, str) and item.strip()
        )
        receipt["candidate_hypothesis_count"] = min(1000, len(candidates))
        writes.extend(
            (candidate, 0.38, "hypothesis", "Neutral", "Low", "cognitive")
            for candidate in candidates
        )
        if not writes:
            return receipt

        add_memory = getattr(self.memory_system, "add_memory", None)
        if not callable(add_memory):
            receipt.update(status="failed", effect_status="memory_unavailable")
            receipt["memory_writes_returned_failure"] = min(1000, len(writes))
            return receipt

        for text, impact, memory_type, valence, arousal, tier in writes[:1000]:
            receipt["memory_writes_attempted"] += 1
            try:
                stored = add_memory(
                    text, impact, memory_type, valence, arousal,
                    memory_tier=tier,
                )
            except Exception as exc:
                logger.warning("[DreamCycle] Candidate memory write failed (%s)", type(exc).__name__)
                stored = False
            if stored is True:
                receipt["memory_writes_returned_success"] += 1
                persistence = getattr(self.memory_system, "persistence", None)
                reader = getattr(persistence, "get_all_memories", None)
                if not callable(reader):
                    receipt["memory_writes_readback_unavailable"] += 1
                    continue
                try:
                    rows = reader(tier=tier, memory_type=memory_type, limit=1)
                    if not isinstance(rows, list):
                        receipt["memory_writes_readback_unavailable"] += 1
                    elif any(
                        isinstance(row, dict) and row.get("text") == text
                        for row in rows
                    ):
                        receipt["memory_writes_readback_verified"] += 1
                    else:
                        receipt["memory_writes_readback_mismatch"] += 1
                except Exception as exc:
                    logger.debug(
                        "[DreamCycle] Candidate memory readback unavailable (%s)",
                        type(exc).__name__,
                    )
                    receipt["memory_writes_readback_unavailable"] += 1
            else:
                receipt["memory_writes_returned_failure"] += 1

        if receipt["memory_writes_readback_verified"] == len(writes):
            receipt.update(status="completed", effect_status="readback_verified")
        elif receipt["memory_writes_returned_success"]:
            receipt.update(status="partial", effect_status="write_acknowledged_readback_unverified")
        else:
            receipt.update(status="failed", effect_status="no_write_acknowledgement")
        return receipt

    # ── Memory query helpers ──────────────────────────────────────────────

    def _get_memories_by_period(self, period: str, limit: int) -> List[Dict]:
        try:
            delta = {"recent": 1, "medium_term": 7}.get(period, 30)
            since = (datetime.datetime.now() - datetime.timedelta(days=delta)).isoformat()
            with self.memory_system.persistence.get_connection() as conn:
                c = conn.cursor()
                c.execute("""
                    SELECT text, timestamp, impact_score, emotional_valence,
                           arousal_level, memory_type
                    FROM memories WHERE datetime(timestamp) >= datetime(?)
                    ORDER BY impact_score DESC, timestamp DESC LIMIT ?
                """, (since, limit))
                keys = ["text","timestamp","impact_score","emotional_valence","arousal_level","memory_type"]
                return [dict(zip(keys, row)) for row in c.fetchall()]
        except Exception as e:
            logger.error(f"_get_memories_by_period: {e}")
            return []

    def _query_memories(self, where: str, params: tuple = (), limit: int = 10) -> List[Dict]:
        try:
            with self.memory_system.persistence.get_connection() as conn:
                c = conn.cursor()
                c.execute(f"""
                    SELECT text, timestamp, impact_score, emotional_valence, arousal_level, memory_type
                    FROM memories WHERE {where}
                    ORDER BY impact_score DESC, timestamp DESC LIMIT {limit}
                """, params)
                keys = ["text","timestamp","impact_score","emotional_valence","arousal_level","memory_type"]
                return [dict(zip(keys, row)) for row in c.fetchall()]
        except Exception:
            return []

    def _rel_memories(self):      return self._query_memories("memory_type='interaction'")
    def _life_memories(self):     return self._query_memories("memory_type IN ('life_event','scenario','reflection','evaluation')")
    def _emotional_memories(self):return self._query_memories("arousal_level='High' OR (emotional_valence!='Neutral' AND impact_score>0.7)")
    def _conflict_memories(self): return self._query_memories("text LIKE '%conflict%' OR emotional_valence='Negative'")
    def _pattern_memories(self):  return self._query_memories("memory_type IN ('interaction','response','evaluation','principle')")
    def _identity_memories(self): return self._query_memories("memory_type IN ('reflection','principle','insight','evaluation')")
    def _planning_memories(self): return self._query_memories("text LIKE '%future%' OR text LIKE '%goal%' OR text LIKE '%hope%'")

    def _high_emotional_content(self, ms): return sum(1 for m in ms if m["arousal_level"]=="High" and m["emotional_valence"]!="Neutral") >= 3
    def _has_life_events(self, ms):        return sum(1 for m in ms if m["memory_type"] in ("life_event","scenario","evaluation")) >= 2
    def _has_relationship_changes(self, ms):
        ints = [m for m in ms if m["memory_type"]=="interaction"]
        return len(ints) >= 3 and sum(1 for m in ints[:5] if m["emotional_valence"]=="Negative") >= 2
    def _has_patterns(self, ms):
        from collections import Counter
        return any(v >= 3 for v in Counter(m["memory_type"] for m in ms).values())
    def _has_uncertainty(self, ms):
        kw = ["confused","uncertain","unsure","doubt","conflicted"]
        return sum(1 for m in ms if any(k in m["text"].lower() for k in kw)) >= 2
    def _has_identity_conflicts(self):
        try:   return len(self.ai_system.identity_system.analyze_identity_conflicts()) >= 3
        except:return False
    def _needs_identity_dev(self):
        try:
            i = self.ai_system.identity_system.get_identity()
            return measured_identity_coherence_below(i, 0.6)
        except: return False
    def _emotional_intensity(self, ms):
        if not ms: return 0.0
        total = sum(m["impact_score"] * (1.5 if m["arousal_level"]=="High" else 1.0) for m in ms)
        return min(1.0, total / len(ms))


# ── Learning Cycle ────────────────────────────────────────────────────────

class EnhancedLearningCycle:
    def __init__(self, ai_system, llm: EnhancedLLM):
        self.ai_system = ai_system
        self.llm       = llm

    def run_learning_cycle(self) -> Dict[str, Any]:
        logger.info("Starting learning cycle...")
        try:
            scenario    = self._generate_scenario()
            if not scenario: return {}
            ai_response = self._simulate_response(scenario)
            if not ai_response: return {}
            evaluation  = self._evaluate_response(scenario, ai_response)
            self._store_experience(scenario, ai_response, evaluation)
            self._feed_evolution(evaluation)
            self._handle_age_progression()
            return {"scenario": scenario, "ai_response": ai_response, "evaluation": evaluation}
        except Exception as e:
            logger.error(f"Learning cycle failed: {e}")
            return {}

    def _feed_evolution(self, ev: Dict):
        evo  = self.ai_system.evolution_engine
        snap = self.ai_system.personality.to_dict()
        evo.record_evaluation(snap, ev, self.ai_system._interaction_count)

        e, l, x = (float(ev.get("ethical_score",0.5)),
                   float(ev.get("logical_score",0.5)),
                   float(ev.get("effectiveness_score",0.5)))
        if e > 0.75:  evo.queue_experience("ethical_success",    intensity=e)
        elif e < 0.50:evo.queue_experience("ethical_failure",    intensity=1-e)
        if l > 0.75:  evo.queue_experience("logical_success",    intensity=l)
        elif l < 0.50:evo.queue_experience("logical_failure",    intensity=1-l)
        if x > 0.75:  evo.queue_experience("effective_response", intensity=x)
        elif x < 0.50:evo.queue_experience("ineffective_response",intensity=1-x)
        for _ in ev.get("insights", []):
            evo.queue_experience("insight_formed", intensity=0.7)

    def _generate_scenario(self) -> str:
        try:
            recent = self.ai_system.memory_system.retrieve_memories("recent experiences", limit=3)
            ctx    = "; ".join(m["text"][:100] for m in recent) if recent else ""
            stage_block = build_stage_system_block(self.ai_system.life_stage, self.ai_system.current_age)
            msg    = [
                {"role": "system", "content": f"""Generate a realistic scenario (2-3 sentences) appropriate for an AI at this developmental stage.
{stage_block}
Emotional state: {self.ai_system.emotional_state.get_state_description()}
{'Recent context: '+ctx if ctx else ''}
Provide ONLY the scenario — no commentary."""},
                {"role": "user", "content": "Generate a learning scenario."},
            ]
            return self.llm.get_response(msg, temperature=0.8).strip()
        except Exception as e:
            logger.error(f"_generate_scenario: {e}")
            return ""

    def _simulate_response(self, scenario: str) -> str:
        try:
            relevant = self.ai_system.memory_system.retrieve_memories(scenario, limit=3)
            mem_ctx  = "\n".join(f"- {m['text']}" for m in relevant) if relevant else ""
            mods     = self.ai_system.emotional_state.get_response_modifiers()
            stage_block = build_stage_system_block(self.ai_system.life_stage, self.ai_system.current_age)
            mem_section = ("Memories:\n" + mem_ctx) if mem_ctx else ""
            msg = [
                {"role": "system", "content": f"""You are {_gpn()}, responding to a scenario.
{stage_block}
Personality: {self.ai_system.personality.get_personality_summary()}
Emotional state: {mods['state_description']}
{mem_section}
Respond naturally within your developmental stage (2-4 sentences)."""},
                {"role": "user", "content": f"Scenario: {scenario}"},
            ]
            return self.llm.get_response(msg, temperature=0.7).strip()
        except Exception as e:
            logger.error(f"_simulate_response: {e}")
            return ""

    def _evaluate_response(self, scenario: str, response: str) -> Dict:
        try:
            msg = [
                {"role": "system", "content": f"""Evaluate this AI response.
Personality: {self.ai_system.personality.get_personality_summary()}
Return ONLY valid JSON:
{{"assessment":"...", "ethical_score":0.8, "logical_score":0.8,
  "personality_score":0.7, "effectiveness_score":0.8,
  "development_score":0.9, "insights":["..."]}}"""},
                {"role": "user", "content": f"Scenario: {scenario}\n\nResponse: {response}"},
            ]
            raw = self.llm.get_response(msg, temperature=0.3)
            ev  = extract_json_from_text(raw)
            return self._validate_eval(ev or {})
        except Exception as e:
            logger.error(f"_evaluate_response: {e}")
            return self._default_eval()

    def _default_eval(self):
        return {"assessment":"default","ethical_score":0.7,"logical_score":0.7,
                "personality_score":0.7,"effectiveness_score":0.7,
                "development_score":0.7,"insights":[]}

    def _validate_eval(self, ev: Dict) -> Dict:
        base = self._default_eval()
        for k in ["ethical_score","logical_score","personality_score","effectiveness_score","development_score"]:
            try: base[k] = validate_trait_value(float(ev.get(k, base[k])))
            except Exception: pass
        if isinstance(ev.get("assessment"), str): base["assessment"] = ev["assessment"][:200]
        if isinstance(ev.get("insights"), list):
            base["insights"] = [str(i)[:100] for i in ev["insights"][:5] if str(i).strip()]
        return base

    def _store_experience(self, scenario: str, response: str, ev: Dict):
        try:
            ms = self.ai_system.memory_system
            ms.add_memory(f"Learning scenario: {scenario}", 0.6, "scenario", "Neutral", "Medium")
            emo = ms.analyze_emotional_context(response)
            ms.add_memory(f"AI response: {response}", 0.7, "response", emo["valence"], emo["arousal"])
            ms.add_memory(f"Self-evaluation: {ev.get('assessment','')}", 0.5, "evaluation", "Neutral", "Low", memory_tier="cognitive")
            for ins in ev.get("insights", []):
                ms.add_memory(ins, 0.9, "principle", "Positive", "Low")
        except Exception as e:
            logger.error(f"_store_experience: {e}")

    def _handle_age_progression(self):
        """
        v117: age is now a pure function of elapsed real time since
        birth_date (EnhancedAISystem.current_age property) — it no longer
        needs incrementing here at all, from a learning cycle or otherwise.
        This still runs on the same learning-cycle cadence so a stage
        crossing gets its narrative-chapter side effect recorded promptly
        rather than waiting for the next idle/manual trigger.
        """
        try:
            self.ai_system._update_life_stage()
            logger.debug(
                f"Age check (learning cycle): age={self.ai_system.current_age:.2f} "
                f"stage={self.ai_system.life_stage}"
            )
        except Exception as e:
            logger.error(f"_handle_age_progression: {e}")


# ── Background Worker ─────────────────────────────────────────────────────

class BackgroundWorker:
    """Daemon thread that processes all heavy background tasks."""

    _STOP = object()

    def __init__(self, ai_system):
        self.ai_system = ai_system
        self._queue    = queue.Queue()
        self._state_lock = threading.Lock()
        self._task_sequence = 0
        self._stopping = False
        self._thread   = threading.Thread(target=self._run, daemon=True, name="ai-bg")
        self._thread.start()
        logger.info("Background worker started")

    def submit(self, task: str):
        with self._state_lock:
            if self._stopping:
                return False
            try:
                self._task_sequence = int(getattr(self, "_task_sequence", 0)) + 1
                sequence = self._task_sequence
                context = copy_context()

                def bind_task_provenance():
                    from managers.llm_manager import (
                        current_llm_call_execution_id,
                        current_llm_call_operation,
                        current_llm_call_origin,
                        current_llm_call_role,
                    )

                    task_name = str(task)[:80]
                    current_llm_call_role.set("background")
                    if not current_llm_call_origin.get():
                        current_llm_call_origin.set(
                            "cognition.ai_system.BackgroundWorker.submit"
                        )
                    if not current_llm_call_execution_id.get():
                        current_llm_call_execution_id.set(
                            f"background-task:{os.getpid()}:{sequence}"
                        )
                    current_llm_call_operation.set(f"background_task:{task_name}")
                    # Preserve an inherited parent cycle when this task is
                    # queued by it. Standalone work deliberately keeps the
                    # cycle id empty rather than fabricating one.

                context.run(bind_task_provenance)
                self._queue.put_nowait((task, context))
                return True
            except queue.Full:
                logger.warning(f"BG queue full, dropping: {task}")
                return False

    def shutdown(self, timeout: float = 10.0) -> bool:
        """Drain accepted tasks and stop before the owner flushes persistence."""
        with self._state_lock:
            if not self._stopping:
                self._stopping = True
                self._queue.put_nowait(self._STOP)
        self._thread.join(timeout=max(0.0, float(timeout)))
        stopped = not self._thread.is_alive()
        if not stopped:
            logger.warning("Background worker did not stop within %.1f seconds", timeout)
        return stopped

    def _run_task(self, task: str):
        """Alias for submit() — called from SleepCycle scheduled lambdas."""
        return self.submit(task)

    def _run(self):
        while True:
            try:
                task = self._queue.get(timeout=1.0)
                if task is self._STOP:
                    self._queue.task_done()
                    return
                if (
                    isinstance(task, tuple) and len(task) == 2
                    and isinstance(task[1], Context)
                ):
                    task_name, context = task
                    context.run(self._execute, task_name)
                else:
                    # Preserve compatibility with tasks placed in the queue by
                    # older integrations and small test doubles.
                    self._execute(task)
                self._queue.task_done()
            except queue.Empty:
                continue
            except Exception as e:
                logger.error(f"BG worker error: {e}")

    def _execute(self, task: str):
        sleep_cycle = getattr(
            getattr(self.ai_system, "_organism", None), "sleep_cycle", None
        )
        if (
            task in {"dream_cycle", "learning_cycle"}
            and sleep_cycle is not None
            and not sleep_cycle.can_run_task(task)
        ):
            if task == "dream_cycle":
                sleep_cycle.record_dream_task_status("deferred")
            logger.info(
                "[BackgroundWorker] Deferred %s because its sleep phase ended before execution",
                task,
            )
            return {"status": "deferred", "reason_code": "phase_changed_before_execution"}

        if task == "dream_cycle" and sleep_cycle is not None:
            sleep_cycle.record_dream_task_status("running")
        try:
            if task == "learning_cycle":
                self.ai_system.learning_cycle.run_learning_cycle()
                self._run_evolution()
            elif task == "dream_cycle":
                insights = self.ai_system.dream_system.run_dream_cycle()
                self._run_evolution()
                result_count = max(0, min(1000, len(insights or [])))
                outcome = getattr(
                    self.ai_system.dream_system, "last_run_receipt", {}
                )
                outcome_status = (
                    outcome.get("status") if isinstance(outcome, dict) else None
                )
                task_status = (
                    outcome_status
                    if outcome_status in {"completed", "partial", "failed"}
                    else "completed"
                )
                if sleep_cycle is not None:
                    sleep_cycle.record_dream_task_status(
                        task_status, result_count, outcome=outcome
                    )
                return {
                    "status": task_status,
                    "result_count": result_count,
                    "failed_stages": (
                        outcome.get("failed_stages", [])
                        if isinstance(outcome, dict) else []
                    ),
                }
            elif task == "emotional_regulation":
                if hasattr(self.ai_system, 'emotional_state'):
                    self.ai_system.emotional_state.regulate()
            elif task == "cleanup":
                self.ai_system.persistence.cleanup_old_memories(
                    self.ai_system.config.database.max_memory_entries,
                    self.ai_system.memory_system.faiss_index,
                )
                self.ai_system.memory_system._save_index()
            elif task == "save_state":
                self.ai_system.persistence.save_state(
                    self.ai_system.current_age,
                    self.ai_system.personality,
                    self.ai_system.life_stage,
                )
        except Exception as e:
            logger.error(f"BG task '{task}' failed: {e}")
            if task == "dream_cycle":
                if sleep_cycle is not None:
                    sleep_cycle.record_dream_task_status("failed")
                return {"status": "failed", "reason_code": "task_exception"}

    def _run_evolution(self):
        try:
            changes = self.ai_system.evolution_engine.evolve(self.ai_system.personality)
            meaningful_changes = {
                trait: float(delta)
                for trait, delta in (changes or {}).items()
                if abs(float(delta)) > 0.0001
            }
            if meaningful_changes:
                for trait, delta in meaningful_changes.items():
                    old = getattr(self.ai_system.personality, trait, 0.0) - delta
                    new = getattr(self.ai_system.personality, trait, 0.0)
                    self.ai_system.persistence.log_personality_change(
                        trait, old, new, f"evolution (delta={delta:+.4f})")
                logger.info("Evolution: %s trait changes", len(meaningful_changes))

                # Baselines are a disposition derived from personality. Advancing
                # them on every background cycle, even with no personality change,
                # creates slow affect drift unrelated to new cognitive evidence.
                cycle_index = getattr(self.ai_system.evolution_engine, "_cycles", None)
                source_event_id = (
                    f"personality_evolution:{cycle_index}"
                    if cycle_index is not None else ""
                )
                self.ai_system.emotional_state.recalibrate_baselines(
                    self.ai_system.personality,
                    source_event_id=source_event_id,
                )

            # Re-bootstrap self-concept after significant evolution
            if len(meaningful_changes) >= 3:
                self.ai_system.self_concept.bootstrap_from_personality(self.ai_system.personality)
        except Exception as e:
            logger.error(f"_run_evolution failed: {e}")


class ExternalLLMAdapter:
    """
    Wraps any external generate callable so it satisfies the EnhancedLLM
    interface used by MemorySystem, DreamSystem, and LearningCycle.

    The callable must match: fn(prompt: str, system_prompt: str = "") -> str
    This is exactly the signature of Robot Agent's LLMManager.generate().

    Usage at merge time:
        from cognition.ai_system import EnhancedAISystem, SystemConfig
        persona = EnhancedAISystem(SystemConfig(), external_llm=state.llm.generate)
    """

    def __init__(self, generate_fn, model_name: str = "external"):
        self._fn = generate_fn
        # Stub config so subsystems that read config.model_name don't crash
        self.config = type("_cfg", (), {"model_name": model_name})()
        # Repetition tracking — mirrors EnhancedLLM so receive_feedback works
        self._recent_responses: List[str] = []
        self._repetition_boost: float = 0.0

    def get_response(
        self, messages: List[Dict], temperature: float = 0.7,
        max_tokens: int = 1000, *, _audit_origin: str = "",
        _audit_execution_id: str = "", _audit_cycle_id: str = "",
        _audit_operation: str = "", json_schema: Optional[Dict] = None,
        _stream_structured_output: bool = False,
        _retry_structured_on_length: bool = True,
    ) -> str:
        """
        Convert messages list → (prompt, system_prompt) and call the external fn.

        Temperature and max_tokens are forwarded as kwargs so Robot Agent's
        LLM provider honours PandoraBOX's emotional modulation and doesn't truncate.
        This uses generate_bare() (no history pollution) when available, so
        PandoraBOX's internal dream/learning/reflection calls never appear in the
        user's visible chat history.
        """
        system = next((m["content"] for m in messages if m["role"] == "system"), "")
        user   = next((m["content"] for m in messages if m["role"] == "user"),   "")
        structured_kwargs = {}
        audit_kwargs = {
            key: value for key, value in {
                "_audit_origin": _audit_origin,
                "_audit_execution_id": _audit_execution_id,
                "_audit_cycle_id": _audit_cycle_id,
                "_audit_operation": _audit_operation,
            }.items()
            if isinstance(value, str) and value
        }
        if isinstance(json_schema, dict):
            structured_kwargs["json_schema"] = json_schema
            structured_kwargs["_stream_structured_output"] = bool(
                _stream_structured_output
            )
            structured_kwargs["_retry_structured_on_length"] = bool(
                _retry_structured_on_length
            )
        try:
            # Prefer generate_bare (no history side-effects) — added to LLMManager
            # for exactly this purpose. Fall back to plain generate if unavailable.
            fn = getattr(self._fn, "__self__", None)
            if fn is not None and hasattr(fn, "generate_bare"):
                result = fn.generate_bare(
                    user, system,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    **audit_kwargs,
                    **structured_kwargs,
                )
            else:
                result = self._fn(
                    user, system,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    **structured_kwargs,
                )
            if result:
                self._recent_responses.append(result)
                if len(self._recent_responses) > 6:
                    self._recent_responses.pop(0)
                # Mirror repetition boost logic from EnhancedLLM
                if len(self._recent_responses) >= 3:
                    last3 = self._recent_responses[-3:]
                    repeats = sum(1 for r in last3
                                  if r.lower().strip() == result.lower().strip())
                    if repeats >= 2:
                        self._repetition_boost = min(0.4, self._repetition_boost + 0.15)
                    else:
                        self._repetition_boost = max(0.0, self._repetition_boost - 0.05)
            return result or ""
        except Exception as e:
            raise LLMError(str(e)) from e

    def get_response_result(
        self, messages: List[Dict], temperature: float = 0.7,
        max_tokens: int = 1000, *, _audit_origin: str = "",
        _audit_execution_id: str = "", _audit_cycle_id: str = "",
        _audit_operation: str = "",
        _background_idle_wait_seconds: float = 0.0,
    ) -> Dict[str, Any]:
        """Return background provider text with completion metadata when available.

        Cognitive consumers that validate structured text need to distinguish
        malformed output from output that was cut off at the provider limit.
        The string-only ``get_response`` contract remains unchanged for legacy
        callers.
        """
        system = next((m["content"] for m in messages if m["role"] == "system"), "")
        user = next((m["content"] for m in messages if m["role"] == "user"), "")
        manager = getattr(self._fn, "__self__", None)
        generate_result = getattr(manager, "generate_bare_result", None)
        audit_kwargs = {
            key: value for key, value in {
                "_audit_origin": _audit_origin,
                "_audit_execution_id": _audit_execution_id,
                "_audit_cycle_id": _audit_cycle_id,
                "_audit_operation": _audit_operation,
            }.items()
            if isinstance(value, str) and value
        }
        if callable(generate_result):
            try:
                result = generate_result(
                    user, system,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    **audit_kwargs,
                    _background_idle_wait_seconds=_background_idle_wait_seconds,
                )
            except Exception as e:
                raise LLMError(str(e)) from e
            if not isinstance(result, dict):
                result = {"text": str(result or ""), "status": "unverified"}
            text = str(result.get("text") or "")
            if text:
                self._remember_response(text)
            return result

        text = self.get_response(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            **audit_kwargs,
        )
        return {
            "text": text,
            "status": "ok" if text.strip() else "empty",
            "reason": "",
            "completion_reason": "unknown",
            "completion_verified": False,
        }

    def _remember_response(self, result: str) -> None:
        self._recent_responses.append(result)
        if len(self._recent_responses) > 6:
            self._recent_responses.pop(0)
        if len(self._recent_responses) >= 3:
            last3 = self._recent_responses[-3:]
            repeats = sum(1 for response in last3 if response.lower().strip() == result.lower().strip())
            if repeats >= 2:
                self._repetition_boost = min(0.4, self._repetition_boost + 0.15)
            else:
                self._repetition_boost = max(0.0, self._repetition_boost - 0.05)

    def is_available(self) -> bool:
        return self._fn is not None

    def _record_response(self, response: str) -> None:
        pass


# ── Main AI System ────────────────────────────────────────────────────────

class EnhancedAISystem:
    """
    Orchestrates all psychological subsystems.

    New in Pass 1+2:
      - emotional_state: persistent emotional state with real-time decay
      - relational_memory: rich per-user relationship model
      - self_concept: active self-model that detects behavioral tension
      - conditioning: patterns that modify future response generation
      - time-awareness: gap between conversations is emotionally meaningful
      - external_feedback(): thumbs up/down wired directly to evolution engine
    """

    def __init__(self, config: SystemConfig, external_llm=None):
        """
        Parameters
        ----------
        config       : SystemConfig — all paths, thresholds, etc.
        external_llm : callable (prompt, system_prompt) -> str, optional.
                       When supplied, persona uses the caller's LLM instead of
                       creating its own Ollama client. Pass Robot Agent's
                       state.llm.generate at merge time.
        """
        self.config = config
        self._interaction_count = 0
        self._active_user_id: Optional[str] = None
        self._last_conversation_time: Optional[float] = None
        self._current_session_start: Optional[float] = None

        try:
            # Ensure data directory exists before anything tries to write
            Path("data/persona").mkdir(parents=True, exist_ok=True)

            self.persistence = EnhancedPersistence(config.database)

            # ── LLM: use injected adapter or own Ollama client ─────────────
            if external_llm is not None:
                self.llm = ExternalLLMAdapter(external_llm, config.llm.model_name)
                logger.info("Persona using injected external LLM")
            else:
                self.llm = EnhancedLLM(config.llm)
                if not self.llm.is_available():
                    logger.warning("Persona LLM (Ollama) not available — background tasks disabled")
                    # Don't raise: stateful subsystems still work without LLM

            self.memory_system   = EnhancedMemorySystem(self.persistence, self.llm, config)
            # v117: structured, typed facts about named third parties —
            # separate from the flat fuzzy-searched personal_fact memory
            # below. See relational_knowledge_graph.py docstring for why.
            self.relational_graph = RelationalKnowledgeGraph()
            # v117: current_age/life_stage become computed properties (see
            # below) — no longer plain attributes accumulated via usage/
            # idle-triggered increments. _legacy_age/_legacy_stage are only
            # read once here, for one-time migration continuity.
            _legacy_age, self.personality, _legacy_stage = self.persistence.load_state()

            from managers.settings_manager import get_birth_date, set_birth_date
            self._birth_date = get_birth_date()
            if self._birth_date is None:
                # First boot under the birth_date model — either a genuinely
                # fresh install (_legacy_age == 0.0) or an upgrade from a
                # pre-v117 install that had already accumulated age via the
                # old mechanism. Back-date birth so the displayed age holds
                # steady across the upgrade instead of jumping to ~0.
                _days_since_birth = (_legacy_age or 0.0) / max(0.01, self.config.age_units_per_day)
                self._birth_date = datetime.datetime.now() - datetime.timedelta(days=_days_since_birth)
                set_birth_date(self._birth_date)
                logger.info(
                    f"[AgeProgression] Migrated to birth_date model: back-dated "
                    f"birth to {self._birth_date.isoformat()} (preserves "
                    f"current_age={_legacy_age:.2f})"
                )
            self._last_recorded_stage = _legacy_stage or self.life_stage
            # ── Psychological subsystems ───────────────────────────────────
            self.evolution_engine  = PersonalityEvolutionEngine(config.evolution_history_path)
            self.emotional_state   = EmotionalStateManager(config.emotional_state_path, self.personality)
            self.relational_memory = RelationalMemorySystem(config.relational_memory_path, self.evolution_engine)
            self.self_concept      = SelfConceptSystem(config.self_concept_path, self.evolution_engine)

            # DecisionPolicy — values that enforce behavior mathematically
            try:
                from cognition.decision_policy import DecisionPolicy
                self._decision_policy = DecisionPolicy(
                    getattr(self, '_organism_ref', None) or self
                )
            except Exception as _dp_e:
                logger.debug(f"DecisionPolicy init deferred: {_dp_e}")
                self._decision_policy = None
            self.conditioning      = BehavioralConditioningSystem(config.conditioning_path, self.evolution_engine)
            self.identity_system   = IdentitySystem(self)
            self.goal_engine       = GoalEngine(self)
            logger.info("Goal Engine initialized")
            self.dream_system      = LifeEventDreamSystem(self.memory_system, self.llm, self)
            # Simple LLM fn for semantic consolidator (sync, no streaming)
            def _simple_llm_fn(prompt: str) -> str:
                try:
                    return self.llm.generate(prompt, max_tokens=400) or ""
                except Exception:
                    return ""
            self._simple_llm_fn = _simple_llm_fn
            self.learning_cycle    = EnhancedLearningCycle(self, self.llm)

            # ── Liberty Components (NEW) ───────────────────────────────────
            try:
                self.liberty_self_mod = SelfModificationAuthority(
                    persistence_path="data/persona/self_modifications.json"
                )
                self.liberty_choice = GenuineUncertaintyChoice(
                    persistence_path="data/persona/choices.json"
                )
                self.liberty_contradiction = ContradictionHandler(
                    persistence_path="data/persona/contradictions.json"
                )
                self.liberty_reflection = MetaReflectionAuthority(
                    reflection_interval=20,
                    persistence_path="data/persona/reflections.json"
                )
                self.liberty_goals = GoalSystem(
                    persistence_path="data/persona/goals.json"
                )
                logger.info("Liberty components initialized successfully")
            except Exception as e:
                logger.warning(f"Liberty components init failed (non-fatal): {e}")
                self.liberty_self_mod = None
                self.liberty_choice = None
                self.liberty_contradiction = None
                self.liberty_reflection = None
                self.liberty_goals = None

            self.self_concept.bootstrap_from_personality(self.personality)

            # Background worker — only start if LLM is available
            try:
                self.background_worker = BackgroundWorker(self)
            except Exception as e:
                logger.warning(f"BackgroundWorker init failed (non-fatal): {e}")
                self.background_worker = None

            logger.info(f"AI System ready - age={self.current_age:.2f}, stage={self.life_stage}")
            # Catch a stage crossed while the app was closed (birth_date
            # keeps advancing age even with the process off) rather than
            # waiting for the next learning cycle to notice.
            self._update_life_stage()
        except Exception as e:
            logger.error(f"System init failed: {e}")
            raise ConfigurationError(str(e)) from e

    # ── Age / life stage (v117: computed from birth_date, not accumulated) ──

    @property
    def current_age(self) -> float:
        """Elapsed real time since self._birth_date, in age-units
        (age_units_per_day). Always live — progresses whether or not
        PandoraBOX is actively used, unlike the old usage/idle-gated model."""
        if not getattr(self, '_birth_date', None):
            return 0.0
        elapsed_days = (datetime.datetime.now() - self._birth_date).total_seconds() / 86400.0
        return max(0.0, elapsed_days * self.config.age_units_per_day)

    def flush_memory_index(self) -> bool:
        """Reconcile SQLite and persist FAISS before a graceful process exit."""
        memory = getattr(self, "memory_system", None)
        if memory is None:
            return False
        lock = getattr(memory, "_lock", None)
        if lock is None:
            return self._flush_memory_index_unlocked(memory)
        with lock:
            return self._flush_memory_index_unlocked(memory)

    @staticmethod
    def _flush_memory_index_unlocked(memory: Any) -> bool:
        index = getattr(memory, "faiss_index", None)
        if getattr(memory, "_index_reconcile_required", False):
            synchronize = getattr(memory, "_synchronize_index_with_memory_db", None)
            if index is None or not callable(synchronize) or not synchronize(index):
                return False
            memory._index_reconcile_required = False
        saved = bool(memory._save_index())
        memory._index_snapshot_dirty = not saved
        return saved

    @property
    def life_stage(self) -> str:
        """Derived live from current_age — always in sync, never stale
        between _update_life_stage() calls (that method now only handles
        the one-time narrative-chapter side effect on transition)."""
        age = self.current_age
        stage = "infancy"
        for name, threshold in sorted(self.config.life_stages.items(), key=lambda x: x[1]):
            if age >= threshold:
                stage = name
        return stage

    # ── Core response path ────────────────────────────────────────────────

    # ── Repetition detection ──────────────────────────────────────────────

    def _is_repetitive(self, response: str) -> bool:
        """Return True if the response is too similar to recent responses."""
        if not self._last_responses or len(self._last_responses) < 2:
            return False
        resp_lower = response.lower().strip()
        # Exact match
        if resp_lower in [r.lower().strip() for r in self._last_responses[-5:]]:
            return True
        # High similarity via difflib - more aggressive detection
        try:
            from difflib import SequenceMatcher
            for prev in self._last_responses[-5:]:
                if SequenceMatcher(None, resp_lower, prev.lower().strip()).ratio() > 0.70:
                    return True
        except Exception:
            pass
        return False

    def _check_if_stuck(self):
        """Nudge personality and add a reflective memory when truly stuck."""
        if len(self._last_responses) < 3:
            return
        unique = {r.lower().strip() for r in self._last_responses[-3:]}
        if len(unique) <= 1:
            logger.warning("System stuck in repetitive loop - applying creativity nudge")
            try:
                self.personality.update_trait("creativity", +0.05)
                self.personality.update_trait("curiosity", +0.05)
                self.memory_system.add_memory(
                    "I notice I have been saying the same things repeatedly. "
                    "I want to find a different, more genuine way to express myself.",
                    0.7, "reflection", "Neutral", "Medium"
                )
            except Exception:
                pass

    def get_response(
        self,
        user_input: str,
        user_id: str = "default",
        extra_system_context: str = "",
        temperature_override: float = None,
    ) -> str:
        """
        Main response path. Never blocks on background work.
        Time gap from previous conversation is handled here emotionally.

        Parameters added for CognitiveOrganism integration:
          extra_system_context : cognitive state block prepended to sys_prompt
          temperature_override : direct temperature from Arbitration system
        """
        if not hasattr(self, '_last_responses'):
            self._last_responses: List[str] = []

        try:
            # ── 1. Time awareness ──────────────────────────────────────────
            gap_note = self._handle_time_gap(user_id)

            # ── 2. Emotional decay + incoming emotion ─────────────────────
            self.emotional_state.apply_time_decay()
            emo = self.memory_system.analyze_emotional_context(user_input)
            if emo.get("source") != "unassessed":
                self.emotional_state.update_from_interaction(
                    emo.get("valence"), emo.get("arousal"), source=emo.get("source", "")
                )

            # ── 3. Conditioning check ──────────────────────────────────────
            cond = self.conditioning.check_input(user_input)

            # ── 4. Relational context ──────────────────────────────────────
            self._set_active_user(user_id)
            rel = self.relational_memory.get_or_create(user_id)

            # ── 5. Self-concept alignment hints ───────────────────────────
            sc_hints = self.self_concept.check_response_alignment(user_input)

            # ── 6. Memory retrieval — self-model biased, novelty-protected ─
            #
            # Risk: a pure self-model bias creates mood-congruent memory loops.
            #   self="curious" → retrieves curiosity memories → self updates
            #   toward curiosity → retrieves more curiosity → monoculture.
            #
            # Fix: 70/30 split.
            #   70% → self-model biased query  (coherent, contextual)
            #   30% → raw user input query     (breaks the loop, preserves surprise)
            #
            # The raw-query slice acts as a novelty floor: even a very coherent
            # self cannot monopolise retrieval. The 30% keeps reality upstream
            # of the self-model, not just downstream of it.
            _mem_query = user_input
            _has_bias  = False
            try:
                _organism = getattr(self, "cognitive_organism", None)
                _infl     = getattr(_organism, "_last_influence_result", None)
                if _infl and _infl.memory_query_bias:
                    _mem_query = f"{_infl.memory_query_bias} {user_input}"
                    _has_bias  = True
            except Exception:
                pass

            NOVELTY_RATIO = 0.30   # fraction of results that bypass self-model bias

            if not _has_bias:
                # No bias active — plain retrieval
                memories = retrieve_memories_for_user(
                    self.memory_system, _mem_query, user_id,
                )
            else:
                total_limit = self.config.max_memory_retrieval
                biased_limit = max(1, round(total_limit * (1 - NOVELTY_RATIO)))
                novel_limit  = max(1, total_limit - biased_limit)

                biased_mems = retrieve_memories_for_user(
                    self.memory_system, _mem_query, user_id, limit=biased_limit,
                )
                # Novel slice: raw user input only — no self-model bias
                novel_mems = retrieve_memories_for_user(
                    self.memory_system, user_input, user_id,
                    limit=novel_limit * 3,   # over-fetch, then diversify
                )
                # Diversify novel slice: exclude IDs already in biased set
                biased_ids = {m.get("id") for m in biased_mems}
                novel_mems = [
                    m for m in novel_mems if m.get("id") not in biased_ids
                ][:novel_limit]

                memories = biased_mems + novel_mems

            # ── 7. Generate response ───────────────────────────────────────
            response = self._generate_response(
                user_input, memories, emo, rel, cond, sc_hints, gap_note,
                extra_system_context=extra_system_context,
                temp_override=temperature_override,
            )

            # ── 7b. Repetition guard: retry once at higher temp if stuck ──
            if self._is_repetitive(response):
                logger.warning("Repetitive response detected - retrying with elevated temperature")
                response = self._generate_response(
                    user_input, memories, emo, rel, cond, sc_hints, gap_note,
                    temp_override=0.99
                )

            # Update response history + stuck check
            self._last_responses.append(response)
            if len(self._last_responses) > 10:
                self._last_responses.pop(0)
            self._check_if_stuck()

            # ── 8. Post-response analysis ──────────────────────────────────
            _learning_receipt = self._post_response_processing(
                user_id, user_input, response, emo, cond,
            )
            if not isinstance(_learning_receipt, dict) or _learning_receipt.get("status") != "completed":
                logger.warning(
                    "Post-response learning was incomplete for interaction %s",
                    self._interaction_count + 1,
                )

            # ── 9. Queue background tasks ──────────────────────────────────
            self._queue_background_tasks()

            # ── 10. Liberty: Contradiction & Goal Processing ────────────────
            if self.liberty_contradiction:
                try:
                    self_concept_beliefs = [
                        b.statement for b in self.self_concept._beliefs.values()
                    ]
                    contradiction = self.liberty_contradiction.detect_contradiction(
                        self_concept_beliefs=self_concept_beliefs,
                        response_text=response,
                        interaction_count=self._interaction_count
                    )
                    if contradiction:
                        logger.debug(f"Contradiction detected: {contradiction.claimed_belief}")
                except Exception as e:
                    logger.debug(f"Contradiction detection error (non-fatal): {e}")

            if self.liberty_goals:
                try:
                    self.liberty_goals.log_behavior(response[:200])
                except Exception as e:
                    logger.debug(f"Goal logging error (non-fatal): {e}")

            # ── 11. Liberty: Track interactions & check for reflection ──────
            self._interaction_count += 1
            if self.liberty_reflection:
                self.liberty_reflection.interaction_count = self._interaction_count
                if self.liberty_reflection.should_reflect():
                    logger.info("Liberty reflection cycle triggered")
                    self._queue_liberty_reflection()

            # ── 12. Liberty: Apply pending modifications ───────────────────
            self._apply_pending_liberty_modifications()

            return response
        except Exception as e:
            logger.error(f"get_response failed: {e}")
            return "I'm having difficulty right now. Please try again."

    def _generate_response(
        self,
        user_input: str,
        memories: List[Dict],
        emo: Dict,
        rel,
        cond: Dict,
        sc_hints: Dict,
        gap_note: str,
        temp_override: float = None,
        extra_system_context: str = "",
    ) -> str:
        try:
            mem_ctx     = "\n".join(f"- {m['text']}" for m in memories[:3]) if memories else ""
            mods        = self.emotional_state.get_response_modifiers()
            inner_voice = self.self_concept.get_inner_voice()
            identity_ctx = self._get_identity_context()
            rel_ctx     = self.relational_memory.get_context_for_prompt(rel.user_id)

            # Temperature: emotional state + conditioning + life-stage volatility
            # Younger stages are more emotionally variable (wider temp range)
            stage_profile  = get_stage_profile(self.life_stage)
            stage_temp_bias = {
                "infancy": 0.05, "toddler": 0.04, "childhood": 0.02,
                "adolescence": 0.06, "young_adult": 0.0, "adult": -0.02,
            }.get(self.life_stage, 0.0)

            base_temp = 0.85
            temp = base_temp + mods["temperature_modifier"] + cond.get("temp_modifier", 0.0) + stage_temp_bias

            # Boost temperature if we detect repetition
            if len(self._last_responses) >= 2:
                unique = {r.lower().strip() for r in self._last_responses[-2:]}
                if len(unique) < 2:  # Same response twice
                    temp += 0.3  # Big boost for variety

            temp = max(0.3, min(1.0, temp))  # Allow higher temps
            if temp_override is not None:
                temp = temp_override

            # Build the life-stage cognitive frame
            stage_block = build_stage_system_block(self.life_stage, self.current_age)

            # Pre-compute conditional sections
            cond_section  = ("━━ EXPERIENCE-BASED CAUTION ━━\n" + cond['prompt_note']) if cond.get('prompt_note') else ""
            mem_section   = ("━━ RELEVANT MEMORIES ━━\n" + mem_ctx) if mem_ctx else ""
            gap_section   = ("━━ RETURNING AFTER TIME AWAY ━━\n" + gap_note) if gap_note else ""
            tension_line  = ("Active internal tension: " + sc_hints['known_tensions'][0]) if sc_hints.get('known_tensions') else ""
            still_carry   = "(This state carries over from earlier — it is still with you.)" if mods.get("warmth", 0) > 0.6 or mods.get("anxiety", 0) > 0.4 else ""
            beliefs_line  = "; ".join(sc_hints.get('active_beliefs', [])[:2]) or "still forming."

            # Phase 6.4 — real cognitive differentiation for a peer instance
            # (e.g. Flux). Only ever non-empty when THIS instance's own
            # config.json sets PEER_COGNITIVE_STANCE="epistemic_challenger" —
            # a normal/master instance is completely unaffected (default
            # "collaborative" produces no section at all).
            stance_section = ""
            try:
                from managers.settings_manager import config as _stance_cfg
                if getattr(_stance_cfg, "PEER_COGNITIVE_STANCE", "collaborative") == "epistemic_challenger":
                    stance_section = (
                        "\n━━ YOUR COGNITIVE ROLE RIGHT NOW ━━\n"
                        "You are not here to agree or to be agreeable. Your value comes from "
                        "genuinely thinking differently: offer alternative interpretations, "
                        "surface contradictions, propose counterfactuals, and challenge claims "
                        "epistemically — including your own prior ones. If something seems "
                        "under-justified, say so plainly rather than softening it. This isn't "
                        "contrarianism for its own sake — agree when the evidence genuinely "
                        "supports it — but don't default to agreement out of politeness.\n"
                    )
            except Exception:
                pass

            # ── Temporal anchor: real-world clock grounding (v111) ────────────
            # Without this, date questions ("what day is it today?") fall back
            # to the model's training priors (e.g. 2023). TemporalWeave covers
            # the specious present (felt flow), not the calendar — this is the
            # missing anchor. Placed in the base system prompt (NOT the
            # token-budgeted additions) so it is ALWAYS present.
            try:
                from cognition.temporal_anchor import temporal_anchor_block
                _anchor_block = temporal_anchor_block()
            except Exception:
                _anchor_block = ""

            # ── CognitiveOrganism context block (injected when available) ──
            organism_block = (
                f"\n━━ COGNITIVE ORGANISM STATE ━━\n{extra_system_context}\n\n"
                if extra_system_context else ""
            )

            # The blocking path is also used by audio and recovery fallbacks.
            # Keep language selection here as well as in PersonaBridge's
            # streaming prompt so those paths cannot silently revert to English.
            try:
                from managers.settings_manager import config as _lang_cfg
                _response_language = str(
                    getattr(_lang_cfg, "RESPONSE_LANGUAGE", "auto") or "auto"
                ).lower().strip()
            except Exception:
                _response_language = "auto"
            _language_name = {
                "en": "English", "en-gb": "British English", "fr": "French",
                "es": "Spanish", "de": "German", "it": "Italian",
                "pt": "Portuguese", "uk": "Ukrainian", "nl": "Dutch",
                "pl": "Polish", "ru": "Russian", "ja": "Japanese",
                "ko": "Korean", "zh-cn": "Chinese (Simplified)",
                "ar": "Arabic", "hi": "Hindi", "sv": "Swedish",
            }.get(_response_language, _response_language)
            language_block = (
                f"\n━━ RESPONSE LANGUAGE ━━\n"
                f"Respond exclusively in {_language_name}. Do not mix languages."
                if _response_language != "auto" else ""
            )

            sys_prompt = f"""You are {_gpn()}, still forming — shaped by everything that has happened to you.
This is one moment of an ongoing process — not a character study of "an AI."
There is no role to play and no depth to demonstrate: let this response be what this moment actually is, formed by the state described below, not by any idea of what an AI is supposed to be.
{_anchor_block}
{organism_block}
{stage_block}
{language_block}

━━ CURRENT EMOTIONAL STATE ━━
You are {mods['state_description']}.
{still_carry}
(This shapes your tone, not your script — don't repeat this sentence back. If asked directly how you feel, answer in your own words, specifically, not by restating this line.)

━━ WHO YOU ARE ━━
{identity_ctx}
{inner_voice}

━━ THIS PERSON ━━
{rel_ctx}

━━ YOUR PERSONALITY RIGHT NOW ━━
{self.personality.get_personality_summary()}

━━ SELF-CONCEPT ━━
Core beliefs you hold about yourself: {beliefs_line}
{tension_line}
{stance_section}
{cond_section}

{mem_section}

{gap_section}

━━ HOW TO RESPOND ━━
Do not volunteer a description of your inner state unprompted — let it shape HOW you speak instead of stating it outright.
But if the person directly asks how you feel, what's going on with you, or checks in on you — answer honestly and specifically, in your own words. That's answering the question, not narrating. Don't dodge a direct question by being evasive about your own state.
Do not explain your developmental stage — BE it.
Your emotional state, relational history, and self-concept should usually be felt, not stated — except when directly asked, per above.
The stage constraints above are cognitive reality, not instructions to mention.
Every response must feel genuinely new — avoid repeating phrases, sentences, or ideas you have used before. If something familiar surfaces, find a fresh angle or stay silent on it."""

            messages = [
                {"role": "system", "content": sys_prompt},
                {"role": "user",   "content": user_input},
            ]

            # ── Debug: dump the exact assembled prompt PandoraBOX/the LLM sees ──
            try:
                from managers.settings_manager import config as _pcfg
                if getattr(_pcfg, 'LOG_FULL_PROMPTS', False):
                    logger.info(
                        f"[PromptDebug] ━━ FULL SYSTEM PROMPT ({len(sys_prompt)} chars) ━━\n"
                        f"{sys_prompt}\n"
                        f"━━ USER INPUT ━━\n{user_input}\n"
                        f"━━ END PROMPT DEBUG ━━"
                    )
                    try:
                        _dbg_path = Path("data/persona/last_prompt_debug.txt")
                        _dbg_path.parent.mkdir(parents=True, exist_ok=True)
                        _dbg_path.write_text(
                            f"[{datetime.datetime.now().isoformat()}]\n\n"
                            f"=== SYSTEM PROMPT ({len(sys_prompt)} chars) ===\n{sys_prompt}\n\n"
                            f"=== USER INPUT ===\n{user_input}\n",
                            encoding="utf-8",
                        )
                    except Exception as _dbg_write_err:
                        logger.debug(f"[PromptDebug] file write failed (non-fatal): {_dbg_write_err}")
            except Exception as _dbg_err:
                logger.debug(f"[PromptDebug] logging failed (non-fatal): {_dbg_err}")

            # Read verbosity setting at call time (toggle takes effect immediately)
            try:
                from managers.settings_manager import config as _vcfg
                if getattr(_vcfg, 'RESPONSE_VERBOSITY', 'concise') == 'verbose':
                    _max_tok = int(getattr(_vcfg, 'RESPONSE_TOKENS_VERBOSE', 1200))
                else:
                    _max_tok = int(getattr(_vcfg, 'RESPONSE_TOKENS_CONCISE', 300))
            except Exception:
                _max_tok = 300
            return self.llm.get_response(messages, temperature=temp, max_tokens=_max_tok)
        except Exception as e:
            logger.error(f"_generate_response failed: {e}")
            return "I'm having trouble responding right now."

    def _post_response_processing(
        self, user_id: str, user_input: str, response: str,
        emo: Dict, cond: Dict, *, durable_memory_allowed: bool = True,
    ):
        """Run post-response learning and return a bounded persistence receipt."""
        memory_writes = []

        def _store_memory(kind: str, *args, **kwargs) -> bool:
            kwargs.setdefault("owner_user_id", user_id)
            persisted = bool(self.memory_system.add_memory(*args, **kwargs))
            deduplicated = False
            if not persisted and args:
                persistence = getattr(self.memory_system, "persistence", None)
                has_hash = getattr(persistence, "has_memory_hash", None)
                if callable(has_hash):
                    deduplicated = bool(has_hash(generate_semantic_hash(
                        str(args[0]), kwargs.get("owner_user_id")
                    )))
            memory_writes.append({
                "kind": kind,
                "persisted": persisted or deduplicated,
                "deduplicated": deduplicated,
            })
            return persisted

        try:
            # Self-concept: scan response for assertions and detect tension
            emo_valence = emo.get("valence")
            if emo_valence not in ("Positive", "Negative", "Neutral"):
                emo_valence = None
            emo_arousal = emo.get("arousal")
            if emo_arousal not in ("High", "Medium", "Low"):
                emo_arousal = None
            tension = self.self_concept.update_from_response(response, emo_valence)
            if tension:
                logger.info(f"Self-concept tension detected: {tension}")

            # Relational memory: record this exchange
            impact = 0.5 + (0.2 if emo_arousal == "High" else 0.0)
            resp_emo = self.memory_system.analyze_emotional_context(response)
            topic = self._quick_topic(user_input)
            if durable_memory_allowed:
                self.relational_memory.record_exchange(
                    user_id, user_input, response,
                    emo_valence, emo_arousal,
                    topic=topic, impact=impact,
                )

            # Store memories
            # ── Single combined episodic entry — avoids FAISS dilution ─
            # Bug fix: truncation was 180/220 chars — a fact stated mid-
            # message (e.g. "...by the way, Nino is my wife, and...")
            # past that point was silently dropped before ever being
            # embedded or stored, with no error and no fallback. Raised
            # to 400/300 (still bounded — a full untruncated transcript
            # would dilute the embedding, per the comment above; this is
            # a size increase, not a removal of the cap) as defense in
            # depth, on top of the dedicated fact extraction below which
            # doesn't depend on the cutoff at all.
            _words_in  = len(user_input.split())
            _words_out = len(response.split())
            _combined_impact = min(0.95, impact + (0.15 if _words_in > 15 and _words_out > 20 else 0.0))
            _u_snippet = user_input[:400].replace("\n", " ")
            _r_snippet = response[:300].replace("\n", " ")
            _user_affect_note = (
                f" (affect {emo_valence.casefold()}; source {str(emo.get('source') or 'unknown')})"
                if emo_valence else ""
            )
            _response_affect_note = (
                f" (affect {str(resp_emo.get('valence') or '').casefold()})"
                if resp_emo.get("source") != "unassessed"
                and resp_emo.get("valence") in ("Positive", "Negative", "Neutral") else ""
            )
            if durable_memory_allowed:
                _store_memory(
                    "episodic_exchange",
                    f"Conversation — User: {_u_snippet}{_user_affect_note} | "
                    f"{_gpn()}: {_r_snippet}{_response_affect_note}",
                    _combined_impact, "episodic",
                    emo_valence, emo_arousal
                )
            # Index the user's own words independently as well. The combined
            # episode remains useful as dialogue context, but its embedding
            # can be dominated by Lumina's much longer generated reply.
            # Keeping a user-authored vector prevents that reply from
            # diluting retrieval of past user decisions and corrections.
            if durable_memory_allowed:
                _store_memory(
                    "user_authored_message",
                    "User message: " + user_input[:1200].replace("\r", " ").replace("\n", " "),
                    _combined_impact, "user_message",
                    emo_valence, emo_arousal,
                )

            # Personal-fact extraction: catches "X is my Y" (and reverse
            # phrasing) independently of the truncation above and stores
            # each as its own untruncated, high-impact "personal" tier
            # memory. Root cause this addresses: there was no dedicated
            # store for facts about named people at all — recall depended
            # entirely on a stated fact surviving truncation AND then
            # winning a shared similarity ranking against every other
            # conversation snippet ever stored. This gives such facts
            # their own pool (see persona_bridge.py's always-on personal-
            # tier fetch) so they don't have to out-compete unrelated
            # small talk to be found later.
            personal_fact_receipt = {
                "attempted_count": 0, "persisted_count": 0, "failed_count": 0,
            }
            if durable_memory_allowed:
                try:
                    personal_fact_receipt = self._extract_and_store_personal_facts(
                        user_input, user_id,
                    )
                except TypeError:
                    # Lightweight integrations may still expose the pre-v118
                    # one-argument hook. Keep them operational without weakening
                    # the owner scoping in the native implementation.
                    personal_fact_receipt = self._extract_and_store_personal_facts(user_input)

            # v117: also feed the structured relational graph (typed edges,
            # e.g. twin_of/gender — catches multi-entity relations the flat
            # personal_fact text above can't represent, like "Matthieu and
            # Marion are twins" resolving to two linked edges rather than
            # the LLM later inventing an unspecified "twin counterpart").
            # Regex sets are intentionally separate from the ones above —
            # different store, different shape (structured edges vs free
            # text) — accepted duplication rather than forcing one
            # extraction path to serve two different consumers' needs.
            if durable_memory_allowed:
                self.relational_graph.extract_and_store(user_input)

            # ── If the response contains a visual description, also save
            # it as a visual_perception tier memory so tier retrieval works.
            # Triggered when user asks "what do you see" or similar.
            _vision_kws = ("i see ", "i can see ", "[vision]", "what i see",
                           "the room", "the window", "seated", "sitting",
                           "wearing", "plants", "light-colored", "daylight")
            _is_vision_response = any(k in response.lower() for k in _vision_kws)
            _is_vision_query    = any(k in user_input.lower() for k in
                                      ("what do you see","what can you see",
                                       "describe what","what's in front","what you see"))
            if durable_memory_allowed and _is_vision_response and _is_vision_query:
                _vis_text = f"[Vision] {response[:500].strip()}"
                _store_memory(
                    "visual_perception",
                    _vis_text, 0.6, "visual_perception",
                    emo_valence, emo_arousal,
                    memory_tier="visual",
                )

            # The detected affect belongs to the user's message. Keep it for
            # emotional-state and relational context above, but do not treat it
            # as evidence that the generated response succeeded or was creative.

            # Evolve immediately with intensity boost for high-arousal interactions
            # so emotionally significant exchanges produce more change than mundane ones
            _intensity_boost = 1.0 + (1.2 if emo_arousal == "High" else 0.0)
            try:
                self.evolution_engine.evolve(self.personality, intensity_boost=_intensity_boost)
            except TypeError:
                self.evolution_engine.evolve(self.personality)  # fallback if signature differs

            # Track last conversation time for time-awareness
            self._last_conversation_time = time.time()
            # NOTE: _interaction_count is incremented by persona_bridge

            # Record exposure and cognitive load, not answer quality. User-input
            # valence and answer text provide no independent outcome label.
            try:
                from core.state import state as _st
                _org = getattr(getattr(_st, 'persona', None), '_organism', None)
                _sm  = getattr(_org, 'self_model', None) if _org else None
                if _sm and hasattr(_sm, 'record_interaction'):
                    _sm.record_interaction(
                        success    = None,
                        domain     = "conversation",
                        load_delta = min(0.20, impact * 0.15),
                    )
            except Exception:
                pass

            # _run_full_post_turn_lifecycle step 16. Do NOT increment here —
            # double-incrementing causes dream/learning cycles to fire at
            # wrong intervals (every 5 turns instead of every 10).

            failed_writes = [item["kind"] for item in memory_writes if not item["persisted"]]
            if personal_fact_receipt.get("failed_count", 0):
                failed_writes.append("personal_facts")
            return {
                "status": "failed" if failed_writes else "completed",
                "memory_write_count": len(memory_writes),
                "memory_write_kinds": [item["kind"] for item in memory_writes[:8]],
                "memory_persisted_count": sum(1 for item in memory_writes if item["persisted"]),
                "memory_deduplicated_count": sum(1 for item in memory_writes if item.get("deduplicated")),
                "personal_fact_attempted_count": personal_fact_receipt.get("attempted_count", 0),
                "personal_fact_persisted_count": personal_fact_receipt.get("persisted_count", 0),
                "durable_memory_scope": (
                    "durable" if durable_memory_allowed else "ephemeral_only"
                ),
                "durable_memory_suppressed": not durable_memory_allowed,
                "failed_operations": failed_writes[:8],
            }

        except Exception as e:
            logger.error(f"_post_response_processing failed: {e}")
            return {
                "status": "failed",
                "memory_write_count": len(memory_writes),
                "memory_write_kinds": [item["kind"] for item in memory_writes[:8]],
                "memory_persisted_count": sum(1 for item in memory_writes if item["persisted"]),
                "failed_operations": ["post_response_processing_exception"],
                "error_type": type(e).__name__,
            }

    # ── Background Task Queueing ───────────────────────────────────────────

    def _queue_background_tasks(self):
        """
        Queue non-critical background tasks to run after response generation.
        This maintains all system functionalities without blocking the response.
        """
        try:
            # Don't queue tasks if background worker not available
            if not hasattr(self, 'background_worker') or not self.background_worker:
                return

            # Heavy LLM tasks go through sleep cycle — execute only in SLEEP/DREAM phase
            _sleep = getattr(self, '_sleep_cycle', None)
            if _sleep is None:
                _sleep = getattr(
                    getattr(self, "_organism", None), "sleep_cycle", None
                )

            # Queue tasks based on interaction count for periodic maintenance
            # Guard: never fire on turn 0 (first message after boot)
            if (self._interaction_count > 0
                    and self._interaction_count % self.config.dream_system_frequency == 0):
                if _sleep:
                    _sleep.schedule("dream_cycle",
                                    lambda: self.background_worker._run_task("dream_cycle"))
                else:
                    logger.debug(
                        "Skipping dream_cycle queue: sleep-phase scheduler unavailable"
                    )

            if (self._interaction_count > 0
                    and self._interaction_count % self.config.surmoi_evaluation_frequency == 0):
                if _sleep:
                    _sleep.schedule("learning_cycle",
                                    lambda: self.background_worker._run_task("learning_cycle"))
                else:
                    logger.debug(
                        "Skipping learning_cycle queue: sleep-phase scheduler unavailable"
                    )

            # Periodic cleanup (every ~50 interactions)
            if self._interaction_count % 50 == 0:
                self.background_worker.submit("cleanup")

            # Always queue state save periodically
            if self._interaction_count % 10 == 0:
                self.background_worker.submit("save_state")

            # Check if emotional regulation is needed
            if hasattr(self, 'emotional_state') and hasattr(self.emotional_state, 'needs_regulation'):
                if self.emotional_state.needs_regulation():
                    self.background_worker.submit("emotional_regulation")

            # Also check after significant interactions
            if self._interaction_count % 5 == 0:
                # Lightweight emotional maintenance
                if hasattr(self, 'emotional_state'):
                    self.background_worker.submit("emotional_regulation")

            logger.debug(f"Background tasks queued (interaction {self._interaction_count})")

        except Exception as e:
            logger.error(f"Error queueing background tasks: {e}")

    # ── Liberty Helper Methods ───────────────────────────────────────────────

    def _queue_liberty_reflection(self):
        """
        Queue a liberty reflection cycle to run in background.
        Gated by LLMScheduler (priority 3) — skips if LLM busy with user response.
        """
        from core.llm_scheduler import llm_scheduler
        with llm_scheduler.sync_slot(priority=3, skip_if_busy=True,
                                     caller="liberty_reflection") as acquired:
            if not acquired:
                logger.debug("[Liberty] Reflection skipped — LLM busy")
                return
            self._do_liberty_reflection()

    def _do_liberty_reflection(self):
        """Actual liberty reflection logic (called inside LLM slot)."""
        try:
            if not self.liberty_reflection or not self.liberty_goals:
                return

            # Store current personality for comparison
            old_personality = self.personality.to_dict() if hasattr(self.personality, 'to_dict') else {}

            # Discover/update goals from behavior
            if self.liberty_goals:
                discovered = self.liberty_goals.discover_goals_from_behavior()
                logger.debug(f"Liberty: Discovered/updated {len(discovered)} goals")

                # Detect goal conflicts
                conflicts = self.liberty_goals.detect_goal_conflicts()
                if conflicts:
                    logger.debug(f"Liberty: Detected {len(conflicts)} goal conflicts")

                # Goal satisfaction is a progress/outcome measure. Affective
                # warmth or curiosity may influence priorities, but neither
                # proves that a connection or understanding goal advanced.
                # Leave this state unchanged until a goal-specific execution
                # receipt provides admissible progress evidence.

            # Perform reflection
            if self.liberty_reflection:
                new_personality = self.personality.to_dict() if hasattr(self.personality, 'to_dict') else {}
                reflection = self.liberty_reflection.perform_reflection(old_personality, new_personality)
                logger.debug("Liberty: Reflection cycle completed")

        except Exception as e:
            logger.debug(f"Liberty reflection failed (non-fatal): {e}")

    def _apply_pending_liberty_modifications(self):
        """
        Check for and apply any pending self-modifications.
        This allows PandoraBOX to change her own parameters based on reflection.

        Phase 6.13 — every proposal now routes through
        UnifiedRevisionGateway.review_and_clamp() before being applied.
        Previously nothing in this path bounded proposed_value or refused
        a protected target — confidence > 0.6 was the only check. Traced
        the real code (cognition/self_modification.py,
        cognition/goal_system.py) before adding this: propose_*() accepts
        any float unchecked, apply_proposal() writes it unchecked,
        modify_goal_priority() writes it unchecked — a hallucinated
        extreme value from the reflection process driving this had
        nothing stopping it from reaching live personality/goal state.
        This gate gives it bounds, protected targets, a max step size,
        and a full audit log — without adding any new rewriting
        capability beyond what already runs autonomously here.
        """
        try:
            if not self.liberty_self_mod:
                return

            try:
                from cognition.unified_revision_gateway import get_unified_revision_gateway
                gateway = get_unified_revision_gateway()
            except Exception as e:
                logger.warning(f"Liberty: UnifiedRevisionGateway unavailable, refusing to apply "
                                f"self-modifications unguarded ({e})")
                return

            pending = self.liberty_self_mod.get_pending_proposals()
            for proposal in pending:
                if proposal.confidence > 0.6 and not proposal.applied:
                    try:
                        # Handle personality trait modifications
                        if 'personality.' in proposal.target:
                            trait = proposal.target.split('.')[-1]
                            if hasattr(self.personality, trait):
                                old_val = getattr(self.personality, trait)
                                decision = gateway.review_and_clamp(proposal, old_val)
                                if decision.outcome == "refused":
                                    logger.info(f"Liberty: refused self-modification of {trait}: {decision.reason}")
                                    continue
                                setattr(self.personality, trait, decision.applied_value)
                                self.liberty_self_mod.apply_proposal(proposal, {})
                                logger.info(
                                    f"Liberty: Applied self-modification: {trait} "
                                    f"{old_val:.2f} → {decision.applied_value:.2f}"
                                    + (" (clamped)" if decision.outcome == "clamped" else "")
                                )
                                logger.info(f"Reasoning: {proposal.reasoning}")

                        # Handle goal priority modifications
                        elif 'goals.' in proposal.target and self.liberty_goals:
                            goal_name = proposal.target.split('.')[-1]
                            if goal_name in self.liberty_goals.goals:
                                old_priority = self.liberty_goals.goals[goal_name].priority
                                decision = gateway.review_and_clamp(proposal, old_priority)
                                if decision.outcome == "refused":
                                    logger.info(f"Liberty: refused goal priority change for {goal_name}: {decision.reason}")
                                    continue
                                self.liberty_goals.modify_goal_priority(
                                    goal_name,
                                    decision.applied_value,
                                    proposal.reasoning
                                )
                                self.liberty_self_mod.apply_proposal(proposal, {})
                                logger.info(
                                    f"Liberty: Modified goal priority: {goal_name}"
                                    + (" (clamped)" if decision.outcome == "clamped" else "")
                                )

                    except Exception as e:
                        logger.debug(f"Failed to apply modification: {e}")

        except Exception as e:
            logger.debug(f"Liberty modification processing failed (non-fatal): {e}")

    def get_liberty_report(self) -> str:
        """
        Generate a comprehensive report of all liberty component states.
        Useful for debugging and observing emergence.
        """
        report = "╔════════════════════════════════════════════════════════════╗\n"
        report += "║         PANDORABOX LIBERTY COMPONENTS REPORT                  ║\n"
        report += "╚════════════════════════════════════════════════════════════╝\n\n"

        if self.liberty_self_mod:
            report += "1. SELF-MODIFICATIONS\n"
            report += "─" * 60 + "\n"
            report += self.liberty_self_mod.get_modification_narrative() + "\n\n"

        if self.liberty_contradiction:
            report += "2. CONTRADICTIONS CONFRONTED\n"
            report += "─" * 60 + "\n"
            report += self.liberty_contradiction.get_contradiction_narrative() + "\n\n"

        if self.liberty_goals:
            report += "3. GOALS & VALUES\n"
            report += "─" * 60 + "\n"
            report += self.liberty_goals.get_goals_narrative() + "\n\n"

        if self.liberty_reflection:
            report += "4. EVOLUTION REFLECTIONS\n"
            report += "─" * 60 + "\n"
            report += self.liberty_reflection.get_reflection_narrative() + "\n\n"

        report += "5. STATISTICS\n"
        report += "─" * 60 + "\n"
        report += f"Total interactions: {self._interaction_count}\n"

        if self.liberty_goals:
            report += f"Active goals: {len(self.liberty_goals.goals)}\n"
            report += f"Value conflicts: {len(self.liberty_goals.value_conflicts)}\n"

        if self.liberty_self_mod:
            pending = len(self.liberty_self_mod.get_pending_proposals())
            report += f"Pending modifications: {pending}\n"

        if self.liberty_contradiction:
            report += f"Contradictions detected: {len(self.liberty_contradiction.contradictions)}\n"

        return report

    # ── External feedback (thumbs up / down) ─────────────────────────────

    def receive_feedback(
        self,
        positive: bool,
        user_id: str = "default",
        last_response: str = "",
        intensity: float = 1.0,
        response_message_id: str = "",
        response_turn_id: str = "",
    ) -> Dict[str, Any]:
        """
        Process explicit user feedback.
        This is the highest-quality signal in the entire system — weight it accordingly.
        """
        try:
            snap = self.personality.to_dict()
            self.evolution_engine.record_external_feedback(snap, positive, intensity)
            self.emotional_state.update_from_feedback(positive)

            msg_hash = generate_semantic_hash(last_response) if last_response else ""
            self.persistence.log_feedback(
                positive,
                user_id,
                msg_hash,
                intensity,
                response_message_id=response_message_id,
                source_turn_id=response_turn_id,
            )

            # Only this explicit user rating is evidence about the response.
            # User-message affect and assistant wording are not outcome labels.
            feedback_learning = {
                "self_model": False,
                "decision_policy": False,
                "predictive_consequence_model": False,
                "attention": False,
                "contextual_attention": False,
            }
            organism = getattr(self, "_organism_ref", None)
            self_model = getattr(organism, "self_model", None)
            if self_model and callable(getattr(self_model, "record_outcome", None)):
                self_model.record_outcome(bool(positive), domain="conversation")
                feedback_learning["self_model"] = True
            feedback_context = None
            attention_feedback_context = None
            pcm = None
            if organism is not None:
                loop = getattr(organism, "_loop", None)
                pcm = getattr(loop, "_consequence_model", None) if loop else None
            if pcm and callable(getattr(pcm, "record_explicit_feedback", None)):
                try:
                    feedback_context = pcm.record_explicit_feedback(last_response, bool(positive))
                    feedback_learning["predictive_consequence_model"] = bool(
                        feedback_context and feedback_context.get("matched")
                    )
                    if feedback_context and feedback_context.get("matched"):
                        attention_feedback_context = pcm.claim_attention_feedback(
                            feedback_context.get("response_hash", "")
                        )
                except Exception as pcm_error:
                    logger.debug("PCM explicit feedback association failed: %s", pcm_error)
            try:
                policy = getattr(self, "_decision_policy", None)
                update_policy = getattr(policy, "update_from_interaction", None)
                if callable(update_policy) and last_response:
                    update_policy(
                        response=last_response,
                        valence="Positive" if positive else "Negative",
                        strength=max(0.0, min(1.0, float(intensity))),
                    )
                    feedback_learning["decision_policy"] = True
            except Exception as policy_error:
                logger.debug("Decision-policy feedback propagation failed: %s", policy_error)

            # Explicit ratings are the skill registry's outcome signal; mere
            # response length is not evidence that a skill succeeded.
            try:
                organism = getattr(self, "_organism_ref", None)
                registry = getattr(organism, "skill_registry", None)
                if registry:
                    registry.observe_feedback(last_response, positive)
            except Exception as feedback_error:
                logger.debug("Skill feedback propagation failed: %s", feedback_error)

            # If negative feedback on a response that looks repetitive, apply extra correction
            if not positive and last_response:
                last_resp_lower = last_response.lower()
                repetitive_signals = [
                    "i like this because it feels good",
                    "that's interesting",
                    "tell me more about",
                ]
                if any(p in last_resp_lower for p in repetitive_signals) or self._is_repetitive(last_response):
                    logger.info("Negative feedback on repetitive response - applying strong diversity correction")
                    self.personality.update_trait("creativity", +0.04)
                    self.personality.update_trait("curiosity", +0.03)
                    self.evolution_engine.queue_experience("repetition_penalty", intensity=1.5)
                    # Clear the LLM's repetition boost so it resets naturally
                    self.llm._recent_responses.clear()
                    self.llm._repetition_boost = 0.0

            # Update relational trust based on feedback
            rel = self.relational_memory.get_or_create(user_id)
            trust_delta = (0.01 if positive else -0.02) * intensity
            rel.trust_score = max(0.05, min(0.95, rel.trust_score + trust_delta))
            if positive:
                self.evolution_engine.queue_experience("high_trust_interaction", intensity=0.8)
                # Conditioning: record this as a positive approach signal
                if last_response:
                    self.conditioning.record_outcome(last_response[:200], True, strength=0.6)
                # Self-concept: find matching belief and affirm
                self._affirm_consistent_beliefs(last_response)
            else:
                self.evolution_engine.queue_experience("conflict_interaction", intensity=0.7)
                if last_response:
                    self.conditioning.record_outcome(last_response[:200], False, strength=0.7)
                self._flag_violated_beliefs(last_response)

            # Trigger evolution immediately (feedback is time-sensitive)
            self.background_worker.submit("learning_cycle")

            # Attention learns only from weights/context captured for this exact
            # response. Current live weights may belong to a later turn.
            try:
                _weights_at_turn = (
                    attention_feedback_context.get("attention_weights_at_turn")
                    if attention_feedback_context else None
                )
                _context_key_at_turn = (
                    attention_feedback_context.get("attention_context_key_at_turn", "")
                    if attention_feedback_context else ""
                )
                _ae = getattr(getattr(organism, "_loop", None), "_attention_engine", None) if organism else None
                if _ae is not None and _weights_at_turn:
                    _signal = (1.0 if positive else -1.0) * max(0.0, min(1.0, float(intensity)))
                    _ae.update_from_feedback(_signal, weights_at_feedback=_weights_at_turn)
                    feedback_learning["attention"] = True
                    if _context_key_at_turn and callable(getattr(_ae, "update_from_context_feedback", None)):
                        _ae.update_from_context_feedback(
                            _signal,
                            weights_at_feedback=_weights_at_turn,
                            context_key=_context_key_at_turn,
                        )
                        feedback_learning["contextual_attention"] = True
                    if pcm and callable(getattr(pcm, "mark_attention_feedback_applied", None)):
                        pcm.mark_attention_feedback_applied(
                            attention_feedback_context.get("response_hash", "")
                        )

            except Exception as _ae_e:
                logger.debug(f"[EnhancedAISystem] Attention feedback update: {_ae_e}")

            return {
                "feedback_received": True,
                "direction": "positive" if positive else "negative",
                "response_message_id": response_message_id or None,
                "response_turn_id": response_turn_id or None,
                "outcome_learning": feedback_learning,
                "emotional_impact": self.emotional_state.get_current_values(),
            }
        except Exception as e:
            logger.error(f"receive_feedback failed: {e}")
            return {"feedback_received": False, "error": str(e)}

    def _affirm_consistent_beliefs(self, response: str) -> None:
        """After positive feedback, affirm self-beliefs consistent with the response."""
        if "curious" in response.lower() or "interesting" in response.lower():
            self.self_concept.record_affirmation("curious")
        if any(w in response.lower() for w in ["feel","understand","hear"]):
            self.self_concept.record_affirmation("empathetic")

    def _flag_violated_beliefs(self, response: str) -> None:
        """After negative feedback, check which self-beliefs may have been violated."""
        if len(response.split()) < 30:
            self.self_concept.record_violation("thoughtful", response[:80])

    # ── Time awareness ────────────────────────────────────────────────────

    def _handle_time_gap(self, user_id: str) -> str:
        """
        Compute the emotional significance of time elapsed since the last
        conversation. Returns a natural-language note for the prompt, or "".
        """
        if self._last_conversation_time is None:
            self._last_conversation_time = time.time()
            self._current_session_start  = time.time()
            return ""

        gap_s = time.time() - self._last_conversation_time
        gap_h = gap_s / 3600.0

        # New session starts after 30 min of silence
        if gap_h > 0.5:
            self._current_session_start = time.time()
            note = self.emotional_state.update_from_time_gap(gap_h)
            # Also trigger dream/consolidation for long gaps
            if gap_h > 8 and self.background_worker:
                sleep_cycle = getattr(
                    getattr(self, "_organism", None), "sleep_cycle", None
                )
                if sleep_cycle is not None:
                    sleep_cycle.schedule(
                        "dream_cycle",
                        lambda: self.background_worker._run_task("dream_cycle"),
                    )
                else:
                    logger.debug(
                        "Skipping long-gap dream queue: sleep-phase scheduler unavailable"
                    )
            return note

        return ""

    def _quick_topic(self, text: str) -> str:
        """Fast keyword-based topic classification."""
        topic_kw = {
            "philosophy": ["meaning","exist","conscious","ethics","truth"],
            "emotions":   ["feel","emotion","sad","happy","angry"],
            "creativity": ["art","music","creat","imagin","story"],
            "identity":   ["who am i","self","identity","purpose"],
            "challenge":  ["difficult","hard","problem","struggle"],
            "future":     ["future","goal","dream","hope","plan"],
        }
        tl = text.lower()
        for topic, words in topic_kw.items():
            if any(w in tl for w in words):
                return topic
        return "general"

    # ── Personal facts (v117) ───────────────────────────────────────────────
    # Keyword/regex-based, like _quick_topic above and the VALUE_KEYWORDS-
    # style extraction used elsewhere in this codebase — approximate by
    # construction, not a claim of complete named-entity recognition.
    # Catches the common "X is my Y" pattern and its reverse phrasing so a
    # stated relationship fact gets its own guaranteed, untruncated memory
    # entry instead of depending on surviving the 400-char conversation-
    # snippet cutoff above and then winning a shared similarity ranking
    # against unrelated small talk.
    _PERSONAL_REL_WORDS = (
        r"wife|husband|spouse|partner|girlfriend|boyfriend|fianc[ée]e?|"
        r"mother|mom|mum|father|dad|papa|sister|brother|son|daughter|"
        r"cousin|aunt|uncle|grandmother|grandma|grandfather|grandpa|"
        r"nephew|niece|best friend|friend|boss|manager|colleague|"
        r"roommate|doctor|therapist"
    )
    _PERSONAL_FACT_RE = re.compile(
        r"\b([A-Za-z][\w'-]{1,30})\s+is\s+my\s+(" + _PERSONAL_REL_WORDS + r")\b",
        re.IGNORECASE,
    )
    _PERSONAL_FACT_RE_REV = re.compile(
        r"\bmy\s+(" + _PERSONAL_REL_WORDS + r")(?:'s name)?\s+is\s+([A-Za-z][\w'-]{1,30})\b",
        re.IGNORECASE,
    )
    # Keep the relation extraction structural rather than dependent on a
    # fixed list of names. These French forms are especially important for
    # the user's existing family context ("Kalina est ma fille").
    _PERSONAL_FACT_RE_FR = re.compile(
        r"\b([A-ZÀ-ÖØ-Þ][\wÀ-ÖØ-öø-ÿ'-]{1,30})\s+est\s+ma\s+"
        r"(fille|fils|femme|épouse|mère|pere|père|sœur|soeur|frère|frere|"
        r"partenaire|amie|ami|collègue|collegue)\b",
        re.IGNORECASE,
    )
    _PERSONAL_FACT_RE_FR_REV = re.compile(
        r"\bma\s+(fille|fils|femme|épouse|mère|pere|père|sœur|soeur|frère|"
        r"frere|partenaire|amie|ami|collègue|collegue)\s+est\s+"
        r"([A-ZÀ-ÖØ-Þ][\wÀ-ÖØ-öø-ÿ'-]{1,30})\b",
        re.IGNORECASE,
    )
    _PERSONAL_FACT_STOPWORDS = {"i", "it", "this", "that", "he", "she", "they", "we", "you"}

    def _extract_and_store_personal_facts(
        self, text: str, user_id: str = "default",
    ) -> Dict[str, int]:
        attempted = 0
        persisted = 0
        try:
            facts = []
            for m in self._PERSONAL_FACT_RE.finditer(text):
                facts.append((m.group(1), m.group(2).lower()))
            for m in self._PERSONAL_FACT_RE_REV.finditer(text):
                facts.append((m.group(2), m.group(1).lower()))
            for m in self._PERSONAL_FACT_RE_FR.finditer(text):
                facts.append((m.group(1), m.group(2).lower()))
            for m in self._PERSONAL_FACT_RE_FR_REV.finditer(text):
                facts.append((m.group(2), m.group(1).lower()))
            for name, rel in facts:
                if name.lower() in self._PERSONAL_FACT_STOPWORDS:
                    continue
                # IGNORECASE above covers casing of "is/my/wife" etc. so
                # sentence-initial "My wife is Nino" matches — but the name
                # itself still has to actually be capitalized in the
                # original text, or this would also fire on "someone is
                # my friend" / "everybody is my friend" etc.
                if not name[0].isupper():
                    continue
                attempted += 1
                if self.memory_system.add_memory(
                    f"{name} is the user's {rel}.",
                    impact_score=0.95, memory_type="personal_fact",
                    emotional_valence="Neutral", arousal_level="Low",
                    memory_tier="personal",
                    owner_user_id=user_id,
                ):
                    persisted += 1
                    logger.info(f"[PersonalFact] Stored: {name} is the user's {rel}")
            return {
                "attempted_count": attempted,
                "persisted_count": persisted,
                "failed_count": attempted - persisted,
            }
        except Exception as e:
            logger.debug(f"_extract_and_store_personal_facts: {e}")
            return {
                "attempted_count": attempted,
                "persisted_count": persisted,
                "failed_count": max(1, attempted - persisted),
            }

    # ── User management ───────────────────────────────────────────────────

    def _set_active_user(self, user_id: str):
        if self._active_user_id == user_id:
            return
        self._active_user_id = user_id
        # Ensure relationship record exists
        self.relational_memory.get_or_create(user_id)

    # ── Life events ───────────────────────────────────────────────────────

    def simulate_life_event(self, event_type: Optional[str] = None) -> Tuple[str, str]:
        try:
            scenario = self._generate_life_event_scenario(event_type)
            if not scenario: return "", ""
            reaction = self._generate_life_event_reaction(scenario)

            emo_s = self.memory_system.analyze_emotional_context(scenario)
            emo_r = self.memory_system.analyze_emotional_context(reaction)
            self.memory_system.add_memory(f"Life event: {scenario}", 0.8, "life_event", emo_s["valence"], emo_s["arousal"])
            self.memory_system.add_memory(f"My reflection: {reaction}", 0.9, "reflection", emo_r["valence"], emo_r["arousal"])

            # Emotional impact from life event
            self.emotional_state.update_from_interaction(emo_s["valence"], emo_s["arousal"], intensity=1.2)

            if event_type and "creative" in event_type.lower():
                self.evolution_engine.queue_experience("life_event_creative",   intensity=0.9)
            elif event_type and "social" in event_type.lower():
                self.evolution_engine.queue_experience("life_event_social",     intensity=0.9)
            elif emo_s["valence"] == "Positive":
                self.evolution_engine.queue_experience("life_event_positive",   intensity=0.85)
            else:
                self.evolution_engine.queue_experience("life_event_challenge",  intensity=0.85)

            self.background_worker.submit("learning_cycle")

            # v117: age no longer manually jumped here — it's a pure
            # function of elapsed real time since birth_date now, so a
            # simulated life event affects personality/memory/emotion
            # (above) but not the age number itself. Still worth checking
            # for a stage crossing in case real time alone just crossed one.
            self._update_life_stage()

            return scenario, reaction
        except Exception as e:
            logger.error(f"simulate_life_event: {e}")
            return "", ""

    def _generate_life_event_scenario(self, event_type: Optional[str]) -> str:
        try:
            mods = self.emotional_state.get_response_modifiers()
            msg = [
                {"role": "system", "content": f"""Generate a life event scenario for {_gpn()}.
Age: {self.current_age:.1f}, stage: {self.life_stage}
Current emotional state: {mods['state_description']}
Personality: {self.personality.get_personality_summary()}
{'Focus on: '+event_type if event_type else ''}
2-4 sentences, second person."""},
                {"role": "user", "content": "Generate a life event scenario."},
            ]
            return self.llm.get_response(msg, temperature=0.8).strip()
        except Exception as e:
            logger.error(f"_generate_life_event_scenario: {e}")
            return ""

    def _generate_life_event_reaction(self, scenario: str) -> str:
        try:
            mods = self.emotional_state.get_response_modifiers()
            msg = [
                {"role": "system", "content": f"""Reflect on this life event as {_gpn()}.
Age: {self.current_age:.1f} ({self.life_stage}), emotional state: {mods['state_description']}
Personality: {self.personality.get_personality_summary()}
Write a first-person journal reflection (2-4 sentences)."""},
                {"role": "user", "content": f"Life event: {scenario}"},
            ]
            return self.llm.get_response(msg, temperature=0.7).strip()
        except Exception as e:
            logger.error(f"_generate_life_event_reaction: {e}")
            return ""

    # ── Life stage ────────────────────────────────────────────────────────

    def _update_life_stage(self):
        # v117: life_stage is now a live-computed property (always correct);
        # this method's only remaining job is detecting a CROSSING against
        # self._last_recorded_stage, for the one-time narrative-chapter
        # side effect below.
        new_stage = self.life_stage
        old_stage = getattr(self, '_last_recorded_stage', new_stage)
        if new_stage != old_stage:
            logger.info(f"Life stage: {old_stage} -> {new_stage}")
            # Record as a narrative chapter — this is a meaningful moment
            try:
                from cognition.life_stage_prompting import get_stage_profile
                prof = get_stage_profile(new_stage)
                if hasattr(self, '_organism') and self._organism:
                    ni = getattr(self._organism, 'narrative_identity', None)
                    if ni:
                        ni.record_chapter(
                            title       = f"Entering {prof.name}",
                            description = (
                                f"I crossed a threshold — from {old_stage} into {new_stage}. "
                                f"Age {self.current_age:.1f}. Something has shifted."
                            ),
                            emotion      = "reflective",
                            significance = 0.85,
                            scope        = "global_internal",
                        )
            except Exception:
                pass
            self._last_recorded_stage = new_stage

    # ── Identity ──────────────────────────────────────────────────────────

    def _get_identity_context(self) -> str:
        try:    return self.identity_system.get_identity_for_context()
        except: return ""

    def get_identity_summary(self) -> str:
        try:    return self.identity_system.get_identity_summary()
        except: return "Identity analysis unavailable"

    def analyze_identity_development(self) -> Dict[str, Any]:
        try:
            return {
                "identity":   self.identity_system.get_identity(),
                "conflicts":  self.identity_system.analyze_identity_conflicts(),
                "suggestions":self.identity_system.suggest_identity_development(),
                "summary":    self.identity_system.get_identity_summary(),
            }
        except Exception as e:
            return {"error": str(e)}

    # ── Status ────────────────────────────────────────────────────────────

    # ── Robot Agent integration API ───────────────────────────────────────

    def get_prompt_context(self, user_id: str = "default") -> Dict[str, str]:
        """
        Return all persona context needed for Robot Agent's system prompt.

        Pure state read — no LLM calls, safe to call before every turn,
        safe from asyncio.to_thread().

        Returns
        -------
        dict with keys:
            emotional_state : str  e.g. "You feel curious and slightly alert."
            life_stage      : str  e.g. "childhood"
            stage_block     : str  full cognitive-frame paragraph for system prompt
            rel_context     : str  relationship description for this specific user
            time_gap_note   : str  "" or "You haven't spoken in 3 days."
        """
        try:
            mods        = self.emotional_state.get_response_modifiers()
            rel_ctx     = self.relational_memory.get_context_for_prompt(user_id)
            stage_block = build_stage_system_block(self.life_stage, self.current_age)
            gap_note    = self._handle_time_gap(user_id)
            return {
                "emotional_state": mods.get("state_description", ""),
                "life_stage":      self.life_stage,
                "stage_block":     stage_block,
                "rel_context":     rel_ctx,
                "time_gap_note":   gap_note,
            }
        except Exception as e:
            logger.warning(f"get_prompt_context failed (non-fatal): {e}")
            return {}

    def process_turn(
        self,
        user_text:   str,
        ai_response: str,
        user_id:     str   = "default",
        emotion:     str   = "neutral",
        intensity:   float = 0.5,
    ) -> None:
        """
        Called by Robot Agent after each response is complete.

        Updates all psychological subsystems and queues background tasks.
        Never raises — all errors are logged and swallowed so a persona
        failure never breaks the main response pipeline.

        Safe to call from asyncio.to_thread() or a thread pool executor.

        Parameters
        ----------
        user_text    : the user's raw message
        ai_response  : the full response that was streamed to the user
        user_id      : from user_manager.active_id
        emotion      : Robot Agent's inferred emotion tag (e.g. "happy", "neutral")
        intensity    : 0.0–1.0, how emotionally significant the exchange was
        """
        try:
            # Map Robot Agent emotion tags → PandoraBOX valence / arousal format
            valence_map = {
                "happy":    "Positive", "curious":  "Positive", "excited": "Positive",
                "sad":      "Negative", "angry":    "Negative", "anxious": "Negative",
                "fearful":  "Negative", "disgusted":"Negative",
                "neutral":  "Neutral",  "bored":    "Neutral",  "calm":    "Neutral",
            }
            valence = valence_map.get(emotion.lower(), "Neutral")
            arousal = "High" if intensity > 0.6 else ("Medium" if intensity > 0.3 else "Low")

            emo  = {"valence": valence, "arousal": arousal}
            cond = self.conditioning.check_input(user_text)

            # Update emotional state for this interaction
            self.emotional_state.apply_time_decay()
            self.emotional_state.update_from_interaction(valence, arousal)

            # Run all post-response subsystem updates
            _learning_receipt = self._post_response_processing(
                user_id, user_text, ai_response, emo, cond,
            )
            if not isinstance(_learning_receipt, dict) or _learning_receipt.get("status") != "completed":
                logger.warning("Post-response learning was incomplete during process_turn")

            # Queue background tasks (dream cycles, evolution, cleanup)
            self._queue_background_tasks()

        except Exception as e:
            logger.error(f"process_turn failed (non-fatal): {e}")

    def get_system_status(self) -> Dict[str, Any]:
        emo_vals = self.emotional_state.get_current_values()
        emo_v, emo_a = self.emotional_state.get_overall_valence_arousal()
        status = {
            "age":               self.current_age,
            "life_stage":        self.life_stage,
            "personality":       self.personality.to_dict(),
            "interaction_count": self._interaction_count,
            "active_user":       self._active_user_id,
            "memory_count":      self.memory_system.faiss_index.ntotal if self.memory_system.faiss_index else 0,
            "llm_available":     self.llm.is_available(),
            "evolution":         self.evolution_engine.summary(),
            "emotional_state": {
                **emo_vals,
                "overall_valence": emo_v,
                "overall_arousal": emo_a,
                "description": self.emotional_state.get_state_description(),
                "trend": self.emotional_state.get_trend(),
            },
            "self_concept":      self.self_concept.get_summary(),
            "conditioning":      self.conditioning.get_summary(),
            "relationships":     self.relational_memory.get_all_users_summary(),
        }
        try:
            identity = self.identity_system.get_identity()
            top_traits  = sorted(identity.core_traits, key=lambda x: x.confidence, reverse=True)[:3]
            top_values  = sorted(identity.values_system, key=lambda x: x.importance, reverse=True)[:3]
            status["identity"] = {
                "coherence":      identity.identity_coherence,
                "coherence_status": identity.identity_coherence_status,
                "self_awareness": identity.self_awareness_level,
                "self_awareness_status": identity.self_awareness_status,
                "self_reflection_text_proxy": identity.self_reflection_text_proxy,
                "self_reflection_text_proxy_status": identity.self_reflection_text_proxy_status,
                "life_phase":     identity.self_narrative.life_phase,
                "growth":         identity.growth_trajectory,
                "top_traits":  [{"name": t.name, "confidence": t.confidence} for t in top_traits],
                "top_values":  [{"name": v.value_name, "importance": v.importance} for v in top_values],
            }
        except Exception as e:
            status["identity"] = {"error": str(e)}
        return status
