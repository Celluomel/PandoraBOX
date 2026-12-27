import importlib.util
import json
from pathlib import Path
import sys
import unittest


ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location(
    "semantic_response_validation_under_test",
    ROOT / "cognition" / "semantic_response_validation.py",
)
semantic = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = semantic
SPEC.loader.exec_module(semantic)


class SemanticResponseValidationTests(unittest.TestCase):
    def test_structured_reference_context_is_preserved_as_a_complete_object(self):
        captured = {}
        context = json.dumps({
            "learned_patterns": [{"dimensions": {"before": 0.15, "reduction": 0.05}}],
            "episodes": 45,
            "provenance": "p" * 5200,
        }, separators=(",", ":"))

        def reviewer(prompt, **_kwargs):
            captured["prompt"] = prompt
            return json.dumps({
                "relevant": True,
                "claim_basis": "factual",
                "evidence_support": "supported",
                "contract_compliant": True,
                "material_issues": [],
            })

        result = semantic.review_response(
            reviewer,
            request="State the measured affect dimensions.",
            response="The dimensions are 0.15 and 0.05 across 45 episodes.",
            context=context,
            preserve_structured_context=True,
            max_context_chars=8000,
        )

        self.assertGreater(len(context), semantic.MAX_CONTEXT_CHARS)
        self.assertEqual(result["status"], "passed")
        self.assertIn(context, captured["prompt"])

    def test_oversized_structured_reference_context_is_omitted_not_sliced(self):
        captured = {}

        def reviewer(prompt, **_kwargs):
            captured["prompt"] = prompt
            return json.dumps({
                "relevant": True,
                "claim_basis": "factual",
                "evidence_support": "insufficient_evidence",
                "contract_compliant": True,
                "material_issues": [],
            })

        context = json.dumps({"payload": "x" * 8100}, separators=(",", ":"))
        result = semantic.review_response(
            reviewer, request="Question", response="Answer", context=context,
            preserve_structured_context=True, max_context_chars=8000,
        )

        self.assertEqual(result["status"], "needs_revision")
        self.assertNotIn(context, captured["prompt"])
        self.assertIn("No reference context supplied.", captured["prompt"])

    def test_reviewer_receipt_distinguishes_supported_answer_from_truth_proof(self):
        captured = {}
        def reviewer(prompt, **kwargs):
            captured.update(kwargs)
            self.assertIn("REQUEST:", prompt)
            self.assertIn("CANDIDATE ANSWER:", prompt)
            self.assertEqual(kwargs["temperature"], 0.0)
            self.assertNotIn("json_schema", kwargs)
            self.assertNotIn("_stream_structured_output", kwargs)
            self.assertNotIn("_retry_structured_on_length", kwargs)
            self.assertEqual(kwargs["max_tokens"], 512)
            self.assertEqual(kwargs["reasoning_format"], "none")
            self.assertTrue(kwargs["_cancel_on_interactive_turn"])
            return json.dumps({
                "relevant": True,
                "claim_basis": "factual",
                "evidence_support": "partially_supported",
                "contract_compliant": True,
                "material_issues": [],
            })

        result = semantic.review_response(
            reviewer,
            request="What did the current sensor report?",
            response="The latest reading is 0.8 m.",
            context="Latest sensor reading: 0.8 m.",
            audit_turn_id="turn-review-42",
        )

        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["scope"], "probabilistic_semantic_consistency_not_truth_proof")
        self.assertEqual(captured["audit_turn_id"], "turn-review-42")

    def test_invalid_reviewer_output_is_not_misreported_as_validation(self):
        result = semantic.review_response(
            lambda *_args, **_kwargs: "not json",
            request="Question",
            response="Private answer text",
        )

        self.assertEqual(result["status"], "invalid_review_output")
        self.assertEqual(result["reason"], "reviewer_output_missing_json_object")
        self.assertNotIn("Private answer text", str(result))

    def test_structured_evidence_review_requires_explicit_causal_claim_kind(self):
        result = semantic.review_response(
            lambda *_args, **_kwargs: json.dumps({
                "relevant": True,
                "claim_basis": "factual",
                "evidence_support": "supported",
                "contract_compliant": True,
                "material_issues": [],
                "causal_claim_assessment": "unsupported",
            }),
            request="What cause is recorded?",
            response="No cause is recorded.",
            context=json.dumps({
                "causal_attribution": {"status": "not_established", "causal_edges": []},
            }),
            require_evidence_support=True,
        )

        self.assertEqual(result["status"], "invalid_review_output")
        self.assertEqual(result["reason"], "reviewer_output_contract_mismatch")

    def test_reviewer_completion_provenance_survives_json_validation(self):
        result = semantic.review_response(
            lambda *_args, **_kwargs: {
                "text": json.dumps({
                    "relevant": True,
                    "claim_basis": "factual",
                    "evidence_support": "supported",
                    "contract_compliant": True,
                    "material_issues": [],
                }),
                "status": "ok",
                "completion_reason": "stop",
                "completion_verified": True,
                "provider_call_count": 2,
            },
            request="Question", response="Answer",
        )

        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["provider_status"], "ok")
        self.assertEqual(result["completion_reason"], "stop")
        self.assertTrue(result["completion_verified"])
        self.assertEqual(result["provider_call_count"], 2)

    def test_provider_contention_is_deferred_not_misclassified_as_invalid_json(self):
        result = semantic.review_response(
            lambda *_args, **_kwargs: {
                "text": "",
                "status": "deferred",
                "reason": "interactive turn active",
                "provider_call_count": 0,
            },
            request="How are you?", response="I am doing well.",
        )

        self.assertEqual(result["status"], "deferred")
        self.assertEqual(result["provider_status"], "deferred")
        self.assertEqual(result["provider_reason"], "interactive turn active")
        self.assertEqual(result["provider_call_count"], 0)
        self.assertNotIn("invalid_review_output", result["status"])

    def test_review_can_disable_schema_breaking_stream_recovery(self):
        captured = {}

        def reviewer(_prompt, **kwargs):
            captured.update(kwargs)
            return json.dumps({
                "relevant": True,
                "claim_basis": "factual",
                "evidence_support": "supported",
                "contract_compliant": True,
                "material_issues": [],
            })

        result = semantic.review_response(
            reviewer,
            request="Question", response="Answer",
            allow_empty_stream_fallback=False,
        )

        self.assertEqual(result["status"], "passed")
        self.assertIs(captured["_allow_empty_stream_fallback"], False)

    def test_invalid_json_and_invalid_fields_have_bounded_diagnostics(self):
        invalid_json = semantic.review_response(
            lambda *_args, **_kwargs: '{"relevant": true,',
            request="Question", response="Answer",
        )
        self.assertEqual(invalid_json["reason"], "reviewer_output_invalid_json")

        invalid_fields = semantic.review_response(
            lambda *_args, **_kwargs: json.dumps({
                "relevant": "yes", "claim_basis": "mixed",
                "evidence_support": "supported", "contract_compliant": True,
                "material_issues": [],
            }),
            request="Question", response="Answer",
        )
        self.assertEqual(
            invalid_fields["reason"], "reviewer_output_invalid_fields:relevant",
        )

    def test_json_object_is_recovered_from_provider_wrapping_without_reading_braces_in_strings(self):
        result = semantic.review_response(
            lambda *_args, **_kwargs: (
                "Reviewer result: "
                + json.dumps({
                    "relevant": True,
                    "claim_basis": "factual",
                    "evidence_support": "supported",
                    "contract_compliant": True,
                    "material_issues": [],
                })
                + " trailing fragment {broken"
            ),
            request="Question", response="Answer",
        )
        self.assertEqual(result["status"], "passed")

    def test_subjective_answer_can_pass_when_relevant_and_within_contract(self):
        def reviewer(*_args, **_kwargs):
            return json.dumps({
                "relevant": True,
                "claim_basis": "subjective_or_creative",
                "evidence_support": "insufficient_evidence",
                "contract_compliant": True,
                "material_issues": [],
            })

        result = semantic.review_response(
            reviewer,
            request="What is your view of the poem?",
            response="I find its imagery striking.",
        )

        self.assertEqual(result["status"], "passed")

    def test_strict_evidence_review_does_not_exempt_unsupported_subjective_claims(self):
        captured = {}

        def reviewer(prompt, **_kwargs):
            captured["prompt"] = prompt
            return json.dumps({
                "relevant": True,
                "claim_basis": "subjective_or_creative",
                "evidence_support": "insufficient_evidence",
                "contract_compliant": True,
                "material_issues": ["felt sensation is not in the signal snapshot"],
                "causal_claim_kind": "none",
                "causal_claim_assessment": "none",
            })

        result = semantic.review_response(
            reviewer,
            request="What affect signals are active in you?",
            response="I feel a strong warmth.",
            context=(
                "AFFECT SELF-REPORT EVIDENCE: warmth=0.82 is a modeled channel. "
                "Recorded modeled-state update: current_turn_link=no_turn_id_recorded, "
                "cause_attribution=no_cause_recorded, external_cause_recorded=false, "
                "current_turn_causal_link=not_established, changes=[warmth=+0.1]."
            ),
            constraints="Do not claim subjective experience.",
            require_evidence_support=True,
        )

        self.assertIn("evidence support is mandatory", captured["prompt"])
        self.assertIn("current_turn_link=no_turn_id_recorded", captured["prompt"])
        self.assertIn(
            "A statement that no cause or causal link is recorded reports absent evidence",
            captured["prompt"],
        )
        normalized_prompt = " ".join(captured["prompt"].split())
        self.assertIn("cannot support attribution to the current user turn or conversation", normalized_prompt)
        self.assertIn(
            "records software association with that turn",
            normalized_prompt,
        )
        self.assertIn("does not mean an external event occurred", normalized_prompt)
        self.assertIn("external_cause_recorded=false", normalized_prompt)
        self.assertIn("current_turn_causal_link=not_established", normalized_prompt)
        self.assertIn("supports only the named event's listed channel deltas", normalized_prompt)
        self.assertIn("does not identify why the event occurred", normalized_prompt)
        self.assertEqual(result["status"], "needs_revision")
        self.assertEqual(result["evidence_support"], "insufficient_evidence")

    def test_absence_of_recorded_cause_is_not_misclassified_as_an_attribution(self):
        captured = {}

        def reviewer(prompt, **_kwargs):
            captured["prompt"] = prompt
            return json.dumps({
                "relevant": True,
                "claim_basis": "factual",
                "evidence_support": "supported",
                "contract_compliant": True,
                "material_issues": [],
                "causal_claim_kind": "absence_report",
                "causal_claim_assessment": "unsupported",
            })

        result = semantic.review_response(
            reviewer,
            request="What cause is recorded for this modeled state?",
            response="No event is recorded as the cause of this state.",
            context=json.dumps({
                "causal_attribution": {"status": "not_established", "causal_edges": []},
                "channel_values": {"relief": 0.47},
            }),
            require_evidence_support=True,
            preserve_structured_context=True,
        )

        self.assertIn("reports absent evidence, not an attribution", captured["prompt"])
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["causal_claim_kind"], "absence_report")
        self.assertEqual(result["causal_claim_assessment"], "none")
        self.assertEqual(result["material_issues"], [])

    def test_structured_causal_receipt_overrides_reviewers_false_supported_label(self):
        captured = {}

        def reviewer(prompt, **kwargs):
            captured["prompt"] = prompt
            return json.dumps({
                "relevant": True,
                "claim_basis": "mixed",
                "evidence_support": "supported",
                "contract_compliant": True,
                "material_issues": [],
                "causal_claim_kind": "affirmative",
                "causal_claim_assessment": "supported",
            })

        context = json.dumps({
            "causal_attribution": {"status": "not_established", "causal_edges": []},
            "channel_values": {"relief": 0.7},
        })
        result = semantic.review_response(
            reviewer,
            request="Describe the affect and say whether a cause is recorded.",
            response="Relief shows that a tension was resolved; a cause is recorded.",
            context=context,
            require_evidence_support=True,
        )

        self.assertEqual(result["status"], "needs_revision")
        self.assertEqual(result["causal_claim_assessment"], "unsupported")
        self.assertTrue(any("no established causal edge" in item for item in result["material_issues"]))
        schema_line = next(
            line for line in captured["prompt"].splitlines()
            if line.startswith('{"relevant":')
        )
        self.assertIn('"causal_claim_kind":', schema_line)
        self.assertIn('"causal_claim_assessment":', schema_line)
        self.assertIn("not_established", captured["prompt"])

    def test_historical_compact_zero_link_receipt_constrains_advisory_verdict(self):
        context = "LINKED PRIOR AFFECT CAUSAL EVIDENCE\n" + json.dumps({
            "source_turn_id": "turn-1",
            "recorded_event_count": 5,
            "recorded_causal_link_count": 0,
            "events_with_established_causal_link": [],
        })
        verdict = {
            "relevant": True,
            "claim_basis": "factual",
            "evidence_support": "supported",
            "contract_compliant": True,
            "material_issues": [],
            "causal_claim_kind": "affirmative",
            "causal_claim_assessment": "supported",
        }
        result = semantic.review_response(
            lambda *_args, **_kwargs: json.dumps(verdict),
            request="What evidence supports that cause?",
            response="Past drive satisfaction influenced my current state.",
            context=context,
            require_evidence_support=True,
        )
        self.assertEqual(result["status"], "needs_revision")
        self.assertEqual(result["causal_claim_assessment"], "unsupported")
        self.assertEqual(semantic._causal_attribution_status(
            context.replace('"recorded_causal_link_count": 0', '"recorded_causal_link_count": 1'),
        ), "")

    def test_review_call_exception_is_recorded_without_response_text(self):
        def fail(*_args, **_kwargs):
            raise TimeoutError

        result = semantic.review_response(
            fail, request="Question", response="Private answer text",
        )

        self.assertEqual(result, {
            "status": "unavailable",
            "scope": "probabilistic_semantic_consistency_not_truth_proof",
            "reason": "TimeoutError",
        })

    def test_large_prompt_context_is_reduced_to_request_relevant_passages(self):
        context = (
            "UNRELATED COGNITIVE STATE\n" + "calibration curiosity attention. " * 260
            + "\n\nCURRENT SENSOR EVIDENCE\nThe sensor value is 0.8 m."
            + "\n\nUNRELATED HISTORY\n" + "narrative identity and reflection. " * 260
        )
        captured = {}

        def reviewer(prompt, **_kwargs):
            captured["prompt"] = prompt
            return json.dumps({
                "relevant": True,
                "claim_basis": "factual",
                "evidence_support": "supported",
                "contract_compliant": True,
                "material_issues": [],
            })

        semantic.review_response(
            reviewer,
            request="What sensor value was reported?",
            response="The sensor value was 0.8 m.",
            context=context,
        )

        prompt = captured["prompt"]
        context_section = prompt.split("REFERENCE CONTEXT (may be incomplete):\n", 1)[1]
        context_section = context_section.split("\n\nCANDIDATE ANSWER:", 1)[0]
        self.assertLessEqual(len(context_section), semantic.MAX_CONTEXT_CHARS)
        self.assertIn("CURRENT SENSOR EVIDENCE", context_section)
        self.assertNotIn("UNRELATED HISTORY", context_section)


if __name__ == "__main__":
    unittest.main()
