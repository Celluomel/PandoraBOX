"""
MetaThreadEvaluator
===================
"Thoughts about thoughts" — the conscious oversight layer for TTE threads.

The gap this fills
------------------
meta_cognition.py evaluates LANGUAGE OUTPUT (clarity, hedging, length).
meta_reflection.py evaluates PERSONALITY EVOLUTION over time.

Neither evaluates the COGNITIVE PROCESS that produced the output:
  - Is the dominant thread actually advancing toward its goal?
  - Is confidence calibrated against real progress?
  - Is the thread drifting from its stated goal?
  - Is the system spending cycles on a stalled thread when a better one exists?
  - Are secondary threads being systematically ignored?

MetaThreadEvaluator reads the DTS selection and TTE receipts. A scheduler tick
is not an action, confidence is not an outcome, and token overlap is not semantic
goal alignment. Until the thread carries linked outcome evidence, this module
reports those dimensions as unverified and gives only a bounded advisory prompt.
It does not alter thread confidence or plans from proxy scores.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# ── Thresholds ────────────────────────────────────────────────────────────────
STALL_IDLE_HOURS          = 0.5    # thread dominant but not advancing → stall
DRIFT_CONFIDENCE_DROP     = 0.15   # confidence falling fast → goal drift
HIGH_DISSONANCE_THRESHOLD = 0.45   # thread dissonance → flag for meta-reflection
MIN_ADVANCES_FOR_CALIBRATION = 3   # need at least this many history entries to judge
OVERCLAIM_THRESHOLD       = 0.85   # very high confidence with few advances → overclaim


# ── Data model ────────────────────────────────────────────────────────────────

@dataclass
class ThreadAssessment:
    """Quality assessment for one thought thread."""
    thread_id:               str
    topic:                   str
    goal_alignment:          float | None
    progress_rate:           float | None
    confidence_calibration:  float | None
    drift_score:             float | None
    is_stalled:              bool | None
    is_overclaiming:         bool | None
    quality_score:           float | None
    observation:             str     # human-readable one-liner
    directive:               str     # instruction for the LLM ("pursue X", "reconsider Y")
    evidence_status:         str = "unverified"
    goal_outcome_status:     str = "unverified"
    action_receipt_count:    int = 0
    action_success_count:    int = 0
    action_failure_count:    int = 0


@dataclass
class MetaThreadReport:
    """Full output of one MetaThreadEvaluator cycle."""
    timestamp:          float         = field(default_factory=time.time)
    source_cycle_id:    int | None    = None
    dominant_thread_id: str           = ""
    cycle_evidence_ref: str           = ""
    dominant_assessment: Optional[ThreadAssessment] = None
    secondary_assessments: List[ThreadAssessment]   = field(default_factory=list)
    ignored_threads:    List[str]                   = field(default_factory=list)
    system_observation: str           = ""
    meta_directive:     str           = ""   # injected into system prompt preamble
    overall_quality:    float | None  = None
    evidence_status:    str           = "unverified"


# ── Evaluator ─────────────────────────────────────────────────────────────────

class MetaThreadEvaluator:
    """
    Evaluates thought thread quality and feeds findings back into
    MetaCognition and CognitivePreProcessor.

    Instantiated once in InternalThoughtLoop.__init__() alongside TTE/CDE/DTS.

    Usage (slow cycle):
        report = mte.evaluate(
            selection_result = dts_result,
            active_threads   = tte.active_threads(),
            meta_cognition   = organism.meta_cognition,
        )
        organism._meta_thread_report = report  # consumed by CognitivePreProcessor
    """

    def __init__(self) -> None:
        self._history: List[MetaThreadReport] = []
        self._cycle   = 0
        logger.info("[MTE] MetaThreadEvaluator initialised")

    # ── Public API ────────────────────────────────────────────────────────────

    def evaluate(
        self,
        selection_result: Any,          # DTS SelectionResult
        active_threads:   List[Any],    # ThoughtThread list from TTE
        meta_cognition:   Any = None,   # MetaCognition instance (optional)
        cycle_id:         int | None = None,
    ) -> MetaThreadReport:
        """
        Run one evaluation cycle. Returns a MetaThreadReport.
        """
        self._cycle += 1
        report = MetaThreadReport()
        report.source_cycle_id = cycle_id if isinstance(cycle_id, int) else None

        dominant = getattr(selection_result, "dominant", None)
        secondary = getattr(selection_result, "secondary", [])
        if dominant is not None:
            report.dominant_thread_id = str(getattr(dominant, "id", "") or "")[:100]

        # ── Assess dominant thread ────────────────────────────────────────────
        if dominant is not None:
            da = self._assess_thread(dominant, is_dominant=True)
            report.dominant_assessment = da

            # Log only direct action failures or a recorded dissonance signal.
            if meta_cognition is not None and da.observation and (
                da.action_failure_count or "dissonance" in da.observation
            ):
                severity = "flag" if da.action_failure_count else "note"
                try:
                    meta_cognition._log_observation(
                        observation   = f"[Thread:{dominant.topic[:40]}] {da.observation}",
                        category      = "consistency",
                        severity      = severity,
                        trigger       = "meta_thread_evaluator",
                    )
                except Exception:
                    pass


        # ── Assess secondary threads ──────────────────────────────────────────
        for t in secondary[:3]:
            sa = self._assess_thread(t, is_dominant=False)
            report.secondary_assessments.append(sa)

        # ── Identify ignored threads ──────────────────────────────────────────
        dom_ids  = {dominant.id} if dominant else set()
        sec_ids  = {t.id for t in secondary}
        all_ids  = {t.id for t in active_threads}
        report.ignored_threads = list(all_ids - dom_ids - sec_ids)

        # ── System-level observation ──────────────────────────────────────────
        report.system_observation = self._system_observation(
            dominant, active_threads, report.ignored_threads
        )

        # ── Meta-directive for system prompt ──────────────────────────────────
        report.meta_directive = self._build_directive(
            report.dominant_assessment, report.system_observation
        )

        # ── Overall quality ───────────────────────────────────────────────────
        # No outcome-linked prediction set exists yet, so a composite quality
        # score would imply validation the available receipts do not provide.
        report.overall_quality = None
        report.evidence_status = (
            "goal_effect_unverified" if report.dominant_assessment
            else "no_dominant_thread"
        )

        # Log to MetaCognition at system level
        if meta_cognition is not None and report.system_observation:
            try:
                severity = "note"
                meta_cognition._log_observation(
                    observation = f"[MTE] {report.system_observation}",
                    category    = "clarity",
                    severity    = severity,
                    trigger     = "meta_thread_system",
                )
            except Exception:
                pass

        self._history.append(report)
        if len(self._history) > 50:
            self._history = self._history[-50:]

        logger.debug(
            f"[MTE] cycle={self._cycle} quality="
            f"{format(report.overall_quality, '.2f') if report.overall_quality is not None else 'unverified'} "
            f"dominant={dominant.topic[:30] if dominant else 'none'!r}"
        )
        return report

    def last_directive(self) -> str:
        """Return the most recent meta-directive, or empty string."""
        if self._history:
            return self._history[-1].meta_directive
        return ""

    def summary(self) -> Dict:
        recent = self._history[-5:] if self._history else []
        measured = [r.overall_quality for r in recent if r.overall_quality is not None]
        avg_q = sum(measured) / len(measured) if measured else None
        stalls = sum(
            1 for r in recent
            if r.dominant_assessment and r.dominant_assessment.is_stalled is True
        )
        unverified_stalls = sum(
            1 for r in recent
            if r.dominant_assessment and r.dominant_assessment.is_stalled is None
        )
        return {
            "cycles":          self._cycle,
            "avg_quality":     round(avg_q, 3) if avg_q is not None else None,
            "quality_status":  "measured" if measured else "unverified_no_outcome_pairs",
            "recent_stalls":   stalls,
            "recent_stalls_unverified": unverified_stalls,
            "last_directive":  self.last_directive()[:80],
        }

    # ── Thread assessment ─────────────────────────────────────────────────────

    def _assess_thread(self, thread: Any, is_dominant: bool) -> ThreadAssessment:
        """Report execution receipts without scoring unsupported goal progress."""
        state = getattr(thread, "current_state", {})
        state = state if isinstance(state, dict) else {}
        topic = str(getattr(thread, "topic", "") or "")
        raw_receipts = state.get("action_receipts", [])
        raw_receipts = raw_receipts if isinstance(raw_receipts, list) else []
        receipts_by_id: dict[str, dict[str, Any]] = {}
        for item in raw_receipts:
            if not isinstance(item, dict):
                continue
            execution_id = str(item.get("execution_id") or "").strip()
            action = str(item.get("action") or "").strip()
            if execution_id and action and isinstance(item.get("success"), bool):
                receipts_by_id[execution_id] = item
        receipts = list(receipts_by_id.values())
        successes = sum(1 for item in receipts if item.get("success") is True)
        failures = len(receipts) - successes

        # Match the canonical receipt written by ThoughtThreadEngine.resolve_thread:
        # resolution is a status string and its evidence reference is a sibling
        # field. A dict-shaped value is not produced by TTE and must not be the
        # only accepted contract here.
        resolution = str(state.get("resolution") or "").strip()
        resolution_ref = str(state.get("resolution_evidence_ref") or "").strip()
        has_outcome = (
            resolution in {"verified_success", "verified_failure"}
            and bool(resolution_ref)
        )
        outcome_status = resolution if has_outcome else "unverified"
        evidence_status = (
            "goal_outcome_receipt_present" if has_outcome
            else "action_execution_only" if receipts
            else "no_terminal_action_receipt"
        )

        dissonance = float(getattr(thread, "dissonance", 0.0) or 0.0)
        high_dissonance = dissonance > HIGH_DISSONANCE_THRESHOLD
        if receipts:
            observation = (
                f"{len(receipts)} terminal action receipt(s) ({successes} returned success, "
                f"{failures} returned failure); goal effect remains unverified."
            )
        else:
            observation = (
                "No terminal action receipt is linked; planned actions remain "
                "unexecuted or unverified."
            )
        if high_dissonance:
            observation += f" Recorded internal dissonance signal: {dissonance:.2f}."

        if has_outcome:
            directive = (
                "Use the linked goal outcome receipt as evidence; do not generalize "
                "beyond its stated scope."
            )
        elif receipts:
            directive = (
                "Terminal action receipts show operation results only; do not infer "
                "that the broader goal was achieved."
            )
        else:
            directive = (
                "Keep planned actions distinct from executed work; no terminal "
                "action receipt is linked."
            )
        if high_dissonance:
            directive += (
                " Inspect linked evidence before treating internal dissonance as "
                "an external contradiction."
            )

        return ThreadAssessment(
            thread_id=getattr(thread, "id", "?"),
            topic=topic,
            goal_alignment=None,
            progress_rate=None,
            confidence_calibration=None,
            drift_score=None,
            is_stalled=None,
            is_overclaiming=None,
            quality_score=None,
            observation=observation,
            directive=directive,
            evidence_status=evidence_status,
            goal_outcome_status=outcome_status,
            action_receipt_count=len(receipts),
            action_success_count=successes,
            action_failure_count=failures,
        )

    # ── System-level analysis ─────────────────────────────────────────────────

    def _system_observation(
        self,
        dominant: Any,
        active_threads: List[Any],
        ignored_ids: List[str],
    ) -> str:
        n_active   = len(active_threads)
        n_ignored  = len(ignored_ids)

        if dominant is None:
            return "No dominant thread selected — cognitive focus absent."

        parts = []
        if n_ignored > 4:
            parts.append(
                f"{n_ignored} threads ignored this cycle — possible cognitive fragmentation."
            )
        if n_active > 8:
            parts.append(
                f"{n_active} active threads — workspace overloaded, consider pruning."
            )
        if not parts:
            return f"Dominant thread '{dominant.topic[:40]}' is the cognitive focus."
        return " ".join(parts)

    def _build_directive(
        self,
        da: Optional[ThreadAssessment],
        system_obs: str,
    ) -> str:
        """Build the string injected into CognitivePreProcessor preamble."""
        lines = []

        if da and da.directive:
            lines.append(f"[META-COGNITION] {da.directive}")

        if "fragmentation" in system_obs or "overloaded" in system_obs:
            lines.append(
                "[META-COGNITION] Multiple competing threads detected. "
                "Commit to the dominant topic rather than spreading attention."
            )

        if (
            da and da.quality_score is not None and da.quality_score >= 0.70
            and da.is_stalled is False
        ):
            lines.append(
                f"[META-COGNITION] Your reasoning on '{da.topic[:30]}' is well-calibrated. "
                "Continue building on it."
            )

        return "\n".join(lines)
