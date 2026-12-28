"""The ledger as a Merkle transparency log: proofs, tampering, migration and state audit."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import proofs
from src.api.runtime import Runtime
from src.core.exceptions import VeriMeshError
from src.core.models import InclusionProof, LedgerKind, ProofStep, SignedTreeHead
from src.crypto.identity import KeyPair
from src.storage import merkle
from src.storage.db import Database
from src.storage.ledger import EntryNotFoundError, Ledger, LedgerTreeError
from src.trust.engine import TrustEngine

SIZES = range(1, 71)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def leaf(number: int) -> str:
    return merkle.leaf_hash(sha(str(number).encode()))


def reference_root(hashes: list[str]) -> str:
    """RFC 6962 MTH written from the definition, sharing no code with merkle.py."""
    if len(hashes) == 1:
        return hashes[0]
    k = 1
    while k * 2 < len(hashes):
        k *= 2
    pair = bytes.fromhex(reference_root(hashes[:k])) + bytes.fromhex(reference_root(hashes[k:]))
    return sha(b"\x01" + pair)


def lookup(hashes: list[str]) -> merkle.NodeLookup:
    nodes = merkle.build_nodes(hashes)
    return lambda level, index: nodes[level, index]


def flip(digest: str) -> str:
    return ("0" if digest[0] != "0" else "1") + digest[1:]


def filled(db: Database, key: KeyPair, count: int) -> Ledger:
    ledger = Ledger(db, key, lambda: 1_700_000_000.123456)
    for number in range(count):
        ledger.append(LedgerKind.POST, "a", f"s{number}", {"n": number, "x": 0.1 + 0.2, "é": "ü"})
    return ledger


@pytest.fixture
def key() -> KeyPair:
    return KeyPair.generate()


@pytest.fixture
def ledger(key: KeyPair) -> Ledger:
    return filled(Database(":memory:"), key, 11)


def assert_broken(ledger: Ledger, reason: str) -> None:
    result = ledger.verify_chain_integrity()
    assert not result.ok
    assert reason in result.reason


def test_known_answers_for_small_trees() -> None:
    entry_hashes = [bytes([i]) * 32 for i in range(3)]
    a, b, c = (hashlib.sha256(b"\x00" + h).digest() for h in entry_hashes)
    ab = hashlib.sha256(b"\x01" + a + b).digest()
    abc = hashlib.sha256(b"\x01" + ab + c).digest()
    leaves = [merkle.leaf_hash(h.hex()) for h in entry_hashes]
    assert leaves == [a.hex(), b.hex(), c.hex()]
    assert merkle.root([]) == sha(b"")
    assert merkle.root(leaves[:1]) == a.hex()
    assert merkle.root(leaves[:2]) == ab.hex()
    assert merkle.root(leaves) == abc.hex()


@pytest.mark.parametrize("size", SIZES)
def test_inclusion_of_every_leaf(size: int) -> None:
    leaves = [leaf(i) for i in range(size)]
    expected = reference_root(leaves)
    assert merkle.root(leaves) == expected
    for index in range(size):
        path = merkle.inclusion_path(index, size, lookup(leaves))
        assert merkle.verify_inclusion(leaves[index], index, size, path, expected)
        assert not merkle.verify_inclusion(flip(leaves[index]), index, size, path, expected)
        assert not merkle.verify_inclusion(leaves[index], index, size, path, flip(expected))
        assert not merkle.verify_inclusion(leaves[index], index, index, path, expected)
        for position, step in enumerate(path):
            other = "left" if step.side == "right" else "right"
            for bad in (ProofStep(side=step.side, hash=flip(step.hash)),
                        ProofStep(side=other, hash=step.hash)):
                changed = [*path[:position], bad, *path[position + 1 :]]
                assert not merkle.verify_inclusion(leaves[index], index, size, changed, expected)
        if path:
            assert not merkle.verify_inclusion(leaves[index], index, size, path[:-1], expected)


@pytest.mark.parametrize("size", SIZES)
def test_consistency_between_every_pair(size: int) -> None:
    leaves = [leaf(i) for i in range(size)]
    new_root = reference_root(leaves)
    for first in range(1, size + 1):
        old_root = reference_root(leaves[:first])
        path = merkle.consistency_path(first, size, lookup(leaves))
        assert merkle.verify_consistency(first, size, path, old_root, new_root)
        assert not merkle.verify_consistency(first, size, path, flip(old_root), new_root)
        assert not merkle.verify_consistency(first, size, path, old_root, flip(new_root))
        assert not merkle.verify_consistency(size + 1, size, path, old_root, new_root)
        for position in range(len(path)):
            changed = [*path[:position], flip(path[position]), *path[position + 1 :]]
            assert not merkle.verify_consistency(first, size, changed, old_root, new_root)


def test_a_rewritten_history_is_not_consistent() -> None:
    leaves = [leaf(i) for i in range(20)]
    forged = [leaf(99), *leaves[1:]]
    path = merkle.consistency_path(7, 20, lookup(forged))
    assert not merkle.verify_consistency(
        7, 20, path, reference_root(leaves[:7]), reference_root(forged)
    )


def test_an_inner_node_cannot_be_presented_as_an_entry() -> None:
    leaves = [leaf(i) for i in range(4)]
    node = lookup(leaves)
    # The two children of an inner node, fed in as if they were an entry hash.
    fake_entry = leaves[0] + leaves[1]
    upper = [ProofStep(side="right", hash=node(1, 1))]
    assert merkle.leaf_hash(fake_entry) != node(1, 0)  # only the prefixes keep these apart
    assert not merkle.verify_inclusion(node(1, 0), 0, 4, upper, merkle.root(leaves))


def test_proofs_verify_end_to_end_and_any_change_fails(ledger: Ledger, key: KeyPair) -> None:
    public = key.public_key_hex
    for entry in ledger.entries():
        proof = ledger.prove(entry.seq)
        assert sha(proof.preimage.encode()) == entry.entry_hash
        assert merkle.verify_proof(proof, public)
    proof = ledger.prove(4)
    assert not merkle.verify_proof(proof, KeyPair.generate().public_key_hex)
    head = proof.tree_head
    for change in (
        {"entry": proof.entry.model_copy(update={"actor": "mallory"})},
        {"preimage": proof.preimage.replace('"s3"', '"zz"')},
        {"tree_head_payload": proof.tree_head_payload + " "},
        {"tree_head": head.model_copy(update={"tree_size": head.tree_size + 1})},
        {"tree_head": head.model_copy(update={"root_hash": flip(head.root_hash)})},
    ):
        assert not merkle.verify_proof(proof.model_copy(update=change), public)
    for seq in (0, 12):
        with pytest.raises(EntryNotFoundError):
            ledger.prove(seq)


def test_tree_head_follows_appends_and_old_heads_stay_consistent(ledger: Ledger) -> None:
    old = ledger.tree_head()
    ledger.append(LedgerKind.POST, "a", "more", {})
    new = ledger.tree_head()
    assert (old.tree_size, new.tree_size) == (11, 12)
    proof = ledger.prove_consistency(old.tree_size)
    assert proof.second == 12
    assert merkle.verify_consistency(11, 12, proof.path, old.root_hash, new.root_hash)


def test_empty_ledger_has_the_empty_root(key: KeyPair) -> None:
    ledger = Ledger(Database(":memory:"), key)
    assert ledger.tree_head().root_hash == sha(b"")
    assert ledger.verify_chain_integrity().ok


def test_rolled_back_append_leaves_the_tree_unchanged(ledger: Ledger) -> None:
    before = ledger.tree_head()
    with pytest.raises(RuntimeError), ledger._db.transaction():
        ledger.append(LedgerKind.POST, "a", "s", {})
        raise RuntimeError
    assert ledger.tree_head() == before
    ledger.append(LedgerKind.POST, "a", "s", {})
    assert ledger.verify_chain_integrity().ok


@pytest.mark.parametrize(
    ("tamper", "reason"),
    [
        ("UPDATE merkle_nodes SET hash = '00' WHERE level = 1 AND idx = 2", "merkle nodes"),
        ("DELETE FROM merkle_nodes WHERE level = 0 AND idx = 10", "merkle nodes"),
        ("DELETE FROM meta WHERE key = 'ledger_tree_head'", "tree head is missing"),
        (
            "UPDATE meta SET value = replace(value, '\"tree_size\":11', '\"tree_size\":10') "
            "WHERE key = 'ledger_tree_head'",
            "forged",
        ),
    ],
)
def test_tampered_tree_is_reported(
    ledger: Ledger, tamper: str, reason: str
) -> None:
    ledger._db.execute(tamper)
    assert_broken(ledger, reason)


def test_appending_does_not_launder_a_tampered_tree(ledger: Ledger) -> None:
    ledger._db.execute("UPDATE merkle_nodes SET hash = ? WHERE level = 3", (leaf(1),))
    ledger.append(LedgerKind.POST, "a", "s", {})  # still logs: the kill switch must work
    with pytest.raises(LedgerTreeError):
        ledger.tree_head()
    assert not ledger.verify_chain_integrity().ok


def test_tail_deletion_is_caught_even_if_the_chain_head_goes_too(ledger: Ledger) -> None:
    ledger._db.execute("DELETE FROM ledger")
    ledger._db.execute("DELETE FROM meta WHERE key = 'ledger_head'")
    assert_broken(ledger, "covers 11 entries")
    with pytest.raises(VeriMeshError):
        ledger.prove(11)


def forget_tree(db: Database) -> None:
    """Make the database look as it did before the tree existed."""
    db.execute("DELETE FROM merkle_nodes")
    db.execute("DELETE FROM meta WHERE key = 'ledger_tree_head'")


def test_old_database_gets_its_tree_when_opened(tmp_path: Path, key: KeyPair) -> None:
    db = Database(tmp_path / "old.db")
    expected = filled(db, key, 13).tree_head().root_hash
    forget_tree(db)
    db.close()
    reopened = Ledger(Database(tmp_path / "old.db"), key)
    assert reopened.tree_head().root_hash == expected
    assert reopened.verify_chain_integrity().ok
    assert merkle.verify_proof(reopened.prove(13), key.public_key_hex)


@pytest.mark.parametrize(
    "tamper",
    ["UPDATE ledger SET actor = 'x' WHERE seq = 2", "DELETE FROM ledger WHERE seq = 13"],
)
def test_old_broken_database_gets_no_tree_and_says_why(
    tmp_path: Path, key: KeyPair, tamper: str
) -> None:
    db = Database(tmp_path / "old.db")
    filled(db, key, 13)
    forget_tree(db)
    db.execute(tamper)
    reopened = Ledger(db, key)
    assert db.query("SELECT 1 FROM merkle_nodes") == []
    result = reopened.verify_chain_integrity()
    assert not result.ok and "tree" not in result.reason
    with pytest.raises(LedgerTreeError):
        reopened.prove(1)


def test_state_audit_catches_an_edited_score_and_owner(key: KeyPair) -> None:
    db = Database(":memory:")
    ledger = Ledger(db, key)
    trust = TrustEngine(db, ledger, key)
    trust.init_agent("a", "owner-a", 50.0)
    trust.init_agent("b", "owner-b")
    trust.punish_auditor("a", "test")
    assert ledger.audit_state().ok
    db.execute("UPDATE reputation SET score = 99 WHERE agent_id = 'b'")
    db.execute("UPDATE reputation SET owner_id = 'other' WHERE agent_id = 'a'")
    audit = ledger.audit_state()
    assert not audit.ok and audit.ledger_ok
    assert [(m.agent_id, m.field) for m in audit.mismatches] == [("a", "owner_id"), ("b", "score")]
    assert audit.mismatches[1].table == 99
    assert ledger.verify_chain_integrity().ok  # the chain alone never noticed
    db.execute("DELETE FROM reputation WHERE agent_id = 'b'")
    assert ledger.audit_state().mismatches[-1].field == "missing_row"


# --- HTTP --------------------------------------------------------------------


@pytest.fixture
def api() -> Iterator[tuple[TestClient, Runtime]]:
    app = FastAPI()
    runtime = Runtime(":memory:", None)
    proofs.install(app, runtime)
    with TestClient(app) as client:
        yield client, runtime
    runtime.close()


def test_api_round_trip(api: tuple[TestClient, Runtime]) -> None:
    client, _ = api
    sth = client.get("/api/ledger/sth").json()
    public = sth.pop("network_public_key")
    payload = sth.pop("tree_head_payload")
    head = SignedTreeHead(**sth)
    assert json.loads(payload) == head.signing_payload()
    assert merkle.verify_tree_head(head, public)
    for seq in (1, head.tree_size):
        response = client.get(f"/api/ledger/proof/{seq}")
        assert merkle.verify_proof(InclusionProof(**response.json()), public)
    proof = client.get("/api/ledger/consistency?first=2").json()
    assert merkle.verify_consistency(
        proof["first"], proof["second"], proof["path"], proof["first_root"], proof["second_root"]
    )
    assert client.get("/api/ledger/audit-state").json()["ok"]


def test_api_errors(api: tuple[TestClient, Runtime]) -> None:
    client, runtime = api
    missing = client.get("/api/ledger/proof/99999")
    assert missing.status_code == 404
    assert missing.json()["error"] == "unknown_ledger_entry" and missing.json()["message"]
    for url in ("proof/abc", "proof/0", "proof/-1", f"proof/{2**64}", "consistency",
                "consistency?first=0", "consistency?first=5&second=2",
                "consistency?first=1&second=99999"):
        assert client.get(f"/api/ledger/{url}").status_code == 422, url
    with runtime.use() as net:
        forget_tree(net.db)
    assert client.get("/api/ledger/proof/1").json()["error"] == "ledger_tree_invalid"
