"""
semantic_extractor.py — Real-time Semantic Extraction (Global Workspace hook)
==============================================================================

Called after every interaction from cognitive_organism.py post-response hook.
Uses a FAST, lightweight prompt — no full LLM conversation, just a structured
JSON extraction of concepts + relations from the user-authored message.

Design constraints
------------------
  - Must complete in < 1s  (non-blocking, runs in background thread)
  - LLM call is optional; lexical fallback is unclassified and not persisted
  - Durable topics, relations and user-profile evidence come only from user text
  - Assistant text is excluded from graph learning; on affect self-report turns
    only, a bounded response excerpt may ground a hypothesis about Lumina's
    own already-measured affect pattern
"""

import json
import hashlib
import logging
import math
import queue
import re
import threading
import time
from concurrent.futures import Future
from typing import Any, Dict, List, Optional, Tuple

from cognition.semantic_memory import SemanticMemory

logger = logging.getLogger(__name__)

# Stopwords — never create concepts for these
_STOP = {
    # pronouns / determiners
    "i", "me", "my", "we", "our", "you", "your", "it", "its", "he", "she",
    "his", "her", "they", "them", "their", "this", "that", "these", "those",
    # articles / conjunctions / prepositions
    "the", "a", "an", "and", "or", "but", "in", "on", "at", "to", "of",
    "for", "with", "about", "from", "by", "as", "up", "out", "off", "over",
    "into", "onto", "upon", "after", "before", "since", "until", "while",
    # auxiliaries / common verbs
    "is", "are", "was", "were", "be", "been", "being",
    "have", "has", "had", "do", "does", "did",
    "will", "would", "could", "should", "may", "might", "must", "shall",
    "get", "got", "go", "went", "come", "came", "make", "made", "say", "said",
    "know", "think", "want", "use", "see", "look", "seem", "tell", "ask",
    "understand", "explain", "describe", "discuss", "consider",
    "put", "take", "give", "show", "find", "let", "keep", "need", "turn",
    # generic adjectives / adverbs that aren't concepts
    "good", "bad", "big", "small", "new", "old", "right", "left", "same",
    "own", "other", "next", "last", "long", "little", "few", "more", "most",
    "just", "also", "very", "really", "quite", "still", "even", "back",
    "well", "much", "many", "any", "some", "all", "both", "each", "such",
    "like", "way", "man", "men", "woman", "women", "thing", "things",
    "time", "year", "day", "way", "part", "place", "case", "point",
    # negations / connectors
    "not", "no", "nor", "so", "if", "then", "than", "too", "only",
    "now", "here", "there", "when", "where", "why", "how", "what", "who",
    # agent name
    "lumina", "fred", "frédéric",
    "avec", "dans", "pour", "mais", "donc", "alors", "comme", "cette",
    "cela", "être", "avoir", "faire", "tout", "tous", "nous", "vous",
    "quoi", "quel", "quelle", "quand", "pourquoi", "comment", "sans",
    "je", "tu", "il", "elle", "on", "me", "te", "se", "est", "suis",
    "sont", "dois", "doit", "faire", "fait", "ma", "mon", "mes", "au",
    "aux", "du", "des", "les", "une", "un", "et", "ou", "pas", "qui",
    "que", "quoi", "où", "leur", "leurs", "nous", "vous", "dans", "sur",
    # Conversation fillers and inflected forms frequently extracted as topics.
    "toujours", "quelles", "quels", "assez", "sois", "soit", "soyez",
    "savoir", "curieux", "curieuse", "curiosité", "tente", "essayez",
    "essaie", "peux", "peut", "pourrais", "pourrait", "dites", "faut",
    "semble", "sembler", "vraiment",
}

# Minimum character length for a concept to be kept
_MIN_CONCEPT_LEN = 4

# Concepts that are too generic even if not in stopwords
_GENERIC_CONCEPTS = {
    "thing", "things", "something", "anything", "everything", "nothing",
    "someone", "anyone", "everyone", "person", "people", "world", "life",
    "work", "working", "done", "doing", "able", "going", "being",
    "different", "important", "possible", "available",
    "chose", "choses", "truc", "trucs",
}

_EXTRACTION_PROMPT = """Analyze only the user's message. Return one minified JSON object only, with no reasoning, markdown, or prose; keep it under 300 output tokens. Use empty arrays/strings and cognitive_load 0.3 when unsupported.

Upstream semantic act: {turn_kind_hint}
Message: {user_input}

Schema: {{"turn_kind":"topic|retrieval|social|instruction|feedback|follow_up|decision|other","goal_signal":"continuing_commitment|topic_only|none","goal_signal_evidence":"exact quote or empty","uncertainty_signal":{{"present":false,"issue":"","evidence":"exact quote or empty","kind":"user_exchange","salience":0.0}},"concepts":[{{"name":"","evidence":"exact quote"}}],"relations":[{{"from":"","to":"","type":"leads_to|related_to|part_of|causes|contradicts|enables","evidence":"exact quote"}}],"profile_claims":[{{"category":"preference|dislike|interest|characteristic","value":"","evidence":"exact first-person quote","assertion":"explicit_first_person","durability":"durable"}}],"dominant_topic":"one concept name or empty","cognitive_load":0.3}}

Rules: when the upstream semantic act is a recognized label, copy it exactly to turn_kind; do not reclassify it. Otherwise classify the user's primary act, not the assistant response. A request to explain, investigate, or discuss a subject is topic; an operational command that changes what the assistant/system should do is instruction. A request to recall prior conversation is retrieval; choosing among actions is decision. A continuing commitment must be explicit and its evidence an exact contiguous quote. Mark uncertainty only when the user asks to resolve an unknown, doubt, or conflict, with exact evidence; an ordinary question alone is not uncertainty. Include only source-grounded concepts, relations, and explicit durable first-person profile claims. Limit output to 4 concepts, 2 relations, and 2 profile claims. Do not infer relations from co-occurrence. dominant_topic must be one of concepts. No extra keys."""


def _decode_semantic_extraction_object(raw: str) -> dict[str, Any]:
    """Decode the extraction schema while tolerating harmless provider wrappers.

    A response is accepted only when a top-level object contains a field from
    this extractor's contract. Truncated or otherwise malformed JSON remains
    an explicit extraction failure, so this does not turn partial output into
    learned facts.
    """
    text = str(raw or "").strip()
    try:
        value = json.loads(text)
    except json.JSONDecodeError as strict_error:
        decoder = json.JSONDecoder()
        contract_keys = {
            "turn_kind", "concepts", "relations", "dominant_topic",
            "profile_claims", "uncertainty_signal", "goal_signal",
        }
        for index, char in enumerate(text):
            if char != "{":
                continue
            try:
                candidate, _end = decoder.raw_decode(text, index)
            except json.JSONDecodeError:
                continue
            if isinstance(candidate, dict) and contract_keys.intersection(candidate):
                return candidate
        raise strict_error
    if not isinstance(value, dict):
        raise json.JSONDecodeError(
            "Semantic extraction response must be a JSON object", text, 0,
        )
    return value

_RELATION_TYPES = {"leads_to", "related_to", "part_of", "causes", "contradicts", "enables"}
_TURN_KINDS = {"topic", "retrieval", "social", "self_report", "instruction", "feedback", "follow_up", "decision", "other"}
_GOAL_SIGNALS = {"continuing_commitment", "topic_only", "none"}
_MAX_DEFERRED_RETRIES = 30
_DEFERRED_RETRY_DELAY_SECONDS = 1.0


class _SemanticParseResult:
    """Seven-field legacy parse tuple plus non-positional source metadata."""

    def __init__(self, values, profile_claims=None, uncertainty_signal=None,
                 extraction_status="completed", error_type="",
                 affect_interpretations=None, affect_interpretation_feedback=None,
                 affect_feedback_parse_status="not_evaluated"):
        self._values = tuple(values)
        self.profile_claims = list(profile_claims or [])
        self.uncertainty_signal = dict(uncertainty_signal or {})
        self.extraction_status = str(extraction_status or "completed")
        self.error_type = str(error_type or "")
        self.affect_interpretations = list(affect_interpretations or [])
        self.affect_interpretation_feedback = dict(affect_interpretation_feedback or {})
        self.affect_feedback_parse_status = str(affect_feedback_parse_status or "not_evaluated")

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def __getitem__(self, key):
        return self._values[key]


class SemanticExtractor:
    """
    Real-time concept extractor. Runs in a daemon thread so it never
    blocks the main response loop.
    """

    def __init__(self, semantic_memory: SemanticMemory, llm_fn=None, organism=None):
        self._memory = semantic_memory
        self._llm    = llm_fn        # optional: fn(prompt: str) -> str
        self._organism = organism
        self._lock   = threading.Lock()
        self._queue: queue.Queue = queue.Queue()
        self._worker_running = False

    def set_llm(self, llm_fn):
        """Set or update the LLM function (called once ai_system is ready)."""
        self._llm = llm_fn

    def extract_async(
        self,
        user_input:    str,
        response:      str,
        meta_scores:   Optional[Dict] = None,
        workspace=None,
        observation_role: str = "user_topic",
        turn_id: str = "",
        completion_callback=None,
        turn_kind_hint: str = "",
        uncertainty_candidate: bool = False,
        goal_commitment_candidate: bool = False,
        profile_claim_candidate_hint: bool = False,
        user_id: str = "",
        cycle_id: Optional[int] = None,
        affect_interpretation_allowed: bool = True,
    ):
        """Queue a completed turn for semantic extraction.

        ``meta_scores`` remains accepted for caller compatibility, but is not
        persisted as capability evidence: current MetaCognition scores are
        heuristic proxies without independent outcome validation.
        """
        role = str(observation_role or "user_topic")
        if role not in {"user_topic", "peer_topic"}:
            role = "user_topic"
        completion_future = Future()
        item = (
            user_input, response, None, workspace, role,
            str(turn_id or ""), completion_callback,
            str(turn_kind_hint or "").strip().casefold(),
            bool(uncertainty_candidate), 0, completion_future,
            bool(goal_commitment_candidate), bool(profile_claim_candidate_hint),
            str(user_id or "").strip(), cycle_id,
            bool(affect_interpretation_allowed),
        )
        with self._lock:
            self._queue.put_nowait(item)
            if self._worker_running:
                return completion_future
            self._worker_running = True
        threading.Thread(
            target=self._drain_queue,
            daemon=True,
            name="SemanticExtractor",
        ).start()
        return completion_future

    def _drain_queue(self) -> None:
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                with self._lock:
                    if self._queue.empty():
                        self._worker_running = False
                        return
                continue
            try:
                try:
                    receipt = self._extract(
                        *item[:9],
                        goal_commitment_candidate=(bool(item[11]) if len(item) > 11 else False),
                        profile_claim_candidate_hint=(
                            bool(item[12]) if len(item) > 12 else False
                        ),
                        user_id=(str(item[13] or "") if len(item) > 13 else ""),
                        cycle_id=(item[14] if len(item) > 14 else None),
                        affect_interpretation_allowed=(
                            bool(item[15]) if len(item) > 15 else True
                        ),
                    )
                except Exception as extraction_error:
                    # A malformed/provider-specific turn must resolve its
                    # receipt and must not kill the sole queue worker. Without
                    # this boundary, `_worker_running` stayed True after the
                    # thread died, so every later extraction could remain
                    # queued forever with an unresolved Future.
                    logger.exception(
                        "[SemanticExtractor] unexpected worker failure for turn %s",
                        str(item[5] or "")[:120],
                    )
                    receipt = {
                        "type": "semantic_extraction_receipt",
                        "status": "failed",
                        "learning_status": "worker_exception",
                        "turn_id": str(item[5] or "") or None,
                        "cycle_id": item[14] if len(item) > 14 else None,
                        "source_message_sha256": hashlib.sha256(
                            str(item[0] or "").encode("utf-8")
                        ).hexdigest(),
                        "profile_claims": [],
                        "profile_claims_status": "unavailable",
                        "error_type": type(extraction_error).__name__,
                    }
                retry_count = int(item[9]) if len(item) > 9 else 0
                wait_for_idle = receipt.pop("_wait_for_provider_idle", None)
                if receipt.get("status") == "deferred":
                    if callable(wait_for_idle) or retry_count < _MAX_DEFERRED_RETRIES:
                        self._schedule_retry((
                            *item[:9], retry_count + 1,
                            item[10] if len(item) > 10 else None,
                            item[11] if len(item) > 11 else False,
                            item[12] if len(item) > 12 else False,
                            item[13] if len(item) > 13 else "",
                            item[14] if len(item) > 14 else None,
                            item[15] if len(item) > 15 else True,
                        ), wait_for_idle=wait_for_idle)
                        continue
                    receipt.update({
                        "status": "failed",
                        "learning_status": "deferred_retry_exhausted",
                        "retry_exhausted": True,
                    })
                completion_callback = item[6] if len(item) > 6 else None
                completion_result = receipt
                if callable(completion_callback):
                    try:
                        callback_result = completion_callback(receipt)
                        if callback_result is not None:
                            completion_result = callback_result
                    except Exception as callback_error:
                        logger.debug(
                            "[SemanticExtractor] Completion receipt callback failed: %s",
                            callback_error,
                        )
                # Private source-grounded labels are only for the callback;
                # do not expose them through the completion Future.
                receipt.pop("_grounded_concepts", None)
                completion_future = item[10] if len(item) > 10 else None
                if isinstance(completion_future, Future) and not completion_future.done():
                    completion_future.set_result(completion_result)
            finally:
                self._queue.task_done()

    def _schedule_retry(self, item, *, wait_for_idle=None) -> None:
        """Requeue provider-deferred work after capacity returns, off-worker."""
        def _enqueue_retry():
            should_start_worker = False
            with self._lock:
                self._queue.put_nowait(item)
                if not self._worker_running:
                    self._worker_running = True
                    should_start_worker = True
            if should_start_worker:
                threading.Thread(
                    target=self._drain_queue,
                    daemon=True,
                    name="SemanticExtractor",
                ).start()

        if callable(wait_for_idle):
            def _wait_until_available():
                try:
                    if wait_for_idle():
                        _enqueue_retry()
                        return
                except Exception:
                    logger.debug(
                        "Semantic extraction provider-idle wait failed; using timed retry.",
                        exc_info=True,
                    )
                retry_timer = threading.Timer(
                    _DEFERRED_RETRY_DELAY_SECONDS, _enqueue_retry,
                )
                retry_timer.daemon = True
                retry_timer.start()

            threading.Thread(
                target=_wait_until_available,
                daemon=True,
                name="SemanticExtractorProviderWait",
            ).start()
            return

        retry_timer = threading.Timer(_DEFERRED_RETRY_DELAY_SECONDS, _enqueue_retry)
        retry_timer.daemon = True
        retry_timer.start()

    def _extract(self, user_input, response, meta_scores, workspace,
                 observation_role="user_topic", turn_id="", completion_callback=None,
                 turn_kind_hint="", uncertainty_candidate=False,
                 goal_commitment_candidate=False,
                 profile_claim_candidate_hint=False, user_id="", cycle_id=None,
                 affect_interpretation_allowed=True):
        receipt = {
            "type": "semantic_extraction_receipt",
            "status": "failed",
            "turn_id": str(turn_id or "") or None,
            "cycle_id": cycle_id,
            "owner_user_id": str(user_id or "").strip() or None,
            "source_message_sha256": hashlib.sha256(
                str(user_input or "").encode("utf-8")
            ).hexdigest(),
            "concepts_parsed": 0,
            "concept_upsert_calls_returned": 0,
            "concepts_persisted": 0,
            "observation_calls_returned": 0,
            "observations_persisted": 0,
            "relation_upsert_calls_returned": 0,
            "relations_persisted": 0,
            "dominant_topic_selected": False,
            "persistence_status": "unverified",
            "cag_status": "not_available",
            "workspace_status": "not_requested",
            "profile_claims": [],
            "profile_claims_status": "unavailable",
            "uncertainty_candidate": bool(uncertainty_candidate),
            "continuing_commitment_candidate": bool(goal_commitment_candidate),
        }
        try:
            t0 = time.time()
            # Some upstream stages already know the conversational act from
            # the route that produced the answer (e.g. a deterministic affect
            # report or a source-backed memory recall). Preserve that evidence
            # instead of spending another LLM call to rediscover it.
            trusted_hint = str(turn_kind_hint or "").strip().casefold()
            profile_claims = []
            uncertainty_signal = {}
            affect_interpretations = []
            affect_interpretation_feedback = {}
            affect_feedback_parse_status = "not_evaluated"
            parse_status = "not_needed_upstream_classification"
            preserved_turn_kinds = {"retrieval", "social", "self_report", "instruction", "feedback", "follow_up", "other"}
            extract_user_uncertainty = bool(
                uncertainty_candidate and observation_role == "user_topic"
            )
            extract_user_profile_claims = bool(
                profile_claim_candidate_hint
                and observation_role == "user_topic"
                and trusted_hint in {"topic", "feedback", "instruction"}
            )
            affect_candidates = self._affect_interpretation_candidates()
            extract_affect_semantics = bool(
                affect_interpretation_allowed
                and observation_role == "user_topic"
                and (
                    (trusted_hint == "self_report" and (
                        affect_candidates["uninterpreted"]
                        or affect_candidates["event_uninterpreted"]
                    ))
                    or (trusted_hint in {"feedback", "follow_up"} and (
                        affect_candidates["pending"] or affect_candidates["revisable"]
                        or affect_candidates["event_pending"]
                        or affect_candidates["event_revisable"]
                    ))
                )
            )
            if not affect_interpretation_allowed and observation_role == "user_topic":
                receipt["affect_interpretation_status"] = (
                    "skipped_upstream_affect_policy"
                )
            if (
                trusted_hint in preserved_turn_kinds
                and not extract_user_uncertainty
                and not extract_user_profile_claims
                and not extract_affect_semantics
            ):
                parsed = ([], [], "", 0.3, trusted_hint, "none", "")
                receipt["classification_source"] = "upstream_turn_contract"
                receipt["parse_status"] = "not_needed_upstream_classification"
            else:
                # The queue worker runs on a fresh thread, so ContextVars from
                # the response turn do not propagate automatically. Restore its
                # opaque turn ID so the provider event has a causal parent.
                from core.turn_execution_context import current_turn_id, set_current_turn_id
                turn_context_token = set_current_turn_id(turn_id)
                try:
                    parsed = self._parse(
                        user_input, response, turn_kind_hint=trusted_hint,
                    )
                    parse_status = str(
                        getattr(parsed, "extraction_status", "completed") or "completed"
                    )
                    parse_error_type = str(getattr(parsed, "error_type", "") or "")
                    receipt["parse_status"] = parse_status
                    if parse_error_type:
                        receipt["parse_error_type"] = parse_error_type
                    # Other semantic work (for example an affect
                    # interpretation) can require this parse even when the
                    # turn is not eligible to teach the durable user profile.
                    # A model-produced claim must not cross that boundary just
                    # because the parser happened to run for another purpose.
                    profile_claims = (
                        list(getattr(parsed, "profile_claims", []))
                        if extract_user_profile_claims else []
                    )
                    uncertainty_signal = dict(
                        getattr(parsed, "uncertainty_signal", {}) or {}
                    )
                    affect_interpretations = list(
                        getattr(parsed, "affect_interpretations", []) or []
                    )
                    affect_interpretation_feedback = dict(
                        getattr(parsed, "affect_interpretation_feedback", {}) or {}
                    )
                    affect_feedback_parse_status = str(
                        getattr(parsed, "affect_feedback_parse_status", "not_evaluated")
                        or "not_evaluated"
                    )
                finally:
                    current_turn_id.reset(turn_context_token)
                if parse_status == "not_needed_upstream_classification":
                    pass
                elif trusted_hint == "decision" and len(parsed) >= 5 and parse_status == "completed":
                    # The foreground decision analyzer already classified the
                    # conversational act. Keep semantic concept extraction in
                    # this post-response worker, but don't spend another model
                    # call rediscovering whether the user asked for a decision.
                    parsed = self._replace_parse_turn_kind(parsed, "decision")
                    receipt["classification_source"] = "upstream_turn_contract_plus_semantic_extraction"
                elif trusted_hint in preserved_turn_kinds and parse_status == "completed":
                    parsed = self._replace_parse_turn_kind(parsed, trusted_hint)
                    receipt["classification_source"] = (
                        "upstream_turn_contract_plus_profile_claim_extraction"
                        if extract_user_profile_claims and not extract_user_uncertainty
                        else "upstream_turn_contract_plus_affect_interpretation"
                        if extract_affect_semantics
                        else "upstream_turn_contract_plus_uncertainty_extraction"
                    )
                else:
                    receipt["classification_source"] = (
                        "semantic_llm" if parse_status == "completed"
                        else "semantic_llm_unavailable"
                    )
            if len(parsed) >= 7:
                concepts, relations, topic, cog_load, turn_kind, goal_signal, goal_signal_evidence = parsed[:7]
            elif len(parsed) >= 6:
                concepts, relations, topic, cog_load, turn_kind, goal_signal = parsed[:6]
                goal_signal_evidence = ""
            elif len(parsed) >= 5:
                concepts, relations, topic, cog_load, turn_kind = parsed[:5]
                goal_signal = "none"
                goal_signal_evidence = ""
            else:
                # Preserve compatibility for integrations that provide the
                # pre-turn-kind four-value parser contract. The production
                # parser always returns an explicit classification.
                concepts, relations, topic, cog_load = parsed
                turn_kind = "topic"
                goal_signal = "none"
                goal_signal_evidence = ""
            if turn_kind not in _TURN_KINDS:
                turn_kind = "unclassified"
            receipt["profile_claims"] = profile_claims
            receipt["profile_claim_candidate_authorized"] = bool(
                extract_user_profile_claims
            )
            receipt["profile_claims_status"] = (
                "unavailable" if extract_user_profile_claims and (
                    parse_status not in {"completed", "not_needed_upstream_classification"}
                    or turn_kind == "unclassified"
                ) else
                "grounded_candidates" if profile_claims else
                "no_grounded_claim" if extract_user_profile_claims else
                "not_attempted"
            )
            if goal_signal not in _GOAL_SIGNALS:
                goal_signal = "none"
            normalized_input = " ".join(str(user_input or "").casefold().split())
            normalized_evidence = " ".join(
                str(goal_signal_evidence or "").casefold().split()
            )
            goal_signal_evidence_valid = bool(
                goal_signal == "continuing_commitment"
                and goal_commitment_candidate
                and normalized_evidence
                and normalized_evidence in normalized_input
            )
            if goal_signal == "continuing_commitment" and not goal_signal_evidence_valid:
                goal_signal = "topic_only"
                goal_signal_evidence = ""
            elif goal_signal != "continuing_commitment":
                goal_signal_evidence = ""
            receipt["turn_kind"] = turn_kind
            receipt["goal_signal"] = goal_signal
            receipt["goal_signal_evidence_valid"] = goal_signal_evidence_valid
            uncertainty_receipt = {
                "status": (
                    "no_grounded_signal"
                    if uncertainty_candidate and observation_role == "user_topic"
                    else "not_candidate"
                ),
                "recorded": False,
            }
            if uncertainty_signal:
                if observation_role != "user_topic":
                    uncertainty_receipt = {
                        "status": "skipped_non_user_source", "recorded": False,
                    }
                elif callable(getattr(workspace, "record_uncertainty", None)):
                    uncertainty_receipt = workspace.record_uncertainty(
                        source_type=(
                            "user_exchange:" + str(
                                uncertainty_signal.get("kind") or "uncertainty"
                            )
                        ),
                        source_module="semantic_extractor",
                        source_ref=str(turn_id or "") or hashlib.sha256(
                            str(user_input or "").encode("utf-8")
                        ).hexdigest()[:24],
                        turn_id=str(turn_id or ""),
                        cycle_id=cycle_id,
                        question=str(uncertainty_signal.get("issue") or ""),
                        evidence=str(uncertainty_signal.get("evidence") or ""),
                        salience=uncertainty_signal.get("salience", 0.5),
                    )
                else:
                    uncertainty_receipt = {
                        "status": "workspace_unavailable", "recorded": False,
                    }
            receipt["uncertainty_source_receipt"] = uncertainty_receipt
            receipt["affect_interpretation_receipt"] = self._apply_affect_semantics(
                affect_interpretations, affect_interpretation_feedback,
                user_input=user_input, response=response, turn_id=turn_id,
                observation_role=observation_role,
                feedback_parse_status=affect_feedback_parse_status,
            )
            receipt["concepts_parsed"] = len(concepts)
            receipt["dominant_topic_selected"] = bool(topic and topic in concepts)

            if turn_kind not in {"topic", "decision"}:
                parse_failed = receipt.get("parse_status") in {"failed", "unavailable"}
                receipt.update({
                    "status": "degraded" if parse_failed else "completed",
                    "learning_status": (
                        "skipped_semantic_parse_failure" if parse_failed
                        else "skipped_non_topic_turn"
                    ),
                    "persistence_status": "not_needed",
                    "cag_status": (
                        "skipped_semantic_parse_failure" if parse_failed
                        else "skipped_non_topic_turn"
                    ),
                    "workspace_status": (
                        "uncertainty_recorded"
                        if uncertainty_receipt.get("recorded") else "not_requested"
                    ),
                    "curiosity_status": "skipped_non_topic_turn",
                    "curiosity_topic_selected": False,
                })
                receipt["duration_ms"] = round((time.time() - t0) * 1000, 3)
                logger.info(
                    "[SemanticExtractor] skipped durable learning for %s turn %s",
                    turn_kind, str(turn_id or "")[:48],
                )
                return receipt

            receipt["learning_status"] = (
                "accepted_decision_turn" if turn_kind == "decision"
                else "accepted_topic_turn"
            )
            # Private callback payload: only the completion callback may use
            # these user-grounded labels for the behavioural topic profile.
            # PersonaBridge removes this field before recording the public
            # redacted turn receipt.
            receipt["_grounded_concepts"] = list(dict.fromkeys(concepts[:8]))

            # Curiosity receives only the dominant concept selected from, and
            # grounded in, this human-authored turn. The old organism cycle
            # guessed a topic from the first long tokens before semantic
            # extraction, which promoted prompt fragments into goals.
            if observation_role == "user_topic" and topic and topic in concepts:
                curiosity = getattr(self._organism, "curiosity", None)
                if curiosity is None:
                    receipt["curiosity_status"] = "unavailable"
                    receipt["curiosity_topic_selected"] = True
                else:
                    try:
                        curiosity_level = curiosity.stimulate(
                            topic, amount=0.15, source="user_semantic",
                            source_turn_id=turn_id,
                        )
                        receipt["curiosity_status"] = "stimulated"
                        receipt["curiosity_topic_selected"] = True
                        receipt["curiosity_level_after"] = curiosity_level
                    except Exception as curiosity_error:
                        receipt["curiosity_status"] = "failed"
                        receipt["curiosity_topic_selected"] = True
                        receipt["curiosity_error_type"] = type(curiosity_error).__name__
            elif observation_role == "peer_topic":
                receipt["curiosity_status"] = "skipped_peer_source"
                receipt["curiosity_topic_selected"] = bool(topic and topic in concepts)
            else:
                receipt["curiosity_status"] = "no_grounded_dominant_topic"
                receipt["curiosity_topic_selected"] = False

            # CAG receives the concepts this extractor already grounded in the
            # incoming message. This avoids its former independent heuristic
            # pass over the concatenated user + assistant text.
            try:
                from core.state import state as runtime_state
                active_context = getattr(runtime_state, "acc", None)
                update_topics = getattr(active_context, "update_semantic_topics", None)
                if callable(update_topics):
                    update_topics(
                        concepts,
                        topic=topic,
                        evidence_text=user_input or "",
                        source_role=observation_role,
                    )
                    receipt["cag_status"] = "completed"
            except Exception as context_error:
                receipt["cag_status"] = "failed"
                receipt["cag_error_type"] = type(context_error).__name__
                logger.debug("CAG semantic-topic update unavailable: %s", context_error)

            # Write to semantic memory
            for c in concepts:
                concept_id = self._memory.upsert_concept(c, strength_boost=0.04)
                receipt["concept_upsert_calls_returned"] += 1
                if isinstance(concept_id, int) and concept_id >= 0:
                    receipt["concepts_persisted"] += 1
            # Keep interlocutor topics distinct from assistant prose and from
            # other interlocutors. FLUX may contribute shared concepts, but its
            # utterances must never qualify as human-originated goal evidence.
            is_peer = observation_role == "peer_topic"
            # Observations must describe the concepts accepted by this turn's
            # parser. Re-running the lexical fallback here silently re-added
            # surface words even when the LLM had already selected a smaller,
            # grounded semantic set.
            for c in dict.fromkeys(concepts):
                observation_persisted = self._memory.record_observation(
                    c,
                    source="peer_dialogue" if is_peer else "conversation",
                    role=observation_role,
                    confidence=0.8,
                    turn_id=turn_id,
                    goal_signal=(
                        goal_signal if c == topic and observation_role == "user_topic"
                        else "topic_only"
                    ),
                    goal_signal_evidence=(
                        goal_signal_evidence
                        if c == topic and observation_role == "user_topic"
                        else ""
                    ),
                    user_id=(user_id if observation_role == "user_topic" else ""),
                )
                receipt["observation_calls_returned"] += 1
                if observation_persisted is True:
                    receipt["observations_persisted"] += 1
            for rel in relations:
                relation_persisted = self._memory.upsert_relation(
                    rel["from"], rel["to"], rel["type"], weight_boost=0.05)
                receipt["relation_upsert_calls_returned"] += 1
                if relation_persisted is True:
                    receipt["relations_persisted"] += 1

            attempted_writes = sum(receipt[key] for key in (
                "concept_upsert_calls_returned",
                "observation_calls_returned",
                "relation_upsert_calls_returned",
            ))
            confirmed_writes = sum(receipt[key] for key in (
                "concepts_persisted", "observations_persisted", "relations_persisted",
            ))
            receipt["persistence_status"] = (
                "not_needed" if attempted_writes == 0 else
                "confirmed" if confirmed_writes == attempted_writes else
                "partial" if confirmed_writes else
                "unverified"
            )

            # Broadcast dominant topic into Global Workspace
            if workspace and topic:
                try:
                    workspace.broadcast(
                        source   = "peer_semantic_extractor" if is_peer else "semantic_extractor",
                        content  = (
                            f"peer hypothesis: {topic} — extracted concepts: {', '.join(concepts[:3])}"
                            if is_peer else
                            f"semantic: {topic} — concepts: {', '.join(concepts[:3])}"
                        ),
                        priority = 0.4,
                    )
                    receipt["workspace_status"] = "completed"
                except Exception as workspace_error:
                    receipt["workspace_status"] = "failed"
                    receipt["workspace_error_type"] = type(workspace_error).__name__

            receipt["status"] = (
                "partial" if "failed" in {
                    receipt["cag_status"], receipt["workspace_status"],
                } else "completed"
            )

            elapsed = time.time() - t0
            receipt["duration_ms"] = round(elapsed * 1000, 3)
            logger.info(
                f"[SemanticExtractor] {len(concepts)} concepts, "
                f"{len(relations)} relations — topic: '{topic}' in {elapsed*1000:.0f}ms"
            )
        except Exception as e:
            receipt["error_type"] = type(e).__name__
            if getattr(e, "semantic_learning_deferred", False):
                receipt.update({
                    "status": "deferred",
                    "learning_status": "deferred_provider_busy",
                })
                wait_for_idle = getattr(e, "wait_for_idle", None)
                if callable(wait_for_idle):
                    receipt["_wait_for_provider_idle"] = wait_for_idle
            logger.debug(f"[SemanticExtractor] Error: {e}")
        return receipt

    def _parse(self, user_input: str, response: str, turn_kind_hint: str = ""
               ) -> Tuple[List[str], List[Dict], str, float, str, str, str]:
        """Compatibility wrapper for callers using the original seven-field contract."""
        parsed = self._parse_with_profile(
            user_input, response, turn_kind_hint=turn_kind_hint,
        )
        return _SemanticParseResult(
            parsed[:7],
            parsed[7] if len(parsed) >= 8 else getattr(parsed, "profile_claims", []),
            parsed[8] if len(parsed) >= 9 else getattr(parsed, "uncertainty_signal", {}),
            extraction_status=getattr(parsed, "extraction_status", "completed"),
            error_type=getattr(parsed, "error_type", ""),
            affect_interpretations=getattr(parsed, "affect_interpretations", []),
            affect_interpretation_feedback=getattr(parsed, "affect_interpretation_feedback", {}),
            affect_feedback_parse_status=getattr(parsed, "affect_feedback_parse_status", "not_evaluated"),
        )

    def _affect_interpretation_candidates(self) -> dict[str, dict[str, Any]]:
        """Read sourced event and recurring-pattern interpretations eligible for review."""
        try:
            affect = getattr(getattr(self._organism, "ai_system", None), "emotional_state", None)
            snapshot_fn = getattr(affect, "get_self_model_snapshot", None)
            snapshot = snapshot_fn(event_limit=8) if callable(snapshot_fn) else {}
            channels = snapshot.get("learned_channels", {}) if isinstance(snapshot, dict) else {}
            result = {
                "consolidated": {}, "uninterpreted": {}, "pending": {}, "revisable": {},
                "event_uninterpreted": {}, "event_pending": {}, "event_revisable": {},
            }
            if not isinstance(channels, dict):
                channels = {}
            for concept_id, channel in channels.items():
                if not isinstance(channel, dict) or channel.get("status") != "consolidated":
                    continue
                ledger = channel.get("episode_ledger", [])
                event_ids = list(dict.fromkeys(
                    str(item.get("event_id") or "")[:128]
                    for item in ledger if isinstance(item, dict) and item.get("event_id")
                ))[-16:] if isinstance(ledger, (list, tuple)) else []
                candidate = {
                    "concept_id": str(concept_id)[:48],
                    "dimensions": channel.get("dimensions", {}),
                    "measurement_refs": channel.get("measurement_refs", {}),
                    "episodes": int(channel.get("episodes", 0) or 0),
                    "episode_ids": event_ids,
                    "interpretation": (
                        dict(channel["interpretations"][-1])
                        if isinstance(channel.get("interpretations"), (list, tuple))
                        and channel["interpretations"]
                        and isinstance(channel["interpretations"][-1], dict)
                        else {}
                    ),
                }
                result["consolidated"][candidate["concept_id"]] = candidate
                if candidate["interpretation"].get("status") == "hypothesis":
                    result["pending"][candidate["concept_id"]] = candidate
                elif candidate["interpretation"].get("status") == "accepted":
                    result["revisable"][candidate["concept_id"]] = candidate
                else:
                    result["uninterpreted"][candidate["concept_id"]] = candidate
            events = snapshot.get("recent_events", []) if isinstance(snapshot, dict) else []
            for event in events if isinstance(events, list) else []:
                if not isinstance(event, dict):
                    continue
                event_id = str(event.get("source_event_id") or "")[:128]
                appraisal = event.get("appraisal")
                refs = event.get("appraisal_measurement_refs")
                deltas = event.get("changes")
                if not (
                    event_id and isinstance(appraisal, dict) and len(appraisal) >= 2
                    and isinstance(refs, dict) and set(appraisal) == set(refs)
                    and len(set(str(value) for value in refs.values())) >= 2
                    and isinstance(deltas, dict) and deltas
                    and all(
                        isinstance(value, (int, float)) and math.isfinite(float(value))
                        for value in appraisal.values()
                    )
                ):
                    continue
                history = event.get("interpretations", [])
                interpretation = (
                    dict(history[-1])
                    if isinstance(history, list) and history and isinstance(history[-1], dict)
                    else {}
                )
                candidate = {
                    "event_id": event_id,
                    "event_type": str(event.get("event_type") or "")[:80],
                    "source": str(event.get("source") or "")[:80],
                    "turn_id": str(event.get("turn_id") or "")[:96],
                    "cycle_id": str(event.get("cycle_id") or "")[:96],
                    "appraisal": dict(appraisal),
                    "measurement_refs": dict(refs),
                    "channel_deltas": dict(deltas),
                    "interpretation": interpretation,
                }
                status = str(interpretation.get("status") or "")
                if status == "hypothesis":
                    result["event_pending"][event_id] = candidate
                elif status == "accepted":
                    result["event_revisable"][event_id] = candidate
                else:
                    result["event_uninterpreted"][event_id] = candidate
            return result
        except Exception:
            return {
                "consolidated": {}, "uninterpreted": {}, "pending": {}, "revisable": {},
                "event_uninterpreted": {}, "event_pending": {}, "event_revisable": {},
            }

    @staticmethod
    def _replace_parse_turn_kind(parsed, turn_kind: str):
        values = (*parsed[:4], turn_kind, *parsed[5:])
        if not isinstance(parsed, _SemanticParseResult):
            return values
        return _SemanticParseResult(
            values,
            profile_claims=parsed.profile_claims,
            uncertainty_signal=parsed.uncertainty_signal,
            extraction_status=parsed.extraction_status,
            error_type=parsed.error_type,
            affect_interpretations=parsed.affect_interpretations,
            affect_interpretation_feedback=parsed.affect_interpretation_feedback,
            affect_feedback_parse_status=parsed.affect_feedback_parse_status,
        )

    def _apply_affect_semantics(self, proposals, feedback, *, user_input: str,
                                response: str, turn_id: str,
                                observation_role: str = "user_topic",
                                feedback_parse_status: str = "not_evaluated"):
        """Apply only provider output with exact text and episode provenance."""
        receipt = {
            "status": "not_requested", "proposals_recorded": 0,
            "feedback_recorded": 0,
            "feedback_parse_status": str(feedback_parse_status or "not_evaluated"),
        }
        if observation_role != "user_topic":
            receipt["status"] = "skipped_non_user_source"
            return receipt
        try:
            affect = getattr(getattr(self._organism, "ai_system", None), "emotional_state", None)
            record = getattr(affect, "record_affect_interpretation", None)
            apply_feedback = getattr(affect, "apply_affect_interpretation_feedback", None)
            record_event = getattr(affect, "record_event_affect_interpretation", None)
            apply_event_feedback = getattr(affect, "apply_event_affect_interpretation_feedback", None)
            candidates = self._affect_interpretation_candidates()
            receipt["pending_event_candidate_count"] = min(
                1000, len(candidates.get("event_pending", {}))
                + len(candidates.get("event_revisable", {})),
            )
            if callable(record) or callable(record_event):
                for item in proposals[:2]:
                    event_id = str(item.get("event_id") or "")[:128]
                    if event_id:
                        candidate = candidates["event_uninterpreted"].get(event_id)
                        quote = " ".join(str(item.get("evidence_quote") or "").split())
                        response_source = " ".join(str(response or "").casefold().split())
                        if (candidate and callable(record_event) and quote
                                and " ".join(quote.casefold().split()) in response_source):
                            result = record_event(
                                event_id, text=item.get("text", ""),
                                language=item.get("language", "und"),
                                evidence_quote=quote, source_turn_id=turn_id,
                            )
                            if result.get("status") == "event_interpretation_recorded":
                                receipt["proposals_recorded"] += 1
                        continue
                    if not callable(record):
                        continue
                    candidate = candidates["consolidated"].get(str(item.get("concept_id") or ""))
                    if not candidate:
                        continue
                    quote = " ".join(str(item.get("evidence_quote") or "").split())
                    response_source = " ".join(str(response or "").casefold().split())
                    if not quote or " ".join(quote.casefold().split()) not in response_source:
                        continue
                    event_ids = item.get("episode_ids", [])
                    if not isinstance(event_ids, list) or len(set(event_ids) & set(candidate["episode_ids"])) < 2:
                        continue
                    result = record(
                        candidate["concept_id"], text=item.get("text", ""),
                        language=item.get("language", "und"), evidence_quote=quote,
                        episode_ids=event_ids, source_turn_id=turn_id,
                    )
                    if result.get("status") == "hypothesis_recorded":
                        receipt["proposals_recorded"] += 1
            if isinstance(feedback, dict) and feedback.get("event_id"):
                event_id = str(feedback.get("event_id") or "")[:128]
                target = (
                    candidates["event_pending"].get(event_id)
                    or candidates["event_revisable"].get(event_id)
                )
                quote = " ".join(str(feedback.get("evidence_quote") or "").split())
                source = " ".join(str(user_input or "").casefold().split())
                if (target and callable(apply_event_feedback) and quote
                        and " ".join(quote.casefold().split()) in source):
                    result = apply_event_feedback(
                        event_id, action=feedback.get("action", ""),
                        text=feedback.get("text", ""), evidence_quote=quote,
                        user_message=user_input, source_turn_id=turn_id,
                    )
                    if result.get("status") in {
                        "event_interpretation_endorse", "event_interpretation_revise",
                        "event_interpretation_reject",
                    }:
                        receipt["feedback_recorded"] += 1
            if callable(apply_feedback) and feedback and not feedback.get("event_id"):
                target_id = str(feedback.get("concept_id") or "")
                target = (
                    candidates["pending"].get(target_id)
                    or candidates["revisable"].get(target_id)
                )
                quote = " ".join(str(feedback.get("evidence_quote") or "").split())
                source = " ".join(str(user_input or "").casefold().split())
                if target and quote and " ".join(quote.casefold().split()) in source:
                    result = apply_feedback(
                        target["concept_id"], action=feedback.get("action", ""),
                        text=feedback.get("text", ""), evidence_quote=quote,
                        user_message=user_input, source_turn_id=turn_id,
                    )
                    if result.get("status") in {
                        "interpretation_endorse", "interpretation_revise", "interpretation_reject",
                    }:
                        receipt["feedback_recorded"] += 1
            attempted = receipt["proposals_recorded"] + receipt["feedback_recorded"]
            receipt["status"] = "recorded" if attempted else "no_grounded_update"
        except Exception as exc:
            receipt["status"] = "failed"
            receipt["error_type"] = type(exc).__name__
        return receipt

    def _parse_with_profile(self, user_input: str, response: str, turn_kind_hint: str = ""):
        """Extract semantic topics and evidence-grounded user profile claims."""

        # Durable graph evidence comes only from the authored input. If
        # assistant wording were folded into this graph, later recall and
        # associative thought could recycle Lumina's own claims as evidence.
        if not self._llm:
            # Without a semantic provider, lexical candidates are not a valid
            # substitute for classification or evidence-grounded extraction.
            return _SemanticParseResult(
                ([], [], "", 0.3, "unclassified", "none", "", [], {}),
                extraction_status="unavailable", error_type="llm_not_configured",
            )

        try:
            trusted_turn_kind = str(turn_kind_hint or "").strip().casefold()
            affect_candidates = self._affect_interpretation_candidates()
            has_affect_semantics = bool(
                (trusted_turn_kind == "self_report" and (
                    affect_candidates["uninterpreted"]
                    or affect_candidates["event_uninterpreted"]
                ))
                or (trusted_turn_kind in {"feedback", "follow_up"} and (
                    affect_candidates["pending"] or affect_candidates["revisable"]
                    or affect_candidates["event_pending"]
                    or affect_candidates["event_revisable"]
                ))
            )
            prompt = _EXTRACTION_PROMPT.format(
                user_input=user_input[:1200],
                turn_kind_hint=(
                    trusted_turn_kind
                    if trusted_turn_kind in _TURN_KINDS
                    else "uncertain"
                ),
            )
            if has_affect_semantics:
                eligible = (
                    affect_candidates["uninterpreted"]
                    if trusted_turn_kind == "self_report"
                    else {}
                )
                pending = ({**affect_candidates["revisable"], **affect_candidates["pending"]}
                           if trusted_turn_kind in {"feedback", "follow_up"} else {})
                event_interpretation_candidates = (
                    affect_candidates["event_uninterpreted"]
                    if trusted_turn_kind == "self_report" else
                    {
                        **affect_candidates["event_revisable"],
                        **affect_candidates["event_pending"],
                    } if trusted_turn_kind in {"feedback", "follow_up"} else {}
                )
                affect_context = {
                    "consolidated_channels": [
                        {
                            "concept_id": item["concept_id"],
                            "episodes": item["episodes"],
                            "dimensions": item["dimensions"],
                            "measurement_refs": item["measurement_refs"],
                            "episode_ids": item["episode_ids"],
                        }
                        for item in list(eligible.values())[:8]
                    ],
                    "pending_interpretations": [
                        {
                            "concept_id": item["concept_id"],
                            "interpretation": item["interpretation"].get("text", ""),
                            "language": item["interpretation"].get("language", "und"),
                            "source_turn_id": item["interpretation"].get("source_turn_id", ""),
                            "evidence_quote": item["interpretation"].get("evidence_quote", ""),
                            "review": item["interpretation"].get("review"),
                        }
                        for item in list(pending.values())[:8]
                    ],
                    "event_interpretation_candidates": [
                        {
                            key: item[key] for key in (
                                "event_id", "event_type", "source", "turn_id", "cycle_id",
                                "appraisal", "measurement_refs", "channel_deltas", "interpretation",
                            ) if key in item
                        }
                        for item in list(event_interpretation_candidates.values())[:8]
                    ],
                    "assistant_response": str(response or "")[:1800],
                }
                prompt = prompt.replace(
                    "No extra keys.",
                    """Affect interpretation is a separate, optional layer and does not change the user-authored topic graph. Use only supplied evidence. For a self_report turn, a one-event interpretation may be proposed only for an event in event_interpretation_candidates that has an event_id, appraisal, measurement_refs and channel_deltas; connect it to that exact event_id and cite an exact contiguous quote from assistant_response. Mark it as a hypothesis, not a measured emotion label or settled feeling. A recurring-pattern interpretation must instead cite at least two supplied episode_ids. For any turn with pending_interpretations or an event candidate whose interpretation status is hypothesis/accepted, return feedback only when the user's message clearly endorses, revises, or rejects that exact interpretation; cite an exact contiguous quote from Message. A revised interpretation may synthesize the user's correction with the supplied measurements; keep it provisional and do not claim a cause or outcome the measurements do not establish. If a prior `review.status=flagged_advisory` is present, treat it as a non-authoritative warning; compare against supplied measurements and preserve uncertainty. Ambiguity means no update. Never infer the user's emotion as Lumina's. Return empty interpretation and feedback arrays/objects when unsupported.

Affect evidence JSON: {affect_context}
Add keys: \"affect_interpretations\":[{{\"concept_id\":\"\",\"event_id\":\"\",\"text\":\"\",\"language\":\"\",\"evidence_quote\":\"\",\"episode_ids\":[]}}], \"affect_interpretation_feedback\":{{\"concept_id\":\"\",\"event_id\":\"\",\"action\":\"endorse|revise|reject\",\"text\":\"\",\"evidence_quote\":\"\"}} or null. Use exactly one target identifier per item. No extra keys.""",
                ).replace("{affect_context}", json.dumps(
                    affect_context, ensure_ascii=False, separators=(",", ":")
                ))
            raw = self._llm(prompt)
            # Strip markdown fences
            raw = re.sub(r"```(?:json)?|```", "", raw).strip()
            data = _decode_semantic_extraction_object(raw)

            input_source = " ".join((user_input or "").casefold().split())
            input_llm_concepts = self._ground_concepts(data.get("concepts", []), input_source)
            # A valid model extraction is the semantic selection. Unioning it
            # with keyword candidates defeats that selection and lets prompt
            # wording (for example, an imperative verb) enter durable memory.
            concepts = input_llm_concepts[:8]
            relations = self._ground_relations(data.get("relations", []), concepts, input_source)
            profile_claims = self._ground_profile_claims(data.get("profile_claims", []), user_input)
            uncertainty_signal = self._ground_uncertainty_signal(
                data.get("uncertainty_signal"), user_input,
            )
            affect_interpretations = []
            if has_affect_semantics and trusted_turn_kind == "self_report":
                response_source = " ".join(str(response or "").casefold().split())
                for item in data.get("affect_interpretations", [])[:2]:
                    if not isinstance(item, dict):
                        continue
                    event_id = str(item.get("event_id") or "")[:128]
                    if event_id:
                        event_candidate = affect_candidates["event_uninterpreted"].get(event_id)
                        quote = " ".join(str(item.get("evidence_quote") or "").split())[:240]
                        normalized_quote = " ".join(quote.casefold().split())
                        text = " ".join(str(item.get("text") or "").split())[:180]
                        if (event_candidate and text and quote and normalized_quote
                                and normalized_quote in response_source):
                            affect_interpretations.append({
                                "event_id": event_id, "text": text,
                                "language": str(item.get("language") or "und")[:16],
                                "evidence_quote": quote,
                            })
                        continue
                    concept_id = str(item.get("concept_id") or "")[:48]
                    candidate = affect_candidates["consolidated"].get(concept_id)
                    quote = " ".join(str(item.get("evidence_quote") or "").split())[:240]
                    normalized_quote = " ".join(quote.casefold().split())
                    episode_ids = item.get("episode_ids", [])
                    if not isinstance(episode_ids, list):
                        continue
                    known_ids = set(candidate["episode_ids"]) if candidate else set()
                    selected_ids = list(dict.fromkeys(
                        str(value)[:128] for value in episode_ids if str(value)[:128] in known_ids
                    ))[:16]
                    text = " ".join(str(item.get("text") or "").split())[:180]
                    if (candidate and text and quote and normalized_quote in response_source
                            and len(selected_ids) >= 2):
                        affect_interpretations.append({
                            "concept_id": concept_id, "text": text,
                            "language": str(item.get("language") or "und")[:16],
                            "evidence_quote": quote, "episode_ids": selected_ids,
                        })
            affect_feedback = {}
            affect_feedback_parse_status = (
                "payload_missing" if has_affect_semantics
                else "no_pending_candidate"
            )
            raw_feedback = data.get("affect_interpretation_feedback")
            if has_affect_semantics and isinstance(raw_feedback, dict):
                affect_feedback_parse_status = "missing_target"
                event_id = str(raw_feedback.get("event_id") or "")[:128]
                if event_id:
                    candidate = (
                        affect_candidates["event_pending"].get(event_id)
                        or (affect_candidates["event_revisable"].get(event_id)
                            if trusted_turn_kind in {"feedback", "follow_up"} else None)
                    )
                    action = str(raw_feedback.get("action") or "").casefold()
                    quote = " ".join(str(raw_feedback.get("evidence_quote") or "").split())[:240]
                    normalized_input = " ".join(str(user_input or "").casefold().split())
                    normalized_quote = " ".join(quote.casefold().split())
                    revised_text = " ".join(str(raw_feedback.get("text") or "").split())[:180]
                    if not candidate:
                        affect_feedback_parse_status = "candidate_id_unmatched"
                    elif action not in {"endorse", "revise", "reject"}:
                        affect_feedback_parse_status = "invalid_action"
                    elif not quote or normalized_quote not in normalized_input:
                        affect_feedback_parse_status = "evidence_not_grounded"
                    elif action == "revise" and not revised_text:
                        affect_feedback_parse_status = "revision_text_missing"
                    else:
                        affect_feedback = {
                            "event_id": event_id, "action": action,
                            "text": revised_text, "evidence_quote": quote,
                        }
                        affect_feedback_parse_status = "accepted_candidate"
                    raw_feedback = None
            if has_affect_semantics and isinstance(raw_feedback, dict):
                concept_id = str(raw_feedback.get("concept_id") or "")[:48]
                candidate = (
                    affect_candidates["pending"].get(concept_id)
                    or (affect_candidates["revisable"].get(concept_id)
                        if trusted_turn_kind in {"feedback", "follow_up"} else None)
                )
                action = str(raw_feedback.get("action") or "").casefold()
                quote = " ".join(str(raw_feedback.get("evidence_quote") or "").split())[:240]
                normalized_input = " ".join(str(user_input or "").casefold().split())
                normalized_quote = " ".join(quote.casefold().split())
                revised_text = " ".join(str(raw_feedback.get("text") or "").split())[:180]
                if (candidate and action in {"endorse", "revise", "reject"} and quote
                        and normalized_quote in normalized_input
                        and (action != "revise" or bool(revised_text))):
                    affect_feedback = {
                        "concept_id": concept_id, "action": action,
                        "text": revised_text, "evidence_quote": quote,
                    }
                    affect_feedback_parse_status = "accepted_candidate"
                elif not affect_feedback_parse_status.startswith("candidate_id_"):
                    affect_feedback_parse_status = "candidate_payload_rejected"
            topic_value = data.get("dominant_topic", "")
            topic = self._normalize_concept(topic_value)
            model_turn_kind = str(data.get("turn_kind") or "").strip().casefold()
            trusted_turn_kind = str(turn_kind_hint or "").strip().casefold()
            turn_kind = (
                trusted_turn_kind if trusted_turn_kind in _TURN_KINDS
                else model_turn_kind
            )
            if turn_kind not in _TURN_KINDS:
                turn_kind = "unclassified"
            goal_signal = str(data.get("goal_signal") or "none").strip().casefold()
            if goal_signal not in _GOAL_SIGNALS:
                goal_signal = "none"
            goal_signal_evidence = str(data.get("goal_signal_evidence") or "").strip()
            normalized_input = " ".join((user_input or "").casefold().split())
            normalized_evidence = " ".join(goal_signal_evidence.casefold().split())
            if (goal_signal == "continuing_commitment" and normalized_evidence
                    and normalized_evidence in normalized_input):
                # The phrase is copied from the user message, so it can serve
                # as inspectable evidence for the semantic intent label.
                pass
            else:
                goal_signal = "topic_only" if goal_signal == "continuing_commitment" else goal_signal
                goal_signal_evidence = ""
            if turn_kind in {"topic", "decision"} and topic not in concepts and len(concepts) == 1:
                # A single grounded concept is an unambiguous dominant topic;
                # tolerate a formatting mismatch in the model's duplicate
                # dominant_topic field without promoting any new text.
                topic = concepts[0]
            elif topic not in concepts or turn_kind not in {"topic", "decision"}:
                topic = ""
            raw_load = float(data.get("cognitive_load", 0.3))
            cog_load = max(0.0, min(1.0, raw_load)) if math.isfinite(raw_load) else 0.3

            # A valid empty extraction means this message did not yield a
            # grounded topic. Do not turn lexical leftovers into a semantic
            # topic merely to force a workspace update.
            return _SemanticParseResult(
                (concepts, relations, topic, cog_load, turn_kind,
                 goal_signal, goal_signal_evidence, profile_claims,
                 uncertainty_signal),
                profile_claims=profile_claims,
                uncertainty_signal=uncertainty_signal,
                affect_interpretations=affect_interpretations,
                affect_interpretation_feedback=affect_feedback,
                affect_feedback_parse_status=affect_feedback_parse_status,
            )

        except Exception as e:
            if getattr(e, "semantic_learning_deferred", False):
                raise
            logger.warning(
                "[SemanticExtractor] semantic parse failed (%s); durable extraction skipped",
                type(e).__name__,
            )
            return _SemanticParseResult(
                ([], [], "", 0.3, "unclassified", "none", "", [], {}),
                extraction_status="failed", error_type=type(e).__name__,
            )

    @staticmethod
    def _ground_uncertainty_signal(value, user_input: str) -> Dict[str, Any]:
        """Accept a semantic uncertainty only when its quoted source is exact."""
        if not isinstance(value, dict) or value.get("present") is not True:
            return {}
        evidence = str(value.get("evidence") or "").strip()
        issue = str(value.get("issue") or "").strip()
        if not evidence or not issue or evidence not in str(user_input or ""):
            return {}
        try:
            salience = float(value.get("salience", 0.5))
        except (TypeError, ValueError):
            salience = 0.5
        if not math.isfinite(salience):
            salience = 0.5
        return {
            "issue": issue[:500],
            "evidence": evidence[:500],
            "kind": str(value.get("kind") or "user_exchange")[:80],
            "salience": max(0.0, min(1.0, salience)),
        }

    @staticmethod
    def _ground_profile_claims(values, user_input: str) -> List[Dict[str, str]]:
        """Keep only typed claims whose value and verbatim evidence occur in user text."""
        if not isinstance(values, list):
            return []
        source = " ".join(str(user_input or "").casefold().split())
        accepted: List[Dict[str, str]] = []
        seen = set()
        allowed = {"preference", "dislike", "interest", "characteristic"}
        for item in values:
            if not isinstance(item, dict):
                continue
            category = str(item.get("category") or "").strip().casefold()
            value = " ".join(str(item.get("value") or "").strip().split())
            evidence = " ".join(str(item.get("evidence") or "").strip().split())
            assertion = str(item.get("assertion") or "").strip().casefold()
            durability = str(item.get("durability") or "").strip().casefold()
            normalized_evidence = evidence.casefold()
            normalized_value = value.casefold()
            if (
                category not in allowed
                or assertion != "explicit_first_person"
                or durability != "durable"
                or not value or not evidence
                or normalized_evidence not in source
                or normalized_value not in normalized_evidence
            ):
                continue
            key = (category, normalized_value, normalized_evidence)
            if key in seen:
                continue
            seen.add(key)
            accepted.append({
                "category": category, "value": value, "evidence": evidence,
                "assertion": assertion, "durability": durability,
            })
            if len(accepted) >= 3:
                break
        return accepted

    def _keyword_extract(self, text: str) -> List[str]:
        """Lightweight keyword extraction — nouns and noun phrases only."""
        # Require min 4 chars, letters only (no hyphens catching fragments)
        words = re.findall(r"[^\W\d_][^\W\d_'-]{2,}", text.casefold(), flags=re.UNICODE)
        freq: Dict[str, int] = {}
        for w in words:
            if w not in _STOP and w not in _GENERIC_CONCEPTS and len(w) >= _MIN_CONCEPT_LEN:
                freq[w] = freq.get(w, 0) + 1
        # Only keep words appearing ≥ 1 time, sorted by frequency
        sorted_w = [w for w, _ in sorted(freq.items(), key=lambda k: -k[1])]
        # Extract 2-word noun phrases (both words must pass filters)
        phrases = re.findall(
            r"([^\W\d_][^\W\d_'-]{2,})\s+([^\W\d_][^\W\d_'-]{2,})",
            text.casefold(), flags=re.UNICODE,
        )
        phrase_list = [
            f"{a} {b}" for a, b in phrases
            if a not in _STOP and b not in _STOP
            and a not in _GENERIC_CONCEPTS and b not in _GENERIC_CONCEPTS
        ][:3]
        return (sorted_w[:5] + phrase_list)[:8]

    def _keyword_relations(self, concepts: List[str]) -> List[Dict]:
        """Co-occurrence alone is not evidence of a semantic relation."""
        return []

    @staticmethod
    def _normalize_concept(value) -> str:
        if not isinstance(value, str):
            return ""
        words = re.findall(r"[^\W\d_][\w'-]*", value.casefold(), flags=re.UNICODE)
        return " ".join(words[:3]).strip()[:60]

    def _ground_concepts(self, values, source: str) -> List[str]:
        if not isinstance(values, list):
            return []
        grounded = []
        for item in values[:12]:
            if isinstance(item, dict):
                name = self._normalize_concept(item.get("name"))
                evidence = str(item.get("evidence", "")).casefold().strip()
            else:
                # Older local model outputs are accepted only when the concept
                # itself occurs in the turn; they cannot add synonym guesses.
                name = self._normalize_concept(item)
                evidence = name
            if (not name or len(name) < _MIN_CONCEPT_LEN or name in _STOP
                    or name in _GENERIC_CONCEPTS or not evidence):
                continue
            evidence_terms = set(re.findall(r"[^\W\d_][\w'-]{2,}", evidence, flags=re.UNICODE))
            name_terms = set(re.findall(r"[^\W\d_][\w'-]{2,}", name, flags=re.UNICODE))
            if not name_terms or not evidence_terms or not name_terms.issubset(evidence_terms):
                continue
            # The LLM extraction prompt asks for exact source evidence, but
            # casing is not semantically meaningful. Compare the normalized
            # quote with the same case-folded form of the user-authored turn.
            normalized_source = " ".join(source.casefold().split())
            normalized_evidence = " ".join(evidence.split())
            if normalized_evidence not in normalized_source:
                continue
            if name not in grounded:
                grounded.append(name)
            if len(grounded) == 8:
                break
        return grounded

    def _ground_relations(self, values, concepts: List[str], source: str) -> List[Dict]:
        if not isinstance(values, list):
            return []
        concept_set = set(concepts)
        normalized_source = " ".join(source.casefold().split())
        relations = []
        seen = set()
        for item in values[:10]:
            if not isinstance(item, dict):
                continue
            left = self._normalize_concept(item.get("from"))
            right = self._normalize_concept(item.get("to"))
            rel_type = str(item.get("type", "")).casefold().strip()
            evidence = str(item.get("evidence", "")).casefold().strip()
            normalized_evidence = " ".join(evidence.split())
            evidence_terms = set(re.findall(r"[^\W\d_][\w'-]{2,}", evidence, flags=re.UNICODE))
            if (left not in concept_set or right not in concept_set or left == right
                    or rel_type not in _RELATION_TYPES or len(evidence_terms) < 2
                    or normalized_evidence not in normalized_source):
                continue
            key = (left, right, rel_type)
            if key not in seen:
                relations.append({"from": left, "to": right, "type": rel_type})
                seen.add(key)
            if len(relations) == 5:
                break
        return relations
