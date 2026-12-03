"""
utils/shared_embedder.py

Two-tier embedding stack with a task router.

  - FAST tier (default): local all-MiniLM-L6-v2 via sentence-transformers.
    In-process, lowest latency (384-dim). Use for HOT PATHS that run every
    cycle: memory search / FAISS, attention relevance, insight anchors.

  - QUALITY tier: nomic-embed-text-v1.5 via an OpenAI-compatible
    /v1/embeddings endpoint (LM Studio). Higher semantic fidelity (768-dim).
    Use for BATCH / SEMANTIC-CRITICAL work where a few hundred ms of API
    latency is fine: dedup, pruning, relevance ranking, coherence scoring.

IMPORTANT (dimension safety): the two tiers produce DIFFERENT dimensions
(MiniLM 384 vs nomic 768). Never mix vectors from the two tiers inside a
single computation, and never query a FAISS index built with one tier using
the other. Each call site must pick ONE tier and stay consistent with it.

Usage:
    from utils.shared_embedder import get_embedder
    emb = get_embedder()                                   # FAST (MiniLM)
    emb = get_embedder(quality=True)                        # QUALITY (nomic)
    emb = get_embedder("text-embedding-nomic-embed-text-v1.5", quality=True)

Both tiers expose a sentence-transformers-compatible interface:
    .encode(text_or_list) -> np.ndarray          # str -> (dim,), list -> (N,dim)
    .get_sentence_embedding_dimension() -> int

The quality tier AUTO-FALLS-BACK to the fast tier if the API is unavailable,
so callers never break when LM Studio / the embed model is down.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict

logger = logging.getLogger(__name__)

# Singletons
_fast_instance = None
_fast_name = ""
_quality_instance = None
_quality_name = ""
_interactive_priority = threading.Event()
_quality_request_lock = threading.Lock()
_interactive_embedding_work = contextvars.ContextVar(
    "interactive_embedding_work", default=None,
)

# Defaults
DEFAULT_FAST_MODEL    = "all-MiniLM-L6-v2"
DEFAULT_QUALITY_MODEL = "text-embedding-nomic-embed-text-v1.5"
DEFAULT_BASE_URL      = "http://127.0.0.1:1234/v1"
QUALITY_REQUEST_TIMEOUT = 8
QUALITY_INTERACTIVE_REQUEST_TIMEOUT = 2.5
QUALITY_TRANSPORT_BACKOFF_SECONDS = 20
INTERACTIVE_EMBEDDING_CACHE_SIZE = 512


class QualityEndpointBackoff(RuntimeError):
    """The remote quality embedder recently failed at the transport layer."""


def set_interactive_priority(active: bool) -> None:
    """Tell background embedding work to yield to the visible chat turn."""
    if active:
        _interactive_priority.set()
    else:
        _interactive_priority.clear()


def interactive_priority_active() -> bool:
    """Whether foreground chat currently owns shared model resources."""
    return _interactive_priority.is_set()


def observe_interactive_embedding_work():
    """Collect privacy-safe cache/transport counts for one semantic route call."""
    from contextlib import contextmanager

    @contextmanager
    def _scope():
        stats = {
            "cache_hit_inputs": 0,
            "cache_miss_inputs": 0,
            "endpoint_requests": 0,
            "endpoint_inputs": 0,
        }
        token = _interactive_embedding_work.set(stats)
        try:
            yield stats
        finally:
            _interactive_embedding_work.reset(token)

    return _scope()


def _base_url_from_config():
    """Resolve the embeddings API base URL from config, with a safe default."""
    try:
        from managers.settings_manager import config
        for attr in ("EMBED_API_BASE_URL", "LLM_BASE_URL"):
            v = getattr(config, attr, "")
            if v:
                return str(v)
    except Exception:
        pass
    return DEFAULT_BASE_URL


def _quality_model_from_config():
    """Resolve the quality embedding model name from config, with a default."""
    try:
        from managers.settings_manager import config
        for attr in ("QUALITY_EMBED_MODEL", "MEMORY_COGNEE_EMBED_MODEL"):
            v = getattr(config, attr, "")
            if v and "embed" in str(v).lower():
                return str(v)
    except Exception:
        pass
    return DEFAULT_QUALITY_MODEL


def is_calibrated_quality_space(space_id):
    """Whether an embedding result came from the specifically calibrated model.

    Similarity thresholds in consumers are calibrated against Nomic v1.5.
    A transparent FAST-tier fallback is dimension-safe but is not guaranteed
    to preserve those cosine distributions, so callers must not reuse those
    thresholds for it.
    """
    return str(space_id or "").endswith(":" + DEFAULT_QUALITY_MODEL)


class APIEmbedder:
    """Embedder backed by an OpenAI-compatible /v1/embeddings endpoint.

    sentence-transformers-compatible surface (.encode, .get_sentence_embedding_dimension).
    Falls back to the FAST tier on any API failure so callers never crash.
    """

    def __init__(self, model_name, base_url, timeout=QUALITY_REQUEST_TIMEOUT):
        self.model_name = model_name
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout
        self._dim = None
        self._transport_backoff_until = 0.0
        self._transport_backoff_lock = threading.Lock()
        self._interactive_cache_lock = threading.Lock()
        self._interactive_embedding_cache = OrderedDict()

    @property
    def embedding_space_id(self):
        return f"api:{self.base_url}:{self.model_name}"

    def _post(self, texts, *, timeout=None):
        body = json.dumps({"model": self.model_name, "input": list(texts)}).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + "/embeddings",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        request_timeout = self.timeout if timeout is None else min(
            float(self.timeout), max(0.1, float(timeout)),
        )
        with urllib.request.urlopen(req, timeout=request_timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def _encode_list(self, texts, batch_size=32):
        import numpy as np
        texts = [str(t) for t in texts]
        if _interactive_priority.is_set():
            raise RuntimeError("quality embeddings deferred during interactive turn")
        with self._transport_backoff_lock:
            if time.monotonic() < self._transport_backoff_until:
                raise QualityEndpointBackoff("quality embedding endpoint transport backoff")
        # Do not let several background modules queue independent requests in
        # LM Studio. A caller that loses this non-blocking race falls back to
        # the local FAST tier instead of making the visible chat wait.
        if not _quality_request_lock.acquire(blocking=False):
            raise RuntimeError("quality embedding request already in progress")
        try:
            out = []
            for i in range(0, len(texts), batch_size):
                if _interactive_priority.is_set():
                    raise RuntimeError("quality embeddings deferred during interactive turn")
                chunk = texts[i:i + batch_size]
                d = self._post(chunk)
                reported_model = d.get("model")
                if reported_model and reported_model != self.model_name:
                    raise RuntimeError(
                        "embedding endpoint returned a different model: "
                        f"requested={self.model_name!r}, reported={reported_model!r}"
                    )
                data = sorted(d.get("data", []), key=lambda x: x.get("index", 0))
                if len(data) != len(chunk) or [item.get("index") for item in data] != list(range(len(chunk))):
                    raise ValueError("embedding endpoint returned missing or duplicate vector indices")
                for item in data:
                    vector = np.asarray(item["embedding"], dtype="float32")
                    if vector.ndim != 1 or not vector.size or not np.isfinite(vector).all():
                        raise ValueError("embedding endpoint returned an invalid vector")
                    if out and vector.shape != np.asarray(out[0]).shape:
                        raise ValueError("embedding endpoint changed vector dimension within a batch")
                    out.append(vector)
            result = np.stack(out).astype("float32", copy=False)
            with self._transport_backoff_lock:
                self._transport_backoff_until = 0.0
            return result
        except Exception as exc:
            if self._is_transient_transport_error(exc):
                with self._transport_backoff_lock:
                    self._transport_backoff_until = (
                        time.monotonic() + QUALITY_TRANSPORT_BACKOFF_SECONDS
                    )
            raise
        finally:
            _quality_request_lock.release()

    @staticmethod
    def _is_transient_transport_error(exc):
        if isinstance(exc, urllib.error.HTTPError):
            return exc.code == 429 or exc.code >= 500
        return isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError))

    def encode(self, texts, **kw):
        vectors, _space_id = self.encode_with_metadata(texts, **kw)
        return vectors

    def encode_with_metadata(self, texts, **kw):
        """Encode and return the actual vector-space identity used.

        QUALITY requests may fall back to local FAST embeddings. Returning the
        actual space with the vector lets semantic caches avoid mixing the two
        models even when callers keep the same configured QUALITY model.
        """
        single = isinstance(texts, str)
        if _interactive_priority.is_set():
            raise RuntimeError("quality embeddings deferred during interactive turn")
        try:
            mat = self._encode_list([texts] if single else list(texts))
            result = mat[0] if single else mat
            return result, f"api:{self.base_url}:{self.model_name}"
        except Exception as e:
            if "deferred" in str(e):
                raise
            if isinstance(e, QualityEndpointBackoff):
                logger.debug("[embedder] QUALITY tier in transport backoff; using FAST tier")
            elif "already in progress" in str(e):
                logger.debug("[embedder] QUALITY tier yielded to interactive work: %s", e)
            else:
                logger.warning(
                    "[embedder] QUALITY tier API failed (%s); "
                    "falling back to FAST tier for this call" % e
                )
            fast = _get_fast_embedder()
            if fast is None:
                raise
            result = fast.encode(texts, **kw)
            fast_name = getattr(fast, "model_name_or_path", DEFAULT_FAST_MODEL)
            return result, f"sentence-transformers:{fast_name}"

    def encode_strict_with_metadata(self, texts, *, batch_size=32):
        """Encode only in this API model's vector space; never substitute FAST.

        Persistent vector indexes must not accept a transparent per-call model
        fallback: equal dimensions do not make embedding spaces interchangeable.
        """
        single = isinstance(texts, str)
        values = [texts] if single else list(texts)
        values = [str(value) for value in values]
        if _interactive_priority.is_set():
            return self.encode_interactive_with_metadata(
                values[0] if single else values,
            )
        matrix = self._encode_list(values, batch_size=max(1, int(batch_size)))
        result = matrix[0] if single else matrix
        return result, self.embedding_space_id

    def encode_interactive_with_metadata(self, texts, *, lock_timeout: float = 0.75):
        """Run an explicitly requested, bounded foreground QUALITY embedding.

        Background callers yield while an interactive turn is active. A small
        number of semantic routers may request this prioritized path; it still
        shares the endpoint lock and fails quickly if another quality request
        owns LM Studio. It never silently substitutes the FAST vector space.
        """
        import numpy as np

        single = isinstance(texts, str)
        values = [texts] if single else list(texts)
        values = [str(value) for value in values]
        cache_keys = [
            hashlib.sha256(
                (self.embedding_space_id + "\0" + value).encode("utf-8")
            ).hexdigest()
            for value in values
        ]

        def cached_rows(keys):
            with self._interactive_cache_lock:
                rows = []
                for key in keys:
                    vector = self._interactive_embedding_cache.get(key)
                    if vector is None:
                        return None
                    self._interactive_embedding_cache.move_to_end(key)
                    rows.append(vector.copy())
                return rows

        rows = cached_rows(cache_keys)
        if rows is not None:
            stats = _interactive_embedding_work.get()
            if isinstance(stats, dict):
                stats["cache_hit_inputs"] += len(cache_keys)
            matrix = np.stack(rows).astype("float32", copy=False)
            return (matrix[0] if single else matrix), self.embedding_space_id

        unique_missing = {}
        with self._interactive_cache_lock:
            for key, value in zip(cache_keys, values):
                if key not in self._interactive_embedding_cache:
                    unique_missing.setdefault(key, value)
        stats = _interactive_embedding_work.get()
        if isinstance(stats, dict):
            cached_input_count = sum(
                1 for key in cache_keys
                if key not in unique_missing
            )
            stats["cache_hit_inputs"] += cached_input_count
            stats["cache_miss_inputs"] += len(unique_missing)
        with self._transport_backoff_lock:
            if time.monotonic() < self._transport_backoff_until:
                raise QualityEndpointBackoff("quality embedding endpoint transport backoff")
        acquired = _quality_request_lock.acquire(timeout=max(0.0, float(lock_timeout)))
        if not acquired:
            raise RuntimeError("quality embedding endpoint busy during interactive turn")
        try:
            vectors_by_key = {}
            with self._interactive_cache_lock:
                for key in set(cache_keys):
                    vector = self._interactive_embedding_cache.get(key)
                    if vector is not None:
                        self._interactive_embedding_cache.move_to_end(key)
                        vectors_by_key[key] = vector.copy()
            request_keys = [key for key in unique_missing if key not in vectors_by_key]
            request_texts = [unique_missing[key] for key in request_keys]
            vectors = []
            for offset in range(0, len(request_texts), 32):
                chunk = request_texts[offset:offset + 32]
                stats = _interactive_embedding_work.get()
                if isinstance(stats, dict):
                    stats["endpoint_requests"] += 1
                    stats["endpoint_inputs"] += len(chunk)
                payload = self._post(
                    chunk, timeout=QUALITY_INTERACTIVE_REQUEST_TIMEOUT,
                )
                reported_model = payload.get("model")
                if reported_model and reported_model != self.model_name:
                    raise RuntimeError(
                        "embedding endpoint returned a different model: "
                        f"requested={self.model_name!r}, reported={reported_model!r}"
                    )
                rows = sorted(payload.get("data", []), key=lambda row: row.get("index", 0))
                if len(rows) != len(chunk) or [row.get("index") for row in rows] != list(range(len(chunk))):
                    raise ValueError("embedding endpoint returned missing or duplicate vector indices")
                for row in rows:
                    vector = np.asarray(row.get("embedding"), dtype="float32")
                    if vector.ndim != 1 or not vector.size or not np.isfinite(vector).all():
                        raise ValueError("embedding endpoint returned an invalid vector")
                    if vectors and vector.shape != vectors[0].shape:
                        raise ValueError("embedding endpoint changed vector dimension within a batch")
                    vectors.append(vector)

            if request_keys:
                requested_matrix = np.asarray(vectors, dtype="float32")
                if requested_matrix.ndim != 2 or requested_matrix.shape[0] != len(request_keys):
                    raise ValueError("embedding endpoint returned an invalid matrix")
                vectors_by_key.update(zip(request_keys, requested_matrix))
                with self._interactive_cache_lock:
                    for key in request_keys:
                        self._interactive_embedding_cache[key] = vectors_by_key[key].copy()
                        self._interactive_embedding_cache.move_to_end(key)
                    while len(self._interactive_embedding_cache) > INTERACTIVE_EMBEDDING_CACHE_SIZE:
                        self._interactive_embedding_cache.popitem(last=False)
            if values and any(key not in vectors_by_key for key in set(cache_keys)):
                raise ValueError("embedding endpoint returned an invalid matrix")

            ordered_rows = [vectors_by_key[key] for key in cache_keys]
            matrix = np.stack(ordered_rows).astype("float32", copy=False)
            with self._transport_backoff_lock:
                self._transport_backoff_until = 0.0
            if single:
                return matrix[0], self.embedding_space_id
            return matrix, self.embedding_space_id
        except Exception as exc:
            if self._is_transient_transport_error(exc):
                with self._transport_backoff_lock:
                    self._transport_backoff_until = (
                        time.monotonic() + QUALITY_TRANSPORT_BACKOFF_SECONDS
                    )
            raise
        finally:
            _quality_request_lock.release()

    def get_sentence_embedding_dimension(self):
        if _interactive_priority.is_set():
            raise RuntimeError("quality embedding dimension deferred during interactive turn")
        if self._dim is None:
            v, _space_id = self.encode_strict_with_metadata(
                ["dimension calibration probe"],
            )
            self._dim = int(v.shape[-1] if v.ndim > 1 else len(v))
        return self._dim


def _get_fast_embedder(model_name=DEFAULT_FAST_MODEL):
    """Return (creating on first use) the shared local SentenceTransformer."""
    global _fast_instance, _fast_name
    if _fast_instance is not None and _fast_name == model_name:
        return _fast_instance
    try:
        from sentence_transformers import SentenceTransformer
        try:
            _fast_instance = SentenceTransformer(model_name, local_files_only=True)
            logger.info("[embedder] FAST tier loaded from cache: %s" % model_name)
        except Exception:
            _fast_instance = SentenceTransformer(model_name)
            logger.info("[embedder] FAST tier downloaded: %s" % model_name)
        _fast_name = model_name
        return _fast_instance
    except ImportError:
        logger.warning(
            "[embedder] sentence-transformers not installed - FAST tier unavailable. "
            "Install: pip install sentence-transformers"
        )
        return None
    except Exception as e:
        logger.error("[embedder] FAST tier init failed: %s" % e)
        return None


def get_embedder(model_name=DEFAULT_FAST_MODEL, quality=False):
    """Return the appropriate embedder for the requested tier.

    quality=False (default) -> FAST tier (local MiniLM), lowest latency.
    quality=True            -> QUALITY tier (nomic via LM Studio API); if the
                               API cannot be reached it transparently falls back
                               to the FAST tier, so callers never break.

    Backward compatible: get_embedder("some-model") still returns a local
    SentenceTransformer for that model (FAST tier).
    """
    global _quality_instance, _quality_name

    if quality:
        if model_name and "embed" in model_name.lower():
            qmodel = model_name
        else:
            qmodel = _quality_model_from_config()
        if _quality_instance is not None and _quality_name == qmodel:
            return _quality_instance
        try:
            _quality_instance = APIEmbedder(qmodel, _base_url_from_config())
            _quality_name = qmodel
            logger.info("[embedder] QUALITY tier ready: %s" % qmodel)
            return _quality_instance
        except Exception as e:
            logger.warning("[embedder] QUALITY tier init failed (%s); using FAST tier" % e)

    return _get_fast_embedder(model_name)


def get_fast_embedder(model_name=DEFAULT_FAST_MODEL):
    return _get_fast_embedder(model_name)


def get_quality_embedder(model_name=""):
    return get_embedder(model_name, quality=True)
