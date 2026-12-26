"""Tamper-evident audit trail: hash-chained append-only log plus Merkle root."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional

from ..core import sha256_hex
from ..events import EventLog


def merkle_root(hashes: list[str]) -> str:
    """Compute a Merkle root over leaf hashes (odd node is promoted)."""
    if not hashes:
        return "0" * 64
    level = list(hashes)
    while len(level) > 1:
        nxt: list[str] = []
        for i in range(0, len(level), 2):
            left = level[i]
            right = level[i + 1] if i + 1 < len(level) else left
            nxt.append(sha256_hex(left + right))
        level = nxt
    return level[0]


def inclusion_proof(hashes: list[str], index: int) -> list[tuple[str, str]]:
    """Build a Merkle inclusion proof: list of (sibling_hash, side)."""
    if not hashes or index < 0 or index >= len(hashes):
        raise IndexError("index out of range")
    proof: list[tuple[str, str]] = []
    level = list(hashes)
    idx = index
    while len(level) > 1:
        if idx % 2 == 0:
            sibling = level[idx + 1] if idx + 1 < len(level) else level[idx]
            proof.append((sibling, "right"))
        else:
            proof.append((level[idx - 1], "left"))
        nxt: list[str] = []
        for i in range(0, len(level), 2):
            left = level[i]
            right = level[i + 1] if i + 1 < len(level) else left
            nxt.append(sha256_hex(left + right))
        level = nxt
        idx //= 2
    return proof


def verify_inclusion(leaf_hash: str, proof: list[tuple[str, str]], root: str) -> bool:
    cur = leaf_hash
    for sibling, side in proof:
        if side == "left":
            cur = sha256_hex(sibling + cur)
        else:
            cur = sha256_hex(cur + sibling)
    return cur == root


class AuditLog:
    """Wraps the hash-chained EventLog with a Merkle root over all records."""

    def __init__(self, path: str | Path) -> None:
        self._log = EventLog(path)

    def record(self, event_type: str, payload: dict[str, Any], *, tenant_id: Optional[str] = None,
               actor: Optional[str] = None) -> dict[str, Any]:
        return self._log.append(event_type, payload, tenant_id=tenant_id, actor=actor)

    def verify(self) -> tuple[bool, list[int]]:
        return self._log.verify()

    def merkle(self) -> str:
        return merkle_root([r["hash"] for r in self._log.read_all()])

    def entries(self, tenant_id: Optional[str] = None, limit: int = 200) -> list[dict[str, Any]]:
        out = [r for r in self._log.read_all()
               if tenant_id is None or r.get("tenant_id") == tenant_id]
        return out[-limit:]

    @property
    def length(self) -> int:
        return self._log.length


class SecretRedactingFilter(logging.Filter):
    """Remove secret values from every log record."""

    def __init__(self, secrets: Optional[list[str]] = None) -> None:
        super().__init__()
        self._secrets = [s for s in (secrets or []) if s]

    def add_secret(self, value: str) -> None:
        if value and value not in self._secrets:
            self._secrets.append(value)

    def redact(self, text: str) -> str:
        for secret in self._secrets:
            if secret and secret in text:
                text = text.replace(secret, "***REDACTED***")
        return text

    def filter(self, record: logging.LogRecord) -> bool:
        if self._secrets:
            try:
                msg = record.getMessage()
                record.msg = self.redact(msg)
                record.args = ()
            except Exception:  # noqa: BLE001 - never break logging
                pass
        return True
