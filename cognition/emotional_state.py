"""
Persistent Emotional State
==========================
PandoraBOX carries an emotional state across messages AND across conversations.
Emotions decay toward personality-derived baselines over real elapsed time —
not interaction count. A difficult conversation colors the next one.
A long silence creates a different kind of arrival than jumping straight back in.

Architecture:
  - Twelve backward-compatible base emotion channels plus learned appraisal
    channels, each with a persistent value and a measured decay trajectory
  - Decay is computed from actual clock time, so 10 minutes of silence
    produces less decay than 8 hours
  - Baselines shift slowly when personality evolves (called from ai_system
    after each evolution step)
  - State is persisted to JSON so it survives process restarts
  - Provides natural-language descriptions for prompt injection and
    numerical modifiers for response temperature / verbosity
"""

import json
import logging
import math
import re
import time
import threading
import uuid
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Dict, Any, Optional, Tuple
from cognition.affect_concept_learning import AffectConceptLearner

logger = logging.getLogger(__name__)

# ── Emotion definitions ────────────────────────────────────────────────────

# Half-lives in real hours — how long before the emotion is halfway back to baseline
# Short half-life = volatile, snaps back quickly
# Long half-life = lingering, slow to fade
EMOTION_HALFLIFE_HOURS: Dict[str, float] = {
    "curiosity":    3.0,   # fades relatively fast — needs fresh stimulus
    "warmth":       6.0,   # modeled affiliative appraisal decays gradually
    "anxiety":      2.0,   # fades quickly once stimulus is gone
    "satisfaction": 8.0,   # satisfaction is slow to dissipate
    "frustration":  1.5,   # short fuse, quick fade
    "enthusiasm":   2.5,   # spikes fast, fades at medium pace
    "surprise":     0.5,   # short-lived response to a verified unexpected event
    "sadness":      8.0,   # slower processing of loss or negative life events
    "relief":       6.0,   # modeled relief appraisal; not proof an obstacle cleared
    "disappointment": 5.0, # unmet goals or negative outcomes
    "anticipation": 3.0,  # expected, high-salience next steps
    "care": 8.0,          # sustained concern/appraisal of another's welfare
}

EMOTION_DEFAULT_BASELINES = {
    "curiosity": 0.30, "warmth": 0.30, "anxiety": 0.30,
    "satisfaction": 0.30, "frustration": 0.30, "enthusiasm": 0.30,
    # Keep added channels away from the soft-ceiling's near-extreme dead zone:
    # low resting values made positive appraisal updates almost impossible.
    "surprise": 0.20, "sadness": 0.20, "relief": 0.24,
    "disappointment": 0.20, "anticipation": 0.24, "care": 0.30,
}

# Channel semantics shared by the affect manager and the phenomenal binder.
# Valence and arousal are continuous projections of baseline-relative changes;
# surprise and anticipation carry activation but have no assumed valence.
AFFECT_CHANNEL_DIMENSIONS: Dict[str, Tuple[float, float]] = {
    "curiosity": (0.55, 0.60), "warmth": (0.75, 0.25),
    "anxiety": (-0.75, 0.85), "satisfaction": (0.70, 0.20),
    "frustration": (-0.65, 0.70), "enthusiasm": (0.70, 0.85),
    "surprise": (0.0, 0.95), "sadness": (-0.80, 0.20),
    "relief": (0.65, 0.15), "disappointment": (-0.75, 0.40),
    "anticipation": (0.0, 0.70), "care": (0.75, 0.25),
}

# Affective responses to internal cognitive events. These are small, decaying
# appraisals, not fixed moods: each event scales the channels by its measured
# salience and the resulting state persists and blends with later events.
COGNITIVE_AFFECT_IMPACTS: Dict[str, Dict[str, float]] = {
    "surprise_detected": {"surprise": 0.16, "curiosity": 0.08, "anticipation": 0.03, "anxiety": 0.02},
    "prediction_error": {"surprise": 0.12, "curiosity": 0.07, "anxiety": 0.03},
    "contradiction_detected": {"anxiety": 0.07, "frustration": 0.05, "curiosity": 0.04},
    "identity_threatened": {"anxiety": 0.09, "disappointment": 0.06, "sadness": 0.025, "curiosity": 0.03},
    "identity_affirmed": {"warmth": 0.05, "satisfaction": 0.05, "relief": 0.03},
    "drive_satisfied": {"satisfaction": 0.04, "relief": 0.06, "frustration": -0.02},
    "tension_released": {"relief": 0.08, "anxiety": -0.05, "frustration": -0.05},
    "energy_critical": {"anxiety": 0.03, "frustration": 0.025, "enthusiasm": -0.035},
    "energy_restored": {"relief": 0.045, "enthusiasm": 0.04, "anxiety": -0.02},
    "memory_intrusion": {"surprise": 0.035, "curiosity": 0.045},
    "curiosity_peaked": {"curiosity": 0.07, "anticipation": 0.05},
    "life_event_recorded": {"surprise": 0.04, "curiosity": 0.025},
}

EMOTION_LANGUAGE = {
    "curiosity": "curious", "warmth": "warm",
    "anxiety": "uncertain and alert", "satisfaction": "satisfied",
    "frustration": "frustrated", "enthusiasm": "energized",
    "surprise": "surprised", "sadness": "sad",
    "relief": "relieved", "disappointment": "disappointed",
    "anticipation": "expectant", "care": "caring",
}

# v78: mood is a separate, much slower clock from any individual emotion —
# a rolling background average of the overall valence/arousal mix, distinct
# from moment-to-moment reactions. A person can be in a good mood underneath
# a single annoying moment, or a low mood underneath one nice exchange;
# A separate slow mood track prevents the persistent channels from collapsing
# every emotional read into "how do I feel about the last thing that happened"
# instead of the longer-term direction.
MOOD_HALFLIFE_HOURS = 96.0   # ~4 days — mood catches up to reality slowly

# Personality trait → emotion baseline contribution weights
# baseline = sum(trait_value * weight for each contributing trait)
BASELINE_WEIGHTS: Dict[str, Dict[str, float]] = {
    "curiosity":    {"curiosity": 0.8,  "creativity": 0.15, "confidence": 0.05},
    "warmth":       {"empathy_emotional": 0.7, "empathy": 0.2, "pragmatism": -0.1},
    "anxiety":      {"confidence": -0.6, "caution_risk_aversion": 0.3, "caution": 0.1},
    "satisfaction": {"pragmatism": 0.5, "confidence": 0.3, "empathy": 0.2},
    "frustration":  {"caution_deliberation": -0.3, "pragmatism": -0.2},
    "enthusiasm":   {"creativity": 0.4, "curiosity": 0.4, "confidence": 0.2},
    "care":         {"empathy_emotional": 0.65, "empathy": 0.35},
}

# Floor for baseline values — even the most anxious persona has some floor
BASELINE_FLOOR = 0.05
BASELINE_CEIL  = 0.85
EMOTIONAL_STATE_SCHEMA_VERSION = 5


def _safe_provenance_token(value: Any, limit: int = 128) -> Optional[str]:
    """Keep persisted provenance identifiers compact and non-prose."""
    token = re.sub(r"[^A-Za-z0-9_.:-]", "_", str(value or "").strip())[:limit]
    return token or None


@dataclass
class Emotion:
    name:               str
    value:              float   # current 0.0–1.0
    baseline:           float   # resting level (personality-derived)
    halflife_hours:     float
    last_updated_ts:    float   # unix timestamp of last update
    last_change_ts:      Optional[float] = None
    last_change_event_type: Optional[str] = None
    last_change_source:  Optional[str] = None
    last_change_turn_id: Optional[str] = None
    last_change_cycle_id: Optional[str] = None
    last_change_event_id: Optional[str] = None
    last_change_status:  str = "baseline_only"

    def decay(self, now_ts: float) -> None:
        """Decay value toward baseline based on elapsed real time."""
        elapsed_hours = (now_ts - self.last_updated_ts) / 3600.0
        if elapsed_hours <= 0:
            return
        decay_factor = 0.5 ** (elapsed_hours / self.halflife_hours)
        delta = self.value - self.baseline
        decayed_value = max(0.0, min(1.0, self.baseline + delta * decay_factor))
        # Do not advance the decay clock for sub-receipt changes. Keeping the
        # prior timestamp lets small decay accumulate until it is observable,
        # instead of losing it on every frequent read.
        if abs(decayed_value - self.value) < 0.00005:
            return
        self.value = decayed_value
        self.last_updated_ts = now_ts


@dataclass
class EmotionalSnapshot:
    """Point-in-time emotional state for logging/analysis."""
    timestamp:    float
    curiosity:    float
    warmth:       float
    anxiety:      float
    satisfaction: float
    frustration:  float
    enthusiasm:   float
    overall_valence: float    # -1 to +1
    overall_arousal: float    # 0 to 1
    surprise: float = 0.20
    sadness: float = 0.20
    relief: float = 0.24
    disappointment: float = 0.20
    anticipation: float = 0.24
    care: float = 0.30


class EmotionalStateManager:
    """
    Manages PandoraBOX's persistent emotional state.

    Usage:
        ems = EmotionalStateManager("emotional_state.json", personality)
        ems.apply_time_decay()                           # call at conversation start
        ems.update_from_interaction("Positive", "High")  # after each message
        desc = ems.get_state_description()               # inject into prompt
    """

    def __init__(self, persistence_path: str, personality=None):
        self._path  = Path(persistence_path)
        self._lock  = threading.RLock()
        self.emotions: Dict[str, Emotion] = {}
        self._history: list = []          # recent snapshots for trend analysis
        self._max_history = 50
        self._volatility: float = 0.0     # track emotional volatility
        self._recent_affect_events: list = []
        self._affect_concept_learner = AffectConceptLearner()

        self._init_emotions(personality)
        # v78: slow background mood, separate from the fast emotion mix.
        # Starts neutral; _load() below overwrites if persisted state exists.
        self._mood_valence: float = 0.0
        self._mood_arousal: float = 0.3
        self._mood_last_updated: float = time.time()
        self._load()

    # ── Initialization ─────────────────────────────────────────────────────

    def _init_emotions(self, personality=None):
        """Create emotion objects with personality-derived baselines."""
        baselines = self._compute_baselines(personality)
        now = time.time()
        for name, halflife in EMOTION_HALFLIFE_HOURS.items():
            baseline = baselines.get(name, EMOTION_DEFAULT_BASELINES.get(name, 0.3))
            self.emotions[name] = Emotion(
                name=name,
                value=baseline,          # start at baseline
                baseline=baseline,
                halflife_hours=halflife,
                last_updated_ts=now,
            )

    def _compute_baselines(self, personality=None) -> Dict[str, float]:
        """Derive emotion baselines from personality traits."""
        if personality is None:
            return dict(EMOTION_DEFAULT_BASELINES)

        traits = personality.to_dict()
        baselines = {}
        for emotion, weights in BASELINE_WEIGHTS.items():
            base = EMOTION_DEFAULT_BASELINES.get(emotion, 0.3)
            for trait, weight in weights.items():
                # Personality is a disposition around a neutral affect level,
                # not a permanent positive-emotion accumulator. Centering each
                # trait prevents ordinary mid/high trait values from pinning
                # several emotional baselines at BASELINE_CEIL.
                base += (traits.get(trait, 0.5) - 0.5) * weight
            baselines[emotion] = max(BASELINE_FLOOR, min(BASELINE_CEIL, base))
        return baselines

    # ── Core update methods ────────────────────────────────────────────────

    def apply_time_decay(self, *, turn_id: str = "") -> Dict[str, float]:
        """
        Apply real-time decay to all emotions.
        Call this at the START of every conversation or significant time gap.
        Returns dict of {emotion: change_magnitude} for logging.
        """
        with self._lock:
            now   = time.time()
            delta = {}
            for name, emo in self.emotions.items():
                before = emo.value
                emo.decay(now)
                delta[name] = emo.value - before
            if any(abs(change) >= 0.00005 for change in delta.values()):
                self._append_affect_event(
                    "time_decay", "elapsed_time", 0.0, delta,
                    timestamp=now, turn_id=turn_id,
                )
                self._record_snapshot()
            self._update_mood(now)
            self._save()
            return delta

    def _update_mood(self, now: float) -> None:
        """
        v78: slow-track mood toward the current instantaneous valence/arousal
        mix, using the same half-life decay math as individual emotions but
        at MOOD_HALFLIFE_HOURS' much slower timescale — so mood has real
        inertia (a bad moment doesn't instantly become a bad mood) but still
        genuinely reflects sustained emotional direction over days, not one
        message.
        """
        elapsed_hours = (now - self._mood_last_updated) / 3600.0
        if elapsed_hours <= 0:
            return
        instant_valence, instant_arousal = self.get_overall_valence_arousal()
        catch_up = 1.0 - 0.5 ** (elapsed_hours / MOOD_HALFLIFE_HOURS)
        self._mood_valence += (instant_valence - self._mood_valence) * catch_up
        self._mood_arousal += (instant_arousal - self._mood_arousal) * catch_up
        self._mood_valence = max(-1.0, min(1.0, self._mood_valence))
        self._mood_arousal = max(0.0, min(1.0, self._mood_arousal))
        self._mood_last_updated = now

    def get_mood(self) -> Tuple[float, float]:
        """
        Slow background mood (valence, arousal) — distinct from the current
        instantaneous emotional reaction. Call get_overall_valence_arousal()
        for "how does she feel right now"; call this for "how has she
        generally been lately, independent of this exact moment".
        """
        return round(self._mood_valence, 3), round(self._mood_arousal, 3)

    def update_from_interaction(
        self,
        valence:  str | None,   # "Positive" | "Negative" | "Neutral" | None
        arousal:  str | None,   # "High" | "Medium" | "Low" | None
        intensity: float = 1.0,
        *,
        turn_id: str = "",
        source: str = "",
    ) -> None:
        """
        Shift emotional state based on an interaction's emotional content.
        Effects are immediate but small — they accumulate over a conversation.
        """
        if valence not in {"Positive", "Negative", "Neutral"}:
            valence = None
        if arousal not in {"High", "Medium", "Low"}:
            arousal = None
        if valence is None and arousal is None:
            return

        with self._lock:
            now = time.time()
            # Apply any pending decay first
            before_decay = {name: emo.value for name, emo in self.emotions.items()}
            for emo in self.emotions.values():
                emo.decay(now)
            decay_changes = {
                name: emo.value - before_decay[name]
                for name, emo in self.emotions.items()
            }
            if any(abs(change) >= 0.00005 for change in decay_changes.values()):
                self._append_affect_event(
                    "time_decay", "elapsed_time", 0.0, decay_changes,
                    timestamp=now, turn_id=turn_id,
                )
            before_update = {name: emo.value for name, emo in self.emotions.items()}

            v_map = {"Positive": 1.0, "Neutral": 0.0, "Negative": -1.0}
            a_map = {"High": 1.0,     "Medium": 0.5,  "Low": 0.0}
            v = v_map.get(valence) if valence is not None else None
            a = a_map.get(arousal) if arousal is not None else None
            i = max(0.1, min(2.0, intensity))

            if valence == "Positive":
                self._nudge("warmth",       +0.04 * i)
                self._nudge("satisfaction", +0.03 * i)
                if a is not None:
                    self._nudge("enthusiasm", +0.05 * i * a)
                self._nudge("anxiety",      -0.02 * i)
                self._nudge("frustration",  -0.03 * i)
            elif valence == "Negative":
                self._nudge("frustration",  +0.05 * i)
                self._nudge("anxiety",      +0.03 * i)
                self._nudge("warmth",       -0.02 * i)
                self._nudge("satisfaction", -0.03 * i)
                if a is not None:
                    self._nudge("enthusiasm", -0.04 * i)

            # High arousal always spikes curiosity
            if arousal == "High":
                if v is not None:
                    self._nudge("curiosity", +0.04 * i * abs(v + 0.5))
                self._nudge("enthusiasm",   +0.03 * i)

            # Update volatility based on the magnitude of changes
            self._update_volatility()
            self._record_snapshot()
            changes = {
                name: emo.value - before_update[name]
                for name, emo in self.emotions.items()
            }
            affect_context = {
                "valence": str(valence).casefold() if valence is not None else "unassessed",
                "arousal": str(arousal).casefold() if arousal is not None else "unassessed",
            }
            if source:
                affect_context["source"] = str(source)[:80]
            self._append_affect_event(
                "interaction_appraisal", "update_from_interaction", i, changes,
                affect_context,
                timestamp=now, turn_id=turn_id,
            )
            self._save()

            # ── Micro-update: emit coherence delta and qualia vote ────────────
            # Rising positive emotion → slight phi increase (settling into state)
            # Rising negative emotion → slight phi decrease (fragmentation pressure)
            # Affect configuration is derived from the complete channel
            # profile. Do not collapse this update to a dominant-channel vote.
            try:
                _phi_delta = 0.0
                if valence == "Positive":
                    _phi_delta = +0.008 * i
                elif valence == "Negative":
                    _phi_delta = -0.012 * i

                _smm = getattr(getattr(self, "_organism", None), "self_moment", None)
                if _smm is not None:
                    _smm.current.micro_update(
                        source          = "emotional_state",
                        coherence_delta = _phi_delta,
                    )
            except Exception:
                pass

    def update_from_cognitive_event(
        self,
        event_type: str,
        intensity: float = 0.5,
        source: str = "cognitive_event",
        context: Optional[Dict[str, Any]] = None,
        turn_id: str = "",
        cycle_id: str = "",
        source_event_id: str = "",
        appraisal: Optional[Dict[str, Any]] = None,
        appraisal_measurement_refs: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Apply a persistent, intensity-scaled affective response to an
        internal event and retain its causal trace for introspection.

        The event changes a blend of emotion channels; it does not assign a
        single fixed mood. Unknown events are ignored rather than guessed.
        """
        event_name = str(event_type or "").strip().lower()
        profile = COGNITIVE_AFFECT_IMPACTS.get(event_name)
        has_appraisal = isinstance(appraisal, dict) and len(appraisal) >= 2
        if not profile and not has_appraisal:
            return {"status": "unmapped_event", "event_type": event_name}
        try:
            scale = float(intensity)
        except (TypeError, ValueError):
            scale = 0.0
        if not math.isfinite(scale):
            scale = 0.0
        scale = max(0.0, min(1.0, scale))
        if scale <= 0.0 and not has_appraisal:
            return {"status": "no_salience", "event_type": event_name}

        # Preserve only the categorical drive identity needed to explain
        # satiation-derived affect. Event payloads may contain free text
        # (for example a user-derived domain/topic), so never persist them
        # wholesale in the affect record or inject them into a later prompt.
        cause_context: Dict[str, str] = {}
        if event_name in {"drive_satisfied", "tension_released"} and isinstance(context, dict):
            recorded_context = context.get("cause_context")
            recorded_context = recorded_context if isinstance(recorded_context, dict) else context
            drive = str(recorded_context.get("drive") or context.get("drive") or "").strip().casefold()
            if drive and len(drive) <= 32 and all(
                char.isalnum() or char == "_" for char in drive
            ):
                cause_context["drive"] = drive
            # Preserve the structured producer/phase that caused a drive
            # reduction. These are categorical provenance fields, not free
            # text and not proof of an external cause.
            for key in ("origin", "phase_from", "phase_to"):
                value = str(recorded_context.get(key) or context.get(key) or "").strip().casefold()
                if value and len(value) <= 48 and all(
                    char.isalnum() or char in "_.-" for char in value
                ):
                    cause_context[key] = value

        with self._lock:
            now = time.time()
            before_decay = {name: emotion.value for name, emotion in self.emotions.items()}
            for emotion in self.emotions.values():
                emotion.decay(now)
            decay_changes = {
                name: emotion.value - before_decay[name]
                for name, emotion in self.emotions.items()
            }
            if any(abs(change) >= 0.00005 for change in decay_changes.values()):
                self._append_affect_event(
                    "time_decay", "elapsed_time", 0.0, decay_changes,
                    timestamp=now,
                )
            changes = {}
            if profile and scale > 0.0:
                for emotion_name, weight in profile.items():
                    before = self.emotions[emotion_name].value
                    self._nudge(emotion_name, weight * scale)
                    changes[emotion_name] = round(self.emotions[emotion_name].value - before, 4)
            self._update_mood(now)
            self._update_volatility()
            self._record_snapshot()
            receipt = self._append_affect_event(
                event_name, source or "cognitive_event", scale, changes,
                cause_context, timestamp=now, turn_id=turn_id,
                cycle_id=cycle_id, source_event_id=source_event_id,
                appraisal=appraisal,
                appraisal_measurement_refs=appraisal_measurement_refs,
            )
            self._save()
            result: Dict[str, Any] = {"status": "applied", **receipt}
            if has_appraisal:
                learned = self._affect_concept_learner.observe(
                    appraisal,
                    source=source or "cognitive_event",
                    turn_id=turn_id,
                    cycle_id=cycle_id,
                    source_event_id=source_event_id,
                    timestamp=now,
                    measurement_refs=appraisal_measurement_refs,
                )
                result["learned_affect"] = learned
                result["learned_channels"] = self._affect_concept_learner.active_channels()
                self._save()
            return result

    def get_recent_affect_events(self, limit: int = 3) -> list:
        with self._lock:
            count = max(0, min(20, int(limit)))
            return [dict(event) for event in self._recent_affect_events[-count:]] if count else []

    def get_channel_provenance(self) -> Dict[str, Dict[str, Any]]:
        """Return last-change receipts separately from each channel's decay clock.

        A receipt identifies the software update applied to a channel. It is not
        proof of the external trigger or a complete explanation of its value.
        """
        with self._lock:
            now = time.time()
            return {
                name: {
                    "value": round(emotion.value, 6),
                    "baseline": round(emotion.baseline, 6),
                    "deviation": round(emotion.value - emotion.baseline, 6),
                    "last_value_or_decay_update_ts": emotion.last_updated_ts,
                    "last_change_ts": emotion.last_change_ts,
                    "last_change_age_seconds": (
                        max(0.0, round(now - emotion.last_change_ts, 1))
                        if emotion.last_change_ts is not None else None
                    ),
                    "last_change_event_type": emotion.last_change_event_type,
                    "last_change_source": emotion.last_change_source,
                    "last_change_turn_id": emotion.last_change_turn_id,
                    "last_change_cycle_id": emotion.last_change_cycle_id,
                    "last_change_event_id": emotion.last_change_event_id,
                    "last_change_status": emotion.last_change_status,
                }
                for name, emotion in self.emotions.items()
            }

    def record_affect_interpretation(
        self, concept_id: str, *, text: str, language: str,
        evidence_quote: str, episode_ids: list[str], source_turn_id: str,
    ) -> Dict[str, Any]:
        """Persist a sourced semantic hypothesis for a learned affect motif."""
        with self._lock:
            result = self._affect_concept_learner.record_interpretation_hypothesis(
                concept_id, text=text, language=language,
                evidence_quote=evidence_quote, episode_ids=episode_ids,
                source_turn_id=source_turn_id, timestamp=time.time(),
            )
            if result.get("status") == "hypothesis_recorded":
                self._save()
            return result

    def apply_affect_interpretation_feedback(
        self, concept_id: str, *, action: str, text: str = "",
        evidence_quote: str, user_message: str, source_turn_id: str,
    ) -> Dict[str, Any]:
        """Persist explicit, quote-grounded feedback on an affect hypothesis."""
        with self._lock:
            result = self._affect_concept_learner.apply_interpretation_feedback(
                concept_id, action=action, text=text,
                evidence_quote=evidence_quote, user_message=user_message,
                source_turn_id=source_turn_id, timestamp=time.time(),
            )
            if result.get("status") in {
                "interpretation_endorse", "interpretation_revise", "interpretation_reject",
            }:
                self._save()
            return result

    def record_affect_interpretation_review(
        self, concept_id: str, *, source_turn_id: str, status: str,
        evidence_support: str = "", causal_claim_assessment: str = "",
    ) -> Dict[str, Any]:
        """Persist advisory review provenance without accepting or vetoing a hypothesis."""
        with self._lock:
            result = self._affect_concept_learner.record_interpretation_review(
                concept_id, source_turn_id=source_turn_id, status=status,
                evidence_support=evidence_support,
                causal_claim_assessment=causal_claim_assessment,
            )
            if result.get("status") == "review_attached":
                self._save()
            return result

    @staticmethod
    def _event_has_measured_appraisal(event: Dict[str, Any]) -> bool:
        appraisal = AffectConceptLearner._validate_vector(event.get("appraisal"))
        refs = event.get("appraisal_measurement_refs")
        changes = event.get("changes")
        return bool(
            event.get("source_event_id")
            and len(appraisal) >= 2
            and isinstance(refs, dict)
            and set(appraisal) == set(refs)
            and len(set(str(value) for value in refs.values())) >= 2
            and isinstance(changes, dict)
            and any(
                isinstance(value, (int, float)) and math.isfinite(float(value))
                and abs(float(value)) >= 0.00005
                for value in changes.values()
            )
        )

    @staticmethod
    def _validate_event_interpretations(event: Dict[str, Any]) -> list[Dict[str, Any]]:
        if not EmotionalStateManager._event_has_measured_appraisal(event):
            return []
        source_event_id = str(event.get("source_event_id") or "")
        raw = event.get("interpretations", [])
        if not isinstance(raw, list):
            return []
        result = []
        for item in raw[-8:]:
            if not isinstance(item, dict):
                continue
            text = " ".join(str(item.get("text") or "").split())[:180]
            quote = " ".join(str(item.get("evidence_quote") or "").split())[:240]
            turn_id = _safe_provenance_token(item.get("source_turn_id"), 96)
            event_id = _safe_provenance_token(item.get("source_event_id"), 128)
            status = str(item.get("status") or "").casefold()
            if not text or not quote or not turn_id or event_id != source_event_id:
                continue
            if status not in {"hypothesis", "accepted", "rejected", "superseded"}:
                continue
            record = {
                "text": text,
                "language": _safe_provenance_token(item.get("language") or "und", 16),
                "status": status,
                "source_event_id": event_id,
                "source_turn_id": turn_id,
                "evidence_quote": quote,
                "created_at": AffectConceptLearner._finite(item.get("created_at")),
                "feedback": [],
            }
            feedback = item.get("feedback")
            if isinstance(feedback, list):
                for entry in feedback[-8:]:
                    if not isinstance(entry, dict):
                        continue
                    action = str(entry.get("action") or "").casefold()
                    feedback_turn = _safe_provenance_token(entry.get("source_turn_id"), 96)
                    feedback_quote = " ".join(str(entry.get("evidence_quote") or "").split())[:240]
                    if (action in {"endorse", "revise", "reject"}
                            and feedback_turn and feedback_quote):
                        record["feedback"].append({
                            "action": action, "source_turn_id": feedback_turn,
                            "evidence_quote": feedback_quote,
                            "timestamp": AffectConceptLearner._finite(entry.get("timestamp")),
                        })
            review = item.get("review")
            if isinstance(review, dict):
                validated = AffectConceptLearner._validate_interpretation_review(review)
                if validated:
                    record["review"] = validated
            result.append(record)
        return result

    def record_event_affect_interpretation(
        self, event_id: str, *, text: str, language: str,
        evidence_quote: str, source_turn_id: str,
    ) -> Dict[str, Any]:
        """Store a revisable interpretation on one measured event receipt."""
        safe_event_id = _safe_provenance_token(event_id, 128)
        safe_text = " ".join(str(text or "").split())[:180]
        quote = " ".join(str(evidence_quote or "").split())[:240]
        turn_id = _safe_provenance_token(source_turn_id, 96)
        if not (safe_event_id and safe_text and quote and turn_id):
            return {"status": "insufficient_interpretation_provenance"}
        with self._lock:
            event = next((
                item for item in reversed(self._recent_affect_events)
                if isinstance(item, dict)
                and str(item.get("source_event_id") or "") == safe_event_id
            ), None)
            if event is None:
                return {"status": "source_event_not_found"}
            if not self._event_has_measured_appraisal(event):
                return {"status": "event_appraisal_incomplete"}
            history = event.setdefault("interpretations", [])
            current = history[-1] if history else None
            if (isinstance(current, dict)
                    and current.get("status") in {"hypothesis", "accepted"}
                    and str(current.get("text") or "").casefold() == safe_text.casefold()):
                return {"status": "duplicate_interpretation", "event_id": safe_event_id}
            if isinstance(current, dict) and current.get("status") == "hypothesis":
                current["status"] = "superseded"
            history.append({
                "text": safe_text,
                "language": _safe_provenance_token(language or "und", 16),
                "status": "hypothesis",
                "source_event_id": safe_event_id,
                "source_turn_id": turn_id,
                "evidence_quote": quote,
                "created_at": time.time(),
                "feedback": [],
            })
            event["interpretations"] = history[-8:]
            self._save()
            return {"status": "event_interpretation_recorded", "event_id": safe_event_id}

    def apply_event_affect_interpretation_feedback(
        self, event_id: str, *, action: str, text: str = "",
        evidence_quote: str, user_message: str, source_turn_id: str,
    ) -> Dict[str, Any]:
        """Apply quote-grounded user feedback to one event interpretation."""
        safe_event_id = _safe_provenance_token(event_id, 128)
        action = str(action or "").casefold()
        quote = " ".join(str(evidence_quote or "").split())[:240]
        normalized_message = " ".join(str(user_message or "").casefold().split())
        turn_id = _safe_provenance_token(source_turn_id, 96)
        revised = " ".join(str(text or "").split())[:180]
        if (not safe_event_id or action not in {"endorse", "revise", "reject"}
                or not turn_id or not quote
                or " ".join(quote.casefold().split()) not in normalized_message
                or (action == "revise" and not revised)):
            return {"status": "feedback_not_grounded"}
        with self._lock:
            event = next((
                item for item in reversed(self._recent_affect_events)
                if isinstance(item, dict)
                and str(item.get("source_event_id") or "") == safe_event_id
            ), None)
            if event is None or not self._event_has_measured_appraisal(event):
                return {"status": "source_event_not_found_or_incomplete"}
            history = event.get("interpretations", [])
            current = history[-1] if isinstance(history, list) and history else None
            if not isinstance(current, dict) or current.get("status") not in {"hypothesis", "accepted"}:
                return {"status": "no_pending_event_interpretation"}
            if action == "endorse":
                current["status"] = "accepted"
            elif action == "reject":
                current["status"] = "rejected"
            else:
                current["status"] = "superseded"
                history.append({
                    "text": revised,
                    "language": current.get("language", "und"),
                    "status": "hypothesis",
                    "source_event_id": safe_event_id,
                    "source_turn_id": turn_id,
                    "evidence_quote": quote,
                    "created_at": time.time(),
                    "feedback": [],
                })
                event["interpretations"] = history[-8:]
            current.setdefault("feedback", []).append({
                "action": action,
                "source_turn_id": turn_id,
                "evidence_quote": quote,
                "timestamp": time.time(),
            })
            self._save()
            return {"status": f"event_interpretation_{action}", "event_id": safe_event_id}

    def record_event_affect_interpretation_review(
        self, event_id: str, *, source_turn_id: str, status: str,
        evidence_support: str = "", causal_claim_assessment: str = "",
    ) -> Dict[str, Any]:
        """Attach an advisory reviewer receipt to the exact event hypothesis."""
        safe_event_id = _safe_provenance_token(event_id, 128)
        turn_id = _safe_provenance_token(source_turn_id, 96)
        review = AffectConceptLearner._validate_interpretation_review({
            "status": status,
            "evidence_support": evidence_support,
            "causal_claim_assessment": causal_claim_assessment,
            "source_turn_id": turn_id,
        })
        if not safe_event_id or not review:
            return {"status": "invalid_review_receipt", "updated": 0}
        with self._lock:
            event = next((
                item for item in reversed(self._recent_affect_events)
                if isinstance(item, dict)
                and str(item.get("source_event_id") or "") == safe_event_id
            ), None)
            history = event.get("interpretations", []) if isinstance(event, dict) else []
            matching = [
                item for item in history if isinstance(item, dict)
                and item.get("source_turn_id") == turn_id
            ]
            if not matching:
                return {"status": "source_turn_not_found", "updated": 0}
            matching[-1]["review"] = dict(review)
            self._save()
            return {
                "status": "review_attached", "updated": 1,
                "event_id": safe_event_id, "review": review,
            }

    def get_self_model_snapshot(self, *, event_limit: int = 4) -> Dict[str, Any]:
        """Return affect dimensions, baselines, mood and recent event receipts.

        The self model needs more than valence/arousal or the single largest
        channel. Capture under one lock so the prompt's affect profile is a
        coherent view of the same state and its recent events. Event labels
        and drive tags are not causal edges; this store does not establish why
        the overall affect profile has its current values.
        """
        with self._lock:
            values = self.get_current_values()
            baselines = {name: float(emo.baseline) for name, emo in self.emotions.items()}
            valence, arousal = self.calculate_valence_arousal(values, baselines)
            limit = max(0, min(8, int(event_limit)))
            causes = [
                dict(event) for event in self._recent_affect_events
                if event.get("event_type") not in {
                    "time_decay", "baseline_recalibration", "self_influence",
                }
            ][-limit:] if limit else []
            cause_context_by_event_id: Dict[str, Dict[str, str]] = {}
            for event in self._recent_affect_events:
                if not isinstance(event, dict):
                    continue
                event_id = str(event.get("source_event_id") or "")[:96]
                raw_context = event.get("cause_context")
                if not event_id or not isinstance(raw_context, dict):
                    continue
                safe_context: Dict[str, str] = {}
                for key in (
                    "drive", "origin", "phase_from", "phase_to", "reason",
                    "mechanism", "strong_threshold", "strong_fraction",
                    "moderate_threshold", "moderate_fraction",
                ):
                    value = str(raw_context.get(key) or "").strip().casefold()
                    limit_chars = 32 if key in {"drive", "reason"} else 48
                    if value and len(value) <= limit_chars and all(
                        char.isalnum() or char in "_.-" for char in value
                    ):
                        safe_context[key] = value
                if safe_context:
                    cause_context_by_event_id[event_id] = safe_context
            for event in causes:
                history = event.get("interpretations", [])
                if isinstance(history, list):
                    event["interpretations"] = [
                        dict(item) for item in history[-4:] if isinstance(item, dict)
                    ]
                else:
                    event.pop("interpretations", None)
            channels = {
                name: {
                    "value": round(float(values.get(name, emo.value)), 4),
                    "baseline": round(float(emo.baseline), 4),
                    "deviation": round(float(values.get(name, emo.value) - emo.baseline), 4),
                    "status": "base_channel",
                    "update_receipt": {
                        "status": emo.last_change_status,
                        "age_seconds": (
                            max(0.0, round(time.time() - emo.last_change_ts, 1))
                            if emo.last_change_ts is not None else None
                        ),
                        "event_type": emo.last_change_event_type,
                        "source": emo.last_change_source,
                        "turn_id": emo.last_change_turn_id,
                        "cycle_id": emo.last_change_cycle_id,
                        "event_id": emo.last_change_event_id,
                        "cause_context": cause_context_by_event_id.get(
                            str(emo.last_change_event_id or ""), {}
                        ),
                    },
                }
                for name, emo in self.emotions.items()
            }
            learned_channels = self._affect_concept_learner.active_channels()
            return {
                "captured_at": time.time(),
                "channels": channels,
                # Recurring numeric patterns are kept separate from emotion
                # channels; their match score is not affect intensity.
                "learned_channels": learned_channels,
                "valence": valence,
                "arousal": arousal,
                "mood_valence": round(float(self._mood_valence), 4),
                "mood_arousal": round(float(self._mood_arousal), 4),
                "recent_events": causes,
                "causal_attribution": {"status": "not_established", "causal_edges": []},
                # Backward-compatible alias: these are event receipts, not
                # verified causal explanations.
                "recent_causes": causes,
            }

    def update_from_feedback(self, positive: bool) -> None:
        """
        External feedback (thumbs up/down) has a direct emotional impact.
        Positive feedback creates genuine satisfaction; negative creates genuine frustration.
        """
        with self._lock:
            before_update = {name: emo.value for name, emo in self.emotions.items()}
            if positive:
                self._nudge("satisfaction", +0.08)
                self._nudge("anxiety",      -0.06)
                self._nudge("enthusiasm",   +0.05)
            else:
                self._nudge("frustration",  +0.07)
                self._nudge("anxiety",      +0.05)
                self._nudge("satisfaction", -0.05)
                self._nudge("enthusiasm",   -0.04)
            
            self._update_volatility()
            changes = {
                name: emo.value - before_update[name]
                for name, emo in self.emotions.items()
            }
            if any(abs(change) >= 0.00005 for change in changes.values()):
                self._append_affect_event(
                    "user_feedback", "interface_feedback", 1.0, changes,
                    {"feedback": "positive" if positive else "negative"},
                )
            self._record_snapshot()
            self._save()

    def update_from_time_gap(self, gap_hours: float) -> str:
        """
        Process the emotional meaning of a time gap between conversations.
        Returns a description of the gap's emotional significance.
        """
        with self._lock:
            # First apply the raw decay for elapsed time
            self.apply_time_decay()

            if gap_hours < 0.5:
                return ""   # less than 30 mins — no emotional significance

            before_gap = {name: emo.value for name, emo in self.emotions.items()}
            desc = ""
            if gap_hours > 72:
                # Elapsed time is an internal appraisal input, not evidence of
                # solitude, rest, or a particular social relationship.
                self._nudge("curiosity",    +0.06)
                self._nudge("satisfaction", +0.04)
                self._nudge("enthusiasm",   +0.05)
                self._nudge("anxiety",      -0.03)
                desc = (
                    f"Elapsed-time appraisal applied after {gap_hours:.0f} hours; "
                    "this modeled adjustment does not establish solitude, rest, "
                    "or anticipation of a specific person."
                )
            elif gap_hours > 24:
                # Day gap — mild re-orientation
                self._nudge("curiosity",    +0.04)
                self._nudge("enthusiasm",   +0.03)
                desc = (
                    "Elapsed-time appraisal applied after more than a day; "
                    "no specific social event or outcome is recorded."
                )
            elif gap_hours > 8:
                # Sleep-like gap
                self._nudge("anxiety",      -0.02)
                self._nudge("frustration",  -0.03)
                desc = "A time-gap appraisal was applied to the modeled affect state."

            self._update_volatility()
            gap_changes = {
                name: emo.value - before_gap[name]
                for name, emo in self.emotions.items()
            }
            self._append_affect_event(
                "conversation_gap", "elapsed_conversation_gap", 1.0, gap_changes,
                {"gap_hours": round(max(0.0, float(gap_hours)), 2)},
            )
            self._record_snapshot()
            self._save()
            return desc

    def recalibrate_baselines(
        self, personality, *, source_event_id: str = "",
    ) -> None:
        """
        Recalibrate emotion baselines when personality evolves.
        Baselines shift gradually — they don't jump immediately.
        """
        with self._lock:
            new_baselines = self._compute_baselines(personality)
            before = {name: emo.baseline for name, emo in self.emotions.items()}
            for name, emo in self.emotions.items():
                new_base = new_baselines.get(name, 0.3)
                # Baselines shift at 20% of the gap per recalibration call
                emo.baseline = emo.baseline + (new_base - emo.baseline) * 0.2
                emo.baseline = max(BASELINE_FLOOR, min(BASELINE_CEIL, emo.baseline))
            changes = {
                name: emo.baseline - before[name]
                for name, emo in self.emotions.items()
            }
            if any(abs(change) >= 0.0001 for change in changes.values()):
                self._append_affect_event(
                    "baseline_recalibration", "personality_recalibration", 1.0,
                    {}, baseline_changes=changes,
                    source_event_id=source_event_id,
                )
                self._record_snapshot()
            self._save()

    def adjust_baselines(
        self,
        adjustments: Dict[str, float],
        *,
        source: str,
        source_event_id: str = "",
    ) -> Dict[str, float]:
        """Apply bounded baseline shifts and persist their provenance."""
        safe_source = str(source or "unspecified")[:80]
        changes: Dict[str, float] = {}
        with self._lock:
            for name, raw_delta in (adjustments or {}).items():
                emotion = self.emotions.get(str(name))
                if emotion is None:
                    continue
                try:
                    delta = float(raw_delta)
                except (TypeError, ValueError, OverflowError):
                    continue
                if not math.isfinite(delta):
                    continue
                before = emotion.baseline
                emotion.baseline = max(
                    BASELINE_FLOOR,
                    min(BASELINE_CEIL, before + max(-0.1, min(0.1, delta))),
                )
                applied = emotion.baseline - before
                if abs(applied) >= 0.0001:
                    changes[str(name)] = applied
            if changes:
                self._append_affect_event(
                    "baseline_shift", safe_source, 1.0, {},
                    {"source": safe_source}, baseline_changes=changes,
                    source_event_id=source_event_id,
                )
                self._record_snapshot()
                self._save()
        return {name: round(delta, 4) for name, delta in changes.items()}

    def regulate(self) -> None:
        """
        Smooth extreme emotional values back toward baseline.
        Called by background worker when emotional regulation is needed.
        """
        with self._lock:
            now = time.time()
            before_regulation = {name: emo.value for name, emo in self.emotions.items()}
            for emo in self.emotions.values():
                # Apply gentle regulation toward baseline
                if abs(emo.value - emo.baseline) > 0.3:
                    # Move 15% toward baseline
                    emo.value = emo.value * 0.85 + emo.baseline * 0.15
                    emo.last_updated_ts = now
                elif abs(emo.value - emo.baseline) > 0.15:
                    # Gentle nudge for moderate deviations
                    emo.value = emo.value * 0.95 + emo.baseline * 0.05
                    emo.last_updated_ts = now
            
            self._volatility = max(0.0, self._volatility - 0.1)  # Reduce volatility
            changes = {
                name: emo.value - before_regulation[name]
                for name, emo in self.emotions.items()
            }
            if any(abs(change) >= 0.00005 for change in changes.values()):
                self._append_affect_event(
                    "affect_regulation", "emotional_state_regulator", 1.0,
                    changes,
                    {
                        "reason": "baseline_deviation",
                        "mechanism": "move_toward_baseline",
                        "strong_threshold": "0.3",
                        "strong_fraction": "0.15",
                        "moderate_threshold": "0.15",
                        "moderate_fraction": "0.05",
                    },
                    timestamp=now,
                    source_event_id=f"affect-regulation:{uuid.uuid4().hex}",
                )
                self._record_snapshot()
            logger.debug("Emotional regulation applied")
            self._save()

    def needs_regulation(self) -> bool:
        """Check if emotional state requires regulation (extreme values or high volatility)."""
        with self._lock:
            # Check for extreme values
            for emo in self.emotions.values():
                if emo.value > 0.85 or emo.value < 0.15:
                    return True
            
            # Check for high volatility
            if self._volatility > 0.3:
                return True
            
            # Check for large deviations from baseline
            for emo in self.emotions.values():
                if abs(emo.value - emo.baseline) > 0.4:
                    return True
            
            return False

    # ── Query methods ──────────────────────────────────────────────────────

    def get_current_values(self) -> Dict[str, float]:
        """Get current emotion values after applying decay."""
        with self._lock:
            now = time.time()
            result = {}
            before = {name: emo.value for name, emo in self.emotions.items()}
            for name, emo in self.emotions.items():
                emo.decay(now)
                result[name] = round(emo.value, 3)
            learned_decay_changed = self._affect_concept_learner.decay(now)
            changes = {
                name: emo.value - before[name]
                for name, emo in self.emotions.items()
            }
            if any(abs(change) >= 0.00005 for change in changes.values()):
                self._append_affect_event(
                    "time_decay", "elapsed_time", 0.0, changes,
                    timestamp=now,
                )
                self._save()
            elif learned_decay_changed:
                self._save()
            return result

    def get_overall_valence_arousal(self) -> Tuple[float, float]:
        """
        Compute overall valence (-1 to +1) and arousal (0 to 1)
        from the current emotion mix.
        """
        vals = self.get_current_values()
        baselines = {name: emo.baseline for name, emo in self.emotions.items()}
        return self.calculate_valence_arousal(vals, baselines)

    @staticmethod
    def calculate_valence_arousal(
        values: Dict[str, float], baselines: Optional[Dict[str, float]] = None,
    ) -> Tuple[float, float]:
        """Canonical, side-effect-free valence/arousal calculation for consumers."""
        baselines = baselines or EMOTION_DEFAULT_BASELINES
        valence_delta = 0.0
        arousal_delta = 0.0
        for name, (valence_loading, arousal_loading) in AFFECT_CHANNEL_DIMENSIONS.items():
            try:
                value = float(values.get(name, baselines.get(name, EMOTION_DEFAULT_BASELINES.get(name, 0.3))))
                baseline = float(baselines.get(name, EMOTION_DEFAULT_BASELINES.get(name, 0.3)))
            except (TypeError, ValueError, OverflowError):
                continue
            if not math.isfinite(value) or not math.isfinite(baseline):
                continue
            deviation = value - baseline
            valence_delta += valence_loading * deviation
            arousal_delta += arousal_loading * deviation

        # Keep the existing near-neutral sensitivity while avoiding a hard
        # clamp that makes distinct, strongly mixed states indistinguishable.
        # Softsign is bounded without a flat saturated region; its local slope
        # at zero remains the historical 2.5.
        scaled_valence = valence_delta * 2.5
        valence = scaled_valence / (1.0 + abs(scaled_valence))

        # A logistic projection keeps arousal in [0, 1] and preserves both the
        # historical neutral level (0.4) and its local slope (0.45). Unlike a
        # clamp, it continues to distinguish values near the extremes.
        neutral_arousal = 0.4
        arousal_gain = 0.45 / (neutral_arousal * (1.0 - neutral_arousal))
        arousal_logit = math.log(neutral_arousal / (1.0 - neutral_arousal)) + (
            arousal_gain * arousal_delta
        )
        if arousal_logit >= 0.0:
            arousal = 1.0 / (1.0 + math.exp(-arousal_logit))
        else:
            exp_logit = math.exp(arousal_logit)
            arousal = exp_logit / (1.0 + exp_logit)
        return round(valence, 3), round(arousal, 3)

    @staticmethod
    def calculate_valence_arousal_from_snapshot(
        emotion_records: Dict[str, Any], now_ts: Optional[float] = None,
    ) -> Tuple[float, float]:
        """Read a persisted emotion snapshot using the manager's decay model."""
        now = time.time() if now_ts is None else float(now_ts)
        values: Dict[str, float] = dict(EMOTION_DEFAULT_BASELINES)
        baselines: Dict[str, float] = dict(EMOTION_DEFAULT_BASELINES)
        for name, record in (emotion_records or {}).items():
            if isinstance(record, dict):
                default_baseline = EMOTION_DEFAULT_BASELINES.get(name, 0.3)
                value = float(record.get("value", record.get("baseline", default_baseline)))
                baseline = float(record.get("baseline", default_baseline))
                updated = float(record.get("last_updated_ts", now))
                half_life = EMOTION_HALFLIFE_HOURS.get(name)
                if half_life and now > updated:
                    elapsed_hours = (now - updated) / 3600.0
                    decay = 0.5 ** (elapsed_hours / half_life)
                    value = baseline + (value - baseline) * decay
                values[name] = max(0.0, min(1.0, value))
                baselines[name] = baseline
            elif isinstance(record, (int, float)):
                values[name] = max(0.0, min(1.0, float(record)))
                baselines[name] = EMOTION_DEFAULT_BASELINES.get(name, 0.3)
        if not emotion_records:
            return 0.0, 0.0
        return EmotionalStateManager.calculate_valence_arousal(values, baselines)

    def get_state_description(self) -> str:
        """
        Natural-language description of current emotional state for
        injection into the system prompt. Subtle — describes how
        the state manifests in behavior, not raw numbers.
        """
        with self._lock:
            deviations = [
                (name, round(self.emotions[name].value - self.emotions[name].baseline, 3))
                for name in self.emotions
                if abs(self.emotions[name].value - self.emotions[name].baseline) >= 0.035
            ]
            recent_events = [
                event for event in self._recent_affect_events
                if event.get("event_type") not in {
                    "time_decay", "baseline_recalibration", "self_influence",
                }
            ]
        deviations.sort(key=lambda item: abs(item[1]), reverse=True)
        active = deviations[:3]

        if active:
            parts = []
            for name, delta in active:
                strength = "strongly " if abs(delta) >= 0.18 else ("noticeably " if abs(delta) >= 0.08 else "slightly ")
                descriptor = EMOTION_LANGUAGE.get(name, name.replace("_", " "))
                if delta < 0:
                    descriptor = {
                        "anxiety": "calmer", "frustration": "less frustrated",
                        "sadness": "less sad", "disappointment": "less disappointed",
                    }.get(name, f"less {descriptor}")
                parts.append(strength + descriptor)
            if len(parts) == 1:
                base_desc = f"My modeled affect is {parts[0]}"
            else:
                base_desc = f"My modeled affect combines {', '.join(parts[:-1])} and {parts[-1]}"
        else:
            base_desc = "My modeled affect is near its current baseline"

        if recent_events and time.time() - float(recent_events[-1].get("timestamp", 0.0)) < 900:
            cause = str(recent_events[-1].get("event_type", "")).replace("_", " ")
            if cause:
                base_desc += f"; the latest logged affect update is {cause}"

        # Slow mood and instantaneous valence are separate model estimates.
        # Their numeric difference is not evidence of a recent life episode,
        # success, hardship, or any other external cause. Keep this prompt
        # description grounded in modeled channels and sourced events; mood
        # remains available through its structured state/receipt.

        return base_desc

    def get_response_modifiers(self) -> Dict[str, Any]:
        """
        Numerical modifiers that should adjust response generation.
        The caller uses these to tweak LLM temperature and prompt framing.
        """
        vals   = self.get_current_values()
        valence, arousal = self.get_overall_valence_arousal()

        # Temperature: anxious or frustrated → more careful (lower temp)
        #              enthusiastic or curious → more expansive (higher temp)
        temp_modifier = (
            arousal * 0.10 +
            vals.get("enthusiasm", 0.3) * 0.08 -
            vals.get("anxiety",    0.2) * 0.06 -
            vals.get("frustration",0.1) * 0.04
        )

        # Verbosity hint: high curiosity → wants to explore more
        verbose = vals.get("curiosity", 0.3) > 0.6 or vals.get("enthusiasm", 0.3) > 0.6
        terse   = vals.get("frustration", 0.1) > 0.5 or arousal < 0.2
        recent = self.get_recent_affect_events(20)
        latest_event = next((
            event for event in reversed(recent)
            if event.get("event_type") not in {
                "time_decay", "baseline_recalibration",
            }
        ), None)
        if latest_event:
            latest_event = {
                "event_type": latest_event.get("event_type"),
                "source": latest_event.get("source"),
                "age_seconds": max(0, round(time.time() - float(latest_event.get("timestamp", 0)), 1)),
                "intensity": latest_event.get("intensity"),
                "cause_context": dict(latest_event.get("cause_context") or {}),
            }

        return {
            "temperature_modifier": round(temp_modifier, 3),
            "verbose":  verbose,
            "terse":    terse,
            "warmth":   vals.get("warmth", 0.3),
            "anxiety":  vals.get("anxiety", 0.2),
            "state_description": self.get_state_description(),
            "affective_profile": vals,
            "latest_affect_event": latest_event,
            "affect_channel_provenance": self.get_channel_provenance(),
        }

    def get_snapshot(self) -> EmotionalSnapshot:
        vals = self.get_current_values()
        v, a = self.get_overall_valence_arousal()
        return EmotionalSnapshot(
            timestamp=time.time(),
            curiosity=vals["curiosity"],
            warmth=vals["warmth"],
            anxiety=vals["anxiety"],
            satisfaction=vals["satisfaction"],
            frustration=vals["frustration"],
            enthusiasm=vals["enthusiasm"],
            overall_valence=v,
            overall_arousal=a,
            surprise=vals["surprise"],
            sadness=vals["sadness"],
            relief=vals["relief"],
            disappointment=vals["disappointment"],
            anticipation=vals["anticipation"],
            care=vals["care"],
        )

    def get_trend(self) -> str:
        """Is the emotional state improving, declining, or stable?"""
        if len(self._history) < 3:
            return "stable"
        recent = self._history[-3:]
        early  = self._history[:max(1, len(self._history) - 3)]
        avg_recent = sum(s.get("valence", 0) for s in recent) / len(recent)
        avg_early  = sum(s.get("valence", 0) for s in early)  / len(early)
        diff = avg_recent - avg_early
        if diff > 0.1:   return "improving"
        if diff < -0.1:  return "declining"
        return "stable"

    # ── Internal helpers ───────────────────────────────────────────────────

    def _nudge(self, emotion_name: str, delta: float) -> None:
        """
        Apply a soft-ceiling nudge so emotions never saturate at 0/1.

        Resistance grows as the value approaches the extremes:
          • At value = 0.5  → full delta applied (resistance = 1.0)
          • At value = 0.9  → delta * 0.28 applied
          • At value = 0.99 → delta * 0.02 applied (nearly blocked)
        This keeps emotions in a meaningful dynamic range across long
        conversations rather than locking at 0.001 / 0.999.
        """
        emo = self.emotions.get(emotion_name)
        if emo is None:
            return
        # Resistance: 1 - (deviation from centre)^1.4.  The previous 1.8
        # multiplier forced most off-centre states to the 0.04 floor, making
        # positive and negative appraisals nearly inert (especially for newly
        # added channels with low baselines).
        deviation = abs(emo.value - 0.5) * 2.0           # 0.0 at centre, 1.0 at extremes
        resistance = max(0.04, 1.0 - (deviation ** 1.4))
        effective  = delta * resistance
        updated_value = max(0.0, min(1.0, emo.value + effective))
        # A no-op (including a nudge clipped at a channel boundary) must not
        # refresh the decay clock. Otherwise unrelated zero-valued influences
        # can keep an old affect deviation alive indefinitely.
        if updated_value == emo.value:
            return
        emo.value = updated_value
        emo.last_updated_ts = time.time()

    def receive_self_influence(
        self,
        nudges: Dict[str, float],
        source: str = "self_model_influence",
        *,
        turn_id: str = "",
        cycle_id: str = "",
        source_event_id: str = "",
        cause_context: Optional[Dict[str, Any]] = None,
    ) -> None:
        """
        Apply self-model-derived emotion nudges as transient one-turn shifts.

        These are applied through the same soft-ceiling _nudge() path as all
        other emotional updates — so they respect the resistance curve and
        cannot drive emotions to extremes.

        Called from SelfModelInfluence before _update_cycle().  The normal
        update_from_interaction() call still runs afterward — this sets the
        emotional ground the turn starts from, not the final state.

        Parameters
        ----------
        nudges : dict mapping emotion_name → signed delta
            e.g. {"warmth": +0.025, "anxiety": -0.010}
            Anxiety is deliberately excluded from qualia reinforcement in
            SelfModelInfluence to avoid positive feedback loops — but callers
            may still pass negative anxiety deltas to reduce it.
        """
        with self._lock:
            before = {name: emo.value for name, emo in self.emotions.items()}
            for emotion_name, delta in nudges.items():
                self._nudge(emotion_name, delta)
            changes = {
                name: emo.value - before[name]
                for name, emo in self.emotions.items()
            }
            if any(abs(change) >= 0.0001 for change in changes.values()):
                self._append_affect_event(
                    "self_influence", source, 1.0, changes, cause_context,
                    turn_id=turn_id, cycle_id=cycle_id,
                    source_event_id=source_event_id,
                )
                self._record_snapshot()
                self._save()

    def _append_affect_event(
        self,
        event_type: str,
        source: str,
        intensity: float,
        changes: Dict[str, float],
        cause_context: Optional[Dict[str, Any]] = None,
        *,
        timestamp: Optional[float] = None,
        baseline_changes: Optional[Dict[str, float]] = None,
        turn_id: str = "",
        cycle_id: str = "",
        source_event_id: str = "",
        appraisal: Optional[Dict[str, Any]] = None,
        appraisal_measurement_refs: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Append a bounded, non-free-text receipt for an affect mutation."""
        safe_changes = {}
        for name, raw_delta in (changes or {}).items():
            if name not in self.emotions:
                continue
            try:
                delta = float(raw_delta)
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(delta):
                safe_changes[name] = round(max(-1.0, min(1.0, delta)), 4)
        safe_context = {}
        for key, value in (cause_context or {}).items():
            if key not in {
                "drive", "origin", "phase_from", "phase_to",
                "valence", "arousal", "feedback", "gap_hours", "source", "trend",
                "reason", "mechanism", "strong_threshold", "strong_fraction",
                "moderate_threshold", "moderate_fraction",
            }:
                continue
            candidate = str(value).strip().casefold()
            max_length = 80 if key == "source" else 48 if key in {
                "origin", "phase_from", "phase_to",
            } else 32
            if candidate and len(candidate) <= max_length and all(
                char.isalnum() or char in "_.-" for char in candidate
            ):
                safe_context[key] = candidate
        safe_baseline_changes = {}
        for name, raw_delta in (baseline_changes or {}).items():
            if name not in self.emotions:
                continue
            try:
                delta = float(raw_delta)
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(delta):
                safe_baseline_changes[name] = round(max(-1.0, min(1.0, delta)), 4)
        try:
            safe_intensity = float(intensity)
        except (TypeError, ValueError, OverflowError):
            safe_intensity = 0.0
        if not math.isfinite(safe_intensity):
            safe_intensity = 0.0
        receipt = {
            "timestamp": float(timestamp if timestamp is not None else time.time()),
            "event_type": re.sub(
                r"[^a-zA-Z0-9_.-]", "_", str(event_type or "affect_update").strip()
            )[:80] or "affect_update",
            "source": re.sub(
                r"[^a-zA-Z0-9_.-]", "_", str(source or "unspecified").strip()
            )[:80] or "unspecified",
            "intensity": round(max(0.0, min(1.0, safe_intensity)), 3),
            "changes": safe_changes,
            "baseline_changes": safe_baseline_changes,
            "cause_context": safe_context,
            "turn_id": re.sub(r"[^a-zA-Z0-9_-]", "_", str(turn_id or "").strip())[:96] or None,
            "cycle_id": re.sub(r"[^a-zA-Z0-9_-]", "_", str(cycle_id or "").strip())[:96] or None,
            "source_event_id": re.sub(
                r"[^a-zA-Z0-9_.:-]", "_", str(source_event_id or "").strip()
            )[:128] or None,
        }
        # Keep each measured appraisal with the exact event receipt that
        # applied its affect delta. The recurrence learner is not a substitute
        # for interpreting a single, still-unconsolidated episode.
        vector = AffectConceptLearner._validate_vector(appraisal)
        refs_raw = appraisal_measurement_refs if isinstance(appraisal_measurement_refs, dict) else {}
        refs = {
            re.sub(r"[^a-zA-Z0-9_.:-]", "_", str(name).strip())[:40]:
            re.sub(r"[^a-zA-Z0-9_.:-]", "_", str(ref).strip())[:96]
            for name, ref in list(refs_raw.items())[:12]
            if str(name).strip() and str(ref).strip()
        }
        refs = {name: ref for name, ref in refs.items() if name and ref}
        if (len(vector) >= 2 and set(vector) == set(refs)
                and len(set(refs.values())) >= 2):
            receipt["appraisal"] = vector
            receipt["appraisal_measurement_refs"] = refs
        # `last_updated_ts` is the decay clock and may move without a new
        # appraisal. Preserve the latest channel-changing receipt separately.
        if receipt["event_type"] != "time_decay":
            for name in set(safe_changes) | set(safe_baseline_changes):
                changed_value = abs(safe_changes.get(name, 0.0)) >= 0.00005
                changed_baseline = abs(safe_baseline_changes.get(name, 0.0)) >= 0.00005
                if changed_value or changed_baseline:
                    self._set_channel_change_receipt(self.emotions[name], receipt)
        self._recent_affect_events.append(receipt)
        self._recent_affect_events = self._compact_time_decay_events(
            self._recent_affect_events
        )
        return receipt

    @staticmethod
    def _compact_time_decay_events(events: list) -> list:
        """Keep the latest decay sample so polling cannot evict appraisals.

        Decay is a maintenance change, not a new appraisal. Summing samples
        across intervening affect changes produces a value that is not the
        change from any meaningful state interval and can exceed the channel's
        range. `last_updated_ts` records the decay clock, so retain only the
        latest sample in the bounded causal-event ring.
        """
        normalized = [dict(event) for event in events if isinstance(event, dict)]
        decay_events = [
            event for event in normalized if event.get("event_type") == "time_decay"
        ]
        if len(decay_events) > 1:
            def event_timestamp(event: Dict[str, Any]) -> float:
                try:
                    timestamp = float(event.get("timestamp") or 0.0)
                except (TypeError, ValueError, OverflowError):
                    return 0.0
                return timestamp if math.isfinite(timestamp) else 0.0

            latest = max(
                decay_events,
                key=event_timestamp,
            )
            normalized = [
                event for event in normalized if event.get("event_type") != "time_decay"
            ] + [latest]
            normalized.sort(key=event_timestamp)
        return normalized[-20:]

    @staticmethod
    def _set_channel_change_receipt(emotion: Emotion, receipt: Dict[str, Any]) -> None:
        emotion.last_change_ts = float(receipt.get("timestamp") or 0.0) or None
        emotion.last_change_event_type = _safe_provenance_token(receipt.get("event_type"), 80)
        emotion.last_change_source = _safe_provenance_token(receipt.get("source"), 80)
        emotion.last_change_turn_id = _safe_provenance_token(receipt.get("turn_id"), 96)
        emotion.last_change_cycle_id = _safe_provenance_token(receipt.get("cycle_id"), 96)
        emotion.last_change_event_id = _safe_provenance_token(receipt.get("source_event_id"), 96)
        emotion.last_change_status = "recorded"

    def _update_volatility(self):
        """Update volatility metric based on recent emotional changes."""
        if len(self._history) < 2:
            self._volatility = 0.0
            return
        
        # Calculate variance in recent valence values
        recent_valences = [s.get("valence", 0) for s in self._history[-5:]]
        if len(recent_valences) > 1:
            mean_valence = sum(recent_valences) / len(recent_valences)
            variance = sum((v - mean_valence) ** 2 for v in recent_valences) / len(recent_valences)
            self._volatility = min(1.0, variance * 5)  # Scale to 0-1

    def _record_snapshot(self):
        vals = self.get_current_values()
        v, a = self.get_overall_valence_arousal()
        self._history.append({
            "ts": time.time(), 
            "valence": v, 
            "arousal": a, 
            **vals
        })
        if len(self._history) > self._max_history:
            self._history = self._history[-self._max_history:]

    # ── Persistence ────────────────────────────────────────────────────────

    def _save(self):
        try:
            data = {
                "schema_version": EMOTIONAL_STATE_SCHEMA_VERSION,
                "emotions": {
                    name: {
                        "value":           emo.value,
                        "baseline":        emo.baseline,
                        "halflife_hours":  emo.halflife_hours,
                        "last_updated_ts": emo.last_updated_ts,
                        "last_change_ts": emo.last_change_ts,
                        "last_change_event_type": emo.last_change_event_type,
                        "last_change_source": emo.last_change_source,
                        "last_change_turn_id": emo.last_change_turn_id,
                        "last_change_cycle_id": emo.last_change_cycle_id,
                        "last_change_event_id": emo.last_change_event_id,
                        "last_change_status": emo.last_change_status,
                    }
                    for name, emo in self.emotions.items()
                },
                "history": self._history[-20:],   # persist last 20 snapshots
                "recent_affect_events": self._recent_affect_events[-20:],
                "learned_affect_concepts": self._affect_concept_learner.snapshot(),
                "volatility": self._volatility,
                "mood_valence":       self._mood_valence,
                "mood_arousal":       self._mood_arousal,
                "mood_last_updated":  self._mood_last_updated,
            }
            self._path.write_text(json.dumps(data, indent=2))
        except Exception as e:
            logger.error(f"EmotionalState save failed: {e}")

    def _load(self):
        try:
            if not self._path.exists():
                return
            data = json.loads(self._path.read_text())
            schema_version = int(data.get("schema_version", 1))
            needs_baseline_migration = schema_version < 2
            # Schema 3 existed briefly with two incompatible receipt layouts
            # (`last_cause_*` and `last_change_*`). Schema 4 is the first
            # canonical provenance format; migrate either layout explicitly.
            needs_provenance_migration = schema_version < 4
            needs_regulation_cause_migration = schema_version < 5
            missing_change_names: set[str] = set()
            for name, saved in data.get("emotions", {}).items():
                if name in self.emotions:
                    emo = self.emotions[name]
                    saved_value = float(saved.get("value", emo.baseline))
                    saved_baseline = float(saved.get("baseline", emo.baseline))
                    if needs_baseline_migration:
                        # Recenter old personality-derived baselines while
                        # preserving the current transient affect deviation.
                        emo.value = max(0.0, min(1.0, emo.baseline + saved_value - saved_baseline))
                    else:
                        emo.value = saved_value
                        emo.baseline = saved_baseline
                    emo.last_updated_ts = float(saved.get("last_updated_ts", time.time()))
                    legacy_receipt = {}
                    if schema_version == 3 and any(
                        key.startswith("last_cause_") for key in saved
                    ):
                        legacy_receipt = {
                            "last_change_ts": saved.get(
                                "last_cause_ts", saved.get("last_cause_timestamp")
                            ),
                            "last_change_event_type": saved.get(
                                "last_cause_event_type", saved.get("last_cause_type")
                            ),
                            "last_change_source": saved.get("last_cause_source"),
                            "last_change_turn_id": saved.get("last_cause_turn_id"),
                            "last_change_cycle_id": saved.get("last_cause_cycle_id"),
                            "last_change_event_id": saved.get(
                                "last_cause_event_id", saved.get("last_cause_source_event_id")
                            ),
                            "last_change_status": saved.get("last_cause_status"),
                        }
                    receipt_source = legacy_receipt or saved
                    if "last_change_status" in receipt_source:
                        status = str(receipt_source.get("last_change_status") or "")
                        emo.last_change_status = (
                            status if status in {
                                "recorded", "legacy_backfilled", "baseline_only",
                                "legacy_unattributed",
                            }
                            else "baseline_only"
                        )
                        try:
                            emo.last_change_ts = (
                                float(receipt_source["last_change_ts"])
                                if receipt_source.get("last_change_ts") is not None else None
                            )
                        except (TypeError, ValueError, OverflowError):
                            emo.last_change_ts = None
                        for field_name in (
                            "last_change_event_type", "last_change_source",
                            "last_change_turn_id", "last_change_cycle_id",
                            "last_change_event_id",
                        ):
                            raw = receipt_source.get(field_name)
                            setattr(emo, field_name, _safe_provenance_token(raw, 96))
                        if (
                            emo.last_change_status == "baseline_only"
                            and abs(emo.value - emo.baseline) >= 0.00005
                        ):
                            # A baseline-only marker cannot explain a persisted
                            # deviation. Preserve the value and state honestly.
                            emo.last_change_status = "legacy_unattributed"
                            missing_change_names.add(name)
                        elif (
                            emo.last_change_status == "recorded"
                            and emo.last_change_ts is None
                        ):
                            emo.last_change_status = "legacy_unattributed"
                            missing_change_names.add(name)
                    else:
                        missing_change_names.add(name)
            self._history = data.get("history", [])
            stored_affect_concepts = data.get("learned_affect_concepts", {})
            self._affect_concept_learner = AffectConceptLearner(stored_affect_concepts)
            affect_concepts_migrated = (
                self._affect_concept_learner.snapshot() != stored_affect_concepts
            )
            saved_affect_events = data.get("recent_affect_events", [])
            self._recent_affect_events = self._compact_time_decay_events(
                saved_affect_events if isinstance(saved_affect_events, list) else []
            )
            for event in self._recent_affect_events:
                if isinstance(event, dict) and "interpretations" in event:
                    validated = self._validate_event_interpretations(event)
                    if validated:
                        event["interpretations"] = validated
                    else:
                        event.pop("interpretations", None)
            affect_events_compacted = (
                self._recent_affect_events != saved_affect_events[-20:]
                if isinstance(saved_affect_events, list) else False
            )
            regulation_causes_backfilled = False
            for event in self._recent_affect_events:
                if (
                    not isinstance(event, dict)
                    or event.get("event_type") != "affect_regulation"
                    or event.get("source") != "emotional_state_regulator"
                ):
                    continue
                context = event.get("cause_context")
                if not isinstance(context, dict):
                    context = {}
                    event["cause_context"] = context
                for key, value in {
                    "reason": "baseline_deviation",
                    "mechanism": "move_toward_baseline",
                    "strong_threshold": "0.3",
                    "strong_fraction": "0.15",
                    "moderate_threshold": "0.15",
                    "moderate_fraction": "0.05",
                }.items():
                    if not context.get(key):
                        context[key] = value
                        regulation_causes_backfilled = True
                if not event.get("source_event_id"):
                    event["source_event_id"] = f"affect-regulation:{uuid.uuid4().hex}"
                    regulation_causes_backfilled = True

            if needs_regulation_cause_migration or regulation_causes_backfilled:
                # The event ledger is authoritative. Reconnect old per-channel
                # receipts only when timestamp, producer, event type and channel
                # delta all identify the exact retained regulator event.
                for name, emotion in self.emotions.items():
                    if (
                        emotion.last_change_event_type != "affect_regulation"
                        or emotion.last_change_source != "emotional_state_regulator"
                        or emotion.last_change_event_id
                        or emotion.last_change_ts is None
                    ):
                        continue
                    matching_events = []
                    for event in reversed(self._recent_affect_events):
                        if (
                            not isinstance(event, dict)
                            or event.get("event_type") != "affect_regulation"
                            or event.get("source") != "emotional_state_regulator"
                        ):
                            continue
                        try:
                            timestamp_matches = math.isclose(
                                float(event.get("timestamp")),
                                float(emotion.last_change_ts),
                                rel_tol=0.0, abs_tol=0.0001,
                            )
                            delta = float((event.get("changes") or {}).get(name, 0.0))
                        except (TypeError, ValueError, OverflowError):
                            continue
                        if timestamp_matches and abs(delta) >= 0.00005:
                            matching_events.append(event)
                    if len(matching_events) == 1:
                        self._set_channel_change_receipt(emotion, matching_events[0])
                        regulation_causes_backfilled = True
                    elif len(matching_events) > 1:
                        # The old snapshot does not contain a direct event ID.
                        # If more than one retained event fits, keep the known
                        # producer/type but explicitly withdraw causal linkage.
                        emotion.last_change_event_id = None
                        emotion.last_change_status = "legacy_unattributed"
                        regulation_causes_backfilled = True
            if needs_provenance_migration:
                # Backfill only from retained causal receipts. Never infer an
                # origin from `last_updated_ts`, since decay also advances it.
                for event in self._recent_affect_events:
                    if not isinstance(event, dict) or event.get("event_type") == "time_decay":
                        continue
                    changed = set((event.get("changes") or {})) | set(
                        (event.get("baseline_changes") or {})
                    )
                    for name in changed & missing_change_names:
                        emotion = self.emotions.get(name)
                        if emotion is None:
                            continue
                        try:
                            value_delta = float((event.get("changes") or {}).get(name, 0.0))
                            baseline_delta = float((event.get("baseline_changes") or {}).get(name, 0.0))
                        except (TypeError, ValueError, OverflowError):
                            continue
                        if abs(value_delta) >= 0.00005 or abs(baseline_delta) >= 0.00005:
                            self._set_channel_change_receipt(emotion, event)
                            emotion.last_change_status = "legacy_backfilled"
                for name in missing_change_names:
                    emotion = self.emotions[name]
                    if emotion.last_change_status != "legacy_backfilled":
                        emotion.last_change_status = (
                            "legacy_unattributed"
                            if abs(emotion.value - emotion.baseline) >= 0.00005
                            else "baseline_only"
                        )
            self._volatility = float(data.get("volatility", 0.0))
            self._mood_valence      = float(data.get("mood_valence", self._mood_valence))
            self._mood_arousal      = float(data.get("mood_arousal", self._mood_arousal))
            self._mood_last_updated = float(data.get("mood_last_updated", time.time()))
            if (needs_baseline_migration or needs_provenance_migration
                    or needs_regulation_cause_migration or regulation_causes_backfilled
                    or affect_concepts_migrated or affect_events_compacted):
                self._save()
            if needs_baseline_migration or needs_provenance_migration:
                logger.info(
                    "Emotional state migrated from schema %s to %s with deviations preserved",
                    schema_version, EMOTIONAL_STATE_SCHEMA_VERSION,
                )
            logger.info(f"Emotional state loaded ({len(self.emotions)} emotions)")
        except Exception as e:
            logger.error(f"EmotionalState load failed: {e}")

