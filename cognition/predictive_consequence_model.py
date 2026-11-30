"""
cognition/predictive_consequence_model.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
PredictiveConsequenceModel (v53) — lightweight forward model that learns
statistical associations between action types and state changes, then
uses them to predict consequences before acting.

The gap this closes
────────────────────
The self-model currently records what happened.  "After that interaction,
cognitive_energy dropped by 0.08, social_energy recovered 0.03."
But PandoraBOX cannot reason: "If I engage deeply with this philosophical
question right now, I predict cognitive_energy will drop ~0.12, which
will put me in low-energy territory for the next two cycles — I should
note this affects available experimentation."

Predictive self-regulation requires a forward model.  Not a simulation
engine — a pattern store.  Learn from accumulated interactions what
consequences follow from what action types in what states.

Architecture
─────────────
Three components:

1. ConsequenceRecorder
   After every interaction and slow cycle, records a snapshot:
       action_type:      str   ("deep_reasoning"|"social"|"creative"|
                                "philosophical"|"technical"|"emotional")
   state_before:     Dict  (cognitive_energy, social_energy, attention,
                             self_model_confidence, dominant_drive)
   state_after:      Dict  (same fields, measured at next slow cycle)
   outcome:          str   ("positive"|"negative"|"neutral")
   delta:            Dict  (state_after - state_before per field)

   Stored in a rolling buffer of MAX_RECORDS interactions.

2. ConsequencePredictor
   Given a proposed action type and current state, queries the record
   store for similar (action_type, state_context) pairs and returns a
   predicted delta with confidence:

       prediction = model.predict(
           action_type="philosophical",
           current_state=state,
       )
       # → PredictionResult(
       #       energy_delta=-0.09,  confidence=0.72,
       #       social_delta=+0.02,  similar_cases=14,
       #       attention_delta=-0.05
       #   )

   Similarity is measured by state proximity (Euclidean distance on
   normalised [0,1] state vector).  Uses k=5 nearest neighbours from
   recent records weighted by recency.

3. PreemptiveAdvisory
   Before the LLM generates a response, predict_response_cost() is
   called with the inferred action type.  If the prediction indicates
   a consequence that would cross a critical threshold (cognitive_energy
   predicted to drop below 0.15, or attention below 0.20), a short
   advisory is appended to the system prompt:

       [Predictive note] This type of engagement (philosophical,
       confidence=0.68) typically reduces cognitive energy by ~0.09.
       Current level: 0.22. Post-engagement: ~0.13 (critical threshold).
       Consider scope-limiting the response.

   This is advisory, not blocking — the constraint layer (gate) still
   enforces hard limits.  The prediction gives the LLM context that
   was previously invisible: the consequence of its own effort.

Action type classification
───────────────────────────
Inferred from user input without LLM call (fast, keyword-based):
    philosophical:  abstract concepts, meaning, consciousness, existence
    technical:      code, implementation, architecture, debugging
    emotional:      personal situation, feelings, relationships
    creative:       writing, art, metaphor, story, imagine
    social:         casual, greeting, check-in, personal exchange
    analytical:     analysis, compare, evaluate, research, explain
    deep_reasoning: multi-step argument, reasoning chain, complex logic

State context
──────────────
State is read at action time and recorded as a 5-dim vector:
    [cognitive_energy, social_energy, attention,
     self_model_confidence, drive_novelty_level]

Minimum 8 similar records required before predictions are trusted.
Below that threshold the model returns None (no prediction).

Learning properties
────────────────────
The model learns continuously.  Early interactions produce no
predictions.  After ~20-30 interactions across action types, the model
develops a basic picture.  After 100+, predictions become reliable.
This is intentional — a cognitive organism should develop self-knowledge
from experience, not have it hardcoded.
"""

from __future__ import annotations

import json
import hashlib
import logging
import math
import re
import threading
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# ── Configuration ─────────────────────────────────────────────────────────────
MAX_RECORDS             = 300    # rolling buffer of consequence records
MAX_PENDING_TURNS       = 256    # bound in-flight interactive transitions
MIN_SIMILAR_FOR_PREDICT = 8      # minimum similar records to trust prediction
K_NEAREST               = 5      # k-nearest-neighbours for prediction
RECENCY_HALF_LIFE       = 50     # records (not time) for recency weight decay
SAVE_PATH               = "data/persona/consequence_model.json"

# ── Action type keywords ──────────────────────────────────────────────────────
ACTION_KEYWORDS: Dict[str, List[str]] = {
    "philosophical":  [
        "consciousness", "meaning", "existence", "reality", "truth", "ethics",
        "free will", "identity", "purpose", "mind", "metaphysics", "philosophy",
        "what is", "what does it mean", "why do we",
    ],
    "technical":     [
        "code", "implement", "function", "class", "debug", "error", "algorithm",
        "architecture", "system", "database", "api", "script", "program",
        "build", "deploy", "configure",
    ],
    "emotional":     [
        "feel", "feeling", "worried", "anxious", "sad", "happy", "upset",
        "relationship", "friend", "family", "hurt", "scared", "lonely",
        "struggling", "difficult time", "going through",
    ],
    "creative":      [
        "write", "story", "poem", "imagine", "create", "art", "metaphor",
        "describe", "paint", "narrative", "fiction", "character", "scene",
    ],
    "social":        [
        "how are you", "what's up", "hello", "hi there", "good morning",
        "how's", "what do you think about", "your opinion", "do you like",
    ],
    "analytical":    [
        "analyze", "compare", "evaluate", "research", "explain", "why",
        "how does", "what causes", "effects of", "difference between",
        "pros and cons", "review",
    ],
    "deep_reasoning": [
        "step by step", "reason through", "argument for", "prove that",
        "demonstrate", "derive", "logical", "inference", "therefore",
        "because", "given that", "it follows",
    ],
}

# ── State fields tracked ──────────────────────────────────────────────────────
STATE_FIELDS = [
    "cognitive_energy",
    "social_energy",
    "attention",
    "self_model_confidence",
    "novelty_drive",
]


@dataclass
class ConsequenceRecord:
    """One recorded action → state_change pair."""
    action_type:  str
    state_before: List[float]   # 5-dim vector
    state_after:  List[float]   # 5-dim vector (recorded at next slow cycle)
    delta:        List[float]   # state_after - state_before
    outcome:      str           # rated/observed result, or "unrated"
    outcome_source: str = "unattributed"
    recorded_at:  float         = field(default_factory=time.time)
    interaction_n: int          = 0
    response_hash: str = ""
    turn_id: str = ""
    attention_weights_at_turn: Optional[Dict[str, float]] = None
    attention_context_key_at_turn: str = ""
    attention_feedback_claimed: bool = False
    attention_feedback_applied: bool = False


@dataclass
class PredictionResult:
    """Predicted consequence of a proposed action."""
    action_type:     str
    energy_delta:    float        # predicted cognitive_energy change
    social_delta:    float        # predicted social_energy change
    attention_delta: float        # predicted attention change
    confidence:      float        # 0–1, based on similar_cases and state proximity
    similar_cases:   int
    will_cross_critical: bool     # True if predicted post-action state crosses threshold
    advisory:        str          # human-readable prediction for prompt injection


class PredictiveConsequenceModel:
    """
    Learns and predicts consequences of action types on PandoraBOX's
    cognitive state.

    Usage:
        pcm = PredictiveConsequenceModel(organism)
        pcm.record_action(action_type, state_before)   # before interaction
        pcm.record_outcome(state_after, outcome)        # after interaction

        # Before generating response:
        advisory = pcm.predict_and_advise(user_input, current_state)
        if advisory:
            prompt_additions += advisory
    """

    def __init__(self, organism: Any, path: str = SAVE_PATH) -> None:
        self._organism    = organism
        self._path        = Path(path)
        self._records_lock = threading.RLock()
        self._records:    List[ConsequenceRecord] = []
        self._pending:    Optional[Tuple[str, List[float], int]] = None
        self._pending_by_turn: Dict[str, Tuple[str, List[float], int]] = {}
        self._pending_turns_in_flight: set[str] = set()
        self._interaction_count = 0
        self._load()

        # Phase 3.1: calibration engine, initialised here (not lazily inside
        # predict_and_advise) so record_outcome() can always resolve a
        # pending prediction even if it's called before predict_and_advise
        # has run once in this instance's lifetime.
        try:
            from cognition.calibration_engine import CalibrationEngine
            self._calibration_engine = CalibrationEngine()
        except Exception as _cal_init_e:
            logger.debug(f"[ConsequenceModel] CalibrationEngine init error: {_cal_init_e}")
            self._calibration_engine = None

        logger.info(
            f"[ConsequenceModel] Initialised — "
            f"{len(self._records)} records, "
            f"ready={'yes' if len(self._records) >= MIN_SIMILAR_FOR_PREDICT else 'building'}"
        )

    # ── Public API ────────────────────────────────────────────────────────────

    def record_action(
        self,
        action_type: str,
        state_before: List[float],
        interaction_n: int = 0,
        turn_id: str = "",
    ) -> None:
        """Record a pre-action state, isolated by turn when a turn ID exists."""
        transition = (str(action_type), list(state_before), int(interaction_n))
        turn_id = str(turn_id or "")
        with self._records_lock:
            if not turn_id:
                self._pending = transition
                return
            if turn_id in self._pending_by_turn:
                # A repeated pre-stage must not replace the original snapshot.
                return
            self._pending_by_turn[turn_id] = transition
            while len(self._pending_by_turn) > MAX_PENDING_TURNS:
                expired_turn_id = next(iter(self._pending_by_turn))
                self._pending_by_turn.pop(expired_turn_id, None)
                self._pending_turns_in_flight.discard(expired_turn_id)
                logger.warning(
                    "[ConsequenceModel] evicted oldest unclosed turn transition"
                )

    def pending_transition(
        self, turn_id: str = "",
    ) -> Optional[Tuple[str, List[float], int]]:
        """Return a copy of the exact pending snapshot for this turn."""
        with self._records_lock:
            pending = (
                self._pending_by_turn.get(str(turn_id))
                if turn_id else self._pending
            )
            if pending is None:
                return None
            action_type, state_before, interaction_n = pending
            return action_type, list(state_before), int(interaction_n)

    def record_outcome(
        self,
        state_after: List[float],
        outcome: str = "unrated",
        outcome_source: str = "unattributed",
        response_text: str = "",
        attention_weights_at_turn: Optional[Dict[str, float]] = None,
        attention_context_key_at_turn: str = "",
        turn_id: str = "",
    ) -> bool:
        """Record the state after action completion and store the record."""
        turn_id = str(turn_id or "")
        if turn_id:
            with self._records_lock:
                pending = self._pending_by_turn.get(turn_id)
                if pending is None or turn_id in self._pending_turns_in_flight:
                    return False
                self._pending_turns_in_flight.add(turn_id)
        else:
            with self._records_lock:
                pending = self._pending
                if pending is None:
                    return False
                self._pending = None

        action_type, state_before, interaction_n = pending
        try:
            persisted = self.record_observed_transition(
                action_type, state_before, state_after,
                interaction_n=interaction_n, outcome=outcome,
                outcome_source=outcome_source,
                response_text=response_text,
                attention_weights_at_turn=attention_weights_at_turn,
                attention_context_key_at_turn=attention_context_key_at_turn,
                turn_id=turn_id,
                resolve_calibration=True,
            )
        except Exception:
            with self._records_lock:
                if turn_id:
                    self._pending_turns_in_flight.discard(turn_id)
                else:
                    if self._pending is None:
                        self._pending = pending
            raise
        if turn_id:
            with self._records_lock:
                self._pending_turns_in_flight.discard(turn_id)
                if persisted and self._pending_by_turn.get(turn_id) == pending:
                    self._pending_by_turn.pop(turn_id, None)
        elif not persisted:
            with self._records_lock:
                if self._pending is None:
                    self._pending = pending
        return persisted

    def record_observed_transition(
        self,
        action_type: str,
        state_before: List[float],
        state_after: List[float],
        *,
        interaction_n: int = 0,
        outcome: str = "unrated",
        outcome_source: str = "unattributed",
        response_text: str = "",
        attention_weights_at_turn: Optional[Dict[str, float]] = None,
        attention_context_key_at_turn: str = "",
        turn_id: str = "",
        resolve_calibration: bool = False,
    ) -> bool:
        """Persist one explicit transition without using shared pending state.

        Concurrent sources (for example, a slow FLUX HTTP exchange and a
        human chat turn) must provide their own before/after snapshots. The
        default deliberately does not resolve a global calibration forecast;
        callers with a matching prediction can opt in explicitly.
        """
        if outcome_source not in {"explicit_user_feedback", "validated_action_probe"}:
            outcome = "unrated"
            outcome_source = "unattributed"

        state_before = [float(value) for value in state_before]
        state_after = [float(value) for value in state_after]

        delta = [
            round(a - b, 4)
            for a, b in zip(state_after, state_before)
        ]
        record = ConsequenceRecord(
            action_type    = action_type,
            state_before   = state_before,
            state_after    = state_after,
            delta          = delta,
            outcome        = outcome,
            outcome_source = outcome_source,
            interaction_n  = interaction_n,
            response_hash  = (
                hashlib.sha256(response_text.strip().encode("utf-8")).hexdigest()
                if response_text and response_text.strip() else ""
            ),
            turn_id=str(turn_id or ""),
            attention_weights_at_turn=(
                {str(k): float(v) for k, v in attention_weights_at_turn.items()}
                if attention_weights_at_turn else None
            ),
            attention_context_key_at_turn=str(attention_context_key_at_turn or ""),
        )
        with self._records_lock:
            previous_records = self._records
            self._records = (previous_records + [record])[-MAX_RECORDS:]
            if not self._save():
                # A transition is evidence only after it is durable. Roll back
                # the in-memory append as well, so callers cannot report a
                # successful PCM resolution that disappears on restart.
                self._records = previous_records
                return False
        logger.debug(
            f"[ConsequenceModel] Recorded: {action_type} → "
            f"energy Δ{delta[0]:+.3f} social Δ{delta[1]:+.3f} "
            f"att Δ{delta[2]:+.3f} ({outcome})"
        )

        # Resolve only when the caller knows this transition belongs to the
        # outstanding prediction. Peer exchanges do not own human forecasts.
        try:
            if resolve_calibration and self._calibration_engine is not None:
                energy_delta = (
                    state_after[0] - state_before[0]
                    if state_before and state_after else 0.0
                )
                actual_direction = (
                    "positive" if energy_delta > 0.01 else
                    "negative" if energy_delta < -0.01 else
                    "neutral"
                )
                resolve_kwargs = {
                    "module": "pcm",
                    "key": action_type,
                    "actual_direction": actual_direction,
                }
                if turn_id:
                    resolve_kwargs["turn_id"] = turn_id
                self._calibration_engine.resolve_prediction(**resolve_kwargs)
        except Exception as _cal_e:
            logger.debug(f"[ConsequenceModel] Calibration resolve error: {_cal_e}")
        return True

    @staticmethod
    def _response_hash(response_text: str) -> str:
        text = str(response_text or "").strip()
        return hashlib.sha256(text.encode("utf-8")).hexdigest() if text else ""

    def record_explicit_feedback(self, response_text: str, positive: bool) -> Optional[Dict[str, Any]]:
        """Attach a user's explicit rating to the exact previously recorded reply."""
        response_hash = self._response_hash(response_text)
        if not response_hash:
            return None
        with self._records_lock:
            for record in reversed(self._records):
                if record.response_hash != response_hash:
                    continue
                if record.outcome_source == "explicit_user_feedback":
                    return None  # one learning update per recorded answer
                previous_outcome = record.outcome
                previous_source = record.outcome_source
                record.outcome = "positive" if positive else "negative"
                record.outcome_source = "explicit_user_feedback"
                if not self._save():
                    record.outcome = previous_outcome
                    record.outcome_source = previous_source
                    return None
                return {
                    "matched": True,
                    "response_hash": response_hash,
                    "attention_weights_at_turn": dict(record.attention_weights_at_turn or {}),
                    "attention_context_key_at_turn": record.attention_context_key_at_turn,
                    "attention_feedback_applied": record.attention_feedback_applied,
                }
        return None

    def claim_attention_feedback(self, response_hash: str) -> Optional[Dict[str, Any]]:
        """Atomically claim one response-linked attention update across consumers."""
        claimed = self.claim_attention_feedback_batch([response_hash])
        return claimed[0] if claimed else None

    def claim_attention_feedback_batch(self, response_hashes: List[str]) -> List[Dict[str, Any]]:
        """Atomically claim a set of ratings, or claim none if any is unavailable."""
        wanted = list(dict.fromkeys(str(value or "") for value in response_hashes))
        if not wanted or any(not value for value in wanted):
            return []
        with self._records_lock:
            by_hash = {
                record.response_hash: record
                for record in self._records
                if record.response_hash in wanted
                and record.outcome_source == "explicit_user_feedback"
                and record.attention_weights_at_turn
                and not record.attention_feedback_claimed
                and not record.attention_feedback_applied
            }
            if len(by_hash) != len(wanted):
                return []
            claimed = []
            for response_hash in wanted:
                record = by_hash[response_hash]
                record.attention_feedback_claimed = True
                claimed.append({
                    "response_hash": response_hash,
                    "attention_weights_at_turn": dict(record.attention_weights_at_turn),
                    "attention_context_key_at_turn": record.attention_context_key_at_turn,
                })
            if not self._save():
                for response_hash in wanted:
                    by_hash[response_hash].attention_feedback_claimed = False
                return []
            return claimed

    def mark_attention_feedback_applied(self, response_hash: str) -> bool:
        """Finalize a claimed attention update after its consumers return."""
        response_hash = str(response_hash or "")
        if not response_hash:
            return False
        with self._records_lock:
            for record in reversed(self._records):
                if (record.response_hash == response_hash
                        and record.outcome_source == "explicit_user_feedback"
                        and record.attention_feedback_claimed):
                    record.attention_feedback_applied = True
                    if not self._save():
                        record.attention_feedback_applied = False
                        return False
                    return True
        return False

    def predict_and_advise(
        self,
        user_input:    str,
        current_state: List[float],
        turn_id: str = "",
    ) -> str:
        """
        Classify the action type from user_input, predict consequences,
        and return an advisory string if a critical threshold will be crossed.
        Returns empty string if no prediction or no concern.

        Phase 3.1: every prediction made here is logged to CalibrationEngine
        BEFORE the outcome is known — this is the only call site in the
        codebase that pairs naturally with record_outcome() for the same
        action_type, via self._pending set in record_action(). The previous
        behaviour silently discarded the confidence value whenever no
        critical threshold was crossed; predictions are now logged
        regardless, since calibration needs the full distribution of
        predictions, not just the alarming ones.
        """
        print(f"###PCM_DEBUG### predict_and_advise ENTRY user_input={user_input[:40]!r}", flush=True)
        try:
            action_type = self._classify_action(user_input)
            result      = self._predict(action_type, current_state)
            print(f"###PCM_DEBUG### classified={action_type} result_is_none={result is None}", flush=True)

            if result is None:
                logger.info(
                    f"[ConsequenceModel] predict_and_advise: no prediction for "
                    f"'{action_type}' (need {MIN_SIMILAR_FOR_PREDICT} same-type "
                    f"records, calibration log_prediction NOT reached this call)"
                )
                return ""

            # Phase 3.1: log this prediction for later calibration resolution.
            # 'direction' is derived from the predicted energy delta sign —
            # this is what record_outcome()'s actual outcome will be checked
            # against. Predictions with near-zero delta are logged as
            # "neutral" direction, matching how outcomes are classified
            # elsewhere in this file.
            try:
                if self._calibration_engine is not None:
                    _predicted_direction = (
                        "positive" if result.energy_delta > 0.01 else
                        "negative" if result.energy_delta < -0.01 else
                        "neutral"
                    )
                    self._calibration_engine.log_prediction(
                        module="pcm",
                        key=action_type,
                        predicted_confidence=result.confidence,
                        predicted_direction=_predicted_direction,
                        turn_id=turn_id,
                    )
                    print(f"###PCM_DEBUG### logged pending pcm/{action_type}", flush=True)
                    # Diagnostic (v59): confirm this is actually reached and
                    # succeeding — calibration showed 0 resolved predictions
                    # across 192 real evaluations despite the wiring looking
                    # correct on inspection. This will confirm or rule out
                    # the logging side definitively on the next run.
                    logger.info(
                        f"[Calibration] logged pending pcm/{action_type} "
                        f"conf={result.confidence:.3f} dir={_predicted_direction} "
                        f"(pending queue now {len(self._calibration_engine._pending)})"
                    )
                else:
                    logger.warning(
                        "[Calibration] self._calibration_engine is None — "
                        "log_prediction NOT called this turn"
                    )
            except Exception as _cal_e:
                logger.warning(f"[ConsequenceModel] Calibration log error (was silent debug-level): {_cal_e}")

            if not result.will_cross_critical:
                return ""

            return result.advisory
        except Exception as e:
            print(f"###PCM_DEBUG### predict_and_advise EXCEPTION: {e!r}", flush=True)
            import traceback as _tb_pae
            print(_tb_pae.format_exc(), flush=True)
            # Bug fix (v59): this was logger.debug(), which is invisible at
            # the INFO level this deployment actually runs at. Every one of
            # my instrumented logs above sits INSIDE this try block, so if
            # _classify_action() or _predict() throws before reaching them,
            # NONE of that diagnostic logging ever fires — indistinguishable
            # from "this code path never runs at all". Given zero
            # [Calibration]/[ConsequenceModel] lines showed up across a run
            # with dozens of confirmed real interactions, this silent
            # catch-all is the far more likely explanation than a bug in
            # the log/resolve pairing itself. Bumped to warning with
            # traceback so the next run names the actual exception.
            import traceback
            logger.warning(
                f"[ConsequenceModel] predict_and_advise error: {e}\n"
                f"{traceback.format_exc()}"
            )
            return ""

    def predict(
        self, action_type: str, current_state: List[float]
    ) -> Optional[PredictionResult]:
        """Direct prediction for a given action type and state."""
        return self._predict(action_type, current_state)

    def classify(self, user_input: str) -> str:
        """Classify user input into an action type."""
        return self._classify_action(user_input)

    def read_state(self) -> List[float]:
        """Read current organism state as a 5-dim vector."""
        try:
            loop = getattr(self._organism, '_loop', None)
            ec   = getattr(loop, '_resource_economy', None) if loop else None
            sm   = getattr(self._organism, 'self_model', None)
            mf   = getattr(loop, '_motivational_field', None) if loop else None

            cog  = ec.cognitive_energy if ec else 0.75
            soc  = ec.social_energy    if ec else 0.75
            att  = ec.attention        if ec else 0.75
            conf = getattr(sm, 'confidence', 0.65) if sm else 0.65
            nov  = mf.drive_vector.get("novelty", 0.45) if mf else 0.45

            return [
                round(cog,  4),
                round(soc,  4),
                round(att,  4),
                round(conf, 4),
                round(nov,  4),
            ]
        except Exception:
            return [0.75, 0.75, 0.75, 0.65, 0.45]

    def summary(self) -> Dict:
        """Status for /state endpoint."""
        if not self._records:
            return {"records": 0, "ready": False}
        by_type: Dict[str, int] = {}
        for r in self._records:
            by_type[r.action_type] = by_type.get(r.action_type, 0) + 1
        return {
            "records": len(self._records),
            "ready":   len(self._records) >= MIN_SIMILAR_FOR_PREDICT,
            "by_type": by_type,
        }

    # ── Classification ────────────────────────────────────────────────────────

    def _classify_action(self, user_input: str) -> str:
        """Fast keyword-based classification. No LLM call."""
        text   = user_input.lower()
        scores: Dict[str, int] = {}
        for action_type, keywords in ACTION_KEYWORDS.items():
            hits = sum(1 for kw in keywords if kw in text)
            if hits:
                scores[action_type] = hits

        if not scores:
            return "social"   # default: low-cost conversational
        return max(scores, key=scores.get)

    # ── Prediction ────────────────────────────────────────────────────────────

    def _predict(
        self, action_type: str, current_state: List[float]
    ) -> Optional[PredictionResult]:
        """
        k-NN prediction using Euclidean distance on normalised state vector.
        Weights recent records more heavily.
        """
        # Filter to same action type
        same_type = [r for r in self._records if r.action_type == action_type]
        if len(same_type) < MIN_SIMILAR_FOR_PREDICT:
            return None

        # Compute distances
        distances: List[Tuple[float, float, ConsequenceRecord]] = []
        n_records = len(self._records)

        for i, record in enumerate(same_type):
            dist = self._euclidean(current_state, record.state_before)
            # Recency weight: most recent records weighted more
            recency_idx = self._records.index(record) if record in self._records else i
            recency_w   = math.exp(-(n_records - recency_idx) / RECENCY_HALF_LIFE)
            distances.append((dist, recency_w, record))

        # k nearest (weighted by recency)
        distances.sort(key=lambda x: x[0])
        k_nearest = distances[:K_NEAREST]

        if not k_nearest:
            return None

        # Weighted average delta
        total_weight = sum(rw for _, rw, _ in k_nearest)
        if total_weight == 0:
            return None

        delta_energy   = sum(rw * r.delta[0] for _, rw, r in k_nearest) / total_weight
        delta_social   = sum(rw * r.delta[1] for _, rw, r in k_nearest) / total_weight
        delta_attention = sum(rw * r.delta[2] for _, rw, r in k_nearest) / total_weight

        # Confidence: inverse of mean distance, scaled
        mean_dist  = sum(d for d, _, _ in k_nearest) / len(k_nearest)
        confidence = max(0.0, min(1.0, 1.0 / (1.0 + mean_dist * 3)))

        # Predict post-action state
        cog_after = current_state[0] + delta_energy
        att_after = current_state[2] + delta_attention

        # Critical threshold check
        CRIT_COG = 0.15
        CRIT_ATT = 0.20
        will_cross = (
            (current_state[0] > CRIT_COG and cog_after < CRIT_COG) or
            (current_state[2] > CRIT_ATT and att_after < CRIT_ATT)
        )

        # Build advisory
        advisory = ""
        if will_cross and confidence >= 0.45:
            concerns = []
            if current_state[0] > CRIT_COG and cog_after < CRIT_COG:
                concerns.append(
                    f"cognitive energy ({current_state[0]:.2f} → ~{cog_after:.2f}, "
                    f"below critical {CRIT_COG})"
                )
            if current_state[2] > CRIT_ATT and att_after < CRIT_ATT:
                concerns.append(
                    f"attention ({current_state[2]:.2f} → ~{att_after:.2f}, "
                    f"below critical {CRIT_ATT})"
                )
            advisory = (
                f"[Predictive note] {action_type.replace('_', ' ').capitalize()} "
                f"engagement (confidence={confidence:.2f}) typically reduces "
                + " and ".join(concerns)
                + f". Based on {len(k_nearest)} similar past interactions. "
                f"Scope-limiting may preserve capacity for remaining cycles."
            )

        return PredictionResult(
            action_type      = action_type,
            energy_delta     = round(delta_energy,    4),
            social_delta     = round(delta_social,    4),
            attention_delta  = round(delta_attention, 4),
            confidence       = round(confidence,      3),
            similar_cases    = len(same_type),
            will_cross_critical = will_cross,
            advisory         = advisory,
        )

    @staticmethod
    def _euclidean(a: List[float], b: List[float]) -> float:
        return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))

    # ── Persistence ───────────────────────────────────────────────────────────

    def _save(self) -> bool:
        try:
            with self._records_lock:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                data = {
                    "records": [asdict(r) for r in self._records[-MAX_RECORDS:]],
                    "_meta":   {"version": "v53", "ts": time.time()},
                }
                # Atomic write — dashboard reads this file from a background
                # thread on every refresh cycle; a non-atomic write here can be
                # caught mid-truncation, producing a JSONDecodeError that blanks
                # the entire dashboard render (render() has no per-panel recovery).
                _tmp = self._path.with_suffix('.json.tmp')
                with open(_tmp, "w") as f:
                    json.dump(data, f, indent=2)
                _tmp.replace(self._path)
            return True
        except Exception as e:
            logger.debug(f"[ConsequenceModel] Save failed: {e}")
            return False

    def _load(self) -> None:
        try:
            if not self._path.exists():
                return
            data    = json.loads(self._path.read_text())
            records = data.get("records", [])
            loaded = []
            for row in records:
                values = {
                    k: v for k, v in row.items()
                    if k in ConsequenceRecord.__dataclass_fields__
                }
                if "outcome_source" not in values:
                    # Legacy labels were often inferred from user affect.
                    # Their provenance cannot be recovered, so do not expose
                    # them as validated outcomes to counterfactual consumers.
                    values["outcome"] = "unrated"
                    values["outcome_source"] = "legacy_unattributed"
                loaded.append(ConsequenceRecord(**values))
            self._records = loaded
        except Exception as e:
            logger.warning(f"[ConsequenceModel] Load failed (empty): {e}")
