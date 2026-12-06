"""Structured, inspectable reasoning for committed cognitive intentions.

This module records concise deliberation summaries, not hidden token-level
model reasoning. It records available operation hypotheses and preserves the
evidence, uncertainty and sequence the planner actually used. Until outcomes
are independently measured per planner operation, it does not transfer broad
conversation-class dynamics into operation-specific predictions.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import RLock
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

SAVE_PATH = "data/persona/reasoning_episodes.json"
MAX_EPISODES = 200

# These are transparent fallback heuristics, not learned performance data.
# WSDM records interaction-level conversational classes and broad state deltas;
# it does not contain matched outcomes for these planner operations. Mapping
# e.g. ``memory_recall`` to ``analytical`` would transfer unrelated evidence.
OPERATION_PRIORS = {
    "memory_recall": (0.02, 0.025, 0.38),
    "self_question": (0.05, 0.040, 0.34),
    "bisociative_hypothesis": (0.07, 0.050, 0.28),
    "web_search": (0.08, 0.065, 0.32),
    "user_question": (0.03, 0.060, 0.42),
}


@dataclass
class ReasoningEvidence:
    source: str
    claim: str
    confidence: float


@dataclass
class ReasoningHypothesis:
    operation: str
    statement: str
    expected_cost: float
    expected_gain: float
    confidence: float
    score: float
    evidence_source: str


@dataclass
class ReasoningEpisode:
    id: str
    intention_id: str
    question: str
    evidence: List[ReasoningEvidence]
    hypotheses: List[ReasoningHypothesis]
    selected_operation: str
    recommended_sequence: List[str]
    conclusion: str
    decision_rationale: str
    confidence: float
    uncertainties: List[str]
    confidence_semantics: str = (
        "uncalibrated decision-support score from operation priors; not probability"
    )
    status: str = "decided"
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    outcomes: List[Dict[str, Any]] = field(default_factory=list)
    initial_confidence: float = 0.0
    # Workspace uncertainty records are independent source records. Keep their
    # IDs on the originating episode so downstream receipts can cite them
    # without collapsing or implicitly resolving any source.
    uncertainty_sources: List[Dict[str, Any]] = field(default_factory=list)
    operation_selection: Dict[str, Any] = field(default_factory=dict)
    planning_cycle_id: Optional[int] = None
    goal_source_cycle_id: Optional[int] = None
    source_turn_id: str = ""


class IntentionReasoner:
    """Record candidate operations and learn only from measured effects."""

    def _resolve_planning_cycle_id(self, planning_cycle_id: Optional[int]) -> Optional[int]:
        """Return the cycle that produced this decision, never the goal's origin.

        A goal's ``created_cycle`` is causal source provenance, not the cycle
        in which this deliberation ran. When a caller omits the current cycle,
        use the owning internal loop's live counter if available; otherwise
        preserve the missing value instead of relabeling the source cycle.
        """
        candidate = planning_cycle_id
        if candidate is None:
            loop = getattr(self._organism, "_loop", None)
            candidate = getattr(loop, "_slow_cycle_count", None) if loop else None
        if isinstance(candidate, bool):
            return None
        try:
            resolved = int(candidate) if candidate is not None else None
        except (TypeError, ValueError, OverflowError):
            return None
        if resolved is None or resolved < 0:
            return None
        if isinstance(candidate, float) and not candidate.is_integer():
            return None
        return resolved

    def __init__(self, organism: Any, path: str = SAVE_PATH, *, operation_llm: Any = None):
        self._organism = organism
        self._path = Path(path)
        candidates = (
            operation_llm,
            getattr(organism, "goal_operation_llm", None),
            getattr(getattr(organism, "ai_system", None), "goal_operation_llm", None),
            getattr(getattr(organism, "ai_system", None), "llm", None),
        )
        self._operation_llm = next(
            (
                candidate for candidate in candidates
                if callable(getattr(candidate, "generate_bare_result", None))
            ),
            None,
        )
        self._lock = RLock()
        self._episodes: Dict[str, ReasoningEpisode] = {}
        self._archive_path = self._path.with_name(f"{self._path.stem}_archive.jsonl")
        self._archived_episode_ids = self._load_archive_ids()
        self._load()

    def deliberate(
        self, goal: Any, operations: List[str], *,
        planning_cycle_id: Optional[int] = None,
    ) -> ReasoningEpisode:
        planning_cycle_id = self._resolve_planning_cycle_id(planning_cycle_id)
        goal_id = str(getattr(goal, "id", "unknown"))
        topic = str(getattr(goal, "topic", "an unresolved goal"))
        origin = str(getattr(goal, "origin", "unknown"))
        goal_source_cycle_id = (
            getattr(goal, "source_cycle_id", None)
            if getattr(goal, "source_cycle_id", None) is not None
            else getattr(goal, "created_cycle", None)
        )
        source_turn_id = str(getattr(goal, "source_turn_id", "") or "")
        # ``cycle_id`` on uncertainty records denotes the deliberation event.
        # Keep goal_source_cycle_id separately on the episode as origin lineage.
        selection_cycle_id = planning_cycle_id
        context = self._read_context()

        evidence = [
            ReasoningEvidence(
                source="goal_engine",
                claim=f"The active goal originates from {origin} and concerns: {topic}",
                confidence=float(getattr(goal, "priority", 0.5)),
            )
        ]
        if context:
            evidence.extend([
                ReasoningEvidence(
                    source="resource_economy",
                    claim=f"Current cognitive energy is {context[0]:.2f}",
                    confidence=1.0,
                ),
                ReasoningEvidence(
                    source="relational_state",
                    claim=f"Current user trust context is {context[5]:.2f}",
                    confidence=0.8,
                ),
            ])

        from cognition.goal_operation_semantics import rank_goal_operations
        operation_selection = rank_goal_operations(
            topic,
            operations,
            llm=self._operation_llm,
            cycle_id=selection_cycle_id,
            turn_id=source_turn_id or None,
        )
        ranked_operations = list(operation_selection.get("sequence") or operations)
        hypotheses = [self._evaluate(operation, context) for operation in ranked_operations]

        # Recall is an evidential prerequisite, not merely another competing
        # tactic. Keep it first; preserve the caller's declared order otherwise.
        sequence: List[str] = []
        if "memory_recall" in operations:
            sequence.append("memory_recall")
        sequence.extend(operation for operation in ranked_operations if operation not in sequence)

        selected = sequence[0] if sequence else operations[0]
        selected_hypothesis = next(
            item for item in hypotheses if item.operation == selected
        )
        mean_confidence = sum(item.confidence for item in hypotheses) / max(1, len(hypotheses))
        uncertainties: List[str] = []
        selection_status = operation_selection.get("status")
        if selection_status == "planned":
            uncertainties.append(
                "No independently measured outcomes are matched to these planner operations; semantic selection is not evidence of objective progress"
            )
        elif selection_status == "single_candidate":
            uncertainties.append(
                "Only one eligible operation was available; its execution is not evidence of objective progress"
            )
        else:
            uncertainties.append(
                "No independently measured outcomes are matched to these planner operations; registered candidate order is used as fallback"
            )
        uncertainties.append(
            "Operation-prior support scores are unvalidated; they are not calibrated probabilities or action-effect evidence"
        )
        if mean_confidence < 0.5:
            uncertainties.append("The decision-support score is low and is not a calibrated probability")
        selection_succeeded = selection_status in {"planned", "single_candidate"}
        if not selection_succeeded:
            uncertainties.append(
                "Goal-to-operation language-model planning is unavailable or unverified; registered candidate order is retained"
            )

        if selection_status == "planned":
            rationale = (
                f"Begin with {selected} as the evidential prerequisite; a structured "
                "language-model plan selected the available operations. Its effect on "
                "the objective has not been measured."
            )
        elif selection_status == "single_candidate":
            rationale = (
                f"Use {selected}; it is the only eligible operation, so no ranking "
                "call was needed. Its effect on the objective has not been measured."
            )
        else:
            rationale = (
                f"Begin with {selected} as the evidential prerequisite; semantic "
                "language-model planning is unavailable or unverified, so retain the "
                "registered candidate order. No action effect is claimed."
            )
        episode = ReasoningEpisode(
            id=f"reason-{uuid.uuid4().hex[:12]}",
            intention_id=f"goal:{goal_id}",
            question=f"Which sequence is most likely to make grounded progress on: {topic}?",
            evidence=evidence,
            hypotheses=hypotheses,
            selected_operation=selected,
            recommended_sequence=sequence,
            conclusion=f"Use the ordered strategy: {' -> '.join(sequence)}",
            decision_rationale=rationale,
            confidence=round(mean_confidence, 3),
            uncertainties=uncertainties,
            initial_confidence=round(mean_confidence, 3),
            operation_selection=operation_selection,
            planning_cycle_id=planning_cycle_id,
            goal_source_cycle_id=goal_source_cycle_id,
            source_turn_id=source_turn_id,
        )
        episode.operation_selection = {
            **episode.operation_selection,
            "planning_cycle_id": planning_cycle_id,
            "goal_source_cycle_id": goal_source_cycle_id,
            "source_turn_id": source_turn_id or None,
        }
        # Persist the episode before publishing its independent workspace
        # sources. If the process stops between the two writes, _load can
        # recover the exact IDs from the deterministic source_ref.
        with self._lock:
            self._episodes[episode.id] = episode
            self._prune()
            self._save_locked()
        # Keep each epistemic limitation as a separate source in the shared
        # workspace. The aggregate episode is useful for arbitration, while
        # the individual statements remain independently inspectable.
        workspace = getattr(self._organism, "workspace", None)
        record_uncertainty = getattr(workspace, "record_uncertainty", None)
        if callable(record_uncertainty):
            for index, limitation in enumerate(uncertainties):
                try:
                    receipt = record_uncertainty(
                        source_type="decision_reasoning_limit",
                        source_module="intention_reasoner",
                        source_ref=f"{episode.id}:uncertainty:{index}",
                        turn_id=source_turn_id,
                        cycle_id=selection_cycle_id,
                        question=episode.question,
                        evidence=limitation,
                        salience=max(0.0, min(1.0, 1.0 - episode.confidence)),
                    )
                    episode.uncertainty_sources.append({
                        "uncertainty_id": str(receipt.get("uncertainty_id") or ""),
                        "source_ref": f"{episode.id}:uncertainty:{index}",
                        "claim": limitation,
                        "status": str(receipt.get("status") or "unknown"),
                        "persistence_status": str(
                            receipt.get("persistence_status") or "not_reported"
                        ),
                    })
                except Exception as exc:
                    logger.debug("[IntentionReasoner] uncertainty handoff failed: %s", exc)
        with self._lock:
            self._episodes[episode.id] = episode
            self._prune()
            self._save_locked()
        logger.info(
            "[IntentionReasoner] %s | support_score_uncalibrated=%.2f | %s",
            episode.intention_id, episode.confidence, episode.conclusion,
        )
        self._broadcast(
            "intention_reasoner",
            f"[IntentionDecision] goal='{topic[:60]}'; selected={selected}; "
            f"sequence={' -> '.join(sequence)}; "
            f"operation_rank={operation_selection.get('status', 'unavailable')}; "
            f"support_score_uncalibrated={episode.confidence:.2f}",
            0.58,
        )
        if uncertainties:
            self._broadcast(
                "intention_reasoner.uncertainty",
                f"[ReasoningUncertainty] goal='{topic[:60]}'; {uncertainties[0][:120]}",
                0.64,
            )
        return episode

    def record_outcome(
        self, episode_id: str, operation: str, success: bool, result: str,
        *, effect_measured: bool = False, execution_id: str = "",
        cycle_id: Any = None, output_ref: str = "",
        consumed_output_ref: str = "",
    ) -> Optional[ReasoningEpisode]:
        """Record an action receipt; validate the reasoning only with a measured effect."""
        with self._lock:
            episode = self._episodes.get(episode_id)
            if episode is None:
                return None
            if effect_measured and episode.initial_confidence <= 0.0:
                episode.initial_confidence = episode.confidence
            episode.outcomes.append({
                "operation": operation,
                "success": bool(success) if effect_measured else None,
                "execution_success": bool(success),
                "effect_measured": bool(effect_measured),
                "result": str(result)[:240],
                "execution_id": str(execution_id or "")[:180] or None,
                "cycle_id": cycle_id,
                "output_ref": str(output_ref or "")[:180] or None,
                "consumed_output_ref": str(consumed_output_ref or "")[:180] or None,
                "uncertainty_ids": [
                    str(item.get("uncertainty_id"))
                    for item in episode.uncertainty_sources
                    if item.get("uncertainty_id")
                ],
                "observed_at": time.time(),
            })
            episode.updated_at = time.time()
            episode.status = (
                ("validated" if success else "revision_needed")
                if effect_measured else "outcome_unverified"
            )
            episode.evidence.append(ReasoningEvidence(
                source="measured_outcome" if effect_measured else "action_execution_receipt",
                claim=(
                    (f"Measured effect: {operation} succeeded: " if success else f"Measured effect: {operation} failed: ")
                    if effect_measured else
                    (f"Execution receipt: {operation} completed; target effect was not measured: "
                     if success else
                     f"Execution receipt: {operation} failed; target effect was not measured: ")
                ) + str(result)[:150],
                confidence=1.0 if effect_measured else 0.5,
            ))
            measured_outcomes = [
                item for item in episode.outcomes if item.get("effect_measured") is True
            ]
            if measured_outcomes:
                successes = sum(1 for item in measured_outcomes if item.get("success"))
                total = len(measured_outcomes)
                observed_reliability = (successes + 1.0) / (total + 2.0)
                episode.confidence = round(
                    max(0.1, min(0.95,
                        episode.initial_confidence * 0.65 + observed_reliability * 0.35
                    )),
                    3,
                )
            self._save_locked()
        self._broadcast(
            "intention_reasoner.outcome" if effect_measured else "intention_reasoner.execution_receipt",
            f"[ReasoningOutcome] intention={episode.intention_id}; "
            f"operation={operation}; execution={'success' if success else 'failure'}; "
            f"effect={'measured' if effect_measured else 'unverified'}",
            0.54 if success and effect_measured else 0.62,
        )
        return episode

    def update_decision(
        self,
        episode_id: str,
        rationale: str,
        uncertainties: List[str],
        status: str,
        *,
        execution_id: str = "",
        cycle_id: Any = None,
        turn_id: str = "",
    ) -> Optional[ReasoningEpisode]:
        """Synchronize the recorded reasoning with the planner's operative decision."""
        with self._lock:
            episode = self._episodes.get(episode_id)
            if episode is None:
                return None
            previous_uncertainties = list(episode.uncertainties)
            workspace = getattr(self._organism, "workspace", None)
            workspace_records = []
            get_workspace_state = getattr(workspace, "get_state", None)
            if callable(get_workspace_state):
                try:
                    workspace_records = list(
                        getattr(get_workspace_state(), "uncertainty_sources", []) or []
                    )
                except Exception as exc:
                    logger.debug(
                        "[IntentionReasoner] source claim lookup unavailable (%s)",
                        type(exc).__name__,
                    )
            evidence_by_ref = {
                str(item.get("source_ref") or ""): str(item.get("evidence") or "").strip()
                for item in workspace_records
                if isinstance(item, dict) and item.get("source_ref")
            }
            links_by_ref = {
                str(link.get("source_ref") or ""): link
                for link in episode.uncertainty_sources
                if link.get("source_ref")
            }
            initial_linked_claims = set()
            for link in episode.uncertainty_sources:
                claim = str(link.get("claim") or "").strip()
                source_ref = str(link.get("source_ref") or "")
                if not claim:
                    claim = evidence_by_ref.get(source_ref, "")
                if not claim and source_ref.startswith(f"{episode.id}:uncertainty:"):
                    try:
                        index = int(source_ref.rsplit(":", 1)[1])
                        claim = previous_uncertainties[index]
                    except (ValueError, IndexError):
                        claim = ""
                if claim:
                    link["claim"] = claim
                    if source_ref.startswith(f"{episode.id}:uncertainty:"):
                        initial_linked_claims.add(claim)

            requested_uncertainties = list(dict.fromkeys(
                str(item).strip() for item in uncertainties if str(item).strip()
            ))[:6]
            record_uncertainty = getattr(workspace, "record_uncertainty", None)
            for claim in requested_uncertainties:
                if claim in initial_linked_claims:
                    continue
                digest = hashlib.sha256(claim.encode("utf-8", errors="replace")).hexdigest()[:16]
                execution_ref = str(execution_id or "").strip()[:64]
                source_ref = f"{episode.id}:decision:{execution_ref or 'update'}:{digest}"
                existing_link = links_by_ref.get(source_ref)
                if existing_link and existing_link.get("uncertainty_id"):
                    continue
                link = existing_link or {
                    "uncertainty_id": "",
                    "source_ref": source_ref,
                    "claim": claim,
                    "status": "record_failed",
                    "persistence_status": "not_recorded",
                }
                if callable(record_uncertainty):
                    try:
                        receipt = record_uncertainty(
                            source_type="decision_reasoning_limit",
                            source_module="intention_reasoner",
                            source_ref=source_ref,
                            turn_id=turn_id,
                            cycle_id=cycle_id,
                            question=episode.question,
                            evidence=claim,
                            salience=max(0.0, min(1.0, 1.0 - episode.confidence)),
                        )
                        link.update({
                            "uncertainty_id": str(receipt.get("uncertainty_id") or ""),
                            "status": str(receipt.get("status") or "unknown"),
                            "persistence_status": str(
                                receipt.get("persistence_status") or "not_reported"
                            ),
                        })
                    except Exception as exc:
                        logger.warning(
                            "[IntentionReasoner] decision uncertainty handoff failed (%s)",
                            type(exc).__name__,
                        )
                if existing_link is None:
                    episode.uncertainty_sources.append(link)
                    links_by_ref[source_ref] = link
                if link["uncertainty_id"]:
                    for outcome in reversed(episode.outcomes):
                        if (
                            execution_ref
                            and str(outcome.get("execution_id") or "")[:64] == execution_ref
                        ):
                            ids = list(outcome.get("uncertainty_ids") or [])
                            if link["uncertainty_id"] not in ids:
                                ids.append(link["uncertainty_id"])
                                outcome["uncertainty_ids"] = ids
                            break
            episode.decision_rationale = str(rationale)[:500]
            episode.uncertainties = requested_uncertainties
            episode.status = status
            episode.updated_at = time.time()
            self._save_locked()
            return episode

    def get(self, episode_id: str) -> Optional[ReasoningEpisode]:
        with self._lock:
            return self._episodes.get(episode_id)

    def get_archived(self, episode_id: str) -> Optional[ReasoningEpisode]:
        """Read a pruned episode from the append-only archive without mutating it."""
        with self._lock:
            if not self._archive_path.is_file():
                return None
            try:
                with self._archive_path.open("r", encoding="utf-8") as source:
                    for line in source:
                        try:
                            archived = json.loads(line)
                        except (TypeError, ValueError):
                            continue
                        if str(archived.get("episode_id") or "") != episode_id:
                            continue
                        value = archived.get("episode")
                        if not isinstance(value, dict):
                            return None
                        value["evidence"] = [
                            ReasoningEvidence(**item) for item in value.get("evidence", [])
                        ]
                        value["hypotheses"] = [
                            ReasoningHypothesis(**item)
                            for item in value.get("hypotheses", [])
                        ]
                        value.setdefault("initial_confidence", value.get("confidence", 0.0))
                        value.setdefault("uncertainty_sources", [])
                        return ReasoningEpisode(**value)
            except (OSError, AttributeError, KeyError, TypeError, ValueError) as exc:
                logger.warning("[IntentionReasoner] archive read failed (%s)", type(exc).__name__)
            return None

    def latest_summary(self) -> str:
        if not self._episodes:
            return ""
        episode = max(self._episodes.values(), key=lambda item: item.updated_at)
        uncertainty = episode.uncertainties[0] if episode.uncertainties else "none material"
        return (
            f"[Reasoning] {episode.conclusion}. Confidence={episode.confidence:.2f}; "
            f"uncertainty: {uncertainty}."
        )

    def _broadcast(self, source: str, content: str, priority: float) -> None:
        """Publish a compact reasoning artifact to the shared workspace."""
        try:
            workspace = getattr(self._organism, "workspace", None)
            if workspace is not None and hasattr(workspace, "broadcast"):
                workspace.broadcast(
                    source=source,
                    content=content[:240],
                    priority=max(0.0, min(0.75, priority)),
                )
        except Exception as exc:
            logger.debug("[IntentionReasoner] workspace broadcast failed: %s", exc)

    def _read_context(self) -> Optional[List[float]]:
        try:
            loop = getattr(self._organism, "_loop", None)
            model = getattr(loop, "_world_self_dynamics", None) if loop else None
            return model.read_state() if model is not None else None
        except Exception as exc:
            logger.debug("[IntentionReasoner] context unavailable: %s", exc)
            return None

    def _evaluate(
        self, operation: str, context: Optional[List[float]]
    ) -> ReasoningHypothesis:
        cost, gain, confidence = OPERATION_PRIORS.get(operation, (0.06, 0.03, 0.25))
        source = "unvalidated_operation_prior"

        score = ((gain + 0.02) * confidence) / max(cost, 0.01)
        return ReasoningHypothesis(
            operation=operation,
            statement=(
                f"Heuristic prior only: {operation} is an available step; "
                "its effect on the intention has not been measured"
            ),
            expected_cost=round(cost, 4),
            expected_gain=round(gain, 4),
            confidence=round(confidence, 3),
            score=round(score, 4),
            evidence_source=source,
        )

    def _prune(self) -> None:
        if len(self._episodes) <= MAX_EPISODES:
            return
        oldest = sorted(self._episodes.values(), key=lambda item: item.updated_at)
        for episode in oldest[:len(self._episodes) - MAX_EPISODES]:
            if episode.id not in self._archived_episode_ids:
                try:
                    self._archive_path.parent.mkdir(parents=True, exist_ok=True)
                    payload = {
                        "archive_schema": 1,
                        "episode_id": episode.id,
                        "archived_at": time.time(),
                        "episode": asdict(episode),
                    }
                    with self._archive_path.open("a", encoding="utf-8", newline="\n") as output:
                        output.write(json.dumps(payload, ensure_ascii=False) + "\n")
                        output.flush()
                        os.fsync(output.fileno())
                    self._archived_episode_ids.add(episode.id)
                except (OSError, TypeError, ValueError) as exc:
                    logger.error(
                        "[IntentionReasoner] could not archive episode %s (%s); keeping it active",
                        episode.id, type(exc).__name__,
                    )
                    continue
            self._episodes.pop(episode.id, None)

    def _load_archive_ids(self) -> set[str]:
        archived = set()
        if not self._archive_path.is_file():
            return archived
        try:
            with self._archive_path.open("r", encoding="utf-8") as source:
                for line in source:
                    try:
                        value = json.loads(line)
                    except (TypeError, ValueError):
                        continue
                    if not isinstance(value, dict):
                        continue
                    episode_id = str(value.get("episode_id") or "").strip()
                    if episode_id:
                        archived.add(episode_id)
        except OSError as exc:
            logger.warning("[IntentionReasoner] archive index unavailable (%s)", type(exc).__name__)
        return archived

    def _save_locked(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "episodes": {key: asdict(value) for key, value in self._episodes.items()},
            "_meta": {"version": "v1", "updated_at": time.time()},
        }
        tmp = self._path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(self._path)

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            migrated = False
            for key, value in raw.get("episodes", {}).items():
                value["evidence"] = [ReasoningEvidence(**item) for item in value.get("evidence", [])]
                value["hypotheses"] = [
                    ReasoningHypothesis(**item) for item in value.get("hypotheses", [])
                ]
                value.setdefault("initial_confidence", value.get("confidence", 0.0))
                value.setdefault("uncertainty_sources", [])
                outcomes = value.get("outcomes", [])
                legacy_outcomes = [
                    item for item in outcomes
                    if isinstance(item, dict) and "effect_measured" not in item
                ]
                if legacy_outcomes:
                    for item in legacy_outcomes:
                        item["execution_success"] = item.get("success")
                        item["success"] = None
                        item["effect_measured"] = False
                    for evidence in value["evidence"]:
                        if evidence.source == "verified_outcome":
                            evidence.source = "action_execution_receipt"
                            evidence.confidence = min(float(evidence.confidence), 0.5)
                            evidence.claim = (
                                "Legacy action execution receipt; effect was not measured: "
                                + str(evidence.claim)[:150]
                            )
                    value["status"] = "outcome_unverified"
                    initial = float(value.get("initial_confidence", 0.0) or 0.0)
                    if initial > 0.0:
                        value["confidence"] = initial
                    migrated = True
                self._episodes[key] = ReasoningEpisode(**value)
            # Recover provenance for episodes written before uncertainty IDs
            # were copied into the episode. The deterministic source_ref is
            # an exact link; no semantic matching or source merging occurs.
            workspace = getattr(self._organism, "workspace", None)
            get_state = getattr(workspace, "get_state", None)
            if callable(get_state):
                try:
                    workspace_records = get_state().uncertainty_sources
                    by_ref = {
                        item.get("source_ref"): item
                        for item in workspace_records
                        if item.get("source_module") == "intention_reasoner"
                        and item.get("source_ref")
                    }
                    for episode in self._episodes.values():
                        if episode.uncertainty_sources:
                            continue
                        recovered = []
                        for index, _ in enumerate(episode.uncertainties):
                            source_ref = f"{episode.id}:uncertainty:{index}"
                            record = by_ref.get(source_ref)
                            if record is not None:
                                recovered.append({
                                    "uncertainty_id": str(record.get("uncertainty_id") or ""),
                                    "source_ref": source_ref,
                                    "status": "linked_existing",
                                    "source_status": str(record.get("status") or "unknown"),
                                    "persistence_status": "existing_workspace_record",
                                })
                        if recovered:
                            episode.uncertainty_sources = recovered
                            migrated = True
                except Exception as exc:
                    logger.debug(
                        "[IntentionReasoner] existing uncertainty linkage unavailable: %s", exc
                    )
            if migrated:
                with self._lock:
                    self._save_locked()
                logger.info(
                    "[IntentionReasoner] Migrated legacy action outcomes to unverified execution receipts"
                )
        except Exception as exc:
            logger.warning("[IntentionReasoner] load failed: %s", exc)
