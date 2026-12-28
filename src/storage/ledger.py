"""Append-only, SHA-256 hash-chained log that is also a Merkle transparency log.

The hash chain exposes edits in the middle. The signed head exposes what a chain
alone cannot: rows cut from the end, or the whole chain recomputed by someone who
does not hold the network key. The Merkle tree over the same entry hashes (merkle.py)
lets an outsider check one entry, or that the log only grew, without reading it all.

Limits: one network key signs everything and nobody gossips tree heads, so a malicious
operator could show different trees to different people.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterable, Mapping
from typing import Any

from src.core.exceptions import SignatureError, VeriMeshError
from src.core.interfaces import Clock, DatabaseAPI, KeyPairAPI
from src.core.models import (
    InclusionProof,
    LedgerEntry,
    LedgerKind,
    LedgerVerification,
    Model,
    SignedTreeHead,
)
from src.crypto.identity import canonical_json, sha256_hex, verify_payload
from src.storage import merkle

GENESIS_HASH = "0" * 64
HEAD_KEY = "ledger_head"
TREE_HEAD_KEY = "ledger_tree_head"


class LedgerTreeError(VeriMeshError):
    """The Merkle tree is missing or disagrees with the chain, so nothing can be proved."""

    code = "ledger_tree_invalid"


class EntryNotFoundError(VeriMeshError):
    code = "unknown_ledger_entry"


class TreeRangeError(VeriMeshError):
    code = "invalid_tree_range"


class ConsistencyProof(Model):
    """That the log at size `first` is a prefix of the log at size `second`."""

    first: int
    second: int
    first_root: str
    second_root: str
    path: list[str]
    tree_head: SignedTreeHead  # the current head, at least `second` entries long


class StateMismatch(Model):
    agent_id: str
    field: str  # "score" | "owner_id" | "missing_row" | "no_genesis"
    ledger: str | float | None
    table: str | float | None


class StateAudit(Model):
    """The reputation table compared with what the ledger says it should hold."""

    ok: bool
    ledger_ok: bool  # if False, the history used for the comparison is itself suspect
    ledger_reason: str
    agents_checked: int
    mismatches: list[StateMismatch]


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
        self._checked_text: str | None = None  # last tree head whose signature was checked
        self._build_missing_tree()

    @property
    def public_key_hex(self) -> str:
        return self._key.public_key_hex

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
            self._extend_tree(head_seq, prev_hash, digest)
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
            problem = _check_rows(rows) or self._check_head(rows) or self._check_tree(rows)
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

    # --- Merkle tree -----------------------------------------------------------

    def tree_head(self) -> SignedTreeHead:
        with self._db.transaction():
            return self._current_tree_head()

    def prove(self, seq: int) -> InclusionProof:
        """Entry, path and signed root from one consistent moment."""
        with self._db.transaction():
            head = self._current_tree_head()
            if not 1 <= seq <= head.tree_size:
                raise EntryNotFoundError(f"there is no ledger entry {seq}")
            row = self._db.one("SELECT * FROM ledger WHERE seq = ?", (seq,))
            if row is None:
                raise LedgerTreeError(f"entry {seq} is missing from the ledger")
            path = merkle.inclusion_path(seq - 1, head.tree_size, self._node)
        try:
            entry = _to_entry(row)
            fields = entry.model_dump(mode="json", exclude={"entry_hash"})
            preimage = canonical_json(fields).decode()
        except (ValueError, TypeError, RecursionError) as error:
            raise LedgerTreeError(f"entry {seq} cannot be parsed") from error
        # Deliberately not "fixed" if the row was edited: the caller's check must fail.
        return InclusionProof(
            entry=entry,
            preimage=preimage,
            leaf_hash=merkle.leaf_hash(entry.entry_hash),
            path=path,
            tree_head=head,
            tree_head_payload=canonical_json(head.signing_payload()).decode(),
            network_public_key=self._key.public_key_hex,
        )

    def prove_consistency(self, first: int, second: int | None = None) -> ConsistencyProof:
        with self._db.transaction():
            head = self._current_tree_head()
            second = head.tree_size if second is None else second
            if not 0 < first <= second <= head.tree_size:
                raise TreeRangeError(
                    f"need 0 < first <= second <= {head.tree_size}, got {first} and {second}"
                )
            return ConsistencyProof(
                first=first,
                second=second,
                first_root=merkle.subtree_root(0, first, self._node),
                second_root=merkle.subtree_root(0, second, self._node),
                path=merkle.consistency_path(first, second, self._node),
                tree_head=head,
            )

    def _node(self, level: int, index: int) -> str:
        row = self._db.one(
            "SELECT hash FROM merkle_nodes WHERE level = ? AND idx = ?", (level, index)
        )
        if row is None:
            raise LedgerTreeError(f"merkle node ({level}, {index}) is missing")
        return str(row["hash"])

    def _store_node(self, level: int, index: int, digest: str) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO merkle_nodes VALUES (?, ?, ?)", (level, index, digest)
        )

    def _stored_tree_head(self) -> SignedTreeHead | None:
        """The tree head in `meta`, only if the network signed it."""
        row = self._db.one("SELECT value FROM meta WHERE key = ?", (TREE_HEAD_KEY,))
        if row is None:
            return None
        try:
            head = SignedTreeHead.model_validate_json(row["value"])
        except ValueError as error:
            raise LedgerTreeError("signed tree head is unreadable") from error
        if row["value"] != self._checked_text:
            if not merkle.verify_tree_head(head, self._key.public_key_hex):
                raise LedgerTreeError("signed tree head is forged")
            self._checked_text = row["value"]
        return head

    def _sign_tree_head(self, size: int, root_hash: str, head_hash: str) -> SignedTreeHead:
        head = SignedTreeHead(
            tree_size=size, root_hash=root_hash, head_hash=head_hash, timestamp=self._clock()
        )
        return head.model_copy(update={"signature": self._key.sign(head.signing_payload())})

    def _store_tree_head(self, head: SignedTreeHead) -> None:
        self._checked_text = head.model_dump_json()
        self._db.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            (TREE_HEAD_KEY, self._checked_text),
        )

    def _current_tree_head(self) -> SignedTreeHead:
        head_seq, head_hash = self._trusted_head()
        head = self._stored_tree_head()
        if head is None:
            if head_seq:
                raise LedgerTreeError("signed tree head is missing")
            return self._sign_tree_head(0, merkle.EMPTY_ROOT, GENESIS_HASH)
        if (head.tree_size, head.head_hash) != (head_seq, head_hash):
            raise LedgerTreeError("signed tree head does not match the signed ledger head")
        return head

    def _extend_tree(self, size: int, prev_hash: str, digest: str) -> None:
        """Add one leaf and sign the new root, in O(log n).

        Only a tree that still agrees with the chain is extended. Otherwise it is left as it
        is, so the damage stays visible instead of being signed over. The append itself goes
        ahead: a broken tree must not stop the kill switch from being logged.
        """
        try:
            if size:
                head = self._stored_tree_head()
                if (
                    head is None
                    or (head.tree_size, head.head_hash) != (size, prev_hash)
                    or merkle.subtree_root(0, size, self._node) != head.root_hash
                ):
                    return
            level, index, current = 0, size, merkle.leaf_hash(digest)
            self._store_node(level, index, current)
            while index & 1:
                current = merkle.node_hash(self._node(level, index - 1), current)
                level, index = level + 1, index >> 1
                self._store_node(level, index, current)
            root_hash = merkle.subtree_root(0, size + 1, self._node)
        except (LedgerTreeError, ValueError):
            return
        self._store_tree_head(self._sign_tree_head(size + 1, root_hash, digest))

    def _build_missing_tree(self) -> None:
        """A database from before the tree existed: build it once, from a verified chain only."""
        if self._db.one("SELECT 1 FROM meta WHERE key = ?", (TREE_HEAD_KEY,)) is not None:
            return
        with self._db.transaction():
            rows = self._db.query("SELECT * FROM ledger ORDER BY seq")
            if not rows or _check_rows(rows) or self._check_head(rows):
                return  # a broken chain gets no tree; verify_chain_integrity reports why
            nodes = merkle.build_nodes([merkle.leaf_hash(row["entry_hash"]) for row in rows])
            self._db.execute("DELETE FROM merkle_nodes")
            for (level, index), value in nodes.items():
                self._store_node(level, index, value)
            root_hash = merkle.subtree_root(0, len(rows), self._node)
            self._store_tree_head(
                self._sign_tree_head(len(rows), root_hash, str(rows[-1]["entry_hash"]))
            )

    def _check_tree(self, rows: list[sqlite3.Row]) -> tuple[int, str] | None:
        """Recompute the tree from the entries. The chain must already have passed."""
        end = max(len(rows), 1)
        try:
            head = self._stored_tree_head()
        except LedgerTreeError as error:
            return end, str(error)
        if head is None:
            return (end, "signed tree head is missing") if rows else None
        if head.tree_size != len(rows):
            return min(head.tree_size, len(rows)) + 1, (
                f"signed tree head covers {head.tree_size} entries, the ledger has {len(rows)}"
            )
        expected = merkle.build_nodes([merkle.leaf_hash(row["entry_hash"]) for row in rows])
        stored = {
            (row["level"], row["idx"]): row["hash"]
            for row in self._db.query("SELECT level, idx, hash FROM merkle_nodes")
        }
        wrong = [key for key in expected.keys() | stored if expected.get(key) != stored.get(key)]
        if wrong:
            first = min(index << level for level, index in wrong) + 1
            return first, "stored merkle nodes do not match the entries"
        root_hash = merkle.subtree_root(0, len(rows), lambda level, i: expected[level, i])
        head_hash = str(rows[-1]["entry_hash"]) if rows else GENESIS_HASH
        if head.root_hash != root_hash:
            return end, "merkle root of the entries does not match the signed tree head"
        if head.head_hash != head_hash:
            return end, "signed tree head names a different last entry"
        return None

    # --- state derived from the ledger -----------------------------------------

    def reputation_from_history(self) -> dict[str, tuple[str, float]]:
        """agent_id -> (owner_id, score), replayed from genesis and reputation entries."""
        history: dict[str, tuple[str, float]] = {}
        for entry in self.entries(kinds=[LedgerKind.GENESIS, LedgerKind.REPUTATION]):
            data = entry.payload
            if entry.kind is LedgerKind.GENESIS:
                history[entry.subject] = (str(data["owner_id"]), float(data["reputation"]))
            elif entry.subject in history:
                history[entry.subject] = (history[entry.subject][0], float(data["after"]))
        return history

    def audit_state(self) -> StateAudit:
        """Only the ledger is tamper-evident: this is how an edited score gets noticed.

        Covers score and owner. Task counts, bonds, vouches and flags are not replayed.
        """
        with self._db.transaction():
            check = self.verify_chain_integrity()
            try:
                history = self.reputation_from_history()
            except (ValueError, TypeError, KeyError):
                history = {}  # unreadable entries; `check` says which
            table = {
                row["agent_id"]: (str(row["owner_id"]), row["score"])
                for row in self._db.query("SELECT agent_id, owner_id, score FROM reputation")
            }
        mismatches: list[StateMismatch] = []
        for agent_id in sorted(history.keys() | table.keys()):
            logged, held = history.get(agent_id), table.get(agent_id)
            if logged is None or held is None:
                field = "no_genesis" if logged is None else "missing_row"
                mismatches.append(
                    StateMismatch(
                        agent_id=agent_id,
                        field=field,
                        ledger=None if logged is None else logged[1],
                        table=None if held is None else held[1],
                    )
                )
                continue
            for position, field in enumerate(("owner_id", "score")):
                if logged[position] != held[position]:
                    mismatches.append(
                        StateMismatch(
                            agent_id=agent_id,
                            field=field,
                            ledger=logged[position],
                            table=held[position],
                        )
                    )
        return StateAudit(
            ok=check.ok and not mismatches,
            ledger_ok=check.ok,
            ledger_reason=check.reason,
            agents_checked=len(history.keys() | table.keys()),
            mismatches=mismatches,
        )

    # --- chain -----------------------------------------------------------------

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
