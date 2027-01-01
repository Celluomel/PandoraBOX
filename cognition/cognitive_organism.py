"""
Cognitive Organism
==================
The central integration layer that transforms LuminaCore from a sophisticated
prompt-composer into a self-regulating cognitive organism.

This module wraps the existing LuminaCore instance and adds:
  - CognitiveEnergy        → energy-modulated reasoning depth
  - AttentionSystem        → directed focus allocation
  - CuriosityEngine        → intellectual interest tracking
  - TensionEngine          → internal pressure computation
  - GoalEcology            → competing drive management
  - Arbitration            → drive selection before LLM call
  - Homeostasis            → psychological equilibrium monitoring
  - MetaCognition          → self-observation and quality evaluation
  - InternalThoughtLoop    → background cognition between interactions

v35 — Sentience Enhancement Layer (Flux self-improvement directives):
  - EthicalReasoningEngine   → living moral framework, dilemma navigation
  - ActiveEmpathy            → proactive caring, relational investment
  - CreativeDivergenceEngine → non-obvious angles, analogical mapping
  - CommunicationCalibrator  → clarity/concision self-monitoring
  - ExperientialLearningEngine → schema-based experiential growth
  - SocietalAwarenessEngine  → broader AI-in-society perspective

Integration model:
  CognitiveOrganism sits BETWEEN the application layer (app.py / managers)
  and LuminaCore. The application calls organism.respond() instead of
  calling ai_system.respond() directly.

  Every interaction runs through this pipeline:
    1. pre_interaction()   — regen energy, pop background thoughts
    2. update_cycle()      — compute tensions, update ecology, attention
    3. arbitrate()         — select dominant drive + reasoning style
    4. augment_prompt()    — inject all cognitive context into system prompt
    5. LuminaCore.respond()
    6. post_interaction()  — evaluate, update conditioning, homeostasis

Usage
-----
# In app.py or the relevant manager, replace:
#   response = ai_system.respond(user_input, ...)
# With:
#   response = organism.respond(user_input, ...)

from cognition.cognitive_organism import CognitiveOrganism

organism = CognitiveOrganism(ai_system)
organism.start()   # launches background loop

response = organism.respond(user_input, user_id="alice")
"""

import logging
import hashlib
import json
import copy
import math
import threading
import time
from pathlib import Path
from typing import Optional, Any, Dict

from physiology.cognitive_energy import CognitiveEnergy
from cognition.attention_system import AttentionSystem
from cognition.curiosity_engine import CuriosityEngine
from cognition.tension_engine import TensionEngine
from cognition.arbitration import Arbitration
from cognition.meta_cognition import MetaCognition
from goals.goal_ecology import GoalEcology
from psychology.homeostasis import Homeostasis
from core.internal_loop import InternalThoughtLoop

# ── Autonomous architecture modules (v2) ─────────────────────────────────────
from cognition.global_workspace   import GlobalWorkspace
from cognition.self_model         import SelfModel
from cognition.attractor_system   import CognitiveAttractorSystem
from cognition.priority_engine    import PriorityEngine

# ── Cognitive organism v3 — DeepSeek recommended additions ────────────────────
from cognition.thought_stream     import ThoughtStream
from cognition.memory_intrusion   import MemoryIntrusionSystem
from cognition.world_model        import WorldModel
from cognition.cognitive_validator import CognitiveValidator, CognitiveArchitectureMonitor
from core.cognitive_event_bus    import CognitiveEventBus, wire_cognitive_bus
from cognition.predictive_mind    import PredictiveMind
from cognition.narrative_identity import NarrativeIdentity
from cognition.pressure_system    import PressureSystem
from core.llm_scheduler          import llm_scheduler
from core.sleep_cycle            import SleepCycleManager
from cognition.semantic_memory     import SemanticMemory
from cognition.semantic_extractor  import SemanticExtractor
from cognition.aspirational_self   import AspirationalSelf


# ── Consciousness-level binding layer (v34) ───────────────────────────────────
from cognition.phenomenal_binder      import PhenomenalBinder
from cognition.metacognitive_interrupt import MetacognitiveInterrupt
from cognition.temporal_weave         import TemporalWeave

# ── Sentience enhancement layer (v35) — Flux self-improvement directives ──────
from cognition.ethical_reasoning_engine  import EthicalReasoningEngine
from cognition.active_empathy            import ActiveEmpathy
from cognition.creative_divergence       import CreativeDivergenceEngine
from cognition.communication_calibrator  import CommunicationCalibrator
from cognition.experiential_learning     import ExperientialLearningEngine
from cognition.societal_awareness        import SocietalAwarenessEngine

# ── Unified self-model moment (v36) — persistent identity frame ───────────────
from cognition.self_model_moment    import SelfModelMomentManager

# ── Causal self-model influence (v37) — self as upstream force ────────────────
from cognition.self_model_influence import SelfModelInfluence

# ── Self revision engine (v38) — prediction error reshapes the self ───────────
from cognition.self_revision_engine import SelfRevisionEngine
from cognition.self_correction_engine import SelfCorrectionEngine
from cognition.identity_grounding import IdentityGrounding

# ── v46: Human-depth features ─────────────────────────────────────────────────
from cognition.skill_registry    import SkillRegistry
from cognition.emotional_memory  import EmotionalMemorySystem
from cognition.preference_engine import PreferenceEngine
logger = logging.getLogger(__name__)


def _safe_profile_count(value: Any) -> int:
    """Normalize profile counters for audit receipts without trusting source types."""
    try:
        count = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(0, min(1_000_000, count))


def _global_workspace_uncertainty_fragment(workspace_state: Any) -> str:
    """Render all open uncertainty origins as a compact shared synthesis."""
    if workspace_state is None:
        return ""
    if isinstance(workspace_state, dict):
        if "uncertainty_sources" not in workspace_state:
            return ""
        sources = workspace_state.get("uncertainty_sources") or []
    else:
        if not hasattr(workspace_state, "uncertainty_sources"):
            return ""
        sources = getattr(workspace_state, "uncertainty_sources", None) or []
    open_sources = [
        item for item in sources
        if isinstance(item, dict) and item.get("status", "open") == "open"
    ]
    if not open_sources:
        return (
            "[Open uncertainty synthesis] 0 independent uncertainty source records "
            "are currently open in the Global Workspace. This means none are "
            "recorded there now; do not invent an internal source. "
            "For questions about the current Global Workspace, answer from this "
            "snapshot and state that no open source is registered; do not replace "
            "it with chat history, profile, goals, or inferred internal state."
        )

    grouped_sources: dict[tuple[str, str], dict[str, list[str]]] = {}
    rendered: list[str] = []
    peak_salience = 0.0
    for item in open_sources:
        source = str(item.get("source_type") or "unspecified")[:64]
        module = str(item.get("source_module") or "unknown")[:48]
        try:
            peak_salience = max(peak_salience, min(1.0, max(0.0, float(item.get("salience", 0.0)))))
        except (TypeError, ValueError):
            pass
        issue = str(item.get("question") or "")[:140]
        source_ref = str(item.get("source_ref") or item.get("uncertainty_id") or "")[:64]
        group_key = (source, module)
        questions = grouped_sources.setdefault(group_key, {})
        refs = questions.setdefault(issue, [])
        if source_ref and source_ref not in refs:
            refs.append(source_ref)
    question_group_count = sum(len(questions) for questions in grouped_sources.values())
    for (source, module), questions in grouped_sources.items():
        record_count = sum(max(1, len(refs)) for refs in questions.values())
        question_prefix = _common_workspace_text_prefix(list(questions))
        compact_questions = len(questions) > 1 and len(question_prefix) >= 16
        rendered.append(
            f"- {source}/{module}×{record_count}:"
            + (
                f" shared question prefix={json.dumps(question_prefix, ensure_ascii=False)}"
                if compact_questions else ""
            )
        )
        for issue, refs in questions.items():
            lineage = _compress_workspace_source_refs(refs)
            question = issue[len(question_prefix):] if compact_questions else issue
            rendered.append(f"  {question} [{lineage}]")
    detailed_fragment = (
        f"[Open Workspace uncertainty: {len(open_sources)} records, "
        f"{question_group_count} questions, {len(grouped_sources)} origins; "
        "preserve refs and keep all sources open.]\n"
        "Sources: " + " | ".join(rendered)
    )
    # Keep exact refs in the prompt when they fit. With repeated internal
    # records, refs can crowd out the entire shared summary under the hard
    # epistemic-context cap. The canonical Workspace and its turn receipt keep
    # every ref; the compact prompt view retains every origin, count and
    # distinct question while explicitly keeping each record open.
    try:
        from cognition.prompt_context_budget import CATEGORY_BUDGETS, CHARS_PER_TOKEN
        category_cap = CATEGORY_BUDGETS.get("epistemic_context", (240, 1))[0]
        max_chars = max(0, int(category_cap * CHARS_PER_TOKEN) - 24)
    except Exception:
        max_chars = 936
    if len(detailed_fragment) <= max_chars:
        base_fragment = detailed_fragment
    else:
        base_fragment = ""

    if not base_fragment:
        compact_origins: list[str] = []
        for (source, module), questions in grouped_sources.items():
            record_count = sum(max(1, len(refs)) for refs in questions.values())
            question_values = list(questions)
            question_prefix = _common_workspace_text_prefix(question_values)
            if len(question_values) > 1 and len(question_prefix) >= 16:
                question_values = [question[len(question_prefix):] for question in question_values]
                question_text = (
                    f"shared prefix {json.dumps(question_prefix, ensure_ascii=False)}; "
                    + " / ".join(json.dumps(question, ensure_ascii=False) for question in question_values)
                )
            else:
                question_text = " / ".join(
                    json.dumps(question, ensure_ascii=False) for question in question_values
                )
            compact_origins.append(
                f"- {source}/{module}×{record_count}; questions: {question_text}"
            )
        compact_fragment = (
            f"[Open Workspace uncertainty: {len(open_sources)} independent records, "
            f"{question_group_count} questions, {len(grouped_sources)} origins; "
            "all remain open. Exact refs remain in the canonical ledger and turn receipt.]\n"
            "Origins: " + " | ".join(compact_origins)
        )
        if len(compact_fragment) <= max_chars:
            base_fragment = compact_fragment

    if not base_fragment:
        # When even distinct question text cannot fit, preserve every origin and
        # record count in the prompt. Questions and exact refs remain recoverable
        # from the canonical ledger; no record is resolved or discarded.
        origin_counts = _compact_workspace_origin_counts(grouped_sources)
        base_fragment = (
            f"[Open uncertainty {len(open_sources)} records/{question_group_count} questions/"
            f"{len(grouped_sources)} origins; all open; question text and refs in canonical ledger.]\n"
            "Origins: " + origin_counts
        )

    # Investigation results are durable, source-scoped records. Project the
    # newest distinct-source receipts into the same bounded context so later
    # cognition can consume them. They remain explicitly unverified candidates;
    # the originating uncertainty is never closed by this projection.
    investigation_fragment = _workspace_uncertainty_investigation_fragment(
        open_sources, max_chars=max(0, max_chars - len(base_fragment) - 1),
    )
    if investigation_fragment:
        return base_fragment + "\n" + investigation_fragment

    # If the detailed source summary consumed the budget, trade question detail
    # for the source-count map to leave room for a recent investigation receipt.
    compact_counts = (
        f"[Open uncertainty {len(open_sources)} records/{question_group_count} questions/"
        f"{len(grouped_sources)} origins; all open; exact lineage stays in the ledger.]\n"
        "Origins: " + _compact_workspace_origin_counts(grouped_sources)
    )
    investigation_fragment = _workspace_uncertainty_investigation_fragment(
        open_sources, max_chars=max(0, max_chars - len(compact_counts) - 1),
    )
    if investigation_fragment:
        return compact_counts + "\n" + investigation_fragment
    return base_fragment


def _workspace_uncertainty_investigation_fragment(
    open_sources: list[dict[str, Any]], *, max_chars: int,
) -> str:
    """Render recent per-source investigation receipts without implying resolution."""
    if max_chars < 110:
        return ""
    latest_by_source: dict[str, tuple[float, int, dict[str, Any], dict[str, Any]]] = {}
    for source in open_sources:
        source_id = str(source.get("uncertainty_id") or "").strip()
        if not source_id:
            continue
        attempts = source.get("investigation_attempts") or []
        if not isinstance(attempts, list):
            continue
        for attempt_index, attempt in enumerate(attempts):
            if not isinstance(attempt, dict) or not str(attempt.get("attempt_id") or "").strip():
                continue
            try:
                timestamp = float(attempt.get("timestamp") or 0.0)
            except (TypeError, ValueError, OverflowError):
                timestamp = 0.0
            previous = latest_by_source.get(source_id)
            if previous is None or (timestamp, attempt_index) > (previous[0], previous[1]):
                latest_by_source[source_id] = (timestamp, attempt_index, source, attempt)
    if not latest_by_source:
        return ""

    ranked = sorted(
        latest_by_source.values(),
        key=lambda item: (-item[0], -item[1], str(item[2].get("uncertainty_id") or "")),
    )
    header = "[Latest Workspace investigations; candidate only, source remains open]"
    lines: list[str] = []
    for _, _, source, attempt in ranked[:2]:
        source_id = str(source.get("uncertainty_id") or "")[:44]
        attempt_id = str(attempt.get("attempt_id") or "")[:44]
        outcome = str(attempt.get("outcome") or "unavailable")[:28]
        question = " ".join(str(source.get("question") or "").split())[:64]
        conclusion = " ".join(str(attempt.get("conclusion") or "").split())[:72]
        refs = attempt.get("supporting_evidence_refs") or []
        if not isinstance(refs, list):
            refs = []
        refs_text = ",".join(str(ref)[:32] for ref in refs[:2] if ref) or "none"
        failure = str(attempt.get("failure_reason") or "")[:32]
        parts = [f"- source={source_id}; attempt={attempt_id}; outcome={outcome}"]
        if question:
            parts.append(f"question={json.dumps(question, ensure_ascii=False)}")
        if conclusion:
            parts.append(f"candidate={json.dumps(conclusion, ensure_ascii=False)}")
        if outcome == "analysis_unavailable" and failure:
            parts.append(f"reason={failure}")
        parts.append(f"support_refs={refs_text}")
        line = "; ".join(parts)
        candidate = "\n".join([header, *lines, line])
        if len(candidate) > max_chars:
            continue
        lines.append(line)
    return "\n".join([header, *lines]) if lines else ""


def _compress_workspace_source_refs(refs: list[str]) -> str:
    """Serialize references compactly without losing their exact values."""
    unique = list(dict.fromkeys(str(ref) for ref in refs if str(ref)))
    if not unique:
        return "refs=unavailable"
    if len(unique) > 1:
        prefix = unique[0]
        for ref in unique[1:]:
            while prefix and not ref.startswith(prefix):
                prefix = prefix[:-1]
        suffixes = [ref[len(prefix):] for ref in unique]
        if len(prefix) >= 8 and all(suffixes) and len(set(suffixes)) == len(suffixes):
            return f"refs={prefix}{{{','.join(suffixes)}}}"
    return f"refs={','.join(unique)}"


def _common_workspace_text_prefix(values: list[str]) -> str:
    """Return an exact shared prefix so repeated source questions can be encoded losslessly."""
    if len(values) < 2:
        return ""
    prefix = values[0]
    for value in values[1:]:
        while prefix and not value.startswith(prefix):
            prefix = prefix[:-1]
        if not prefix:
            break
    return prefix


def _compact_workspace_origin_counts(
    grouped_sources: dict[tuple[str, str], dict[str, list[str]]],
) -> str:
    """Encode every uncertainty origin once, factoring repeated module/prefix labels."""
    by_module: dict[str, list[tuple[str, int]]] = {}
    for (source_type, module), questions in grouped_sources.items():
        count = sum(max(1, len(refs)) for refs in questions.values())
        by_module.setdefault(module, []).append((source_type, count))

    rendered_modules: list[str] = []
    for module, entries in sorted(by_module.items()):
        entries.sort(key=lambda item: item[0])
        labels = [source for source, _ in entries]
        prefix = _common_workspace_text_prefix(labels)
        if len(entries) > 1 and len(prefix) >= 8:
            source_list = prefix + "{" + ",".join(
                f"{source[len(prefix):]}×{count}" for source, count in entries
            ) + "}"
        else:
            source_list = ",".join(
                f"{source}×{count}" for source, count in entries
            )
        rendered_modules.append(f"{module}:{source_list}")
    return ";".join(rendered_modules)


def _workspace_value_glance(value: Any, *, depth: int = 0) -> str:
    """Give the prompt a bounded, language-neutral structural view of a value."""
    if value is None or isinstance(value, (bool, int)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, float):
        return str(value) if math.isfinite(value) else "nonfinite-number"
    if isinstance(value, str):
        compact = " ".join(value.split())
        if len(compact) > 84:
            compact = compact[:80].rstrip() + "…"
        return json.dumps(compact, ensure_ascii=False, separators=(",", ":"))
    if isinstance(value, dict):
        if depth >= 1:
            return f"object[{len(value)} fields]"
        parts = [
            f"{str(key)[:48]}={_workspace_value_glance(item, depth=depth + 1)}"
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))[:3]
        ]
        if len(value) > len(parts):
            parts.append(f"+{len(value) - len(parts)} fields")
        return "{" + ",".join(parts) + "}"
    if isinstance(value, (list, tuple, set)):
        items = list(value)
        if not items:
            return "list[0]"
        samples = ",".join(
            _workspace_value_glance(item, depth=depth + 1)
            for item in items[:2]
        )
        suffix = f",+{len(items) - 2}" if len(items) > 2 else ""
        return f"list[{len(items)};{samples}{suffix}]"
    return f"{type(value).__name__}"


WORKSPACE_PROMPT_CONTEXT_MAX_AGE_SECONDS = 300.0


def _workspace_prompt_context_projection(
    workspace_state: Any, *, now: float | None = None,
    max_age_seconds: float = WORKSPACE_PROMPT_CONTEXT_MAX_AGE_SECONDS,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Keep only independently timestamped, fresh source fields for chat."""
    source_map = getattr(workspace_state, "context_by_source", None)
    provenance_map = getattr(
        workspace_state, "context_field_provenance_by_source", None,
    )
    if isinstance(workspace_state, dict):
        source_map = workspace_state.get("context_by_source", source_map)
        provenance_map = workspace_state.get(
            "context_field_provenance_by_source", provenance_map,
        )
    if not isinstance(source_map, dict):
        return {}, []
    if not isinstance(provenance_map, dict):
        provenance_map = {}
    current_time = float(time.time() if now is None else now)
    max_age = max(0.0, float(max_age_seconds))
    fresh: dict[str, dict[str, Any]] = {}
    suppressed: list[dict[str, Any]] = []
    for source, fields in sorted(source_map.items(), key=lambda pair: str(pair[0])):
        if not isinstance(fields, dict):
            continue
        source_name = str(source)[:120]
        source_times = provenance_map.get(source) or provenance_map.get(source_name) or {}
        source_times = source_times if isinstance(source_times, dict) else {}
        for field_name, value in sorted(fields.items(), key=lambda pair: str(pair[0])):
            field = str(field_name)[:120]
            reason = "fresh"
            age_seconds = None
            try:
                updated_at = float(source_times.get(field_name))
                age_seconds = current_time - updated_at
                if not math.isfinite(updated_at) or age_seconds < -0.01:
                    reason = "invalid_timestamp"
                elif age_seconds > max_age:
                    reason = "stale"
                else:
                    # Workspace timestamps are rounded to milliseconds. A
                    # just-written value can therefore appear a fraction of
                    # a millisecond in the future on immediate readback.
                    age_seconds = max(0.0, age_seconds)
            except (TypeError, ValueError, OverflowError):
                reason = "missing_timestamp"
            if reason == "fresh":
                fresh.setdefault(source_name, {})[field] = value
            else:
                suppressed.append({
                    "source": source_name,
                    "field": field,
                    "reason": reason,
                    "age_seconds": (
                        round(age_seconds, 3) if age_seconds is not None
                        and math.isfinite(age_seconds) else None
                    ),
                })
    return fresh, suppressed


def _workspace_context_payload(
    context_by_source: dict[str, Any], *, include_values: bool,
) -> str:
    """Render all source and top-level field names without copying raw payloads."""
    rows: list[dict[str, Any]] = []
    for source, fields in sorted(context_by_source.items(), key=lambda pair: str(pair[0])):
        if not isinstance(fields, dict):
            continue
        rendered_fields: dict[str, str] = {}
        for field_name, value in sorted(fields.items(), key=lambda pair: str(pair[0])):
            if include_values:
                rendered_fields[str(field_name)] = _workspace_value_glance(value)
            else:
                rendered_fields[str(field_name)] = (
                    f"{type(value).__name__}[{len(value)}]"
                    if isinstance(value, (dict, list, tuple, set))
                    else type(value).__name__
                )
        rows.append({"source": str(source), "fields": rendered_fields})
    return json.dumps(rows, ensure_ascii=False, separators=(",", ":")) if rows else ""


def _global_workspace_prompt_fragment(
    workspace_state: Any, *, published_focus: str | None = None,
    include_uncertainties: bool = True,
    include_focus: bool = True,
    context_by_source: dict[str, Any] | None = None,
) -> str:
    """Render the current Global Workspace focus and supporting context.

    The selected focus is meaningful on its own. Requiring hypotheses or an
    executive policy here silently dropped a valid winner from chat prompts.
    """
    if workspace_state is None:
        return ""
    hypotheses = (getattr(workspace_state, "active_hypotheses", None) or []) if include_focus else []
    policy = (getattr(workspace_state, "executive_policy", None) or {}) if include_focus else {}
    if context_by_source is None:
        context_by_source = getattr(workspace_state, "context_by_source", None) or {}
    uncertainty_fragment = (
        _global_workspace_uncertainty_fragment(workspace_state)
        if include_uncertainties else ""
    )
    # The post-arbitration winner on the organism is the canonical published
    # focus. The shared WorkspaceState snapshot can lag that publication.
    focus = (published_focus or getattr(workspace_state, "focus", None)) if include_focus else None
    if not (hypotheses or policy or focus or uncertainty_fragment or context_by_source):
        return ""

    fragment = (
        f"[Global workspace] focus: {focus or 'unset'}"
        if include_focus else "[Global workspace]"
    )
    if uncertainty_fragment:
        fragment += "\n" + uncertainty_fragment
    context_payload = (
        _workspace_context_payload(context_by_source, include_values=True)
        if isinstance(context_by_source, dict) and context_by_source else ""
    )
    context_marker = (
        "[Workspace contributions by source; preserve distinct origins; "
        "values are bounded structural summaries] "
    )
    if context_payload:
        fragment += "\n" + context_marker + context_payload
    alternatives = ", ".join(
        item.get("label", item.get("name", "?"))
        for item in hypotheses[1:3]
        if isinstance(item, dict)
    )
    if alternatives:
        fragment += f" | alternative hypotheses: {alternatives}"
    policy_bits = ", ".join(
        f"{key}{'+' if value >= 0 else ''}{value:.2f}"
        for key, value in policy.items()
        if isinstance(value, (int, float)) and abs(value) > 0.05
    )
    if policy_bits:
        fragment += f" | executive policy: {policy_bits}"

    hint_fragment = ""
    try:
        winner = hypotheses[0] if hypotheses else None
        hint = (winner or {}).get("prompt_hint") if isinstance(winner, dict) else None
        winner_name = ((winner or {}).get("name") or (winner or {}).get("label")) if isinstance(winner, dict) else None
        if hint and winner_name == focus:
            hint_fragment = f"\n[What this means right now] {hint}"
            fragment += hint_fragment
    except Exception:
        pass

    # PromptContextBudget drops an entry atomically when it exceeds its
    # category or total cap. Raw source payloads used to reach tens of
    # thousands of estimated tokens, which meant the entire Workspace entry
    # disappeared. Compact the values while preserving every source and field
    # name, then fall back to value types/counts if needed.
    try:
        from cognition.prompt_context_budget import CATEGORY_BUDGETS, CHARS_PER_TOKEN
        workspace_cap = CATEGORY_BUDGETS.get("global_workspace_context", (220, 4))[0]
        max_chars = max(220, int(workspace_cap * CHARS_PER_TOKEN) - 24)
    except Exception:
        max_chars = 576
    if len(fragment) > max_chars and context_payload:
        compact_payload = _workspace_context_payload(context_by_source, include_values=False)
        uncertainty_prefix = f"\n{uncertainty_fragment}" if uncertainty_fragment else ""
        fragment = (
            f"[Global workspace] focus: {focus or 'unset'}"
            if include_focus else "[Global workspace]"
        ) + (
            f"{uncertainty_prefix}\n{context_marker}{compact_payload}"
        )
        if len(fragment) > max_chars:
            # Keep source and field names intact; discard lower-priority
            # hypotheses/policy text before making the shared projection opaque.
            field_inventory = ";".join(
                f"{str(source)}:{{{','.join(str(key) for key in sorted(fields, key=str))}}}"
                for source, fields in sorted(context_by_source.items(), key=lambda pair: str(pair[0]))
                if isinstance(fields, dict)
            )
            fragment = (
                f"[Global workspace] focus: {focus or 'unset'}"
                if include_focus else "[Global workspace]"
            ) + (
                f"{uncertainty_prefix}\n{context_marker}{field_inventory}"
            )
        if hint_fragment and len(fragment) + len(hint_fragment) <= max_chars:
            fragment += hint_fragment
    return fragment


def _workspace_context_contribution_receipt(
    context_by_source: Any, prompt_text: str, selection: dict[str, Any],
    expected_fragment: str = "",
    suppressed_fields: Any = None,
) -> dict[str, Any]:
    """Attribute prompt inclusion to the exact source-scoped snapshot used."""
    source_map = context_by_source if isinstance(context_by_source, dict) else {}
    names = sorted(
        str(source)[:120] for source, fields in source_map.items()
        if isinstance(fields, dict) and fields
    )
    field_map = {
        str(source)[:120]: sorted(str(key)[:120] for key in fields)
        for source, fields in source_map.items()
        if isinstance(fields, dict) and fields
    }
    text = str(prompt_text or "")
    marker_present = "[Workspace contributions by source; preserve distinct origins;" in text
    exact_fragment_present = bool(expected_fragment and expected_fragment in text)
    fields_present = all(
        str(field) in text
        for fields in field_map.values() for field in fields
    )
    included = bool(
        selection.get("selected") and marker_present
        and all(name in text for name in names)
        and fields_present
        and (exact_fragment_present if expected_fragment else True)
    )
    suppressed = [
        {
            "source": str(item.get("source") or "")[:120],
            "field": str(item.get("field") or "")[:120],
            "reason": str(item.get("reason") or "")[:40],
            "age_seconds": item.get("age_seconds"),
        }
        for item in (suppressed_fields or [])
        if isinstance(item, dict)
    ][:80]
    return {
        "stage": "global_workspace_context_contributions",
        "status": (
            "injected" if included else
            "omitted_by_prompt_budget" if names else
            "suppressed_stale_or_unattributed" if suppressed else "empty"
        ),
        "context_source_count": len(names),
        "context_source_names": names,
        "context_source_fields": field_map,
        "context_contributions_included": included,
        "context_fields_included": bool(included and fields_present),
        "context_fields_suppressed": suppressed,
        "context_projection_fingerprint": (
            hashlib.sha256(expected_fragment.encode("utf-8", errors="replace")).hexdigest()
            if expected_fragment else ""
        ),
        "budget_reason": selection.get("reason"),
        "budget_tokens": _safe_profile_count(selection.get("tokens")),
    }


def _workspace_state_for_prompt(
    organism: Any, *, include_uncertainties: bool = True,
    timing: dict[str, float | int] | None = None,
) -> Any:
    """Prefer the current shared state; the slow-cycle snapshot may lag writers."""
    workspace = getattr(organism, "workspace", None)
    get_prompt_snapshot = getattr(workspace, "get_prompt_snapshot", None)
    if callable(get_prompt_snapshot):
        try:
            current, snapshot_timing = get_prompt_snapshot(
                include_uncertainties=include_uncertainties,
            )
            if timing is not None and isinstance(snapshot_timing, dict):
                timing.update(snapshot_timing)
            if current is not None:
                return current
        except Exception:
            pass
    get_state = getattr(workspace, "get_state", None)
    if callable(get_state):
        try:
            current = get_state()
            if current is not None:
                return current
        except Exception:
            pass
    return getattr(organism, "_v32_workspace_state", None)


def _workspace_focus_prompt_freshness(
    organism: Any, workspace_state: Any = None,
) -> tuple[bool, str, int | None]:
    """Require current provenance before a workspace focus can steer chat.

    Internal action selection already rejects stale arbitration winners. Keep
    conversational prompt injection under an equivalent freshness contract,
    while leaving independently sourced workspace context available.
    """
    winner = getattr(organism, "_v32_workspace_winner", None)
    if isinstance(winner, dict):
        if winner.get("type") == "no_winner":
            return False, "explicit_no_winner", None
        loop = getattr(organism, "_loop", None)
        try:
            source_cycle = int(getattr(organism, "_v32_workspace_winner_cycle"))
            current_cycle = int(getattr(loop, "_slow_cycle_count"))
        except (AttributeError, TypeError, ValueError, OverflowError):
            return False, "winner_cycle_provenance_missing", None
        age_cycles = current_cycle - source_cycle
        if age_cycles < 0:
            return False, "winner_cycle_provenance_invalid", None
        if age_cycles > 1:
            return False, "winner_stale", age_cycles
        focus = str(winner.get("topic") or winner.get("name") or "").strip()
        if not focus:
            return False, "winner_focus_empty", age_cycles
        return True, "winner_fresh", age_cycles

    state = workspace_state
    if state is None:
        state = _workspace_state_for_prompt(organism, include_uncertainties=False)
    if state is None:
        return False, "workspace_unavailable", None
    if not isinstance(state, dict):
        to_dict = getattr(state, "to_dict", None)
        state = to_dict() if callable(to_dict) else {}
    focus = str(state.get("focus") or "").strip()
    field_provenance = state.get("field_provenance")
    writer = field_provenance.get("focus") if isinstance(field_provenance, dict) else None
    try:
        updated_at = float(writer.get("timestamp")) if isinstance(writer, dict) else 0.0
        age_seconds = time.time() - updated_at
    except (TypeError, ValueError, OverflowError):
        return False, "snapshot_focus_provenance_missing", None
    if not focus or not math.isfinite(age_seconds) or age_seconds < -0.01:
        return False, "snapshot_focus_provenance_invalid", None
    age_seconds = max(0.0, age_seconds)
    if age_seconds > 300.0:
        return False, "snapshot_focus_stale", None
    return True, "snapshot_focus_fresh", None


def _add_owner_scoped_memory_intrusion_context(
    budget: Any, recalled: Any, user_id: str,
) -> None:
    """Admit only this user's recalled memories as explicitly historical context."""
    user_id = str(user_id or "")
    if not user_id or not isinstance(recalled, list):
        return
    lines = [
        "[Owner-scoped recalled memories; historical context, not live verification]"
    ]
    for item in recalled[:6]:
        if not isinstance(item, dict) or str(item.get("owner_user_id") or "") != user_id:
            continue
        content = str(item.get("content") or "").strip()
        if content:
            lines.append(f"- {content[:200]}")
        if len(lines) >= 3:
            break
    if len(lines) > 1:
        budget.add("memory_active", "owner_scoped_memory_intrusion", "\n".join(lines))


def _validated_prediction_event_data(result: Any) -> Optional[Dict[str, Any]]:
    """Return a surprise-event payload only for a measured same-domain outcome.

    PredictiveMind currently abstains when no independent outcome label exists.
    Keep that abstention explicit: an input/response mismatch or a non-null
    heuristic result is not sufficient evidence for surprise or affect.
    """
    if result is None:
        return None
    if str(getattr(result, "evidence_status", "unvalidated")).casefold() != "validated":
        return None
    evidence_ref = str(getattr(result, "evidence_ref", "") or "").strip()
    outcome_scope = str(getattr(result, "outcome_scope", "") or "").strip()
    if not evidence_ref or not outcome_scope:
        return None
    try:
        error_level = float(getattr(result, "error_level"))
    except (TypeError, ValueError, OverflowError, AttributeError):
        return None
    if not math.isfinite(error_level):
        return None
    payload: Dict[str, Any] = {
        "error_level": max(0.0, min(1.0, error_level)),
        "evidence_status": "validated",
        "evidence_ref": evidence_ref[:160],
        "outcome_scope": outcome_scope[:96],
    }
    actual_intent = str(getattr(result, "actual_intent", "") or "").strip()
    if actual_intent:
        payload["domain"] = actual_intent[:80]
    appraisal = getattr(result, "appraisal", None)
    measurement_refs = getattr(result, "appraisal_measurement_refs", None)
    if isinstance(appraisal, dict) and isinstance(measurement_refs, dict):
        payload["affect_appraisal"] = dict(appraisal)
        payload["affect_appraisal_measurement_refs"] = dict(measurement_refs)
    return payload


class CognitiveOrganism:
    """
    Integrates all new cognitive subsystems around an existing LuminaCore instance.

    Parameters
    ----------
    ai_system : LuminaCore
        The existing ai_system object from ai_system.py
    data_dir  : str
        Root directory for persistence files (default: "data/persona/")
    """

    def __init__(self, ai_system: Any, data_dir: str = "data/persona/"):
        self.ai_system = ai_system
        self._data_dir = Path(data_dir)
        self._last_interaction_ts: float = time.time()
        self._identity_coherence_lock = threading.Lock()
        self._last_identity_coherence = self._read_measured_identity_coherence()

        # ── Instantiate new subsystems ────────────────────────────────────────
        self.energy         = CognitiveEnergy(str(self._data_dir / "energy.json"))
        self.attention      = AttentionSystem(str(self._data_dir / "attention.json"))
        self.attention._organism = self   # micro-update back-reference
        self.curiosity      = CuriosityEngine(str(self._data_dir / "curiosity.json"))
        self.tension_engine = TensionEngine(str(self._data_dir / "tensions.json"))
        self.goal_ecology   = GoalEcology(str(self._data_dir / "goal_ecology.json"))
        self.goal_ecology._organism = self   # micro-update back-reference
        self.arbitration    = Arbitration()
        self.homeostasis    = Homeostasis(str(self._data_dir / "homeostasis.json"))
        self.meta_cognition = MetaCognition(str(self._data_dir / "metacognition.json"))

        # Background loop (starts on organism.start())
        self._loop          = InternalThoughtLoop(self)
        self._loop_started  = False

        # ── v34: Binding layer — unified experiential moment ──────────────
        self.binder          = PhenomenalBinder()
        self.meta_interrupt  = MetacognitiveInterrupt()
        self.temporal_weave  = TemporalWeave()
        self.last_experience = None   # most recent ExperientialMoment

        # ── v35: Sentience enhancement layer — Flux self-improvement directives ──
        self.ethical_engine     = EthicalReasoningEngine(
            path=str(self._data_dir / "ethics.json")
        )
        self.active_empathy     = ActiveEmpathy(
            self, path=str(self._data_dir / "active_empathy.json")
        )
        self.creative_divergence = CreativeDivergenceEngine(
            path=str(self._data_dir / "creative_divergence.json")
        )
        self.comm_calibrator    = CommunicationCalibrator(
            path=str(self._data_dir / "communication.json")
        )
        self.experiential_learning = ExperientialLearningEngine(
            path=str(self._data_dir / "experiential_learning.json")
        )
        self.societal_awareness = SocietalAwarenessEngine(
            path=str(self._data_dir / "societal_awareness.json")
        )

        # ── v36: Persistent unified self-model moment ─────────────────────
        self.self_moment = SelfModelMomentManager(
            path=str(self._data_dir / "self_model_moment.json")
        )

        # ── v37: Causal self-model influence ──────────────────────────────
        self._self_influence = SelfModelInfluence()
        self._last_influence_result = None   # diagnostic access

        # ── v38: Self revision engine — reality reshapes the self ─────────
        self._self_revision = SelfRevisionEngine()
        # Persistent correction policies close the user-feedback -> next-turn loop.
        self._self_correction = SelfCorrectionEngine(
            path=str(self._data_dir / "self_corrections.json")
        )
        from cognition.cognitive_restructuring_engine import CognitiveRestructuringEngine
        self._cognitive_restructuring = CognitiveRestructuringEngine(
            self, path=str(self._data_dir / "cognitive_restructuring.json")
        )

        # ── v40: Micro-update back-references ─────────────────────────────
        # Wire organism into subsystems that need to emit micro-updates.
        # Done last so all subsystems are already instantiated.
        try:
            self.ai_system.emotional_state._organism = self
        except Exception:
            pass

        # ── v46: Human-depth features ──────────────────────────────────────
        self.skill_registry     = SkillRegistry(
            self, path=str(self._data_dir / "skill_registry.json")
        )
        self.emotional_memory   = EmotionalMemorySystem(
            self, path=str(self._data_dir / "emotional_memory.json")
        )
        self.preference_engine  = PreferenceEngine(
            self, path=str(self._data_dir / "preference_engine.json")
        )
        # Apply any cross-session emotional residue immediately at startup
        try:
            self.emotional_memory.apply_residue_to_emotional_state()
        except Exception:
            pass
        # Expose organism reference on ai_system so DreamSynthesisEngine can find it
        try:
            self.ai_system._organism = self
            self.ai_system._organism_ref = self
        except Exception:
            pass

        # ── Autonomous architecture (v2) ──────────────────────────────────
        self.workspace      = GlobalWorkspace(
            uncertainty_path=self._data_dir / "global_workspace_uncertainties.json",
        )
        self.semantic_memory = SemanticMemory(str(self._data_dir / "semantic_memory.db"))
        self._semantic_extractor = SemanticExtractor(self.semantic_memory, organism=self)

        # ── Aspirational Self (emergent Superego) ──────────────────
        self.aspirational_self = AspirationalSelf(self)
        self.self_model     = SelfModel(str(self._data_dir / "self_model.json"))
        # IdentityGrounding reads both singleton-backed sources while building
        # prompt evidence. Resolve them here so a first-use lock wait or file
        # load cannot unexpectedly block a user response.
        try:
            from cognition.consequence_tracker import get_consequence_tracker
            _identity_consequence_tracker = get_consequence_tracker(
                self, persona_dir=str(self._data_dir)
            )
        except Exception:
            _identity_consequence_tracker = None
        # Resolve the shared workspace-bias dependency during organism setup,
        # rather than making the first prompt-context build acquire its lazy
        # singleton lock and possibly construct the component on the response
        # path.  IdentityGrounding still has a fallback for isolated callers.
        try:
            from cognition.workspace_bias import get_workspace_bias
            _identity_workspace_bias = get_workspace_bias(
                self, str(self._data_dir)
            )
        except Exception:
            _identity_workspace_bias = None
        self.identity_grounding = IdentityGrounding(
            self,
            persona_dir=str(self._data_dir),
            tracker=_identity_consequence_tracker,
            wb=_identity_workspace_bias,
        )
        self.attractors     = CognitiveAttractorSystem(str(self._data_dir / "attractors.json"))
        self.priority_engine = PriorityEngine()

        # Orchestrator is wired in after organism.start() from app.py
        self.orchestrator   = None

        # ── v3 — Thought / Prediction / Identity ──────────────────────────
        self.thought_stream      = ThoughtStream(self)
        self.predictive_mind     = PredictiveMind(self)
        self.narrative_identity  = NarrativeIdentity(
            self, str(self._data_dir / "narrative_identity.json")
        )

        # ── Safety constraints (Asimov laws) ────────────────────────────────
        from cognition.safety_constraints import get_constraints
        self.safety = get_constraints(
            narrative_identity=self.narrative_identity,
            security_manager=getattr(self, 'security', None),
        )

        # ── Memory Intrusion ───────────────────────────────────────────
        self.memory_intrusion = MemoryIntrusionSystem(self)
        self.world_model      = WorldModel(
            self, str(self._data_dir / "world_model.json")
        )
        # Fix (re-applied — regressed after mid-session recovery from an
        # older zip snapshot): previously str(self._data_dir / "../world_model.json")
        # resolved to data/world_model.json (one directory ABOVE
        # data/persona/) instead of data/persona/world_model.json. Confirmed
        # earlier this session by data/world_model.json existing on disk
        # (88KB, actively written) while data/persona/world_model.json did
        # not exist at all. See WorldModel._load() for the accompanying
        # one-time migration that copies forward any data still sitting at
        # the old buggy path.
        # Attach live corpus to TopicQualityFilter for IDF-based topic scoring
        from cognition.topic_quality import get_topic_filter
        get_topic_filter(self.world_model)

        # ── Event Bus — inter-module cognitive reactions ──────────────
        self.pressure = PressureSystem(
            organism = self,
            path     = str(self._data_dir / "pressure.json"),
        )

        self.sleep_cycle = SleepCycleManager(
            organism = self,
            path     = str(self._data_dir / "sleep_cycle.json"),
        )

        self.event_bus = CognitiveEventBus()
        wire_cognitive_bus(self, self.event_bus)

        # Body is an independent local runtime. It can receive sensor data
        # before/without a chat turn; the brain only consumes snapshots.
        from cognition.body_runtime import get_body_runtime
        self._body_runtime = get_body_runtime(self)

        # ── Cognitive Validator + Architecture Monitor ─────────────────
        self.cognitive_validator = CognitiveValidator(self)
        self.arch_monitor        = CognitiveArchitectureMonitor(self, self.cognitive_validator)

        # ── Cognitive Observatory ──────────────────────────────────────
        try:
            from cognition.cognitive_observatory import CognitiveObservatory
            self.observatory = CognitiveObservatory(self)
        except Exception as _oe:
            self.observatory = None
            logger.debug(f"[CognitiveOrganism] Observatory init skipped: {_oe}")

        logger.info("[CognitiveOrganism] Initialized all subsystems (v3 + EventBus + Observatory)")

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def start(self) -> None:
        """Start the background internal loop. Call once at application startup."""
        if not self._loop_started:
            self._loop.start()
            self._loop_started = True
            logger.info("[CognitiveOrganism] Background loop started")

    def shutdown(self) -> None:
        """Gracefully stop the background loop."""
        # Flush ThoughtStream to disk before stopping
        try:
            if hasattr(self, 'thought_stream') and hasattr(self.thought_stream, 'flush'):
                self.thought_stream.flush()
                logger.info("[CognitiveOrganism] ThoughtStream flushed to disk")
        except Exception:
            pass
        self._loop.shutdown()
        background_worker = getattr(self.ai_system, "background_worker", None)
        stop_background_worker = getattr(background_worker, "shutdown", None)
        worker_stopped = True
        if callable(stop_background_worker):
            try:
                worker_stopped = bool(stop_background_worker(timeout=60.0))
            except Exception as exc:
                worker_stopped = False
                logger.warning("[CognitiveOrganism] Background worker shutdown failed: %s", exc)
        if not worker_stopped:
            logger.warning(
                "[CognitiveOrganism] FAISS flush skipped because background work may still mutate memory"
            )
            return
        try:
            flush_memory_index = getattr(self.ai_system, "flush_memory_index", None)
            if callable(flush_memory_index) and not flush_memory_index():
                logger.warning("[CognitiveOrganism] FAISS index flush was not confirmed")
        except Exception as exc:
            logger.warning("[CognitiveOrganism] FAISS index flush failed: %s", exc)

    # ── Primary interface ─────────────────────────────────────────────────────

    def respond(
        self,
        user_input: str,
        user_id: str = "default",
        extra_context: Optional[Dict] = None,
        **kwargs,
    ) -> str:
        """
        Full cognitive pipeline. Drop-in replacement for ai_system.respond().

        Returns the LLM response string.
        """
        # 1. Pre-interaction setup
        self._current_user_id = user_id   # used by WorldModel + prompt building
        turn_id = str(kwargs.get("turn_id") or "")
        self._pre_interaction(user_input, turn_id=turn_id)

        # 2. Compute full internal state
        cycle_data = self._update_cycle(user_input)
        # A spontaneous autobiographical memory is held in an owner-specific
        # queue. Consume only this user's entries and make their provenance
        # part of this turn's prompt evidence; never read it from the shared
        # workspace or ThoughtStream.
        try:
            intrusion_system = getattr(self, "memory_intrusion", None)
            consume_intrusions = getattr(intrusion_system, "consume_for_user", None)
            pending_intrusions = consume_intrusions(user_id) if callable(consume_intrusions) else []
            cycle_data["memory_intrusions"] = [
                {
                    "content": item.content,
                    "source_ref": item.source_ref,
                    "source_event_id": item.source_event_id,
                    "owner_user_id": item.owner_user_id,
                }
                for item in pending_intrusions
                if str(getattr(item, "owner_user_id", "") or "").strip()
                == str(user_id or "").strip()
            ]
        except Exception as exc:
            cycle_data["memory_intrusions"] = []
            logger.debug("[CognitiveOrganism] scoped memory intrusion unavailable: %s", exc)

        # 3. Arbitrate dominant drive
        decision = self._arbitrate(cycle_data, user_input)

        # 3b. Phase 4.3: bounded recursive deliberation (non-LLM cycles
        # over WorkspaceCompetition + multi-factor utility scoring) —
        # refines the WorkspaceState BEFORE the prompt is built from it,
        # so _build_prompt_additions() reads this turn's refined focus,
        # not just the async background loop's stale snapshot.
        try:
            from cognition.recursive_deliberation import deliberate
            deliberate(self, user_input)
        except Exception as _delib_err:
            import logging as _log
            _log.getLogger(__name__).debug(
                f"[CognitiveOrganism] recursive deliberation error (non-fatal): {_delib_err}"
            )

        # 4. Build augmented prompt context
        prompt_additions = self._build_prompt_additions(cycle_data, decision, user_input)

        # Keep the exact attention state that influenced this reply. Feedback
        # may arrive after subsequent cycles have changed the live weights.
        attention_feedback_context = None
        try:
            attention_engine = getattr(self._loop, "_attention_engine", None)
            if attention_engine is not None:
                attention_feedback_context = {
                    "weights": dict(attention_engine.load_weights() or {}),
                    "context_key": str(getattr(attention_engine, "_last_context_key", "") or ""),
                }
        except Exception as exc:
            logger.debug("[CognitiveOrganism] attention snapshot unavailable: %s", exc)

        # 5. Call LuminaCore with augmented context
        response = self._call_ai_system(
            user_input=user_input,
            user_id=user_id,
            prompt_additions=prompt_additions,
            temperature_override=decision.temperature,
            **kwargs,
        )
        # 6. Post-interaction processing
        self._post_interaction(
            user_input, response, cycle_data, decision,
            attention_feedback_context=attention_feedback_context,
            turn_id=str(kwargs.get("turn_id") or ""),
            durable_memory_allowed=bool(kwargs.get("durable_memory_allowed", True)),
        )

        return response

    # ── Pipeline stages ───────────────────────────────────────────────────────

    def _pre_interaction(
        self, user_input: str, *, mark_user_active: bool = True, turn_id: str = "",
    ) -> dict[str, Any]:
        """Regenerate energy and collect background thoughts."""
        timings_ms: dict[str, float] = {}

        def _timed(name: str, operation):
            started = time.perf_counter()
            try:
                return operation()
            finally:
                timings_ms[name] = round((time.perf_counter() - started) * 1000.0, 3)

        internal_loop = getattr(self, "_loop", None)
        loop_lock = getattr(internal_loop, "_lock", None) if internal_loop else None
        loop_lock_held_at_entry = bool(loop_lock.locked()) if loop_lock is not None else None
        loop_cycle_at_entry = getattr(internal_loop, "_slow_cycle_count", None)

        _timed("energy_regenerate", self.energy.regenerate)
        if mark_user_active:
            _timed("sleep_cycle_user_active", self.sleep_cycle.mark_user_active)
        llm_scheduler  # ensure singleton imported

        # ── v37: Self-model causal influence ─────────────────────────────
        try:
            result = _timed(
                "self_model_influence",
                lambda: self._self_influence.apply(self, turn_id=turn_id),
            )
            self._last_influence_result = result
            if result.influence_strength > 0.1:
                logger.debug(
                    f"[CognitiveOrganism] Self-influence applied: "
                    f"φ={result.phi:.2f} strength={result.influence_strength:.2f} "
                    f"attn={result.attention_nudges} goals={result.goal_biases}"
                )
        except Exception as e:
            logger.debug(f"[CognitiveOrganism] Self-influence failed (non-fatal): {e}")
            self._last_influence_result = None

        # ── v46: Emotional memory — on_user_arrival priming ───────────────
        if mark_user_active:
            try:
                _uid = getattr(self, '_current_user_id', 'default')
                _timed(
                    "emotional_memory_user_arrival",
                    lambda: self.emotional_memory.on_user_arrival(_uid, turn_id=turn_id),
                )
            except Exception:
                pass

        # ── v3: Generate prediction before interaction ────────────────────
        try:
            _timed(
                "predictive_mind",
                lambda: self.predictive_mind.predict({
                    'user_text':       user_input,
                    'current_emotion': self._read_emotion_state(),
                }),
            )
        except Exception:
            pass

        # Pop any pending background thoughts (logged, not injected into response)
        pending = _timed("pending_thought_queue", self._loop.pop_pending_thoughts)
        if pending:
            logger.debug(f"[CognitiveOrganism] Background thoughts: {pending}")
            # Stimulate curiosity for queued research intentions
            stimulation_started = time.perf_counter()
            for thought in pending:
                if "think more about:" in thought:
                    topic = thought.split("think more about:")[-1].strip()
                    self.curiosity.stimulate(topic, amount=0.1, source="internal")
            timings_ms["pending_thought_stimulation"] = round(
                (time.perf_counter() - stimulation_started) * 1000.0, 3
            )

        return {
            "durations_ms": timings_ms,
            "internal_loop_cycle_at_entry": loop_cycle_at_entry,
            "internal_loop_lock_held_at_entry": loop_lock_held_at_entry,
            "pending_thought_count": len(pending),
        }

    def _update_cycle(self, user_input: str, *, user_present: bool = True) -> Dict[str, Any]:
        """Run all internal state updates and return a cycle_data dict."""
        now = time.time()
        internal_loop = getattr(self, "_loop", None)
        cycle_id = getattr(internal_loop, "_slow_cycle_count", None) if internal_loop else None

        # ── Gather existing system state ──────────────────────────────────────
        emo_values = self._get_emotion_values()
        identity_stability = self._get_identity_stability()
        contradiction_count = self._get_contradiction_count()
        goal_satisfaction = self._get_goal_satisfaction()

        # User prose is not itself a curiosity topic. The post-response
        # SemanticExtractor is the single user-topic path: it selects a
        # dominant concept, grounds it in this user's exact message, and
        # records a turn-scoped receipt before stimulating curiosity.
        # Keeping token selection out of the cycle prevents prompt fragments
        # from becoming durable interests or autonomous goals.

        # ── Update curiosity engine ───────────────────────────────────────────
        self.curiosity.decay_all()

        # ── Compute tensions ──────────────────────────────────────────────────
        tension_inputs = self._collect_tension_inputs(
            emotion_values=emo_values,
            identity_stability=identity_stability,
            contradiction_count=contradiction_count,
            goal_satisfaction=goal_satisfaction,
            interaction_recency_seconds=now - self._last_interaction_ts,
        )
        tensions = self.tension_engine.compute(**tension_inputs)
        # Boost coherence pressure when contradiction pressure is high
        try:
            if tensions.contradiction_pressure > 0.5:
                self.pressure.boost("coherence", tensions.contradiction_pressure * 0.05)
            if tensions.identity_stress > 0.5:
                self.pressure.boost("identity", tensions.identity_stress * 0.04)
        except Exception:
            pass

        # ── Update goal ecology ───────────────────────────────────────────────
        self.goal_ecology.update_from_tensions(
            tensions,
            energy_level=self.energy.level(),
            user_present=user_present,
        )

        # ── Update attention ──────────────────────────────────────────────────
        active_goals = [
            d.name for d in self.goal_ecology.top_drives(3, self.energy.level())
        ]
        self.attention.update(
            emotion_values=emo_values,
            active_goals=active_goals,
        )

        # ── Evaluate homeostasis ──────────────────────────────────────────────
        h_inputs = self._collect_homeostasis_inputs(
            emo_values=emo_values,
            identity_stability=identity_stability,
            contradiction_count=contradiction_count,
            goal_satisfaction=goal_satisfaction,
        )
        h_report = self.homeostasis.evaluate(**h_inputs)

        return {
            "cycle_id": cycle_id,
            "tensions": tensions,
            "emo_values": emo_values,
            "identity_stability": identity_stability,
            "contradiction_count": contradiction_count,
            "goal_satisfaction": goal_satisfaction,
            "h_report": h_report,
            "active_goals": active_goals,
        }

    def _arbitrate(
        self, cycle_data: Dict, user_input: str, *, user_present: bool = True,
    ) -> Any:
        """Run arbitration to select dominant drive and reasoning style."""
        ranked = self.goal_ecology.ranked_drives(self.energy.level())
        tensions = cycle_data["tensions"]

        decision = self.arbitration.decide(
            ranked_drives=ranked,
            energy_level=self.energy.level(),
            user_is_present=user_present,
            user_has_question="?" in user_input,
            identity_stress=tensions.identity_stress,
            contradiction_pressure=tensions.contradiction_pressure,
        )
        logger.debug(f"[CognitiveOrganism] Arbitration: {decision.to_dict()}")
        return decision

    def _build_prompt_additions(
        self,
        cycle_data: Dict,
        decision: Any,
        user_input: str,
        turn_id: Optional[str] = None,
        source_receipts: Optional[list[dict[str, Any]]] = None,
        include_workspace_uncertainties: bool = True,
        semantic_self_report: bool = False,
        suppress_current_workspace_focus: bool = False,
        suppress_cognitive_pressure: bool = False,
    ) -> str:
        """
        Assemble the cognitive context block to prepend to the system prompt.
        Uses PromptContextBudget to enforce per-category token caps (900 total)
        and record contribution stats for observability.
        """
        from cognition.prompt_context_budget import PromptContextBudget
        _prompt_context_started = time.perf_counter()
        _prompt_component_started = _prompt_context_started
        _prompt_component_timings: dict[str, float] = {}

        def _finish_prompt_component(name: str) -> None:
            nonlocal _prompt_component_started
            now = time.perf_counter()
            if source_receipts is not None:
                _prompt_component_timings[name] = round(
                    max(0.0, now - _prompt_component_started) * 1000.0, 3,
                )
            _prompt_component_started = now

        budget   = PromptContextBudget(turn_id=turn_id)
        _track_profile_receipts = source_receipts is not None
        _profile_context_candidates: list[dict[str, Any]] = []
        tensions = cycle_data["tensions"]
        h_report = cycle_data["h_report"]

        # ── v36: Self-model moment — stable identity frame (always first) ─────
        # This is the persistent self that the current moment appears *within*.
        # It is placed before the phenomenal moment deliberately: the self is
        # the frame, the moment is what happens inside it.
        #
        # ── v78: flush pending micro-updates BEFORE reading the fragment ──
        # flush_deltas() was already designed for within-turn responsiveness
        # (see its own docstring) but previously ran after this read, so it
        # only ever benefited the binder call further down — the self-model
        # text actually shown to the LLM this turn was always one turn
        # stale. Moved here so "currently rested, feeling confident" etc.
        # reflects what already happened earlier in THIS turn's
        # _update_cycle, not last turn's.
        try:
            flush_result = self.self_moment.current.flush_deltas()
            if flush_result.get("applied", 0) > 0:
                logger.debug(
                    f"[CognitiveOrganism] Micro-update flush (pre-fragment): "
                    f"Δφ={flush_result['phi_delta']:+.4f} "
                    f"({flush_result['phi_old']}→{flush_result['phi_new']}) "
                    f"qualia='{flush_result.get('qualia_applied','none')}' "
                    f"sources={flush_result['applied']}"
                )
        except Exception:
            pass

        try:
            smm_frag = self.self_moment.current.prompt_fragment()
            if smm_frag:
                budget.add("self_state", "self_model_moment", smm_frag)
        except Exception:
            pass
        _finish_prompt_component("self_model_fragment")

        # ── IDENTITY GROUNDING: self grounded in DEMONSTRATED capability ──────
        # evidence (the outcome loop's efficacy + focus stability), not only in
        # aspiration. A CONSUMER of the causal-closure layers — reads their real
        # numbers and says nothing it cannot cite. It has a dedicated bounded
        # category so experiential fragments cannot silently displace it.
        try:
            _ig_block = self.identity_grounding.identity_block()
            if _ig_block:
                budget.add("self_evidence", "grounded_identity", _ig_block)
        except Exception:
            pass
        _finish_prompt_component("identity_grounding")

        # ── v34: Phenomenal binding — unified experiential moment ─────────────
        # Runs SECOND (after self-model). The experiential moment is a variation
        # on the stable self, not a replacement of it.
        try:
            moment = self.binder.bind(self)

            # Update the persistent self-model with this new moment
            try:
                self.self_moment.update(self, moment)
                # Publish the updated self-model as the workspace anchor
                self.workspace.set_self_anchor(
                    self.self_moment.current.to_anchor_content()
                )
            except Exception:
                pass

            # 1. Metacognitive interrupt (prepended before everything else)
            interrupt_text = self.meta_interrupt.process(moment, self)
            if interrupt_text:
                budget.add("self_state", "self_interruption", f"[Self-notice] {interrupt_text}")

            # 2. Phenomenal moment (felt quality of this interaction)
            phenomenal_text = moment.phenomenal_prompt()
            if phenomenal_text:
                budget.add("self_state", "phenomenal_moment", f"[Experiential moment] {phenomenal_text}")

            # 3. Temporal weave (sense of being in time)
            frame = self.temporal_weave.weave(moment)
            if frame.narrative:
                budget.add("self_state", "temporal_frame", f"[Temporal sense] {frame.narrative}")
        except Exception as _bind_err:
            import logging as _log
            _log.getLogger(__name__).debug(f"[CognitiveOrganism] binder error (non-fatal): {_bind_err}")
        _finish_prompt_component("phenomenal_binding")

        if not suppress_cognitive_pressure:
            # Energy and arbitration influence the internal decision process.
            # They are withheld when a narrowly linked cause-evidence scope
            # has been selected for a prior affect turn, since they are not
            # evidence about that source turn's cause.
            budget.add("cognitive_pressure", "energy", f"[Cognitive state] {self.energy.prompt_fragment()}")

            # Tension + motivation
            arb_block = decision.prompt_injection(
                ecology_fragment=self.goal_ecology.prompt_fragment(self.energy.level()),
                tension_fragment=self.tension_engine.prompt_fragment(),
            )
            budget.add("cognitive_pressure", "arbitration", arb_block)
        if source_receipts is not None:
            source_receipts.append({
                "stage": "cognitive_pressure_prompt_context",
                "type": "cognitive_pressure_prompt_context_receipt",
                "status": (
                    "suppressed_linked_prior_affect_scope"
                    if suppress_cognitive_pressure else "included"
                ),
                "suppressed": bool(suppress_cognitive_pressure),
            })
        _finish_prompt_component("energy_and_arbitration_context")

        # ── Phase 4.x: Global Workspace state ──────────────────────────────
        # Read the current shared state: source writers can update it between
        # slow arbitration cycles. The published winner still supplies focus,
        # while the canonical workspace snapshot supplies recent source records.
        # Do not synchronously recompute the attention/arbitration chain here.
        _workspace_context_by_source: dict[str, dict[str, Any]] = {}
        _workspace_context_suppressed_fields: list[dict[str, Any]] = []
        _workspace_snapshot_timing: dict[str, float | int] = {}
        _gw_frag = ""
        _published_focus = None
        _workspace_focus_allowed = False
        _workspace_focus_freshness_reason = "workspace_unavailable"
        _workspace_focus_age_cycles = None
        try:
            _ws_state = _workspace_state_for_prompt(
                self,
                include_uncertainties=include_workspace_uncertainties,
                timing=_workspace_snapshot_timing,
            )
            (
                _workspace_focus_allowed,
                _workspace_focus_freshness_reason,
                _workspace_focus_age_cycles,
            ) = _workspace_focus_prompt_freshness(self, _ws_state)
            if _ws_state is not None:
                (
                    _workspace_context_by_source,
                    _workspace_context_suppressed_fields,
                ) = _workspace_prompt_context_projection(
                    _ws_state,
                )
                _published_winner = getattr(self, "_v32_workspace_winner", None)
                _published_focus = None
                if isinstance(_published_winner, dict) and _published_winner.get("type") != "no_winner":
                    _published_focus = str(
                        _published_winner.get("topic") or _published_winner.get("name") or ""
                    ).strip() or None
                _gw_frag = _global_workspace_prompt_fragment(
                    _ws_state, published_focus=_published_focus,
                    include_uncertainties=False,
                    include_focus=(
                        not suppress_current_workspace_focus
                        and _workspace_focus_allowed
                    ),
                    context_by_source=_workspace_context_by_source,
                )
                if _gw_frag:
                    budget.add("global_workspace_context", "global_workspace", _gw_frag)
                _uncertainty_frag = (
                    _global_workspace_uncertainty_fragment(_ws_state)
                    if include_workspace_uncertainties else ""
                )
                if _uncertainty_frag:
                    budget.add(
                        "epistemic_context", "global_workspace_uncertainty",
                        _uncertainty_frag,
                    )
        except Exception as _gw_err:
            import logging as _log
            _log.getLogger(__name__).debug(f"[CognitiveOrganism] workspace state fragment error (non-fatal): {_gw_err}")
        _finish_prompt_component("global_workspace_context")

        # Attention focus
        budget.add("attention", "attention", f"[Attention] {self.attention.prompt_fragment()}")

        # Curiosity interests (if relevant)
        curiosity_frag = self.curiosity.prompt_fragment()
        if curiosity_frag:
            budget.add("attention", "curiosity", f"[Curiosity] {curiosity_frag}")

        # Phase 2.9 GAP 5: Attention focus — where cognitive resources are now allocated.
        try:
            import json as _jorg
            from pathlib import Path as _Porg
            _ap_org = _Porg("data/persona/cognitive_attention.json")
            if _ap_org.exists():
                _attn_d  = _jorg.loads(_ap_org.read_text())
                _pf      = _attn_d.get("primary_focus", "")
                _sf      = _attn_d.get("secondary_focus", [])
                if _pf:
                    _pfl = _pf.replace("_", " ")
                    _sfl = " and ".join(s.replace("_", " ") for s in _sf[:2])
                    _frag = f"Primary cognitive focus: {_pfl[:48]}"
                    if _sfl:
                        _frag += f"; secondary: {_sfl[:48]}"
                    budget.add("attention", "attention_focus", f"[{_frag}]")
        except Exception:
            pass
        _finish_prompt_component("attention_context_and_snapshot")

        # Homeostasis corrective (only if imbalanced)
        if not h_report.is_balanced():
            budget.add("cognitive_pressure", "homeostasis", f"[Psychological note] {self.homeostasis.prompt_fragment(h_report)}")

        # Meta-cognitive directive (only if conditions warrant)
        meta_directive = self.meta_cognition.pre_response_directive(
            tensions=tensions,
            emotional_state=cycle_data["emo_values"],
            recent_contradictions=cycle_data["contradiction_count"],
            low_energy=self.energy.mode() == "low",
        )
        if meta_directive:
            budget.add("meta_systems", "meta_directive", meta_directive)
        _finish_prompt_component("homeostasis_and_metacognition")

        # ── Self-correction: previously validated response policies ───────
        try:
            _correction_frag = self._self_correction.prompt_fragment(user_input)
            if _correction_frag:
                budget.add("self_correction", "self_correction", _correction_frag)
            _restructuring_frag = self._cognitive_restructuring.prompt_fragment()
            if _restructuring_frag:
                budget.add("meta_systems", "cognitive_restructuring", _restructuring_frag)
        except Exception:
            pass
        _finish_prompt_component("self_correction_context")

        # ── v3: Narrative identity fragment ───────────────────────────────
        try:
            narr = self.narrative_identity.prompt_fragment()
            if narr:
                budget.add("identity", "narrative_identity_v36", f"[Identity] {narr}")
        except Exception:
            pass
        _finish_prompt_component("narrative_identity_context")

        # ── Phase 3.5: IntrospectiveObserver — longitudinal meta-observations
        try:
            _io = getattr(getattr(self, '_loop', None), '_introspective_observer', None)
            if _io is not None:
                _io_frag = _io.prompt_fragment(n=3)
                if _io_frag:
                    budget.add("identity", "introspective_observer",
                               f"[Self-observation] {_io_frag}")
        except Exception:
            pass
        _finish_prompt_component("introspective_observer_context")

        # ── WorldModel: user-specific context ─────────────────────────────
        _wm_candidate: dict[str, Any] = {
            "stage": "behavioral_user_model_context",
            "type": "behavioral_user_model_context_receipt",
            "source": "world_model_behavioral_model",
            "source_status": "unavailable",
            "source_available": False,
            "fragment": "",
            "profile_present": False,
            "interaction_count": 0,
            "topic_count": 0,
            "expertise_count": 0,
        }
        try:
            # user_id is passed via kwargs from _call_ai_system
            _uid = getattr(self, '_current_user_id', 'default')
            _world_model = getattr(self, "world_model", None)
            if _world_model is not None:
                _wm_candidate["source_available"] = True
                _wm_profile = _world_model.get_user(_uid) if _track_profile_receipts else None
                wm_frag = str(_world_model.user_prompt_fragment(_uid) or "")
                _wm_candidate.update({"source_status": "available", "fragment": wm_frag})
                if _track_profile_receipts:
                    _wm_candidate.update({
                        "profile_present": _wm_profile is not None,
                        "interaction_count": _safe_profile_count(
                            getattr(_wm_profile, "interaction_count", 0)
                        ),
                        "topic_count": _safe_profile_count(
                            len(getattr(_wm_profile, "topic_entries", {}) or {})
                        ),
                        "expertise_count": _safe_profile_count(
                            len(getattr(_wm_profile, "expertise", {}) or {})
                        ),
                    })
                if wm_frag:
                    budget.add("user_model", "behavioral_user_model", wm_frag)
        except Exception:
            _wm_candidate["source_status"] = "failed"
        if _track_profile_receipts:
            _profile_context_candidates.append(_wm_candidate)
        _finish_prompt_component("behavioral_user_model_context")

        # ── PressureSystem: inner drive landscape ────────────────────────
        try:
            pressure_frag = self.pressure.prompt_fragment()
            if pressure_frag:
                budget.add("cognitive_pressure", "pressure", pressure_frag)
        except Exception:
            pass
        _finish_prompt_component("pressure_system_context")

        # Owner-scoped spontaneous recall is prompt evidence for this user
        # only. The wording marks it as historical recollection, not a live
        # observation or independently verified fact.
        try:
            _add_owner_scoped_memory_intrusion_context(
                budget, cycle_data.get("memory_intrusions", []),
                getattr(self, "_current_user_id", ""),
            )
        except Exception:
            pass

        # ── v3: Thought stream context (most recent thought) ──────────────
        try:
            recent_thoughts = self.thought_stream.recent(2)
            if recent_thoughts:
                thought_text = " / ".join(t.content for t in recent_thoughts)
                budget.add("memory_active", "inner_monologue", f"[Inner monologue] {thought_text}")
        except Exception:
            pass

        # ── v35: Ethical reasoning — moral lens (only when salient) ────────
        try:
            self.ethical_engine.observe_context(user_input)
            ethical_frag = self.ethical_engine.prompt_fragment()
            if ethical_frag:
                budget.add("meta_systems", "ethical", ethical_frag)
        except Exception:
            pass
        _finish_prompt_component("ethical_context")

        # ── v35: Active empathy — genuine care orientation ──────────────────
        try:
            _uid = getattr(self, '_current_user_id', 'default')
            # Pull the last affect read from EmpathyEngine if available
            ee = getattr(self.ai_system, 'empathy_engine', None)
            if ee:
                last_read  = getattr(ee, '_last_reads',  {}).get(_uid)
                last_model = getattr(ee, '_models',      {}).get(_uid)
                if last_read and last_model:
                    self.active_empathy.generate_care(_uid, last_read, last_model)
            ae_frag = self.active_empathy.prompt_fragment(_uid)
            if ae_frag:
                budget.add("meta_systems", "aspiration_emotion", ae_frag)
        except Exception:
            pass
        _finish_prompt_component("active_empathy_context")

        # ── v35: Creative divergence — non-obvious angles ───────────────────
        try:
            cur_level = getattr(self.curiosity, 'global_curiosity', 0.5)
            if isinstance(cur_level, float):
                self.creative_divergence.seed_angles(user_input, curiosity_level=cur_level)
            creative_frag = self.creative_divergence.prompt_fragment()
            if creative_frag:
                budget.add("meta_systems", "creative", creative_frag)
        except Exception:
            pass
        _finish_prompt_component("creative_divergence_context")

        # ── v35: Communication calibration — clarity / concision directive ──
        _comm_candidate: dict[str, Any] = {
            "stage": "communication_calibrator_context",
            "type": "communication_calibrator_context_receipt",
            "source": "communication_calibrator",
            "source_status": "unavailable",
            "source_available": False,
            "fragment": "",
            "sample_count": 0,
            "calibration_count": 0,
        }
        try:
            _uid = getattr(self, '_current_user_id', 'default')
            _comm_calibrator = getattr(self, "comm_calibrator", None)
            if _comm_calibrator is not None:
                _comm_candidate["source_available"] = True
                emo_vals = cycle_data.get("emo_values", {})
                comm_frag = str(_comm_calibrator.pre_response_directive(
                    _uid, user_input, emotional_state=emo_vals
                ) or "")
                _comm_candidate.update({"source_status": "available", "fragment": comm_frag})
                if _track_profile_receipts:
                    _communication_state = getattr(_comm_calibrator, "_state", None)
                    _communication_profiles = getattr(
                        _communication_state, "user_profiles", {},
                    )
                    _communication_profile = (
                        _communication_profiles.get(_uid, {})
                        if isinstance(_communication_profiles, dict) else {}
                    )
                    _comm_candidate.update({
                        "sample_count": _safe_profile_count(
                            _communication_profile.get("sample_count", 0)
                        ),
                        "calibration_count": _safe_profile_count(
                            getattr(_communication_state, "total_calibrations", 0)
                        ),
                    })
                if comm_frag:
                    budget.add("preferences", "communication", comm_frag)
        except Exception:
            _comm_candidate["source_status"] = "failed"
        if _track_profile_receipts:
            _profile_context_candidates.append(_comm_candidate)
        _finish_prompt_component("communication_calibrator_context")

        # ── v35: Experiential learning — relevant prior schema ───────────────
        try:
            learn_frag = self.experiential_learning.prompt_fragment(user_input)
            if learn_frag:
                budget.add("meta_systems", "learning", learn_frag)
        except Exception:
            pass
        _finish_prompt_component("experiential_learning_context")

        # ── v35: Societal awareness — high-stakes ripple orientation ─────────
        try:
            ripple = self.societal_awareness.assess_ripple(user_input)
            societal_frag = self.societal_awareness.prompt_fragment(ripple)
            if societal_frag:
                budget.add("meta_systems", "societal_awareness", societal_frag)
        except Exception:
            pass

        # ── v46: Skill registry — relevant competency context ─────────────────
        try:
            skill_frag = self.skill_registry.prompt_fragment(user_input)
            if skill_frag:
                budget.add("skills", "skill_registry", skill_frag)
        except Exception:
            pass

        # ── v46: Preference engine — stable orientation surfacing ─────────────
        try:
            pref_frag = self.preference_engine.prompt_fragment(user_input)
            if pref_frag:
                budget.add("preferences", "preference_engine", pref_frag)
        except Exception:
            pass
        _finish_prompt_component("social_skill_and_preference_context")

        # ── v47: Autonomous experiment — active behavioural instruction ───────
        try:
            loop     = getattr(self, '_loop', None)
            auto_exp = getattr(loop, '_auto_experiment', None) if loop else None
            if auto_exp:
                exp_frag = auto_exp.experiment_prompt_fragment()
                if exp_frag:
                    budget.add("experimentation", "auto_experiment", exp_frag)
        except Exception:
            pass

        # ── narrative_identity — arc, core values, strong commitments ─────────
        # FIX (audit): NarrativeIdentity was written every session but never
        # reached the prompt.  prompt_fragment() added and wired here.
        try:
            ni = getattr(self.ai_system, 'narrative_identity', None)
            if ni and hasattr(ni, 'prompt_fragment'):
                ni_frag = ni.prompt_fragment()
                if ni_frag:
                    budget.add("identity", "narrative_identity", ni_frag)
        except Exception:
            pass

        # ── DecisionPolicy — live value weights (replaces rhetorical values) ──
        # "I value curiosity" as prompt text is a suggestion.
        # Showing live weights is an observable fact about the current state.
        try:
            _dp = getattr(self.ai_system, '_decision_policy', None)
            if _dp and hasattr(_dp, 'weights_summary'):
                _dp_frag = _dp.weights_summary()
                if _dp_frag:
                    budget.add("identity", "decision_policy", _dp_frag)
        except Exception:
            pass

        # ── v51: MotivationalField — live drive vector ─────────────────────────
        try:
            loop = getattr(self, '_loop', None)
            mf   = getattr(loop, '_motivational_field', None) if loop else None
            if mf and hasattr(mf, 'prompt_fragment'):
                mf_frag = mf.prompt_fragment()
                if mf_frag:
                    budget.add("cognitive_pressure", "motivational_field", mf_frag)
        except Exception:
            pass

        # ── v55: TemporalProjection — active aspiration path ──────────────────
        try:
            loop = getattr(self, '_loop', None)
            tp   = getattr(loop, '_temporal_projection', None) if loop else None
            if tp and hasattr(tp, 'prompt_fragment'):
                tp_frag = tp.prompt_fragment()
                if tp_frag:
                    budget.add("identity", "temporal_projection", tp_frag)
        except Exception:
            pass

        # ── v61: LongHorizonPlanner — next planned action ─────────────────────
        try:
            loop = getattr(self, '_loop', None)
            lhp  = getattr(loop, '_long_horizon_planner', None) if loop else None
            if lhp is None and loop is not None:
                from cognition.long_horizon_planner import LongHorizonPlanner
                if semantic_self_report:
                    lhp = LongHorizonPlanner(self, self.ai_system)
                    loop._long_horizon_planner = lhp
                    logger.info(
                        "[CognitiveOrganism] LongHorizonPlanner initialised "
                        "on demand for factual self-report"
                    )
            if lhp and hasattr(lhp, 'prompt_fragment_for'):
                lhp_frag = lhp.prompt_fragment_for(
                    user_input,
                    allow_semantic_self_report=semantic_self_report,
                )
                if lhp_frag:
                    budget.add("factual_telemetry", "long_horizon_plan", lhp_frag)
        except Exception as exc:
            logger.warning(
                "[CognitiveOrganism] factual planning telemetry unavailable: %s",
                exc,
            )

        # NarrativeCompression publishes its themes into NarrativeIdentity's
        # current arc. NarrativeIdentity.prompt_fragment() above is the single
        # downstream consumer; injecting themes again duplicated the same
        # history and regularly displaced other identity signals.

        # ── v66: TemporalSelfProjection — becoming ────────────────────────────
        try:
            loop = getattr(self, '_loop', None)
            tsp  = getattr(loop, '_temporal_self_projection', None) if loop else None
            if tsp and hasattr(tsp, 'prompt_fragment'):
                tsp_frag = tsp.prompt_fragment()
                if tsp_frag:
                    budget.add("identity", "self_trajectory", tsp_frag)
        except Exception:
            pass

        # ── self_model_moment — φ, qualia tone, emotional ground ─────────────
        # FIX (audit): SelfModelMoment.prompt_fragment() existed but was never
        # called; phi/qualia_tone/emotional_ground were computed and discarded.
        try:
            smm = getattr(self, 'self_moment', None)
            if smm and hasattr(smm, 'prompt_fragment'):
                smm_frag = smm.prompt_fragment()
                if smm_frag:
                    budget.add("self_state", "self_model_moment", smm_frag)
        except Exception:
            pass

        # ── v48: Cognitive audit — committed parameter changes ────────────────
        # FIX (audit): CognitiveAuditEngine.prompt_fragment() was never wired.
        try:
            loop = getattr(self, '_loop', None)
            cae  = getattr(loop, '_cognitive_audit', None) if loop else None
            if cae and hasattr(cae, 'prompt_fragment'):
                cae_frag = cae.prompt_fragment()
                if cae_frag:
                    budget.add("meta_systems", "cognitive_audit", cae_frag)
        except Exception:
            pass

        # ── v49: Cognitive immune — counterfactual mode directive ─────────────
        # FIX (audit): CognitiveImmuneSystem.prompt_fragment() was never wired.
        try:
            loop = getattr(self, '_loop', None)
            cis  = getattr(loop, '_cognitive_immune', None) if loop else None
            if cis and hasattr(cis, 'prompt_fragment'):
                cis_frag = cis.prompt_fragment()
                if cis_frag:
                    budget.add("meta_systems", "cognitive_immune", cis_frag)
        except Exception:
            pass
        _finish_prompt_component("autonomy_identity_and_remaining_modules")

        _prompt_budget_finalize_started = time.perf_counter()
        _budget_component_timings: dict[str, float] = {}
        _budget_component_started = time.perf_counter()
        result = budget.assemble()
        _budget_component_timings["assemble_ms"] = round(
            (time.perf_counter() - _budget_component_started) * 1000.0, 3,
        )
        import logging as _log
        _log.getLogger(__name__).debug(budget.budget_report())
        _budget_component_started = time.perf_counter()
        budget.save_async()
        _budget_component_timings["save_enqueue_ms"] = round(
            (time.perf_counter() - _budget_component_started) * 1000.0, 3,
        )
        _budget_component_started = time.perf_counter()
        if source_receipts is not None:
            _workspace_selection = budget.selection_receipt(
                "global_workspace_context", "global_workspace",
            )
            _workspace_contribution_receipt = _workspace_context_contribution_receipt(
                _workspace_context_by_source, result, _workspace_selection, _gw_frag,
                suppressed_fields=_workspace_context_suppressed_fields,
            )
            if suppress_current_workspace_focus:
                _workspace_contribution_receipt["focus_suppressed"] = True
                _workspace_contribution_receipt["scope_reason"] = (
                    "prior_exchange_is_the_focus_followup_referent"
                )
            elif not _workspace_focus_allowed:
                _workspace_contribution_receipt["focus_suppressed"] = True
                _workspace_contribution_receipt["scope_reason"] = (
                    _workspace_focus_freshness_reason
                )
            _workspace_contribution_receipt["focus_age_cycles"] = (
                _workspace_focus_age_cycles
            )
            source_receipts.append(_workspace_contribution_receipt)
            workspace_selection = budget.selection_receipt(
                "epistemic_context", "global_workspace_uncertainty",
            )
            if not include_workspace_uncertainties:
                uncertainty_status = "skipped_by_turn_scope"
                uncertainty_reason = "semantic_route_not_selected"
            else:
                uncertainty_status = (
                    "injected" if workspace_selection["selected"] else
                    "omitted_by_prompt_budget" if workspace_selection["registered"] else
                    "empty"
                )
                uncertainty_reason = workspace_selection["reason"]
            source_receipts.append({
                "stage": "global_workspace_uncertainty_context",
                "status": uncertainty_status,
                "context_included": bool(
                    include_workspace_uncertainties and workspace_selection["selected"]
                ),
                "scope_reason": uncertainty_reason,
                "budget_reason": workspace_selection["reason"],
                "budget_tokens": _safe_profile_count(workspace_selection["tokens"]),
            })
            for candidate in _profile_context_candidates:
                fragment = str(candidate.pop("fragment", "") or "")
                source_status = str(candidate.pop("source_status", "unavailable"))
                category, source = (
                    ("user_model", "behavioral_user_model")
                    if candidate["type"] == "behavioral_user_model_context_receipt"
                    else ("preferences", "communication")
                )
                selection = budget.selection_receipt(category, source)
                candidate["budget_reason"] = selection["reason"]
                candidate["context_included"] = bool(selection["selected"])
                if source_status in {"failed", "unavailable"}:
                    candidate["status"] = source_status
                elif not fragment:
                    candidate["status"] = "empty"
                else:
                    candidate["status"] = (
                        "injected" if candidate["context_included"]
                        else "omitted_by_prompt_budget"
                    )
                candidate["source_available"] = bool(candidate.get("source_available"))
                candidate["budget_tokens"] = _safe_profile_count(selection["tokens"])
                candidate["context_sha256"] = (
                    hashlib.sha256(
                        fragment.encode("utf-8", errors="replace")
                    ).hexdigest() if fragment else ""
                )
                source_receipts.append(candidate)
        _budget_component_timings["receipt_build_ms"] = round(
            (time.perf_counter() - _budget_component_started) * 1000.0, 3,
        )
        if source_receipts is not None:
            source_receipts.append({
                "stage": "prompt_context_component_timings",
                "type": "prompt_context_component_timing_receipt",
                "status": "measured",
                "measurement": "sequential elapsed time by named code segment; includes nested calls",
                "overall_ms": round(
                    max(0.0, time.perf_counter() - _prompt_context_started) * 1000.0, 3,
                ),
                "budget_finalize_ms": round(
                    max(0.0, time.perf_counter() - _prompt_budget_finalize_started) * 1000.0, 3,
                ),
                "components_ms": dict(_prompt_component_timings),
                "budget_components_ms": dict(_budget_component_timings),
                "workspace_snapshot": dict(_workspace_snapshot_timing),
            })
        return result

    def prepare_response_context(
        self, user_input: str, user_id: str = "default", turn_id: str = "",
        semantic_turn_kind: Optional[dict[str, Any]] = None,
    ) -> dict[str, Any]:
        """Run pre-generation predictive stages for a streamed chat turn.

        Interactive chat streams through PersonaBridge and does not enter
        ``_call_ai_system``. This method makes the predictive models' pre-action
        recording, advisories and prospective deliberation available to that
        path so the later ``_post_interaction`` can resolve the same turn.
        """
        result: dict[str, Any] = {
            "action_type": None,
            "pcm_status": "unavailable",
            "pcm_advisory": "",
            "wsdm_status": "unavailable",
            "wsdm_narrative": "",
            "prospective_status": "not_applicable",
            "prospective_advisory": "",
        }
        loop = getattr(self, "_loop", None)
        ensure_predictive_models = getattr(loop, "ensure_predictive_models", None) if loop else None
        if callable(ensure_predictive_models):
            pcm, wsdm = ensure_predictive_models()
        else:
            pcm = getattr(loop, "_consequence_model", None) if loop else None
            wsdm = getattr(loop, "_world_self_dynamics", None) if loop else None
        interaction_n = int(getattr(getattr(self, "ai_system", None), "_interaction_count", 0) or 0)
        action = None

        if (
            isinstance(semantic_turn_kind, dict)
            and semantic_turn_kind.get("status") == "classified"
            and str(semantic_turn_kind.get("kind") or "").strip().casefold()
            == "current_observation"
        ):
            # A current sensor/perception report has no practical consequence
            # to predict. Record a deliberate scope skip so post-turn outcome
            # handling does not mistake the absent pending transition for loss.
            result.update({
                "pcm_status": "skipped_current_observation_scope",
                "wsdm_status": "skipped_current_observation_scope",
                "prospective_status": "skipped_current_observation_scope",
                "semantic_turn_kind": "current_observation",
            })
            return result

        if pcm is not None:
            try:
                action = pcm.classify(
                    user_input, semantic_turn_kind=semantic_turn_kind,
                )
                if not action:
                    result["pcm_status"] = "skipped_unclassified_turn"
                    result["prospective_status"] = "skipped_unclassified_turn"
                    result["wsdm_status"] = "skipped_unclassified_turn"
                    return result
                state_before = pcm.read_state()
                pcm.record_action(
                    action, state_before, interaction_n=interaction_n,
                    turn_id=turn_id,
                )
                result["action_type"] = action
                result["pcm_status"] = "prepared"
                result["pcm_advisory"] = str(
                    pcm.predict_and_advise(
                        user_input, state_before, turn_id=turn_id,
                        semantic_turn_kind=semantic_turn_kind,
                    ) or ""
                )
            except Exception as exc:
                result["pcm_status"] = "failed"
                result["pcm_error"] = str(exc)[:200]
                logger.warning("[CognitiveOrganism] streaming PCM preparation failed: %s", exc)

            try:
                from cognition.prospective_deliberation import deliberate
                deliberation = deliberate(
                    pcm, wsdm, action, pcm.read_state(), user_id=user_id,
                )
                advisory = str(getattr(deliberation, "advisory", "") or "")
                result["prospective_advisory"] = advisory
                if advisory:
                    result["pcm_advisory"] = " ".join(
                        part for part in (result["pcm_advisory"], advisory) if part
                    )
                result["prospective_status"] = (
                    "completed" if deliberation is not None else "not_applicable"
                )
            except Exception as exc:
                result["prospective_status"] = "failed"
                result["prospective_error"] = str(exc)[:200]
                logger.debug("[CognitiveOrganism] prospective deliberation failed: %s", exc)
        else:
            result["prospective_status"] = "skipped_model_unavailable"

        if wsdm is not None:
            try:
                if not action and pcm is not None:
                    action = pcm.classify(
                        user_input, semantic_turn_kind=semantic_turn_kind,
                    )
                if not action:
                    result["wsdm_status"] = "skipped_unclassified_turn"
                    return result
                wsdm.record_context(
                    action_type=action,
                    user_id=user_id,
                    interaction_n=interaction_n,
                    turn_id=turn_id,
                )
                result["wsdm_status"] = "prepared"
                result["wsdm_narrative"] = str(wsdm.narrative_summary(action, user_id) or "")
            except Exception as exc:
                result["wsdm_status"] = "failed"
                result["wsdm_error"] = str(exc)[:200]
                logger.warning("[CognitiveOrganism] streaming WSDM preparation failed: %s", exc)
        return result

    def _call_ai_system(
        self,
        user_input: str,
        user_id: str,
        prompt_additions: str,
        temperature_override: float,
        **kwargs,
    ) -> str:
        """
        Call the existing LuminaCore.respond() with augmented context.
        Handles both old-style (no extra_system_context) and new-style.
        User responses always hold priority 0 in the LLM scheduler.
        """
        # v50: CognitiveBehaviorGate — enforce hard token cap based on
        # current cognitive_energy and cognitive_load.  This is a constraint,
        # not a prompt suggestion.  The LLM receives fewer tokens to generate,
        # producing shorter responses when PandoraBOX is genuinely depleted.
        _gate     = getattr(self, 'behavior_gate', None)
        _max_tok  = _gate.max_response_tokens() if _gate else 800
        if _max_tok < 800:
            kwargs.setdefault('max_tokens', _max_tok)

        # ── v53: PredictiveConsequenceModel — pre-response state recording ────
        _pcm_advisory = ""
        print("###PCM_DEBUG### entering PCM block", flush=True)
        try:
            loop = getattr(self, '_loop', None)
            pcm  = getattr(loop, '_consequence_model', None) if loop else None
            print(f"###PCM_DEBUG### loop={loop is not None} pcm={pcm is not None}", flush=True)
            if pcm:
                _state_now = pcm.read_state()
                _action    = pcm.classify(user_input)
                print(f"###PCM_DEBUG### action={_action} state={_state_now}", flush=True)
                if _action:
                    pcm.record_action(
                        _action, _state_now,
                        getattr(self.ai_system, '_interaction_count', 0),
                        turn_id=str(kwargs.get('turn_id') or ''),
                    )
                    print("###PCM_DEBUG### calling predict_and_advise", flush=True)
                    _pcm_advisory = pcm.predict_and_advise(
                        user_input, _state_now,
                        turn_id=str(kwargs.get('turn_id') or ''),
                    )
                    print(f"###PCM_DEBUG### predict_and_advise returned: {_pcm_advisory!r}", flush=True)
                    try:
                        from cognition.prospective_deliberation import deliberate
                        _wsdm_for_delib = getattr(loop, '_world_self_dynamics', None)
                        _uid_for_delib  = getattr(self, '_current_user_id', 'default')
                        _delib = deliberate(
                            pcm, _wsdm_for_delib, _action, _state_now,
                            user_id=_uid_for_delib,
                        )
                        if _delib and _delib.advisory:
                            _pcm_advisory = (
                                (_pcm_advisory + " " if _pcm_advisory else "")
                                + _delib.advisory
                            )
                    except Exception as _delib_e:
                        logger.debug(f"[CognitiveOrganism] deliberation error: {_delib_e}")
                else:
                    logger.info(
                        "[CognitiveOrganism] PCM/WSDM skipped: action category was not established"
                    )
            else:
                print("###PCM_DEBUG### pcm is falsy, skipping", flush=True)
                # Bug fix (v59): this branch had NO logging at all — an
                # entirely silent skip, indistinguishable from "the whole
                # block ran fine and just had nothing to do". A full real
                # chat session showed zero [Calibration] lines AND zero
                # exception warnings, which only makes sense if pcm itself
                # is falsy here. This will confirm it directly, and say
                # which half (loop vs loop._consequence_model) is missing.
                logger.warning(
                    f"[CognitiveOrganism] PCM not resolved this turn — "
                    f"loop={'present' if loop else 'MISSING'}, "
                    f"consequence_model={'present' if (loop and getattr(loop, '_consequence_model', None)) else 'MISSING'}"
                )
        except Exception as _pcm_block_e:
            print(f"###PCM_DEBUG### EXCEPTION in PCM block: {_pcm_block_e!r}", flush=True)
            import traceback as _tb_pcm
            traceback_str = _tb_pcm.format_exc()
            print(traceback_str, flush=True)
            # Bug fix (v59): was a bare `except Exception: pass` — zero
            # logging at any level. If pcm.classify() or pcm.record_action()
            # threw here, predict_and_advise() below would never even be
            # reached, and there'd be no trace of it anywhere.
            logger.warning(f"[CognitiveOrganism] PCM block error (pre-predict_and_advise): {_pcm_block_e}")

        # ── v56: WorldSelfDynamicsModel — context recording + world advisory ──
        _wsdm_narrative = ""
        try:
            loop  = getattr(self, '_loop', None)
            wsdm  = getattr(loop, '_world_self_dynamics', None) if loop else None
            if wsdm and locals().get("_action"):
                _uid = getattr(self, '_current_user_id', 'default')
                wsdm.record_context(
                    _action,
                    user_id = _uid,
                    interaction_n = getattr(self.ai_system, '_interaction_count', 0),
                )
                _wsdm_narrative = wsdm.narrative_summary(
                    _action, _uid
                )
        except Exception:
            pass

        _effective_additions = (
            prompt_additions
            + ("\n\n" + _pcm_advisory     if _pcm_advisory     else "")
            + ("\n\n" + _wsdm_narrative   if _wsdm_narrative   else "")
        )

        # Hold the LLM scheduler slot for the duration of the user-facing call.
        # Priority 0 = always allowed, skip_if_busy=False = never dropped.
        # This signals to background tasks (skip_if_busy=True) that LLM is occupied.
        with llm_scheduler.sync_slot(priority=0, skip_if_busy=False, caller="user_response"):
            try:
                response = self.ai_system.get_response(
                    user_input,
                    extra_system_context=_effective_additions,
                    temperature_override=temperature_override,
                    **kwargs,
                )
            except TypeError:
                augmented_input = (
                    f"[INTERNAL COGNITIVE STATE — not for direct mention]\n"
                    f"{_effective_additions}\n"
                    f"[END COGNITIVE STATE]\n\n"
                    f"{user_input}"
                )
                response = self.ai_system.get_response(augmented_input, **kwargs)

        # ── v52: IdentityConstraint — post-generation value veto ──────────────
        # Score the draft against high-weight values.  If any falls below
        # MIN_SCORE_THRESHOLD, attempt one targeted correction.  Non-fatal.
        try:
            _ice = getattr(self, '_identity_constraint', None)
            if _ice is None:
                from cognition.identity_constraint import IdentityConstraintEngine
                _dp  = getattr(self.ai_system, '_decision_policy', None)
                if _dp:
                    self._identity_constraint = IdentityConstraintEngine(
                        self.ai_system, _dp
                    )
                    _ice = self._identity_constraint

            if _ice and response:
                # Provide a correction callable that uses the LLM with a
                # single-turn correction prompt — no full context rebuild
                def _correct_fn(directive: str) -> str:
                    try:
                        return self.ai_system.get_response(
                            directive,
                            extra_system_context=prompt_additions,
                            temperature_override=max(0.3, temperature_override - 0.1),
                            **{k: v for k, v in kwargs.items() if k != 'max_tokens'},
                        ) or ""
                    except Exception:
                        return ""

                response = _ice.evaluate_and_correct(
                    response, user_input, _correct_fn,
                    user_id=getattr(self, '_current_user_id', 'default'),
                )
        except Exception as _ice_e:
            logger.debug(f"[IdentityConstraint] veto error (non-fatal): {_ice_e}")

        return response

    def _read_measured_identity_coherence(self) -> Optional[float]:
        """Return the startup coherence sample used to detect later transitions."""
        try:
            state = getattr(
                getattr(self.ai_system, "self_concept", None), "_state", None,
            )
            if getattr(state, "coherence_status", None) != "measured":
                return None
            value = float(getattr(state, "coherence", float("nan")))
            return value if math.isfinite(value) else None
        except (TypeError, ValueError, OverflowError):
            return None

    def _observe_identity_coherence(self, coherence: Any) -> bool:
        """Emit affirmation only when measured coherence enters the high state."""
        try:
            current = float(coherence)
        except (TypeError, ValueError, OverflowError):
            return False
        if not math.isfinite(current):
            return False
        with self._identity_coherence_lock:
            previous = self._last_identity_coherence
            self._last_identity_coherence = current
        return current > 0.8 and (previous is None or previous <= 0.8)

    def _post_interaction(
        self,
        user_input: str,
        response: str,
        cycle_data: Dict,
        decision: Any,
        human_interaction: bool = True,
        attention_feedback_context: Optional[Dict[str, Any]] = None,
        turn_id: str = "",
        cycle_id: Optional[int] = None,
        semantic_topic_callback=None,
        semantic_turn_kind_hint: str = "",
        profile_learning_allowed: bool = False,
        semantic_uncertainty_hint: bool = False,
        semantic_commitment_hint: bool = False,
        user_id: str = "",
        affect_interpretation_allowed: bool = True,
        durable_memory_allowed: bool = True,
    ) -> Dict[str, Any]:
        """Post-response processing: evaluate, learn, update state."""
        durable_memory_allowed = bool(durable_memory_allowed)
        durable_scope_receipt: Dict[str, Any] = {
            "scope": "durable" if durable_memory_allowed else "ephemeral_only",
            "suppressed": not durable_memory_allowed,
            "suppressed_writers": [],
        }

        def _record_scope_suppression(writer: str) -> None:
            if not durable_memory_allowed and writer not in durable_scope_receipt["suppressed_writers"]:
                durable_scope_receipt["suppressed_writers"].append(writer)

        self._last_interaction_ts = time.time()
        interaction_pressure_receipt: Dict[str, Any] = {
            "type": "interaction_pressure_receipt",
            "status": "unavailable",
            "turn_id": str(turn_id or ""),
            "affect_eligible": False,
        }

        # ── WORKSPACE BIAS: is the LLM following the committed focus? ────────
        # This is the ACTUATOR check — the LLM's real output measured against
        # the workspace's committed focus. If the LLM drifted to an unrelated
        # topic, that's an OVERRIDES event (recorded + costed + counted). This
        # is the metric that should trend DOWN as the bias does its job: it
        # directly quantifies "the LLM silently replacing the workspace
        # decision with an unrelated topic."
        try:
            from cognition.workspace_bias import get_workspace_bias
            _wb = get_workspace_bias(self, str(getattr(self, '_data_dir', 'data/persona')))
            _ov = _wb.check_override(response or "", context="llm_response")
            if _ov.get("checked") and _ov.get("overridden"):
                logger.info(
                    f"[CogOrganism] ⚠️ LLM OVERRIDES committed focus "
                    f"'{_ov.get('focus_text','')[:40]}' (sim={_ov['similarity']:.2f})"
                )
        except Exception as _wb_re:
            logger.debug(f"[CogOrganism] workspace-bias response check error: {_wb_re}")

        # Record the observed state transition before energy drain. User affect
        # is not a rating of the assistant response, and response wording is
        # not evidence of user engagement, so this turn remains explicitly
        # unrated in WSDM.
        wsdm_outcome_receipt = {
            "status": "unavailable",
            "turn_id": str(turn_id or "") or None,
        }
        prediction_outcome_receipt: Dict[str, Any] = {
            "status": "pending",
            "turn_id": str(turn_id or "") or None,
            "surprise_event_emitted": False,
        }
        try:
            loop  = getattr(self, '_loop', None)
            wsdm  = getattr(loop, '_world_self_dynamics', None) if loop else None
            if wsdm and durable_memory_allowed:
                _uid  = getattr(self, '_current_user_id', 'default')
                persisted = wsdm.record_outcome(
                    outcome       = "unrated",
                    user_id       = _uid,
                    response_text = response or "",
                    user_input    = user_input or "",
                    turn_id       = turn_id,
                )
                wsdm_outcome_receipt["status"] = (
                    "persisted" if persisted else "no_matching_pending_turn"
                )
                wsdm_outcome_receipt["persisted"] = bool(persisted)
            elif wsdm:
                wsdm_outcome_receipt["status"] = "skipped_by_scope"
                wsdm_outcome_receipt["persisted"] = False
                _record_scope_suppression("world_self_dynamics")
        except Exception as exc:
            wsdm_outcome_receipt.update({
                "status": "failed", "error_type": type(exc).__name__,
            })

        # Drain energy for the activity
        energy_activity = {
            "deep":   "deep_reasoning",
            "normal": "standard_reply",
            "low":    "small_talk",
        }.get(self.energy.mode(), "standard_reply")
        self.energy.drain(energy_activity)

        # v50: record interaction cost in CognitiveResourceEconomy
        try:
            _econ = getattr(getattr(self, '_loop', None), '_resource_economy', None)
            if _econ:
                _emo    = getattr(self.ai_system, 'emotional_state', None)
                _arousal = 0.7 if (_emo and getattr(_emo, 'overall_arousal', 0.5) > 0.65) else 0.4
                _length_factor = min(1.0, len(user_input) / 400)
                _impact  = 0.3 + 0.4 * _arousal + 0.3 * _length_factor
                _econ.record_interaction(impact=_impact)
                # Cost the LLM call with richer model:
                # complexity proxy = input length + question markers + retrieval depth
                _resp_tokens   = max(50, int(len(response.split()) * 1.3))
                _prompt_tokens = max(50, int(len(user_input.split()) * 1.3))
                _complexity    = min(1.0,
                    0.3 * _length_factor
                    + 0.3 * (1.0 if '?' in user_input else 0.0)
                    + 0.4 * _arousal
                )
                _econ.record_llm_call(
                    tokens=_resp_tokens,
                    prompt_tokens=_prompt_tokens,
                    complexity=_complexity,
                )
                # Diagnostic (v59): confirm costs are actually landing —
                # to settle whether "pinned at 1.00 during an active batch"
                # is a restart-recovery artifact or costs silently not
                # applying. Cheap; leave in.
                logger.info(
                    f"[ResourceEconomy] post-interaction cog="
                    f"{_econ.cognitive_energy:.3f} soc={_econ.social_energy:.3f}"
                )
            else:
                logger.warning(
                    "[ResourceEconomy] _econ not resolved — interaction cost "
                    "NOT applied this turn (self._loop._resource_economy missing)"
                )
        except Exception:
            pass

        # Meta-cognitive evaluation
        eval_result = self.meta_cognition.post_response_eval(
            response=response,
            user_input=user_input,
            emotional_state=cycle_data.get("emo_values", {}),
        )

        # Phase 6.16 — closes Phase A's stated gap: symbol absorption was
        # wired for AutonomousReflection (v108) but never for MetaCognition,
        # even though Phase A's own success criterion names both. Real
        # text field used: suggested_improvement (MetaEvaluation's only
        # free-text field) — not the numeric scores, which aren't
        # self-referential prose the absorber's patterns could match.
        if eval_result and eval_result.suggested_improvement:
            try:
                from cognition.symbol_system import get_symbol_system
                from cognition.reflection_absorber import absorb_reflection
                absorb_reflection(
                    eval_result.suggested_improvement, get_symbol_system(self),
                    source="meta_cognition",
                )
            except Exception as e:
                logger.debug(f"[CognitiveOrganism] MetaCognition symbol absorption failed (non-fatal): {e}")

        # ── v34: Record response for emotional suppression detection ─────────
        try:
            self.meta_interrupt.record_response(
                response_text     = response or "",
                emotion_snapshot  = cycle_data.get("emo_values", {}),
            )
        except Exception:
            pass

        # ── Real-time semantic extraction into Global Workspace ──────────────
        # A source-recall request is an interaction act (retrieve what was said
        # before), not evidence that the requested words are a current topic of
        # interest. Keep episodic response memory above, but do not promote the
        # control/retrieval wording into semantic topics or CAG.
        semantic_topic_receipt = {
            "status": "not_attempted",
            "turn_id": str(turn_id or "") or None,
        }
        semantic_topic_future = None
        if cycle_id is None and isinstance(cycle_data, dict):
            cycle_id = cycle_data.get("cycle_id")
        if cycle_id is None:
            internal_loop = getattr(self, "_loop", None)
            cycle_id = getattr(internal_loop, "_slow_cycle_count", None) if internal_loop else None
        if not durable_memory_allowed:
            # The extractor persists source-derived concepts. A temporary turn
            # remains in session history, but must not become a lasting topic.
            semantic_topic_receipt.update({
                "status": "skipped_by_scope",
                "reason": "ephemeral_only",
                "persisted": False,
            })
            _record_scope_suppression("semantic_topic_learning")
        else:
            try:
                semantic_topic_future = self._semantic_extractor.extract_async(
                    user_input=user_input or "",
                    response=response or "",
                    workspace=self.workspace,
                    observation_role=("user_topic" if human_interaction else "peer_topic"),
                    turn_id=turn_id,
                    **({"cycle_id": cycle_id} if cycle_id is not None else {}),
                    completion_callback=semantic_topic_callback,
                    turn_kind_hint=semantic_turn_kind_hint,
                    profile_claim_candidate_hint=bool(
                        human_interaction and profile_learning_allowed
                        and str(semantic_turn_kind_hint or "").strip().casefold()
                        in {"topic", "feedback", "instruction"}
                    ),
                    **({"uncertainty_candidate": True} if (
                        bool(semantic_uncertainty_hint) and bool(human_interaction)
                    ) else {}),
                    goal_commitment_candidate=(
                        bool(semantic_commitment_hint) and bool(human_interaction)
                    ),
                    user_id=(user_id if human_interaction else ""),
                    affect_interpretation_allowed=bool(affect_interpretation_allowed),
                )
                semantic_topic_receipt.update({
                    "status": "queued",
                    "reason": "semantic_intent_classification",
                })
            except Exception as exc:
                semantic_topic_receipt.update({
                    "status": "failed",
                    "reason": type(exc).__name__,
                })

        # ── Emit identity events via EventBus ───────────────────────────────
        try:
            from core.cognitive_event_bus import IDENTITY_THREATENED, IDENTITY_AFFIRMED
            sc = getattr(self.ai_system, 'self_concept', None)
            if sc:
                state = getattr(sc, '_state', None)
                if state and getattr(state, 'coherence_status', None) == 'measured':
                    coherence = getattr(state, 'coherence', None)
                    identity_affirmation_transition = self._observe_identity_coherence(
                        coherence
                    )
                    if isinstance(coherence, (int, float)) and coherence < 0.5:
                        # Rate-limit: emit at most once every 5 minutes
                        import time as _t
                        _now = _t.time()
                        _last = getattr(self, '_last_identity_threatened_emit', 0.0)
                        if _now - _last >= 300:
                            self.event_bus.emit(IDENTITY_THREATENED, {
                                "belief":   "measured identity coherence",
                                "severity": 1.0 - coherence,
                                "turn_id": str(turn_id or ""),
                                "cycle_id": cycle_data.get("cycle_id") if isinstance(cycle_data, dict) else None,
                            }, source="self_concept")
                            self._last_identity_threatened_emit = _now
                    elif (
                        isinstance(coherence, (int, float))
                        and coherence > 0.8
                        and identity_affirmation_transition
                    ):
                        self.event_bus.emit(IDENTITY_AFFIRMED, {
                            "coherence": coherence,
                            "significance": min(1.0, max(0.0, (coherence - 0.8) / 0.2)),
                            "turn_id": str(turn_id or ""),
                            "cycle_id": cycle_data.get("cycle_id") if isinstance(cycle_data, dict) else None,
                        }, source="self_concept")
        except Exception:
            pass

        # Do not score drive outcomes from the assistant's own prose. Response
        # length and punctuation are not evidence that the user was helped or
        # that curiosity was satisfied; explicit user feedback and measured
        # downstream outcomes are handled by their own evidence paths.

        _report = self.homeostasis.last_report()
        logger.debug(
            f"[CognitiveOrganism] Post-interaction complete. "
            f"Energy={self.energy.level():.1f}, "
            + (f"Homeostasis={_report.homeostasis_score:.2f}" if _report else "Homeostasis=n/a")
        )

        # ── v3: Record novelty; only independently validated outcomes may
        # feed a surprise signal into workspace learning. ─────────────────
        try:
            from core.cognitive_event_bus import SURPRISE_DETECTED  # import before use
            # Keep the completed response for topic novelty extraction. Its
            # register is not an outcome label for the user's input intent.
            self.predictive_mind.store_response(response)
            result = self.predictive_mind.evaluate({
                'user_text':       user_input,
                'current_emotion': self._read_emotion_state(),
            }, record_topic=durable_memory_allowed)
            event_data = _validated_prediction_event_data(result)
            if event_data is None:
                prediction_outcome_receipt.update({
                    "status": (
                        "unmeasured_no_independent_outcome" if result is None
                        else "rejected_missing_validated_evidence"
                    ),
                    "result_evidence_status": str(
                        getattr(result, "evidence_status", "unavailable")
                    )[:48] if result is not None else "unavailable",
                })
            else:
                prediction_outcome_receipt.update({
                    "status": "validated_outcome",
                    "evidence_ref": event_data["evidence_ref"],
                    "outcome_scope": event_data["outcome_scope"],
                    "error_level": event_data["error_level"],
                })
                sig = self.predictive_mind.workspace_signal(result)
                if sig:
                    self.workspace.broadcast(
                        source=sig['source'],
                        content=sig['content'],
                        priority=sig['priority'],
                    )
                # Only a measured, same-domain outcome can become a surprise
                # event or affect appraisal. Heuristic mismatches stay unscored.
                if event_data["error_level"] > 0.0:
                    prediction_error = result
                    event_data.update({
                        "turn_id":     str(turn_id or ""),
                        "cycle_id":    cycle_data.get("cycle_id") if isinstance(cycle_data, dict) else None,
                    })
                    event, handlers_called = self.event_bus.emit_with_receipt(
                        SURPRISE_DETECTED, event_data, source="predictive_mind",
                    )
                    prediction_outcome_receipt.update({
                        "surprise_event_emitted": True,
                        "source_event_id": event.event_id,
                        "handlers_called": int(handlers_called),
                        "affect_outcome": event.payload.get("affect_outcome"),
                    })
            if not durable_memory_allowed:
                prediction_outcome_receipt.update({
                    "status": "skipped_by_scope",
                    "surprise_event_emitted": False,
                })
                _record_scope_suppression("predictive_topic_registry")
        except Exception as exc:
            prediction_outcome_receipt.update({
                "status": "evaluation_failed",
                "error_type": type(exc).__name__,
            })

        # ── PressureSystem: interaction event, not assumed insight ─────────
        try:
            # Contact can satisfy some social/expression pressure. A completed
            # answer alone does not prove that uncertainty was resolved.
            interaction_pressure_receipt = self.pressure.record_interaction(
                turn_id=str(turn_id or ""), cycle_id=cycle_id,
            )
            # Prediction error → epistemic pressure
            if 'prediction_error' in locals() and prediction_error is not None:
                err_lvl = (
                    prediction_error.get('error_level', 0.0)
                    if isinstance(prediction_error, dict)
                    else getattr(prediction_error, 'error_level', 0.0)
                )
                self.pressure.record_prediction_error(float(err_lvl))
        except Exception:
            pass

        # ── Keep global narrative identity free of user chat content ───────
        # User utterances belong to their selected profile and memory. The
        # global narrative arc is injected into every user's prompt, so a
        # conversation must not become a global autobiographical chapter.
        try:
            ic = getattr(self.ai_system, '_interaction_count', 0)
            self.narrative_identity.check_auto_milestones(ic)
        except Exception:
            pass
        # ── WorldModel: update the human profile, never a peer's profile ──
        try:
            from cognition.profile_flow import update_behavioral_user_profile
            world_profile_update = update_behavioral_user_profile(
                getattr(self, "world_model", None),
                user_id=getattr(self, '_current_user_id', 'default'),
                user_text=user_input,
                response=response,
                emotion=self._read_emotion_state(),
                human_interaction=human_interaction,
                durable_memory_allowed=durable_memory_allowed,
                # User topic entries now come from the async semantic
                # extractor's source-grounded concepts. Do not re-tokenize
                # this turn with WorldModel's language-specific stop-word
                # list. Keep this immediate receipt limited to interaction
                # dynamics/style; semantic topics are persisted by the
                # correlated completion callback below.
                learn_semantic_profile=False,
            )
            if not durable_memory_allowed:
                _record_scope_suppression("world_model_profile")
        except Exception as exc:
            world_profile_update = {
                "status": "failed", "changed": False,
                "error_type": type(exc).__name__,
            }
            logger.warning("WorldModel profile update failed: %s", exc)

        # ── CognitiveValidator: check response-cognition alignment ─────────
        _validator_score = None
        try:
            val_result = self.cognitive_validator.validate(response)
            _surface_proxy_score = float(val_result.overall_score)
            if val_result.misaligned:
                logger.debug(
                    f"[CognitiveOrganism] low lexical surface-proxy "
                    f"(score={_surface_proxy_score:.2f}; not a quality verdict): {val_result.notes}"
                )
        except Exception:
            pass

        # ── Self-correction: learn from explicit corrections asynchronously ─
        # The operation is local and bounded; it never adds an LLM call to chat.
        _correction_result = None
        try:
            if durable_memory_allowed:
                _correction_result = self._self_correction.observe(
                    user_input=user_input,
                    response=response,
                    validator_score=_validator_score,
                    cycle_id=getattr(self, "_interaction_count", None),
                )
            else:
                _record_scope_suppression("self_correction_rules")
        except Exception as _sc_err:
            logger.debug("[CognitiveOrganism] self-correction failed (non-fatal): %s", _sc_err)

        try:
            self._cognitive_restructuring.observe_turn(_correction_result, _validator_score)
        except Exception as _cr_err:
            logger.debug("[CognitiveOrganism] restructuring observation failed (non-fatal): %s", _cr_err)

        # Evidence-backed self model: record only consequential events. This
        # keeps autobiographical continuity tied to observable corrections or
        # measured misalignment instead of turning every conversation into a
        # flattering identity claim.
        try:
            if durable_memory_allowed:
                self.identity_grounding.record_interaction_evidence(
                    user_input=user_input,
                    response=response,
                    validator_score=_validator_score,
                    correction=_correction_result,
                    turn_id=turn_id,
                )
            else:
                _record_scope_suppression("identity_grounding")
        except Exception as _ig_err:
            logger.debug("[CognitiveOrganism] identity evidence update failed (non-fatal): %s", _ig_err)

        # ── Observatory: record response + tick metrics ────────────────────
        try:
            if self.observatory:
                self.observatory.record_response(response)
                self.observatory.tick()
        except Exception:
            pass

        # ── ArchitectureMonitor: periodic health check ─────────────────────
        try:
            self.arch_monitor.check()
        except Exception:
            pass

        # ── v35: Post-response hooks for sentience enhancement layer ────────

        # Communication calibrator — score this response for clarity/concision
        if durable_memory_allowed:
            try:
                _uid = getattr(self, '_current_user_id', 'default')
                self.comm_calibrator.score_response(_uid, response or "")
            except Exception:
                pass
        else:
            _record_scope_suppression("communication_profile")

        # Active empathy — record exchange outcome
        if durable_memory_allowed:
            try:
                _uid = getattr(self, '_current_user_id', 'default')
                self.active_empathy.record_exchange(_uid, response or "")
            except Exception:
                pass
        else:
            _record_scope_suppression("active_empathy_profile")

        # Experiential learning — integrate this exchange
        if durable_memory_allowed:
            try:
                self.experiential_learning.integrate(
                    user_input  = user_input or "",
                    ai_response = response   or "",
                    context     = cycle_data,
                )
            except Exception:
                pass
        else:
            _record_scope_suppression("experiential_learning")

        # Societal awareness — record ripple outcome
        try:
            ripple = getattr(self.societal_awareness, '_pending_ripple', None)
            self.societal_awareness.record_outcome(ripple, response or "")
        except Exception:
            pass

        # Ethical reasoning — record resolution for consistency tracking
        try:
            dilemma = getattr(self.ethical_engine, '_pending_dilemma', None)
            if dilemma and durable_memory_allowed:
                self.ethical_engine.record_dilemma_resolved(
                    resolution=response[:80] if response else "",
                    lens="integrated",
                    confidence=0.65,
                )
            elif dilemma:
                _record_scope_suppression("ethical_resolution_history")
        except Exception:
            pass

        # ── v36: Refresh self-model moment post-response ──────────────────
        # The binder ran pre-response. After the response, run a lightweight
        # update to capture any state changes that occurred during generation
        # (e.g. emotional shifts from what was expressed).
        try:
            last_moment = getattr(self, 'last_experience', None)
            if last_moment is not None:
                self.self_moment.update(self, last_moment)
                self.workspace.set_self_anchor(
                    self.self_moment.current.to_anchor_content()
                )
        except Exception:
            pass

        # ── v38: Self-revision — prediction error reshapes the self ───────
        # Runs AFTER self-model update so revision has access to current phi.
        # Runs BEFORE the next turn's SelfModelInfluence.apply() so any
        # revision is already in place when the next influence cycle runs.
        try:
            pred_result = getattr(self.predictive_mind, '_last_eval_result', None)
            revision_events = self._self_revision.revise(self, pred_result)
            if revision_events:
                # Write any phi changes back to workspace anchor immediately
                self.workspace.set_self_anchor(
                    self.self_moment.current.to_anchor_content()
                )
                logger.debug(
                    f"[CognitiveOrganism] Self-revision: "
                    f"{[e.revision_type for e in revision_events]}"
                )
        except Exception as e:
            logger.debug(f"[CognitiveOrganism] Self-revision failed (non-fatal): {e}")

        # ── v46: Emotional memory — record significant emotional traces ────
        try:
            _uid = getattr(self, '_current_user_id', 'default')
            self.emotional_memory.record_from_interaction(
                user_input  = user_input or "",
                ai_response = response   or "",
                user_id     = _uid,
                turn_id     = str(turn_id or ""),
                durable_memory_allowed=durable_memory_allowed,
            )
        except Exception:
            pass

        # ── v46: Preference — feed curiosity stimulations into preference ──
        try:
            cur_state = getattr(self.curiosity, '_state', None)
            if cur_state:
                for topic, score in list(
                    getattr(cur_state, 'scores', {}).items()
                )[:5]:
                    if score > 0.55:
                        self.preference_engine.on_curiosity_stimulation(
                            topic, amount=score
                        )
        except Exception:
            pass

        # ── v46: Skill registry — learn only from a completed exchange ─────
        # _post_interaction runs in PersonaBridge's executor. observe_interaction
        # adds another short queue boundary, so matching, JSON persistence and
        # optional depth enrichment never sit on the visible response path.
        try:
            # A clear correction/validation in this turn is delayed evidence
            # about the previous answer; neutral follow-ups are never scored.
            if durable_memory_allowed:
                self.skill_registry.observe_user_followup(user_input or "")
                self.skill_registry.observe_interaction(
                    user_input=user_input or "",
                    response=response or "",
                )
            else:
                _record_scope_suppression("skill_interaction_memory")
        except Exception:
            pass

        # ── v47: Autonomous experiment — record interaction measurement ────
        try:
            loop     = getattr(self, '_loop', None)
            auto_exp = getattr(loop, '_auto_experiment', None) if loop else None
            if auto_exp and durable_memory_allowed:
                auto_exp.record_interaction(
                    user_input = user_input or "",
                    response   = response   or "",
                    context    = cycle_data,
                )
            elif auto_exp:
                _record_scope_suppression("autonomous_experiment_exchange")
        except Exception:
            pass

        # Resolve the PCM snapshot after post-turn costs and state updates.
        # Capturing earlier (before energy/economy accounting) paired the turn
        # with its pre-cost state, yielding identical before/after vectors and
        # teaching the model a zero-delta consequence for every response.
        pcm_outcome_receipt = {
            "status": "not_recorded",
            "turn_id": str(turn_id or ""),
        }
        try:
            pcm = getattr(getattr(self, '_loop', None), '_consequence_model', None)
            pending_pcm = (
                pcm.pending_transition(turn_id=turn_id) if pcm else None
            )
            if pending_pcm is not None:
                action_type, state_before, _interaction_n = pending_pcm
                state_after = pcm.read_state()
                persisted = pcm.record_outcome(
                    state_after,
                    outcome="unrated",
                    outcome_source="unattributed",
                    response_text=response or "",
                    turn_id=turn_id,
                    attention_weights_at_turn=(
                        attention_feedback_context.get("weights")
                        if attention_feedback_context else None
                    ),
                    attention_context_key_at_turn=(
                        attention_feedback_context.get("context_key", "")
                        if attention_feedback_context else ""
                    ),
                )
                pcm_outcome_receipt = {
                    "status": "persisted" if persisted else "persistence_failed",
                    "turn_id": str(turn_id or ""),
                    "action_type": str(action_type),
                    "state_before": list(state_before),
                    "state_after": list(state_after),
                    "delta": [round(float(after) - float(before), 4)
                              for before, after in zip(state_before, state_after)],
                    "response_hash": pcm._response_hash(response or ""),
                }
            elif pcm is None:
                pcm_outcome_receipt["status"] = "unavailable"
            else:
                pcm_outcome_receipt["status"] = "no_pending_transition"
        except Exception as exc:
            pcm_outcome_receipt["status"] = "capture_failed"
            pcm_outcome_receipt["error_type"] = type(exc).__name__
            logger.warning("[CognitiveOrganism] PCM post-turn outcome capture failed: %s", exc)

        return {
            "world_model_profile_update": world_profile_update,
            "world_self_dynamics_outcome": wsdm_outcome_receipt,
            "predictive_outcome": prediction_outcome_receipt,
            "pcm_outcome": pcm_outcome_receipt,
            "semantic_topic_learning": semantic_topic_receipt,
            "interaction_pressure": interaction_pressure_receipt,
            "durable_memory_scope": durable_scope_receipt,
            "_semantic_topic_future": semantic_topic_future,
        }

    def _read_emotion_state(self) -> str:
        """Return a simple emotion label for predictive_mind / narrative_identity."""
        try:
            ems = self.ai_system.emotional_state
            if hasattr(ems, 'get_current_values'):
                vals = ems.get_current_values()
                if vals:
                    dominant = max(vals, key=vals.get)
                    return dominant
            if hasattr(ems, 'valence'):
                v = str(ems.valence).lower()
                if 'pos' in v:   return 'positive'
                if 'neg' in v:   return 'negative'
        except Exception:
            pass
        return 'neutral'

    def _get_emotion_values(self) -> Dict[str, float]:
        """Extract emotion float dict from EmotionalStateManager."""
        try:
            ems = self.ai_system.emotional_state
            # Primary: use get_current_values() which applies decay correctly
            if hasattr(ems, "get_current_values"):
                return ems.get_current_values()
            # Secondary: direct dict access (attr is .emotions, not ._emotions)
            if hasattr(ems, "emotions"):
                return {name: e.value for name, e in ems.emotions.items()}
        except Exception:
            pass
        return {}

    def _get_identity_stability(self) -> float:
        """Return measured temporal stability, or neutral when unmeasured."""
        try:
            sc = self.ai_system.self_concept
            # ._state is the correct attr (SelfConceptSystem stores as self._state)
            state = getattr(sc, "_state", None) or getattr(sc, "state", None)
            if state is not None and getattr(state, "stability_status", None) == "measured":
                value = getattr(state, "stability", None)
                if isinstance(value, (int, float)) and 0.0 <= value <= 1.0:
                    return float(value)
        except Exception:
            pass
        return 0.5

    def _get_contradiction_count(self) -> int:
        """Count unresolved contradictions."""
        try:
            handler = self.ai_system.liberty_contradiction
            if handler and hasattr(handler, "pending_confrontations"):
                return len(handler.pending_confrontations)
        except Exception:
            pass
        return 0

    def _get_goal_satisfaction(self) -> float:
        """Get average goal satisfaction from GoalSystem."""
        try:
            gs = self.ai_system.liberty_goals
            if gs and hasattr(gs, "goals") and gs.goals:
                vals = [g.satisfaction for g in gs.goals.values()]
                return sum(vals) / len(vals)
        except Exception:
            pass
        return 0.6

    def _collect_tension_inputs(
        self,
        emotion_values: Optional[Dict] = None,
        identity_stability: Optional[float] = None,
        contradiction_count: Optional[int] = None,
        goal_satisfaction: Optional[float] = None,
        interaction_recency_seconds: float = 0.0,
    ) -> Dict:
        """Collect tension engine inputs, using live state if not provided."""
        return {
            "emotion_values":              emotion_values or self._get_emotion_values(),
            "identity_stability":          identity_stability if identity_stability is not None
                                           else self._get_identity_stability(),
            "contradiction_count":         contradiction_count if contradiction_count is not None
                                           else self._get_contradiction_count(),
            "goal_satisfaction":           goal_satisfaction if goal_satisfaction is not None
                                           else self._get_goal_satisfaction(),
            "curiosity_global":            self.curiosity.global_level(),
            "interaction_recency_seconds": interaction_recency_seconds,
            # Approximate knowledge gaps from contradiction count — contradictions
            # represent unresolved knowledge conflicts, a good proxy for gaps
            "knowledge_gap_count":         (contradiction_count or self._get_contradiction_count()) * 2,
        }

    def _collect_homeostasis_inputs(
        self,
        emo_values: Optional[Dict] = None,
        identity_stability: Optional[float] = None,
        contradiction_count: Optional[int] = None,
        goal_satisfaction: Optional[float] = None,
    ) -> Dict:
        """Collect homeostasis evaluation inputs."""
        emo = emo_values or self._get_emotion_values()
        # Compute emotional valence: positive emotions minus negative
        valence = (
            emo.get("satisfaction", 0.5) * 0.4
            + emo.get("warmth", 0.5) * 0.3
            + emo.get("enthusiasm", 0.5) * 0.2
            - emo.get("anxiety", 0.0) * 0.3
            - emo.get("frustration", 0.0) * 0.2
        )
        return {
            "identity_stability":       identity_stability if identity_stability is not None
                                        else self._get_identity_stability(),
            "emotional_valence":        max(0.0, min(1.0, 0.5 + valence)),
            "contradiction_count":      contradiction_count if contradiction_count is not None
                                        else self._get_contradiction_count(),
            "goal_satisfaction":        goal_satisfaction if goal_satisfaction is not None
                                        else self._get_goal_satisfaction(),
            "seconds_since_interaction": time.time() - self._last_interaction_ts,
            "energy_level":             self.energy.level(),
        }

    def seconds_since_interaction(self) -> float:
        return time.time() - self._last_interaction_ts

    # ── Inspection / debug ────────────────────────────────────────────────────

    def full_state_summary(self) -> Dict[str, Any]:
        """Return a complete snapshot of all subsystem states."""
        return {
            "energy":         self.energy.summary(),
            "attention":      self.attention.summary(),
            "curiosity":      self.curiosity.summary(),
            "tensions":       self.tension_engine.summary(),
            "semantic_memory": self.semantic_memory.summary() if hasattr(self, 'semantic_memory') else {},
            "goal_ecology":   self.goal_ecology.summary(),
            "homeostasis":    self.homeostasis.summary(),
            "meta_cognition": self.meta_cognition.summary(),
        }
