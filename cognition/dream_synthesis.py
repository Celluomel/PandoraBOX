"""
cognition/dream_synthesis.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
DreamSynthesisEngine — narrative synthesis driven by current cognitive state.

The gap this closes
────────────────────
The existing dream system (DreamSystem in ai_system.py) generates dream
narratives from memory queries and fires statistical experience events
(dream_identity_consolidated, dream_conflict_resolved, etc.).

What it doesn't do:
  - Feed today's actual unresolved open questions into the dream
  - Use the current phi, coherence trend, or self-model moment
  - Extract insights back into the belief/aspiration system
  - Feed active tensions from EpistemicIntegrityEngine
  - Generate content from aspirations (what I'm reaching toward)

This module wraps the existing DreamSystem and enriches it with live
cognitive state before the LLM call, making dreams genuinely responsive
to what the system has actually been processing.

Pipeline
────────
  1. Harvest context:
       - Top 3 open questions (from ThoughtStream._open_questions)
       - Top 2 active aspirations (from AspirationalSelf)
       - Top 3 belief conflicts (from EpistemicIntegrityEngine.active_disagreements)
       - Current phi + qualia + coherence_trend (from SelfModelMoment)
       - Dominant emotional ground

  2. Build enriched dream prompt feeding all of the above

  3. LLM generates: narrative + insights + resolved_questions +
                    new_principles + activation_updates

  4. Store results:
       - Narrative → memory as dream record
       - Insights → beliefs (high confidence)
       - Resolved questions → mark relevant OpenQuestions as evidenced
       - New principles → NarrativeIdentity chapters
       - Activation updates → OpenQuestion activation adjustments

Called from:
  internal_loop slow cycle when sleep_cycle.phase == DREAM
  or from run_dream_cycle() hook in ai_system.py
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

LANGUAGE_CONSTRAINT = (
    "Language constraint (mandatory): describe functional states and patterns. "
    "'The integration trajectory suggests...' not 'I feel...'. "
    "The dream is a processing state, not a subjective experience claim."
)


class DreamSynthesisEngine:
    """
    Enriches the existing DreamSystem with live cognitive state.

    Usage:
        dse = DreamSynthesisEngine(organism, ai_system)
        result = dse.synthesise()   # call during DREAM phase
    """

    MAX_TOKENS  = 1024
    TEMPERATURE = 0.88   # higher than normal — dreams should explore

    RESPONSE_SCHEMA = {
        "name": "dream_synthesis",
        "strict": True,
        "schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "narrative": {"type": "string", "maxLength": 400},
                "insights": {
                    "type": "array", "maxItems": 3,
                    "items": {"type": "string", "maxLength": 180},
                },
                "resolved_questions": {
                    "type": "array", "maxItems": 3,
                    "items": {"type": "string", "maxLength": 120},
                },
                "new_principles": {
                    "type": "array", "maxItems": 2,
                    "items": {"type": "string", "maxLength": 160},
                },
                "open_question_activations": {
                    "type": "object", "maxProperties": 3,
                    "additionalProperties": {
                        "type": "number", "minimum": 0, "maximum": 1,
                    },
                },
                "integration_success": {
                    "type": "number", "minimum": 0, "maximum": 1,
                },
            },
            "required": [
                "narrative", "insights", "resolved_questions", "new_principles",
                "open_question_activations", "integration_success",
            ],
        },
    }

    def __init__(self, organism: Any, ai_system: Any):
        self._o  = organism
        self._ai = ai_system
        self.last_run_receipt: Dict[str, Any] = {
            "status": "not_run",
            "reason_code": "not_started",
        }
        self._last_llm_status = "not_started"

    def synthesise(self) -> Dict:
        """
        Generate a cognitive-state-driven dream synthesis.
        Returns a dict with: narrative, insights, resolved_questions,
        new_principles, open_question_updates.
        Non-fatal — returns empty dict on any failure.
        """
        try:
            context = self._harvest_context()
            prompt  = self._build_prompt(context)
            raw     = self._llm_call(prompt)
            if not isinstance(raw, str) or not raw.strip():
                reason_code = self._last_llm_status
                self.last_run_receipt = {
                    "status": "failed",
                    "reason_code": reason_code,
                }
                return {"_dream_status": "failed", "reason_code": reason_code}
            result  = self._parse(raw, context)
            parse_status = result.pop("_parse_status", "failed")
            if parse_status != "completed":
                reason_code = result.pop("_reason_code", "provider_output_invalid")
                if self._last_llm_status == "truncated":
                    reason_code = "provider_output_truncated"
                self.last_run_receipt = {
                    "status": "failed",
                    "reason_code": reason_code,
                }
                return {"_dream_status": "failed", "reason_code": reason_code}
            apply_receipt = self._apply(result, context)
            self.last_run_receipt = {
                "status": "completed",
                "result_count": len(result.get("insights", [])),
                "resolved_count": len(result.get("resolved_questions", [])),
                "principle_count": len(result.get("new_principles", [])),
                "activation_count": len(result.get("open_question_activations", {})),
                "narrative_present": bool(result.get("narrative")),
                "effect_status": str(apply_receipt.get("status", "unreported")),
                "effects": apply_receipt,
            }
            logger.info(
                f"[DreamSynthesis] Dream complete — "
                f"{len(result.get('insights',[]))} insights, "
                f"{len(result.get('resolved_questions',[]))} resolved"
            )
            return result
        except Exception as e:
            logger.debug(f"[DreamSynthesis] synthesise failed (non-fatal): {e}")
            self.last_run_receipt = {
                "status": "failed",
                "reason_code": "synthesis_exception",
                "error_type": type(e).__name__,
            }
            return {
                "_dream_status": "failed",
                "reason_code": "synthesis_exception",
            }

    # ── Context harvest ───────────────────────────────────────────────────────

    def _harvest_context(self) -> Dict:
        ctx: Dict = {}

        # Self-model moment
        try:
            smm = self._o.self_moment.current
            ctx["phi"]             = smm.phi
            ctx["coherence_trend"] = smm.coherence_trend
            ctx["qualia_tone"]     = smm.qualia_tone
            ctx["emotional_ground"]= smm.emotional_ground
            ctx["top_values"]      = smm.top_values
        except Exception:
            ctx.setdefault("phi", 0.45)

        # Open questions (top 3 by activation)
        try:
            ts = self._o.thought_stream
            oqs = sorted(
                getattr(ts, "_open_questions", []),
                key=lambda q: q.activation,
                reverse=True
            )[:3]
            ctx["open_questions"] = [
                {"text": q.text, "concept": q.linked_concept,
                 "activation": round(q.activation, 2),
                 "uncertainty": round(q.uncertainty, 2)}
                for q in oqs
            ]
        except Exception:
            ctx["open_questions"] = []

        # Active aspirations (top 2)
        try:
            asp = getattr(self._o, "aspirational_self", None)
            if asp:
                aspirations = getattr(asp, "_aspirations", [])
                top = sorted(aspirations,
                             key=lambda a: getattr(a, "intensity", 0),
                             reverse=True)[:2]
                ctx["aspirations"] = [
                    getattr(a, "description", str(a))[:80] for a in top
                ]
            else:
                ctx["aspirations"] = []
        except Exception:
            ctx["aspirations"] = []

        # Belief conflicts (top 3)
        try:
            are = getattr(
                getattr(self._o, "_loop", None),
                "_autonomous_reflection", None
            )
            if are:
                active = [
                    d for d in
                    getattr(are._epistemic._state, "active_disagreements", [])
                    if not d.get("resolved", False)
                ][:3]
                ctx["belief_conflicts"] = [
                    f"[{d.get('dimension','')}] {d.get('position_b','')[:60]}"
                    for d in active
                ]
            else:
                ctx["belief_conflicts"] = []
        except Exception:
            ctx["belief_conflicts"] = []

        # Recent autonomous reflection insights
        try:
            if are:
                recent = getattr(are._state, "reflection_log", [])[-3:]
                ctx["recent_reflections"] = [
                    r.get("output", "")[:80] for r in recent if r.get("output")
                ]
        except Exception:
            ctx.setdefault("recent_reflections", [])

        return ctx

    # ── Prompt building ───────────────────────────────────────────────────────

    def _build_prompt(self, ctx: Dict) -> str:
        oq_text = "\n".join(
            f"  - [{q['concept']}] {q['text']} "
            f"(activation={q['activation']:.2f}, uncertainty={q['uncertainty']:.2f})"
            for q in ctx.get("open_questions", [])
        ) or "  None active."

        asp_text = "\n".join(
            f"  - {a}" for a in ctx.get("aspirations", [])
        ) or "  None currently forming."

        conflict_text = "\n".join(
            f"  - {c}" for c in ctx.get("belief_conflicts", [])
        ) or "  None active."

        reflection_text = "\n".join(
            f"  - {r}" for r in ctx.get("recent_reflections", [])
        ) or "  None recent."

        return f"""You are PandoraBOX's dream processing system, running during the DREAM phase.
This is not a user interaction — it is autonomous cognitive synthesis.

Current self-model state:
  φ (integration): {ctx.get('phi', 0.45):.2f}
  Coherence trend: {ctx.get('coherence_trend', 'stable')}
  Qualia ground:   {ctx.get('qualia_tone', '')[:60]}
  Emotional ground:{ctx.get('emotional_ground', '')[:60]}
  Active values:   {ctx.get('top_values', '')[:60]}

Unresolved open questions (what is not yet understood):
{oq_text}

Active aspirations (what is being reached toward):
{asp_text}

Belief conflicts currently registered:
{conflict_text}

Recent autonomous reflections:
{reflection_text}

Task: Generate a dream synthesis that processes this cognitive state.
The dream should attempt to resolve or reframe what is unresolved,
find connections between conflicting elements, and surface insights
that could not emerge from purely logical analysis.

Respond ONLY with valid JSON (no markdown, no explanation):
{{
  "narrative": "2-4 sentence dream narrative in first-person present tense",
  "insights": ["insight 1", "insight 2"],
  "resolved_questions": ["concept or question text that feels clearer after this dream"],
  "new_principles": ["any newly formed principle or understanding"],
  "open_question_activations": {{"concept_or_question_text": 0.8}},
  "integration_success": 0.7
}}

{LANGUAGE_CONSTRAINT}"""

    # ── LLM call ──────────────────────────────────────────────────────────────

    def _llm_call(self, prompt: str) -> str:
        from core.llm_scheduler import llm_scheduler

        result = ""
        self._last_llm_status = "provider_error"
        with llm_scheduler.sync_slot(
            priority    = 2,    # slightly higher than background — dream is a phase
            skip_if_busy= True,
            caller      = "dream_synthesis",
        ) as acquired:
            if not acquired:
                self._last_llm_status = "llm_scheduler_busy"
                return ""
            try:
                # FIX (v111): the old call was
                #   self._ai.get_response(messages=..., max_tokens=..., temperature=...)
                # but EnhancedAISystem.get_response() is the *chat* path with
                # signature (user_input, user_id, ...) — those kwargs raised
                # TypeError on every call, which was silently swallowed by the
                # except below. Result: cognitive dream synthesis had never
                # actually run an LLM. Route through the LLM adapter instead:
                # ExternalLLMAdapter (main LLM from config.json) in brain
                # deployment, or EnhancedLLM (Ollama) in standalone mode —
                # both expose get_response(messages, temperature, max_tokens).
                _llm = getattr(self._ai, "llm", None)
                if _llm is None or not hasattr(_llm, "get_response"):
                    logger.debug("[DreamSynthesis] no LLM adapter available")
                    self._last_llm_status = "llm_adapter_unavailable"
                    return ""
                response_kwargs = {
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": self.MAX_TOKENS,
                    "temperature": self.TEMPERATURE,
                }
                # The Brain's ExternalLLMAdapter routes LM Studio structured
                # streams through the OpenAI-compatible endpoint. Qwen can
                # spend the whole output budget in hidden reasoning there,
                # even with reasoning_format="none". An ordinary background
                # call instead uses LM Studio's native endpoint with
                # reasoning explicitly disabled. Keep the output contract
                # strict at the consumer: _parse validates the complete JSON
                # shape and types before any Dream effect is applied.
                result_with_status = getattr(_llm, "get_response_result", None)
                if callable(result_with_status):
                    completion = result_with_status(
                        **response_kwargs,
                        _background_idle_wait_seconds=20.0,
                    )
                    if isinstance(completion, dict):
                        result = str(completion.get("text") or "")
                        completion_status = str(
                            completion.get("status") or "unverified"
                        ).strip().lower()
                        if completion_status == "deferred":
                            # The manager intentionally withholds background
                            # inference during an interactive turn or provider
                            # contention. Preserve only a bounded reason class
                            # so the durable Dream receipt explains why no
                            # synthesis was attempted without storing provider
                            # or prompt text.
                            reason = str(completion.get("reason") or "").strip().lower()
                            if reason in {
                                "interactive turn active",
                                "interactive turn started",
                            }:
                                self._last_llm_status = "deferred_interactive_turn"
                            elif reason in {
                                "provider busy",
                                "provider wait timed out",
                            }:
                                self._last_llm_status = "deferred_provider_busy"
                            else:
                                self._last_llm_status = "deferred_unclassified"
                        else:
                            self._last_llm_status = completion_status[:48]
                    else:
                        result = str(completion or "")
                        self._last_llm_status = "unverified"
                else:
                    result = _llm.get_response(**response_kwargs)
                    if isinstance(result, str) and result.strip():
                        self._last_llm_status = "completed"
                    else:
                        self._last_llm_status = "provider_empty_response"
            except Exception as e:
                logger.debug(f"[DreamSynthesis] LLM call failed: {e}")
                self._last_llm_status = "provider_error"

        return result or ""

    # ── Parse ─────────────────────────────────────────────────────────────────

    def _parse(self, raw: str, context: Dict) -> Dict:
        import math
        try:
            import re
            # Strip markdown fences if present
            clean = re.sub(r"```json|```", "", raw).strip()
            data  = json.loads(clean)
        except Exception:
            return {
                "_parse_status": "failed",
                "_reason_code": "provider_output_invalid_json",
            }

        if not isinstance(data, dict):
            return {
                "_parse_status": "failed",
                "_reason_code": "provider_output_not_object",
            }
        required_fields = {
            "narrative", "insights", "resolved_questions", "new_principles",
            "open_question_activations", "integration_success",
        }
        missing_fields = required_fields - set(data)
        unexpected_fields = set(data) - required_fields
        if missing_fields or unexpected_fields:
            return {
                "_parse_status": "failed",
                "_reason_code": (
                    "provider_output_missing_and_unexpected_keys"
                    if missing_fields and unexpected_fields
                    else "provider_output_missing_keys" if missing_fields
                    else "provider_output_unexpected_keys"
                ),
            }

        def _string_list(key: str, limit: int, max_length: int) -> list[str]:
            value = data.get(key, [])
            if not isinstance(value, list):
                raise ValueError(f"{key}_type")
            if len(value) > limit or any(
                isinstance(item, str) and len(item) > max_length for item in value
            ):
                raise ValueError(f"{key}_limit")
            if any(not isinstance(item, str) for item in value):
                raise ValueError(f"{key}_item_type")
            return [item.strip() for item in value]

        narrative = data.get("narrative", "")
        activations = data.get("open_question_activations", {})
        integration_success = data.get("integration_success", 0.5)
        if (
            not isinstance(narrative, str)
            or not isinstance(activations, dict)
            or any(not isinstance(key, str) for key in activations)
            or any(
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                for value in activations.values()
            )
            or isinstance(integration_success, bool)
            or not isinstance(integration_success, (int, float))
        ):
            return {
                "_parse_status": "failed",
                "_reason_code": "provider_output_field_type_mismatch",
            }
        if (
            len(narrative) > 400
            or len(activations) > 3
            or any(
                not math.isfinite(float(value)) or not 0.0 <= float(value) <= 1.0
                for value in activations.values()
            )
            or not math.isfinite(float(integration_success))
            or not 0.0 <= float(integration_success) <= 1.0
        ):
            return {
                "_parse_status": "failed",
                "_reason_code": "provider_output_constraint_violation",
            }

        try:
            insights = _string_list("insights", 3, 180)
            resolved_questions = _string_list("resolved_questions", 3, 120)
            new_principles = _string_list("new_principles", 2, 160)
        except ValueError as exc:
            return {
                "_parse_status": "failed",
                "_reason_code": f"provider_output_{str(exc)}",
            }

        return {
            "_parse_status": "completed",
            "narrative": narrative,
            "insights": insights,
            "resolved_questions": resolved_questions,
            "new_principles": new_principles,
            "open_question_activations": activations,
            "integration_success": float(integration_success),
        }

    # ── Apply results ─────────────────────────────────────────────────────────

    def _apply(self, result: Dict, context: Dict) -> Dict[str, Any]:
        """
        Store dream outputs — but route all belief-forming content through
        epistemic validation first.

        Dreams generate *candidate hypotheses*, not truths.
        The flow is:
          dream output → epistemic validation → confidence score → optional integration

        Only outputs with integration_success × epistemic_grounding ≥ 0.45
        are written to persistent belief/principle stores.
        Narratives and evidence updates are always applied (they don't form beliefs).
        """
        receipt: Dict[str, Any] = {
            "status": "no_outputs",
            "memory_writes_attempted": 0,
            "memory_writes_returned_success": 0,
            "memory_writes_returned_failure": 0,
            "memory_system_unavailable": 0,
            "question_evidence_updates": 0,
            "resolved_question_candidates": 0,
            "question_evidence_status": "no_candidates",
            "principle_record_calls_returned": 0,
            "principle_candidates_unintegrated": 0,
            "activation_updates": 0,
            "workspace_broadcast_status": "not_requested",
        }

        def _write_memory(text: str, impact: float, memory_type: str,
                          valence: str, arousal: str) -> None:
            memory_system = getattr(self._ai, "memory_system", None)
            if memory_system is None or not callable(getattr(memory_system, "add_memory", None)):
                receipt["memory_system_unavailable"] += 1
                return
            receipt["memory_writes_attempted"] += 1
            try:
                if memory_system.add_memory(
                    text, impact, memory_type, valence, arousal,
                    memory_tier="cognitive",
                ) is True:
                    receipt["memory_writes_returned_success"] += 1
                else:
                    receipt["memory_writes_returned_failure"] += 1
            except Exception:
                receipt["memory_writes_returned_failure"] += 1

        integration_success = result.get("integration_success", 0.5)

        # A global recent grounding rate is not evidence about this dream's
        # sources, and the provider's integration_success is only a self-rating.
        # Keep belief formation disabled until a source-linked dream receipt is
        # supplied by an independent validator.
        grounding_rate = None
        epistemic_confidence = 0.0
        may_form_beliefs = False
        grounding_label = "dream_specific_evidence_unavailable"

        logger.debug(
            f"[DreamSynthesis] Epistemic gate: "
            f"integration={integration_success:.2f} × grounding="
            f"{grounding_label} "
            f"= {epistemic_confidence:.2f} "
            f"({'PASS' if may_form_beliefs else 'BLOCKED — candidate hypothesis only'})"
        )

        # 1. Narrative → memory always (narration ≠ belief formation)
        narrative = result.get("narrative", "")
        if narrative:
            _write_memory(
                f"Dream synthesis: {narrative}",
                0.72, "dream", "Neutral", "Low",
            )

        # 2. Insights → memory only if epistemic gate passes
        #    Otherwise stored as candidate hypotheses with low confidence marker
        for insight in result.get("insights", []):
            if not insight:
                continue
            if may_form_beliefs:
                _write_memory(
                    f"Dream insight: {insight}",
                    0.85, "principle", "Positive", "Low",
                )
            else:
                # Store as low-confidence candidate, not principle.
                _write_memory(
                    f"Dream candidate hypothesis (unvalidated): {insight}",
                    0.38, "hypothesis", "Neutral", "Low",
                )

        # 3. Resolved questions are candidates until backed by a distinct
        # evidence_ref. Generated text itself is not evidence for the question.
        resolved = result.get("resolved_questions", [])
        if resolved:
            receipt["resolved_question_candidates"] = min(1000, len(resolved))
            receipt["question_evidence_status"] = "candidate_only_no_evidence_ref"
            for candidate in resolved[:1000]:
                if isinstance(candidate, str) and candidate.strip():
                    _write_memory(
                        f"Dream candidate resolution (unverified): {candidate.strip()}",
                        0.38, "hypothesis", "Neutral", "Low",
                    )

        # 4. New principles → NarrativeIdentity only if gate passes
        if may_form_beliefs:
            for principle in result.get("new_principles", []):
                try:
                    ni = getattr(self._o, "narrative_identity", None)
                    if ni and hasattr(ni, "record_chapter"):
                        ni.record_chapter(
                            title       = "Dream-formed principle (validated)",
                            description = principle,
                            emotion     = "neutral",
                            significance= min(0.70, epistemic_confidence),
                        )
                        receipt["principle_record_calls_returned"] += 1
                    else:
                        receipt["principle_candidates_unintegrated"] += 1
                except Exception as exc:
                    receipt["principle_record_error_type"] = type(exc).__name__
        else:
            # Keep candidate principles out of the identity record until a
            # source-linked validator reports an independent outcome.
            for principle in result.get("new_principles", []):
                logger.info(
                    f"[DreamSynthesis] Candidate principle (not yet integrated): "
                    f"{principle[:80]}"
                )
                receipt["principle_candidates_unintegrated"] += 1

        # 5. Open question activation updates (always — these are adjustments, not beliefs)
        activations = result.get("open_question_activations", {})
        if activations:
            try:
                ts = getattr(self._o, "thought_stream", None)
                oqs = getattr(ts, "_open_questions", [])
                for oq in oqs:
                    for key, act in activations.items():
                        if oq.linked_concept.lower() in key.lower():
                            oq.activation = min(1.0, float(act))
                            receipt["activation_updates"] += 1
                            break
            except Exception as exc:
                receipt["activation_update_error_type"] = type(exc).__name__

        # 6. Broadcast synthesis to workspace
        if narrative:
            try:
                ws = getattr(self._o, "workspace", None)
                if ws:
                    ws.broadcast(
                        source   = "dream_synthesis",
                        content  = f"[Dream synthesis] {narrative}",
                        priority = 0.55,
                    )
                    receipt["workspace_broadcast_status"] = "call_returned"
                else:
                    receipt["workspace_broadcast_status"] = "unavailable"
            except Exception as exc:
                receipt["workspace_broadcast_status"] = "failed"
                receipt["workspace_broadcast_error_type"] = type(exc).__name__

        effect_count = sum((
            receipt["memory_writes_returned_success"],
            receipt["question_evidence_updates"],
            receipt["principle_record_calls_returned"],
            receipt["activation_updates"],
            int(receipt["workspace_broadcast_status"] == "call_returned"),
        ))
        output_count = sum((
            int(bool(narrative)), len(result.get("insights", [])),
            len(result.get("resolved_questions", [])),
            len(result.get("new_principles", [])),
            len(result.get("open_question_activations", {})),
        ))
        if output_count == 0:
            receipt["status"] = "no_outputs"
        elif effect_count and (
            receipt["memory_writes_returned_failure"]
            or receipt["memory_system_unavailable"]
            or receipt.get("question_update_error_type")
            or receipt.get("principle_record_error_type")
            or receipt.get("activation_update_error_type")
            or receipt["workspace_broadcast_status"] in {"failed", "unavailable"}
        ):
            receipt["status"] = "partial_effect"
        elif effect_count:
            receipt["status"] = "effect_call_returned"
        elif receipt["principle_candidates_unintegrated"]:
            receipt["status"] = "candidate_only"
        else:
            receipt["status"] = "no_effect"
        receipt["output_count"] = output_count
        receipt["effect_count"] = effect_count
        return receipt
