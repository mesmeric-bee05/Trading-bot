"""In-process event bus and append-only, hash-chained event log.

The event bus gives deterministic ordering in one process. The event log gives
replay and tamper evidence: each line contains the SHA-256 of the previous
line plus its own canonical payload.
"""

from __future__ import annotations

import json
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from .core import canonical_json, ensure_utc, sha256_hex, utcnow

GENESIS_HASH = "0" * 64


@dataclass(frozen=True)
class Event:
    topic: str
    payload: dict[str, Any]
    ts: datetime = field(default_factory=utcnow)
    event_id: Optional[str] = None
    tenant_id: Optional[str] = None
    correlation_id: Optional[str] = None

    def __post_init__(self) -> None:
        ensure_utc(self.ts)


class EventBus:
    """Synchronous publish/subscribe bus. A handler error never stops other handlers."""

    def __init__(self) -> None:
        self._subs: dict[str, list[Callable[[Event], None]]] = defaultdict(list)
        self._lock = threading.RLock()
        self._errors: list[tuple[str, str]] = []

    def subscribe(self, topic: str, handler: Callable[[Event], None]) -> None:
        with self._lock:
            self._subs[topic].append(handler)

    def subscribe_prefix(self, prefix: str, handler: Callable[[Event], None]) -> None:
        with self._lock:
            self._subs[prefix + "*"].append(handler)

    def publish(self, event: Event) -> None:
        with self._lock:
            handlers = list(self._subs.get(event.topic, []))
            for key, hs in self._subs.items():
                if key.endswith("*") and event.topic.startswith(key[:-1]):
                    handlers.extend(hs)
        for handler in handlers:
            try:
                handler(event)
            except Exception as exc:  # noqa: BLE001 - isolate handler failure
                self._errors.append((event.topic, repr(exc)))

    @property
    def errors(self) -> list[tuple[str, str]]:
        return list(self._errors)


class EventLog:
    """Append-only JSONL log with a SHA-256 hash chain."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._seq = 0
        self._last_hash = GENESIS_HASH
        self._load_tail()

    def _load_tail(self) -> None:
        if not self.path.exists():
            return
        last = None
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    last = line
        if last is not None:
            record = json.loads(last)
            self._seq = int(record["seq"])
            self._last_hash = record["hash"]

    def append(self, event_type: str, payload: dict[str, Any], *, tenant_id: str | None = None,
               actor: str | None = None) -> dict[str, Any]:
        with self._lock:
            seq = self._seq + 1
            body = {
                "seq": seq,
                "ts": utcnow().isoformat(),
                "event_type": event_type,
                "tenant_id": tenant_id,
                "actor": actor,
                "payload": payload,
                "prev_hash": self._last_hash,
            }
            digest = sha256_hex(canonical_json(body))
            record = {**body, "hash": digest}
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(canonical_json(record) + "\n")
                fh.flush()
            self._seq = seq
            self._last_hash = digest
            return record

    def read_all(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        out = []
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
        return out

    def verify(self) -> tuple[bool, list[int]]:
        """Check the whole chain. Returns (ok, bad_sequence_numbers)."""
        records = self.read_all()
        bad: list[int] = []
        prev = GENESIS_HASH
        expected_seq = 1
        for rec in records:
            body = {k: rec[k] for k in ("seq", "ts", "event_type", "tenant_id", "actor",
                                        "payload", "prev_hash")}
            ok = (
                rec.get("prev_hash") == prev
                and rec.get("hash") == sha256_hex(canonical_json(body))
                and rec.get("seq") == expected_seq
            )
            if not ok:
                bad.append(int(rec.get("seq", -1)))
            prev = rec.get("hash", "")
            expected_seq = int(rec.get("seq", expected_seq)) + 1
        return (len(bad) == 0), bad

    @property
    def head_hash(self) -> str:
        return self._last_hash

    @property
    def length(self) -> int:
        return self._seq
