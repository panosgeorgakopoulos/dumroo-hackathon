"""Specifications for identity, storage, the ledger, trust rules and the ring detector."""

from __future__ import annotations

import json
import stat
import threading
from collections.abc import Callable
from itertools import combinations
from pathlib import Path

import pytest

from src.core import config
from src.core.exceptions import (
    ContractStateError,
    EscrowGateError,
    InsufficientBondError,
    RegistrationError,
    ReplayAttackError,
    SignatureError,
    SybilClusterError,
    UnknownAgentError,
    VeriMeshError,
    VouchError,
)
from src.core.models import (
    Action,
    AgentCard,
    LedgerKind,
    PermissionScope,
    ReviewOutcome,
    ReviewSubmission,
    RiskTier,
    TaskContract,
    TaskSpec,
    Verdict,
    VouchStatus,
)
from src.crypto.identity import (
    KeyPair,
    KeyStore,
    NonceCache,
    build_envelope,
    canonical_json,
    did_from_public_key,
    sign_card,
    verify_card,
    verify_envelope,
    verify_payload,
)
from src.storage.db import Database
from src.storage.ledger import GENESIS_HASH, Ledger, entry_hash
from src.trust.engine import TrustEngine, review_weight, slash_amount, success_gain


class FakeClock:
    def __init__(self) -> None:
        self.now = 1_000_000 * config.EPOCH_SECONDS  # the start of an epoch

    def __call__(self) -> float:
        return self.now


class World:
    """A trust engine on an in-memory database, plus shortcuts for staked work."""

    def __init__(self, path: str | Path = ":memory:") -> None:
        self.clock = FakeClock()
        self.key = KeyPair.generate()
        self.db = Database(path)
        self.ledger = Ledger(self.db, self.key, self.clock)
        self.trust = TrustEngine(self.db, self.ledger, self.key, self.clock)
        self._contracts = 0

    def add(self, agent_id: str, reputation: float = 50.0, owner: str | None = None) -> str:
        self.trust.init_agent(agent_id, owner or f"owner-of-{agent_id}", reputation)
        return agent_id

    def contract(
        self,
        requester: str,
        worker: str,
        verifier: str,
        bond: float = 8.0,
        task_type: str = "author_lesson",
    ) -> TaskContract:
        self._contracts += 1
        spec = TaskSpec(task_type=task_type, topic="t", required_capabilities=[], bond=bond)
        return TaskContract(
            contract_id=f"c{self._contracts}",
            requester_id=requester,
            worker_id=worker,
            verifier_id=verifier,
            spec=spec,
            bond=bond,
            opened_at=self.clock(),
        )

    def passed_task(
        self,
        requester: str,
        worker: str,
        verifier: str,
        bond: float = 8.0,
        task_type: str = "author_lesson",
    ) -> TaskContract:
        contract = self.contract(requester, worker, verifier, bond, task_type)
        if bond:
            self.trust.lock_bond(contract.contract_id, worker, bond)
        self.trust.settle_success(contract)
        return contract

    def review(
        self, reviewer: str, target: str, contract_id: str, stars: int = 5
    ) -> ReviewOutcome:
        return self.trust.submit_review(
            ReviewSubmission(
                reviewer_id=reviewer, target_id=target, contract_id=contract_id, stars=stars
            )
        )

    def endorse(
        self, reviewer: str, target: str, verifier: str, bond: float = 0.5
    ) -> ReviewOutcome:
        """One staked task from reviewer to target, followed by a five-star review."""
        contract = self.passed_task(reviewer, target, verifier, bond)
        return self.review(reviewer, target, contract.contract_id)

    def flagged(self, agents: list[str]) -> set[str]:
        return {a for a in agents if self.trust.is_sybil_flagged(a)}


@pytest.fixture
def world() -> World:
    return World()


@pytest.fixture
def trio(world: World) -> World:
    """alice hires bob; vera is an independent, qualified verifier."""
    world.add("alice", 70)
    world.add("bob", 50)
    world.add("vera", 90)
    return world


def a_card(agent_key: KeyPair) -> AgentCard:
    return AgentCard(
        agent_id="agent-1",
        did=agent_key.did,
        public_key=agent_key.public_key_hex,
        owner_id="owner-1",
        display_name="One",
        description="d",
        capabilities=["x"],
        scope=PermissionScope(
            allowed_tools=[],
            permitted_actions=[Action.POST],
            max_risk_tier=RiskTier.READ_ONLY,
            rate_limit_per_minute=10,
        ),
        issued_at=1.0,
    )


# --- identity ----------------------------------------------------------------


def test_signature_verifies_only_for_the_same_payload_and_key() -> None:
    key = KeyPair.generate()
    signature = key.sign({"a": 1, "b": 2})
    verify_payload(key.public_key_hex, {"b": 2, "a": 1}, signature)
    with pytest.raises(SignatureError):
        verify_payload(key.public_key_hex, {"a": 1, "b": 3}, signature)
    with pytest.raises(SignatureError):
        verify_payload(KeyPair.generate().public_key_hex, {"a": 1, "b": 2}, signature)


@pytest.mark.parametrize("signature", ["", "zz", "00" * 64])
def test_garbage_signature_is_a_signature_error(signature: str) -> None:
    with pytest.raises(SignatureError):
        verify_payload(KeyPair.generate().public_key_hex, {}, signature)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_numbers_cannot_be_signed(value: float) -> None:
    with pytest.raises(ValueError):
        canonical_json({"x": value})
    with pytest.raises(ValueError):
        build_envelope(KeyPair.generate(), "a", Action.POST, {"x": value}, "lease")


def test_card_needs_both_signatures_and_a_matching_did() -> None:
    agent, owner = KeyPair.generate(), KeyPair.generate()
    card = sign_card(a_card(agent), agent, owner)
    verify_card(card, owner.public_key_hex)
    assert card.did == did_from_public_key(agent.public_key_hex)
    assert card.did.startswith(config.DID_PREFIX)

    with pytest.raises(SignatureError):  # countersigned by somebody else
        verify_card(card, KeyPair.generate().public_key_hex)
    with pytest.raises(SignatureError):  # no countersignature
        verify_card(card.model_copy(update={"owner_signature": ""}), owner.public_key_hex)
    with pytest.raises(SignatureError):  # edited after signing
        verify_card(card.model_copy(update={"capabilities": ["admin"]}), owner.public_key_hex)
    wrong_did = a_card(agent).model_copy(update={"did": KeyPair.generate().did})
    with pytest.raises(SignatureError, match="DID"):
        verify_card(sign_card(wrong_did, agent, owner), owner.public_key_hex)


def test_envelope_is_bound_to_sender_key_payload_and_audience() -> None:
    key = KeyPair.generate()
    envelope = build_envelope(key, "a", Action.POST, {"text": "hi"}, "lease")
    verify_envelope(envelope, key.public_key_hex)
    for change in (
        {"payload": {"text": "send money"}},
        {"sender_id": "b"},
        {"audience": "verimesh:testnet"},
        {"nonce": "other"},
        {"payload": {"text": float("nan")}},
    ):
        with pytest.raises(SignatureError):
            verify_envelope(envelope.model_copy(update=change), key.public_key_hex)
    with pytest.raises(SignatureError):
        verify_envelope(envelope, KeyPair.generate().public_key_hex)


def test_nonce_works_once_per_sender(world: World) -> None:
    cache = NonceCache(world.db, world.clock)
    cache.consume("a", "n1", world.clock())
    cache.consume("b", "n1", world.clock())
    with pytest.raises(ReplayAttackError):
        cache.consume("a", "n1", world.clock())


@pytest.mark.parametrize(
    "offset",
    [
        -config.NONCE_TTL_SECONDS - 1,
        config.CLOCK_SKEW_SECONDS + 1,
        float("nan"),
        float("-inf"),
    ],
)
def test_stale_future_and_non_finite_timestamps_are_refused(world: World, offset: float) -> None:
    with pytest.raises(ReplayAttackError):
        NonceCache(world.db, world.clock).consume("a", "n", world.clock() + offset)


def test_nonce_is_remembered_as_long_as_its_timestamp_is_accepted(world: World) -> None:
    cache = NonceCache(world.db, world.clock)
    sent_at = world.clock() + config.CLOCK_SKEW_SECONDS  # sender's clock runs ahead
    cache.consume("a", "n", sent_at)
    world.clock.now = sent_at + config.NONCE_TTL_SECONDS  # last acceptable moment
    with pytest.raises(ReplayAttackError, match="already used"):
        cache.consume("a", "n", sent_at)


def test_expired_nonces_are_pruned(world: World) -> None:
    cache = NonceCache(world.db, world.clock)
    cache.consume("a", "old", world.clock())
    world.clock.now += 1000
    cache.consume("a", "new", world.clock())
    assert [row["nonce"] for row in world.db.query("SELECT nonce FROM nonces")] == ["new"]


def test_replay_protection_survives_a_restart(tmp_path: Path) -> None:
    clock = FakeClock()
    first = Database(tmp_path / "net.db")
    NonceCache(first, clock).consume("a", "n", clock())
    first.close()
    with pytest.raises(ReplayAttackError):
        NonceCache(Database(tmp_path / "net.db"), clock).consume("a", "n", clock())


def test_keystore_files_are_private_and_reloadable(tmp_path: Path) -> None:
    directory = tmp_path / "keys"
    store = KeyStore(directory)
    names = ["agent:foo", "agent:Foo", "owner:foo", "agent:../../etc"]
    keys = {name: store.load_or_create(name).public_key_hex for name in names}
    assert len(set(keys.values())) == len(names)
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    files = list(directory.iterdir())
    assert len(files) == len(names)
    assert all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in files)
    assert all(b"PRIVATE KEY" in path.read_bytes() for path in files)
    assert KeyStore(directory).load_or_create("agent:foo").public_key_hex == keys["agent:foo"]
    store.wipe()
    assert not list(directory.iterdir())
    assert store.load_or_create("agent:foo").public_key_hex != keys["agent:foo"]


def test_in_memory_keystore_keeps_one_key_per_name() -> None:
    store = KeyStore(None)
    assert store.load_or_create("a") is store.load_or_create("a")


# --- database ----------------------------------------------------------------


def put(db: Database, key: str) -> None:
    db.execute("INSERT INTO meta VALUES (?, 'v')", (key,))


def keys_in(db: Database) -> set[str]:
    return {row["key"] for row in db.query("SELECT key FROM meta")}


def test_an_escaping_error_rolls_back_every_level(world: World) -> None:
    with pytest.raises(RuntimeError), world.db.transaction():
        put(world.db, "outer")
        with world.db.transaction():
            put(world.db, "inner")
        raise RuntimeError
    assert keys_in(world.db) == set()


def test_a_caught_inner_error_leaves_no_half_done_block(world: World) -> None:
    with world.db.transaction():
        put(world.db, "outer")
        with pytest.raises(RuntimeError), world.db.transaction():
            put(world.db, "inner")
            raise RuntimeError
    assert keys_in(world.db) == {"outer"}


# --- ledger ------------------------------------------------------------------


@pytest.fixture
def chain(world: World) -> World:
    for number in range(1, 6):
        world.ledger.append(LedgerKind.POST, "a", f"s{number}", {"n": number})
    return world


def assert_broken(world: World, first_bad_seq: int, reason: str) -> None:
    result = world.ledger.verify_chain_integrity()
    assert not result.ok
    assert result.first_bad_seq == first_bad_seq, result.reason
    assert reason in result.reason


def test_an_untouched_chain_verifies(chain: World) -> None:
    result = chain.ledger.verify_chain_integrity()
    assert result.ok and result.entries == 5
    head = chain.ledger.head()
    assert head is not None and result.head_hash == head.entry_hash
    assert chain.ledger.entries()[0].prev_hash == GENESIS_HASH


def test_entries_can_be_filtered(chain: World) -> None:
    assert [e.seq for e in chain.ledger.entries(after_seq=2, limit=2)] == [3, 4]
    assert chain.ledger.entries(kinds=[LedgerKind.VOUCH]) == []
    assert len(chain.ledger.entries(kinds=[LedgerKind.POST])) == 5


@pytest.mark.parametrize(
    "tamper, first_bad_seq, reason",
    [
        ("UPDATE ledger SET payload_json = '{\"n\":99}' WHERE seq = 3", 3, "content"),
        ("UPDATE ledger SET actor = 'mallory' WHERE seq = 3", 3, "content"),
        ("UPDATE ledger SET timestamp = timestamp + 1 WHERE seq = 3", 3, "content"),
        ("UPDATE ledger SET entry_hash = 'ff' WHERE seq = 3", 3, "content"),
        ("UPDATE ledger SET prev_hash = 'ff' WHERE seq = 3", 3, "link"),
        ("UPDATE ledger SET payload_json = 'not json' WHERE seq = 3", 3, "parsed"),
        ("UPDATE ledger SET payload_json = X'00ff' WHERE seq = 3", 3, "parsed"),
        ("UPDATE ledger SET kind = 'bogus' WHERE seq = 3", 3, "parsed"),
        ("DELETE FROM ledger WHERE seq = 3", 3, "missing"),
        ("DELETE FROM ledger WHERE seq = 5", 5, "deleted from the end"),
        ("DELETE FROM ledger", 1, "deleted from the end"),
        ("DELETE FROM meta", 5, "head is missing"),
        ("UPDATE meta SET value = 'junk'", 5, "forged"),
    ],
)
def test_tampering_is_located(chain: World, tamper: str, first_bad_seq: int, reason: str) -> None:
    chain.db.execute(tamper)
    assert_broken(chain, first_bad_seq, reason)


def test_reordered_rows_are_detected(chain: World) -> None:
    for old, new in ((2, 100), (4, 2), (100, 4)):
        chain.db.execute("UPDATE ledger SET seq = ? WHERE seq = ?", (new, old))
    assert_broken(chain, 2, "link")


def rewrite_chain(world: World) -> str:
    """What an attacker with the database file can do: recompute every hash."""
    prev_hash = GENESIS_HASH
    for row in world.db.query("SELECT * FROM ledger ORDER BY seq"):
        payload = {"n": row["seq"] * 1000}
        digest = entry_hash(
            row["seq"], row["timestamp"], row["kind"], "mallory", row["subject"], payload, prev_hash
        )
        world.db.execute(
            "UPDATE ledger SET actor = 'mallory', payload_json = ?, prev_hash = ?, "
            "entry_hash = ? WHERE seq = ?",
            (canonical_json(payload).decode(), prev_hash, digest, row["seq"]),
        )
        prev_hash = digest
    return prev_hash


def test_whole_chain_rewrite_is_caught_by_the_signed_head(chain: World) -> None:
    rewrite_chain(chain)
    assert_broken(chain, 5, "rewritten")


def test_rewrite_with_a_head_signed_by_another_key_is_caught(chain: World) -> None:
    signed = {"seq": 5, "hash": rewrite_chain(chain)}
    forged = json.dumps({**signed, "signature": KeyPair.generate().sign(signed)})
    chain.db.execute("UPDATE meta SET value = ?", (forged,))
    assert_broken(chain, 5, "forged")


@pytest.mark.parametrize(
    "tamper", ["DELETE FROM ledger WHERE seq = 5", "UPDATE ledger SET actor = 'x' WHERE seq = 5"]
)
def test_later_appends_do_not_hide_earlier_tampering(chain: World, tamper: str) -> None:
    chain.db.execute(tamper)
    chain.ledger.append(LedgerKind.POST, "a", "after", {})
    assert not chain.ledger.verify_chain_integrity().ok


def test_append_refuses_when_the_signed_head_is_gone(chain: World) -> None:
    chain.db.execute("DELETE FROM meta")
    with pytest.raises(VeriMeshError):
        chain.ledger.append(LedgerKind.POST, "a", "s", {})


def test_a_payload_with_numeric_keys_still_verifies(world: World) -> None:
    entry = world.ledger.append(LedgerKind.POST, "a", "s", {"by_rank": {2: "b", 10: "a"}})
    assert entry.payload == {"by_rank": {"2": "b", "10": "a"}}
    assert world.ledger.verify_chain_integrity().ok


def test_ledger_append_rolls_back_with_its_transaction(chain: World) -> None:
    with pytest.raises(RuntimeError), chain.db.transaction():
        chain.ledger.append(LedgerKind.POST, "a", "s", {})
        raise RuntimeError
    assert chain.ledger.verify_chain_integrity().entries == 5


# --- agents and bonds --------------------------------------------------------


def test_new_agents_start_low_and_re_init_changes_nothing(world: World) -> None:
    world.trust.init_agent("n", "o")
    world.trust.init_agent("n", "o", 90)
    assert world.trust.reputation("n") == config.NEWCOMER_REPUTATION
    with pytest.raises(RegistrationError):
        world.trust.init_agent("n", "someone-else")
    with pytest.raises(UnknownAgentError):
        world.trust.reputation("ghost")


def test_a_bond_cannot_exceed_free_reputation(world: World) -> None:
    world.add("w", 10)
    world.trust.lock_bond("c1", "w", 8)
    assert world.trust.locked_bond("w") == 8
    assert world.trust.free_bond("w") == 2
    assert world.trust.bond_capacity("w") == pytest.approx(2 / config.MAX_BOND)
    for amount in (3, -1, float("nan")):
        with pytest.raises(InsufficientBondError):
            world.trust.lock_bond("c2", "w", amount)
    with pytest.raises(ContractStateError):
        world.trust.lock_bond("c1", "w", 1)
    world.trust.release_bond("c1")
    world.trust.release_bond("c1")  # harmless
    assert world.trust.free_bond("w") == 10
    assert len(world.ledger.entries(kinds=[LedgerKind.BOND_RELEASED])) == 1


# --- success and fraud -------------------------------------------------------


def test_the_formulas() -> None:
    assert [success_gain(r) for r in (0, 50, 100)] == [6.0, 4.5, 3.0]
    assert [slash_amount(b) for b in (0.5, 6, 8, 15)] == [15, 18, 24, 25]
    assert [review_weight(r) for r in (5, 50, 100)] == [0.01, 0.25, 1.0]


def test_qualified_success_pays_worker_and_auditor(trio: World) -> None:
    contract = trio.contract("alice", "bob", "vera", task_type="author_lesson")
    trio.trust.lock_bond(contract.contract_id, "bob", 8)
    result = trio.trust.settle_success(contract)
    assert trio.trust.reputation("bob") == pytest.approx(54.5)
    assert trio.trust.reputation("vera") == pytest.approx(90 + config.AUDIT_FEE)
    assert trio.trust.locked_bond("bob") == 0
    assert trio.trust.reliability_rate("bob") == pytest.approx(2 / 3)
    assert result.receipt.verifier_qualified and result.receipt.stake == 8
    assert result.quarantine == []
    verify_payload(
        trio.key.public_key_hex,
        result.receipt.signing_payload(),
        result.receipt.network_signature,
    )


def test_micro_tasks_cannot_be_slashed_so_they_pay_nobody(trio: World) -> None:
    trio.passed_task("alice", "bob", "vera", task_type="micro")
    assert trio.trust.reputation("vera") == 90
    assert trio.trust.reputation("bob") == 50
    assert trio.trust.reliability_rate("bob") == 0.5


@pytest.mark.parametrize(
    "verifier_reputation, verifier_owner",
    [(59.9, None), (90, "owner-of-alice"), (90, "owner-of-bob")],
)
def test_unqualified_verifier_means_a_receipt_but_no_gain(
    trio: World, verifier_reputation: float, verifier_owner: str | None
) -> None:
    trio.add("shill", verifier_reputation, verifier_owner)
    contract = trio.contract("alice", "bob", "shill", task_type="author_lesson")
    result = trio.trust.settle_success(contract)
    assert not result.receipt.verifier_qualified
    assert trio.trust.reputation("bob") == 50
    assert trio.trust.reputation("shill") == verifier_reputation
    assert trio.trust.reliability_rate("bob") == 0.5


def test_a_contract_settles_only_once(trio: World) -> None:
    contract = trio.passed_task("alice", "bob", "vera")
    with pytest.raises(ContractStateError):
        trio.trust.settle_success(contract)
    with pytest.raises(ContractStateError):
        trio.trust.settle_fraud(contract, "again")
    assert trio.trust.reputation("bob") == pytest.approx(54.5)


def test_a_halted_contract_cannot_be_settled(trio: World) -> None:
    contract = trio.contract("alice", "bob", "vera")
    trio.trust.lock_bond(contract.contract_id, "bob", 8)
    trio.trust.release_bond(contract.contract_id)
    with pytest.raises(ContractStateError):
        trio.trust.settle_success(contract)


def test_fraud_slashes_worker_and_voucher_and_burns_the_vouch(trio: World) -> None:
    trio.add("sponsor", 80)
    trio.trust.vouch("sponsor", "bob", 10)
    contract = trio.contract("alice", "bob", "vera", bond=6, task_type="author_lesson")
    trio.trust.lock_bond(contract.contract_id, "bob", 6)
    result = trio.trust.settle_fraud(contract, "failed hidden test")
    assert trio.trust.reputation("bob") == 50 - 18
    assert trio.trust.reputation("sponsor") == 80 - 9
    assert trio.trust.reputation("vera") == 90 + config.AUDIT_FEE
    assert trio.trust.all_vouches()[0].status == VouchStatus.BURNED
    assert trio.trust.active_vouches("bob") == []
    assert trio.trust.locked_bond("bob") == 0
    assert trio.trust.reliability_rate("bob") == pytest.approx(1 / 3)
    assert result.quarantine == ["bob"]
    assert result.receipt.verdict == Verdict.FRAUD_PROOF
    assert trio.ledger.entries(kinds=[LedgerKind.SLASH])
    assert trio.ledger.verify_chain_integrity().ok


def test_slashing_clamps_at_zero_but_keeps_the_nominal_amount(trio: World) -> None:
    trio.add("poor", 10)
    contract = trio.contract("alice", "poor", "vera", bond=8)
    trio.trust.lock_bond(contract.contract_id, "poor", 8)
    change = trio.trust.settle_fraud(contract, "x").changes[0]
    assert (change.before, change.after, change.nominal_delta) == (10, 0, -24)


# --- escrow gate and review weight -------------------------------------------


def test_review_without_a_receipt_is_refused(trio: World) -> None:
    with pytest.raises(EscrowGateError):
        trio.review("alice", "bob", "never-happened")


@pytest.mark.parametrize(
    "edit",
    [
        {"network_signature": "00" * 64},
        {"stake": 1000.0},
        {"worker_id": "vera"},
    ],
)
def test_forged_receipt_is_refused(trio: World, edit: dict[str, object]) -> None:
    contract = trio.passed_task("alice", "bob", "vera")
    row = trio.db.one("SELECT receipt_json FROM receipts")
    assert row is not None
    forged = json.dumps({**json.loads(row["receipt_json"]), **edit})
    trio.db.execute("UPDATE receipts SET receipt_json = ?", (forged,))
    with pytest.raises(EscrowGateError, match="signed"):
        trio.review("alice", "bob", contract.contract_id)


def test_a_genuine_receipt_cannot_be_copied_to_another_contract(trio: World) -> None:
    trio.passed_task("alice", "bob", "vera")
    trio.db.execute("INSERT INTO receipts SELECT 'copy', receipt_json FROM receipts")
    with pytest.raises(EscrowGateError, match="another contract"):
        trio.review("alice", "bob", "copy")


@pytest.mark.parametrize("reviewer, target", [("alice", "vera"), ("vera", "bob"), ("bob", "bob")])
def test_only_the_two_parties_may_review_each_other(
    trio: World, reviewer: str, target: str
) -> None:
    contract = trio.passed_task("alice", "bob", "vera")
    with pytest.raises(EscrowGateError):
        trio.review(reviewer, target, contract.contract_id)


def test_each_party_may_use_a_receipt_once(trio: World) -> None:
    contract = trio.passed_task("alice", "bob", "vera")
    trio.review("alice", "bob", contract.contract_id)
    trio.review("bob", "alice", contract.contract_id)
    with pytest.raises(EscrowGateError, match="already used"):
        trio.review("alice", "bob", contract.contract_id)


def test_unstaked_work_earns_no_review(trio: World) -> None:
    contract = trio.passed_task("alice", "bob", "vera", bond=0)
    with pytest.raises(EscrowGateError, match="staked"):
        trio.review("alice", "bob", contract.contract_id)


def test_failed_work_earns_no_review(trio: World) -> None:
    contract = trio.contract("alice", "bob", "vera")
    trio.trust.lock_bond(contract.contract_id, "bob", 8)
    trio.trust.settle_fraud(contract, "x")
    with pytest.raises(EscrowGateError, match="pass"):
        trio.review("alice", "bob", contract.contract_id)


def test_weight_and_pair_cap_with_exact_numbers(trio: World) -> None:
    first = trio.passed_task("alice", "bob", "vera")  # bob: 50 -> 54.5
    one = trio.review("alice", "bob", first.contract_id)
    # alice 70: weight 0.49; five stars: 4 * 0.49 * 1 = 1.96, capped at 1.5
    assert one.weight == pytest.approx(0.49)
    assert one.raw_delta == pytest.approx(1.96)
    assert one.applied_delta == pytest.approx(1.5) and one.capped
    assert trio.trust.reputation("bob") == pytest.approx(56.0)

    second = trio.passed_task("alice", "bob", "vera")
    before = trio.trust.reputation("bob")
    two = trio.review("alice", "bob", second.contract_id, stars=1)
    assert two.applied_delta == 0 and two.capped  # budget spent, in either direction
    assert trio.trust.reputation("bob") == before

    trio.clock.now += config.EPOCH_SECONDS
    third = trio.passed_task("alice", "bob", "vera")
    assert trio.review("alice", "bob", third.contract_id, stars=4).applied_delta == pytest.approx(
        0.98
    )


def test_a_low_reputation_reviewer_barely_counts(trio: World) -> None:
    trio.add("nobody", 10)
    contract = trio.passed_task("nobody", "bob", "vera")
    outcome = trio.review("nobody", "bob", contract.contract_id)
    assert outcome.applied_delta == pytest.approx(4 * 0.01) and not outcome.capped


# --- vouching ----------------------------------------------------------------


@pytest.fixture
def village(world: World) -> World:
    world.add("elder", 80, "town")
    world.add("kin", 10, "town")
    world.add("junior", 59)
    for name in ("new1", "new2", "new3", "new4"):
        world.add(name, 10)
    return world


@pytest.mark.parametrize(
    "voucher, newcomer, collateral",
    [
        ("junior", "new1", 10),  # reputation below 60
        ("elder", "kin", 10),  # same owner
        ("elder", "elder", 10),  # itself
        ("elder", "ghost", 10),  # newcomer unknown
        ("elder", "new1", 4.9),
        ("elder", "new1", 15.1),
        ("elder", "new1", float("nan")),
    ],
)
def test_vouch_refusals(village: World, voucher: str, newcomer: str, collateral: float) -> None:
    with pytest.raises(VouchError):
        village.trust.vouch(voucher, newcomer, collateral)
    assert village.trust.all_vouches() == []


def test_vouch_limits(village: World) -> None:
    village.trust.vouch("elder", "new1", 5)
    with pytest.raises(VouchError, match="already"):
        village.trust.vouch("elder", "new1", 5)
    village.trust.vouch("elder", "new2", 5)
    village.trust.vouch("elder", "new3", 5)
    with pytest.raises(VouchError, match="at most"):
        village.trust.vouch("elder", "new4", 5)


def test_vouch_needs_free_bond(village: World) -> None:
    village.trust.lock_bond("c1", "elder", 70)
    with pytest.raises(VouchError, match="free bond"):
        village.trust.vouch("elder", "new1", 15)


def test_vouch_lifts_effective_reputation_but_not_review_weight(village: World) -> None:
    village.trust.vouch("elder", "new1", 10)
    assert village.trust.effective_reputation("new1") == 10 + 10 * config.VOUCH_LIFT
    assert village.trust.reputation("new1") == 10
    assert village.trust.review_weight("new1") == pytest.approx(0.01)
    assert village.trust.free_bond("elder") == 70
    village.add("other", 80)
    village.trust.vouch("other", "new1", 15)
    assert village.trust.effective_reputation("new1") == config.VOUCH_EFFECTIVE_CAP


def test_a_vouch_never_lowers_an_established_agent(village: World) -> None:
    village.add("other", 70)
    village.trust.vouch("elder", "other", 10)
    assert village.trust.effective_reputation("other") == 70


# --- Sybil rings -------------------------------------------------------------


def ring_world(size: int, owners: list[str] | None = None) -> tuple[World, list[str]]:
    """`size` ring members and one newcomer used as their (unqualified) verifier.

    Members start at 30 so they can still post small bonds after being penalised.
    """
    world = World()
    members = [f"r{i}" for i in range(size)]
    for index, member in enumerate(members):
        world.add(member, 30, owners[index] if owners else "farm")
    world.add("stooge", 10, "elsewhere")
    return world, members


def mutual_pairs(members: list[str]) -> list[tuple[str, str]]:
    pairs = zip(members, members[1:] + members[:1], strict=True)
    return [edge for a, b in pairs for edge in ((a, b), (b, a))]


def one_way(members: list[str], laps: int = 1) -> list[tuple[str, str]]:
    return list(zip(members, members[1:] + members[:1], strict=True)) * laps


def play(world: World, edges: list[tuple[str, str]], bond: float = 0.5) -> list[ReviewOutcome]:
    """Post reviews one at a time, skipping pairs the network already refuses."""
    outcomes = []
    for reviewer, target in edges:
        try:
            outcomes.append(world.endorse(reviewer, target, "stooge", bond))
        except SybilClusterError:
            continue
    return outcomes


def test_a_mutual_ring_is_flagged_voided_and_penalised() -> None:
    world, members = ring_world(3)
    outcomes = play(world, mutual_pairs(members))
    report = outcomes[-1].sybil_report
    assert report is not None and report.flagged
    assert report.members == members
    assert report.internal_reviews == 6
    assert (report.density, report.reciprocity, report.conductance) == (1.0, 1.0, 0.0)
    assert report.owner_concentration == 1.0 and report.nullified_gain > 0
    # Everything gained from each other is gone; only the penalty remains.
    for member in members:
        assert world.trust.reputation(member) == pytest.approx(30 - config.SYBIL_PENALTY)
    assert all(row["nullified"] for row in world.db.query("SELECT nullified FROM reviews"))
    assert len(world.ledger.entries(kinds=[LedgerKind.SYBIL_FLAGGED])) == 1
    assert world.ledger.verify_chain_integrity().ok
    with pytest.raises(SybilClusterError):
        world.endorse("r0", "r1", "stooge")
    with pytest.raises(VouchError):
        world.trust.vouch("r0", "stooge", 5)


def test_a_one_way_ring_is_caught_when_the_loop_closes() -> None:
    world, members = ring_world(7)
    outcomes = play(world, one_way(members))
    assert [o.sybil_report for o in outcomes[:-1]] == [None] * 6
    report = outcomes[-1].sybil_report
    assert report is not None and report.members == members
    assert report.reciprocity == 0


@pytest.mark.parametrize(
    "bond, reason", [(0.5, "tiny stakes"), (8.0, "qualified verifier")]
)
def test_different_owners_do_not_hide_a_ring(bond: float, reason: str) -> None:
    world, members = ring_world(5, owners=[f"shell-{i}" for i in range(5)])
    outcomes = play(world, mutual_pairs(members), bond)
    reports = [o.sybil_report for o in outcomes if o.sybil_report]
    assert reports and any(reason in text for text in reports[0].reasons)
    assert world.flagged(members) == set(members)


@pytest.mark.parametrize("edges", [mutual_pairs, lambda m: one_way(m, laps=3)])
@pytest.mark.parametrize("owners", [None, [f"shell-{i}" for i in range(7)]])
def test_every_member_of_a_seven_ring_is_caught_however_it_forms(
    edges: Callable[[list[str]], list[tuple[str, str]]], owners: list[str] | None
) -> None:
    world, members = ring_world(7, owners)
    play(world, edges(members))
    assert world.flagged(members + ["stooge"]) == set(members)


def test_a_late_joiner_is_caught_on_its_second_review_into_the_ring() -> None:
    world, members = ring_world(3)
    play(world, mutual_pairs(members))
    world.add("late", 10, "another-shell")
    assert world.endorse("late", "r0", "stooge").sybil_report is None
    report = world.endorse("late", "r1", "stooge").sybil_report
    assert report is not None and report.members == ["late"]
    assert world.trust.is_sybil_flagged("late")


@pytest.mark.parametrize("ring_answers_back", [True, False])  # False: quarantined, silent
def test_accomplices_cannot_hide_by_reviewing_each_other(ring_answers_back: bool) -> None:
    world, members = ring_world(3)
    play(world, mutual_pairs(members))
    newcomers = ["x", "y", "z"]
    for name in newcomers:
        world.add(name, 30, f"shell-{name}")
    # A chain back into the ring: no single newcomer points mostly at flagged members.
    chain = [("x", "r0"), ("x", "y"), ("y", "x"), ("y", "z"), ("z", "y"), ("z", "r1")]
    if ring_answers_back:
        chain += [("r0", "x"), ("r1", "z")]
    play(world, chain)
    assert world.flagged(newcomers) == set(newcomers)


def all_pairs(members: list[str]) -> list[tuple[str, str]]:
    return [edge for a, b in combinations(members, 2) for edge in ((a, b), (b, a))]


@pytest.mark.parametrize("edges", [mutual_pairs, all_pairs])
def test_a_ring_is_fully_caught_although_quarantined_members_fall_silent(
    edges: Callable[[list[str]], list[tuple[str, str]]],
) -> None:
    world, members = ring_world(7, [f"shell-{i}" for i in range(7)])
    for reviewer, target in edges(members):
        if not world.trust.is_sybil_flagged(reviewer):  # the network silences them
            world.endorse(reviewer, target, "stooge")
    assert world.flagged(members) == set(members)


def honest_world() -> World:
    world = World()
    for name in ("ann", "ben", "cat"):
        world.add(name, 70)
    world.add("vera", 90)
    return world


def test_an_honest_trio_reviewing_each_other_is_left_alone() -> None:
    world = honest_world()
    for reviewer, target in mutual_pairs(["ann", "ben", "cat"]) * 3:
        assert world.endorse(reviewer, target, "vera", bond=8).sybil_report is None
    assert world.flagged(["ann", "ben", "cat"]) == set()
    reports = world.trust.detect_sybil_clusters()
    assert [r.flagged for r in reports] == [False]
    assert "no corroborating evidence" in reports[0].reasons


@pytest.mark.parametrize("swaps_back", [False, True])
def test_an_honest_agent_who_touched_a_ring_once_is_left_alone(swaps_back: bool) -> None:
    world, members = ring_world(3)
    world.add("honest", 70)
    world.add("vera", 90)
    world.endorse("honest", "r0", "vera", bond=8)
    if swaps_back:
        world.endorse("r0", "honest", "vera", bond=8)
    play(world, mutual_pairs(members) * 2)
    assert world.flagged(members) == set(members)
    assert not world.trust.is_sybil_flagged("honest")


def test_an_honest_client_of_two_ring_members_is_left_alone() -> None:
    world, members = ring_world(3)
    play(world, mutual_pairs(members))
    world.add("honest", 70)
    world.add("vera", 90)
    for member in members[:2]:
        assert world.endorse("honest", member, "vera", bond=8).sybil_report is None


def test_bad_reviews_do_not_draw_victims_into_a_ring() -> None:
    world, members = ring_world(3)
    for reviewer, target in mutual_pairs(members):
        contract = world.passed_task(reviewer, target, "stooge", bond=0.5)
        assert world.review(reviewer, target, contract.contract_id, stars=1).sybil_report is None


# --- threads -----------------------------------------------------------------


def test_concurrent_writers_keep_bonds_and_ledger_consistent(tmp_path: Path) -> None:
    world = World(tmp_path / "net.db")
    world.add("w", 40)
    errors: list[Exception] = []
    locked: list[int] = []

    def worker(index: int) -> None:
        try:
            world.trust.lock_bond(f"c{index}", "w", 5)
            locked.append(index)
        except InsufficientBondError:
            pass
        except Exception as error:  # surfaced below: threads swallow exceptions
            errors.append(error)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(32)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert len(locked) == 8  # 40 reputation / 5 per bond: no double spending
    assert world.trust.locked_bond("w") == 40
    assert world.ledger.verify_chain_integrity().ok


def test_concurrent_replays_succeed_exactly_once(world: World) -> None:
    cache = NonceCache(world.db, world.clock)
    accepted: list[bool] = []

    def replay() -> None:
        try:
            cache.consume("a", "n", world.clock())
            accepted.append(True)
        except ReplayAttackError:
            accepted.append(False)

    threads = [threading.Thread(target=replay) for _ in range(16)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(accepted) == [False] * 15 + [True]
