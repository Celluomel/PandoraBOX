"""Bind response feedback to the exact text delivered for one chat turn."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Tuple


def canonical_visible_response(value: str) -> str:
    """Mirror the interface's visibleText cleanup before exact comparison."""
    text = re.sub(
        r"\\+\s*(</?(?:think|analysis)>)",
        r"\1",
        str(value or ""),
        flags=re.IGNORECASE,
    )
    text = re.sub(r"<think>[\s\S]*?(?:</think>|$)", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<analysis>[\s\S]*?(?:</analysis>|$)", "", text, flags=re.IGNORECASE)
    text = re.sub(r"</?(?:think|analysis)>", "", text, flags=re.IGNORECASE).strip()
    for split in range(max(1, len(text) // 2 - 2), min(len(text), (len(text) + 1) // 2 + 3)):
        if text[:split].strip() == text[split:].strip():
            text = text[:split].strip()
            break
    return text


def response_fingerprint(value: str) -> str:
    visible = canonical_visible_response(value)
    return hashlib.sha256(visible.encode("utf-8")).hexdigest()


@dataclass
class _Target:
    user_id: str
    turn_id: str
    fingerprint: str
    expires_at: float
    claimed: bool = False
    consumed: bool = False


class DeliveredResponseLedger:
    """Short-lived, process-local proof that feedback targets a delivered reply."""

    def __init__(
        self,
        *,
        ttl_seconds: int = 86400,
        max_entries: int = 2048,
        persistence_path: str | Path | None = None,
    ):
        self._ttl_seconds = max(60, int(ttl_seconds))
        self._max_entries = max(16, int(max_entries))
        self._targets: Dict[Tuple[str, str], _Target] = {}
        self._lock = threading.RLock()
        self._persistence_path = Path(persistence_path) if persistence_path else None
        self._load()

    def _load(self) -> None:
        path = self._persistence_path
        if path is None or not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            rows = data.get("targets", []) if isinstance(data, dict) else []
            now = time.time()
            for row in rows:
                if not isinstance(row, dict):
                    continue
                user_id = str(row.get("user_id") or "").strip()
                message_id = str(row.get("message_id") or "").strip()
                turn_id = str(row.get("turn_id") or "").strip()
                fingerprint = str(row.get("fingerprint") or "")
                expires_at = float(row.get("expires_at", 0))
                if (
                    user_id and message_id and turn_id
                    and re.fullmatch(r"[a-f0-9]{64}", fingerprint)
                    and expires_at > now
                ):
                    self._targets[(user_id, message_id)] = _Target(
                        user_id=user_id,
                        turn_id=turn_id,
                        fingerprint=fingerprint,
                        expires_at=expires_at,
                        # A process can crash after a cognitive side effect but
                        # before it persists the final consumed marker. Treat a
                        # persisted claim as consumed on recovery so the same
                        # user rating cannot be applied twice. This is fail-closed
                        # and may require a new rating for an interrupted turn.
                        consumed=bool(row.get("consumed", False) or row.get("claimed", False)),
                    )
            self._prune(now)
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            # A corrupt optional feedback ledger must not prevent Lumina startup.
            self._targets.clear()

    def _save(self) -> bool:
        path = self._persistence_path
        if path is None:
            return True
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": 1,
                "targets": [
                    {
                        "user_id": target.user_id,
                        "message_id": message_id,
                        "turn_id": target.turn_id,
                        "fingerprint": target.fingerprint,
                        "expires_at": target.expires_at,
                        "claimed": target.claimed,
                        "consumed": target.consumed,
                    }
                    for (user_id, message_id), target in self._targets.items()
                ],
            }
            temp_path = path.with_suffix(path.suffix + ".tmp")
            temp_path.write_text(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                encoding="utf-8",
            )
            os.replace(temp_path, path)
            return True
        except OSError:
            return False

    def _prune(self, now: float) -> None:
        expired = [key for key, target in self._targets.items() if target.expires_at <= now]
        for key in expired:
            self._targets.pop(key, None)
        while len(self._targets) > self._max_entries:
            self._targets.pop(next(iter(self._targets)))

    def register(self, message_id: str, user_id: str, turn_id: str, response: str) -> bool:
        message_id = str(message_id or "").strip()
        user_id = str(user_id or "").strip()
        turn_id = str(turn_id or "").strip()
        visible = canonical_visible_response(response)
        if not message_id or not user_id or not turn_id or not visible:
            return False
        key = (user_id, message_id)
        now = time.time()
        with self._lock:
            self._prune(now)
            if key in self._targets:
                return False
            self._targets[key] = _Target(
                user_id=user_id,
                turn_id=turn_id,
                fingerprint=response_fingerprint(visible),
                expires_at=now + self._ttl_seconds,
            )
            self._prune(now)
            if not self._save():
                self._targets.pop(key, None)
                return False
        return True

    def claim(self, message_id: str, user_id: str, response: str) -> tuple[bool, str, str]:
        key = (str(user_id or "").strip(), str(message_id or "").strip())
        now = time.time()
        with self._lock:
            self._prune(now)
            target = self._targets.get(key)
            if target is None:
                return False, "response_not_found_or_expired", ""
            if target.consumed:
                return False, "feedback_already_recorded", target.turn_id
            if target.claimed:
                return False, "feedback_in_progress", target.turn_id
            supplied = response_fingerprint(response)
            if not hmac.compare_digest(target.fingerprint, supplied):
                return False, "response_text_does_not_match_delivery", target.turn_id
            target.claimed = True
            if not self._save():
                target.claimed = False
                return False, "feedback_target_persistence_failed", target.turn_id
            return True, "claimed", target.turn_id

    def finish(self, message_id: str, user_id: str, *, consumed: bool) -> None:
        key = (str(user_id or "").strip(), str(message_id or "").strip())
        with self._lock:
            target = self._targets.get(key)
            if target is None:
                return
            target.claimed = False
            target.consumed = bool(consumed)
            if not self._save():
                # Keep the in-memory state fail-closed. On restart a previously
                # persisted claim is also interpreted as consumed.
                target.claimed = True

    def clear(self) -> None:
        with self._lock:
            self._targets.clear()
