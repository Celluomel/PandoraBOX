from concurrent.futures import Future
import ast
from pathlib import Path
from threading import Timer

from cognition.persona_bridge import (
    _append_pending_profile_learning,
    _await_profile_learning_for_lookup,
)


def test_both_post_turn_paths_append_profile_futures_instead_of_overwriting():
    source_path = Path(__file__).resolve().parents[1] / "cognition" / "persona_bridge.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    bridge_class = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "PersonaBridge"
    )
    lifecycle = next(
        node for node in bridge_class.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_run_full_post_turn_lifecycle"
    )
    registrations = [
        node for node in ast.walk(lifecycle)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "_append_pending_profile_learning"
    ]
    assert len(registrations) == 2


def test_prompt_builder_receives_profile_predecessor_and_future():
    source_path = Path(__file__).resolve().parents[1] / "cognition" / "persona_bridge.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    turn_worker = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "_get_response_stream_impl"
    )
    lifecycle = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "_stream_with_full_lifecycle"
    )
    prompt_builder = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and node.name == "_build_prompt_and_cache"
    )
    required = {
        "profile_learning_predecessor",
        "_profile_learning_predecessor_future",
    }
    lifecycle_parameters = {arg.arg for arg in lifecycle.args.kwonlyargs}
    assert required <= lifecycle_parameters
    prompt_parameters = {arg.arg for arg in prompt_builder.args.args}
    prompt_parameters.update(arg.arg for arg in prompt_builder.args.kwonlyargs)
    assert required <= prompt_parameters

    lifecycle_call = next(
        node for node in ast.walk(turn_worker)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_stream_with_full_lifecycle"
    )
    lifecycle_forwarded = {keyword.arg: keyword.value for keyword in lifecycle_call.keywords}
    predecessor_value = lifecycle_forwarded["profile_learning_predecessor"]
    assert isinstance(predecessor_value, ast.Name)
    assert predecessor_value.id == "profile_learning_predecessor"
    predecessor_future = lifecycle_forwarded["_profile_learning_predecessor_future"]
    assert isinstance(predecessor_future, ast.IfExp)
    assert isinstance(predecessor_future.orelse, ast.Name)
    assert predecessor_future.orelse.id == "_profile_learning_predecessor_future"

    prompt_dispatch = next(
        node for node in ast.walk(lifecycle)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "run_in_executor"
        and any(
            isinstance(child, ast.Name)
            and child.id == "_run_prompt_context_worker"
            for child in ast.walk(node)
        )
    )
    assert len(prompt_dispatch.args) >= 2
    partial_call = prompt_dispatch.args[1]
    assert isinstance(partial_call, ast.Call)
    assert isinstance(partial_call.func, ast.Name)
    assert partial_call.func.id == "partial"
    assert len(partial_call.args) >= 2
    worker = partial_call.args[1]
    assert isinstance(worker, ast.Name)
    assert worker.id == "_run_prompt_context_worker"

    worker_helper = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and node.name == "_run_prompt_context_worker"
    )
    builder_forward = next(
        node for node in ast.walk(worker_helper)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_build_prompt_and_cache"
    )
    assert any(isinstance(arg, ast.Starred) for arg in builder_forward.args)
    assert any(keyword.arg is None for keyword in builder_forward.keywords)

    forwarded = {keyword.arg: keyword.value for keyword in partial_call.keywords}
    assert isinstance(forwarded["profile_learning_predecessor"], ast.Name)
    assert forwarded["profile_learning_predecessor"].id == "profile_learning_predecessor"
    assert isinstance(forwarded["_profile_learning_predecessor_future"], ast.IfExp)


def test_profile_lookup_waits_for_the_prior_owned_write_receipt():
    future = Future()
    timer = Timer(
        0.02,
        lambda: future.set_result({
            "status": "completed",
            "turn_id": "profile-source-turn",
            "human_profile_learning": {
                "status": "updated", "persisted": True,
            },
        }),
    )
    timer.start()
    try:
        result = _await_profile_learning_for_lookup(
            future, is_profile_lookup=True, timeout_seconds=1.0,
        )
    finally:
        timer.join(timeout=1.0)

    assert result == {
        "status": "completed",
        "predecessor_turn_id": "profile-source-turn",
        "profile_learning_status": "updated",
        "persisted": True,
    }


def test_profile_lookup_waits_for_all_queued_turns_when_retry_reorders_completion():
    earlier_deferred = Future()
    later_completed = Future()
    later_completed.set_result({
        "status": "completed",
        "turn_id": "later-turn",
        "human_profile_learning": {
            "status": "no_grounded_profile_claim", "persisted": False,
        },
    })

    result = _await_profile_learning_for_lookup(
        [
            {"future": earlier_deferred, "turn_id": "earlier-turn"},
            {"future": later_completed, "turn_id": "later-turn"},
        ],
        is_profile_lookup=True,
        timeout_seconds=0.01,
    )

    assert result["status"] == "pending"
    assert result["pending_count"] == 1
    assert result["predecessor_turn_ids"] == ["earlier-turn", "later-turn"]
    assert not earlier_deferred.cancelled()

    earlier_deferred.set_result({
        "status": "completed",
        "turn_id": "earlier-turn",
        "human_profile_learning": {
            "status": "updated", "persisted": True,
        },
    })
    result = _await_profile_learning_for_lookup(
        [
            {"future": earlier_deferred, "turn_id": "earlier-turn"},
            {"future": later_completed, "turn_id": "later-turn"},
        ],
        is_profile_lookup=True,
    )
    assert result["status"] == "completed"
    assert result["predecessor_turn_ids"] == ["earlier-turn", "later-turn"]


def test_profile_registry_keeps_multiple_unresolved_turn_receipts_per_user():
    registry = {}
    earlier = Future()
    later = Future()

    assert _append_pending_profile_learning(registry, "fred", earlier, "turn-1") == 1
    assert _append_pending_profile_learning(registry, "fred", later, "turn-2") == 2
    assert [entry["turn_id"] for entry in registry["fred"]] == ["turn-1", "turn-2"]
    assert [entry["future"] for entry in registry["fred"]] == [earlier, later]


def test_ordinary_turn_does_not_wait_for_profile_learning():
    future = Future()

    result = _await_profile_learning_for_lookup(
        future, is_profile_lookup=False, timeout_seconds=1.0,
    )

    assert result == {"status": "not_needed"}
    assert not future.done()


def test_timed_out_profile_lookup_does_not_cancel_pending_learning():
    future = Future()

    result = _await_profile_learning_for_lookup(
        future, is_profile_lookup=True, timeout_seconds=0.01,
    )

    assert result == {"status": "pending"}
    assert not future.cancelled()
    future.set_result({
        "status": "completed",
        "human_profile_learning": {
            "status": "no_grounded_profile_claim", "persisted": False,
        },
    })


def test_profile_predecessor_requires_verified_profile_persistence():
    future = Future()
    future.set_result({
        "status": "completed",
        "turn_id": "profile-source-turn",
        "human_profile_learning": {
            "status": "updated", "persisted": False,
        },
    })

    result = _await_profile_learning_for_lookup(
        future, is_profile_lookup=True,
    )

    assert result["status"] == "unverified"


def test_completed_extraction_with_failed_nested_profile_write_is_unverified():
    future = Future()
    future.set_result({
        "status": "completed",
        "turn_id": "profile-source-turn",
        "human_profile_learning": {
            "status": "persistence_failed", "persisted": False,
        },
    })

    result = _await_profile_learning_for_lookup(
        future, is_profile_lookup=True,
    )

    assert result["status"] == "unverified"
