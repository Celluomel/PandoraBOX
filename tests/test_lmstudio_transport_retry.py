import threading
from unittest.mock import Mock, patch

import requests

from managers.llm_manager import LLMManager, LMStudioProvider


def test_native_connect_timeout_does_not_retry_same_unreachable_host():
    provider = LMStudioProvider(model="gemma")
    provider.generate_background_result = Mock(
        side_effect=requests.exceptions.ConnectTimeout("local listener unavailable")
    )
    provider._generate_messages = Mock(return_value="should not be called")
    provider._generate_messages_stream = Mock(return_value=iter(["should not be called"]))

    result = LLMManager(provider).generate_bare_result("background task")

    assert result["status"] == "error"
    assert result["reason"] == "ConnectTimeout"
    assert result["provider_call_count"] == 1
    provider._generate_messages.assert_not_called()
    provider._generate_messages_stream.assert_not_called()


def test_native_endpoint_compatibility_error_still_uses_openai_fallback():
    provider = LMStudioProvider(model="gemma")
    provider.generate_background_result = Mock(
        side_effect=RuntimeError("native endpoint returned unsupported status 404")
    )
    provider._generate_messages = Mock(return_value="fallback answer")

    result = LLMManager(provider).generate_bare_result("background task")

    assert result["status"] == "ok"
    assert result["text"] == "fallback answer"
    assert result["provider_call_count"] == 2
    provider._generate_messages.assert_called_once()


def test_structured_review_can_skip_schema_breaking_empty_stream_retry():
    provider = LMStudioProvider(model="gemma")
    provider._generate_messages = Mock(return_value="")
    provider._generate_messages_stream = Mock(return_value=iter([{
        "type": "content", "text": "not constrained by the requested JSON schema",
    }]))

    result = LLMManager(provider).generate_bare_result(
        "structured review", json_schema={"type": "object"},
        _allow_empty_stream_fallback=False,
    )

    assert result["status"] == "empty"
    assert result["provider_call_count"] == 1
    provider._generate_messages.assert_called_once()
    provider._generate_messages_stream.assert_not_called()


def test_empty_structured_review_does_not_retry_through_unstructured_stream():
    provider = LMStudioProvider(model="gemma")
    provider._generate_messages = Mock(return_value="")
    provider._generate_messages_stream = Mock(return_value=iter([{
        "type": "content", "text": "unstructured fallback that cannot satisfy schema",
    }]))

    result = LLMManager(provider).generate_bare_result(
        "review", json_schema={"type": "object"},
        _allow_empty_stream_fallback=False,
    )

    assert result["status"] == "empty"
    assert result["provider_call_count"] == 1
    provider._generate_messages.assert_called_once()
    provider._generate_messages_stream.assert_not_called()


def test_structured_review_stream_preserves_finish_reason_and_retries_only_truncation():
    provider = LMStudioProvider(model="gemma")
    streams = iter([
        iter([
            {"type": "content", "text": '{"relevant": true'},
            {"type": "finish", "reason": "length"},
        ]),
        iter([
            {"type": "content", "text": '{"relevant": true}'},
            {"type": "finish", "reason": "stop"},
        ]),
    ])
    provider._generate_messages_stream = Mock(
        side_effect=lambda *_args, **_kwargs: next(streams),
    )
    provider._generate_messages = Mock(return_value="non-stream response")

    result = LLMManager(provider).generate_bare_result(
        "structured review",
        json_schema={"type": "object"},
        max_tokens=1536,
        _stream_structured_output=True,
        _allow_empty_stream_fallback=False,
    )

    assert result["text"] == '{"relevant": true}'
    assert result["completion_reason"] == "stop"
    assert result["completion_verified"] is True
    assert result["provider_call_count"] == 2
    assert provider._generate_messages_stream.call_count == 2
    assert provider._generate_messages_stream.call_args_list[1].kwargs["max_tokens"] == 2048
    provider._generate_messages.assert_not_called()


def test_structured_auxiliary_can_fail_closed_after_one_truncated_call():
    provider = LMStudioProvider(model="gemma")
    provider._generate_messages_stream = Mock(return_value=iter([
        {"type": "content", "text": '{"result": "partial"'},
        {"type": "finish", "reason": "length"},
    ]))
    provider._generate_messages = Mock(return_value="must not retry unstructured")

    result = LLMManager(provider).generate_bare_result(
        "optional structured analysis",
        json_schema={"type": "object"},
        max_tokens=768,
        _stream_structured_output=True,
        _retry_structured_on_length=False,
        _allow_empty_stream_fallback=False,
    )

    assert result["status"] == "truncated"
    assert result["completion_reason"] == "length"
    assert result["completion_verified"] is False
    assert result["provider_call_count"] == 1
    provider._generate_messages_stream.assert_called_once()
    provider._generate_messages.assert_not_called()


def test_empty_truncated_structured_stream_does_not_repeat_generic_fallback():
    provider = LMStudioProvider(model="qwen")
    streams = iter([
        iter([{"type": "finish", "reason": "length"}]),
        iter([{"type": "finish", "reason": "length"}]),
    ])
    provider._generate_messages_stream = Mock(
        side_effect=lambda *_args, **_kwargs: next(streams),
    )
    provider._generate_messages = Mock(return_value="must not retry")

    result = LLMManager(provider).generate_bare_result(
        "dream synthesis",
        json_schema={"type": "object"},
        max_tokens=512,
        _stream_structured_output=True,
    )

    assert result["text"] == ""
    assert result["status"] == "empty"
    assert result["reason"] == "output_token_limit_reached"
    assert result["completion_reason"] == "length"
    assert result["completion_verified"] is False
    assert result["provider_call_count"] == 2
    assert provider._generate_messages_stream.call_count == 2
    provider._generate_messages.assert_not_called()


def test_lmstudio_timeout_uses_short_connect_and_separate_generation_deadline():
    provider = LMStudioProvider(model="gemma")
    response = Mock(status_code=200)
    response.json.return_value = {"choices": [{"message": {"content": "ok"}}]}

    with patch("managers.llm_manager.requests.post", return_value=response) as post:
        assert provider._generate_messages(
            [{"role": "user", "content": "test"}], timeout=60
        ) == "ok"

    assert post.call_args.kwargs["timeout"] == (3.0, 60.0)


def test_interactive_lmstudio_stream_disables_reasoning_by_default():
    provider = LMStudioProvider(model="gemma")
    provider._generate_messages_stream = Mock(return_value=iter(["visible answer"]))
    manager = LLMManager(provider)

    tokens = list(manager.generate_stream("question", record_history=False))

    assert tokens == ["visible answer"]
    assert provider._generate_messages_stream.call_args.kwargs["reasoning_format"] == "none"


def test_interactive_lmstudio_stream_preserves_explicit_reasoning_override():
    provider = LMStudioProvider(model="gemma")
    provider._generate_messages_stream = Mock(return_value=iter(["visible answer"]))
    manager = LLMManager(provider)

    list(manager.generate_stream(
        "question", record_history=False, reasoning_format="low",
    ))

    assert provider._generate_messages_stream.call_args.kwargs["reasoning_format"] == "low"


def test_lmstudio_final_answer_recovery_disables_reasoning_by_default():
    provider = LMStudioProvider(model="gemma")
    provider._generate_messages = Mock(return_value="recovered answer")
    manager = LLMManager(provider)

    answer = manager.recover_final_response(
        "question", "system", record_history=False,
    )

    assert answer == "recovered answer"
    assert provider._generate_messages.call_args.kwargs["reasoning_format"] == "none"


def test_native_interactive_chat_disables_reasoning_and_preserves_chat_roles():
    class Response:
        status_code = 200

        def __init__(self):
            self.closed = False

        def json(self):
            return {"output": [{"type": "message", "content": "Recovered answer"}]}

        def close(self):
            self.closed = True

    response = Response()
    provider = LMStudioProvider(model="gemma", base_url="http://localhost:1234/v1")
    with patch("managers.llm_manager.requests.post", return_value=response) as post:
        answer = provider._generate_messages(
            [
                {"role": "system", "content": "System rules"},
                {"role": "user", "content": "Earlier question"},
                {"role": "assistant", "content": "Earlier answer"},
                {"role": "user", "content": "Current question"},
            ],
            reasoning_format="none",
            temperature=0.2,
            max_tokens=123,
        )

    assert answer == "Recovered answer"
    assert response.closed is True
    assert post.call_args.args[0] == "http://localhost:1234/api/v1/chat"
    payload = post.call_args.kwargs["json"]
    assert payload["reasoning"] == "off"
    assert payload["system_prompt"] == "System rules"
    assert payload["input"] == (
        "USER:\nEarlier question\n\nASSISTANT:\nEarlier answer"
        "\n\nUSER:\nCurrent question"
    )
    assert payload["max_output_tokens"] == 123


def test_native_interactive_stream_emits_message_deltas_not_reasoning_or_duplicate_end():
    class Response:
        status_code = 200

        def __init__(self):
            self.closed = False

        def iter_lines(self, chunk_size=512):
            assert chunk_size == 1
            yield b'event: reasoning.delta'
            yield b'data: {"type":"reasoning.delta","content":"private thought"}'
            yield b''
            yield b'event: message.delta'
            yield b'data: {"type":"message.delta","content":"Hello"}'
            yield b''
            yield b'event: chat.end'
            yield b'data: {"type":"chat.end","result":{"output":[{"type":"message","content":"Hello"}]}}'
            yield b''

        def close(self):
            self.closed = True

    response = Response()
    provider = LMStudioProvider(model="gemma", base_url="http://localhost:1234/v1")
    with patch("managers.llm_manager.requests.post", return_value=response) as post:
        result = list(provider._generate_messages_stream(
            [{"role": "user", "content": "Say hello"}],
            reasoning_format="none",
            audit_turn_id="turn-native-test",
        ))

    assert result == ["Hello", {"type": "finish", "reason": "stop"}]
    assert response.closed is True
    assert post.call_args.args[0] == "http://localhost:1234/api/v1/chat"
    assert post.call_args.kwargs["json"]["reasoning"] == "off"
    assert post.call_args.kwargs["json"]["stream"] is True
    assert post.call_args.kwargs["json"]["input"] == "Say hello"
    assert post.call_args.kwargs["stream"] is True


def test_new_interactive_turn_cancels_active_background_review_stream():
    class Response:
        status_code = 200

        def __init__(self):
            self.started = threading.Event()
            self.closed = threading.Event()

        def iter_lines(self, chunk_size=512):
            assert chunk_size == 1
            self.started.set()
            self.closed.wait(2.0)
            return
            yield b""  # Keep this a generator for requests.iter_lines parity.

        def close(self):
            self.closed.set()

    response = Response()
    provider = LMStudioProvider(model="gemma", base_url="http://localhost:1234/v1")
    manager = LLMManager(provider)
    result_box = {}
    with patch("managers.llm_manager.requests.post", return_value=response) as post:
        worker = threading.Thread(
            target=lambda: result_box.update(manager.generate_bare_result(
                "Review the completed response.",
                max_tokens=512,
                reasoning_format="none",
                _cancel_on_interactive_turn=True,
            )),
            daemon=True,
        )
        worker.start()
        assert response.started.wait(1.0)
        manager.begin_interactive_turn()
        worker.join(1.0)

    assert not worker.is_alive()
    assert result_box["status"] == "cancelled"
    assert result_box["reason"] == "interactive_turn_started"
    assert response.closed.is_set()
    assert post.call_args.args[0] == "http://localhost:1234/api/v1/chat"
    assert post.call_args.kwargs["json"]["stream"] is True
    assert post.call_args.kwargs["json"]["reasoning"] == "off"
    assert manager._provider_lock.acquire(blocking=False)
    manager._provider_lock.release()


def test_native_chat_404_falls_back_to_compatible_nonstream_endpoint():
    native_response = Mock(status_code=404)
    native_response.close = Mock()
    compat_response = Mock(status_code=200)
    compat_response.json.return_value = {
        "choices": [{"message": {"content": "compatible answer"}}]
    }
    provider = LMStudioProvider(model="gemma", base_url="http://localhost:1234/v1")
    with patch(
        "managers.llm_manager.requests.post",
        side_effect=[native_response, compat_response],
    ) as post:
        answer = provider._generate_messages(
            [{"role": "user", "content": "question"}],
            reasoning_format="none",
        )

    assert answer == "compatible answer"
    assert native_response.close.called
    assert post.call_count == 2
    assert post.call_args_list[1].args[0] == "http://localhost:1234/v1/chat/completions"
