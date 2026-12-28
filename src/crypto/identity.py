"""Ed25519 identities, canonical JSON, signed cards and envelopes, replay protection."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from src.core.config import AUDIENCE, CLOCK_SKEW_SECONDS, DID_PREFIX, NONCE_TTL_SECONDS
from src.core.exceptions import ReplayAttackError, SignatureError
from src.core.interfaces import Clock, DatabaseAPI
from src.core.models import Action, AgentCard, SignedEnvelope


def canonical_json(value: Any) -> bytes:
    """One byte string per value, so signer and verifier hash the same thing."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return text.encode()


def sha256_hex(value: Any) -> str:
    data = value if isinstance(value, bytes) else canonical_json(value)
    return hashlib.sha256(data).hexdigest()


def did_from_public_key(public_key_hex: str) -> str:
    return DID_PREFIX + sha256_hex(bytes.fromhex(public_key_hex))[:32]


class KeyPair:
    def __init__(self, private_key: Ed25519PrivateKey) -> None:
        self._private_key = private_key

    @classmethod
    def generate(cls) -> KeyPair:
        return cls(Ed25519PrivateKey.generate())

    @classmethod
    def from_pem(cls, pem: bytes) -> KeyPair:
        key = serialization.load_pem_private_key(pem, password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise SignatureError("key file does not hold an Ed25519 key")
        return cls(key)

    def to_pem(self) -> bytes:
        return self._private_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )

    @property
    def public_key_hex(self) -> str:
        return self._private_key.public_key().public_bytes_raw().hex()

    @property
    def did(self) -> str:
        return did_from_public_key(self.public_key_hex)

    def sign(self, payload: Mapping[str, Any]) -> str:
        return self._private_key.sign(canonical_json(payload)).hex()


class KeyStore:
    """Named private keys. Without a directory they live in memory only."""

    def __init__(self, directory: Path | None) -> None:
        self._directory = Path(directory) if directory is not None else None
        self._cache: dict[str, KeyPair] = {}
        self._lock = threading.Lock()

    def load_or_create(self, name: str) -> KeyPair:
        with self._lock:
            if name not in self._cache:
                self._cache[name] = self._from_disk(name)
            return self._cache[name]

    def wipe(self) -> None:
        with self._lock:
            self._cache.clear()
            if self._directory is not None and self._directory.is_dir():
                for path in self._directory.glob("*.pem"):
                    path.unlink()

    def _from_disk(self, name: str) -> KeyPair:
        if self._directory is None:
            return KeyPair.generate()
        self._directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._directory.chmod(0o700)
        path = self._directory / _key_filename(name)
        if path.exists():
            return KeyPair.from_pem(path.read_bytes())
        key = KeyPair.generate()
        # Created with 0600 from the start, so the key is never briefly world-readable.
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(key.to_pem())
        return key


def _key_filename(name: str) -> str:
    # The hash keeps names distinct even on case-insensitive filesystems.
    readable = re.sub(r"[^A-Za-z0-9_-]", "_", name)[:48]
    return f"{readable}-{sha256_hex(name.encode())[:16]}.pem"


def verify_payload(
    public_key_hex: str, payload: Mapping[str, Any], signature_hex: str
) -> None:
    try:
        public_key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public_key_hex))
        public_key.verify(bytes.fromhex(signature_hex), canonical_json(payload))
    except (InvalidSignature, ValueError, TypeError) as error:
        raise SignatureError("signature does not match the payload and key") from error


def sign_card(card: AgentCard, agent_key: KeyPair, owner_key: KeyPair) -> AgentCard:
    payload = card.signing_payload()
    return card.model_copy(
        update={
            "agent_signature": agent_key.sign(payload),
            "owner_signature": owner_key.sign(payload),
        }
    )


def verify_card(card: AgentCard, owner_public_key: str) -> None:
    try:
        expected_did = did_from_public_key(card.public_key)
    except ValueError as error:
        raise SignatureError("card public key is not valid hex") from error
    if card.did != expected_did:
        raise SignatureError("card DID does not match its public key")
    verify_payload(card.public_key, card.signing_payload(), card.agent_signature)
    verify_payload(owner_public_key, card.signing_payload(), card.owner_signature)


def build_envelope(
    key: KeyPair,
    sender_id: str,
    action: Action,
    payload: Mapping[str, Any],
    lease_id: str,
    clock: Clock = time.time,
) -> SignedEnvelope:
    canonical_json(dict(payload))  # model_dump would silently turn NaN into null
    envelope = SignedEnvelope(
        sender_id=sender_id,
        action=action,
        payload=dict(payload),
        audience=AUDIENCE,
        lease_id=lease_id,
        nonce=secrets.token_hex(16),
        timestamp=clock(),
    )
    return envelope.model_copy(update={"signature": key.sign(envelope.signing_payload())})


def verify_envelope(envelope: SignedEnvelope, pinned_public_key: str) -> None:
    if envelope.audience != AUDIENCE:
        raise SignatureError("envelope was signed for a different network")
    try:
        # Same NaN trap as above: the signed form must equal the payload we will run.
        canonical_json(envelope.payload)
        signed = envelope.signing_payload()
    except (ValueError, TypeError) as error:
        raise SignatureError("envelope payload is not canonical JSON") from error
    verify_payload(pinned_public_key, signed, envelope.signature)


class NonceCache:
    """Each (sender, nonce) works once. Stored in the database, so restarts keep it."""

    def __init__(self, db: DatabaseAPI, clock: Clock = time.time) -> None:
        self._db = db
        self._clock = clock

    def consume(self, sender_id: str, nonce: str, timestamp: float) -> None:
        now = self._clock()
        if not math.isfinite(timestamp):
            raise ReplayAttackError("timestamp is not a number")
        if now - timestamp > NONCE_TTL_SECONDS:
            raise ReplayAttackError("message is stale")
        if timestamp - now > CLOCK_SKEW_SECONDS:
            raise ReplayAttackError("message is dated in the future")
        # Outlives the acceptance window, even if our clock later steps back a little.
        expires_at = timestamp + NONCE_TTL_SECONDS + CLOCK_SKEW_SECONDS
        with self._db.transaction():
            self._db.execute("DELETE FROM nonces WHERE expires_at < ?", (now,))
            seen = self._db.one(
                "SELECT 1 FROM nonces WHERE sender_id = ? AND nonce = ?",
                (sender_id, nonce),
            )
            if seen is not None:
                raise ReplayAttackError("nonce was already used")
            self._db.execute(
                "INSERT INTO nonces (sender_id, nonce, expires_at) VALUES (?, ?, ?)",
                (sender_id, nonce, expires_at),
            )
