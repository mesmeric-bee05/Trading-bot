"""Envelope encryption for exchange credentials: AES-256-GCM with per-tenant keys.

- Master key comes from the environment (BREEZY_MASTER_KEY), never from code.
- Per-tenant key = HKDF-SHA256(master, tenant_id). One tenant cannot decrypt
  another tenant's ciphertext, and the tenant id is bound as AAD.
"""

from __future__ import annotations

import base64
import os
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from ..core import sha256_hex

NONCE_BYTES = 12


class SecretBoxError(RuntimeError):
    pass


class SecretBox:
    def __init__(self, master_key: str) -> None:
        if not master_key or len(master_key) < 16:
            raise ValueError(
                "BREEZY_MASTER_KEY is missing or too short (need at least 16 characters). "
                "Generate one with: python -c \"import secrets; print(secrets.token_urlsafe(48))\""
            )
        # Hash the master secret to a uniform 32-byte key.
        self._master = bytes.fromhex(sha256_hex(master_key))

    def _tenant_key(self, tenant_id: str) -> bytes:
        if not tenant_id:
            raise ValueError("tenant_id is required")
        hkdf = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"breezy-tenant-v1",
                    info=tenant_id.encode("utf-8"))
        return hkdf.derive(self._master)

    def encrypt(self, plaintext: str, tenant_id: str) -> str:
        nonce = os.urandom(NONCE_BYTES)
        aes = AESGCM(self._tenant_key(tenant_id))
        ct = aes.encrypt(nonce, plaintext.encode("utf-8"), tenant_id.encode("utf-8"))
        return base64.b64encode(nonce + ct).decode("ascii")

    def decrypt(self, token: str, tenant_id: str) -> str:
        try:
            raw = base64.b64decode(token.encode("ascii"), validate=True)
            nonce, ct = raw[:NONCE_BYTES], raw[NONCE_BYTES:]
            aes = AESGCM(self._tenant_key(tenant_id))
            return aes.decrypt(nonce, ct, tenant_id.encode("utf-8")).decode("utf-8")
        except (InvalidTag, ValueError) as exc:
            raise SecretBoxError("decryption failed: wrong tenant/key or corrupted data") from exc


@dataclass(frozen=True)
class SealedCredential:
    """Only the sealed form is stored. The plaintext secret is never logged."""

    tenant_id: str
    venue: str
    api_key_sealed: str
    api_secret_sealed: str
    permissions: tuple[str, ...]

    def __repr__(self) -> str:
        return (f"SealedCredential(tenant_id={self.tenant_id!r}, venue={self.venue!r}, "
                f"api_key='***', api_secret='***', permissions={self.permissions!r})")


def mask_secret(value: str, keep_prefix: int = 4) -> str:
    if not value:
        return "***"
    if len(value) <= keep_prefix:
        return "***"
    return value[:keep_prefix] + "***" + value[-2:]
