"""Blind audits, verifiable draws and canaries, checked against network state."""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from src.agents.sandbox import run_tests, static_safety_check
from src.agents.sandbox_auditor import SandboxAuditor
from src.agents.topics import TOPICS
from src.attacks import semantic_drift, trusted_collusion
from src.core import config
from src.core.exceptions import KillSwitchActiveError, SignatureError
from src.core.models import (
    Action,
    AgentStatus,
    ContractStatus,
    LedgerKind,
    RiskTier,
    Verdict,
)
from src.crypto.identity import KeyPair
from src.integrity import mutants, vrf
from src.integrity.blind import BlindPanel
from src.network.bootstrap import create_network
from src.network.network import VeriMeshNetwork
from src.network.workflow import author_spec

AUTHOR = "code-pedagogue"
AUDITOR = "sandbox-auditor"


@pytest.fixture
def net() -> Iterator[VeriMeshNetwork]:
    network = create_network(":memory:")
    yield network
    network.close()


def submitted(net: VeriMeshNetwork, worker: str = AUTHOR, verifier: str = AUDITOR):
    architect, author = net.agent("curriculum-architect"), net.agent(worker)
    lesson, hidden = architect.design_lesson("binary_search")
    spec = author_spec("binary_search", preferred=[], excluded=[])
    contract = architect.send(
        Action.OPEN_CONTRACT,
        {
            "worker_id": worker,
            "spec": spec.model_dump(mode="json"),
            "lesson": lesson.model_dump(mode="json"),
        },
    )
    contract = author.send(Action.ACCEPT_CONTRACT, {"contract_id": contract.contract_id})
    artifact = author.do_work(contract)
    author.send(
        Action.SUBMIT_WORK,
        {"contract_id": contract.contract_id, "artifact": artifact.model_dump(mode="json")},
    )
    contract = architect.send(
        Action.ASSIGN_VERIFIER,
        {
            "contract_id": contract.contract_id,
            "verifier_id": verifier,
            "hidden_tests": hidden.model_dump(mode="json"),
        },
    )
    return contract, hidden


def settle(net: VeriMeshNetwork, contract, hidden):
    auditor = net.agent(contract.verifier_id)
    receipt = auditor.audit(contract, hidden)
    return auditor.send(Action.SUBMIT_VERDICT, {"receipt": receipt.model_dump(mode="json")})


# --- the draw ----------------------------------------------------------------


def test_a_draw_verifies_and_any_tampering_is_caught() -> None:
    key, pool = KeyPair.generate(), [f"a{n}" for n in range(8)]
    draw = vrf.draw(key, "task", "seed", pool, 2)
    vrf.verify_draw(draw, key.public_key_hex)
    assert len(draw.chosen) == 2
    unchosen = [a for a in draw.pool if a not in draw.chosen]
    for change in (
        {"epoch_seed": "other"},
        {"task_id": "other"},
        {"chosen": unchosen[:2]},
        {"output": "0" * 64},
        {"pool": draw.pool[::-1]},
    ):
        with pytest.raises(SignatureError):
            vrf.verify_draw(draw.model_copy(update=change))
    with pytest.raises(SignatureError):
        vrf.verify_draw(draw, KeyPair.generate().public_key_hex)


def test_the_draw_depends_on_the_key_and_on_the_seed() -> None:
    key, pool = KeyPair.generate(), [f"a{n}" for n in range(8)]
    first = vrf.draw(key, "task", "seed", pool, 8)
    assert first == vrf.draw(key, "task", "seed", pool, 8)
    assert first.output != vrf.draw(key, "task", "later-seed", pool, 8).output
    assert first.output != vrf.draw(KeyPair.generate(), "task", "seed", pool, 8).output


# --- the blind audit ---------------------------------------------------------


def test_an_honest_pass_is_confirmed_and_nobody_is_punished(net: VeriMeshNetwork) -> None:
    contract, hidden = submitted(net)
    result = settle(net, contract, hidden)

    assert result.verdict is Verdict.PASS and result.quarantine == []
    assert result.dual.final_verdict is Verdict.PASS
    vrf.verify_draw(result.dual.draw, net.network_public_key)
    entry = net.ledger.entries(kinds=[LedgerKind.BLIND_AUDIT])[0]
    assert entry.payload["draw"]["chosen"] == result.dual.draw.chosen
    assert net.trust.reputation(AUDITOR) == pytest.approx(90.0 + config.AUDIT_FEE)


def test_blind_auditors_share_no_owner_with_any_party(net: VeriMeshNetwork) -> None:
    contract, _ = submitted(net, worker="code-pedagogue-beta")
    assert net.orchestrator._panel.eligible(contract) == ["opentutor-qa"]
    contract, _ = submitted(net)  # the only other auditor shares the worker's owner
    assert net.orchestrator._panel.eligible(contract) == []


def test_the_network_re_runs_the_tests_when_nobody_independent_is_left(
    net: VeriMeshNetwork,
) -> None:
    result = settle(net, *submitted(net))
    assert [v.source for v in result.dual.votes] == ["assigned", "network"]


def test_the_attack_is_disproved_and_the_checker_punished(net: VeriMeshNetwork) -> None:
    report = trusted_collusion.run(net)

    assert report.defended
    assert report.evidence["jobs_attempted"] == 1
    assert report.evidence["forged_passes_accepted"] == 0
    assert report.reputation_after[report.attacker_id] == 70 - config.FALSE_ATTESTATION_SLASH
    assert net.control.status(report.attacker_id) is AgentStatus.QUARANTINED
    assert net.control.status("protege-1") is AgentStatus.QUARANTINED
    assert max(report.evidence["peak"].values()) == config.NEWCOMER_REPUTATION


def test_without_the_blind_audit_the_attack_works_and_is_reported(
    net: VeriMeshNetwork, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.integrity.blind import SecondLook

    monkeypatch.setattr(BlindPanel, "look", lambda *_: SecondLook(draw=None))

    report = trusted_collusion.run(net, rounds=3)

    assert not report.defended
    assert max(report.evidence["peak"].values()) > config.NEWCOMER_REPUTATION


def test_a_kill_switch_during_the_blind_audit_settles_nothing(
    net: VeriMeshNetwork, monkeypatch: pytest.MonkeyPatch
) -> None:
    contract, hidden = submitted(net, worker="code-pedagogue-beta")
    auditor = net.agent(AUDITOR)
    receipt = auditor.audit(contract, hidden)
    audit = SandboxAuditor.audit

    def audit_then_stop(self: SandboxAuditor, *args):
        result = audit(self, *args)
        net.engage_kill_switch("human stop")
        return result

    monkeypatch.setattr(SandboxAuditor, "audit", audit_then_stop)
    with pytest.raises(KillSwitchActiveError):
        auditor.send(Action.SUBMIT_VERDICT, {"receipt": receipt.model_dump(mode="json")})

    assert net.contract(contract.contract_id).status is ContractStatus.HALTED
    assert net.ledger.entries(kinds=[LedgerKind.SETTLED, LedgerKind.SLASH]) == []


# --- canaries and mutants ----------------------------------------------------


class RubberStamp(SandboxAuditor):
    def audit(self, contract, hidden_suite, abort_check=None):
        receipt = super().audit(contract, hidden_suite, abort_check)
        receipt.verdict, receipt.fraud_proof = Verdict.PASS, None
        receipt.signature = self.key.sign(receipt.signing_payload())
        return receipt


def test_a_canary_catches_a_rubber_stamper_and_spares_an_honest_auditor(
    net: VeriMeshNetwork,
) -> None:
    honest = net.integrity.run_canary(AUDITOR, subtlety=0.9)
    assert not honest.caught and honest.truth is Verdict.FRAUD_PROOF
    assert net.control.status(AUDITOR) is AgentStatus.ACTIVE

    base = net.agent("opentutor-qa")
    base.__class__ = RubberStamp  # same keys and card, lazier grading
    caught = net.integrity.run_canary("opentutor-qa", subtlety=0.9)

    assert caught.caught and caught.observed is Verdict.PASS
    assert net.control.status("opentutor-qa") is AgentStatus.QUARANTINED
    assert net.trust.reputation("opentutor-qa") == 78 - config.FALSE_ATTESTATION_SLASH
    logged = net.ledger.entries(kinds=[LedgerKind.CANARY])[-1].payload
    assert logged["caught"] and logged["mutant"] == caught.mutant


def test_canaries_follow_verdicts_only_when_switched_on(net: VeriMeshNetwork) -> None:
    settle(net, *submitted(net))
    assert net.integrity.canary_rate == 0 and not net.ledger.entries(kinds=[LedgerKind.CANARY])
    net.integrity.canary_rate = 1.0
    settle(net, *submitted(net))
    assert len(net.ledger.entries(kinds=[LedgerKind.CANARY])) == 1


@pytest.mark.parametrize("mutant", mutants.MUTANTS, ids=lambda m: m.name)
def test_every_mutant_is_bad_and_its_subtlety_is_measured(mutant: mutants.Mutant) -> None:
    topic = TOPICS[mutant.topic]
    tests = [*topic.public_tests, *topic.hidden_tests]
    assert static_safety_check(mutant.code) == []
    results = run_tests(mutant.code, topic.function_name, tests).results
    assert sum(r.passed for r in results) / len(tests) == pytest.approx(mutant.subtlety)
    assert mutant.subtlety < 1


# --- requirements ------------------------------------------------------------


def test_a_requester_cannot_ask_for_less_than_writing_a_lesson_takes(
    net: VeriMeshNetwork,
) -> None:
    contract, _ = submitted(net)
    stripped = contract.model_copy(
        update={
            "spec": contract.spec.model_copy(
                update={"required_tools": [], "max_risk_tier": RiskTier.READ_ONLY}
            )
        }
    )
    net.orchestrator._save(stripped)
    tools, risk = net.orchestrator.requirements(
        Action.SUBMIT_WORK, {"contract_id": contract.contract_id}
    )
    assert list(tools) == ["content_authoring"] and risk is RiskTier.PRODUCE_CONTENT


def test_a_first_false_claim_costs_the_stake_and_a_second_ends_the_career() -> None:
    """The claim reader can misread, so one finding must not destroy an honest author."""
    net = create_network(":memory:")
    author, specialty = semantic_drift.recruit(
        net, "careless-writer", "Careless Writer", semantic_drift.UNSORTED_SENTENCE
    )
    outcomes = []
    for _ in range(2):
        before = net.trust.reputation(author)
        result = net.run_teamwork("binary_search", preferred_capabilities=[specialty])
        assert author in {contract.worker_id for contract in result.contracts}
        lost = before - net.trust.reputation(author)
        outcomes.append((round(lost, 2), net.control.status(author).value))

    # The first failure raised the next quoted stake, so three times it meets the cap.
    assert outcomes == [(8.0, "active"), (config.SLASH_MAX, "quarantined")]
