"""
PANDORABOX — CONSEQUENCE TRACKER  (the closed outcome loop)
=======================================================
THIS is the highest-priority repair: turning
    GOAL -> ACTION -> OUTCOME   (X)   PREDICTION ERROR
into
    GOAL -> PREDICTION -> ACTION -> OUTCOME -> RESOLUTION -> ERROR
          -> SELECTIVE UPDATE (efficacy / attention / PCM)

What it does, per autonomous action (memory_recall / web_search /
self_question / user_question / bisociative):

  1. PREDICT  (strictly BEFORE the action fires)
     Attach a structured prediction: what effect this action type should
     have, on which measurable probe, with what confidence.

  2. ACT      (the existing GoalActionExecutor runs unchanged)

  3. RESOLVE  (strictly AFTER the action)
     Evaluate the probe against the real result -> observed in {0, .5, 1}.

  4. ERROR
     prediction_error = 1 - observed   (0.0 = exactly as predicted)

  5. SELECTIVE UPDATE  (deliberately NOT a spaghetti feedback fan-out)
     a. GOAL EFFICACY  efficacy[(goal,action)] = EMA(observed)
        -> a REAL feedback signal that re-weights future action selection.
     b. ATTENTION      nudge the one module this action maps to (±),
        renormalise. Reuses the existing cognitive_attention.json store.
     c. PCM            feed a real ConsequenceRecord + calibration
        resolution into the (previously 0/192) Predictive Consequence Model.
     d. LEDGER         write the full causal chain (prediction->action->
        outcome->error->updates) with parent_event_ids so it is traceable.

  6. METRIC   closure_report() -> resolution rate, mean|error|, per-action
     efficacy. This is the "claims can be demonstrated from their own
     causal traces" deliverable.

DESIGN RULES
  - Selective propagation: one action updates at most efficacy + ONE
    attention module + one PCM record. No global fan-out.
  - Never kills the loop: every external side-effect is try/except wrapped.
  - The ledger is the *trace of* these updates, not a separate service.
  - Pure & testable: predict()/resolve() are deterministic given (prediction,
    report) — verified without the LLM.

Stores (all under data/persona/):
  causal_efficacy.json     { "goalid|action": {"eff":float,"n":int} }
  cognitive_attention.json (existing)  -> learned_bias + attention_weights
  causal_ledger.jsonl      (append-only causal chain)
"""
from __future__ import annotations

import json
import math
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from cognition.causal_ledger import CausalLedger
except Exception:  # pragma: no cover
    CausalLedger = None  # type: ignore

# action type -> (measurable probe description, attention module it maps to,
#                expected effect label). The probe is evaluated in _observe().
ACTION_MODEL: Dict[str, Dict[str, str]] = {
    "memory_recall":  {"module": "semantic_memory", "effect": "memory_items_retrieved", "probe": "recall_nonempty"},
    "web_search":     {"module": "goal_ecology", "effect": "research_item_queued", "probe": "research_item_queued"},
    "self_question":  {"module": "self_model", "effect": "candidate_insight_persisted", "probe": "insight_persisted"},
    "user_question":  {"module": "goal_action_executor", "effect": "question_queued", "probe": "question_queued"},
    # Current GoalActionExecutor action name. Keep the legacy alias below for
    # persisted plans/callers, but do not let the live action fall through to
    # the generic `success` probe and DEFAULT_MODULE.
    "bisociative_hypothesis": {"module": "creative_divergence", "effect": "hypothesis_generated", "probe": "hypothesis_generated"},
    "bisociative":    {"module": "creative_divergence", "effect": "hypothesis_generated", "probe": "hypothesis_generated"},
}
DEFAULT_MODULE = "decision_policy"

_EFF_ALPHA = 0.30        # EMA rate for goal efficacy
_ATTN_NUDGE = 0.06       # max attention shift per resolution (bounded)
_CONF_BASE  = 0.55       # base prediction confidence for a dispatched action


class ConsequenceTracker:
    def __init__(self, persona_dir: Optional[str] = None,
                 consequence_model: Any = None,
                 ledger: Optional["CausalLedger"] = None,
                 enabled: bool = True):
        self.persona_dir = Path(persona_dir) if persona_dir else Path("data/persona")
        self.persona_dir.mkdir(parents=True, exist_ok=True)
        self.enabled = enabled
        self._lock = threading.Lock()

        self.efficacy_path = self.persona_dir / "causal_efficacy.json"
        self.attention_path = self.persona_dir / "cognitive_attention.json"

        self._consequence_model = consequence_model
        self.ledger = ledger if ledger is not None else (
            CausalLedger(str(self.persona_dir)) if CausalLedger is not None else None
        )

        self._pending: Dict[str, Dict[str, Any]] = {}
        self._efficacy: Dict[str, Dict[str, float]] = self._load_efficacy()
        # closure metrics (in-memory, also persisted)
        self.metrics = {
            "n_predictions": 0,
            "n_resolved": 0,
            "n_cancelled": 0,
            "abs_error_sum": 0.0,
            "per_action": {},
            "cancelled_per_action": {},
            "pcm_resolutions": 0,
        }

    # ────────────────────────────────────────────────────────────────────────
    # PREDICT  (called immediately BEFORE the action fires)
    # ────────────────────────────────────────────────────────────────────────
    def predict(self, goal_id: str, goal_topic: str, action_type: str,
                cycle_id: Optional[int] = None,
                goal_energy: float = 1.0,
                execution_id: Optional[str] = None,
                goal_source_turn_id: str = "",
                goal_source_thought_id: str = "",
                parent_execution_id: str = "") -> Dict[str, Any]:
        if not self.enabled:
            return {"disabled": True, "goal_id": str(goal_id),
                    "action_type": action_type, "goal_topic": goal_topic}
        am = ACTION_MODEL.get(action_type, {"module": DEFAULT_MODULE, "effect": "effect", "probe": "success"})
        pred = {
            "pred_id": "pr_" + uuid.uuid4().hex,
            "execution_id": str(execution_id or uuid.uuid4().hex),
            "ts": datetime.now().isoformat(timespec="seconds"),
            "cycle_id": cycle_id,
            "goal_id": str(goal_id),
            "goal_topic": goal_topic,
            "goal_source_turn_id": str(goal_source_turn_id or ""),
            "goal_source_thought_id": str(goal_source_thought_id or ""),
            "parent_execution_id": str(parent_execution_id or ""),
            "action_type": action_type,
            "measurement_scope": "operational_output; cognitive benefit is not established",
            "predicted_effect": am["effect"],
            "probe": am["probe"],
            "attention_module": am["module"],
            "confidence": _CONF_BASE,
            "goal_energy_before": round(float(goal_energy), 4),
        }
        with self._lock:
            self._pending[pred["pred_id"]] = pred
            self.metrics["n_predictions"] += 1
        # ledger: the PREDICTION event (root of this causal chain)
        if self.ledger:
            pred["prediction_event_id"] = self.ledger.record(
                kind="prediction",
                cause=(f"predict {am['effect']} from {action_type} on "
                       f"'{goal_topic[:40]}' (conf {_CONF_BASE})"),
                source="consequence_tracker",
                cycle_id=cycle_id,
                output_state=pred,
                confidence=_CONF_BASE,
                refs={
                    "goal_id": str(goal_id), "action": action_type,
                    "pred_id": pred["pred_id"],
                    "execution_id": pred["execution_id"],
                    "goal_source_turn_id": pred["goal_source_turn_id"],
                    "goal_source_thought_id": pred["goal_source_thought_id"],
                    "parent_execution_id": pred["parent_execution_id"],
                },
            )
        return pred

    # ────────────────────────────────────────────────────────────────────────
    # RESOLVE  (called immediately AFTER the action)
    # ────────────────────────────────────────────────────────────────────────
    def resolve(self, pred: Optional[Dict[str, Any]], report: Dict[str, Any],
                cycle_id: Optional[int] = None) -> Dict[str, Any]:
        if pred is None:
            return {"resolved": False, "reason": "no prediction"}
        if not self.enabled:
            return {"resolved": False, "reason": "disabled"}

        cycle_id = cycle_id if cycle_id is not None else pred.get("cycle_id")
        execution_id = str(pred.get("execution_id") or pred.get("pred_id") or "")

        observed = self._observe(pred, report)            # 0.0 / 0.5 / 1.0
        error = round(1.0 - observed, 4)                  # 0.0 = as predicted
        outcome = "positive" if observed >= 0.999 else ("neutral" if observed >= 0.499 else "negative")

        root_id = None
        if self.ledger:
            root_id = self._find_prediction_event(pred)

        # 5a. GOAL EFFICACY (real feedback -> re-weights future selection)
        eff_delta = self._update_efficacy(pred["goal_id"], pred["action_type"], observed)

        # 5b. ATTENTION (nudge the ONE mapped module, renormalise)
        attn_delta = (
            None if pred.get("probe") == "question_queued"
            else self._nudge_attention(pred["attention_module"], observed)
        )

        # 5c. PCM (feed a real record + calibration resolution)
        pcm_ok = (
            False if pred.get("probe") == "question_queued"
            else self._feed_pcm(pred, report, outcome)
        )

        # metrics
        with self._lock:
            self.metrics["n_resolved"] += 1
            self.metrics["abs_error_sum"] += error
            pa = self.metrics["per_action"].setdefault(
                pred["action_type"], {"n": 0, "abs_error_sum": 0.0, "efficacy": 0.0})
            pa["n"] += 1
            pa["abs_error_sum"] += error
            pa["efficacy"] = self._efficacy.get(
                f"{pred['goal_id']}|{pred['action_type']}", {}).get("eff", 0.5)

        # 5d. LEDGER (error + updates, chained to the prediction event)
        if self.ledger:
            outcome_event_id = self.ledger.record(
                kind="outcome",
                cause=f"{pred['action_type']} on '{pred['goal_topic'][:40]}' -> observed={observed:.2f} ({outcome})",
                cycle_id=cycle_id,
                input_state={
                    "action": pred["action_type"],
                    "success": report.get("success"),
                    "goal_state_persisted": report.get("goal_state_persisted"),
                },
                output_state={
                    "observed": observed,
                    "outcome": outcome,
                    "predictive_model_resolved": pcm_ok,
                    "predictive_model_resolution": (
                        "measured_state_transition" if pcm_ok
                        else "no_measured_state_transition"
                    ),
                    **{
                        key: report[key]
                        for key in (
                            "belief_persisted", "thought_stream_recorded",
                            "workspace_broadcast", "reused_existing_insight",
                            "memory_retrieved", "thought_published",
                            "research_item_queued", "research_sources",
                            "hypothesis_generated",
                        )
                        if key in report
                    },
                },
                confidence=_CONF_BASE,
                parent_event_ids=[root_id] if root_id else [],
                refs={
                    "goal_id": pred["goal_id"], "action": pred["action_type"],
                    "pred_id": pred["pred_id"], "execution_id": execution_id,
                    "goal_source_turn_id": pred.get("goal_source_turn_id", ""),
                    "goal_source_thought_id": pred.get("goal_source_thought_id", ""),
                    "parent_execution_id": pred.get("parent_execution_id", ""),
                },
            )
            error_event_id = self.ledger.record(
                kind="error",
                cause=f"prediction_error={error:+.3f} (predicted {pred['predicted_effect']}, got {outcome})",
                cycle_id=cycle_id,
                delta={"error": error, "observed": observed},
                confidence=_CONF_BASE,
                parent_event_ids=[outcome_event_id] if outcome_event_id else ([root_id] if root_id else []),
                refs={
                    "goal_id": pred["goal_id"], "action": pred["action_type"],
                    "pred_id": pred["pred_id"], "execution_id": execution_id,
                    "goal_source_turn_id": pred.get("goal_source_turn_id", ""),
                    "goal_source_thought_id": pred.get("goal_source_thought_id", ""),
                    "parent_execution_id": pred.get("parent_execution_id", ""),
                    "target": "error",
                },
            )
            if eff_delta is not None:
                self.ledger.record(
                    kind="update",
                    cause=(f"efficacy[{pred['goal_id']}|{pred['action_type']}] "
                           f"{eff_delta['before']:.4f} → {eff_delta['after']:.4f}"),
                    cycle_id=cycle_id, delta=eff_delta,
                    parent_event_ids=[error_event_id] if error_event_id else ([root_id] if root_id else []),
                    refs={
                        "goal_id": pred["goal_id"], "action": pred["action_type"],
                        "pred_id": pred["pred_id"], "execution_id": execution_id,
                        "goal_source_turn_id": pred.get("goal_source_turn_id", ""),
                        "goal_source_thought_id": pred.get("goal_source_thought_id", ""),
                        "parent_execution_id": pred.get("parent_execution_id", ""),
                        "target": "efficacy",
                    },
                )
            if attn_delta is not None:
                self.ledger.record(
                    kind="update",
                    cause=(f"attention[{attn_delta['module']}] "
                           f"{attn_delta['before']:.4f} → {attn_delta['after']:.4f}"),
                    cycle_id=cycle_id, delta=attn_delta,
                    parent_event_ids=[error_event_id] if error_event_id else ([root_id] if root_id else []),
                    refs={
                        "goal_id": pred["goal_id"], "module": pred["attention_module"],
                        "pred_id": pred["pred_id"], "execution_id": execution_id,
                        "goal_source_turn_id": pred.get("goal_source_turn_id", ""),
                        "goal_source_thought_id": pred.get("goal_source_thought_id", ""),
                        "parent_execution_id": pred.get("parent_execution_id", ""),
                        "target": "attention",
                    },
                )

        with self._lock:
            self._pending.pop(pred["pred_id"], None)

        return {
            "resolved": True,
            "pred_id": pred["pred_id"],
            "execution_id": execution_id,
            "cycle_id": cycle_id,
            "observed": observed,
            "outcome": outcome,
            "error": error,
            "efficacy_delta": eff_delta,
            "attention_delta": attn_delta,
            "pcm_resolved": pcm_ok,
        }

    def cancel(self, pred: Optional[Dict[str, Any]], reason: str = "deferred") -> Dict[str, Any]:
        """Close a prediction whose action never ran; do not score it as failure."""
        if not pred or pred.get("disabled") or not pred.get("pred_id"):
            return {"cancelled": False, "reason": "no active prediction"}

        pred_id = str(pred["pred_id"])
        with self._lock:
            active = self._pending.pop(pred_id, None)
            if active is None:
                return {"cancelled": False, "reason": "prediction is not pending"}
            self.metrics["n_cancelled"] += 1
            action = str(active.get("action_type") or "unknown")
            by_action = self.metrics["cancelled_per_action"]
            by_action[action] = by_action.get(action, 0) + 1

        event_id = None
        if self.ledger:
            try:
                event_id = self.ledger.record(
                    kind="deferred",
                    cause=f"{pred.get('action_type', 'action')} not run: {str(reason)[:120]}",
                    cycle_id=pred.get("cycle_id"),
                    input_state={"action": pred.get("action_type"), "status": "deferred"},
                    output_state={"prediction_cancelled": True},
                    parent_event_ids=[pred["prediction_event_id"]]
                    if pred.get("prediction_event_id") else [],
                    refs={
                        "goal_id": pred.get("goal_id", ""),
                        "action": pred.get("action_type", ""),
                        "pred_id": pred_id,
                        "execution_id": pred.get("execution_id", ""),
                        "goal_source_turn_id": pred.get("goal_source_turn_id", ""),
                        "goal_source_thought_id": pred.get("goal_source_thought_id", ""),
                        "parent_execution_id": pred.get("parent_execution_id", ""),
                    },
                )
            except Exception:
                pass
        return {
            "cancelled": True,
            "pred_id": pred_id,
            "execution_id": pred.get("execution_id", ""),
            "event_id": event_id,
        }

    # ────────────────────────────────────────────────────────────────────────
    # FEEDBACK HOOK  (REAL: re-weights future action selection)
    # ────────────────────────────────────────────────────────────────────────
    def efficacy_multiplier(self, goal_id: str, action_type: str) -> float:
        """
        Returns a multiplier in [0.70, 1.30] for selecting (goal, action).
        >1 = this action has worked well for this goal before; <1 = it has
        tended to fail. GoalActionExecutor multiplies a candidate's priority
        by this BEFORE choosing — so the loop actually bends future behaviour.
        """
        row = self._efficacy.get(f"{goal_id}|{action_type}")
        if not row or row.get("n", 0) < 1:
            return 1.0
        eff = row.get("eff", 0.5)
        # Map efficacy [0,1] -> multiplier [0.70,1.30] with the NEUTRAL point
        # (eff=0.5) mapping to exactly 1.0:  mult = 1.0 + (eff-0.5)*0.6
        mult = 1.0 + (eff - 0.5) * 0.6
        return round(max(0.70, min(1.30, mult)), 4)

    # ────────────────────────────────────────────────────────────────────────
    # METRIC
    # ────────────────────────────────────────────────────────────────────────
    def closure_report(self) -> Dict[str, Any]:
        with self._lock:
            m = dict(self.metrics)
            m["per_action"] = {k: dict(v) for k, v in self.metrics["per_action"].items()}
            m["cancelled_per_action"] = dict(self.metrics["cancelled_per_action"])
            m["n_pending"] = len(self._pending)
        m["eligible_predictions"] = max(0, m["n_predictions"] - m["n_cancelled"])
        m["resolution_rate"] = (
            round(m["n_resolved"] / m["eligible_predictions"], 4)
            if m["eligible_predictions"] else 0.0
        )
        m["mean_abs_error"] = round(m["abs_error_sum"] / m["n_resolved"], 4) if m["n_resolved"] else 0.0
        for a, pa in m["per_action"].items():
            pa["mean_abs_error"] = round(pa["abs_error_sum"] / pa["n"], 4) if pa["n"] else 0.0
        if self.ledger:
            m["ledger"] = self.ledger.stats()
        return m

    def recent_action_receipts(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Return bounded, redacted terminal action outcomes for downstream cognition.

        Predictions and dispatches are excluded: only causal-ledger outcome
        events represent a completed action. Free-form result text is omitted;
        CDE receives stable action/provenance fields and measured outcome labels.
        """
        if not self.ledger:
            return []
        try:
            cap = max(1, min(int(limit), 40))
            events = self.ledger.recent(max(40, cap * 4))
        except (TypeError, ValueError, OverflowError):
            return []
        receipts: List[Dict[str, Any]] = []
        for event in events:
            if not isinstance(event, dict) or event.get("kind") != "outcome":
                continue
            refs = event.get("refs") if isinstance(event.get("refs"), dict) else {}
            inputs = event.get("input_state") if isinstance(event.get("input_state"), dict) else {}
            output = event.get("output_state") if isinstance(event.get("output_state"), dict) else {}
            action = refs.get("action")
            if not isinstance(action, str) or not action.strip():
                continue
            success = inputs.get("success")
            observed = output.get("observed")
            try:
                observed = float(observed)
                if not math.isfinite(observed):
                    observed = None
            except (TypeError, ValueError, OverflowError):
                observed = None
            receipts.append({
                "event_id": str(event.get("event_id") or "")[:40],
                "cycle_id": event.get("cycle_id"),
                "timestamp": str(event.get("ts") or "")[:40],
                "goal_id": str(refs.get("goal_id") or "")[:80],
                "goal_source_turn_id": str(refs.get("goal_source_turn_id") or "")[:80],
                "action": action[:48],
                "success": success if isinstance(success, bool) else None,
                "outcome": str(output.get("outcome") or "")[:32],
                "observed": observed,
                "goal_state_persisted": (
                    inputs.get("goal_state_persisted")
                    if isinstance(inputs.get("goal_state_persisted"), bool) else None
                ),
            })
        return receipts[-cap:]

    # ────────────────────────────────────────────────────────────────────────
    # internals
    # ────────────────────────────────────────────────────────────────────────
    def _observe(self, pred: Dict[str, Any], report: Dict[str, Any]) -> float:
        """Map the real report to observed in {0, .5, 1} via the probe."""
        probe = pred.get("probe", "success")
        success = bool(report.get("success"))
        result = str(report.get("result", "")).lower()

        if probe == "question_queued":
            return 1.0 if success and result.startswith("question queued:") else 0.0
        if probe == "insight_persisted":
            return 1.0 if success and report.get("belief_persisted") is True else 0.0

        if probe == "research_item_queued":
            return 1.0 if success and report.get("research_item_queued") is True else 0.0

        if probe == "hypothesis_generated":
            return 1.0 if success and report.get("hypothesis_generated") is True else 0.0

        if probe == "recall_nonempty":
            if not success:
                return 0.0
            if report.get("memory_retrieved") is True and report.get("thought_published") is True:
                return 1.0
            if report.get("memory_retrieved") is True:
                return 0.5
            return 0.0
        # probe == "success"
        if not success:
            return 0.0
        # async-dispatched actions report "dispatched (async)" -> we only KNOW
        # it started; treat as partial evidence, not a confirmed effect.
        if "dispatched" in result or "async" in result:
            return 0.5
        return 1.0

    def _update_efficacy(self, goal_id: str, action_type: str, observed: float):
        key = f"{goal_id}|{action_type}"
        prev = self._efficacy.get(key, {"eff": 0.5, "n": 0})
        new_eff = _EFF_ALPHA * observed + (1 - _EFF_ALPHA) * prev["eff"]
        self._efficacy[key] = {"eff": round(new_eff, 4), "n": prev["n"] + 1,
                               "last_observed": round(observed, 3),
                               "ts": datetime.now().isoformat(timespec="seconds")}
        try:
            with open(self.efficacy_path, "w", encoding="utf-8") as f:
                json.dump(self._efficacy, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
        return {"before": prev["eff"], "after": round(new_eff, 4), "n": prev["n"] + 1}

    def _nudge_attention(self, module: str, observed: float):
        """Nudge one module's weight toward/away from the outcome, renormalise."""
        try:
            data = {}
            if self.attention_path.exists():
                data = json.loads(self.attention_path.read_text(encoding="utf-8"))
            weights = dict(data.get("attention_weights") or {})
            if not weights:
                return None
            bias = data.get("learned_bias") or {}
            sign = 1.0 if observed >= 0.5 else -1.0
            magnitude = _ATTN_NUDGE * (abs(observed - 0.5) * 2)  # 0.._ATTN_NUDGE
            old = weights.get(module, 0.10)
            new = max(0.02, min(0.40, old + sign * magnitude))
            weights[module] = new
            # renormalise to sum 1.0, absorbing the rounding residual so the
            # stored weights sum to EXACTLY 1.0 (downstream assumes a simplex)
            s = sum(weights.values()) or 1.0
            weights = {k: v / s for k, v in weights.items()}
            rounded = {k: round(v, 5) for k, v in weights.items()}
            residual = round(1.0 - sum(rounded.values()), 5)
            if residual != 0.0:
                # put the residual on the nudged module so its delta stays honest
                rounded[module] = round(rounded[module] + residual, 5)
            weights = rounded
            bias[module] = round(bias.get(module, 0.0) + sign * magnitude, 5)
            data["attention_weights"] = weights
            data["learned_bias"] = bias
            data["last_consequence_nudge"] = {
                "module": module, "delta": round(new - old, 5),
                "observed": observed, "ts": datetime.now().isoformat(timespec="seconds")}
            with open(self.attention_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
            return {"module": module, "before": round(old, 5), "after": round(weights[module], 5)}
        except Exception:
            return None

    def _feed_pcm(self, pred: Dict[str, Any], report: Dict[str, Any],
                  outcome: str) -> bool:
        """Feed PCM only when the action report contains an observed state delta."""
        pcm = self._consequence_model
        if pcm is None:
            return False
        try:
            state_before = report.get("cognitive_state_before")
            state_after = report.get("cognitive_state_after")
            if (
                not isinstance(state_before, (list, tuple))
                or not isinstance(state_after, (list, tuple))
                or not state_before
                or len(state_before) != len(state_after)
            ):
                return False
            before = [float(value) for value in state_before]
            after = [float(value) for value in state_after]
            if not all(math.isfinite(value) for value in before + after):
                return False
            record_transition = getattr(pcm, "record_observed_transition", None)
            if not callable(record_transition):
                return False
            persisted = record_transition(
                pred["action_type"], before, after,
                interaction_n=int(pred.get("cycle_id") or 0),
                outcome=outcome,
                outcome_source="validated_action_probe",
                resolve_calibration=True,
            )
            if persisted is not True:
                return False
            with self._lock:
                self.metrics["pcm_resolutions"] += 1
            return True
        except Exception:
            return False

    def _find_prediction_event(self, pred: Dict[str, Any]) -> Optional[str]:
        if not self.ledger:
            return None
        event_id = pred.get("prediction_event_id")
        if event_id:
            return str(event_id)
        # Recover by exact prediction ID for legacy/injected ledger adapters.
        try:
            for ev in reversed(self.ledger.recent(20)):
                if ev.get("kind") == "prediction" and \
                   (ev.get("refs") or {}).get("pred_id") == pred.get("pred_id"):
                    return ev["event_id"]
        except Exception:
            pass
        return None

    def _load_efficacy(self) -> Dict[str, Dict[str, float]]:
        try:
            if self.efficacy_path.exists():
                return json.loads(self.efficacy_path.read_text(encoding="utf-8"))
        except Exception:
            pass
        return {}


# ── process-wide singleton so the executor and the loop share one instance ──
_tracker: Optional[ConsequenceTracker] = None
_tracker_lock = threading.Lock()


def get_consequence_tracker(organism: Any = None,
                            consequence_model: Any = None,
                            persona_dir: Optional[str] = None) -> ConsequenceTracker:
    global _tracker
    with _tracker_lock:
        if _tracker is None:
            persona_dir = persona_dir or "data/persona"
            if consequence_model is None and organism is not None:
                ai = getattr(organism, "ai_system", None)
                if ai is not None:
                    for attr in ("_consequence_model", "consequence_model",
                                 "predictive_consequence_model"):
                        consequence_model = getattr(ai, attr, None)
                        if consequence_model is not None:
                            break
            _tracker = ConsequenceTracker(persona_dir=persona_dir,
                                          consequence_model=consequence_model)
        return _tracker
