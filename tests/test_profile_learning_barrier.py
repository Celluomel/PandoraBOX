from concurrent.futures import Future
import ast
from pathlib import Path
from threading import Timer

from cognition.persona_bridge import _await_profile_learning_for_lookup


def test_prompt_builder_receives_profile_predecessor_and_future():
    source_path = Path(__file__).resolve().parents[1] / "cognition" / "persona_bridge.py"
    tree = ast.parse(source_path.read_text(encoding="utf-8"))
    prompt_builder = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and node.name == "_build_prompt_and_cache"
    )
    prompt_parameters = {arg.arg for arg in prompt_builder.args.args}
    assert {
        "profile_learning_predecessor",
        "_profile_learning_predecessor_future",
    } <= prompt_parameters

    prompt_call = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "to_thread"
        and any(
            isinstance(arg, ast.Attribute)
            and arg.attr == "_build_prompt_and_cache"
            for arg in node.args
        )
    )
    forwarded = {keyword.arg: keyword.value for keyword in prompt_call.keywords}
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
