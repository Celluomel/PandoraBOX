"""
Global Workspace
================
Shared cognitive broadcast bus inspired by Bernard Baars' Global Workspace Theory.

Modules may publish through the Global Workspace APIs, but publication is not
automatic delivery to every module. The Workspace exposes separate shared
surfaces: structured state (`update_state` / `get_state`), an uncertainty
provenance ledger, and a bounded broadcast buffer (`broadcast` / `recent` /
`top` / `by_source`). Consumers must explicitly read a surface; callbacks are
opt-in through `add_listener`. Admission, deduplication, eviction, and selected
focus mean that not every producer output is retained or exposed to every
consumer.

SEMANTIC COMPETITION (2026-03-09 rewrite)
-----------------------------------------
Problem: pure priority-based eviction allowed semantically identical items
(same topic, same source) to accumulate → workspace became a fixation echo
chamber.  PandoraBOX's CCS score was artificially high and her cognitive horizon
narrowed to the same recurring thoughts.

Fix: broadcast() now runs a two-stage competition before admitting a new item:

  Stage 1 — Source throttle
    A source cannot have more than SOURCE_MAX items in the buffer at once.
    Oldest items from that source are evicted first.

  Stage 2 — Semantic similarity gate
    The new item is compared to existing items via bag-of-words Jaccard
    similarity.  If any existing item scores above SIMILARITY_BLOCK threshold
    AND was broadcast recently (within RECENCY_WINDOW seconds), the new item
    is BLOCKED.  This prevents exact-duplicate and near-duplicate thoughts
    from re-entering the workspace.

    Exception: high-priority signals (priority ≥ PRIORITY_OVERRIDE) bypass
    the semantic gate — urgent system signals (safety, surprise) always land.

  Stage 3 — Classic priority eviction
    If the buffer is at capacity after stages 1–2, a new item must outrank the
    lowest-priority item. Otherwise it is rejected and broadcast() returns False.

Consequence: the workspace naturally rotates toward diverse content, forcing
different modules to compete for attention — exactly as GWT predicts.

SELF-ANCHOR SLOT (unified self-model integration)
--------------------------------------------------
A single protected slot outside the competition buffer holds the current
SelfModelMoment.  It is:

  - Never evicted (lives outside the CAPACITY deque)
  - Never blocked by the Jaccard semantic gate
  - Always visible in recent() and top() as a stable background item
  - Used as a coherence reference: new items whose content aligns with the
    anchor receive a small priority boost (ANCHOR_COHERENCE_BOOST)

This means every item in the workspace is interpreted against a stable
self-reference, rather than competing with each other in a vacuum.  The self
becomes a frame rather than just another competitor.

Integration model (unchanged API)
----------------------------------
  workspace = GlobalWorkspace()
  workspace.broadcast("memory", "contradiction detected", priority=0.8)
  workspace.broadcast("curiosity", "new topic: consciousness", priority=0.6)
  workspace.set_self_anchor("phi=0.63 | warm engaged curiosity")  # from SelfModelMoment
  items = workspace.recent(n=10)   # explicit read; anchor is prepended if set
"""

import hashlib
import json
import logging
import math
import os
import threading
import time
import copy
from collections import deque, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set


def fingerprint_uncertainty_sources(records: List[Dict[str, Any]]) -> str:
    """Return a stable fingerprint for the complete open-source set."""
    canonical = sorted(
        (
            str(item.get("uncertainty_id") or ""),
            str(item.get("source_ref") or ""),
            str(item.get("source_module") or ""),
            str(item.get("source_type") or ""),
            str(item.get("turn_id") or ""),
        )
        for item in records if isinstance(item, dict)
    )
    payload = json.dumps(canonical, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# ── Phase 4.x: structured live workspace state ──────────────────────────────
# Additive to the broadcast blackboard above, NOT a replacement. The
# blackboard (WorkspaceItem/broadcast/recent/top) keeps doing its existing
# job (diagnostic log + dedup gate + self-anchor). WorkspaceState is the
# "what is PandoraBOX globally reasoning about right now" object: a live,
# structured record that multiple subsystems read AND write during a single
# cognitive cycle, instead of each subsystem only ever reading its own
# persisted state and writing a private text fragment.
#
# Design note (Phase 4.x audit): don't let active_hypotheses grow without
# bound — WorkspaceCompetition's stagnation penalty and GlobalWorkspace's
# Jaccard semantic gate exist specifically to prevent a fixation echo
# chamber (see module docstring above, 2026-03-09 rewrite). Hypotheses here
# are timestamped and HYPOTHESIS_TTL-bounded for the same reason.
HYPOTHESIS_TTL = 180.0  # seconds a hypothesis stays "active" without being re-asserted
logger = logging.getLogger(__name__)


def workspace_focus_label(candidate: Any) -> str:
    """Return the readable subject of a selected candidate for Workspace state.

    Candidate names are retained as internal slugs/identifiers in several
    planners. The structured Workspace focus is user-facing cognitive state,
    so prefer the explicit topic and display label before that internal name.
    """
    if not isinstance(candidate, dict):
        return ""
    for key in ("topic", "label", "name"):
        value = " ".join(str(candidate.get(key) or "").split()).strip()
        if value:
            return value[:240]
    return ""


@dataclass
class WorkspaceState:
    """
    Live, structured snapshot of PandoraBOX's current global cognitive context.
    One instance lives on GlobalWorkspace and is mutated in place via
    update_state(); readers receive isolated snapshots via get_state().
    """
    focus:               Optional[str]      = None
    intention:            Optional[str]      = None
    active_hypotheses:    List[Dict]         = field(default_factory=list)
    uncertainty:          float              = 0.0
    predicted_futures:    List[Dict]         = field(default_factory=list)
    goals:                List[Dict]         = field(default_factory=list)
    motivations:          Dict[str, float]   = field(default_factory=dict)
    narrative_state:      Optional[str]      = None
    executive_policy:     Dict[str, float]   = field(default_factory=dict)
    confidence:           float              = 0.5
    context:              Dict[str, Any]     = field(default_factory=dict)
    # Source-scoped context is the lossless shared view. ``context`` remains
    # a flattened compatibility projection for older consumers; collisions in
    # that projection must not erase the independent contributions here.
    context_by_source:     Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # Timestamp each source/field independently. A later update to one field
    # must not make its sibling fields appear fresh to prompt consumers.
    context_field_provenance_by_source: Dict[str, Dict[str, float]] = field(default_factory=dict)

    # Latest writer per structured field. Unlike ``updated_by`` (a bounded
    # activity log), this survives unrelated high-frequency workspace writes
    # so consumers can attribute the current value they actually read.
    field_provenance:      Dict[str, Dict[str, Any]] = field(default_factory=dict)

    # Reportability / provenance (not requested field-by-field in the spec,
    # but required for "Broadcast Participants" / "Recent Workspace Changes")
    updated_by:            List[Dict]         = field(default_factory=list)
    last_updated:          float              = field(default_factory=time.time)
    # Independent source records are retained alongside the aggregate signal.
    # The workspace may arbitrate their salience, but must not erase provenance.
    uncertainty_sources:  List[Dict]         = field(default_factory=list)

    def to_dict(self) -> Dict:
        return {
            "focus":              self.focus,
            "intention":          self.intention,
            "active_hypotheses":  copy.deepcopy(self.active_hypotheses),
            "uncertainty":        round(self.uncertainty, 4),
            "uncertainty_sources": copy.deepcopy(self.uncertainty_sources),
            "predicted_futures":  copy.deepcopy(self.predicted_futures),
            "goals":              copy.deepcopy(self.goals),
            "motivations":        copy.deepcopy(self.motivations),
            "narrative_state":    self.narrative_state,
            "executive_policy":   copy.deepcopy(self.executive_policy),
            "confidence":         round(self.confidence, 4),
            "context":            copy.deepcopy(self.context),
            "context_by_source":  copy.deepcopy(self.context_by_source),
            "context_field_provenance_by_source": copy.deepcopy(
                self.context_field_provenance_by_source
            ),
            "field_provenance":   copy.deepcopy(self.field_provenance),
            "updated_by":         copy.deepcopy(self.updated_by[-10:]),
            "last_updated":       round(self.last_updated, 3),
        }


@dataclass
class WorkspaceItem:
    source:    str
    content:   Any
    priority:  float
    timestamp: float = field(default_factory=time.time)

    def to_dict(self) -> Dict:
        return {
            "source":    self.source,
            "content":   str(self.content)[:200],
            "priority":  round(self.priority, 3),
            "timestamp": round(self.timestamp, 3),
        }

    def _token_set(self) -> Set[str]:
        """Bag-of-words token set for Jaccard similarity."""
        text = str(self.content).lower()
        return {t.strip('.,!?;:\'"()[]') for t in text.split() if len(t) >= 3}


def _jaccard(a: WorkspaceItem, b: WorkspaceItem) -> float:
    """Jaccard similarity between two item token sets."""
    sa, sb = a._token_set(), b._token_set()
    union = sa | sb
    if not union:
        return 0.0
    return len(sa & sb) / len(union)


class GlobalWorkspace:
    """
    Explicit pull-based shared state plus a bounded broadcast buffer, semantic
    competition and a persistent self-anchor. Admitted context contributions
    are retained by source; consumers still opt in by reading the snapshot or
    registering a listener for broadcasts. Thread-safe.
    """

    CAPACITY              = 32    # max items in competition buffer
    SOURCE_MAX            = 4     # max items per source before oldest is evicted
    SIMILARITY_BLOCK      = 0.55  # Jaccard threshold above which a new item is blocked
    RECENCY_WINDOW        = 120.0 # seconds — only block if similar item is this recent
    PRIORITY_OVERRIDE     = 0.75  # items above this bypass the semantic gate

    # Self-anchor constants
    ANCHOR_COHERENCE_BOOST  = 0.06   # priority bonus for items that resonate with anchor
    ANCHOR_COHERENCE_THRESH = 0.25   # Jaccard threshold to qualify for the boost
    ANCHOR_SOURCE           = "self_anchor"

    def __init__(self, max_items: int = 32, *, uncertainty_path: str | Path | None = None):
        self._lock     = threading.RLock()
        self._capacity = max(1, int(max_items))
        self._buffer: deque = deque(maxlen=self._capacity)
        self._listeners: List[Callable] = []
        self._blocked_count: int = 0   # diagnostic counter

        # ── Protected self-anchor slot — never evicted, never gated ───────────
        self._self_anchor: Optional[WorkspaceItem] = None

        # ── Phase 4.x: structured live state ───────────────────────────────
        self._state = WorkspaceState()
        self._state_lock = threading.RLock()
        self._uncertainty_path = Path(uncertainty_path) if uncertainty_path else None
        self._load_uncertainty_sources()

    def _load_uncertainty_sources(self) -> None:
        """Restore the provenance ledger without overwriting other workspace state."""
        path = self._uncertainty_path
        if path is None or not path.is_file():
            return
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            records = payload.get("uncertainty_sources") if isinstance(payload, dict) else None
            if not isinstance(records, list):
                raise ValueError("uncertainty ledger has no source list")
            restored = []
            for item in records:
                if not isinstance(item, dict):
                    continue
                if not all(item.get(key) for key in (
                    "uncertainty_id", "source_type", "source_module", "question",
                )):
                    continue
                if item.get("status", "open") not in {"open", "resolved"}:
                    continue
                record = copy.deepcopy(item)
                record.setdefault("status", "open")
                restored.append(record)
            with self._state_lock:
                self._state.uncertainty_sources = restored
                self._state.uncertainty = max((
                    float(item.get("salience", 0.0)) for item in restored
                    if item.get("status") == "open"
                ), default=0.0)
            logger.info(
                "[GlobalWorkspace] restored %d uncertainty source records", len(restored),
            )
        except Exception as exc:
            # Keep the app available, but make persistence loss observable.
            logger.error(
                "[GlobalWorkspace] could not restore uncertainty source ledger (%s)",
                type(exc).__name__,
            )

    def _persist_uncertainty_sources_locked(self) -> str:
        """Atomically persist the source ledger; caller holds ``_state_lock``."""
        path = self._uncertainty_path
        if path is None:
            return "not_configured"
        temp_path = path.with_name(path.name + ".tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "schema_version": 1,
                "uncertainty_sources": self._state.uncertainty_sources,
            }
            with temp_path.open("w", encoding="utf-8", newline="\n") as output:
                json.dump(payload, output, ensure_ascii=False, indent=2)
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())
            os.replace(temp_path, path)
            return "persisted"
        except Exception as exc:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            logger.error(
                "[GlobalWorkspace] could not persist uncertainty source ledger (%s)",
                type(exc).__name__,
            )
            return "persistence_failed"

    # ── Phase 4.x: WorkspaceState read/write ─────────────────────────────────

    def get_state(self) -> WorkspaceState:
        """
        Return an isolated snapshot. Mutations to it cannot bypass the
        workspace write APIs or silently skip provenance recording.
        """
        with self._state_lock:
            return copy.deepcopy(self._state)

    def get_prompt_snapshot(
        self, *, include_uncertainties: bool = True,
    ) -> tuple[WorkspaceState, Dict[str, float | int]]:
        """Return only workspace fields consumed by prompt construction.

        The general ``get_state`` API deliberately returns a complete isolated
        snapshot for dashboards and broad consumers. Chat needs a smaller view
        and can usually omit the persistent uncertainty ledger, which may have
        thousands of independently sourced records. Measure lock wait
        separately from copy work so a slow prompt can be attributed to actual
        contention versus snapshot size.
        """
        wait_started = time.perf_counter()
        self._state_lock.acquire()
        acquired = time.perf_counter()
        try:
            state = self._state
            snapshot = WorkspaceState(
                focus=state.focus,
                active_hypotheses=copy.deepcopy(state.active_hypotheses),
                uncertainty=state.uncertainty,
                executive_policy=copy.deepcopy(state.executive_policy),
                context_by_source=copy.deepcopy(state.context_by_source),
                context_field_provenance_by_source=copy.deepcopy(
                    state.context_field_provenance_by_source
                ),
                field_provenance=copy.deepcopy(state.field_provenance),
                uncertainty_sources=(
                    copy.deepcopy(state.uncertainty_sources)
                    if include_uncertainties else []
                ),
            )
        finally:
            self._state_lock.release()
        finished = time.perf_counter()
        return snapshot, {
            "lock_wait_ms": round(max(0.0, acquired - wait_started) * 1000.0, 3),
            "copy_ms": round(max(0.0, finished - acquired) * 1000.0, 3),
            "uncertainty_records_copied": (
                len(snapshot.uncertainty_sources) if include_uncertainties else 0
            ),
        }

    def update_state(self, source: str, **fields) -> WorkspaceState:
        """
        Merge supported fields into the shared WorkspaceState and record
        provenance. Context updates merge by source and key; the flattened
        compatibility view may show the latest same-key value, while
        context_by_source retains each publisher's contribution. Provenance metadata is
        owned by this class and cannot be overwritten through this method.

        Any subsystem can call this with just the fields it computed this
        cycle — e.g. world_model.py might call
            workspace.update_state("world_model", predicted_futures=[...])
        without needing to know or overwrite what identity/goals/calibration
        wrote. Unknown and provenance-owned field names are ignored so an
        adapter typo cannot forge a receipt or crash the cognitive cycle.
        """
        writable_fields = {
            "focus", "intention", "active_hypotheses", "uncertainty",
            "predicted_futures", "goals", "motivations", "narrative_state",
            "executive_policy", "confidence", "context",
        }
        accepted_fields = [key for key in fields if key in writable_fields]
        with self._state_lock:
            updated_at = round(time.time(), 3)
            source_name = str(source or "unknown").strip()[:120] or "unknown"
            for key in accepted_fields:
                value = copy.deepcopy(fields[key])
                if key == "uncertainty":
                    try:
                        value = max(float(value), max(
                            (float(item.get("salience", 0.0))
                             for item in self._state.uncertainty_sources
                             if item.get("status") == "open"),
                            default=0.0,
                        ))
                    except (TypeError, ValueError):
                        value = max(
                            (float(item.get("salience", 0.0))
                             for item in self._state.uncertainty_sources
                             if item.get("status") == "open"),
                            default=0.0,
                        )
                if key == "context":
                    self._merge_context_locked(source, value)
                    continue
                setattr(self._state, key, value)
                self._state.field_provenance[key] = {
                    "source": source_name,
                    "timestamp": updated_at,
                }
            if not accepted_fields:
                return copy.deepcopy(self._state)
            self._state.updated_by.append({
                "source": source_name,
                "fields": accepted_fields,
                "timestamp": updated_at,
            })
            self._state.updated_by = self._state.updated_by[-50:]
            self._state.last_updated = updated_at
            return copy.deepcopy(self._state)

    def merge_context(self, source: str, updates: Dict[str, Any]) -> WorkspaceState:
        """Merge a source's context while retaining every source contribution.

        The flat ``context`` map is maintained for compatibility. If two
        sources publish the same key, the latest value remains in that legacy
        projection, while ``context_by_source`` preserves both values for
        reasoning and audit.
        """
        with self._state_lock:
            self._merge_context_locked(source, updates)
            self._state.updated_by.append({
                "source": source,
                "fields": ["context." + str(key) for key in (updates or {})],
                "timestamp": round(time.time(), 3),
            })
            self._state.updated_by = self._state.updated_by[-50:]
            self._state.last_updated = time.time()
            return copy.deepcopy(self._state)

    def _merge_context_locked(self, source: str, updates: Dict[str, Any]) -> None:
        """Update source-preserving and legacy context views under state lock."""
        source_key = str(source or "unknown").strip()[:120] or "unknown"
        payload = copy.deepcopy(updates or {})
        if not isinstance(payload, dict):
            return
        by_source = copy.deepcopy(self._state.context_by_source or {})
        contribution = dict(by_source.get(source_key) or {})
        contribution.update(payload)
        by_source[source_key] = contribution
        self._state.context_by_source = by_source

        provenance_by_source = copy.deepcopy(
            self._state.context_field_provenance_by_source or {}
        )
        source_provenance = dict(provenance_by_source.get(source_key) or {})
        updated_at = round(time.time(), 3)
        for field_name in payload:
            source_provenance[str(field_name)] = updated_at
        provenance_by_source[source_key] = source_provenance
        self._state.context_field_provenance_by_source = provenance_by_source

        flat_context = copy.deepcopy(self._state.context or {})
        flat_context.update(payload)
        self._state.context = flat_context

    def record_uncertainty(
        self,
        *,
        source_type: str,
        source_module: str,
        question: str,
        source_ref: str = "",
        turn_id: str = "",
        cycle_id: Any = None,
        evidence: str = "",
        salience: float = 0.5,
        uncertainty_id: str = "",
    ) -> Dict[str, Any]:
        """Retain one uncertainty signal with its independent source lineage.

        ``source_type`` is intentionally open-ended: new cognitive and user
        sources can participate without changing a closed enum or being
        collapsed into one privileged origin. Repeated records are idempotent
        only when they carry the same explicit source reference.
        """
        import uuid

        source_type = str(source_type or "unspecified").strip()[:80] or "unspecified"
        source_module = str(source_module or "unknown").strip()[:120] or "unknown"
        question = str(question or "").strip()[:500]
        source_ref = str(source_ref or "").strip()[:180]
        if not question:
            return {"status": "rejected_missing_question", "recorded": False}
        try:
            salience = float(salience)
        except (TypeError, ValueError):
            salience = 0.5
        if not 0.0 <= salience <= 1.0:
            salience = max(0.0, min(1.0, salience))

        with self._state_lock:
            records = self._state.uncertainty_sources
            if source_ref:
                for prior in records:
                    if (prior.get("source_module") == source_module
                            and prior.get("source_ref") == source_ref
                            and prior.get("status") == "open"):
                        return {"status": "already_recorded", "recorded": True,
                                "uncertainty_id": prior["uncertainty_id"]}
            record = {
                "uncertainty_id": str(uncertainty_id or f"uncertainty:{uuid.uuid4().hex}"),
                "source_type": source_type,
                "source_module": source_module,
                "source_ref": source_ref or None,
                "turn_id": str(turn_id or "") or None,
                "cycle_id": cycle_id,
                "question": question,
                "evidence": str(evidence or "")[:500],
                "salience": round(salience, 4),
                "status": "open",
                "created_at": round(time.time(), 3),
            }
            records.append(record)
            self._state.uncertainty_sources = records
            self._state.uncertainty = max(
                (float(item.get("salience", 0.0)) for item in self._state.uncertainty_sources
                 if item.get("status") == "open"), default=0.0,
            )
            self._state.updated_by.append({
                "source": source_module,
                "fields": ["uncertainty", "uncertainty_sources"],
                "timestamp": round(time.time(), 3),
            })
            self._state.updated_by = self._state.updated_by[-50:]
            self._state.last_updated = time.time()
            persistence_status = self._persist_uncertainty_sources_locked()
            return {"status": "recorded", "recorded": True,
                    "uncertainty_id": record["uncertainty_id"],
                    "persistence_status": persistence_status}

    def resolve_uncertainty(self, uncertainty_id: str, resolution_ref: str) -> Dict[str, Any]:
        """Mark one source record resolved without deleting or closing peers."""
        resolution_ref = str(resolution_ref or "").strip()[:180]
        if not resolution_ref:
            return {
                "status": "rejected_missing_resolution_ref",
                "resolved": False,
                "uncertainty_id": str(uncertainty_id or ""),
            }
        with self._state_lock:
            record = next((item for item in self._state.uncertainty_sources
                           if item.get("uncertainty_id") == uncertainty_id), None)
            if record is None:
                return {"status": "not_found", "resolved": False}
            record["status"] = "resolved"
            record["resolution_ref"] = resolution_ref
            record["resolved_at"] = round(time.time(), 3)
            persistence_status = self._persist_uncertainty_sources_locked()
            if persistence_status == "persistence_failed":
                record["status"] = "open"
                record.pop("resolution_ref", None)
                record.pop("resolved_at", None)
                return {
                    "status": "persistence_failed", "resolved": False,
                    "uncertainty_id": uncertainty_id,
                }
            self._state.uncertainty = max(
                (float(item.get("salience", 0.0)) for item in self._state.uncertainty_sources
                 if item.get("status") == "open"), default=0.0,
            )
            self._state.updated_by.append({
                "source": "uncertainty_resolution",
                "fields": ["uncertainty", "uncertainty_sources"],
                "timestamp": round(time.time(), 3),
            })
            self._state.updated_by = self._state.updated_by[-50:]
            self._state.last_updated = time.time()
            return {"status": "resolved", "resolved": True,
                    "uncertainty_id": uncertainty_id,
                    "persistence_status": persistence_status}

    def record_uncertainty_investigation(
        self, uncertainty_id: str, attempt: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Persist one source-scoped investigation receipt without closing it.

        A model's conclusion is only a candidate. The original source remains
        open until a separately verified resolution explicitly closes that ID.
        Evidence citations must refer to candidates actually supplied to the
        investigation, and each source retains its own attempt history.
        """
        uncertainty_id = str(uncertainty_id or "").strip()[:96]
        attempt = attempt if isinstance(attempt, dict) else {}
        attempt_id = str(attempt.get("attempt_id") or "").strip()[:96]
        if not uncertainty_id or not attempt_id:
            return {"status": "rejected_missing_identity", "recorded": False}

        allowed_outcomes = {
            "no_evidence", "insufficient", "tentative", "candidate_resolution",
            "analysis_unavailable",
        }
        outcome = str(attempt.get("outcome") or "").strip()
        if outcome not in allowed_outcomes:
            return {"status": "rejected_invalid_outcome", "recorded": False,
                    "uncertainty_id": uncertainty_id}

        def refs(value: Any) -> List[str]:
            if not isinstance(value, (list, tuple)):
                return []
            clean = []
            for item in value:
                ref = str(item or "").strip()[:180]
                if ref and ref not in clean:
                    clean.append(ref)
                if len(clean) >= 8:
                    break
            return clean

        evidence_refs = refs(attempt.get("evidence_refs"))
        supporting_refs = refs(attempt.get("supporting_evidence_refs"))
        if any(ref not in evidence_refs for ref in supporting_refs):
            return {"status": "rejected_unavailable_evidence_ref", "recorded": False,
                    "uncertainty_id": uncertainty_id, "attempt_id": attempt_id}
        try:
            confidence = float(attempt.get("confidence", 0.0))
        except (TypeError, ValueError, OverflowError):
            confidence = 0.0
        if not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0:
            return {"status": "rejected_invalid_confidence", "recorded": False,
                    "uncertainty_id": uncertainty_id, "attempt_id": attempt_id}
        if outcome == "candidate_resolution" and (
            confidence < 0.65 or not supporting_refs
            or not str(attempt.get("conclusion") or "").strip()
        ):
            return {"status": "rejected_unsubstantiated_candidate", "recorded": False,
                    "uncertainty_id": uncertainty_id, "attempt_id": attempt_id}
        if outcome == "tentative" and (
            confidence < 0.40 or not supporting_refs
        ):
            return {"status": "rejected_unsubstantiated_tentative", "recorded": False,
                    "uncertainty_id": uncertainty_id, "attempt_id": attempt_id}
        try:
            slow_cycle = max(0, int(attempt.get("slow_cycle", 0) or 0))
        except (TypeError, ValueError, OverflowError):
            slow_cycle = 0
        try:
            execution_cycle_id = max(0, int(attempt.get("execution_cycle_id", slow_cycle) or 0))
        except (TypeError, ValueError, OverflowError):
            execution_cycle_id = slow_cycle

        receipt = {
            "attempt_id": attempt_id,
            "timestamp": round(time.time(), 3),
            "source_type": str(attempt.get("uncertainty_source_type") or "")[:80] or None,
            "source_module": str(attempt.get("uncertainty_source_module") or "")[:120] or None,
            "source_ref": str(attempt.get("uncertainty_source_ref") or "")[:180] or None,
            "source_turn_id": str(attempt.get("uncertainty_turn_id") or "")[:96] or None,
            "source_cycle_id": attempt.get("uncertainty_source_cycle_id"),
            "execution_cycle_id": execution_cycle_id,
            "slow_cycle": slow_cycle,
            "outcome": outcome,
            "confidence": round(confidence, 4),
            "evidence_refs": evidence_refs,
            "supporting_evidence_refs": supporting_refs,
            "conclusion": str(attempt.get("conclusion") or "").strip()[:500],
            "failure_reason": str(attempt.get("failure_reason") or "")[:80] or None,
        }
        with self._state_lock:
            record = next((item for item in self._state.uncertainty_sources
                           if item.get("uncertainty_id") == uncertainty_id), None)
            if record is None:
                return {"status": "not_found", "recorded": False,
                        "uncertainty_id": uncertainty_id, "attempt_id": attempt_id}
            if record.get("status") != "open":
                return {"status": "source_not_open", "recorded": False,
                        "uncertainty_id": uncertainty_id, "attempt_id": attempt_id}
            lineage = {
                "source_type": ("uncertainty_source_type", "source_type"),
                "source_module": ("uncertainty_source_module", "source_module"),
                "source_ref": ("uncertainty_source_ref", "source_ref"),
                "source_turn_id": ("uncertainty_turn_id", "turn_id"),
            }
            for receipt_key, (attempt_key, record_key) in lineage.items():
                supplied = str(attempt.get(attempt_key) or "").strip()
                expected = str(record.get(record_key) or "").strip()
                if supplied and supplied != expected:
                    return {"status": "rejected_source_lineage_mismatch", "recorded": False,
                            "uncertainty_id": uncertainty_id, "attempt_id": attempt_id,
                            "field": receipt_key}
                receipt[receipt_key] = expected or None
            supplied_source_cycle = attempt.get("uncertainty_source_cycle_id")
            expected_source_cycle = record.get("cycle_id")
            if (supplied_source_cycle is not None
                    and supplied_source_cycle != expected_source_cycle):
                return {"status": "rejected_source_lineage_mismatch", "recorded": False,
                        "uncertainty_id": uncertainty_id, "attempt_id": attempt_id,
                        "field": "source_cycle_id"}
            receipt["source_cycle_id"] = expected_source_cycle
            prior = copy.deepcopy(record.get("investigation_attempts") or [])
            if any(item.get("attempt_id") == attempt_id for item in prior
                   if isinstance(item, dict)):
                return {"status": "already_recorded", "recorded": True,
                        "uncertainty_id": uncertainty_id, "attempt_id": attempt_id}
            record["investigation_attempts"] = (prior + [receipt])[-20:]
            persistence_status = self._persist_uncertainty_sources_locked()
            if persistence_status != "persisted":
                record["investigation_attempts"] = prior
                return {"status": persistence_status, "recorded": False,
                        "uncertainty_id": uncertainty_id, "attempt_id": attempt_id}
            self._state.updated_by.append({
                "source": "resolution_engine",
                "fields": [f"uncertainty_sources.{uncertainty_id}.investigation_attempts"],
                "timestamp": receipt["timestamp"],
            })
            self._state.updated_by = self._state.updated_by[-50:]
            self._state.last_updated = receipt["timestamp"]
            return {"status": "recorded", "recorded": True,
                    "uncertainty_id": uncertainty_id, "attempt_id": attempt_id,
                    "source_status": "open", "persistence_status": persistence_status}

    def set_hypotheses(self, source: str, hypotheses: List[Dict]) -> None:
        """
        Replace active_hypotheses with a fresh ranked set (e.g. from
        WorkspaceCompetition.compete()), stamping each with an expiry so
        stale hypotheses fall out of the workspace instead of accumulating
        forever (see HYPOTHESIS_TTL note above the dataclass).
        """
        now = time.time()
        stamped = []
        for h in hypotheses:
            h = copy.deepcopy(dict(h))
            h.setdefault("_ws_expires_at", now + HYPOTHESIS_TTL)
            stamped.append(h)
        with self._state_lock:
            self._state.active_hypotheses = stamped
            self._state.updated_by.append({
                "source": source, "fields": ["active_hypotheses"],
                "timestamp": round(now, 3),
            })
            self._state.updated_by = self._state.updated_by[-50:]
            self._state.last_updated = now

    def prune_expired_hypotheses(self) -> int:
        """Drop hypotheses past their TTL. Returns count removed."""
        now = time.time()
        with self._state_lock:
            before = len(self._state.active_hypotheses)
            self._state.active_hypotheses = [
                h for h in self._state.active_hypotheses
                if h.get("_ws_expires_at", now) > now
            ]
            return before - len(self._state.active_hypotheses)

    def edit_executive_policy(self, source: str, **deltas) -> Dict[str, float]:
        """
        Executive editing: nudge shared policy dimensions (e.g.
        increase_skepticism -> executive_policy['skepticism'] += 0.2)
        instead of writing to the LLM directly. Values are additive and
        clamped to [-1.0, 1.0].
        """
        with self._state_lock:
            pol = self._state.executive_policy
            for dim, delta in deltas.items():
                pol[dim] = max(-1.0, min(1.0, pol.get(dim, 0.0) + delta))
            self._state.updated_by.append({
                "source": source, "fields": [f"executive_policy.{d}" for d in deltas],
                "timestamp": round(time.time(), 3),
            })
            self._state.updated_by = self._state.updated_by[-50:]
            self._state.last_updated = time.time()
            return copy.deepcopy(pol)

    def state_summary(self) -> Dict:
        """Reportability: dashboard-facing summary of the structured state."""
        with self._state_lock:
            s = self._state.to_dict()
        participants = sorted({u["source"] for u in s["updated_by"]})
        return {
            **s,
            "broadcast_participants": participants,
            "workspace_entropy": self.diversity_score(),
        }

    # ── Write ─────────────────────────────────────────────────────────────────

    def broadcast(self, source: str, content: Any, priority: float = 0.5) -> bool:
        """
        Publish an item to the workspace.

        Returns True if admitted, False if blocked by semantic gate.

        Parameters
        ----------
        source   : name of the emitting module  e.g. "memory", "curiosity"
        content  : any Python value (str, dict, …)
        priority : 0.0–1.0  (higher = more salient)

        Self-anchor coherence boost
        ---------------------------
        If a self-anchor is set and the new item's content has Jaccard
        similarity ≥ ANCHOR_COHERENCE_THRESH with the anchor, its priority
        is nudged up by ANCHOR_COHERENCE_BOOST before entering competition.
        This means workspace items that resonate with the current self-model
        are slightly favoured — the self becomes an integrating reference
        frame rather than just another competitor.
        """
        item = WorkspaceItem(
            source   = source,
            content  = content,
            priority = max(0.0, min(1.0, priority)),
        )

        with self._lock:
            # ── Self-anchor coherence boost (before all gates) ────────────
            if self._self_anchor is not None:
                anchor_sim = _jaccard(item, self._self_anchor)
                if anchor_sim >= self.ANCHOR_COHERENCE_THRESH:
                    item = WorkspaceItem(
                        source   = item.source,
                        content  = item.content,
                        priority = min(1.0, item.priority + self.ANCHOR_COHERENCE_BOOST),
                        timestamp= item.timestamp,
                    )

            items = list(self._buffer)
            now   = time.time()

            # ── Stage 2: Semantic gate (bypass for urgent signals) ─────────
            if item.priority < self.PRIORITY_OVERRIDE:
                for existing in items:
                    age = now - existing.timestamp
                    if age > self.RECENCY_WINDOW:
                        continue
                    if _jaccard(item, existing) >= self.SIMILARITY_BLOCK:
                        self._blocked_count += 1
                        return False

            # ── Stage 1: Source throttle ───────────────────────────────────
            source_items = [i for i in items if i.source == source]
            if len(source_items) >= self.SOURCE_MAX:
                oldest = min(source_items, key=lambda i: i.timestamp)
                items.remove(oldest)

            # ── Stage 3: Classic priority eviction ────────────────────────
            if len(items) >= self._capacity:
                min_idx = min(range(len(items)), key=lambda i: items[i].priority)
                if item.priority <= items[min_idx].priority:
                    self._blocked_count += 1
                    return False
                del items[min_idx]

            # Commit the buffer mutation only after all admission checks pass.
            items.append(item)
            self._buffer = deque(items, maxlen=self._capacity)

        # Notify listeners (non-blocking, outside lock)
        for cb in self._listeners:
            try:
                cb(item)
            except Exception:
                pass

        return True

    # ── Self-anchor ───────────────────────────────────────────────────────────

    def set_self_anchor(self, content: Any) -> None:
        """
        Set the persistent self-anchor.

        The anchor is a stable background item representing the current
        SelfModelMoment.  It is:
          - Never evicted
          - Never blocked by the Jaccard semantic gate
          - Always prepended to recent() and included in top()
          - Used as a coherence reference in broadcast()

        Call once per turn from CognitiveOrganism after updating the
        SelfModelMoment (i.e. after _build_prompt_additions resolves).
        """
        with self._lock:
            self._self_anchor = WorkspaceItem(
                source   = self.ANCHOR_SOURCE,
                content  = content,
                priority = 0.0,   # lowest priority — background frame, not competitor
            )

    def get_self_anchor(self) -> Optional[WorkspaceItem]:
        """Return the current self-anchor item, or None if not set."""
        with self._lock:
            return self._self_anchor

    # ── Read ──────────────────────────────────────────────────────────────────

    def recent(self, n: int = 10) -> List[WorkspaceItem]:
        """
        Return the n most recent items, with the self-anchor prepended if set.
        The anchor is always position 0 — a stable identity background against
        which all other items appear.
        """
        with self._lock:
            items = list(self._buffer)[-n:]
            anchor = self._self_anchor
        if anchor is not None:
            return [anchor] + items
        return items

    def top(self, n: int = 5) -> List[WorkspaceItem]:
        """
        Return the n highest-priority items from the last 30 entries.
        The self-anchor is included in the candidate pool but will only
        surface if n is large (priority=0.0 keeps it as background).
        """
        with self._lock:
            window = list(self._buffer)[-30:]
            anchor = self._self_anchor
        candidates = ([anchor] if anchor else []) + window
        return sorted(candidates, key=lambda i: i.priority, reverse=True)[:n]

    def by_source(self, source: str, n: int = 5) -> List[WorkspaceItem]:
        """Return the n most recent items from a specific source."""
        if source == self.ANCHOR_SOURCE:
            with self._lock:
                return [self._self_anchor] if self._self_anchor else []
        with self._lock:
            items = [i for i in self._buffer if i.source == source]
        return items[-n:]

    def highest(self) -> Optional[WorkspaceItem]:
        """Return the single most-salient item in the last 30 entries."""
        items = self.top(1)
        return items[0] if items else None

    def clear(self) -> None:
        with self._lock:
            self._buffer.clear()
            # Note: self-anchor is intentionally NOT cleared — it survives resets

    # ── Listeners ─────────────────────────────────────────────────────────────

    def add_listener(self, callback: Callable) -> None:
        """Register a callback(item: WorkspaceItem) for new broadcasts."""
        self._listeners.append(callback)

    # ── Helpers ───────────────────────────────────────────────────────────────

    def diversity_score(self) -> float:
        """
        Fraction of distinct sources among the last 10 items.
        0 = single source dominates, 1 = fully diverse.
        Used as a health indicator.
        """
        with self._lock:
            recent = list(self._buffer)[-10:]
        if not recent:
            return 0.0
        sources = {i.source for i in recent}
        return round(len(sources) / max(1, len(recent)), 3)

    def summary(self) -> Dict:
        with self._lock:
            items = list(self._buffer)
            anchor = self._self_anchor
        return {
            "total_items":   len(items),
            "sources":       list({i.source for i in items}),
            "diversity":     self.diversity_score(),
            "blocked_total": self._blocked_count,
            "self_anchor":   str(anchor.content)[:80] if anchor else None,
            "recent_top":    [
                i.to_dict()
                for i in sorted(items[-10:], key=lambda x: x.priority, reverse=True)[:3]
            ],
        }

    def audit_snapshot(self, *, recent_limit: int = 5) -> Dict:
        """Return a bounded, source-aware snapshot of all Workspace surfaces.

        The structured state, bounded broadcast buffer, and uncertainty ledger
        are separate channels. Capture them under their respective locks and
        label each explicitly so a consumer cannot mistake an empty
        ``context_by_source`` map for an empty Workspace.
        """
        limit = max(0, min(10, int(recent_limit)))
        with self._lock, self._state_lock:
            items = list(self._buffer)
            anchor = self._self_anchor
            blocked_total = int(self._blocked_count)
            capacity = int(self._capacity)
            recent_items = [
                item.to_dict()
                for item in sorted(items[-10:], key=lambda item: item.priority, reverse=True)[:limit]
            ]
            buffer_sources = sorted({str(item.source) for item in items})
            anchor_content = str(anchor.content)[:160] if anchor else None
            recent_sources = {item.source for item in items[-10:]}
            diversity = round(len(recent_sources) / max(1, min(10, len(items))), 3) if items else 0.0
            structured = self._state.to_dict()
            captured_at = time.time()
        uncertainty_records = structured.get("uncertainty_sources", [])
        open_records = [
            item for item in uncertainty_records
            if isinstance(item, dict) and item.get("status") == "open"
        ]
        resolved_records = [
            item for item in uncertainty_records
            if isinstance(item, dict) and item.get("status") == "resolved"
        ]
        context_by_source = structured.get("context_by_source", {})
        context_fields = {
            str(source): sorted(str(key) for key in fields)
            for source, fields in context_by_source.items()
            if isinstance(fields, dict) and fields
        } if isinstance(context_by_source, dict) else {}
        uncertainty_by_source = {}
        latest_investigations = []
        def _attempt_time(value: Any) -> float:
            try:
                timestamp = float(value or 0.0)
            except (TypeError, ValueError, OverflowError):
                return 0.0
            return timestamp if math.isfinite(timestamp) else 0.0
        for item in open_records:
            key = f"{item.get('source_module') or 'unknown'}:{item.get('source_type') or 'unknown'}"
            uncertainty_by_source[key] = uncertainty_by_source.get(key, 0) + 1
            attempts = item.get("investigation_attempts") or []
            if not isinstance(attempts, list) or not attempts:
                continue
            valid_attempts = [entry for entry in attempts if isinstance(entry, dict)]
            if not valid_attempts:
                continue
            attempt = max(
                enumerate(valid_attempts),
                key=lambda indexed: (
                    _attempt_time(indexed[1].get("timestamp")), indexed[0],
                ),
            )[1]
            supporting_refs = attempt.get("supporting_evidence_refs") or []
            latest_investigations.append({
                "uncertainty_id": str(item.get("uncertainty_id") or "")[:96],
                "source_type": str(item.get("source_type") or "")[:64],
                "source_module": str(item.get("source_module") or "")[:96],
                "question": str(item.get("question") or "")[:180],
                "attempt_id": str(attempt.get("attempt_id") or "")[:96],
                "timestamp": attempt.get("timestamp"),
                "outcome": str(attempt.get("outcome") or "unavailable")[:32],
                "conclusion": str(attempt.get("conclusion") or "")[:240],
                "supporting_evidence_refs": [
                    str(ref)[:96] for ref in supporting_refs[:4]
                ] if isinstance(supporting_refs, list) else [],
                "failure_reason": str(attempt.get("failure_reason") or "")[:80],
                "resolution_status": "candidate_unverified_source_open",
            })
        latest_investigations.sort(
            key=lambda entry: (_attempt_time(entry.get("timestamp")), entry["attempt_id"]),
            reverse=True,
        )
        return {
            "captured_at": captured_at,
            "structured_state": {
                "focus": structured.get("focus"),
                "intention": structured.get("intention"),
                "hypothesis_count": len(structured.get("active_hypotheses") or []),
                "hypotheses": [
                    str(item.get("label") or item.get("name") or "")[:120]
                    for item in (structured.get("active_hypotheses") or [])[:5]
                    if isinstance(item, dict)
                ],
                "context_source_fields": context_fields,
                "updated_by": [
                    str(item.get("source") or "")[:120]
                    for item in (structured.get("updated_by") or [])[-10:]
                    if isinstance(item, dict)
                ],
                "last_updated": structured.get("last_updated"),
            },
            "broadcast_buffer": {
                "item_count": len(items),
                "capacity": capacity,
                "source_names": buffer_sources,
                "diversity": diversity,
                "blocked_total": blocked_total,
                "self_anchor": anchor_content,
                "recent_items": recent_items,
                "recent_items_limit": limit,
            },
            "uncertainty_ledger": {
                "total_count": len(uncertainty_records),
                "open_count": len(open_records),
                "resolved_count": len(resolved_records),
                "source_fingerprint": fingerprint_uncertainty_sources(open_records),
                "open_by_source": uncertainty_by_source,
                "latest_investigations": latest_investigations[:5],
                "records": [
                    {
                        "uncertainty_id": str(item.get("uncertainty_id") or "")[:96],
                        "source_type": str(item.get("source_type") or "")[:64],
                        "source_module": str(item.get("source_module") or "")[:96],
                        "status": "open",
                        "question": str(item.get("question") or "")[:180],
                    }
                    for item in open_records[:5]
                ],
                "records_truncated": len(open_records) > 5,
            },
        }
