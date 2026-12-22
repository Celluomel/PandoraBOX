"""LLM Manager - Ollama, LM Studio, OpenAI providers with ABC base."""
import logging
import json
import requests
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from typing import Optional, List, Dict, Iterator, Any
from abc import ABC, abstractmethod
from managers.codex_app_server_provider import CodexAppServerProvider

logger = logging.getLogger(__name__)


def _lmstudio_request_timeout(kwargs: Dict[str, Any], default_read_timeout: float) -> tuple[float, float]:
    """Bound local socket setup separately from model generation time."""
    requested = kwargs.get("timeout", default_read_timeout)
    if isinstance(requested, (tuple, list)) and len(requested) == 2:
        connect_timeout = max(0.1, float(requested[0]))
        read_timeout = max(0.1, float(requested[1]))
        return connect_timeout, read_timeout
    read_timeout = max(1.0, float(requested))
    return min(3.0, read_timeout), read_timeout

# Max conversation history entries kept in memory (each entry = 1 message).
# Older messages are dropped to keep requests small and fast.
_HISTORY_MAX = 20  # 10 user + 10 assistant turns

# Provider-call provenance is deliberately separate from the conversation
# turn ContextVar: background tasks may inherit a turn ID without being a
# foreground inference for that turn.
current_llm_call_role: ContextVar[str] = ContextVar("lumina_llm_call_role", default="")
current_llm_call_origin: ContextVar[str] = ContextVar("lumina_llm_call_origin", default="")
current_llm_call_execution_id: ContextVar[str] = ContextVar(
    "lumina_llm_call_execution_id", default="",
)
current_llm_call_cycle_id: ContextVar[str] = ContextVar(
    "lumina_llm_call_cycle_id", default="",
)
current_llm_call_operation: ContextVar[str] = ContextVar(
    "lumina_llm_call_operation", default="",
)


def _provider_history_projection(history: Any) -> list[dict[str, str]]:
    """Keep persistence/audit metadata out of provider conversation messages."""
    if not isinstance(history, (list, tuple)):
        return []
    projected = []
    for item in history:
        if not isinstance(item, dict):
            continue
        role = str(item.get("role") or "")
        content = item.get("content")
        if role in {"user", "assistant", "system"} and isinstance(content, str):
            projected.append({"role": role, "content": content})
    return projected


def _llm_call_origin() -> str:
    """Return the first non-LLM-manager call site for provider provenance."""
    import inspect

    frame = inspect.currentframe()
    try:
        frame = frame.f_back if frame else None
        while frame:
            module = str(frame.f_globals.get("__name__", ""))
            if module and module != __name__ and not module.startswith("managers.llm_manager."):
                return f"{module}.{frame.f_code.co_name}"[:180]
            frame = frame.f_back
    finally:
        del frame
    return "unknown"


def _audit_llm_call_role(role: str):
    """Attach explicit foreground provenance to an interactive helper call."""
    def decorate(function):
        @wraps(function)
        def wrapped(self, *args, **kwargs):
            role_token = current_llm_call_role.set(role)
            origin_token = current_llm_call_origin.set(_llm_call_origin())
            try:
                return function(self, *args, **kwargs)
            finally:
                current_llm_call_origin.reset(origin_token)
                current_llm_call_role.reset(role_token)
        return wrapped
    return decorate


def _structured_response_format(kwargs: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Build an OpenAI-compatible structured response format when requested.

    LM Studio's current chat-completions API expects ``json_schema`` rather
    than the legacy ``json_object`` response format. Keep ``json_mode`` as a
    compatibility shorthand for a generic JSON object, while allowing callers
    that need a real contract to supply a named schema.
    """
    schema_spec = kwargs.get("json_schema")
    if isinstance(schema_spec, dict):
        if "schema" in schema_spec:
            schema = schema_spec.get("schema")
            name = str(schema_spec.get("name") or "structured_response")
            strict = bool(schema_spec.get("strict", True))
        else:
            schema = schema_spec
            name = "structured_response"
            strict = True
        if isinstance(schema, dict):
            return {
                "type": "json_schema",
                "json_schema": {"name": name, "strict": strict, "schema": schema},
            }
    if kwargs.get("json_mode"):
        return {
            "type": "json_schema",
            "json_schema": {
                "name": "json_object",
                "strict": False,
                "schema": {"type": "object"},
            },
        }
    return None


# ─────────────────────────────────────────────
#  Abstract base
# ─────────────────────────────────────────────
class BaseLLMProvider(ABC):
    def __init__(self, model: str, **kwargs):
        self.model = model
        self.extra = kwargs

    @abstractmethod
    def generate(self, prompt: str, system_prompt: Optional[str] = None, **kwargs) -> str:
        pass

    @abstractmethod
    def generate_stream(
        self, prompt: str, system_prompt: Optional[str] = None, **kwargs
    ) -> Iterator[str]:
        """Yield response tokens as they arrive."""
        pass

    def generate_with_history(
        self,
        prompt: str,
        history: List[Dict],
        system_prompt: Optional[str] = None,
        **kwargs
    ) -> str:
        """Build a full message list from history + current prompt and generate."""
        messages: List[Dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.extend(_provider_history_projection(history))
        messages.append({"role": "user", "content": prompt})
        return self._generate_messages(messages, **kwargs)

    def generate_with_history_stream(
        self,
        prompt: str,
        history: List[Dict],
        system_prompt: Optional[str] = None,
        **kwargs
    ) -> Iterator[str]:
        """Streaming version of generate_with_history.
        Auto-trims history to fit within the configured context window.
        """
        try:
            from managers.settings_manager import config as _cfg
            ctx_limit = max(getattr(_cfg, 'LLM_CTX', 4096), 512)
        except Exception:
            ctx_limit = 4096
        # Reserve the requested completion budget, not a fixed 800 tokens.
        # Otherwise a prompt can consume almost the whole window and LM Studio
        # may terminate with no visible answer when generation begins.
        try:
            output_reserve = max(800, int(kwargs.get("max_tokens", 600) or 600))
        except (TypeError, ValueError):
            output_reserve = 800
        output_reserve = min(output_reserve, max(256, ctx_limit - 256))
        chars_budget = int((ctx_limit - output_reserve) * 3.5)
        fixed_cost = (len(system_prompt) if system_prompt else 0) + len(prompt)
        trimmed = _provider_history_projection(history)
        while trimmed and (fixed_cost + sum(len(m.get("content","")) for m in trimmed)) > chars_budget:
            trimmed = trimmed[2:]
        if len(trimmed) < len(history):
            import logging as _l
            _l.getLogger(__name__).debug(
                f"Context guard: dropped {len(history)-len(trimmed)} msgs to fit {ctx_limit}-token window")
        messages: List[Dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.extend(trimmed)
        messages.append({"role": "user", "content": prompt})
        yield from self._generate_messages_stream(messages, **kwargs)

    @abstractmethod
    def _generate_messages(self, messages: List[Dict], **kwargs) -> str:
        """Send a pre-built messages list to the provider and return the reply."""
        pass

    @abstractmethod
    def _generate_messages_stream(self, messages: List[Dict], **kwargs) -> Iterator[str]:
        """Streaming version of _generate_messages."""
        pass

    @abstractmethod
    def is_available(self) -> bool:
        pass


# ─────────────────────────────────────────────
#  Providers
# ─────────────────────────────────────────────
class OllamaProvider(BaseLLMProvider):
    def __init__(self, model: str = "llama3", base_url: str = "http://localhost:11434", **kwargs):
        super().__init__(model, **kwargs)
        self.base_url = base_url.rstrip('/')

    def is_available(self) -> bool:
        try:
            return requests.get(f"{self.base_url}/api/tags", timeout=3).status_code == 200
        except Exception:
            return False

    def generate(self, prompt: str, system_prompt: Optional[str] = None, **kwargs) -> str:
        messages: List[Dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        return self._generate_messages(messages, **kwargs)

    def generate_stream(
        self, prompt: str, system_prompt: Optional[str] = None, **kwargs
    ) -> Iterator[str]:
        messages: List[Dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        yield from self._generate_messages_stream(messages, **kwargs)

    def _generate_messages(self, messages: List[Dict], **kwargs) -> str:
        try:
            r = requests.post(
                f"{self.base_url}/api/chat",
                json={
                    "model":    kwargs.get("model", self.model),
                    "messages": messages,
                    "stream":   False,
                    "options": {
                        "temperature": kwargs.get("temperature", 0.7),
                        # Agent is instructed to reply in max 2 sentences —
                        # 100 tokens is ample and avoids wasted generation time.
                        "num_predict": kwargs.get("max_tokens", 600)
                    }
                },
                timeout=90
            )
            if r.status_code == 200:
                return r.json()["message"]["content"]
            return f"Error: Ollama status {r.status_code}"
        except Exception as e:
            logger.error(f"Ollama error: {e}")
            return f"Error: {e}"

    def _generate_messages_stream(self, messages: List[Dict], **kwargs) -> Iterator[str]:
        """Stream tokens from Ollama's /api/chat endpoint."""
        try:
            with requests.post(
                f"{self.base_url}/api/chat",
                json={
                    "model":    kwargs.get("model", self.model),
                    "messages": messages,
                    "stream":   True,
                    "options": {
                        "temperature": kwargs.get("temperature", 0.7),
                        "num_predict": kwargs.get("max_tokens", 600)
                    }
                },
                stream=True,
                timeout=90
            ) as r:
                if r.status_code != 200:
                    yield f"Error: Ollama status {r.status_code}"
                    return
                # requests.iter_lines defaults to 512-byte reads. Short SSE
                # events from local model servers can then remain buffered
                # until generation is nearly complete, defeating token
                # streaming even though the provider flushes each event.
                for raw_line in r.iter_lines(chunk_size=1):
                    if not raw_line:
                        continue
                    try:
                        chunk = json.loads(raw_line)
                        token = chunk.get("message", {}).get("content", "")
                        if token:
                            yield token
                        if chunk.get("done"):
                            break
                    except json.JSONDecodeError:
                        continue
        except Exception as e:
            logger.error(f"Ollama stream error: {e}")
            yield f"Error: {e}"

    def generate_with_vision(
        self,
        prompt: str,
        image_base64: str,
        model: Optional[str] = None,
        system_prompt: Optional[str] = None,
        **kwargs
    ) -> Dict:
        """Generate response with vision model (e.g., llava)"""
        vision_model = model or "llava:latest"

        messages: List[Dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({
            "role": "user",
            "content": prompt,
            "images": [image_base64]
        })

        try:
            r = requests.post(
                f"{self.base_url}/api/chat",
                json={
                    "model": vision_model,
                    "messages": messages,
                    "stream": False,
                    "options": {
                        "temperature": kwargs.get("temperature", 0.7),
                        "num_predict": kwargs.get("max_tokens", 600)
                    }
                },
                timeout=120
            )
            if r.status_code == 200:
                return {"text": r.json()["message"]["content"], "model": vision_model, "success": True, "status_code": 200}
            return {"text": f"Error: Ollama status {r.status_code}", "success": False, "status_code": int(r.status_code)}
        except Exception as e:
            logger.error(f"Ollama vision error: {e}")
            return {"text": f"Error: {e}", "success": False}


class LMStudioProvider(BaseLLMProvider):
    def __init__(self, model: str = "local-model", base_url: str = "http://127.0.0.1:1234/v1", **kwargs):
        super().__init__(model, **kwargs)
        self.base_url = base_url.rstrip('/')
        self._background_stream_lock = threading.Lock()
        self._active_background_stream_response = None

    def cancel_active_background(self) -> bool:
        """Close a cancellable native background stream when chat takes priority."""
        with self._background_stream_lock:
            response = self._active_background_stream_response
        if response is None:
            return False
        try:
            response.close()
            return True
        except Exception:
            return False

    def is_available(self) -> bool:
        try:
            return requests.get(f"{self.base_url}/models", timeout=3).status_code == 200
        except Exception:
            return False

    def generate(self, prompt: str, system_prompt: Optional[str] = None, **kwargs) -> str:
        messages: List[Dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        return self._generate_messages(messages, **kwargs)

    def generate_stream(self, prompt: str, system_prompt: Optional[str] = None, **kwargs) -> Iterator[str]:
        messages: List[Dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        yield from self._generate_messages_stream(messages, **kwargs)

    @staticmethod
    def _native_chat_input(messages: List[Dict]) -> tuple[str, str]:
        """Convert role-tagged chat messages to LM Studio's native chat input.

        The native endpoint accepts one input string plus a separate system
        prompt. Preserve every non-system message's role and order when
        adapting the OpenAI-style message list used by Lumina.
        """
        system_parts: List[str] = []
        dialogue_parts: List[tuple[str, str]] = []
        for message in messages:
            if not isinstance(message, dict):
                continue
            role = str(message.get("role") or "user").strip().upper()
            content = message.get("content", "")
            if not isinstance(content, str):
                content = json.dumps(content, ensure_ascii=False, default=str)
            if not content.strip():
                continue
            if role == "SYSTEM":
                system_parts.append(content.strip())
            else:
                dialogue_parts.append((role, content.strip()))
        input_text = (
            dialogue_parts[0][1]
            if len(dialogue_parts) == 1
            else "\n\n".join(f"{role}:\n{content}" for role, content in dialogue_parts)
        )
        return "\n\n".join(system_parts), input_text

    def _native_chat_request(self, messages: List[Dict], **kwargs) -> requests.Response:
        native_base = self.base_url[:-3] if self.base_url.endswith("/v1") else self.base_url
        system_prompt, input_text = self._native_chat_input(messages)
        payload: Dict[str, Any] = {
            "model": kwargs.get("model", self.model),
            "input": input_text,
            "reasoning": "off",
            "max_output_tokens": kwargs.get("max_tokens", 600),
            "temperature": kwargs.get("temperature", 0.7),
            "stream": bool(kwargs.get("_stream_native_chat")),
            "store": False,
        }
        if system_prompt:
            payload["system_prompt"] = system_prompt
        return requests.post(
            f"{native_base}/api/v1/chat",
            json=payload,
            stream=bool(kwargs.get("_stream_native_chat")),
            timeout=_lmstudio_request_timeout(kwargs, 60.0),
        )

    @staticmethod
    def _iter_native_chat_stream(response: requests.Response, turn_id: str, message_count: int):
        """Yield native LM Studio message deltas without exposing reasoning."""
        emitted = 0
        event_name = ""
        data_lines: List[str] = []

        def process_event(name: str, raw_data: str) -> tuple[List[str], bool]:
            if not raw_data:
                return [], False
            try:
                event = json.loads(raw_data)
            except json.JSONDecodeError:
                return [], False
            event_type = str(event.get("type") or name or "")
            if event_type == "message.delta":
                content = str(event.get("content") or "")
                return ([content] if content else []), False
            if event_type == "error":
                detail = event.get("error")
                if isinstance(detail, dict):
                    detail = detail.get("message") or detail.get("type")
                return ([f"Error: LM Studio native chat: {detail or 'stream failed'}"]), True
            if event_type == "chat.end":
                result = event.get("result") if isinstance(event.get("result"), dict) else {}
                final_text = "".join(
                    str(item.get("content") or "")
                    for item in result.get("output", [])
                    if isinstance(item, dict) and item.get("type") == "message"
                )
                return ([final_text] if final_text else []), True
            return [], False

        try:
            for raw_line in response.iter_lines(chunk_size=1):
                if not raw_line:
                    if data_lines:
                        parts, done = process_event(event_name, "\n".join(data_lines))
                        for part in parts:
                            # chat.end repeats the aggregate response; emit it
                            # only when no message.delta was delivered.
                            if event_name == "chat.end" and emitted:
                                continue
                            emitted += len(part)
                            yield part
                        if done and event_name == "chat.end":
                            yield {"type": "finish", "reason": "stop"}
                            return
                    event_name, data_lines = "", []
                    continue
                line = raw_line.decode("utf-8") if isinstance(raw_line, bytes) else str(raw_line)
                if line.startswith("event:"):
                    event_name = line[6:].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[5:].lstrip())
            if data_lines:
                parts, done = process_event(event_name, "\n".join(data_lines))
                for part in parts:
                    if event_name == "chat.end" and emitted:
                        continue
                    emitted += len(part)
                    yield part
                if done and event_name == "chat.end":
                    yield {"type": "finish", "reason": "stop"}
            if emitted == 0:
                logger.warning(
                    "LMStudio native stream completed without visible content "
                    "(turn_id=%s, messages=%d)", turn_id, message_count,
                )
        finally:
            response.close()

    def _generate_messages(self, messages: List[Dict], **kwargs) -> str:
        try:
            # LM Studio's OpenAI-compatible `reasoning_format=none` controls
            # how reasoning is returned, but some reasoning-capable models
            # still spend the whole completion in the hidden channel. The
            # native API's `reasoning: off` disables that work for ordinary
            # conversational/recovery calls. Structured output remains on
            # Chat Completions because the native API has no response schema.
            if (
                kwargs.get("reasoning_format") == "none"
                and not _structured_response_format(kwargs)
            ):
                r = self._native_chat_request(messages, **kwargs)
                if r.status_code == 200:
                    try:
                        result = r.json()
                    finally:
                        r.close()
                    return "".join(
                        str(item.get("content") or "")
                        for item in result.get("output", [])
                        if isinstance(item, dict) and item.get("type") == "message"
                    )
                native_status = r.status_code
                r.close()
                if native_status not in {404, 405}:
                    return f"Error: LM Studio native chat status {native_status}"
            request_body = {
                "model":       kwargs.get("model", self.model),
                "messages":    messages,
                "temperature": kwargs.get("temperature", 0.7),
                "max_tokens":  kwargs.get("max_tokens", 600)
            }
            # Some reasoning-capable local models can stop after emitting only
            # a hidden reasoning channel. Structured background tasks need a
            # normal assistant content channel, so callers may opt out locally.
            if "reasoning_format" in kwargs:
                request_body["reasoning_format"] = kwargs["reasoning_format"]
            response_format = _structured_response_format(kwargs)
            if response_format:
                request_body["response_format"] = response_format
            r = requests.post(
                f"{self.base_url}/chat/completions",
                json=request_body,
                timeout=_lmstudio_request_timeout(kwargs, 60.0),
            )
            if r.status_code == 200:
                return r.json()["choices"][0]["message"]["content"]
            return f"Error: LM Studio status {r.status_code}"
        except Exception as e:
            logger.error(f"LMStudio error: {e}")
            return f"Error: {e}"

    def generate_background_messages(self, messages: List[Dict], **kwargs) -> str:
        """Use LM Studio's native API to disable hidden reasoning for short jobs.

        The OpenAI-compatible endpoint does not honor ``reasoning_format=none``
        for every reasoning model. LM Studio's native chat endpoint exposes an
        explicit ``reasoning: off`` control, which prevents short background
        tasks from exhausting their output budget before producing visible text.
        """
        return str(self.generate_background_result(messages, **kwargs).get("text") or "")

    def generate_background_result(self, messages: List[Dict], **kwargs) -> Dict[str, Any]:
        """Return native background text together with completion evidence.

        LM Studio's native response is a completed turn rather than a stream.
        Preserve its stop reason/token count when available, and conservatively
        classify a response that consumes the full requested output budget as
        truncated. This prevents autonomous cognitive actions from treating a
        length-capped fragment as a completed hypothesis.
        """
        cancel_event = kwargs.pop("_cancel_event", None)
        cancel_on_interactive_turn = bool(kwargs.pop("_cancel_on_interactive_turn", False))
        if cancel_on_interactive_turn and cancel_event is not None:
            return self._generate_cancellable_background_result(
                messages, cancel_event=cancel_event, **kwargs,
            )

        native_base = self.base_url[:-3] if self.base_url.endswith("/v1") else self.base_url
        system_parts = []
        input_messages = []
        for message in messages:
            if not isinstance(message, dict):
                continue
            role = str(message.get("role") or "user").strip().upper()
            content = message.get("content", "")
            if not isinstance(content, str):
                content = json.dumps(content, ensure_ascii=False, default=str)
            if content.strip():
                if role == "SYSTEM":
                    system_parts.append(content.strip())
                else:
                    input_messages.append((role, content.strip()))
        if len(input_messages) == 1:
            input_text = input_messages[0][1]
        else:
            input_text = "\n\n".join(
                f"{role}:\n{content}" for role, content in input_messages
            )
        payload = {
            "model": kwargs.get("model", self.model),
            "input": input_text,
            "reasoning": "off",
            "max_output_tokens": kwargs.get("max_tokens", 600),
            "temperature": kwargs.get("temperature", 0.7),
            "store": False,
        }
        if system_parts:
            payload["system_prompt"] = "\n\n".join(system_parts)
        response = requests.post(
            f"{native_base}/api/v1/chat",
            json=payload,
            timeout=_lmstudio_request_timeout(kwargs, 60.0),
        )
        if response.status_code != 200:
            raise RuntimeError(f"LM Studio native chat status {response.status_code}")
        result = response.json()
        text = "".join(
            str(item.get("content") or "")
            for item in result.get("output", [])
            if isinstance(item, dict) and item.get("type") == "message"
        )
        stats = result.get("stats") if isinstance(result.get("stats"), dict) else {}
        token_count = stats.get("total_output_tokens", stats.get("output_tokens"))
        try:
            token_count = int(token_count) if token_count is not None else None
        except (TypeError, ValueError):
            token_count = None
        max_output_tokens = int(payload["max_output_tokens"])
        stop_reason = str(
            result.get("stop_reason") or result.get("finish_reason")
            or stats.get("stop_reason") or stats.get("finish_reason") or ""
        ).strip().lower()
        truncated = stop_reason in {"length", "max_tokens", "max_output_tokens"}
        if token_count is not None and token_count >= max_output_tokens:
            truncated = True
            stop_reason = stop_reason or "output_token_limit_reached"
        return {
            "text": text,
            "status": "truncated" if truncated else ("ok" if text.strip() else "empty"),
            "reason": stop_reason if truncated else "",
            "completion_reason": stop_reason or "completed_response",
            "completion_verified": not truncated,
            "output_tokens": token_count,
            "max_output_tokens": max_output_tokens,
        }

    def _generate_cancellable_background_result(
        self,
        messages: List[Dict],
        *,
        cancel_event: threading.Event,
        **kwargs,
    ) -> Dict[str, Any]:
        """Stream advisory work so a foreground turn can close it promptly."""
        response = self._native_chat_request(
            messages, _stream_native_chat=True, **kwargs,
        )
        if response.status_code != 200:
            status = response.status_code
            response.close()
            return {
                "text": "",
                "status": "error",
                "reason": f"native_status_{status}",
                "provider_call_count": 1,
            }
        with self._background_stream_lock:
            self._active_background_stream_response = response
        chunks: List[str] = []
        finish_reason = ""
        try:
            if cancel_event.is_set():
                response.close()
            else:
                for part in self._iter_native_chat_stream(response, "", len(messages)):
                    if cancel_event.is_set():
                        break
                    if isinstance(part, str):
                        chunks.append(part)
                    elif isinstance(part, dict) and part.get("type") == "finish":
                        finish_reason = str(part.get("reason") or "")
        except Exception as exc:
            if not cancel_event.is_set():
                return {
                    "text": "",
                    "status": "error",
                    "reason": type(exc).__name__,
                    "provider_call_count": 1,
                }
        finally:
            with self._background_stream_lock:
                if self._active_background_stream_response is response:
                    self._active_background_stream_response = None
            response.close()
        if cancel_event.is_set():
            return {
                "text": "",
                "status": "cancelled",
                "reason": "interactive_turn_started",
                "provider_call_count": 1,
            }
        text = "".join(chunks)
        return {
            "text": text,
            "status": "ok" if text.strip() else "empty",
            "reason": "",
            "completion_reason": finish_reason or "unknown",
            "completion_verified": bool(finish_reason),
            "provider_call_count": 1,
        }

    def _generate_messages_stream(self, messages: List[Dict], **kwargs) -> Iterator[str]:
        try:
            if (
                kwargs.get("reasoning_format") == "none"
                and not _structured_response_format(kwargs)
            ):
                native_kwargs = dict(kwargs)
                native_kwargs["_stream_native_chat"] = True
                response = self._native_chat_request(messages, **native_kwargs)
                if response.status_code == 200:
                    yield from self._iter_native_chat_stream(
                        response,
                        str(kwargs.get("audit_turn_id") or ""),
                        len(messages),
                    )
                    return
                response.close()
                if response.status_code not in {404, 405}:
                    yield f"Error: LM Studio native chat status {response.status_code}"
                    return
            emitted = 0
            finish_reason = None
            request_body = {
                    "model":       kwargs.get("model", self.model),
                    "messages":    messages,
                    "temperature": kwargs.get("temperature", 0.7),
                    "max_tokens":  kwargs.get("max_tokens", 600),
                    "stream":      True,
                }
            if "reasoning_format" in kwargs:
                request_body["reasoning_format"] = kwargs["reasoning_format"]
            response_format = _structured_response_format(kwargs)
            if response_format:
                request_body["response_format"] = response_format
            with requests.post(
                f"{self.base_url}/chat/completions",
                json=request_body,
                stream=True,
                timeout=_lmstudio_request_timeout(kwargs, 60.0),
            ) as r:
                if r.status_code != 200:
                    yield f"Error: LM Studio status {r.status_code}"
                    return
                # Keep SSE deltas available as the server flushes them; the
                # requests default (512 bytes) delays short local-model events.
                for raw_line in r.iter_lines(chunk_size=1):
                    if not raw_line:
                        continue
                    line = raw_line.decode("utf-8") if isinstance(raw_line, bytes) else raw_line
                    if line.startswith("data: "):
                        line = line[6:]
                    if line.strip() == "[DONE]":
                        break
                    try:
                        chunk = json.loads(line)
                        choice = chunk["choices"][0]
                        finish_reason = choice.get("finish_reason") or finish_reason
                        delta = choice.get("delta", {})
                        reasoning = (
                            delta.get("reasoning_content")
                            or delta.get("reasoning")
                            or choice.get("reasoning_content")
                            or ""
                        )
                        if reasoning:
                            yield {"type": "reasoning", "text": reasoning}
                        token = delta.get("content", "")
                        if token:
                            emitted += len(token)
                            yield token
                        # Preserve provider completion metadata so the chat
                        # bridge can distinguish a clean stop from max_tokens.
                        if finish_reason:
                            yield {"type": "finish", "reason": finish_reason}
                    except (json.JSONDecodeError, KeyError):
                        continue
            if emitted == 0:
                logger.warning(
                    "LMStudio stream completed without visible content "
                    "(turn_id=%s, finish_reason=%s, messages=%d)",
                    str(kwargs.get("audit_turn_id") or ""),
                    finish_reason,
                    len(messages),
                )
        except Exception as e:
            logger.error(f"LMStudio stream error: {e}")
            yield f"Error: {e}"


    def generate_with_vision(
        self,
        prompt: str,
        image_base64: str,
        model: Optional[str] = None,
        system_prompt: Optional[str] = None,
        **kwargs
    ) -> Dict:
        """
        Send an image to a vision-capable model via LM Studio (OpenAI-compatible).

        Format: content array with text + image_url (data URI).
        Works with LLaVA, Qwen-VL, InternVL, Pixtral, and any OpenAI-vision-compatible
        model loaded in LM Studio.
        """
        vision_model = model or self.model
        messages: List[Dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({
            "role": "user",
            "content": [
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:image/jpeg;base64,{image_base64}",
                        "detail": "low",   # low = faster + cheaper; change to "high" for detail
                    }
                },
                {
                    "type": "text",
                    "text": prompt,
                }
            ]
        })
        try:
            r = requests.post(
                f"{self.base_url}/chat/completions",
                json={
                    "model":       vision_model,
                    "messages":    messages,
                    "temperature": kwargs.get("temperature", 0.5),
                    "max_tokens":  kwargs.get("max_tokens", 300),
                },
                timeout=_lmstudio_request_timeout(kwargs, 120.0),
            )
            if r.status_code == 200:
                text = r.json()["choices"][0]["message"]["content"]
                return {"text": text, "model": vision_model, "success": True, "status_code": 200}
            return {"text": f"Error: LM Studio status {r.status_code}", "success": False, "status_code": int(r.status_code)}
        except Exception as e:
            logger.error(f"LMStudio vision error: {e}")
            return {"text": f"Error: {e}", "success": False}


class OpenAIProvider(BaseLLMProvider):
    def __init__(self, model: str = "gpt-3.5-turbo", api_key: Optional[str] = None, **kwargs):
        super().__init__(model, **kwargs)
        self.api_key  = api_key
        self.base_url = "https://api.openai.com/v1"

    def is_available(self) -> bool:
        return bool(self.api_key)

    def generate(self, prompt: str, system_prompt: Optional[str] = None, **kwargs) -> str:
        messages: List[Dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        return self._generate_messages(messages, **kwargs)

    def generate_stream(self, prompt: str, system_prompt: Optional[str] = None, **kwargs) -> Iterator[str]:
        messages: List[Dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        yield from self._generate_messages_stream(messages, **kwargs)

    def _generate_messages(self, messages: List[Dict], **kwargs) -> str:
        if not self.api_key:
            return "Error: OpenAI API key not configured"
        try:
            r = requests.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={
                    "model":       self.model,
                    "messages":    messages,
                    "temperature": kwargs.get("temperature", 0.7),
                    "max_tokens":  kwargs.get("max_tokens", 600),
                    **({"response_format": _structured_response_format(kwargs)}
                       if _structured_response_format(kwargs) else {}),
                },
                timeout=60
            )
            if r.status_code == 200:
                return r.json()["choices"][0]["message"]["content"]
            return f"Error: OpenAI status {r.status_code}"
        except Exception as e:
            logger.error(f"OpenAI error: {e}")
            return f"Error: {e}"

    def _generate_messages_stream(self, messages: List[Dict], **kwargs) -> Iterator[str]:
        if not self.api_key:
            yield "Error: OpenAI API key not configured"
            return
        try:
            with requests.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={
                    "model":       self.model,
                    "messages":    messages,
                    "temperature": kwargs.get("temperature", 0.7),
                    "max_tokens":  kwargs.get("max_tokens", 600),
                    "stream":      True,
                    **({"response_format": _structured_response_format(kwargs)}
                       if _structured_response_format(kwargs) else {}),
                },
                stream=True,
                timeout=60
            ) as r:
                if r.status_code != 200:
                    yield f"Error: OpenAI status {r.status_code}"
                    return
                for raw_line in r.iter_lines(chunk_size=1):
                    if not raw_line:
                        continue
                    line = raw_line.decode("utf-8") if isinstance(raw_line, bytes) else raw_line
                    if line.startswith("data: "):
                        line = line[6:]
                    if line.strip() == "[DONE]":
                        break
                    try:
                        chunk = json.loads(line)
                        token = chunk["choices"][0].get("delta", {}).get("content", "")
                        if token:
                            yield token
                    except (json.JSONDecodeError, KeyError):
                        continue
        except Exception as e:
            logger.error(f"OpenAI stream error: {e}")
            yield f"Error: {e}"


# ─────────────────────────────────────────────
#  Manager wrapper
# ─────────────────────────────────────────────
class LLMManager:
    def __init__(self, provider: BaseLLMProvider, text_model: str = ""):
        self.provider    = provider
        # text_model: lighter model used for text-only turns.
        # Falls back to provider.model when empty.
        # Embedding models can be configured separately for FAISS/Cognee, but
        # must never receive conversational chat requests. Older settings
        # sometimes copied the embedding model into TEXT_MODEL, which makes
        # LM Studio appear to hang or return no assistant content.
        embedding_hint = (text_model or '').lower()
        if any(marker in embedding_hint for marker in ('embedding', 'embed-', 'nomic-embed')):
            logger.warning("TEXT_MODEL=%r looks like an embedding model; using the chat model instead.", text_model)
            self.text_model = provider.model
        else:
            self.text_model = text_model or provider.model
        self.history: List[Dict] = []
        # LM Studio/Ollama may serialize inference internally.  Keep shared
        # provider calls coordinated and give an interactive turn priority.
        self._provider_lock = threading.Lock()
        self._provider_idle = threading.Event()
        self._provider_idle.set()
        self._chat_active = threading.Event()
        self._chat_inactive = threading.Event()
        self._chat_inactive.set()
        self._background_cancel_lock = threading.Lock()
        self._active_background_cancel_event = None

        # Attach session manager for persistence + compression
        from managers.session_manager import get_session_manager
        self._session = get_session_manager()

    def begin_interactive_turn(self) -> None:
        """Reserve the LLM for a user turn, including prompt preparation."""
        self._chat_inactive.clear()
        self._chat_active.set()
        with self._background_cancel_lock:
            cancel_event = self._active_background_cancel_event
        if cancel_event is not None:
            cancel_event.set()
            cancel_background = getattr(self.provider, "cancel_active_background", None)
            if callable(cancel_background):
                cancel_background()
        try:
            from utils.shared_embedder import set_interactive_priority
            set_interactive_priority(True)
        except Exception:
            pass

    def end_interactive_turn(self) -> None:
        """Release the reservation after the complete user turn finishes."""
        self._chat_active.clear()
        self._chat_inactive.set()
        try:
            from utils.shared_embedder import set_interactive_priority
            set_interactive_priority(False)
        except Exception:
            pass

    def _acquire_provider(self, blocking: bool = True, timeout: float = -1) -> bool:
        if timeout < 0:
            acquired = self._provider_lock.acquire(blocking)
        else:
            acquired = self._provider_lock.acquire(blocking, timeout)
        if acquired:
            idle_signal = getattr(self, "_provider_idle", None)
            if idle_signal is not None:
                idle_signal.clear()
        return acquired

    def _release_provider(self) -> None:
        self._provider_lock.release()
        idle_signal = getattr(self, "_provider_idle", None)
        if idle_signal is None:
            return
        if self._provider_lock.locked():
            return
        idle_signal.set()
        # A waiter may win the lock between release() and set(). Do not leave
        # an idle signal asserted while another provider call owns it.
        if self._provider_lock.locked():
            idle_signal.clear()

    @contextmanager
    def _provider_guard(self):
        self._acquire_provider()
        try:
            yield
        finally:
            self._release_provider()

    def wait_for_background_idle(self, timeout: Optional[float] = None) -> bool:
        """Wait until neither an interactive turn nor a provider call owns LLM."""
        deadline = None if timeout is None else time.monotonic() + max(0.0, float(timeout))
        while True:
            if not self._chat_active.is_set() and self._provider_idle.is_set():
                if not self._chat_active.is_set() and not self._provider_lock.locked():
                    return True
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                return False
            if self._chat_active.is_set():
                wait_event = self._chat_inactive
            else:
                wait_event = self._provider_idle
            wait_event.wait(remaining)

    def _apply_interactive_provider_defaults(self, kwargs: Dict[str, Any]) -> None:
        """Carry LM Studio's reasoning preference into inference API calls.

        The LM Studio desktop toggle does not automatically configure requests
        sent to its OpenAI-compatible API. Background inference already opts out
        explicitly; visible chat and recovery must do the same so a reasoning-
        only completion does not trigger an avoidable second generation call.
        Explicit caller overrides remain authoritative.
        """
        if isinstance(self.provider, LMStudioProvider):
            kwargs.setdefault("reasoning_format", "none")

    def _trim_history(self):
        """
        Notify session manager of new exchange (triggers save + compress).
        No longer silently drops turns — session_manager compresses instead.
        The raw history is kept at MAX_RAW_TURNS by session_manager._compress().
        """
        self._session.on_exchange_complete(self.history)
        # Safety cap: if session manager hasn't trimmed yet, apply hard limit
        if len(self.history) > _HISTORY_MAX:
            self.history = self.history[-_HISTORY_MAX:]

    def _persist_completed_history(self) -> None:
        """Durably checkpoint a completed exchange when a session store exists."""
        session = getattr(self, "_session", None)
        persist = getattr(session, "on_exchange_complete", None)
        if callable(persist):
            persist(self.history)

    def record_exchange(self, prompt: str, response: str) -> None:
        """Record a locally resolved turn without invoking the provider."""
        self.history.extend([
            {"role": "user", "content": str(prompt or "")},
            {"role": "assistant", "content": str(response or "")},
        ])
        self._trim_history()

    def generate_bare(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        **kwargs,
    ) -> str:
        """Call the LLM directly — NO history read, NO history write.

        Used by PandoraBOX's internal cognitive tasks (dream cycles, learning cycles,
        emotional analysis, identity reflection) so they never pollute the user's
        visible chat history.  Temperature and max_tokens are fully forwarded.
        Default max_tokens=1000 (vs the 100-token robot-agent default).
        """
        return self.generate_bare_result(
            prompt, system_prompt=system_prompt, **kwargs
        )["text"]

    def generate_fast_round(
        self,
        prompt: str,
        system_prompt: str,
        model: str,
        timeout: float = 8.0,
        max_tokens: int = 160,
    ) -> Optional[str]:
        """Run a foreground fast-model pass without touching chat history.

        It yields immediately if another request owns the shared provider, so
        this optional pass can never queue ahead of the main response.
        """
        if not self._acquire_provider(blocking=False):
            return None
        try:
            result = self.provider.generate(
                prompt,
                system_prompt=system_prompt,
                model=str(model or self.text_model),
                max_tokens=max(64, min(int(max_tokens), 768)),
                temperature=0.1,
                timeout=max(1.0, min(float(timeout), 30.0)),
                reasoning_format="none",
            )
            return str(result or "").strip()
        finally:
            self._release_provider()

    def generate_bare_result(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        **kwargs,
    ) -> Dict[str, str]:
        """Run history-free inference and preserve its completion provenance.

        ``generate_bare`` historically represented both provider failures and
        deliberate contention skips as an empty string. Cognitive planners
        need that distinction so an occupied camera/chat model does not count
        as failed reasoning. ``provider_call_count`` counts provider adapter
        invocations made at this manager boundary, including fallback paths;
        retries internal to an adapter are outside this count.
        """
        allow_interactive_turn = bool(kwargs.pop("_allow_interactive_turn", False))
        background_idle_wait_seconds = kwargs.pop(
            "_background_idle_wait_seconds", 0.0,
        )
        try:
            background_idle_wait_seconds = max(
                0.0, min(30.0, float(background_idle_wait_seconds)),
            )
        except (TypeError, ValueError, OverflowError):
            background_idle_wait_seconds = 0.0
        cancel_on_interactive_turn = bool(kwargs.pop("_cancel_on_interactive_turn", False))
        allow_empty_stream_fallback = bool(kwargs.pop("_allow_empty_stream_fallback", True))
        stream_structured_output = bool(kwargs.pop("_stream_structured_output", False))
        retry_structured_on_length = bool(kwargs.pop("_retry_structured_on_length", True))
        audit_origin = str(kwargs.pop("_audit_origin", current_llm_call_origin.get()) or "")
        audit_execution_id = str(kwargs.pop(
            "_audit_execution_id", current_llm_call_execution_id.get(),
        ) or "")
        audit_cycle_id = str(kwargs.pop(
            "_audit_cycle_id", current_llm_call_cycle_id.get(),
        ) or "")
        audit_operation = str(kwargs.pop(
            "_audit_operation", current_llm_call_operation.get(),
        ) or "")
        provider_call_count = 0
        kwargs.setdefault("max_tokens", 1000)
        messages: List[Dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        # Internal cognitive work is history-free and may use the optional
        # lighter conversational model. Embedding models are rejected by the
        # constructor and fall back to the main chat model.
        kwargs.setdefault("model", self.text_model)
        # Reasoning-capable local models can spend a short autonomous call in
        # the hidden reasoning channel and return an empty final content field.
        # Background cognition needs a usable result, not hidden reasoning;
        # LM Studio supports this explicit opt-out and other providers ignore
        # the provider-specific kwarg in their existing adapters.
        kwargs.setdefault("reasoning_format", "none")
        if (
            background_idle_wait_seconds > 0.0
            and not allow_interactive_turn
            and not self.wait_for_background_idle(
                timeout=background_idle_wait_seconds,
            )
        ):
            reason = (
                "interactive turn active"
                if self._chat_active.is_set() else "provider busy"
            )
            logger.debug(
                "Deferring background LLM task after %.1fs idle wait (%s).",
                background_idle_wait_seconds, reason,
            )
            return {
                "text": "",
                "status": "deferred",
                "reason": reason,
                "provider_call_count": 0,
            }
        # Proactive cognition must never compete with an active user turn.
        # Skipping is preferable to delaying the chat or filling its model
        # queue with an obsolete background thought.
        if self._chat_active.is_set() and not allow_interactive_turn:
            logger.debug("Deferring background LLM task during an interactive turn.")
            return {
                "text": "",
                "status": "deferred",
                "reason": "interactive turn active",
                "provider_call_count": 0,
            }
        acquired = (
            self._acquire_provider(timeout=5.0)
            if allow_interactive_turn
            else self._acquire_provider(blocking=False)
        )
        if not acquired:
            logger.warning(
                "Interactive auxiliary LLM judgment timed out waiting for the provider."
                if allow_interactive_turn else
                "Deferring background LLM task while the provider is busy."
            )
            return {
                "text": "",
                "status": "deferred",
                "reason": "provider wait timed out" if allow_interactive_turn else "provider busy",
                "provider_call_count": 0,
            }
        role_token = current_llm_call_role.set(
            "foreground_auxiliary" if allow_interactive_turn else "background"
        )
        cancel_event = None
        if (
            cancel_on_interactive_turn
            and callable(getattr(self.provider, "cancel_active_background", None))
        ):
            cancel_event = threading.Event()
            with self._background_cancel_lock:
                self._active_background_cancel_event = cancel_event
        # Preserve explicit provenance supplied by a cognitive action across
        # asyncio.to_thread(); otherwise use the immediate application caller.
        inherited_origin = current_llm_call_origin.get()
        origin_token = current_llm_call_origin.set(
            audit_origin or inherited_origin or _llm_call_origin()
        )
        execution_token = current_llm_call_execution_id.set(audit_execution_id)
        cycle_token = current_llm_call_cycle_id.set(audit_cycle_id)
        operation_token = current_llm_call_operation.set(audit_operation)
        try:
            # Close the race where a user turn starts between the first marker
            # check and acquiring the provider lock.
            if self._chat_active.is_set() and not allow_interactive_turn:
                return {
                    "text": "",
                    "status": "deferred",
                    "reason": "interactive turn started",
                    "provider_call_count": 0,
                }
            structured_requested = bool(
                kwargs.get("json_mode") or isinstance(kwargs.get("json_schema"), dict)
            )
            background_result = getattr(
                self.provider, "generate_background_result", None,
            )
            completion = None
            connection_failure = None
            structured_stream = getattr(
                self.provider, "_generate_messages_stream", None,
            )
            if structured_requested and stream_structured_output and callable(structured_stream):
                def _collect_structured(stream_kwargs: Dict[str, Any]) -> tuple[str, str]:
                    chunks: List[str] = []
                    finish_reason = ""
                    for part in structured_stream(messages, **stream_kwargs):
                        if isinstance(part, str):
                            chunks.append(part)
                        elif isinstance(part, dict):
                            if part.get("type") == "content":
                                chunks.append(str(part.get("text") or ""))
                            elif part.get("type") == "finish":
                                finish_reason = str(part.get("reason") or "").casefold()
                    return "".join(chunks), finish_reason

                try:
                    provider_call_count += 1
                    text, finish_reason = _collect_structured(kwargs)
                    if (
                        retry_structured_on_length
                        and finish_reason in {"length", "max_tokens", "max_output_tokens"}
                    ):
                        retry_kwargs = dict(kwargs)
                        current_limit = max(64, int(kwargs.get("max_tokens", 1000)))
                        retry_limit = min(2048, current_limit * 2)
                        if retry_limit > current_limit:
                            retry_kwargs["max_tokens"] = retry_limit
                            provider_call_count += 1
                            retry_text, retry_reason = _collect_structured(retry_kwargs)
                            if retry_text.strip() or not text.strip():
                                text, finish_reason = retry_text, retry_reason
                    truncated = finish_reason in {"length", "max_tokens", "max_output_tokens"}
                    completion = {
                        "status": (
                            "truncated" if str(text).strip() and truncated
                            else "ok" if str(text).strip() else "empty"
                        ),
                        "reason": "output_token_limit_reached" if truncated else "",
                        "completion_reason": finish_reason or "unknown",
                        "completion_verified": bool(finish_reason) and not truncated,
                    }
                except Exception as stream_error:
                    logger.warning(
                        "Structured provider stream failed (%s)",
                        type(stream_error).__name__,
                    )
                    connection_failure = stream_error
                    text = ""
            # LM Studio's native /api/v1/chat endpoint does not accept the
            # OpenAI-compatible response_format contract. Route structured
            # requests through chat completions so the schema is enforceable.
            if completion is not None:
                pass
            elif callable(background_result) and not structured_requested:
                try:
                    provider_call_count += 1
                    background_kwargs = dict(kwargs)
                    if cancel_event is not None:
                        background_kwargs["_cancel_event"] = cancel_event
                        background_kwargs["_cancel_on_interactive_turn"] = True
                    completion = background_result(messages, **background_kwargs)
                    if not isinstance(completion, dict):
                        completion = {"text": str(completion or ""), "status": "unverified"}
                    text = completion.get("text", "") or ""
                except Exception as native_error:
                    if isinstance(native_error, (requests.exceptions.ConnectionError,
                                                  requests.exceptions.Timeout)):
                        connection_failure = native_error
                        logger.warning(
                            "LM Studio background transport failed (%s); "
                            "skipping same-host endpoint retries",
                            type(native_error).__name__,
                        )
                        text = ""
                    else:
                        logger.warning(
                            "LM Studio native background call unavailable (%s); "
                            "falling back to chat completions",
                            type(native_error).__name__,
                        )
                        provider_call_count += 1
                        text = self.provider._generate_messages(messages, **kwargs) or ""
            else:
                background_generate = getattr(
                    self.provider, "generate_background_messages", None,
                )
                if callable(background_generate) and not structured_requested:
                    try:
                        provider_call_count += 1
                        text = background_generate(messages, **kwargs) or ""
                    except Exception as native_error:
                        if isinstance(native_error, (requests.exceptions.ConnectionError,
                                                      requests.exceptions.Timeout)):
                            connection_failure = native_error
                            logger.warning(
                                "Provider background transport failed (%s); "
                                "skipping same-host endpoint retries",
                                type(native_error).__name__,
                            )
                            text = ""
                        else:
                            logger.warning(
                                "Provider native background call unavailable (%s); "
                                "falling back to chat completions",
                                type(native_error).__name__,
                            )
                            provider_call_count += 1
                            text = self.provider._generate_messages(messages, **kwargs) or ""
                else:
                    provider_call_count += 1
                    text = self.provider._generate_messages(messages, **kwargs) or ""
            if completion is not None and not str(text or "").strip():
                # Structured streams already include one bounded retry with
                # their finish reason. Re-running the generic empty-content
                # fallback here repeats the original request without that
                # provenance and can waste a third provider call after both
                # structured attempts hit the token limit.
                completion["text"] = str(text or "")
                completion["provider_call_count"] = provider_call_count
                return completion
            if connection_failure is not None:
                return {
                    "text": "",
                    "status": "error",
                    "reason": type(connection_failure).__name__,
                    "provider_call_count": provider_call_count,
                }
            if isinstance(completion, dict) and completion.get("status") == "cancelled":
                completion["provider_call_count"] = provider_call_count
                completion["text"] = ""
                return completion
            stripped = str(text).strip()
            if not stripped and allow_empty_stream_fallback:
                # A few local OpenAI-compatible servers/models return an empty
                # `message.content` on non-stream completions while the
                # streaming endpoint still supplies the assistant text. Retry
                # once via that same provider and keep only public content
                # tokens; hidden reasoning/finish metadata are never stored.
                stream = getattr(self.provider, "_generate_messages_stream", None)
                if callable(stream):
                    try:
                        provider_call_count += 1
                        chunks = []
                        for part in stream(messages, **kwargs):
                            if isinstance(part, str):
                                chunks.append(part)
                            elif isinstance(part, dict) and part.get("type") == "content":
                                chunks.append(str(part.get("text") or ""))
                        streamed = "".join(chunks)
                        streamed_stripped = streamed.strip()
                        if streamed_stripped and not streamed_stripped.lower().startswith("error:"):
                            logger.warning("Recovered empty background completion from provider content stream")
                            return {
                                "text": streamed, "status": "ok",
                                "reason": "stream_fallback",
                                "completion_reason": "unknown",
                                "completion_verified": False,
                                "provider_call_count": provider_call_count,
                            }
                        if streamed_stripped.lower().startswith("error:"):
                            return {
                                "text": streamed, "status": "error",
                                "reason": "provider stream error",
                                "provider_call_count": provider_call_count,
                            }
                    except Exception as stream_error:
                        logger.warning(
                            "Background provider stream fallback failed: %s",
                            type(stream_error).__name__,
                        )
            if not stripped:
                return {
                    "text": "",
                    "status": "empty",
                    "reason": "provider returned no assistant content",
                    "provider_call_count": provider_call_count,
                }
            if stripped.lower().startswith("error"):
                return {
                    "text": str(text),
                    "status": "error",
                    "reason": stripped[:160],
                    "provider_call_count": provider_call_count,
                }
            if completion is not None:
                completion["text"] = str(text)
                completion.setdefault("status", "ok")
                completion.setdefault("reason", "")
                completion["provider_call_count"] = provider_call_count
                return completion
            return {
                "text": str(text), "status": "ok", "reason": "",
                "completion_reason": "unknown",
                "completion_verified": False,
                "provider_call_count": provider_call_count,
            }
        except Exception as provider_error:
            logger.warning(
                "Background inference failed (%s)", type(provider_error).__name__,
            )
            return {
                "text": "",
                "status": "error",
                "reason": type(provider_error).__name__,
                "provider_call_count": provider_call_count,
            }
        finally:
            if cancel_event is not None:
                with self._background_cancel_lock:
                    if self._active_background_cancel_event is cancel_event:
                        self._active_background_cancel_event = None
            current_llm_call_operation.reset(operation_token)
            current_llm_call_cycle_id.reset(cycle_token)
            current_llm_call_execution_id.reset(execution_token)
            current_llm_call_origin.reset(origin_token)
            current_llm_call_role.reset(role_token)
            self._release_provider()

    @_audit_llm_call_role("foreground_auxiliary")
    def generate_interactive_analysis(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        **kwargs,
    ) -> str:
        """Run a bounded, history-free analysis inside the active user turn.

        Unlike ``generate_bare``, this path is intentionally allowed while the
        interactive marker is set. It acquires the same provider lock before
        the visible stream starts, so background work remains excluded and no
        two provider calls can overlap.
        """
        kwargs.setdefault("max_tokens", 480)
        kwargs.setdefault("temperature", 0.1)
        kwargs.setdefault("model", self.text_model)
        messages: List[Dict] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})
        with self._provider_guard():
            structured_requested = bool(
                kwargs.get("json_mode") or isinstance(kwargs.get("json_schema"), dict)
            )
            stream = getattr(self.provider, "_generate_messages_stream", None)

            def collect_visible(stream_kwargs: Dict[str, Any]) -> tuple[str, str]:
                chunks: List[str] = []
                finish_reason = ""
                for part in stream(messages, **stream_kwargs):
                    if isinstance(part, str):
                        chunks.append(part)
                    elif isinstance(part, dict):
                        if part.get("type") == "content":
                            chunks.append(str(part.get("text") or ""))
                        elif part.get("type") == "finish":
                            finish_reason = str(part.get("reason") or "").casefold()
                return "".join(chunks), finish_reason

            # Structured reviews need the provider's finish reason: the
            # non-stream endpoint returns only content, so a reasoning model
            # that exhausts max_tokens is indistinguishable from an empty
            # answer. Stream once, then retry only a length-capped response
            # with a larger but bounded output allowance.
            if structured_requested and callable(stream):
                text, finish_reason = collect_visible(kwargs)
                if finish_reason in {"length", "max_tokens", "max_output_tokens"}:
                    retry_kwargs = dict(kwargs)
                    current_limit = max(64, int(kwargs.get("max_tokens", 480)))
                    retry_kwargs["max_tokens"] = min(2048, current_limit * 2)
                    if retry_kwargs["max_tokens"] > current_limit:
                        retry_text, retry_reason = collect_visible(retry_kwargs)
                        if retry_text.strip() or not text.strip():
                            text = retry_text
                            finish_reason = retry_reason
                return text

            text = self.provider._generate_messages(messages, **kwargs)
            if str(text or "").strip():
                return str(text)

            # Some OpenAI-compatible local servers return HTTP 200 with an
            # empty message.content for this model, while their streaming
            # endpoint still emits the visible assistant text. Reuse the
            # same fallback as history-free background cognition, but keep
            # this path legal during the active interactive turn.
            if callable(stream):
                chunks: List[str] = []
                for part in stream(messages, **kwargs):
                    if isinstance(part, str):
                        chunks.append(part)
                    elif isinstance(part, dict) and part.get("type") == "content":
                        chunks.append(str(part.get("text") or ""))
                streamed = "".join(chunks)
                if streamed.strip() and not streamed.strip().lower().startswith("error:"):
                    return streamed
            return str(text or "")

    def recover_final_response(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        *,
        history_override: Optional[List[Dict]] = None,
        record_history: bool = True,
        protected_system_prompt_tail: str = "",
        budget_receipt_callback=None,
        **kwargs,
    ) -> str:
        """Regenerate a missing visible answer after an incomplete stream."""
        self._apply_interactive_provider_defaults(kwargs)
        kwargs.setdefault("max_tokens", 600)
        kwargs.setdefault("temperature", 0.45)
        kwargs.setdefault("model", self.text_model)
        prior_history = history_override if history_override is not None else self.history
        prior_history = [dict(item) for item in prior_history]
        if history_override is None and (
            len(prior_history) >= 2
            and prior_history[-2].get("role") == "user"
            and prior_history[-1].get("role") == "assistant"
        ):
            prior_history = prior_history[:-2]
        recovery_prompt = (
            prompt
            + "\n\nWrite the actual answer to the user now. Return only the "
              "user-facing answer. Do not output planning notes, self-correction, "
              "a final check, private reasoning, or think tags."
        )
        try:
            from managers.settings_manager import config as _cfg
            ctx_limit = max(512, int(getattr(_cfg, "LLM_CTX", 4096) or 4096))
        except Exception:
            ctx_limit = 4096
        from cognition.prompt_context_budget import fit_system_prompt_to_context
        system_prompt, _budget_receipt = fit_system_prompt_to_context(
            system_prompt or "",
            recovery_prompt,
            context_tokens=ctx_limit,
            output_tokens=int(kwargs.get("max_tokens", 600) or 600),
            protected_tail=protected_system_prompt_tail,
        )
        if protected_system_prompt_tail:
            _budget_receipt["protected_tail_content_retained"] = (
                system_prompt.endswith(protected_system_prompt_tail)
            )
        else:
            _budget_receipt["protected_tail_content_retained"] = True
        if callable(budget_receipt_callback):
            try:
                budget_receipt_callback(_budget_receipt)
            except Exception as exc:
                logger.debug("Recovery prompt budget receipt callback failed: %s", exc)
        try:
            output_reserve = min(
                max(800, int(kwargs.get("max_tokens", 600) or 600)),
                max(256, ctx_limit - 256),
            )
        except (TypeError, ValueError):
            output_reserve = min(800, max(256, ctx_limit - 256))
        history_budget = int((ctx_limit - output_reserve) * 3.5)
        while prior_history and (
            len(system_prompt) + len(recovery_prompt)
            + sum(len(str(item.get("content") or "")) for item in prior_history)
            > history_budget
        ):
            prior_history = prior_history[2:]
        with self._provider_guard():
            response = self.provider.generate_with_history(
                recovery_prompt, prior_history, system_prompt, **kwargs
            )
        if record_history and self.history and self.history[-1].get("role") == "assistant":
            self.history[-1]["content"] = response
        return response

    def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        use_vision_model: bool = False,
        **kwargs
    ) -> str:
        """Generate a full response (non-streaming).

        When use_vision_model=False (default) the lighter TEXT_MODEL is used.
        Pass use_vision_model=True for turns where LLaVA context is needed.
        """
        self._apply_interactive_provider_defaults(kwargs)
        model = self.provider.model if use_vision_model else self.text_model
        self._trim_history()
        with self._provider_guard():
            response = self.provider.generate_with_history(
                prompt, self.history, system_prompt, model=model, **kwargs
            )
        self.history.extend([
            {"role": "user",      "content": prompt},
            {"role": "assistant", "content": response},
        ])
        self._persist_completed_history()
        return response

    def generate_stream(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        use_vision_model: bool = False,
        *,
        history_override: Optional[List[Dict]] = None,
        record_history: bool = True,
        history_user_input: Optional[str] = None,
        **kwargs
    ) -> Iterator[str]:
        """Stream response tokens.  Accumulates them for history on completion.

        When use_vision_model=False the lighter TEXT_MODEL is used so plain
        text turns never wait for LLaVA's heavier inference stack.
        """
        self._apply_interactive_provider_defaults(kwargs)
        model = self.provider.model if use_vision_model else self.text_model
        if record_history:
            self._trim_history()
        conversation_history = (
            [dict(item) for item in history_override]
            if history_override is not None else self.history
        )
        accumulated = []
        owns_chat_marker = not self._chat_active.is_set()
        if owns_chat_marker:
            self._chat_inactive.clear()
            self._chat_active.set()
        lock_started = time.monotonic()
        self._acquire_provider()
        lock_wait = time.monotonic() - lock_started
        if lock_wait > 0.25:
            logger.info("Interactive stream waited %.0fms for an in-flight provider call", lock_wait * 1000)
        provider_stream_started = time.perf_counter()
        first_visible_chunk_logged = False
        role_token = current_llm_call_role.set("foreground_primary")
        origin_token = current_llm_call_origin.set(_llm_call_origin())
        try:
            for token in self.provider.generate_with_history_stream(
                prompt, conversation_history, system_prompt, model=model, **kwargs
            ):
                if isinstance(token, dict):
                    yield token
                    continue
                if token and not first_visible_chunk_logged:
                    first_visible_chunk_logged = True
                    logger.info(
                        "Interactive provider first content chunk: turn=%s provider=%s model=%s elapsed_ms=%d",
                        str(kwargs.get("audit_turn_id") or "unattributed"),
                        type(self.provider).__name__,
                        str(model),
                        round((time.perf_counter() - provider_stream_started) * 1000),
                    )
                accumulated.append(token)
                yield token
        finally:
            current_llm_call_origin.reset(origin_token)
            current_llm_call_role.reset(role_token)
            self._release_provider()
            if owns_chat_marker:
                self._chat_active.clear()
                self._chat_inactive.set()
        full_response = "".join(accumulated)
        # Native reasoning events are excluded above. Remove tagged private
        # channels from the persisted fallback as well.
        from cognition.stream_channels import strip_private_reasoning
        full_response = strip_private_reasoning(full_response)
        if record_history:
            self.history.extend([
                # The generation prompt may include private response contracts
                # appended by PersonaBridge. Persist the user's actual turn,
                # not those internal instructions, so later recall and session
                # summaries retain a faithful dialogue record.
                {
                    "role": "user",
                    "content": prompt if history_user_input is None else str(history_user_input),
                },
                {"role": "assistant", "content": full_response},
            ])
            self._persist_completed_history()

    def generate_with_vision(
        self,
        prompt: str,
        image_base64: str,
        model: Optional[str] = None,
        system_prompt: Optional[str] = None,
        **kwargs
    ) -> Dict:
        """Generate response with vision support (if provider supports it)."""
        if hasattr(self.provider, "generate_with_vision"):
            # Vision perception is a background task.  It must never queue
            # ahead of an interactive chat turn or hold the provider lock
            # while the UI is waiting for speech/text.
            if self._chat_active.is_set() or not self._acquire_provider(blocking=False):
                logger.debug("Skipping background vision call while the interactive chat is active.")
                return {"text": "", "success": False, "skipped": True}
            try:
                return self.provider.generate_with_vision(
                    prompt, image_base64, model, system_prompt, **kwargs
                )
            finally:
                self._release_provider()
        return {"text": "Vision not supported by current provider", "success": False}

    def is_available(self) -> bool:
        return self.provider.is_available()

    def clear_history(self):
        self.history.clear()


# ─────────────────────────────────────────────
#  Factory
# ─────────────────────────────────────────────
PROVIDER_MAP = {
    "ollama":   OllamaProvider,
    "lmstudio": LMStudioProvider,
    "openai":   OpenAIProvider,
    "codex":    CodexAppServerProvider,
}


def create_llm_manager(
    provider: Optional[str] = None,
    model: Optional[str] = None,
    **kwargs
) -> LLMManager:
    from managers.settings_manager import config
    provider   = provider or config.LLM_PROVIDER
    model      = model    or config.LLM_MODEL
    text_model = getattr(config, "TEXT_MODEL", "") or model

    if provider not in PROVIDER_MAP:
        raise ValueError(f"Unknown LLM provider: '{provider}'. Valid: {list(PROVIDER_MAP)}")

    provider_class = PROVIDER_MAP[provider]

    if provider in ("ollama", "lmstudio"):
        kwargs.setdefault("base_url", config.LLM_BASE_URL)
    elif provider == "openai":
        kwargs.setdefault("api_key", config.OPENAI_API_KEY)
    elif provider == "codex":
        kwargs.setdefault("executable", getattr(config, "CODEX_CLI_PATH", "codex"))

    instance = provider_class(model=model, **kwargs)
    manager = LLMManager(instance, text_model=text_model)
    logger.info(
        f"LLM manager created: {provider}/{model} "
        f"(effective text model: {manager.text_model})"
    )
    return manager


logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────
#  Abstract base
