"""Bounded, privacy-safe execution telemetry for cognitive modules."""

from __future__ import annotations

import math
import threading
import time
import traceback
from typing import Any


def summarize_output(value: Any) -> dict[str, Any]:
    """Describe result shape and numeric validity without retaining prose."""
    result: dict[str, Any] = {"type": type(value).__name__}
    if type(value).__name__ == "SelectionResult":
        dominant = getattr(value, "dominant", None)
        secondary = getattr(value, "secondary", None)
        scores = getattr(value, "scores", None)
        scores = scores if isinstance(scores, dict) else {}
        numeric_scores = [
            float(score) for score in scores.values()
            if isinstance(score, (int, float)) and not isinstance(score, bool)
            and math.isfinite(float(score))
        ]
        rationale = str(getattr(value, "rationale", "") or "")
        result.update({
            "selection_outcome": (
                "selected" if dominant is not None else
                "below_threshold" if numeric_scores else "no_eligible_threads"
            ),
            "has_dominant": dominant is not None,
            "secondary_count": len(secondary) if isinstance(secondary, (list, tuple)) else 0,
            "scored_candidate_count": len(numeric_scores),
            "rationale_present": bool(rationale),
        })
        if numeric_scores:
            result["score_distribution"] = {
                "count": len(numeric_scores),
                "min": round(min(numeric_scores), 4),
                "mean": round(sum(numeric_scores) / len(numeric_scores), 4),
                "max": round(max(numeric_scores), 4),
            }
        if dominant is not None:
            dominant_id = getattr(dominant, "id", None)
            selected_score = scores.get(dominant_id) if dominant_id is not None else None
            if (
                isinstance(selected_score, (int, float))
                and not isinstance(selected_score, bool)
                and math.isfinite(float(selected_score))
            ):
                result["selected_score"] = round(float(selected_score), 4)
            metrics = {}
            for key in ("confidence", "uncertainty", "dissonance", "safety_risk", "curiosity"):
                metric = getattr(dominant, key, None)
                if isinstance(metric, (int, float)) and not isinstance(metric, bool) and math.isfinite(float(metric)):
                    metrics[key] = round(float(metric), 4)
            if metrics:
                result["dominant_metrics"] = metrics
        result["quality"] = "present"
        return result
    if value is None or isinstance(value, (bool, int, float)):
        if isinstance(value, bool):
            result["value"] = value
        elif isinstance(value, (int, float)):
            try:
                result["finite"] = math.isfinite(float(value))
            except (OverflowError, TypeError, ValueError):
                result["finite"] = False
            if result["finite"]:
                result["value"] = value
        result["quality"] = (
            "no_return_unverified" if value is None else
            "invalid_numeric" if result.get("finite") is False else
            "present"
        )
        return result
    if isinstance(value, str):
        result["length"] = len(value)
        result["quality"] = "empty" if not value.strip() else "present_redacted"
        return result
    if isinstance(value, dict):
        result["keys"] = sorted(str(key)[:64] for key in list(value)[:24])
        result["item_count"] = len(value)
        # Tick receipts may contain compact control-flow facts. Preserve only
        # allowlisted enum/numeric fields so the audit can tell "scheduled"
        # from "deferred" without retaining prompts, prose, or arbitrary data.
        receipt_fields: dict[str, Any] = {}
        receipt_enum_fields = {
            "outcome_status", "status", "reason_code", "effect_status",
            "scope", "conversation_antecedent_status",
            "semantic_user_source_status", "conversation_relation_status",
            "aspiration_planning", "goal_plan_schedule_status", "persistence_status",
            "cag_status", "workspace_status", "durability", "organism_sync",
            "event_status",
            "affect_status", "tension_status", "curiosity_status",
            "json_parse_mode",
            "durable_persistence",
            "progress_status", "assessment_status",
            "goal_outcome_status", "evidence_status",
        }
        receipt_numeric_fields = {
            "cycle", "goal_plans_synchronized", "goal_plans_scheduled",
            "source_user_offset",
            "goal_plans_pending", "pending_count", "history_count",
            "before_message_count", "after_message_count", "appended_message_count",
            "module_count", "observed_count", "tick_count", "error_count",
            "initialized_unobserved_count", "unavailable_count",
            "signal_count", "cluster_count", "concepts_parsed",
            "concept_upsert_calls_returned", "observation_calls_returned",
            "relation_upsert_calls_returned", "duration_ms",
            "modules_changed", "modules_with_bias", "contexts_before",
            "contexts_after", "signals_before", "signals_after",
            "signals_pruned", "contexts_pruned",
            "belief_count", "response_characters", "event_handler_count",
            "option_count", "feasible_option_count",
            "global_chapter_count", "tokenizable_word_count",
            "clustered_theme_count", "pivot_chapter_count", "arc_characters",
            # Active Cognitive Context reports bounded state deltas so a turn
            # trace can verify that maintenance actually advanced without
            # exposing topic text or other prompt content.
            "turn_count_before", "turn_count_after",
            "topic_count_before", "topic_count_after",
        }
        for key in receipt_enum_fields:
            item = value.get(key)
            if isinstance(item, str) and item.isascii() and len(item) <= 64 \
                    and item.replace("_", "").replace("-", "").isalnum():
                receipt_fields[key] = item
        for key in receipt_numeric_fields:
            item = value.get(key)
            if isinstance(item, int) and not isinstance(item, bool):
                receipt_fields[key] = item
        # Scope-resolution receipts need opaque source linkage to prove which
        # prior user message governed a persistence decision. Keep only
        # bounded hexadecimal digests, never source text or arbitrary refs.
        for key in (
            "source_user_input_sha256", "semantic_user_source_ref",
            "conversation_antecedent_source_ref",
            "conversation_relation_source_ref",
        ):
            item = value.get(key)
            if (
                isinstance(item, str)
                and 16 <= len(item) <= 64
                and all(character in "0123456789abcdefABCDEF" for character in item)
            ):
                receipt_fields[key] = item
        for key in (
            "aspiration_plan_exists", "arc_changed",
            "topic_decay_pass_ran", "prompt_fragment_invalidated",
            "unique_feasible_option", "patient_must_move_to_execution_location",
            "record_history_enabled", "manager_available",
            "in_memory_tail_matches", "in_memory_history_unchanged",
        ):
            if isinstance(value.get(key), bool):
                receipt_fields[key] = value[key]
        if isinstance(value.get("persisted"), bool):
            receipt_fields["persisted"] = value["persisted"]
        for key in ("detected", "event_emitted", "factual_plan_context_included"):
            if isinstance(value.get(key), bool):
                receipt_fields[key] = value[key]
        for key in (
            "option_feasibility", "option_moves_patient",
            "option_patient_at_execution_location",
            "option_agent_at_execution_location", "option_resources_available",
        ):
            items = value.get(key)
            if isinstance(items, (list, tuple)) and len(items) <= 8 and all(
                item is None or isinstance(item, bool) for item in items
            ):
                receipt_fields[key] = list(items)
        if receipt_fields:
            result["receipt_fields"] = receipt_fields
        affect_receipt = value.get("affect_interpretation_receipt")
        if isinstance(affect_receipt, dict):
            safe_affect_receipt = {}
            status = affect_receipt.get("status")
            if isinstance(status, str) and status.isascii() and len(status) <= 64 \
                    and status.replace("_", "").replace("-", "").isalnum():
                safe_affect_receipt["status"] = status
            for key in ("proposals_recorded", "feedback_recorded"):
                count = affect_receipt.get(key)
                if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
                    safe_affect_receipt[key] = count
            if safe_affect_receipt:
                result["affect_interpretation_receipt"] = safe_affect_receipt
        # Some cognitive modules return a compact `summary` mapping alongside
        # detailed, potentially identifying records (for example goal IDs).
        # Preserve only known aggregate counts so the audit can evaluate
        # downstream effects without exposing those records or their text.
        aggregate_count_fields = (
            "noise_marked", "boosted", "settled",
            "completion_write_failed", "goal_write_failed",
            "goal_writes_succeeded", "generated", "high_quality",
            "global_chapter_count", "tokenizable_word_count",
            "clustered_theme_count", "pivot_chapter_count",
        )
        nested_summary = value.get("summary")
        if isinstance(nested_summary, dict):
            aggregate_counts = {
                key: count for key in aggregate_count_fields
                if isinstance((count := nested_summary.get(key)), int)
                and not isinstance(count, bool) and count >= 0
            }
            if aggregate_counts:
                result["summary_counts"] = aggregate_counts
        numeric = {}
        non_finite = []
        for key, item in list(value.items())[:64]:
            if isinstance(item, (int, float)) and not isinstance(item, bool):
                try:
                    finite = math.isfinite(float(item))
                except (OverflowError, TypeError, ValueError):
                    finite = False
                numeric[str(key)[:64]] = {"finite": finite}
                if not finite:
                    non_finite.append(str(key)[:64])
        if numeric:
            result["numeric_fields"] = numeric
        if non_finite:
            result["non_finite_fields"] = non_finite
        result["quality"] = (
            "empty" if not value else
            "invalid_numeric" if non_finite else
            "present"
        )
        return result
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        result["item_count"] = len(items)
        result["sample_types"] = sorted({type(item).__name__ for item in items[:16]})
        result["quality"] = "empty" if not items else "present"
        return result
    fields = getattr(value, "__dataclass_fields__", None)
    if isinstance(fields, dict):
        result["fields"] = sorted(str(name)[:64] for name in fields)[:32]
        result["quality"] = "present"
    else:
        result["quality"] = "shape_only"
    return result


def _state_for_output(output: dict[str, Any] | None) -> str:
    """Describe observable output shape without implying semantic correctness."""
    quality = str((output or {}).get("quality", "unknown"))
    if quality == "invalid_numeric":
        return "degraded"
    if quality in {"empty", "no_return_unverified", "shape_only", "unknown"}:
        return "output_unverified"
    return "output_present_unvalidated"


class ModuleTickLog:
    """Thread-safe last-value/counter log; never stores module output text."""

    def __init__(self):
        self._lock = threading.RLock()
        self._modules: dict[str, dict[str, Any]] = {}

    def register(self, name: str, *, initialized: bool, cadence: str = "conditional") -> None:
        with self._lock:
            item = self._modules.setdefault(name, {
                "tick_count": 0,
                "skip_count": 0,
                "last_skip_at": None,
                "last_skip_status": None,
                "last_skip_metrics": None,
                "error_count": 0,
                "last_tick_at": None,
                "last_success_at": None,
                "last_duration_ms": None,
                "last_status": "not_observed",
                "last_error_type": None,
                "last_error": None,
                "last_output": None,
                "observed_methods": [],
                "method_results": {},
            })
            item["initialized"] = bool(initialized)
            item["cadence"] = cadence
            item["state"] = (
                "unavailable" if not initialized else
                _state_for_output(item.get("last_output"))
                if item["last_status"] == "completed" else
                "error" if item["last_status"] == "failed" else
                "skipped_by_policy" if item.get("skip_count", 0) else
                "initialized_unobserved"
            )

    def record(self, name: str, method: str, *, started_at: float,
               duration_ms: float, output: Any = None, error: BaseException | None = None) -> None:
        now = time.time()
        with self._lock:
            item = self._modules.setdefault(name, {
                "initialized": True,
                "cadence": "conditional",
                "tick_count": 0,
                "skip_count": 0,
                "last_skip_at": None,
                "last_skip_status": None,
                "last_skip_metrics": None,
                "error_count": 0,
                "last_tick_at": None,
                "last_success_at": None,
                "last_duration_ms": None,
                "last_status": "not_observed",
                "last_error_type": None,
                "last_error": None,
                "last_output": None,
                "observed_methods": [],
                "method_results": {},
            })
            item["tick_count"] += 1
            item["last_tick_at"] = now
            item["last_duration_ms"] = round(max(0.0, duration_ms), 3)
            if method not in item["observed_methods"]:
                item["observed_methods"] = (item["observed_methods"] + [method])[-12:]
            method_result = item.setdefault("method_results", {}).setdefault(method, {
                "tick_count": 0,
                "error_count": 0,
                "last_tick_at": None,
                "last_duration_ms": None,
                "last_status": "not_observed",
                "last_error_type": None,
                "last_output": None,
            })
            method_result["tick_count"] += 1
            method_result["last_tick_at"] = now
            method_result["last_duration_ms"] = round(max(0.0, duration_ms), 3)
            if error is None:
                item["last_status"] = "completed"
                item["last_success_at"] = now
                item["last_output"] = summarize_output(output)
                item["state"] = _state_for_output(item["last_output"])
                method_result["last_status"] = "completed"
                method_result["last_error_type"] = None
                method_result["last_output"] = item["last_output"]
            else:
                item["error_count"] += 1
                item["last_status"] = "failed"
                item["last_error_type"] = type(error).__name__
                frames = traceback.extract_tb(error.__traceback__) if error.__traceback__ else []
                frame = frames[-1] if frames else None
                item["last_error"] = {
                    "type": type(error).__name__,
                    "method": method,
                    "at": now,
                    "location": (
                        {"file": frame.filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1],
                         "line": frame.lineno, "function": frame.name}
                        if frame else None
                    ),
                }
                item["last_output"] = None
                item["state"] = "error"
                method_result["error_count"] += 1
                method_result["last_status"] = "failed"
                method_result["last_error_type"] = type(error).__name__
                method_result["last_output"] = None

    def record_skip(self, name: str, status: str, *,
                    metrics: dict[str, Any] | None = None) -> None:
        """Record a policy/cadence skip without counting it as an execution tick."""
        now = time.time()
        with self._lock:
            item = self._modules.get(name)
            if item is None:
                return
            item["skip_count"] = int(item.get("skip_count", 0) or 0) + 1
            item["last_skip_at"] = now
            item["last_skip_status"] = str(status)[:48]
            item["last_skip_metrics"] = {
                str(key)[:48]: value
                for key, value in (metrics or {}).items()
                if isinstance(value, (str, bool, int, float))
            }
            if int(item.get("tick_count", 0) or 0) == 0 and item.get("initialized"):
                item["state"] = "skipped_by_policy"

    def snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {
                name: {
                    **item,
                    "observed_methods": list(item.get("observed_methods", [])),
                    "method_results": {
                        method: dict(result)
                        for method, result in item.get("method_results", {}).items()
                    },
                }
                for name, item in self._modules.items()
            }

    def analysis(self) -> dict[str, Any]:
        """Aggregate execution/output evidence without inferring semantic correctness."""
        modules = self.snapshot()
        states: dict[str, int] = {}
        output_qualities: dict[str, int] = {}
        executed = 0
        total_ticks = total_errors = 0
        total_skips = modules_with_skips = 0
        modules_with_errors = 0
        for item in modules.values():
            state = str(item.get("state", "unknown"))
            states[state] = states.get(state, 0) + 1
            ticks = int(item.get("tick_count", 0) or 0)
            total_ticks += ticks
            errors = int(item.get("error_count", 0) or 0)
            total_errors += errors
            modules_with_errors += errors > 0
            skips = int(item.get("skip_count", 0) or 0)
            total_skips += skips
            modules_with_skips += skips > 0
            executed += ticks > 0
            output = item.get("last_output")
            if isinstance(output, dict):
                quality = str(output.get("quality", "unknown"))
                output_qualities[quality] = output_qualities.get(quality, 0) + 1
        return {
            "module_count": len(modules),
            "executed_module_count": executed,
            "total_ticks": total_ticks,
            "total_errors": total_errors,
            "total_skips": total_skips,
            "modules_with_skips": modules_with_skips,
            "modules_with_errors": modules_with_errors,
            "states": states,
            "last_output_qualities": output_qualities,
            "interpretation_limit": "Shape and numeric sanity only; semantic correctness is not established.",
        }
