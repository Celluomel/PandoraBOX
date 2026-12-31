import json
import numpy as np
from types import SimpleNamespace
from unittest.mock import patch

from cognition.causal_ledger import CausalLedger
from cognition.goal_action_executor import GoalActionExecutor
from cognition.workspace_bias import WorkspaceBias


class VectorEmbedder:
    embedding_space_id = "test:stable-space"

    def __init__(self):
        self.vectors = {
            "focus topic": [1.0, 0.0, 0.0],
            "aligned topic": [0.9, 0.4358, 0.0],
            "unrelated topic": [0.0, 1.0, 0.0],
        }

    def encode(self, text):
        return np.asarray(self.vectors.get(text, [0.0, 0.0, 1.0]), dtype=np.float32)


def _organism_with_wrapped_embedder(embedder):
    # This mirrors the production shape: the organism owns EnhancedAISystem,
    # which owns EnhancedMemorySystem, which owns embedding_model.
    return SimpleNamespace(
        ai_system=SimpleNamespace(
            memory_system=SimpleNamespace(embedding_model=embedder),
        ),
    )


def test_resolves_embedder_from_enhanced_ai_memory_system(tmp_path):
    embedder = VectorEmbedder()
    wb = WorkspaceBias(
        organism=_organism_with_wrapped_embedder(embedder),
        persona_dir=str(tmp_path),
    )

    result = wb.commit({"topic": "focus topic", "score": 0.8}, cycle_id=17)

    assert result["committed"] is True
    assert result["has_vector"] is True
    assert result["bias_active"] is True
    assert result["embedding_space_id"] == embedder.embedding_space_id
    assert wb.bias_multiplier("aligned topic") > 1.0
    assert wb.bias_multiplier("unrelated topic") == 1.0

    checked = wb.check_override("aligned topic", context="test", cycle_id=17)
    assert checked["checked"] is True
    assert checked["overridden"] is False
    assert wb.override_rate()["checks_total"] == 1
    assert wb.override_rate()["effective_commitments_total"] == 1


def test_records_unembedded_attempt_without_claiming_effective_bias(tmp_path):
    wb = WorkspaceBias(
        organism=_organism_with_wrapped_embedder(None),
        persona_dir=str(tmp_path),
    )

    result = wb.commit({"topic": "focus topic", "score": 0.8}, cycle_id=18)

    assert result["committed"] is True
    assert result["has_vector"] is False
    assert result["bias_active"] is False
    assert wb.bias_multiplier("aligned topic") == 1.0
    assert wb.check_override("aligned topic")["checked"] is False
    metrics = wb.override_rate()
    assert metrics["commitments_total"] == 1
    assert metrics["effective_commitments_total"] == 0
    assert metrics["unembedded_attempts_total"] == 1
    assert metrics["checks_total"] == 0


def test_rejects_similarity_across_different_embedding_spaces(tmp_path):
    class SwitchingSpaceEmbedder(VectorEmbedder):
        def encode_with_metadata(self, text):
            vector = self.encode(text)
            space = "test:space-a" if text == "focus topic" else "test:space-b"
            return vector, space

    wb = WorkspaceBias(
        organism=_organism_with_wrapped_embedder(SwitchingSpaceEmbedder()),
        persona_dir=str(tmp_path),
    )
    result = wb.commit({"topic": "focus topic", "score": 0.8})

    assert result["has_vector"] is True
    assert wb.bias_multiplier("aligned topic") == 1.0
    checked = wb.check_override("aligned topic")
    assert checked == {"checked": False, "reason": "embedding_space_mismatch"}
    metrics = wb.override_rate()
    assert metrics["checks_total"] == 0
    assert metrics["embedding_space_mismatch_total"] == 1


def test_legacy_commitment_counts_are_preserved_but_marked_unverified(tmp_path):
    state_path = tmp_path / "workspace_bias.json"
    state_path.write_text(
        json.dumps({"commitments_total": 10556, "checks_total": 0}),
        encoding="utf-8",
    )

    wb = WorkspaceBias(persona_dir=str(tmp_path), embedder=VectorEmbedder())
    metrics = wb.override_rate()

    assert metrics["commitments_total"] == 10556
    assert metrics["historical_commitments_unverified"] == 10556
    assert metrics["effective_commitments_total"] == 0


def test_commitment_ledger_references_workspace_winner_evidence(tmp_path):
    ledger = CausalLedger(str(tmp_path))
    wb = WorkspaceBias(
        organism=_organism_with_wrapped_embedder(VectorEmbedder()),
        persona_dir=str(tmp_path),
        ledger=ledger,
    )

    result = wb.commit(
        {"topic": "focus topic", "score": 0.8},
        cycle_id=19,
        workspace_evidence_ref="workspace-winner-ref-19",
    )
    event = ledger.recent(1)[0]

    assert result["workspace_evidence_ref"] == "workspace-winner-ref-19"
    assert event["cycle_id"] == 19
    assert event["refs"]["workspace_evidence_ref"] == "workspace-winner-ref-19"


def test_fallback_goal_selection_uses_wrapped_embedder_for_workspace_bias(tmp_path):
    embedder = VectorEmbedder()
    organism = _organism_with_wrapped_embedder(embedder)
    organism._data_dir = str(tmp_path)
    workspace_bias = WorkspaceBias(organism=organism, persona_dir=str(tmp_path))
    workspace_bias.commit({"topic": "focus topic", "score": 0.8}, cycle_id=20)
    executor = GoalActionExecutor(organism)
    unrelated = SimpleNamespace(
        id="unrelated", topic="unrelated topic", origin="", priority=1.0,
    )
    aligned = SimpleNamespace(
        id="aligned", topic="aligned topic", origin="", priority=1.0,
    )

    # Keep the test isolated from the process singleton while exercising the
    # same nested EnhancedAISystem -> memory_system -> embedding_model shape.
    with patch("cognition.workspace_bias.get_workspace_bias", return_value=workspace_bias):
        selected = executor._select_eligible_goal([unrelated, aligned])

    assert selected is aligned
