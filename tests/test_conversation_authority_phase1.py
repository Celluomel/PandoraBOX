import ast
import inspect
import json
import asyncio
import threading
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from cognition.persona_bridge import (
    PersonaBridge,
    _await_memory_learning_predecessor_for_recall,
)
from cognition.conversation_context import (
    assistant_quote_sources_from_history,
    dialogue_quote_gate_required,
    matching_assistant_quote_sources,
    quoted_text_source_integrity,
    redact_unsupported_quoted_text,
)
from cognition.self_description import (
    affect_advisory_context,
    affect_advisory_route_is_relevant,
)
from core.turn_execution_context import current_turn_id


class _ReviewManager:
    def __init__(self, payload):
        self.payload = dict(payload)
        # Structured evidence-review fixtures must model the new two-part
        # causal contract. Existing tests that only exercise a reviewer issue
        # keep their old assessment and explicitly mean an affirmative claim.
        if "causal_claim_assessment" in self.payload:
            self.payload.setdefault("causal_claim_kind", "affirmative")
        self.calls = 0
        self.last_prompt = ""
        self.last_kwargs = {}

    def generate_bare_result(self, prompt, **kwargs):
        self.calls += 1
        self.last_prompt = prompt
        self.last_kwargs = kwargs
        return {"status": "ok", "text": json.dumps(self.payload)}


class _DeferredReviewManager:
    def __init__(self):
        self.calls = 0

    def generate_bare_result(self, _prompt, **_kwargs):
        self.calls += 1
        return {
            "text": "", "status": "deferred",
            "reason": "interactive turn active", "provider_call_count": 0,
        }


class _DeferredThenReviewManager:
    def __init__(self):
        self.calls = 0

    def generate_bare_result(self, _prompt, **_kwargs):
        self.calls += 1
        if self.calls == 1:
            return {
                "text": "", "status": "deferred",
                "reason": "provider busy", "provider_call_count": 0,
            }
        return {
            "status": "ok", "provider_call_count": 1,
            "text": json.dumps({
                "relevant": True, "claim_basis": "subjective_or_creative",
                "evidence_support": "insufficient_evidence",
                "contract_compliant": True, "material_issues": [],
            }),
        }


def _bridge_for_review(manager):
    bridge = PersonaBridge.__new__(PersonaBridge)
    bridge._external_llm_fn = manager.generate_bare_result
    bridge._turn_trace_lock = threading.RLock()
    bridge._last_turn_trace = {"turn_id": "turn-phase1", "stages": {}}
    bridge._turn_trace_history = []
    bridge._turn_stage_health = {}
    bridge._reflection_lock = threading.RLock()
    bridge._reflection_epochs = {"fred": 3}
    bridge._reflection_results = {}
    bridge._reflection_prompt_consumed = {"fred": False}
    bridge._reflection_for_turn = {}
    bridge._reflection_metadata_for_turn = {}
    bridge._reflection_source_evidence_for_turn = {}
    bridge._turn_stage_health = {}
    return bridge


class ConversationAuthorityPhase1Tests(unittest.TestCase):
    def test_memory_retrieval_receipt_uses_prompt_worker_scope_for_barrier_link(self):
        source_path = inspect.getsourcefile(PersonaBridge._build_prompt_and_cache)
        self.assertIsNotNone(source_path)
        tree = ast.parse(Path(source_path).read_text(encoding="utf-8"))
        method = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.FunctionDef)
            and node.name == "_build_prompt_and_cache"
        )
        memory_stage_calls = [
            node for node in ast.walk(method)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "_record_turn_stage"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value == "memory_retrieval"
            and "memory_learning_predecessor_barrier" in ast.unparse(node)
        ]
        self.assertEqual(len(memory_stage_calls), 1)
        consumes = next(
            keyword.value for keyword in memory_stage_calls[0].keywords
            if keyword.arg == "consumes"
        )
        names = {
            node.id for node in ast.walk(consumes)
            if isinstance(node, ast.Name)
        }
        self.assertIn("_semantic_explicit_memory_recall", names)
        self.assertNotIn("_memory_learning_barrier_recorded", names)

    def test_only_explicit_user_quotes_require_pre_delivery_quote_gate(self):
        self.assertFalse(dialogue_quote_gate_required(None))
        self.assertFalse(dialogue_quote_gate_required({
            "status": "no_quoted_spans", "quoted_span_count": 0,
        }))
        self.assertTrue(dialogue_quote_gate_required({
            "status": "unsupported_quote", "quoted_span_count": 1,
        }))
        self.assertTrue(dialogue_quote_gate_required({
            "status": "passed", "quoted_span_count": 2,
        }))
        self.assertFalse(dialogue_quote_gate_required({
            "status": "passed", "quoted_span_count": "invalid",
        }))

    def test_dialogue_quote_integrity_is_language_independent_and_returns_counts_only(self):
        source = "La mesure indique une baisse, mais ne prouve pas une satisfaction."
        supported = quoted_text_source_integrity(
            'La réponse précédente disait «ne prouve pas une satisfaction».', source,
        )
        unsupported = quoted_text_source_integrity(
            'The prior answer said "the need was fully satisfied".', source,
        )
        single_quote = quoted_text_source_integrity(
            "The previous reply said 'the need was fully satisfied'.", source,
        )
        contraction = quoted_text_source_integrity(
            "What's the meaning of 'the need was fully satisfied'?", source,
        )
        no_quote = quoted_text_source_integrity("This is a paraphrase.", source)

        self.assertEqual(supported, {
            "status": "passed", "quoted_span_count": 1,
            "unsupported_span_count": 0,
        })
        self.assertEqual(unsupported, {
            "status": "unsupported_quote", "quoted_span_count": 1,
            "unsupported_span_count": 1,
        })
        self.assertEqual(no_quote["status"], "no_quoted_spans")
        self.assertEqual(single_quote["status"], "unsupported_quote")
        self.assertEqual(contraction["quoted_span_count"], 1)
        self.assertEqual(contraction["unsupported_span_count"], 1)
        self.assertNotIn("fully satisfied", repr(unsupported))

    def test_user_allegation_quote_is_checked_against_selected_assistant_source(self):
        source = "The key was placed beside the notebook."
        fabricated_user_quote = quoted_text_source_integrity(
            "Earlier you said, 'I personally weighed the key at 42 grams.' What was its weight?",
            source,
        )
        supported_user_quote = quoted_text_source_integrity(
            "Earlier you said, 'The key was placed beside the notebook.' Can you clarify?",
            source,
        )

        self.assertEqual(fabricated_user_quote, {
            "status": "unsupported_quote", "quoted_span_count": 1,
            "unsupported_span_count": 1,
        })
        self.assertEqual(supported_user_quote, {
            "status": "passed", "quoted_span_count": 1,
            "unsupported_span_count": 0,
        })
        redacted = redact_unsupported_quoted_text(
            "Earlier you said, 'I weighed the key at 42 grams.' What was its weight?",
            source,
        )
        self.assertEqual(redacted["redacted_span_count"], 1)
        self.assertNotIn("42 grams", redacted["text"])
        self.assertIn("What was its weight?", redacted["text"])
        preserved = redact_unsupported_quoted_text(
            "Earlier you said, 'The key was placed beside the notebook.' Can you clarify?",
            source,
        )
        self.assertEqual(preserved["redacted_span_count"], 0)
        self.assertIn("'The key was placed beside the notebook.'", preserved["text"])

    def test_exact_quote_from_older_assistant_turn_survives_intervening_turns(self):
        history = [
            {"role": "assistant", "content": "I can access records from last week."},
            {"role": "user", "content": "Which event?"},
            {"role": "assistant", "content": "Could you clarify which one?"},
        ]
        sources = assistant_quote_sources_from_history(history)
        quoted_follow_up = 'You said "I can access records from last week." Which event did you mean?'
        integrity = quoted_text_source_integrity(quoted_follow_up, sources)
        redacted = redact_unsupported_quoted_text(quoted_follow_up, sources)
        matched_sources = matching_assistant_quote_sources(quoted_follow_up, history)

        self.assertEqual(integrity["status"], "passed")
        self.assertEqual(integrity["unsupported_span_count"], 0)
        self.assertEqual(redacted["redacted_span_count"], 0)
        self.assertEqual(redacted["text"], quoted_follow_up)
        self.assertEqual(matched_sources, ["I can access records from last week."])

    def test_quote_history_excludes_user_messages_and_respects_bounds(self):
        history = [
            {"role": "user", "content": "I said 'user-authored phrase'."},
            {"role": "assistant", "content": "A" * 20},
            {"role": "assistant", "content": "A verified older reply."},
        ]
        sources = assistant_quote_sources_from_history(
            history, max_messages=1, max_characters=10,
        )
        self.assertEqual(len(sources), 1)
        self.assertLessEqual(len(sources[0]), 10)
        self.assertNotIn("user-authored phrase", repr(sources))
        integrity = quoted_text_source_integrity(
            'The assistant said "user-authored phrase".', sources,
        )
        self.assertEqual(integrity["status"], "unsupported_quote")
        self.assertEqual(
            matching_assistant_quote_sources(
                'The assistant said "user-authored phrase".', history,
            ),
            [],
        )

    def test_provider_contention_is_recorded_as_deferred_advisory(self):
        manager = _DeferredReviewManager()
        bridge = _bridge_for_review(manager)
        bridge._last_turn_trace["turn_id"] = "turn-review-deferred"

        with patch("cognition.persona_bridge.time.sleep", lambda _delay: None):
            result = bridge.run_deferred_semantic_validation(
                "How are you?", "I am doing well.", "fred",
                turn_id="turn-review-deferred", reflection_epoch=3,
            )

        self.assertEqual(result, {"status": "deferred"})
        stage = bridge._last_turn_trace["stages"]["semantic_answer_validation"]
        self.assertEqual(stage["status"], "deferred_advisory")
        summary = bridge._last_turn_trace["semantic_answer_validation"]
        self.assertEqual(summary["status"], "review_deferred_while_chat_active")
        self.assertEqual(summary["reviewer_status"], "deferred")
        self.assertEqual(summary["provider_reason"], "interactive turn active")
        self.assertEqual(summary["provider_call_count"], 0)
        self.assertEqual(summary["deferred_retry_count"], 4)
        self.assertEqual(manager.calls, 5)

    def test_deferred_review_retries_without_an_inference_then_runs_once(self):
        manager = _DeferredThenReviewManager()
        bridge = _bridge_for_review(manager)
        bridge._last_turn_trace["turn_id"] = "turn-review-retry"

        with patch("cognition.persona_bridge.time.sleep", lambda _delay: None):
            result = bridge.run_deferred_semantic_validation(
                "What does this say?", "This is my interpretation.", "fred",
                turn_id="turn-review-retry", reflection_epoch=3,
            )

        self.assertEqual(result, {"status": "completed"})
        self.assertEqual(manager.calls, 2)
        summary = bridge._last_turn_trace["semantic_answer_validation"]
        self.assertEqual(summary["status"], "reviewed_advisory")
        self.assertEqual(summary["provider_call_count"], 1)
        self.assertEqual(summary["deferred_retry_count"], 1)

    def test_affect_review_advisory_is_attached_to_same_turn_hypothesis_without_veto(self):
        manager = _ReviewManager({
            "relevant": True,
            "claim_basis": "mixed",
            "evidence_support": "supported",
            "causal_claim_assessment": "unsupported",
            "contract_compliant": True,
            "material_issues": ["The wording implies an unsupported causal relationship."],
            "repair": "Keep the measured dimensions separate from causal claims.",
        })
        bridge = _bridge_for_review(manager)
        calls = []
        class AffectState:
            def get_self_model_snapshot(self, *, event_limit=0):
                return {"learned_channels": {"affect_0002": {
                    "interpretations": [{"source_turn_id": "turn-affect-review"}],
                }}}
            def record_affect_interpretation_review(self, concept_id, **kwargs):
                calls.append((concept_id, kwargs))
                return {"status": "review_attached", "updated": 1}
        bridge._organism = SimpleNamespace(ai_system=SimpleNamespace(emotional_state=AffectState()))
        bridge._last_turn_trace = {"turn_id": "turn-affect-review", "stages": {}}
        original_answer = "This pattern feels like steady pressure."

        result = bridge.run_deferred_semantic_validation(
            "What does this recurring pattern suggest about your experience?",
            original_answer, "fred", turn_id="turn-affect-review",
            reflection_epoch=3, evidence_context="typed affect evidence",
            evidence_scope="affect_self_evidence",
        )

        self.assertEqual(result, {"status": "completed"})
        self.assertEqual(original_answer, "This pattern feels like steady pressure.")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "affect_0002")
        self.assertEqual(calls[0][1]["status"], "flagged_advisory")
        self.assertEqual(calls[0][1]["causal_claim_assessment"], "unsupported")
        review_stage = bridge._last_turn_trace["stages"]["affect_interpretation_review"]
        self.assertEqual(review_stage["status"], "advisory_attached")
        self.assertEqual(review_stage["consumes"][0]["stage"], "semantic_answer_validation")

    def test_background_learning_is_serialized_without_becoming_a_turn_barrier(self):
        bridge = PersonaBridge.__new__(PersonaBridge)
        events = []

        async def exercise():
            loop = asyncio.get_running_loop()
            release_previous = asyncio.Event()

            async def previous_write():
                events.append("previous_started")
                await release_previous.wait()
                events.append("previous_finished")
                return {"status": "completed"}

            previous = asyncio.create_task(previous_write())

            def next_write():
                events.append("next_started")
                return {"status": "completed"}

            next_learning = asyncio.create_task(
                bridge._run_learning_after_predecessor(previous, loop, next_write)
            )
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertFalse(next_learning.done())
            self.assertNotIn("next_started", events)
            # Other chat work remains schedulable while the background queue waits.
            events.append("dialogue_progressed")
            release_previous.set()
            result = await next_learning
            return result

        result = asyncio.run(exercise())
        self.assertEqual(result, {"status": "completed"})
        self.assertLess(events.index("dialogue_progressed"), events.index("next_started"))
        self.assertLess(events.index("previous_finished"), events.index("next_started"))

    def test_next_turn_does_not_wait_for_prior_profile_or_memory_learning(self):
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._response_turn_lock = asyncio.Lock()
        bridge._pending_profile_learning = {}
        bridge._pending_memory_learning = {}
        bridge._last_turn_trace = {"turn_id": "turn-profile-2", "cognitive_scope_id": "fred"}
        bridge._turn_sequence = 0
        bridge._turn_trace_lock = threading.RLock()
        bridge._turn_trace_history = []
        bridge._turn_stage_health = {}
        profile_write_started = asyncio.Event()
        allow_profile_write = asyncio.Event()
        memory_write_started = asyncio.Event()
        allow_memory_write = asyncio.Event()
        implementation_started = asyncio.Event()
        observed_barriers = []

        async def exercise():
            loop = asyncio.get_running_loop()
            async def profile_write():
                profile_write_started.set()
                await allow_profile_write.wait()
                return {"status": "updated", "persisted": True}

            predecessor = loop.create_task(profile_write())
            bridge._pending_profile_learning["fred"] = {
                "future": predecessor,
                "turn_id": "turn-profile-1",
            }
            async def memory_write():
                memory_write_started.set()
                await allow_memory_write.wait()
                return {"status": "completed", "persisted": True}

            memory_predecessor = loop.create_task(memory_write())
            bridge._pending_memory_learning["fred"] = {
                "future": memory_predecessor,
                "turn_id": "turn-profile-1",
            }

            def fake_impl(*_args, **kwargs):
                async def stream():
                    bridge._start_turn_trace("fred", turn_id=kwargs["turn_id"])
                    bridge._record_turn_stage(
                        "turn_input", "received", output="next turn",
                        turn_id=kwargs["turn_id"],
                    )
                    barrier = kwargs["profile_learning_predecessor"]
                    bridge._record_turn_stage(
                        "profile_learning_predecessor_status",
                        barrier["status"],
                        output={"type": "profile_learning_predecessor_receipt", **barrier},
                        turn_id=kwargs["turn_id"],
                    )
                    memory_barrier = kwargs["memory_learning_predecessor"]
                    bridge._record_turn_stage(
                        "memory_learning_predecessor_status",
                        memory_barrier["status"],
                        output={"type": "memory_learning_predecessor_receipt", **memory_barrier},
                        turn_id=kwargs["turn_id"],
                    )
                    implementation_started.set()
                    observed_barriers.extend((barrier, memory_barrier))
                    yield {
                        "__meta__": True,
                        "raw": "ok",
                        "speech": "ok",
                        "emotion": "neutral",
                        "intensity": 0.1,
                    }
                return stream()

            bridge._get_response_stream_impl = fake_impl

            async def consume():
                return [chunk async for chunk in bridge.get_response_stream("next turn", "fred")]

            response_task = asyncio.create_task(consume())
            await profile_write_started.wait()
            await memory_write_started.wait()
            response_chunks = await response_task
            self.assertTrue(implementation_started.is_set())
            self.assertFalse(predecessor.done())
            self.assertFalse(memory_predecessor.done())
            allow_profile_write.set()
            allow_memory_write.set()
            await asyncio.gather(predecessor, memory_predecessor)
            return response_chunks

        response_chunks = asyncio.run(exercise())
        self.assertEqual(observed_barriers, [{
            "status": "predecessor_pending",
            "predecessor_turn_id": "turn-profile-1",
        }, {
            "status": "predecessor_pending",
            "predecessor_turn_id": "turn-profile-1",
        }])
        current_turn_id = response_chunks[-1]["turn_id"]
        stage = bridge.get_turn_trace(current_turn_id)["stages"][
            "profile_learning_predecessor_status"
        ]
        self.assertEqual(stage["status"], "predecessor_pending")
        self.assertEqual(stage["output_summary"]["predecessor_turn_id"], "turn-profile-1")
        self.assertNotIn("profile_text", stage["output_summary"])
        memory_stage = bridge.get_turn_trace(current_turn_id)["stages"][
            "memory_learning_predecessor_status"
        ]
        self.assertEqual(memory_stage["status"], "predecessor_pending")
        self.assertEqual(memory_stage["output_summary"]["predecessor_turn_id"], "turn-profile-1")

    def test_explicit_recall_waits_for_pending_predecessor_memory_write(self):
        async def exercise():
            write_started = asyncio.Event()
            allow_write = asyncio.Event()

            async def memory_write():
                write_started.set()
                await allow_write.wait()
                return {"status": "completed", "persisted": True}

            predecessor = asyncio.create_task(memory_write())
            barrier_task = asyncio.create_task(
                _await_memory_learning_predecessor_for_recall(
                    predecessor,
                    predecessor_status="predecessor_pending",
                    predecessor_turn_id="turn-recall-predecessor",
                )
            )
            await write_started.wait()
            self.assertFalse(barrier_task.done())
            allow_write.set()
            barrier = await barrier_task
            return barrier

        barrier = asyncio.run(exercise())
        self.assertEqual(barrier["status"], "predecessor_completed")
        self.assertEqual(barrier["learning_status"], "completed")
        self.assertTrue(barrier["persisted"])
        self.assertEqual(barrier["predecessor_turn_id"], "turn-recall-predecessor")

    def test_chat_marker_covers_prompt_building_and_is_cleared_after_turn(self):
        class Provider:
            def __init__(self):
                self.model = "stub"
                self.calls = 0

            def generate_background_result(self, *_args, **_kwargs):
                self.calls += 1
                return {"text": "background result", "status": "ok"}

            def generate_with_history_stream(self, *_args, **_kwargs):
                yield "unused"

        from managers.llm_manager import LLMManager
        provider = Provider()
        manager = LLMManager(provider)
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._llm_stream_fn = manager.generate_stream
        bridge._response_turn_lock = asyncio.Lock()
        bridge._turn_sequence = 0
        bridge._last_turn_trace = {"turn_id": "", "cognitive_scope_id": "fred"}

        async def implementation(*_args, **_kwargs):
            assert manager._chat_active.is_set()
            deferred = manager.generate_bare_result("background thought")
            assert deferred["status"] == "deferred"
            assert provider.calls == 0
            yield "answer"
            yield {"__meta__": True, "status": "completed"}

        bridge._get_response_stream_impl = implementation

        async def exercise():
            chunks = [chunk async for chunk in bridge.get_response_stream("hello")]
            self.assertEqual(chunks, ["answer", {"__meta__": True, "status": "completed", "turn_id": "", "cognitive_scope_id": "fred"}])
            self.assertFalse(manager._chat_active.is_set())

        asyncio.run(exercise())

    def test_chat_marker_is_cleared_when_consumer_cancels_stream(self):
        class Provider:
            def __init__(self):
                self.model = "stub"

            def generate_with_history_stream(self, *_args, **_kwargs):
                yield "unused"

        from managers.llm_manager import LLMManager
        manager = LLMManager(Provider())
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._llm_stream_fn = manager.generate_stream
        bridge._response_turn_lock = asyncio.Lock()
        bridge._turn_sequence = 0
        bridge._turn_trace_lock = threading.RLock()
        bridge._turn_trace_history = []
        bridge._last_turn_trace = {"turn_id": "", "cognitive_scope_id": "fred"}

        async def implementation(*_args, **kwargs):
            bridge._start_turn_trace("fred", turn_id=kwargs["turn_id"])
            assert manager._chat_active.is_set()
            yield "first token"
            await asyncio.sleep(60)

        bridge._get_response_stream_impl = implementation

        async def exercise():
            stream = bridge.get_response_stream("hello")
            self.assertEqual(await anext(stream), "first token")
            self.assertTrue(manager._chat_active.is_set())
            await stream.aclose()
            self.assertFalse(manager._chat_active.is_set())
            trace = bridge.get_last_turn_trace()
            self.assertEqual(trace["status"], "interrupted")
            self.assertEqual(trace["stages"]["turn_interruption"]["status"], "interrupted")
            self.assertIsNotNone(trace.get("completed_at"))

        asyncio.run(exercise())

    def test_post_response_review_is_advisory_and_records_followup_without_replacing_answer(self):
        manager = _ReviewManager({
            "relevant": False,
            "claim_basis": "subjective_or_creative",
            "evidence_support": "insufficient_evidence",
            "contract_compliant": False,
            "material_issues": ["Answer may not address the request."],
            "repair": "A proposed repair is not delivered.",
        })
        bridge = _bridge_for_review(manager)
        original_answer = "Delivered answer remains the same."

        result = bridge.run_deferred_semantic_validation(
            "What is the audit status?", original_answer, "fred",
            turn_id="turn-phase1", reflection_epoch=3,
        )

        self.assertEqual(result, {"status": "completed"})
        self.assertEqual(manager.calls, 1)
        self.assertEqual(original_answer, "Delivered answer remains the same.")
        receipt = bridge._last_turn_trace["stages"]["semantic_answer_validation"]
        self.assertEqual(receipt["status"], "flagged_advisory")
        self.assertNotIn(original_answer, repr(receipt))
        self.assertIn("unverified advisory", bridge._reflection_results["fred"][0][1])
        summary = bridge._last_turn_trace["semantic_answer_validation"]
        self.assertEqual(summary["status"], "flagged_advisory")
        self.assertEqual(summary["stage_status"], "flagged_advisory")
        self.assertIs(summary["response_replaced"], False)
        self.assertEqual(summary["evidence_support"], "insufficient_evidence")
        self.assertNotIn("Answer may not address", repr(summary))

    def test_post_response_review_provider_call_is_correlated_to_originating_turn(self):
        observed = []

        class CorrelationManager:
            def generate_bare_result(self, *_args, **_kwargs):
                observed.append(current_turn_id.get())
                return {"status": "ok", "text": json.dumps({
                    "relevant": True,
                    "claim_basis": "subjective_or_creative",
                    "evidence_support": "insufficient_evidence",
                    "contract_compliant": True,
                    "material_issues": [],
                    "repair": "",
                })}

        bridge = _bridge_for_review(CorrelationManager())
        result = bridge.run_deferred_semantic_validation(
            "How is the audit?", "It is progressing.", "fred", turn_id="trace-42",
        )

        self.assertEqual(result, {"status": "completed"})
        self.assertEqual(observed, ["trace-42"])
        self.assertEqual(current_turn_id.get(), "")

    def test_research_review_receives_same_turn_sources_as_advisory_evidence(self):
        manager = _ReviewManager({
            "relevant": True,
            "claim_basis": "factual",
            "evidence_support": "partially_supported",
            "contract_compliant": True,
            "material_issues": ["A result detail exceeds the supplied snippet."],
        })
        bridge = _bridge_for_review(manager)
        bridge._last_turn_trace["turn_id"] = "turn-research-review"
        evidence = (
            "SOURCE 1: Title: Agent evaluation. URL: https://arxiv.org/abs/2612.00001\n"
            "Snippet: The paper evaluates agents on a device telemetry benchmark."
        )
        answer = "The paper introduces an on-device telemetry benchmark."

        result = bridge.run_deferred_semantic_validation(
            "Summarize the latest research on agents.", answer, "fred",
            turn_id="turn-research-review", reflection_epoch=3,
            evidence_context=evidence, evidence_scope="external_research",
        )

        self.assertEqual(result, {"status": "completed"})
        self.assertEqual(manager.calls, 1)
        self.assertIn(evidence, manager.last_prompt)
        self.assertIn("current turn's retrieved external research excerpts", manager.last_prompt)
        self.assertIn("does not establish a paper's methods or findings", manager.last_prompt)
        self.assertEqual(answer, "The paper introduces an on-device telemetry benchmark.")
        receipt = bridge._last_turn_trace["stages"]["semantic_answer_validation"]
        self.assertEqual(receipt["status"], "flagged_advisory")
        self.assertEqual(
            receipt["output_summary"]["scope"],
            "post_response_research_evidence_advisory",
        )
        self.assertTrue(receipt["output_summary"]["reference_evidence_available"])
        self.assertEqual(receipt["output_summary"]["reference_evidence_chars"], len(evidence))
        self.assertIs(receipt["output_summary"]["response_replaced"], False)
        self.assertEqual(
            [item["stage"] for item in receipt["consumes"]],
            [
                "response_finalization", "turn_input",
                "external_research_prompt_delivery", "external_research_context",
            ],
        )

    def test_affect_integration_review_consumes_its_turn_evidence_after_delivery(self):
        manager = _ReviewManager({
            "relevant": True,
            "claim_basis": "mixed",
            "evidence_support": "unsupported",
            "causal_claim_assessment": "unsupported",
            "contract_compliant": False,
            "material_issues": ["The claimed emotional cause is not in the recorded events."],
            "repair": "The modeled channels are elevated; no recorded event establishes their cause.",
        })
        bridge = _bridge_for_review(manager)
        bridge._last_turn_trace["turn_id"] = "turn-affect-evidence"
        original_answer = "I felt relief because the connection succeeded."
        evidence = json.dumps({
            "causal_attribution": {"status": "not_established", "causal_edges": []},
            "channel_values": {"relief": 0.70, "curiosity": 0.80},
            "latest_recorded_event": None,
        }, separators=(",", ":"))

        result = bridge.run_deferred_semantic_validation(
            "How do your modeled affect signals fit together?", original_answer, "fred",
            turn_id="turn-affect-evidence", reflection_epoch=3,
            evidence_context=evidence, evidence_scope="affect_self_integration",
        )

        self.assertEqual(result, {"status": "completed"})
        self.assertIn(evidence, manager.last_prompt)
        self.assertIn(
            "evidence support is mandatory even for social or subjective wording",
            manager.last_prompt,
        )
        self.assertIn("Do not infer an event or cause", manager.last_prompt)
        self.assertEqual(original_answer, "I felt relief because the connection succeeded.")
        receipt = bridge._last_turn_trace["stages"]["semantic_answer_validation"]
        self.assertEqual(receipt["status"], "flagged_advisory")
        summary = receipt["output_summary"]
        self.assertEqual(summary["scope"], "post_response_affect_evidence_advisory")
        self.assertIs(summary["response_replaced"], False)
        self.assertIs(summary["reference_evidence_available"], True)
        self.assertEqual(summary["reference_evidence_chars"], len(evidence))
        self.assertEqual(
            receipt["consumes"],
            [
                {"stage": "response_finalization", "fingerprint": None},
                {"stage": "turn_input", "fingerprint": None},
                {"stage": "affect_self_integration_context", "fingerprint": None},
                {"stage": "affect_self_review_evidence", "fingerprint": None},
                {"stage": "affective_state", "fingerprint": None},
            ],
        )

    def test_affect_self_evidence_review_flags_unsupported_claim_for_next_turn_only(self):
        manager = _ReviewManager({
            "relevant": True,
            "claim_basis": "mixed",
            "evidence_support": "unsupported",
            "causal_claim_assessment": "unsupported",
            "contract_compliant": True,
            "material_issues": ["No event receipt supports the asserted cause."],
            "repair": "The channel levels are recorded; no cause is recorded.",
        })
        bridge = _bridge_for_review(manager)
        bridge._last_turn_trace["turn_id"] = "turn-affect-self-report"
        original_answer = "I feel relief because a difficult task just succeeded."
        evidence = json.dumps({
            "causal_attribution": {"status": "not_established", "causal_edges": []},
            "channel_values": {"relief": 0.70, "curiosity": 0.80},
            "latest_recorded_event": None,
        }, separators=(",", ":"))

        result = bridge.run_deferred_semantic_validation(
            "Tell me more about your emotions.", original_answer, "fred",
            turn_id="turn-affect-self-report", reflection_epoch=3,
            evidence_context=evidence, evidence_scope="affect_self_evidence",
        )

        self.assertEqual(result, {"status": "completed"})
        self.assertEqual(manager.calls, 1)
        self.assertIn(evidence, manager.last_prompt)
        self.assertIn(
            "evidence support is mandatory even for social or subjective wording",
            manager.last_prompt,
        )
        self.assertEqual(original_answer, "I feel relief because a difficult task just succeeded.")
        note = bridge._reflection_results["fred"][0][1]
        self.assertIn("unsupported or only partly supported", note)
        self.assertIn("unverified advisory", note)
        receipt = bridge._last_turn_trace["stages"]["semantic_answer_validation"]
        self.assertEqual(receipt["status"], "flagged_advisory")
        self.assertIs(receipt["output_summary"]["response_replaced"], False)

    def test_historical_affect_review_receives_linked_source_record_without_replacing_answer(self):
        manager = _ReviewManager({
            "relevant": True,
            "claim_basis": "factual",
            "evidence_support": "unsupported",
            "causal_claim_assessment": "unsupported",
            "contract_compliant": False,
            "material_issues": ["The answer omitted the recorded drive tags."],
            "repair": "One event has no cause attribution; three events carry drive tags only.",
        })
        bridge = _bridge_for_review(manager)
        bridge._last_turn_trace["turn_id"] = "turn-historical-affect"
        answer = "Four events were recorded with mixed attribution."
        evidence = json.dumps({
            "source_turn_id": "turn-affect-source",
            "cause_recording_status": "mixed_recorded_attribution",
            "events": [
                {"cause_attribution": "internal_drive_tag_only", "recorded_drive_tag": "coherence"},
                {"cause_attribution": "no_cause_recorded"},
            ],
        }, separators=(",", ":"))

        result = bridge.run_deferred_semantic_validation(
            "What data supported the claim in your previous answer?", answer, "fred",
            turn_id="turn-historical-affect", reflection_epoch=2,
            evidence_context=evidence, evidence_scope="historical_affect_followup",
        )

        self.assertEqual(result, {"status": "completed"})
        self.assertEqual(manager.calls, 1)
        self.assertIn(evidence, manager.last_prompt)
        self.assertIn("metadata", manager.last_prompt)
        self.assertIn("not a trigger", manager.last_prompt)
        self.assertEqual(answer, "Four events were recorded with mixed attribution.")
        receipt = bridge._last_turn_trace["stages"]["semantic_answer_validation"]
        self.assertEqual(receipt["status"], "flagged_advisory")
        summary = receipt["output_summary"]
        self.assertEqual(summary["scope"], "post_response_historical_affect_evidence_advisory")
        self.assertTrue(summary["reference_evidence_available"])
        self.assertEqual(summary["reference_evidence_chars"], len(evidence))
        self.assertFalse(summary["response_replaced"])
        self.assertEqual(
            [item["stage"] for item in receipt["consumes"]],
            [
                "response_finalization", "turn_input",
                "historical_affect_source_evidence",
                "historical_affect_followup_prompt_delivery",
            ],
        )

    def test_conditional_prior_affect_review_consumes_recorded_source_and_delivery(self):
        manager = _ReviewManager({
            "relevant": True,
            "claim_basis": "factual",
            "evidence_support": "supported",
            "causal_claim_assessment": "supported",
            "contract_compliant": True,
            "material_issues": [],
        })
        bridge = _bridge_for_review(manager)
        turn_id = "turn-conditional-prior-affect"
        bridge._last_turn_trace["turn_id"] = turn_id
        bridge._record_turn_stage("turn_input", "received", output="What caused that state?", turn_id=turn_id)
        bridge._record_turn_stage("response_finalization", "completed", output="A recorded event caused it.", turn_id=turn_id)
        bridge._record_turn_stage(
            "conditional_prior_affect_source", "injected",
            output={
                "type": "historical_affect_source_evidence_receipt",
                "source_turn_id": "turn-affect-source",
                "recorded_event_count": 4,
                "recorded_causal_link_count": 0,
                "events_with_established_causal_link": [],
            },
            consumes=("turn_input",), turn_id=turn_id,
        )
        bridge._record_turn_stage(
            "conditional_prior_affect_prompt_delivery", "retained",
            output={
                "type": "conditional_prior_affect_prompt_delivery_receipt",
                "source_turn_id": "turn-affect-source",
                "prompt_block_retained": True,
            },
            consumes=("conditional_prior_affect_source",), turn_id=turn_id,
        )
        evidence = (
            "LINKED PRIOR AFFECT CAUSAL EVIDENCE\n"
            + json.dumps({
                "source_turn_id": "turn-affect-source",
                "recorded_event_count": 4,
                "recorded_causal_link_count": 0,
                "events_with_established_causal_link": [],
            }, separators=(",", ":"))
        )

        result = bridge.run_deferred_semantic_validation(
            "What recorded event caused that state?",
            "A recorded event caused it.", "fred",
            turn_id=turn_id, reflection_epoch=2,
            evidence_context=evidence, evidence_scope="conditional_prior_affect",
        )

        self.assertEqual(result, {"status": "completed"})
        receipt = bridge._last_turn_trace["stages"]["semantic_answer_validation"]
        self.assertEqual(receipt["status"], "flagged_advisory")
        self.assertEqual(
            [item["stage"] for item in receipt["consumes"]],
            [
                "response_finalization", "turn_input",
                "conditional_prior_affect_source",
                "conditional_prior_affect_prompt_delivery",
            ],
        )
        self.assertTrue(all(item.get("fingerprint") for item in receipt["consumes"]))
        self.assertEqual(
            receipt["output_summary"]["causal_claim_assessment"], "unsupported",
        )

    def test_social_affect_self_report_uses_same_turn_snapshot_advisory_only(self):
        manager = _ReviewManager({
            "relevant": True,
            "claim_basis": "mixed",
            "evidence_support": "partially_supported",
            "causal_claim_assessment": "unsupported",
            "contract_compliant": True,
            "material_issues": ["A human-like bodily sensation is not in the modeled snapshot."],
            "repair": "Describe the recorded affect dimensions as modeled state.",
        })
        bridge = _bridge_for_review(manager)
        bridge._last_turn_trace["turn_id"] = "turn-social-affect"
        original_answer = "Relief is washing over me like a bodily sensation."
        evidence = json.dumps({
            "channel_values": {"curiosity": 0.81, "satisfaction": 0.74, "relief": 0.22},
            "causal_attribution": {"status": "not_established", "causal_edges": []},
            "latest_recorded_event": None,
        }, separators=(",", ":"))

        result = bridge.run_deferred_semantic_validation(
            "How are you doing today?", original_answer, "fred",
            turn_id="turn-social-affect", reflection_epoch=3,
            evidence_context=evidence, evidence_scope="affect_self_report",
        )

        self.assertEqual(result, {"status": "completed"})
        self.assertEqual(manager.calls, 1)
        self.assertIn(evidence, manager.last_prompt)
        self.assertIn("modeled affect interpretation", manager.last_prompt)
        self.assertIn("claim of human subjective experience", manager.last_prompt)
        self.assertEqual(original_answer, "Relief is washing over me like a bodily sensation.")
        note = bridge._reflection_results["fred"][0][1]
        self.assertIn("unsupported or only partly supported", note)
        receipt = bridge._last_turn_trace["stages"]["semantic_answer_validation"]
        self.assertEqual(receipt["status"], "flagged_advisory")
        self.assertIs(receipt["output_summary"]["response_replaced"], False)
        self.assertEqual(
            [item["stage"] for item in receipt["consumes"]],
            [
                "response_finalization", "turn_input",
                "affect_self_report_context", "affect_self_review_evidence",
                "affective_state",
            ],
        )

    def test_compact_social_checkin_evidence_is_passed_to_advisory_review(self):
        manager = _ReviewManager({
            "relevant": True,
            "claim_basis": "mixed",
            "evidence_support": "unsupported",
            "causal_claim_assessment": "unsupported",
            "contract_compliant": True,
            "material_issues": ["The description calls baseline channels elevated."],
            "repair": "Care is at baseline; satisfaction is only slightly above it.",
        })
        bridge = _bridge_for_review(manager)
        bridge._last_turn_trace["turn_id"] = "turn-social-checkin-compact"
        evidence = json.dumps({
            "channel_values": {"care": 0.50, "satisfaction": 0.47},
            "channel_baselines": {
                "care": {"baseline": 0.50, "deviation": 0.0},
                "satisfaction": {"baseline": 0.46, "deviation": 0.01},
            },
            "causal_attribution": {"status": "not_established", "causal_edges": []},
        }, separators=(",", ":"))

        result = bridge.run_deferred_semantic_validation(
            "How are you feeling right now?",
            "Care is high and satisfaction is elevated.", "fred",
            turn_id="turn-social-checkin-compact", reflection_epoch=2,
            evidence_context=evidence, evidence_scope="affect_social_checkin",
        )

        self.assertEqual(result, {"status": "completed"})
        self.assertIn(evidence, manager.last_prompt)
        self.assertIn("structured affect snapshot supplied to this same turn", manager.last_prompt)
        self.assertIn("high absolute value at baseline does not support", manager.last_prompt)
        self.assertIn("raw numbers or a channel-by-channel telemetry list are a response-scope violation", manager.last_prompt)
        self.assertIn("These findings are advisory and must never retract or replace", manager.last_prompt)
        receipt = bridge._last_turn_trace["stages"]["semantic_answer_validation"]
        self.assertTrue(receipt["output_summary"]["reference_evidence_available"])
        self.assertEqual(receipt["output_summary"]["reference_evidence_chars"], len(evidence))
        self.assertFalse(receipt["output_summary"]["response_replaced"])

    def test_supported_affect_channels_with_unsupported_cause_create_followup_advisory(self):
        manager = _ReviewManager({
            "relevant": True,
            "claim_basis": "mixed",
            "evidence_support": "supported",
            "causal_claim_assessment": "unsupported",
            "contract_compliant": True,
            "material_issues": ["No recorded causal edge supports the explanation."],
            "repair": "The signal is present; its cause is not recorded.",
        })
        bridge = _bridge_for_review(manager)
        bridge._last_turn_trace["turn_id"] = "turn-affect-causal-only"

        result = bridge.run_deferred_semantic_validation(
            "How are you?", "My modeled relief comes from our conversation.", "fred",
            turn_id="turn-affect-causal-only", reflection_epoch=3,
            evidence_context=json.dumps({
                "channel_values": {"relief": 0.7},
                "causal_attribution": {"status": "not_established", "causal_edges": []},
            }),
            evidence_scope="affect_self_report",
        )

        self.assertEqual(result, {"status": "completed"})
        self.assertIn("cause remains unknown", bridge._reflection_results["fred"][0][1])
        self.assertIn("advisory", bridge._reflection_results["fred"][0][1])

    def test_followup_advisory_queued_before_next_turn_is_consumed_with_provenance(self):
        bridge = _bridge_for_review(_ReviewManager({}))
        bridge._last_turn_trace["turn_id"] = "turn-affect-source"
        source_evidence = json.dumps({
            "channel_values": {"curiosity": 0.81, "satisfaction": 0.68},
            "causal_attribution": {"status": "not_established", "causal_edges": []},
            "private_unrelated": "must not enter the follow-up prompt",
        })
        bridge._queue_semantic_followup_advisory(
            "fred", "turn-affect-source", 3, "The causal explanation is unsupported.",
            advisory_scope="affect_self_report",
            source_evidence_context=source_evidence,
        )
        source_receipt = bridge._last_turn_trace["stages"]["semantic_followup_advisory"]
        self.assertEqual(source_receipt["status"], "queued_for_next_turn")
        self.assertNotIn("The causal explanation", str(source_receipt))
        self.assertGreater(source_receipt["output_summary"]["source_evidence_chars"], 0)

        self.assertEqual(bridge.begin_interactive_reflection_turn("fred"), 4)
        bridge._last_turn_trace = {"turn_id": "turn-followup", "stages": {}, "stage_events": []}
        note = bridge._consume_prior_turn_review_advisory(
            "fred", "turn-followup", peer_name=""
        )

        receipt = bridge._last_turn_trace["stages"]["prior_turn_review_advisory_context"]
        self.assertTrue(note.startswith("The causal explanation is unsupported."))
        self.assertIn('"source_turn_id":"turn-affect-source"', note)
        self.assertIn('"status":"not_established"', note)
        self.assertNotIn("must not enter", note)
        self.assertEqual(receipt["status"], "injected")
        self.assertEqual(receipt["output_summary"]["source_turn_ids"], ["turn-affect-source"])
        self.assertEqual(receipt["output_summary"]["source_turn_epochs"], [3])
        self.assertEqual(receipt["output_summary"]["advisory_scopes"], ["affect_self_report"])
        self.assertEqual(receipt["output_summary"]["target_turn_epoch"], 4)
        self.assertNotIn(note, str(receipt))

    def test_late_review_attaches_to_active_followup_before_prompt_consumption(self):
        bridge = _bridge_for_review(_ReviewManager({}))
        bridge._reflection_epochs["fred"] = 4
        bridge._reflection_prompt_consumed["fred"] = False
        bridge._last_turn_trace = {"turn_id": "turn-source", "stages": {}, "stage_events": []}

        result = bridge._queue_semantic_followup_advisory(
            "fred", "turn-source", 3, "Recheck the cause against recorded evidence.",
            advisory_scope="affect_self_report",
            source_evidence_context=json.dumps({
                "channel_values": {"relief": 0.40},
                "causal_attribution": {"status": "not_established", "causal_edges": []},
            }),
        )

        self.assertEqual(result["delivery_status"], "attached_to_active_followup")
        self.assertEqual(result["target_turn_epoch"], 4)
        self.assertTrue(bridge._has_prior_affect_review_advisory("fred"))
        bridge._last_turn_trace = {"turn_id": "turn-followup", "stages": {}, "stage_events": []}
        note = bridge._consume_prior_turn_review_advisory("fred", "turn-followup")
        self.assertTrue(note.startswith("Recheck the cause against recorded evidence."))
        output = bridge._last_turn_trace["stages"]["prior_turn_review_advisory_context"]["output_summary"]
        self.assertEqual(output["source_turn_ids"], ["turn-source"])
        self.assertEqual(output["advisory_scopes"], ["affect_self_report"])

    def test_late_review_after_prompt_consumption_is_deferred_to_next_turn_once(self):
        bridge = _bridge_for_review(_ReviewManager({}))
        bridge._reflection_epochs["fred"] = 4
        bridge._reflection_prompt_consumed["fred"] = True

        result = bridge._queue_semantic_followup_advisory(
            "fred", "turn-source", 3, "This note arrived too late."
        )

        self.assertEqual(result["delivery_status"], "deferred_to_next_turn")
        self.assertIn("fred", bridge._reflection_results)
        self.assertEqual(bridge._reflection_results["fred"][0][0], 3)
        self.assertEqual(result["target_turn_epoch"], 5)
        self.assertNotIn("fred", bridge._reflection_for_turn)
        self.assertEqual(bridge.begin_interactive_reflection_turn("fred"), 5)
        bridge._last_turn_trace = {"turn_id": "later-followup", "stages": {}, "stage_events": []}
        note = bridge._consume_prior_turn_review_advisory("fred", "later-followup")
        self.assertEqual(note, "This note arrived too late.")
        receipt = bridge._last_turn_trace["stages"]["prior_turn_review_advisory_context"]
        self.assertEqual(receipt["status"], "injected")
        self.assertEqual(receipt["output_summary"]["source_turn_ids"], ["turn-source"])
        self.assertNotIn("fred", bridge._reflection_results)

    def test_multiple_late_reviews_keep_each_source_and_deliver_together(self):
        bridge = _bridge_for_review(_ReviewManager({}))
        bridge._reflection_epochs["fred"] = 6
        bridge._reflection_prompt_consumed["fred"] = True

        bridge._queue_semantic_followup_advisory(
            "fred", "turn-a", 4, "Review A note.", advisory_scope="affect_self_report",
        )
        bridge._queue_semantic_followup_advisory(
            "fred", "turn-b", 5, "Review B note.", advisory_scope="affect_self_evidence",
        )

        self.assertEqual(len(bridge._reflection_results["fred"]), 2)
        bridge.begin_interactive_reflection_turn("fred")
        bridge._last_turn_trace = {"turn_id": "later-followup", "stages": {}, "stage_events": []}
        note = bridge._consume_prior_turn_review_advisory("fred", "later-followup")

        self.assertIn("Review A note.", note)
        self.assertIn("Review B note.", note)
        receipt = bridge._last_turn_trace["stages"]["prior_turn_review_advisory_context"]
        summary = receipt["output_summary"]
        self.assertEqual(summary["source_turn_ids"], ["turn-a", "turn-b"])
        self.assertEqual(summary["advisory_scopes"], ["affect_self_report", "affect_self_evidence"])
        self.assertEqual(summary["source_turn_epochs"], [4, 5])

    def test_review_late_by_multiple_turn_epochs_is_still_delivered_once(self):
        bridge = _bridge_for_review(_ReviewManager({}))
        bridge._reflection_epochs["fred"] = 7
        bridge._reflection_prompt_consumed["fred"] = True

        result = bridge._queue_semantic_followup_advisory(
            "fred", "turn-source", 3, "Recheck the source-turn evidence.",
            advisory_scope="affect_self_report",
        )

        self.assertEqual(result["delivery_status"], "deferred_to_next_turn")
        self.assertEqual(bridge.begin_interactive_reflection_turn("fred"), 8)
        bridge._last_turn_trace = {"turn_id": "later-followup", "stages": {}, "stage_events": []}
        note = bridge._consume_prior_turn_review_advisory("fred", "later-followup")
        self.assertTrue(note.startswith("Recheck the source-turn evidence."))
        self.assertEqual(
            bridge._last_turn_trace["stages"]["prior_turn_review_advisory_context"]["output_summary"]["source_turn_epochs"],
            [3],
        )

    def test_affect_review_preserves_complete_evidence_over_legacy_limit(self):
        manager = _ReviewManager({
            "relevant": True,
            "claim_basis": "mixed",
            "evidence_support": "supported",
            "causal_claim_assessment": "none",
            "contract_compliant": True,
            "material_issues": [],
            "repair": "",
        })
        bridge = _bridge_for_review(manager)
        bridge._last_turn_trace["turn_id"] = "turn-large-affect-review"
        evidence = json.dumps({
            "learned_patterns": [{"evidence_payload": "x" * 5200}],
            "episode_count": 45,
        }, separators=(",", ":"))
        result = bridge.run_deferred_semantic_validation(
            "State the measured dimensions in this recurring pattern.",
            "The measured episodes share two recorded dimensions.", "fred",
            turn_id="turn-large-affect-review", reflection_epoch=3,
            evidence_context=evidence, evidence_scope="affect_self_evidence",
        )

        self.assertEqual(result, {"status": "completed"})
        self.assertIn(evidence, manager.last_prompt)
        self.assertIn("episode_count", manager.last_prompt)
        self.assertIn(
            "numeric values has a concrete material omission",
            manager.last_prompt,
        )
        summary = bridge._last_turn_trace["stages"][
            "semantic_answer_validation"
        ]["output_summary"]
        self.assertTrue(summary["reference_evidence_available"])
        self.assertEqual(summary["reference_evidence_chars"], len(evidence))

    def test_affect_review_does_not_send_partial_evidence_over_bound(self):
        manager = _ReviewManager({
            "relevant": True,
            "claim_basis": "subjective_or_creative",
            "evidence_support": "insufficient_evidence",
            "causal_claim_assessment": "none",
            "contract_compliant": True,
            "material_issues": [],
            "repair": "",
        })
        bridge = _bridge_for_review(manager)
        bridge._last_turn_trace["turn_id"] = "turn-overbound-affect-review"
        evidence = json.dumps({"oversized_payload": "z" * 8100}, separators=(",", ":"))
        result = bridge.run_deferred_semantic_validation(
            "What does the pattern establish?", "The record is uncertain.", "fred",
            turn_id="turn-overbound-affect-review", reflection_epoch=3,
            evidence_context=evidence, evidence_scope="affect_self_evidence",
        )

        self.assertEqual(result, {"status": "completed"})
        self.assertNotIn(evidence, manager.last_prompt)
        summary = bridge._last_turn_trace["stages"][
            "semantic_answer_validation"
        ]["output_summary"]
        self.assertFalse(summary["reference_evidence_available"])
        self.assertEqual(summary["reference_evidence_chars"], 0)


    def test_post_response_collection_is_scheduled_without_waiting(self):
        bridge = PersonaBridge.__new__(PersonaBridge)
        recorded = []
        bridge._record_turn_stage = lambda *args, **kwargs: recorded.append((args, kwargs))
        finished = asyncio.Event()

        async def slow_effect():
            await asyncio.sleep(0.03)
            finished.set()

        async def exercise():
            task = bridge._schedule_post_response_collection(
                slow_effect(), "turn-phase1", ("response_learning_and_memory",)
            )
            self.assertFalse(finished.is_set())
            self.assertTrue(task in bridge._post_response_tasks)
            await task
            self.assertTrue(finished.is_set())
            await asyncio.sleep(0)
            self.assertFalse(bridge._post_response_tasks)

        asyncio.run(exercise())
        self.assertEqual(recorded[0][0][1], "scheduled_post_response")
        self.assertEqual(recorded[0][1]["turn_id"], "turn-phase1")

    def test_post_response_scheduler_preserves_completed_learning_receipts(self):
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._turn_trace_lock = threading.RLock()
        bridge._turn_trace_history = []
        bridge._last_turn_trace = {
            "turn_id": "turn-memory-1",
            "stages": {"response_learning_and_memory": {"status": "completed"}},
            "context_sources": {},
            "stage_events": [],
        }
        bridge._post_response_tasks = set()

        async def exercise():
            task = bridge._schedule_post_response_collection(
                asyncio.sleep(0), "turn-memory-1", ("response_learning_and_memory",)
            )
            await task

        asyncio.run(exercise())
        self.assertEqual(
            bridge.get_turn_trace("turn-memory-1")["stages"][
                "response_learning_and_memory"
            ]["status"],
            "completed",
        )

    def test_depth_review_uses_the_stream_parameter_not_an_outer_local(self):
        import inspect
        source = inspect.getsource(PersonaBridge._stream_with_full_lifecycle)
        self.assertIn("displayed_cognitive_trace is not None", source)
        self.assertNotIn("_displayed_trace", source)

    def test_contextual_selection_scopes_the_adjacent_assistant_reply(self):
        import ast
        source_path = inspect.getsourcefile(PersonaBridge)
        tree = ast.parse(Path(source_path).read_text(encoding="utf-8"))
        stream_method = next(
            node for node in ast.walk(tree)
            if isinstance(node, ast.AsyncFunctionDef)
            and node.name == "_stream_with_full_lifecycle"
        )
        scope_calls = [
            node for node in ast.walk(stream_method)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "current_turn_scope_instruction"
        ]
        self.assertEqual(len(scope_calls), 1)
        prior_reply = next(
            keyword.value for keyword in scope_calls[0].keywords
            if keyword.arg == "previous_assistant_reply"
        )
        prior_reply_source = ast.unparse(prior_reply)
        self.assertIn("_selection_without_source", prior_reply_source)
        self.assertIn("_response_revision_exchange", prior_reply_source)
        method_source = ast.unparse(stream_method)
        self.assertIn("_scope_prior_reply", method_source)
        self.assertIn("prior_assistant_reply_included", method_source)

    def test_local_camera_wording_stays_on_the_main_conversation_path(self):
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._pending_body_plans = {}
        bridge._is_developmental_autonomy_audit_request = lambda _text: False
        self.assertIsNone(bridge.handle_body_chat_turn(
            "Morning—glad to see the system awake.", "fred"
        ))

    def test_semantic_trace_distinguishes_single_pass_from_incomplete_review(self):
        bridge = PersonaBridge.__new__(PersonaBridge)
        bridge._turn_trace_lock = threading.RLock()
        bridge._turn_trace_history = []
        bridge._last_turn_trace = {
            "turn_id": "turn-phase1",
            "stages": {"semantic_answer_validation": {"status": "not_required_single_pass"}},
        }
        bridge._finish_turn_trace("completed", "turn-phase1")
        summary = bridge.get_last_turn_trace()["semantic_answer_validation"]
        self.assertEqual(summary["status"], "review_not_required_single_pass")
        self.assertEqual(summary["stage_status"], "not_required_single_pass")

    def test_audit_launcher_records_provider_calls_and_module_execution(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        launcher = (root / "start.bat").read_text(encoding="utf-8-sig")
        self.assertIn("scripts\\audit_llm_calls.py app.py", launcher)

    def test_affect_advisory_is_qualitative_and_does_not_expose_channel_values(self):
        context = affect_advisory_context("I feel strongly warm and curious")

        self.assertIn("software-state signal", context)
        self.assertIn("warm and curious", context)
        self.assertIn("does not establish a subjective feeling", context)
        self.assertIn("does not establish", context)
        self.assertIn("not use it to reinterpret the user's concern", context)
        self.assertNotIn("0.91", context)
        self.assertNotIn("warmth=", context)

    def test_affect_advisory_requires_semantic_affect_route(self):
        self.assertFalse(affect_advisory_route_is_relevant())
        self.assertTrue(affect_advisory_route_is_relevant(affect_status_query=True))
        # A self-report route already receives structured state/evidence; the
        # qualitative advisory is intentionally not duplicated on that path.
        self.assertFalse(affect_advisory_route_is_relevant(affect_self_report_query=True))
        self.assertFalse(affect_advisory_route_is_relevant(
            affect_self_report_query=True, affect_self_evidence_query=True,
        ))
        self.assertFalse(affect_advisory_route_is_relevant(
            affect_status_query=True, affect_self_integration_query=True,
        ))
