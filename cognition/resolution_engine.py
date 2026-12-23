"""
cognition/resolution_engine.py
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
ResolutionEngine — intentional closure for unresolved questions.

The gap this closes
────────────────────
Currently:

  curiosity → pressure → reactivation (indefinite)

Missing:

  curiosity → investigation → evidence → conclusion → archive

Without closure, PandoraBOX risks becoming an engine for generating
unresolved internal activity — questions multiply faster than they
are answered, and the open_questions list grows without bound.

What this adds
──────────────
  1. Investigation trigger — when a question has been active long
     enough and has sufficient activation, the engine initiates an
     active investigation: queries semantic memory for related
     concepts, checks if any recent reflection outputs touched the
     domain, and synthesises a resolution attempt via LLM.

  2. Evidence aggregation — collects evidence from three sources:
       a. Semantic memory (stored knowledge on the concept)
       b. Recent autonomous reflections (v42 outputs)
       c. Recent FAISS memories related to the concept
     Evidence is weighted and scored for relevance.

  3. Resolution attempt — LLM synthesises a conclusion from the
     evidence. The conclusion is scored for confidence.
     High-confidence conclusions (≥ 0.65) → question archived.
     Medium confidence (0.40–0.65) → question marked "tentative"
     and continues with lower activation.
     Low confidence (< 0.40) → question persists unchanged.

  4. Archive — resolved questions are stored to NarrativeIdentity
     and as FAISS memory, then removed from _open_questions.
     This makes resolution visible and durable.

  5. Unresolvable detection — questions active for > MAX_AGE_DAYS
     with no evidence accumulation are marked "unresolvable" and
     archived without a conclusion. This prevents zombie questions.

Execution
─────────
  Called from InternalThoughtLoop slow cycle every RESOLVE_EVERY_N
  cycles. LLM priority = 3 (skip_if_busy). Non-fatal.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from managers.settings_manager import get_persona_name

logger = logging.getLogger(__name__)

# ── Constants ─────────────────────────────────────────────────────────────────

RESOLVE_EVERY_N         = 5     # slow cycles between resolution attempts
MIN_ACTIVATION_TO_RESOLVE = 0.45  # question must be active enough
MIN_AGE_TO_RESOLVE_HOURS  = 6.0   # must have existed for at least this long
MAX_AGE_DAYS              = 14.0  # questions older than this are archived regardless
HIGH_CONFIDENCE_THRESHOLD = 0.65
MED_CONFIDENCE_THRESHOLD  = 0.40
MAX_RESOLUTION_LOG        = 100
MAX_TOKENS                = 320


def _validated_resolution_outcome(
    confidence: float, cited_refs: List[Any], available_refs: List[str],
    resolution_status: str,
) -> tuple[str, List[str]]:
    if str(resolution_status or "").strip().lower() != "resolved":
        return "insufficient", []
    available = {str(ref).strip() for ref in available_refs if str(ref).strip()}
    supporting = list(dict.fromkeys(
        str(ref).strip() for ref in cited_refs
        if str(ref).strip() in available
    ))
    if confidence >= HIGH_CONFIDENCE_THRESHOLD and supporting:
        return "resolved", supporting
    if confidence >= MED_CONFIDENCE_THRESHOLD and supporting:
        return "tentative", supporting
    return "insufficient", supporting


# ── Dataclasses ───────────────────────────────────────────────────────────────

@dataclass
class ResolutionAttempt:
    """A logged resolution attempt."""
    attempt_id:     str   = ""
    timestamp:      float = field(default_factory=time.time)
    question_text:  str   = ""
    concept:        str   = ""
    uncertainty_id: str   = ""
    uncertainty_source_type: str = ""
    uncertainty_source_module: str = ""
    uncertainty_source_ref: str = ""
    uncertainty_turn_id: str = ""
    uncertainty_source_cycle_id: Any = None
    execution_cycle_id: int = 0
    evidence_count: int   = 0
    evidence_refs: List[str] = field(default_factory=list)
    supporting_evidence_refs: List[str] = field(default_factory=list)
    conclusion:     str   = ""
    confidence:     float = 0.0
    outcome:        str   = ""    # resolution status; candidate never implies source closure
    failure_reason: str   = ""
    slow_cycle:     int   = 0


@dataclass
class ResolutionState:
    """Persisted state."""
    resolution_log:    List[Dict] = field(default_factory=list)
    total_resolved:    int = 0
    total_tentative:   int = 0
    total_unresolvable: int = 0


# ── Engine ────────────────────────────────────────────────────────────────────

class ResolutionEngine:
    """
    Actively investigates and closes unresolved open questions.

    Usage (from InternalThoughtLoop slow cycle):
        re = ResolutionEngine(organism, ai_system)
        re.tick(slow_cycle_count)
    """

    def __init__(
        self,
        organism:  Any,
        ai_system: Any,
        path:      str = "data/persona/resolution_engine.json",
    ):
        self._o    = organism
        self._ai   = ai_system
        self._path = Path(path)
        self._lock = threading.RLock()
        self._state = ResolutionState()
        self._load()
        logger.info(
            f"[ResolutionEngine] Initialised — "
            f"{self._state.total_resolved} resolved, "
            f"{self._state.total_unresolvable} unresolvable"
        )

    # ── Public API ────────────────────────────────────────────────────────────

    def tick(self, slow_cycle: int) -> None:
        """Investigate one ThoughtStream question or Workspace source."""
        if slow_cycle == 0:
            return
        pending_turn_source = self._has_uninvestigated_turn_source()
        if slow_cycle % RESOLVE_EVERY_N != 0 and not pending_turn_source:
            return
        # v50: gate check — resolution requires an LLM synthesis call;
        # skip when cognitive_energy is critically low.
        try:
            from core.state import state as _st
            _org  = getattr(getattr(_st, 'persona', None), '_organism', None)
            _gate = getattr(_org, 'behavior_gate', None) if _org else None
            if _gate and not _gate.may_run_resolution():
                return
        except Exception:
            pass
        try:
            # A user-linked uncertainty has an explicit source turn and should
            # not wait behind the low-frequency autonomous-resolution cadence.
            # Examine each such source on the next slow cycle. Once it has a
            # persisted attempt, normal cadence and source-lane fairness apply.
            if pending_turn_source:
                self._attempt_workspace_uncertainty(
                    slow_cycle, prefer_uninvestigated_turn_source=True,
                )
                return
            workspace_first = (slow_cycle // RESOLVE_EVERY_N) % 2 == 0
            if workspace_first and self._attempt_workspace_uncertainty(slow_cycle):
                return
            if self._attempt_resolution(slow_cycle):
                return
            if not workspace_first:
                self._attempt_workspace_uncertainty(slow_cycle)
        except Exception as e:
            logger.debug(f"[ResolutionEngine] tick error (non-fatal): {e}")

    def _has_uninvestigated_turn_source(self) -> bool:
        """Whether an open, user-turn-linked source has no investigation receipt."""
        workspace = getattr(self._o, "workspace", None)
        get_state = getattr(workspace, "get_state", None)
        if not callable(get_state):
            return False
        try:
            state = get_state()
            records = getattr(state, "uncertainty_sources", [])
        except Exception:
            return False
        return any(
            isinstance(record, dict)
            and record.get("status") == "open"
            and bool(str(record.get("turn_id") or "").strip())
            and not (record.get("investigation_attempts") or [])
            for record in (records or [])
        )

    # ── Candidate selection ───────────────────────────────────────────────────

    def _attempt_resolution(self, slow_cycle: int) -> bool:
        """Select the best candidate question and attempt resolution."""
        ts  = getattr(self._o, "thought_stream", None)
        oqs = getattr(ts, "_open_questions", []) if ts else []

        if not oqs:
            return False

        now = time.time()
        candidates = []

        for oq in oqs:
            age_hours = (now - oq.created_at) / 3600
            stale = (now - oq.created_at) / 86400 > MAX_AGE_DAYS
            if age_hours >= MIN_AGE_TO_RESOLVE_HOURS and (
                oq.activation >= MIN_ACTIVATION_TO_RESOLVE or stale
            ):
                score = oq.activation * 0.6 + min(1.0, oq.evidence_count / 3) * 0.4
                last_check = int(getattr(oq, "last_resolution_check_cycle", -1))
                candidates.append((last_check, score, oq))

        if not candidates:
            return False

        # Add policy alignment score — questions aligned with active values
        # score higher, biasing resolution toward value-consistent exploration.
        try:
            _policy = getattr(getattr(self._o, 'ai_system', None), '_decision_policy', None)
            if _policy:
                candidates = [
                    (last_check, base_score + 0.25 * _policy.score(
                        oq.linked_concept + " " + getattr(oq, 'question', ''),
                        emphasise=["curiosity", "intellectual_depth"]
                    ), oq)
                    for last_check, base_score, oq in candidates
                ]
        except Exception:
            pass

        # Rotate through eligible questions; a missing retrieval result must
        # not pin every later investigation to the same question.
        candidates.sort(key=lambda item: (item[0], -item[1]))
        _, _, best = candidates[0]
        best.last_resolution_check_cycle = slow_cycle

        # Gather semantic/source-backed candidates before asking the LLM.
        evidence = self._gather_evidence(best)
        for item in evidence:
            best.add_evidence(item.get("reference", ""))
        best.evidence_count = len(best.evidence_refs)
        save_questions = getattr(ts, "_save_persisted", None)
        if callable(save_questions):
            save_questions()
        if not evidence:
            if (now - best.created_at) / 86400 > MAX_AGE_DAYS and not best.evidence_refs:
                self._archive_unresolvable(best, ts, slow_cycle)
                if callable(save_questions):
                    save_questions()
                self._save()
            return True

        # Attempt LLM resolution
        attempt = self._resolve_with_llm(best, evidence, slow_cycle)
        if attempt is None:
            return True

        # Apply outcome
        self._apply_outcome(attempt, best, ts)

        with self._lock:
            self._state.resolution_log.append(asdict(attempt))
            if len(self._state.resolution_log) > MAX_RESOLUTION_LOG:
                self._state.resolution_log = self._state.resolution_log[-MAX_RESOLUTION_LOG:]
        self._save()
        return True

    def _attempt_workspace_uncertainty(
        self, slow_cycle: int, *, prefer_uninvestigated_turn_source: bool = False,
    ) -> bool:
        """Investigate one exact GlobalWorkspace source and keep it open.

        Workspace records have independent origins. This path records an
        investigation on one ``uncertainty_id``; even a model conclusion is
        only a candidate and cannot close that source or its peers.
        """
        from types import SimpleNamespace

        workspace = getattr(self._o, "workspace", None)
        get_state = getattr(workspace, "get_state", None)
        record_attempt = getattr(workspace, "record_uncertainty_investigation", None)
        if not callable(get_state) or not callable(record_attempt):
            return False
        try:
            state = get_state()
            records = getattr(state, "uncertainty_sources", [])
        except Exception:
            return False
        now = time.time()
        candidates_by_origin: Dict[bool, List[Tuple[float, int, float, float, Dict[str, Any]]]] = {}
        for record in records or []:
            if not isinstance(record, dict) or record.get("status") != "open":
                continue
            turn_bound = bool(str(record.get("turn_id") or "").strip())
            attempts = record.get("investigation_attempts") or []
            # A turn-linked source that triggered the expedited path must be
            # the source investigated. General origin fairness can otherwise
            # select an older autonomous source and silently consume the
            # expedited opportunity without producing the promised receipt.
            if prefer_uninvestigated_turn_source and (
                not turn_bound or attempts
            ):
                continue
            try:
                age_hours = (now - float(record.get("created_at", now))) / 3600.0
            except (TypeError, ValueError, OverflowError):
                age_hours = 0.0
            if age_hours < MIN_AGE_TO_RESOLVE_HOURS and not turn_bound:
                continue
            last_cycle = -1
            last_time = 0.0
            if attempts and isinstance(attempts[-1], dict):
                try:
                    last_cycle = int(attempts[-1].get("slow_cycle", -1))
                except (TypeError, ValueError, OverflowError):
                    last_cycle = -1
                try:
                    last_time = float(attempts[-1].get("timestamp", 0.0))
                except (TypeError, ValueError, OverflowError):
                    last_time = 0.0
            try:
                salience = float(record.get("salience", 0.0))
            except (TypeError, ValueError, OverflowError):
                salience = 0.0
            try:
                created_at = float(record.get("created_at", now))
            except (TypeError, ValueError, OverflowError):
                created_at = now
            candidates_by_origin.setdefault(turn_bound, []).append(
                (last_time, last_cycle, -salience, created_at, record)
            )
        if not candidates_by_origin:
            return False

        # Fairly alternate sources with an originating interaction turn and
        # autonomous sources. Without this source-class rotation, a large
        # reasoner queue can consume every first-pass slot before user-linked
        # uncertainty is examined. Provenance, not message wording, defines
        # the two queues.
        def origin_priority(item: tuple[bool, List[Tuple[float, int, float, float, Dict[str, Any]]]]) -> tuple[float, int]:
            turn_bound, rows = item
            group_last_service = max((row[0] for row in rows), default=0.0)
            return group_last_service, 0 if turn_bound else 1

        _selected_origin, origin_rows = min(
            candidates_by_origin.items(), key=origin_priority,
        )
        origin_rows.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
        source = origin_rows[0][4]
        uncertainty_id = str(source.get("uncertainty_id") or "")
        question_text = str(source.get("question") or "").strip()
        if not uncertainty_id or not question_text:
            return False
        investigation = SimpleNamespace(
            uncertainty_id=uncertainty_id,
            text=question_text,
            linked_concept=question_text,
            source_module=str(source.get("source_module") or ""),
            source_type=str(source.get("source_type") or ""),
            source_ref=str(source.get("source_ref") or ""),
            turn_id=str(source.get("turn_id") or ""),
            source_cycle_id=source.get("cycle_id"),
            source_evidence=str(source.get("evidence") or "").strip()[:2000],
        )
        evidence = self._gather_evidence(investigation)
        attempt_id = f"resolution:{uuid.uuid4().hex}"
        if not evidence:
            attempt = ResolutionAttempt(
                attempt_id=attempt_id,
                question_text=question_text,
                concept=question_text[:120],
                uncertainty_id=uncertainty_id,
                uncertainty_source_type=investigation.source_type,
                uncertainty_source_module=investigation.source_module,
                uncertainty_source_ref=investigation.source_ref,
                uncertainty_turn_id=investigation.turn_id,
                uncertainty_source_cycle_id=investigation.source_cycle_id,
                execution_cycle_id=slow_cycle,
                outcome="no_evidence",
                slow_cycle=slow_cycle,
            )
        else:
            attempt = self._resolve_with_llm(investigation, evidence, slow_cycle)
            if attempt is None:
                attempt = ResolutionAttempt(
                    attempt_id=attempt_id,
                    question_text=question_text,
                    concept=question_text[:120],
                    uncertainty_id=uncertainty_id,
                    uncertainty_source_type=investigation.source_type,
                    uncertainty_source_module=investigation.source_module,
                    uncertainty_source_ref=investigation.source_ref,
                    uncertainty_turn_id=investigation.turn_id,
                    uncertainty_source_cycle_id=investigation.source_cycle_id,
                    execution_cycle_id=slow_cycle,
                    evidence_count=len(evidence),
                    evidence_refs=[str(item.get("reference") or "") for item in evidence],
                    outcome="analysis_unavailable",
                    failure_reason="resolver_returned_no_attempt",
                    slow_cycle=slow_cycle,
                )
            else:
                attempt.attempt_id = attempt_id
                attempt.uncertainty_id = uncertainty_id
                attempt.uncertainty_source_type = investigation.source_type
                attempt.uncertainty_source_module = investigation.source_module
                attempt.uncertainty_source_ref = investigation.source_ref
                attempt.uncertainty_turn_id = investigation.turn_id
                attempt.uncertainty_source_cycle_id = investigation.source_cycle_id
                attempt.execution_cycle_id = slow_cycle
                if attempt.outcome == "resolved":
                    attempt.outcome = "candidate_resolution"

        receipt = record_attempt(uncertainty_id, asdict(attempt))
        if receipt.get("recorded"):
            with self._lock:
                self._state.resolution_log.append(asdict(attempt))
                self._state.resolution_log = self._state.resolution_log[-MAX_RESOLUTION_LOG:]
            self._save()
        logger.info(
            "[ResolutionEngine] Workspace uncertainty investigation %s for %s: %s",
            receipt.get("status"), uncertainty_id, attempt.outcome,
        )
        return True

    # ── Evidence gathering ────────────────────────────────────────────────────

    def _gather_evidence(self, question: Any) -> List[Dict[str, Any]]:
        """
        Retrieve source-addressable candidates; textual mentions in broadcasts
        or reflection prose are not treated as evidence.
        """
        concept = str(getattr(question, "linked_concept", "") or "").strip()
        source_statement = str(
            getattr(question, "source_evidence", "") or ""
        ).strip()[:2000]
        query_parts = [
            str(getattr(question, "text", "") or concept).strip(),
            source_statement,
        ]
        query = "\n".join(part for part in query_parts if part)
        evidence: List[Dict[str, Any]] = []
        if not query:
            return evidence

        # Semantic relations are typed graph records with stable endpoint refs.
        try:
            ai  = getattr(self._o, "ai_system", None)
            sem = getattr(ai, "semantic_memory", None) if ai else None
            if sem and concept:
                relations = sem.get_related(concept, limit=5)
                for rel in relations:
                    if rel.weight > 0.20:
                        ref = (
                            "semantic_relation:"
                            f"{rel.source}:{getattr(rel, 'rel_type', 'related')}:{rel.target}"
                        )[:180]
                        evidence.append({
                            "source": "semantic_memory",
                            "reference": ref,
                            "content": (
                                f"'{rel.source}' relates to '{rel.target}' "
                                f"(weight={rel.weight:.2f})"
                            ),
                            "relevance": float(rel.weight),
                        })
        except Exception:
            pass

        # Episodic candidates come from the retrieval backend and retain stable IDs.
        try:
            ai = getattr(self._o, "ai_system", None)
            ms = getattr(ai, "memory_system", None) if ai else None
            if ms:
                retrieve = getattr(ms, "retrieve_memories_with_receipt", None)
                if callable(retrieve):
                    memories, retrieval_receipt = retrieve(query, limit=4)
                else:
                    memories = ms.retrieve_memories(query, limit=4)
                    retrieval_receipt = {"backend": "legacy_unreported"}
                backend = str((retrieval_receipt or {}).get("backend") or "unknown")
                for memory in memories:
                    content = str(memory.get("text") or memory.get("content") or "").strip()
                    memory_id = memory.get("id") or memory.get("faiss_id")
                    if not content or memory_id is None:
                        continue
                    try:
                        relevance = float(memory.get("relevance", 0.0))
                    except (TypeError, ValueError):
                        relevance = 0.0
                    evidence.append({
                        "source": f"memory:{backend}",
                        "reference": f"memory:{memory_id}"[:180],
                        "content": content[:500],
                        "relevance": relevance,
                    })
        except Exception:
            pass

        unique: Dict[str, Dict[str, Any]] = {}
        for item in evidence:
            ref = str(item.get("reference") or "")
            if ref:
                unique.setdefault(ref, item)
        return list(unique.values())[:8]

    # ── LLM resolution ────────────────────────────────────────────────────────

    def _resolve_with_llm(
        self,
        oq:         Any,
        evidence:   List[Dict[str, Any]],
        slow_cycle: int,
    ) -> Optional[ResolutionAttempt]:
        """Attempt to synthesise a conclusion from gathered evidence."""
        from core.llm_scheduler import llm_scheduler

        evidence_refs = [str(item.get("reference") or "") for item in evidence]
        evidence_text = "\n".join(
            f"  - ref={item.get('reference')} source={item.get('source')} "
            f"relevance={item.get('relevance')} content={item.get('content')}"
            for item in evidence
        )
        source_statement = str(
            getattr(oq, "source_evidence", "") or ""
        ).strip()[:2000]
        source_context = (
            "Original source statement (this defines the uncertainty; it is not "
            "evidence that any proposed answer is true):\n"
            f"{source_statement}\n\n"
            if source_statement else ""
        )

        prompt = (
            f"You are {get_persona_name()}'s resolution process, investigating an open question.\n\n"
            f"Open question: {oq.text}\n"
            f"Related concept: {oq.linked_concept}\n"
            f"{source_context}"
            f"Evidence gathered:\n{evidence_text}\n\n"
            f"Task: Based on this evidence, attempt a conclusion.\n"
            f"Be honest about confidence. Do not overclaim.\n"
            f"Resolve the actual uncertainty described in the source statement. If the "
            f"source/evidence does not contain the alternatives or facts needed to answer, "
            f"set resolution_status to insufficient, leave supporting refs empty, and explain "
            f"briefly what is missing. Do not mark an unanswerable question resolved.\n"
            f"Cite only exact references from the evidence list; if none supports the conclusion, cite [].\n"
            f"Respond ONLY with JSON:\n"
            f'{{"resolution_status": "resolved" or "insufficient", '
            f'"conclusion": "...", "confidence": 0.6, '
            f'"supporting_evidence_refs": ["one exact ref from the evidence list"]}}\n'
            f"Keep the conclusion to one short sentence and the complete JSON under 80 words.\n\n"
            f"Confidence guide: 0.7+ = well-supported, 0.4–0.7 = tentative, "
            f"<0.4 = insufficient evidence."
        )

        result = ""
        with llm_scheduler.sync_slot(
            priority    = 3,
            skip_if_busy= True,
            caller      = "resolution_engine",
        ) as acquired:
            if not acquired:
                return self._unavailable_attempt(oq, evidence, slow_cycle, "scheduler_busy")
            # This is background work, but it is causally derived from the
            # originating turn (when one exists). Preserve that relationship
            # and the slow-cycle operation across the provider boundary. The
            # audit logger records it as causal_parent_turn_id, never as the
            # foreground user response for that turn.
            from core.turn_execution_context import set_current_turn_id
            from managers.llm_manager import (
                current_llm_call_cycle_id,
                current_llm_call_execution_id,
                current_llm_call_operation,
                current_llm_call_origin,
                current_llm_call_role,
            )
            source_turn_id = str(
                getattr(oq, "turn_id", "")
                or getattr(oq, "uncertainty_turn_id", "")
                or ""
            )
            uncertainty_id = str(getattr(oq, "uncertainty_id", "") or "")
            operation = (
                "workspace_uncertainty_resolution"
                if uncertainty_id else "thought_stream_resolution"
            )
            context_tokens = (
                (current_llm_call_role, current_llm_call_role.set("background")),
                (current_llm_call_origin, current_llm_call_origin.set(
                    "cognition.resolution_engine._resolve_with_llm"
                )),
                (current_llm_call_execution_id, current_llm_call_execution_id.set(
                    uncertainty_id or f"resolution-cycle-{slow_cycle}"
                )),
                (current_llm_call_cycle_id, current_llm_call_cycle_id.set(
                    str(slow_cycle)
                )),
                (current_llm_call_operation, current_llm_call_operation.set(operation)),
            )
            turn_token = set_current_turn_id(source_turn_id)
            try:
                messages = [{"role": "user", "content": prompt}]
                # The production CognitiveOrganism exposes EnhancedAISystem,
                # whose get_response() accepts a user-input string. Its `llm`
                # adapter is the message-based provider contract used by
                # structured/internal cognition. Calling the outer method
                # with `messages=` raises TypeError before any LLM call.
                llm_adapter = getattr(self._ai, "llm", None)
                llm_get_response = getattr(llm_adapter, "get_response", None)
                if callable(llm_get_response):
                    result = llm_get_response(
                        messages=messages,
                        max_tokens=MAX_TOKENS,
                        temperature=0.55,
                        _audit_origin="cognition.resolution_engine._resolve_with_llm",
                        _audit_execution_id=(
                            uncertainty_id or f"resolution-cycle-{slow_cycle}"
                        ),
                        _audit_cycle_id=str(slow_cycle),
                        _audit_operation=operation,
                    ) or ""
                else:
                    # Preserve compatibility with legacy adapters that expose
                    # only the message-based outer contract.
                    result = self._ai.get_response(
                        messages=messages,
                        max_tokens=MAX_TOKENS,
                        temperature=0.55,
                    ) or ""
            except Exception as e:
                logger.debug(f"[ResolutionEngine] LLM failed: {e}")
                return self._unavailable_attempt(
                    oq, evidence, slow_cycle, f"llm_error:{type(e).__name__}"
                )
            finally:
                from core.turn_execution_context import current_turn_id
                current_turn_id.reset(turn_token)
                for context_var, token in reversed(context_tokens):
                    context_var.reset(token)

        if not str(result or "").strip():
            return self._unavailable_attempt(oq, evidence, slow_cycle, "empty_response")

        try:
            import re, json as _json
            clean = re.sub(r"```json|```", "", result).strip()
            data  = _json.loads(clean)
            resolution_status = str(data.get("resolution_status") or "").strip().lower()
            if resolution_status not in {"resolved", "insufficient"}:
                return self._unavailable_attempt(
                    oq, evidence, slow_cycle, "invalid_resolution_status"
                )
            conclusion = data.get("conclusion", "")
            confidence = float(data.get("confidence", 0.0))
            cited_refs = data.get("supporting_evidence_refs", [])
            if not isinstance(cited_refs, list):
                cited_refs = []
            outcome, supporting_refs = _validated_resolution_outcome(
                confidence, cited_refs, evidence_refs, resolution_status,
            )

            return ResolutionAttempt(
                attempt_id=f"resolution:{uuid.uuid4().hex}",
                question_text  = oq.text,
                concept        = oq.linked_concept,
                evidence_count = len(evidence),
                evidence_refs = evidence_refs,
                supporting_evidence_refs = supporting_refs,
                conclusion     = conclusion[:200],
                confidence     = round(confidence, 3),
                outcome        = outcome,
                slow_cycle     = slow_cycle,
                execution_cycle_id = slow_cycle,
            )
        except Exception as e:
            logger.debug(f"[ResolutionEngine] parse failed: {e}")
            return self._unavailable_attempt(
                oq, evidence, slow_cycle, f"invalid_response:{type(e).__name__}"
            )

    @staticmethod
    def _unavailable_attempt(
        oq: Any, evidence: List[Dict[str, Any]], slow_cycle: int, reason: str,
    ) -> ResolutionAttempt:
        """Return an auditable non-result instead of dropping the attempt."""
        return ResolutionAttempt(
            attempt_id=f"resolution:{uuid.uuid4().hex}",
            question_text=str(getattr(oq, "text", "") or ""),
            concept=str(getattr(oq, "linked_concept", "") or ""),
            evidence_count=len(evidence),
            evidence_refs=[str(item.get("reference") or "") for item in evidence
                           if item.get("reference")],
            outcome="analysis_unavailable",
            failure_reason=str(reason or "unknown")[:80],
            slow_cycle=slow_cycle,
            execution_cycle_id=slow_cycle,
        )

    # ── Apply outcome ─────────────────────────────────────────────────────────

    def _apply_outcome(
        self,
        attempt: ResolutionAttempt,
        oq:      Any,
        ts:      Any,
    ) -> None:
        """Apply the resolution outcome to the open question and stores."""
        if attempt.outcome == "resolved":
            self._archive_resolved(attempt, oq, ts)
            with self._lock:
                self._state.total_resolved += 1

        elif attempt.outcome == "tentative":
            # Lower activation, mark partial resolution
            oq.activation   = max(0.2, oq.activation * 0.55)
            oq.uncertainty  = max(0.15, oq.uncertainty * 0.60)
            oq.revisit_bias = max(0.10, oq.revisit_bias * 0.70)
            with self._lock:
                self._state.total_tentative += 1
            # Store tentative conclusion to workspace
            try:
                ws = getattr(self._o, "workspace", None)
                if ws:
                    ws.broadcast(
                        source   = "resolution_engine.tentative",
                        content  = (
                            f"[Tentative resolution — {oq.linked_concept}] "
                            f"{attempt.conclusion} (confidence={attempt.confidence:.0%})"
                        ),
                        priority = 0.44,
                    )
            except Exception:
                pass
            logger.info(
                f"[ResolutionEngine] Tentative: '{oq.linked_concept}' "
                f"(conf={attempt.confidence:.0%})"
            )

        else:   # insufficient — persist unchanged
            logger.debug(
                f"[ResolutionEngine] Insufficient evidence for "
                f"'{oq.linked_concept}' (conf={attempt.confidence:.0%})"
            )

    def _archive_resolved(
        self,
        attempt: ResolutionAttempt,
        oq:      Any,
        ts:      Any,
    ) -> None:
        """Fully resolve and archive a question."""
        # Remove from open questions
        try:
            if ts and oq in getattr(ts, "_open_questions", []):
                ts._open_questions.remove(oq)
        except Exception:
            pass

        # Store conclusion to NarrativeIdentity
        try:
            ni = getattr(self._o, "narrative_identity", None)
            if ni and hasattr(ni, "record_chapter"):
                ni.record_chapter(
                    title       = f"Resolved: {oq.linked_concept}",
                    description = attempt.conclusion,
                    emotion     = "satisfaction",
                    significance= min(0.80, attempt.confidence),
                )
        except Exception:
            pass

        # Store to FAISS memory
        try:
            ai = getattr(self._o, "ai_system", None)
            ms = getattr(ai, "memory_system", None) if ai else None
            if ms:
                ms.add_memory(
                    f"[Resolved] {oq.text}: {attempt.conclusion}",
                    0.88, "principle", "Positive", "Low",
                    memory_tier="cognitive"
                )
        except Exception:
            pass

        # Broadcast resolution
        try:
            ws = getattr(self._o, "workspace", None)
            if ws:
                ws.broadcast(
                    source   = "resolution_engine.resolved",
                    content  = (
                        f"[Question resolved — {oq.linked_concept}] "
                        f"{attempt.conclusion}"
                    ),
                    priority = 0.60,
                )
        except Exception:
            pass

        logger.info(
            f"[ResolutionEngine] ✅ Resolved: '{oq.linked_concept}' "
            f"after {oq.evidence_count} evidence hits "
            f"(conf={attempt.confidence:.0%})"
        )

    def _archive_unresolvable(
        self,
        oq: Any,
        ts: Any,
        slow_cycle: int,
    ) -> None:
        """Archive a question that has exceeded max age with no evidence."""
        try:
            if ts and oq in getattr(ts, "_open_questions", []):
                ts._open_questions.remove(oq)
        except Exception:
            pass

        with self._lock:
            self._state.total_unresolvable += 1
            self._state.resolution_log.append(asdict(ResolutionAttempt(
                question_text  = oq.text,
                concept        = oq.linked_concept,
                evidence_count = oq.evidence_count,
                conclusion     = "Unresolvable — archived after max age with no evidence",
                confidence     = 0.0,
                outcome        = "unresolvable",
                slow_cycle     = slow_cycle,
            )))

        logger.info(
            f"[ResolutionEngine] 🗂  Unresolvable: '{oq.linked_concept}' "
            f"(age={( time.time()-oq.created_at)/86400:.1f}d, "
            f"evidence={oq.evidence_count})"
        )

    # ── Persistence ───────────────────────────────────────────────────────────

    def _load(self) -> None:
        try:
            if self._path.exists():
                with open(self._path) as f:
                    data = json.load(f)
                self._state = ResolutionState(
                    resolution_log      = data.get("resolution_log",      []),
                    total_resolved      = data.get("total_resolved",      0),
                    total_tentative     = data.get("total_tentative",     0),
                    total_unresolvable  = data.get("total_unresolvable",  0),
                )
        except Exception as e:
            logger.warning(f"[ResolutionEngine] Load failed: {e}")

    def _save(self) -> None:
        try:
            with self._lock:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self._path.with_suffix(".tmp")
                with open(tmp, "w") as f:
                    json.dump(asdict(self._state), f, indent=2)
                import os; os.replace(tmp, self._path)
        except Exception as e:
            logger.warning(f"[ResolutionEngine] Save failed: {e}")
