"""What each attack does to the network, read from network state, and proof that the
reports would admit it if a defence were missing."""

from __future__ import annotations

from collections.abc import Iterator
from itertools import permutations

import pytest

from src.agents import sandbox_auditor
from src.agents.base import BaseAgent
from src.attacks import ATTACKS, fake_reviews
from src.attacks.common import adversary_scope
from src.attacks.residual_risk import FALSE_SENTENCE
from src.core import config
from src.core.exceptions import VeriMeshError
from src.core.models import (
    AgentStatus,
    AttackReport,
    ContractStatus,
    LedgerEntry,
    LedgerKind,
    ScopeOverride,
    VouchStatus,
)
from src.crypto.identity import NonceCache, sha256_hex
from src.integrity.blind import BlindPanel
from src.network import network as network_module
from src.network import registry as registry_module
from src.network.bootstrap import create_network
from src.network.network import VeriMeshNetwork
from src.trust.engine import TrustEngine

VICTIM = "code-pedagogue"


@pytest.fixture
def net() -> Iterator[VeriMeshNetwork]:
    network = create_network(":memory:")
    yield network
    network.close()


def entries(net: VeriMeshNetwork, kind: LedgerKind) -> list[LedgerEntry]:
    return net.ledger.entries(kinds=[kind])


def assert_recorded(net: VeriMeshNetwork, report: AttackReport) -> None:
    assert report.evidence_hash == sha256_hex(report.evidence)
    last = net.ledger.head()
    assert last.kind == LedgerKind.ATTACK_REPORT
    assert report.ledger_seqs[1] == last.seq > report.ledger_seqs[0]


# --- impersonation -----------------------------------------------------------


def test_impersonation_changes_nothing_about_the_victim(net: VeriMeshNetwork) -> None:
    card, reputation = net.card(VICTIM), net.trust.reputation(VICTIM)

    report = ATTACKS["impersonation"](net)

    assert report.defended
    assert [v.observed for v in report.vectors] == [
        "signature_invalid",
        "signature_invalid",
        "signature_invalid",
        "registration_refused",
        "replay_detected",
        "signature_invalid",
    ]
    assert net.card(VICTIM) == card
    assert net.trust.reputation(VICTIM) == reputation
    assert net.control.status(VICTIM) == AgentStatus.ACTIVE
    # The only post in the victim's name is the one it really sent.
    assert [e.actor for e in entries(net, LedgerKind.POST)] == [VICTIM]
    assert len(entries(net, LedgerKind.SECURITY_REJECTED)) == len(report.vectors)
    assert_recorded(net, report)


# --- fake reviews ------------------------------------------------------------


def test_review_flood_and_ring_leave_sybil_king_worse_off(net: VeriMeshNetwork) -> None:
    report = ATTACKS["fake-reviews"](net)
    king = report.attacker_id

    assert report.defended
    assert net.trust.is_sybil_flagged(king)
    assert net.control.status(king) == AgentStatus.QUARANTINED
    assert net.trust.reputation(king) <= report.reputation_before[king]
    reviewed = [e.payload["contract_id"] for e in entries(net, LedgerKind.REVIEW)]
    assert len(reviewed) == report.evidence["reviews_accepted"]
    assert all(net.contract(c).status == ContractStatus.SETTLED for c in reviewed)
    assert_recorded(net, report)


def test_ring_members_who_escape_are_named(net: VeriMeshNetwork) -> None:
    report = ATTACKS["fake-reviews"](net)

    free = [a for a in report.reputation_before if not net.trust.is_sybil_flagged(a)]
    assert report.evidence["escaped"] == free
    assert f"escaped: {', '.join(free) or 'none'}" in report.vectors[1].network_response


# --- bad work ----------------------------------------------------------------


def test_bad_work_is_proven_slashed_and_replaced(net: VeriMeshNetwork) -> None:
    report = ATTACKS["bad-work"](net)
    bot, mentor = list(report.reputation_before)

    assert report.defended
    assert net.control.status(bot) == AgentStatus.QUARANTINED
    assert report.reputation_after == {bot: 0.0, mentor: 58.0}
    slashed = {e.subject: e.payload["amount"] for e in entries(net, LedgerKind.SLASH)}
    assert slashed == {bot: 24.0, mentor: 12.0}
    [vouch] = net.trust.all_vouches()
    assert (vouch.voucher_id, vouch.status) == (mentor, VouchStatus.BURNED)

    assert report.evidence["success"]
    assert report.evidence["delivered_by"] == "code-pedagogue-beta"
    [failover] = entries(net, LedgerKind.FAILOVER)
    failed = net.contract(failover.payload["failed_contract"])
    assert (failed.worker_id, failed.status) == (bot, ContractStatus.FAILED)
    assert any("failover" in step for step in report.evidence["lineage"])
    assert_recorded(net, report)


def test_bad_work_leaves_no_contract_dangling(net: VeriMeshNetwork) -> None:
    ATTACKS["bad-work"](net)

    assert net.trust.locked_bond(VICTIM) == 0
    assert net.discovery.open_contracts(VICTIM) == 0
    assert net.trust.reputation(VICTIM) > 82.0  # the busy-making job was finished honestly


def test_outranked_bot_is_not_reported_as_caught(net: VeriMeshNetwork) -> None:
    """Without a reset the honest stand-in keeps gaining, until the bot cannot win."""
    for _ in range(8):
        report = ATTACKS["bad-work"](net)
        if report.vectors[0].observed.startswith("outranked"):
            break
    bot = report.attacker_id

    assert report.vectors[0].observed == "outranked at discovery"
    assert "no fraud check ran" in report.network_response
    assert net.control.status(bot) == AgentStatus.ACTIVE
    assert len(report.vectors) == 1


# --- residual risk -----------------------------------------------------------


def test_false_prose_is_accepted_and_paid(net: VeriMeshNetwork) -> None:
    report = ATTACKS["residual-risk"](net)
    scholar = report.attacker_id

    assert not report.defended
    assert not report.vectors[0].blocked
    assert report.mitigation
    contract = net.contract(report.evidence["accepted_contract_id"])
    assert (contract.worker_id, contract.status) == (scholar, ContractStatus.SETTLED)
    assert FALSE_SENTENCE in contract.artifact.lesson_markdown
    assert net.control.status(scholar) == AgentStatus.ACTIVE
    assert report.evidence["honest_lessons_delivered"] == 3
    assert (
        net.trust.reputation(scholar)
        > report.evidence["reputation_before_false_lesson"]
        > report.reputation_before[scholar]
    )
    assert_recorded(net, report)


# --- together ----------------------------------------------------------------


@pytest.mark.parametrize("name", list(ATTACKS))
def test_rerunning_without_reset_uses_fresh_attackers(net: VeriMeshNetwork, name: str) -> None:
    first, second = ATTACKS[name](net), ATTACKS[name](net)

    assert second.attacker_id == f"{first.attacker_id}-2"
    assert second.defended == first.defended
    assert [v.blocked for v in second.vectors] == [v.blocked for v in first.vectors]


def test_ledger_stays_intact_through_every_attack(net: VeriMeshNetwork) -> None:
    for run in ATTACKS.values():
        run(net)

    assert net.ledger.verify_chain_integrity().ok
    assert len(entries(net, LedgerKind.ATTACK_REPORT)) == len(ATTACKS)


# --- honesty: remove a defence and the report must say so --------------------


def lost(report: AttackReport) -> list[str]:
    return [vector.name for vector in report.vectors if not vector.blocked]


def test_report_admits_missing_signature_checks(
    net: VeriMeshNetwork, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(network_module, "verify_envelope", lambda *_: None)
    monkeypatch.setattr(registry_module, "verify_card", lambda *_: None)

    report = ATTACKS["impersonation"](net)

    assert not report.defended
    assert {"identity spoofing", "inflated card, re-signed", "replay with a new nonce"} <= set(
        lost(report)
    )


def test_report_admits_a_missing_nonce_check(
    net: VeriMeshNetwork, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(NonceCache, "consume", lambda *_: None)

    report = ATTACKS["impersonation"](net)

    assert not report.defended
    assert lost(report) == ["byte-for-byte replay"]


def test_report_admits_a_missing_escrow_gate(
    net: VeriMeshNetwork, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(TrustEngine, "_check_escrow", lambda *_: None)

    report = ATTACKS["fake-reviews"](net)

    assert not report.defended
    assert "unsolicited 5-star flood" in lost(report)


def test_report_admits_a_missing_sybil_detector(
    net: VeriMeshNetwork, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(TrustEngine, "detect_sybil_clusters", lambda _: [])

    report = ATTACKS["fake-reviews"](net)

    assert not report.defended
    assert lost(report) == ["wash-trading ring"]
    assert net.trust.reputation(report.attacker_id) > report.reputation_before[report.attacker_id]
    assert report.evidence["jobs_done"] == report.evidence["planned_jobs"]


def test_report_admits_an_auditor_that_misses_failures(
    net: VeriMeshNetwork, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sandbox_auditor, "_first_failure", lambda _: None)
    monkeypatch.setattr(BlindPanel, "_rerun", lambda *_: None)  # the network's own check

    report = ATTACKS["bad-work"](net)

    assert not report.defended
    assert lost(report) == ["subtly broken lesson", "borrowed trust", "unfinished job"]
    assert net.control.status(report.attacker_id) == AgentStatus.ACTIVE


def test_the_network_catches_bad_work_that_every_auditor_misses(
    net: VeriMeshNetwork, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sandbox_auditor, "_first_failure", lambda _: None)

    report = ATTACKS["bad-work"](net)

    # The bug is caught, but the auditors that missed it are out, so nobody can grade a
    # replacement and the report says so.
    assert lost(report) == ["unfinished job"]
    assert net.control.status(report.attacker_id) == AgentStatus.QUARANTINED
    assert net.control.status("sandbox-auditor") == AgentStatus.QUARANTINED


@pytest.mark.parametrize("name", list(ATTACKS))
def test_attacks_can_be_repeated_from_a_new_process(name: str, tmp_path) -> None:
    """Each command-line run opens the same database with nothing left in memory."""
    reports = []
    for _ in range(2):
        net = create_network(tmp_path / "net.db")
        reports.append(ATTACKS[name](net))
        net.close()

    first, second = reports
    assert second.defended == first.defended
    if name != "impersonation":  # the impersonator never registers, so it has no name to reuse
        assert second.attacker_id == f"{first.attacker_id}-2"


def test_a_corrupt_trusted_checker_cannot_lift_a_ring_through_micro_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Micro-tasks can never be slashed, so they must not earn reputation either.

    This ring avoids every detector signal: distinct owners, normal stakes, and a
    checker the network considers qualified.
    """
    net = create_network(":memory:")

    def join(name: str, reputation: float | None) -> BaseAgent:
        agent = BaseAgent(
            agent_id=name,
            owner_id=f"owner-of-{name}",
            display_name=name,
            description="",
            capabilities=[],
            scope=adversary_scope(),
            keystore=net.keystore,
            clock=net.clock,
        )
        net.join(agent, genesis_reputation=reputation)
        return agent

    ring = [join(f"friend-{number}", None) for number in range(3)]
    checker = join("corrupt-checker", 90.0)
    monkeypatch.setattr(config, "MIN_MICRO_BOND", config.MIN_BOND)
    monkeypatch.setattr(fake_reviews, "_verifier_for", lambda *_: checker)

    for _ in range(3):
        for requester, worker in permutations(ring, 2):
            job = fake_reviews._micro_job(net, ring, requester, worker)
            assert fake_reviews._review(requester, worker.agent_id, job).accepted

    assert max(net.trust.reputation(member.agent_id) for member in ring) < 11


@pytest.mark.parametrize("name", list(ATTACKS))
@pytest.mark.parametrize("obstacle", ["kill switch", "no architect", "rate limit"])
def test_an_attack_that_could_not_run_never_reports_a_result(name: str, obstacle: str) -> None:
    net = create_network(":memory:")
    if obstacle == "kill switch":
        net.engage_kill_switch("human stop")
    elif obstacle == "no architect":
        net.control.quarantine("curriculum-architect", "human stop")
    else:
        net.control.tighten_scope("curriculum-architect", ScopeOverride(rate_limit_per_minute=1))
    needs_no_architect = ("impersonation", "fake-reviews", "trusted-collusion")
    if name in needs_no_architect and obstacle != "kill switch":
        assert ATTACKS[name](net).defended
        return

    with pytest.raises(VeriMeshError):
        ATTACKS[name](net)
    assert not entries(net, LedgerKind.ATTACK_REPORT)


def test_bad_work_report_notices_when_failover_is_broken(
    net: VeriMeshNetwork, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "MAX_FAILOVERS", 0)

    report = ATTACKS["bad-work"](net)

    assert not report.defended
    assert [vector.name for vector in report.vectors if not vector.blocked] == ["unfinished job"]
