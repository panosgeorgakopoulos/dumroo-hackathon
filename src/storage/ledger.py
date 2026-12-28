"""Append-only, SHA-256 hash-chained log with a network-signed head.

The hash chain exposes edits in the middle. The signed head exposes what a chain
alone cannot: rows cut from the end, or the whole chain recomputed by someone who
does not hold the network key.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterable, Mapping
from typing import Any

from src.core.exceptions import SignatureError, VeriMeshError
from src.core.interfaces import Clock, DatabaseAPI, KeyPairAPI
from src.core.models import LedgerEntry, LedgerKind, LedgerVerification
from src.crypto.identity import canonical_json, sha256_hex, verify_payload

GENESIS_HASH = "0" * 64
HEAD_KEY = "ledger_head"


def entry_hash(
    seq: int,
    timestamp: float,
    kind: str,
    actor: str,
    subject: str,
    payload: Mapping[str, Any],
    prev_hash: str,
) -> str:
    return sha256_hex(
        {
            "seq": seq,
            "timestamp": timestamp,
            "kind": kind,
            "actor": actor,
            "subject": subject,
            "payload": payload,
            "prev_hash": prev_hash,
        }
    )


class Ledger:
    def __init__(
        self, db: DatabaseAPI, network_key: KeyPairAPI, clock: Clock = time.time
    ) -> None:
        self._db = db
        self._key = network_key
        self._clock = clock

    def append(
        self, kind: LedgerKind, actor: str, subject: str, payload: Mapping[str, Any]
    ) -> LedgerEntry:
        with self._db.transaction():
            # Build on the signed head, never on the last row: otherwise the next
            # append would re-sign (and so hide) a truncated or rewritten chain.
            head_seq, prev_hash = self._trusted_head()
            seq, timestamp = head_seq + 1, float(self._clock())
            # Round-trip first: e.g. integer keys sort differently once they are text.
            stored = json.loads(canonical_json(dict(payload)))
            payload_json = canonical_json(stored).decode()
            digest = entry_hash(seq, timestamp, kind.value, actor, subject, stored, prev_hash)
            try:
                self._db.execute(
                    "INSERT INTO ledger VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (seq, timestamp, kind.value, actor, subject, payload_json, prev_hash, digest),
                )
            except sqlite3.IntegrityError as error:
                raise VeriMeshError("ledger has unsigned rows: refusing to append") from error
            self._store_head(seq, digest)
        return LedgerEntry(
            seq=seq,
            timestamp=timestamp,
            kind=kind,
            actor=actor,
            subject=subject,
            payload=stored,
            prev_hash=prev_hash,
            entry_hash=digest,
        )

    def entries(
        self,
        after_seq: int = 0,
        limit: int | None = None,
        kinds: Iterable[LedgerKind] | None = None,
    ) -> list[LedgerEntry]:
        sql = "SELECT * FROM ledger WHERE seq > ?"
        params: list[Any] = [after_seq]
        if kinds is not None:
            wanted = [kind.value for kind in kinds]
            sql += f" AND kind IN ({','.join('?' * len(wanted))})"
            params += wanted
        sql += " ORDER BY seq LIMIT ?"
        params.append(-1 if limit is None else limit)  # SQLite: -1 means no limit
        return [_to_entry(row) for row in self._db.query(sql, params)]

    def head(self) -> LedgerEntry | None:
        row = self._db.one("SELECT * FROM ledger ORDER BY seq DESC LIMIT 1")
        return None if row is None else _to_entry(row)

    def verify_chain_integrity(self) -> LedgerVerification:
        with self._db.transaction():  # rows and head must come from the same moment
            rows = self._db.query("SELECT * FROM ledger ORDER BY seq")
            problem = _check_rows(rows) or self._check_head(rows)
        head_hash = str(rows[-1]["entry_hash"]) if rows else GENESIS_HASH
        if problem is None:
            return LedgerVerification(ok=True, entries=len(rows), head_hash=head_hash)
        first_bad_seq, reason = problem
        return LedgerVerification(
            ok=False,
            entries=len(rows),
            head_hash=head_hash,
            first_bad_seq=first_bad_seq,
            reason=reason,
        )

    def _check_head(self, rows: list[sqlite3.Row]) -> tuple[int, str] | None:
        try:
            head_seq, head_hash = self._trusted_head()
        except VeriMeshError as error:
            return max(len(rows), 1), str(error)
        if head_seq > len(rows):
            return len(rows) + 1, "entries were deleted from the end of the ledger"
        if head_seq < len(rows):
            return head_seq + 1, "entries exist beyond the signed head"
        if rows and rows[-1]["entry_hash"] != head_hash:
            return head_seq, "chain was rewritten: it does not match the signed head"
        return None

    def _trusted_head(self) -> tuple[int, str]:
        """(seq, hash) from `meta`, only if the network signed it."""
        row = self._db.one("SELECT value FROM meta WHERE key = ?", (HEAD_KEY,))
        if row is None:
            if self._db.one("SELECT 1 FROM ledger") is not None:
                raise VeriMeshError("signed ledger head is missing")
            return 0, GENESIS_HASH
        try:
            head = json.loads(row["value"])
            signed = {"seq": head["seq"], "hash": head["hash"]}
            verify_payload(self._key.public_key_hex, signed, head["signature"])
        except (ValueError, TypeError, KeyError, SignatureError) as error:
            raise VeriMeshError("signed ledger head is forged or unreadable") from error
        return int(signed["seq"]), str(signed["hash"])

    def _store_head(self, seq: int, digest: str) -> None:
        signed = {"seq": seq, "hash": digest}
        value = json.dumps({**signed, "signature": self._key.sign(signed)})
        self._db.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (HEAD_KEY, value)
        )


def _check_rows(rows: list[sqlite3.Row]) -> tuple[int, str] | None:
    """Recompute the chain from the raw columns. Returns (first_bad_seq, reason)."""
    prev_hash = GENESIS_HASH
    for expected_seq, row in enumerate(rows, start=1):
        if row["seq"] != expected_seq:
            return expected_seq, f"entry {expected_seq} is missing"
        try:
            payload = json.loads(row["payload_json"])
            canonical = canonical_json(payload).decode()
            digest = entry_hash(
                row["seq"],
                row["timestamp"],
                row["kind"],
                row["actor"],
                row["subject"],
                payload,
                row["prev_hash"],
            )
            LedgerKind(row["kind"])
        except (ValueError, TypeError, RecursionError):
            return expected_seq, "entry cannot be parsed"
        if row["prev_hash"] != prev_hash:
            return expected_seq, "entry does not link to the one before it"
        if canonical != row["payload_json"] or digest != row["entry_hash"]:
            return expected_seq, "entry content does not match its hash"
        prev_hash = digest
    return None


def _to_entry(row: sqlite3.Row) -> LedgerEntry:
    return LedgerEntry(
        seq=row["seq"],
        timestamp=row["timestamp"],
        kind=row["kind"],
        actor=row["actor"],
        subject=row["subject"],
        payload=json.loads(row["payload_json"]),
        prev_hash=row["prev_hash"],
        entry_hash=row["entry_hash"],
    )
