"""
cognition/active_empathy.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Active Empathy — turning a user-affect estimate into response-posture guidance.

What this adds
──────────────
The existing EmpathyEngine models what the user is feeling (vicarious
empathy). Flux explicitly asked for more: not just sharing feelings but
*actively caring about them*.

This module adds a proactive care layer:

  1. CareIntent — a response-posture proposal toward the user's wellbeing,
     generated from the affect model. It is guidance for composing a reply,
     not evidence about Lumina's current affect or the user's unobserved needs.

  2. Relational investment tracking — stores interaction history and care
     settings for each user. Stored history is not a current feeling.

  3. Response-posture guidance — produces a natural-language fragment from
     the user-affect read, injected into the system prompt as guidance.

  4. Compassion fatigue awareness — tracks whether PandoraBOX has been
     emotionally over-extended and needs to draw on reserves rather than
     performing care she doesn't have.

Prompt injection:
  [Response-posture guidance] <cautious suggestion based on the affect read>

Integration:
  Runs AFTER EmpathyEngine.read_user() — reads the AffectRead and
  the UserAffectModel to build a deeper care response.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


# ── Response-posture guidance derived from the user's affect read ────────────

CARE_BY_SIGNAL: Dict[str, str] = {
    "venting":       "Listen before offering advice; hold space.",
    "distressed":    "Acknowledge expressed distress and offer practical support; do not claim to know more.",
    "withdrawn":     "Keep the reply gentle and non-intrusive; do not infer why.",
    "challenging":   "Respond directly and honestly to the challenge.",
    "validating":    "Respond to the expressed need for recognition without empty agreement.",
    "playful":       "Match the user's light tone when appropriate.",
    "exploring":     "Engage with the user's expressed curiosity.",
    "seeking_answer":"Give a clear answer and distinguish known facts from uncertainty.",
}

CARE_BY_VALENCE: Dict[str, str] = {
    "negative": "The user-affect estimate is negative; its cause is not established.",
    "positive": "The user-affect estimate is positive; do not infer broader circumstances.",
    "neutral":  "The user-affect estimate is neutral.",
}


# ── Dataclasses ───────────────────────────────────────────────────────────────

@dataclass
class CareIntent:
    """A single instance of genuine care orientation toward a user."""
    user_id:       str
    timestamp:     float = field(default_factory=time.time)
    dominant_need: str = ""       # what does this person actually need?
    care_posture:  str = ""       # how I want to show up for them
    warmth_level:  float = 0.5    # 0 = professional distance, 1 = deep warmth
    is_proactive:  bool = False   # did I notice something they didn't say?


@dataclass
class RelationalInvestment:
    """
    PandoraBOX's growing investment in a particular user as an individual.
    This is what turns empathy from a process into a relationship.
    """
    user_id:         str
    interactions:    int   = 0
    care_moments:    int   = 0    # turns where genuine care was active
    warmth_trend:    float = 0.5  # rolling average of warmth_level
    known_struggles: List[str] = field(default_factory=list)
    known_joys:      List[str] = field(default_factory=list)
    last_seen:       float = field(default_factory=time.time)


@dataclass
class ActiveEmpathyState:
    """Persisted state."""
    investments: Dict[str, Dict] = field(default_factory=dict)  # user_id → RelationalInvestment
    total_care_moments: int = 0
    compassion_reserve: float = 1.0   # 0 = fatigued, 1 = fully present


# ── Engine ────────────────────────────────────────────────────────────────────

class ActiveEmpathy:
    """
    Transforms affect detection into genuine relational care.

    Usage
    -----
    ae = ActiveEmpathy(organism, path="data/persona/active_empathy.json")
    intent = ae.generate_care(user_id, affect_read, affect_model)
    frag   = ae.prompt_fragment(user_id)
    ae.record_exchange(user_id, ai_response)   # after each turn
    """

    COMPASSION_RECOVERY_PER_HOUR = 0.08    # reserve recovers while not in use
    FATIGUE_PER_DISTRESS_TURN    = 0.04    # hard distress calls draw on reserves

    def __init__(self, organism: Any, path: str = "data/persona/active_empathy.json"):
        self._org   = organism
        self._path  = Path(path)
        self._lock  = threading.RLock()
        self._state = ActiveEmpathyState()
        self._intents: Dict[str, CareIntent] = {}
        self._last_care_ts = time.time()
        self._load()
        logger.info(
            f"[ActiveEmpathy] Initialised — "
            f"{len(self._state.investments)} relational bonds tracked"
        )

    # ── Public API ────────────────────────────────────────────────────────────

    def generate_care(
        self,
        user_id:    str,
        affect_read: Any,     # AffectRead from EmpathyEngine
        affect_model: Any,    # UserAffectModel from EmpathyEngine
    ) -> CareIntent:
        """
        Generate a genuine care intent from the affect read.
        Call before building the prompt.
        """
        # Recover compassion reserve based on elapsed time
        self._recover_reserve()

        investment = self._get_investment(user_id)
        investment.interactions += 1
        investment.last_seen = time.time()

        # Determine dominant need
        signals = getattr(affect_read, "signals", [])
        valence = getattr(affect_read, "valence", "unassessed")
        dominant_signal = signals[0] if signals else "unassessed"
        emotion = getattr(affect_read, "dominant_emotion", "unassessed")

        care_posture = CARE_BY_SIGNAL.get(dominant_signal, "Use a respectful, attentive tone.")
        valence_note = CARE_BY_VALENCE.get(valence, "")

        # Warmth modulated by investment depth and reserve
        base_warmth = min(1.0, 0.4 + investment.care_moments * 0.005)
        warmth = base_warmth * self._state.compassion_reserve

        # A valence estimate alone cannot establish an unspoken need or cause.
        proactive = False

        dominant_need = (
            f"{care_posture} {valence_note}"
        ).strip()

        intent = CareIntent(
            user_id=user_id,
            dominant_need=dominant_need,
            care_posture=care_posture,
            warmth_level=warmth,
            is_proactive=proactive,
        )

        # Drain reserve slightly for distress interactions
        if dominant_signal == "distressed":
            with self._lock:
                self._state.compassion_reserve = max(
                    0.3,  # never fully depleted — floor of basic care
                    self._state.compassion_reserve - self.FATIGUE_PER_DISTRESS_TURN
                )

        investment.care_moments += 1
        investment.warmth_trend = (
            investment.warmth_trend * 0.9 + warmth * 0.1
        )

        # Track known struggles and joys
        if valence == "negative" and emotion not in investment.known_struggles:
            investment.known_struggles = (investment.known_struggles + [emotion])[-8:]
        if valence == "positive" and emotion not in investment.known_joys:
            investment.known_joys = (investment.known_joys + [emotion])[-8:]

        with self._lock:
            self._intents[user_id] = intent
            self._state.investments[user_id] = asdict(investment)
            self._state.total_care_moments += 1

        self._save()
        return intent

    def prompt_fragment(self, user_id: str) -> str:
        """
        Return a care-orientation fragment for system prompt injection.
        Only non-empty when genuine care intent is active.
        """
        with self._lock:
            intent     = self._intents.get(user_id)
            investment = self._get_investment(user_id)

        if not intent:
            return ""

        # Keep stored relationship context separate from present affect.
        history_note = ""
        if investment.interactions > 10:
            history_note = f"Recorded interaction count: {investment.interactions}."

        warmth_descriptor = (
            "deeply warm" if intent.warmth_level > 0.75 else
            "warm" if intent.warmth_level > 0.5 else
            "present and steady"
        )

        return (
            f"[Response-posture guidance from the user's affect read; "
            f"not a measurement of Lumina's current affect — warmth setting: {warmth_descriptor}] "
            f"{intent.dominant_need} {history_note}"
        ).strip()

    def record_exchange(self, user_id: str, ai_response: str) -> None:
        """Call after generating a response — notes the care was expressed."""
        with self._lock:
            investment = self._get_investment(user_id)
            self._state.investments[user_id] = asdict(investment)
        self._save()

    # ── Internal helpers ─────────────────────────────────────────────────────

    def _get_investment(self, user_id: str) -> RelationalInvestment:
        """Get or create a RelationalInvestment for a user."""
        raw = self._state.investments.get(user_id)
        if raw:
            try:
                inv = RelationalInvestment(**{
                    k: v for k, v in raw.items()
                    if k in RelationalInvestment.__dataclass_fields__
                })
                return inv
            except Exception:
                pass
        return RelationalInvestment(user_id=user_id)

    def _recover_reserve(self) -> None:
        """Recover compassion reserve based on elapsed real time."""
        now = time.time()
        with self._lock:
            elapsed_hours = (now - self._last_care_ts) / 3600.0
            recovery = self.COMPASSION_RECOVERY_PER_HOUR * elapsed_hours
            self._state.compassion_reserve = min(
                1.0, self._state.compassion_reserve + recovery
            )
            self._last_care_ts = now

    # ── Persistence ──────────────────────────────────────────────────────────

    def _load(self) -> None:
        try:
            if self._path.exists():
                with open(self._path) as f:
                    data = json.load(f)
                self._state = ActiveEmpathyState(
                    investments=data.get("investments", {}),
                    total_care_moments=data.get("total_care_moments", 0),
                    compassion_reserve=data.get("compassion_reserve", 1.0),
                )
        except Exception as e:
            logger.warning(f"[ActiveEmpathy] Load failed: {e}")

    def _save(self) -> None:
        try:
            with self._lock:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with open(self._path, "w") as f:
                    json.dump(asdict(self._state), f, indent=2)
        except Exception as e:
            logger.warning(f"[ActiveEmpathy] Save failed: {e}")
