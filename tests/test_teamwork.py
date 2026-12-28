"""How honest teamwork behaves, and how the network reacts when it goes wrong."""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from collections.abc import Callable, Iterator

import pytest

from src.agents.base import BaseAgent, DeterministicStrategy, LLMStrategy
from src.agents.code_pedagogue import CAPABILITIES, SCOPE, CodePedagogue
from src.agents.sandbox import (
    SANDBOX_EXEC,
    SANDBOX_PROFILE,
    run_tests,
    static_safety_check,
)
from src.agents.sandbox_auditor import SandboxAuditor
from src.agents.topics import TOPICS, UnknownTopicError
from src.core import config
from src.core.exceptions import (
    ContractStateError,
    FraudProofRejectedError,
    InsufficientBondError,
    KillSwitchActiveError,
    LeaseRevokedError,
    NoEligibleAgentError,
    RateLimitError,
    RegistrationError,
    ReplayAttackError,
    ScopeViolationError,
    SeparationOfDutiesError,
    StandingError,
    UnknownAgentError,
)
from src.core.models import (
    Action,
    AgentStatus,
    ContractStatus,
    FraudProof,
    LedgerKind,
    LessonArtifact,
    LessonContract,
    LessonDraft,
    PermissionScope,
    RiskTier,
    ScopeOverride,
    TaskSpec,
    TestCase,
    Verdict,
    VerificationReceipt,
)
from src.crypto.identity import KeyPair, build_envelope, sha256_hex
from src.network.bootstrap import create_network
from src.network.network import VeriMeshNetwork
from src.network.workflow import author_spec

AUTHOR, BETA = "code-pedagogue", "code-pedagogue-beta"
ARCHITECT, AUDITOR, CONFLICTED = "curriculum-architect", "sandbox-auditor", "opentutor-qa"

OFF_BY_ONE = """\
def binary_search(values, target):
    low, high = 0, len(values) - 1
    while low < high:
        mid = (low + high) // 2
        if values[mid] == target:
            return mid
        if values[mid] < target:
            low = mid + 1
        else:
            high = mid
    return -1
"""
SPIN = "def binary_search(values, target):\n    while True:\n        pass\n"


@pytest.fixture
def net() -> Iterator[VeriMeshNetwork]:
    network = create_network(":memory:")
    yield network
    network.close()


class FixedCode:
    """A strategy that hands in the given source instead of the reference."""

    def __init__(self, code: str, before: Callable[[], None] | None = None) -> None:
        self.code = code
        self.before = before

    def produce(self, lesson: LessonContract) -> LessonDraft:
        if self.before:
            self.before()
        draft = DeterministicStrategy().produce(lesson)
        return draft.model_copy(update={"reference_code": self.code})


def use_code(
    net: VeriMeshNetwork, agent_id: str, code: str, before: Callable[[], None] | None = None
) -> None:
    net.agent(agent_id).strategy = FixedCode(code, before)


def reputations(net: VeriMeshNetwork) -> dict[str, float]:
    return {view.card.agent_id: view.reputation for view in net.snapshot().agents}


def kinds(net: VeriMeshNetwork) -> list[LedgerKind]:
    return [entry.kind for entry in net.ledger.entries()]


def submitted_contract(
    net: VeriMeshNetwork, verifier: str | None = AUDITOR, code: str | None = None
):
    """Drive the honest steps by hand up to the point where a verdict is due."""
    if code:
        use_code(net, AUTHOR, code)
    architect, author = net.agent(ARCHITECT), net.agent(AUTHOR)
    lesson, hidden = architect.design_lesson("binary_search")
    contract = architect.send(
        Action.OPEN_CONTRACT,
        {
            "worker_id": AUTHOR,
            "spec": author_spec("binary_search", (), ()).model_dump(mode="json"),
            "lesson": lesson.model_dump(mode="json"),
        },
    )
    contract = author.send(Action.ACCEPT_CONTRACT, {"contract_id": contract.contract_id})
    artifact = author.do_work(contract)
    contract = author.send(
        Action.SUBMIT_WORK,
        {"contract_id": contract.contract_id, "artifact": artifact.model_dump(mode="json")},
    )
    if verifier:
        contract = assign(net, contract.contract_id, verifier, hidden)
    return contract, hidden


def assign(net: VeriMeshNetwork, contract_id: str, verifier: str, hidden):
    return net.agent(ARCHITECT).send(
        Action.ASSIGN_VERIFIER,
        {
            "contract_id": contract_id,
            "verifier_id": verifier,
            "hidden_tests": hidden.model_dump(mode="json"),
        },
    )


def send_verdict(net: VeriMeshNetwork, receipt: VerificationReceipt):
    return net.agent(AUDITOR).send(
        Action.SUBMIT_VERDICT, {"receipt": receipt.model_dump(mode="json")}
    )


# --- Honest teamwork ---------------------------------------------------------


@pytest.mark.parametrize("topic", sorted(TOPICS))
def test_three_owners_deliver_a_verified_lesson(net: VeriMeshNetwork, topic: str) -> None:
    result = net.run_teamwork(topic)

    assert result.success and not result.halted and result.failovers == 0
    team = [result.architect_id, result.author_id, result.auditor_id]
    assert team == [ARCHITECT, AUTHOR, AUDITOR]
    assert len({net.card(agent_id).owner_id for agent_id in team}) == 3
    assert result.receipts[0].verdict is Verdict.PASS
    assert all(test.passed for test in result.receipts[0].test_results)
    assert result.contracts[0].status is ContractStatus.SETTLED
    assert net.ledger.verify_chain_integrity().ok


def test_success_pays_author_and_auditor_and_returns_the_stake(net: VeriMeshNetwork) -> None:
    net.run_teamwork("binary_search")

    spread = config.SUCCESS_GAIN_MAX - config.SUCCESS_GAIN_MIN
    gain = config.SUCCESS_GAIN_MAX - spread * 0.82
    after = reputations(net)
    assert after[AUTHOR] == pytest.approx(82 + gain + config.REVIEW_PAIR_CAP)
    assert after[AUDITOR] == pytest.approx(90 + config.AUDIT_FEE)
    assert after[ARCHITECT] == 75
    assert net.trust.locked_bond(AUTHOR) == 0
    assert {LedgerKind.BOND_LOCKED, LedgerKind.BOND_RELEASED, LedgerKind.REVIEW} <= set(kinds(net))


def test_decision_trace_shows_why_each_candidate_won_or_lost(net: VeriMeshNetwork) -> None:
    author_choice, auditor_choice = net.run_teamwork("merge_sort").decisions

    assert author_choice.chosen_agent_id == AUTHOR
    assert [c.agent_id for c in author_choice.candidates if c.eligible] == [AUTHOR, BETA]
    assert auditor_choice.chosen_agent_id == AUDITOR
    assert [c.agent_id for c in auditor_choice.candidates if c.eligible] == [AUDITOR]
    rejected = next(c for c in auditor_choice.candidates if c.agent_id == CONFLICTED)
    assert [reason.split(":")[0] for reason in rejected.exclusion_reasons] == ["OWNER_CONFLICT"]
    assert "Chose sandbox-auditor" in auditor_choice.rationale
    assert "opentutor-qa was not considered: shares owner" in auditor_choice.rationale
    assert "code-pedagogue-beta also qualified but ranked lower" in author_choice.rationale


def test_a_preferred_capability_changes_the_fit_score(net: VeriMeshNetwork) -> None:
    spec = author_spec("merge_sort", ["video.production"], ())

    decision = net.discovery.discover(ARCHITECT, spec)

    assert decision.candidates[0].capability_fit == config.CAPABILITY_REQUIRED_SHARE


def test_unknown_topic_is_named_with_the_valid_ones(net: VeriMeshNetwork) -> None:
    with pytest.raises(UnknownTopicError, match="binary_search, dijkstra"):
        net.run_teamwork("quantum_sort")


# --- Discovery exclusions ----------------------------------------------------


def codes(net: VeriMeshNetwork, spec: TaskSpec) -> dict[str, set[str]]:
    try:
        decision = net.discovery.discover(ARCHITECT, spec)
    except NoEligibleAgentError as error:
        decision = error.decision
    return {
        c.agent_id: {reason.split(":")[0] for reason in c.exclusion_reasons}
        for c in decision.candidates
    }


def test_every_reason_that_applies_is_recorded(net: VeriMeshNetwork) -> None:
    spec = author_spec("merge_sort", (), [BETA])
    spec.exclude_owner_ids = ["CivicCode-Guild"]
    spec.min_trust_score = 70

    found = codes(net, spec)

    assert found[BETA] == {"EXCLUDED", "OWNER_CONFLICT", "BELOW_MIN_TRUST"}
    assert {"SELF", "MISSING_CAPABILITY", "MISSING_SCOPE"} <= found[ARCHITECT]
    assert {"MISSING_CAPABILITY", "OVER_SCOPED"} <= found[AUDITOR]
    assert found[AUTHOR] == set()


def test_quarantine_capacity_bond_and_ring_flags_exclude(net: VeriMeshNetwork) -> None:
    submitted_contract(net, verifier=None)  # AUTHOR now has its one slot taken
    net.control.quarantine(BETA, "test")
    net.db.execute("INSERT INTO sybil_flags VALUES (?, '{}', 0)", (CONFLICTED,))
    spec = author_spec("merge_sort", (), ())

    found = codes(net, spec)
    assert found[AUTHOR] == {"AT_CAPACITY"}
    assert found[BETA] == {"NOT_ACTIVE", "NO_LEASE"}
    assert "SYBIL_FLAGGED" in found[CONFLICTED]

    spec.bond = 1000
    assert "INSUFFICIENT_BOND" in codes(net, spec)[AUTHOR]


def test_a_tampered_card_is_excluded(net: VeriMeshNetwork) -> None:
    forged = net.card(BETA).model_copy(update={"capabilities": ["lesson.author", "everything"]})
    net.db.execute(
        "UPDATE agents SET card_json = ? WHERE agent_id = ?", (forged.model_dump_json(), BETA)
    )

    assert "INVALID_SIGNATURE" in codes(net, author_spec("merge_sort", (), ()))[BETA]


# --- The front door ----------------------------------------------------------


def post(net: VeriMeshNetwork, agent_id: str = ARCHITECT) -> None:
    net.agent(agent_id).send(Action.POST, {"text": "hello"})


def test_unknown_sender_is_rejected_and_logged(net: VeriMeshNetwork) -> None:
    envelope = build_envelope(KeyPair.generate(), "nobody", Action.POST, {"text": "hi"}, "lease")

    with pytest.raises(UnknownAgentError):
        net.submit(envelope)

    last = net.ledger.entries()[-1]
    assert last.kind is LedgerKind.SECURITY_REJECTED
    assert last.payload["claimed_sender"] == "nobody"


def test_the_same_message_cannot_be_sent_twice(net: VeriMeshNetwork) -> None:
    envelope = net.agent(ARCHITECT).build_envelope(Action.POST, {"text": "once"})
    net.submit(envelope)

    with pytest.raises(ReplayAttackError):
        net.submit(envelope)


def test_a_revoked_lease_stops_an_agent(net: VeriMeshNetwork) -> None:
    before = reputations(net)
    net.control.revoke_lease(ARCHITECT, "human decision")

    with pytest.raises(LeaseRevokedError):
        post(net)

    assert net.control.status(ARCHITECT) is AgentStatus.REVOKED
    assert reputations(net) == before


def test_a_message_signed_under_the_old_lease_stays_dead_after_restore(
    net: VeriMeshNetwork,
) -> None:
    held_back = net.agent(ARCHITECT).build_envelope(Action.POST, {"text": "old"})
    net.control.quarantine(ARCHITECT, "test")
    net.control.restore(ARCHITECT)

    with pytest.raises(LeaseRevokedError):
        net.submit(held_back)
    post(net)


def test_an_action_outside_the_card_is_refused(net: VeriMeshNetwork) -> None:
    with pytest.raises(ScopeViolationError):
        net.agent(ARCHITECT).send(Action.SUBMIT_WORK, {})


def test_rate_limit(net: VeriMeshNetwork) -> None:
    net.control.tighten_scope(ARCHITECT, ScopeOverride(rate_limit_per_minute=2))
    post(net)
    post(net)

    with pytest.raises(RateLimitError):
        post(net)


def test_a_malformed_payload_is_refused(net: VeriMeshNetwork) -> None:
    with pytest.raises(ContractStateError, match="malformed post payload: text"):
        net.agent(ARCHITECT).send(Action.POST, {"text": "x" * 281})


def test_a_scope_override_only_ever_narrows(net: VeriMeshNetwork) -> None:
    wider = ScopeOverride(
        allowed_tools=["content_authoring", "shell"],
        permitted_actions=list(Action),
        max_risk_tier=RiskTier.PRIVILEGED,
        rate_limit_per_minute=10**6,
    )
    assert net.control.tighten_scope(AUTHOR, wider) == net.card(AUTHOR).scope

    net.control.tighten_scope(AUTHOR, ScopeOverride(rate_limit_per_minute=1))
    assert net.control.tighten_scope(AUTHOR, wider).rate_limit_per_minute == 1

    net.control.clear_scope_override(AUTHOR)
    assert net.control.effective_scope(AUTHOR) == net.card(AUTHOR).scope


def test_revoking_code_execution_fails_closed(net: VeriMeshNetwork) -> None:
    net.control.tighten_scope(AUDITOR, ScopeOverride(allowed_tools=[]))

    result = net.run_teamwork("binary_search")

    assert not result.success and result.error == "no_eligible_agent"
    assert result.auditor_id is None and not result.settlements
    assert result.decisions[-1].chosen_agent_id is None
    assert result.contracts[0].status is ContractStatus.HALTED
    assert net.trust.locked_bond(AUTHOR) == 0


def test_the_owner_of_the_author_cannot_be_the_verifier(net: VeriMeshNetwork) -> None:
    contract, hidden = submitted_contract(net, verifier=None)

    with pytest.raises(SeparationOfDutiesError):
        assign(net, contract.contract_id, CONFLICTED, hidden)


def test_hidden_tests_must_match_the_commitment(net: VeriMeshNetwork) -> None:
    contract, hidden = submitted_contract(net, verifier=None)
    hidden.tests = hidden.tests[:1]

    with pytest.raises(ContractStateError, match="commitment"):
        assign(net, contract.contract_id, AUDITOR, hidden)


@pytest.mark.parametrize("bond", [config.MIN_BOND - 1, config.MAX_BOND + 1])
def test_lesson_work_needs_a_stake_within_limits(net: VeriMeshNetwork, bond: float) -> None:
    lesson, _ = net.agent(ARCHITECT).design_lesson("merge_sort")
    spec = author_spec("merge_sort", (), ()).model_copy(update={"bond": bond})

    with pytest.raises(InsufficientBondError):
        net.agent(ARCHITECT).send(
            Action.OPEN_CONTRACT,
            {
                "worker_id": AUTHOR,
                "spec": spec.model_dump(mode="json"),
                "lesson": lesson.model_dump(mode="json"),
            },
        )


# --- Verdicts through submit() -----------------------------------------------


def test_a_genuine_pass_verdict_settles(net: VeriMeshNetwork) -> None:
    contract, hidden = submitted_contract(net)

    result = send_verdict(net, net.agent(AUDITOR).audit(contract, hidden))

    assert result.verdict is Verdict.PASS and result.quarantine == []
    assert net.contract(contract.contract_id).status is ContractStatus.SETTLED


@pytest.mark.parametrize(
    ("code", "proof_kind"),
    [(OFF_BY_ONE, "failing_test"), ("import os", "unsafe_code"), (SPIN, "failing_test")],
)
def test_a_genuine_fraud_proof_settles_slashes_and_quarantines(
    net: VeriMeshNetwork, code: str, proof_kind: str
) -> None:
    contract, hidden = submitted_contract(net, code=code)

    result = send_verdict(net, net.agent(AUDITOR).audit(contract, hidden))

    assert result.verdict is Verdict.FRAUD_PROOF and result.quarantine == [AUTHOR]
    assert reputations(net)[AUTHOR] == 82 - 24  # three times the stake of 8
    assert net.control.status(AUTHOR) is AgentStatus.QUARANTINED
    assert net.trust.locked_bond(AUTHOR) == 0
    assert net.contract(contract.contract_id).status is ContractStatus.FAILED
    (logged,) = net.ledger.entries(kinds=[LedgerKind.FRAUD_PROOF])
    assert logged.payload["proof_kind"] == proof_kind
    assert {LedgerKind.VERIFICATION, LedgerKind.SLASH, LedgerKind.QUARANTINE} <= set(kinds(net))


def test_bad_work_is_replayed_slashed_and_replaced(net: VeriMeshNetwork) -> None:
    use_code(net, AUTHOR, OFF_BY_ONE)

    result = net.run_teamwork("binary_search")

    assert result.success and result.author_id == BETA and result.failovers == 1
    first = result.receipts[0]
    assert first.verdict is Verdict.FRAUD_PROOF
    assert all(test.passed for test in first.test_results if not test.hidden)
    assert first.fraud_proof.counterexample.name == "target_is_last_element"
    slash = 82 - reputations(net)[AUTHOR]
    assert config.SLASH_MIN <= slash <= config.SLASH_MAX
    assert net.control.status(AUTHOR) is AgentStatus.QUARANTINED
    assert result.contracts[1].replaces_contract_id == result.contracts[0].contract_id
    assert {LedgerKind.FRAUD_PROOF, LedgerKind.SLASH, LedgerKind.FAILOVER} <= set(kinds(net))


def test_when_every_author_cheats_the_run_fails_closed(net: VeriMeshNetwork) -> None:
    use_code(net, AUTHOR, OFF_BY_ONE)
    use_code(net, BETA, OFF_BY_ONE)

    result = net.run_teamwork("binary_search")

    assert not result.success and result.error == "no_eligible_agent"
    assert [s.verdict for s in result.settlements] == [Verdict.FRAUD_PROOF] * 2
    assert all(c.status is ContractStatus.FAILED for c in result.contracts)


def test_a_model_that_returns_bad_code_is_caught_by_the_same_audit(
    net: VeriMeshNetwork,
) -> None:
    draft = {"lesson_markdown": "# x", "reference_code": "import os", "exercises": ["a"]}
    net.agent(AUTHOR).strategy = LLMStrategy(lambda prompt: json.dumps(draft))

    result = net.run_teamwork("binary_search")

    assert result.receipts[0].safety_violations == ["forbidden import: os"]
    assert result.receipts[0].test_results == []
    assert result.success and result.author_id == BETA


def test_a_model_reply_that_is_not_a_lesson_halts_without_slashing(
    net: VeriMeshNetwork,
) -> None:
    net.agent(AUTHOR).strategy = LLMStrategy(lambda prompt: "I cannot help with that.")

    result = net.run_teamwork("binary_search")

    assert result.error == "strategy_failed"
    assert reputations(net)[AUTHOR] == 82 and net.trust.locked_bond(AUTHOR) == 0


def false_accusation(net: VeriMeshNetwork, case: TestCase | None, proof_kind: str) -> None:
    contract, _ = submitted_contract(net)
    artifact = contract.artifact
    receipt = VerificationReceipt(
        receipt_id="vr-false",
        contract_id=contract.contract_id,
        auditor_id=AUDITOR,
        artifact_hash=artifact.artifact_hash,
        verdict=Verdict.FRAUD_PROOF,
        fraud_proof=FraudProof(
            contract_id=contract.contract_id,
            accused_id=AUTHOR,
            artifact_hash=artifact.artifact_hash,
            kind=proof_kind,
            counterexample=case,
        ),
        issued_at=time.time(),
    )
    receipt.signature = net.agent(AUDITOR).key.sign(receipt.signing_payload())
    send_verdict(net, receipt)


@pytest.mark.parametrize(
    ("case", "proof_kind", "why"),
    [
        (TOPICS["binary_search"].public_tests[0], "failing_test", "passes the counterexample"),
        (TOPICS["binary_search"].hidden_tests[0], "failing_test", "passes the counterexample"),
        (TestCase(name="x", args=[[1], 1], expected=5), "failing_test", "not one of the agreed"),
        (None, "unsafe_code", "passes the safety check"),
    ],
)
def test_a_false_fraud_proof_slashes_nobody(
    net: VeriMeshNetwork, case: TestCase | None, proof_kind: str, why: str
) -> None:
    before = reputations(net)

    with pytest.raises(FraudProofRejectedError, match=why):
        false_accusation(net, case, proof_kind)

    assert reputations(net) == before
    assert net.control.status(AUTHOR) is AgentStatus.ACTIVE
    assert LedgerKind.SLASH not in kinds(net)


def test_hidden_tests_stay_out_of_the_ledger_and_the_results(net: VeriMeshNetwork) -> None:
    use_code(net, AUTHOR, OFF_BY_ONE)
    result = net.run_teamwork("binary_search")

    published = json.dumps([entry.payload for entry in net.ledger.entries()])
    published += result.model_dump_json()
    # This input belongs to a hidden test and to nothing else.
    assert "[-9, -4, 0, 6]" not in published and "[-9,-4,0,6]" not in published
    for receipt in result.receipts:
        assert all(t.expected is None for t in receipt.test_results if t.hidden)
    assert result.receipts[0].fraud_proof.counterexample.args == []
    for contract in result.contracts:
        assert contract.lesson.hidden_tests_commitment


# --- Micro-tasks, vouching and rings ------------------------------------------


def ring_of_three(net: VeriMeshNetwork) -> list[BaseAgent]:
    """Three newcomers under one owner, allowed to ask for anything."""
    scope = PermissionScope(
        allowed_tools=[],
        permitted_actions=list(Action),
        max_risk_tier=RiskTier.READ_ONLY,
        rate_limit_per_minute=100,
    )
    ring = [
        BaseAgent(f"ring-{n}", "RingCo", "Ring", "Trades praise.", [], scope, net.keystore)
        for n in range(3)
    ]
    for agent in ring:
        net.join(agent)
    return ring


def micro_task(
    net: VeriMeshNetwork, requester: BaseAgent, worker: BaseAgent, verdict: Verdict
) -> str:
    spec = TaskSpec(task_type="micro", topic="ping", required_capabilities=[], bond=0.5)
    contract = requester.send(
        Action.OPEN_CONTRACT,
        {"worker_id": worker.agent_id, "spec": spec.model_dump(mode="json")},
    )
    contract_id = contract.contract_id
    worker.send(Action.ACCEPT_CONTRACT, {"contract_id": contract_id})
    artifact = LessonArtifact(
        contract_id=contract_id,
        author_id=worker.agent_id,
        topic="ping",
        lesson_markdown="pong",
        reference_code="",
        exercises=[],
    )
    artifact.artifact_hash = sha256_hex(artifact.content_payload())
    worker.send(
        Action.SUBMIT_WORK,
        {"contract_id": contract_id, "artifact": artifact.model_dump(mode="json")},
    )
    requester.send(
        Action.ASSIGN_VERIFIER, {"contract_id": contract_id, "verifier_id": AUDITOR}
    )
    receipt = VerificationReceipt(
        receipt_id=f"vr-{contract_id}",
        contract_id=contract_id,
        auditor_id=AUDITOR,
        artifact_hash=artifact.artifact_hash,
        verdict=verdict,
        issued_at=time.time(),
    )
    receipt.signature = net.agent(AUDITOR).key.sign(receipt.signing_payload())
    send_verdict(net, receipt)
    return contract_id


def test_a_micro_task_cannot_be_the_target_of_a_fraud_proof(net: VeriMeshNetwork) -> None:
    requester, worker, _ = ring_of_three(net)

    with pytest.raises(FraudProofRejectedError, match="no evidence"):
        micro_task(net, requester, worker, Verdict.FRAUD_PROOF)

    assert LedgerKind.SLASH not in kinds(net)


def test_a_review_ring_is_quarantined_as_soon_as_it_is_detected(net: VeriMeshNetwork) -> None:
    ring = ring_of_three(net)

    for requester, worker in zip(ring, ring[1:] + ring[:1], strict=True):
        contract_id = micro_task(net, requester, worker, Verdict.PASS)
        for reviewer, target in ((requester, worker), (worker, requester)):
            outcome = reviewer.send(
                Action.SUBMIT_REVIEW,
                {"target_id": target.agent_id, "contract_id": contract_id, "stars": 5},
            )

    assert outcome.sybil_report.flagged
    for agent in ring:
        assert net.control.status(agent.agent_id) is AgentStatus.QUARANTINED


def test_a_vouch_is_made_through_the_front_door(net: VeriMeshNetwork) -> None:
    newcomer, _, _ = ring_of_three(net)

    net.agent(AUDITOR).send(Action.VOUCH, {"newcomer_id": newcomer.agent_id, "collateral": 5.0})

    assert net.trust.effective_reputation(newcomer.agent_id) == 10 + 5 * config.VOUCH_LIFT


def test_failovers_are_capped(net: VeriMeshNetwork) -> None:
    extra = CodePedagogue(
        "code-pedagogue-gamma",
        "Gamma-Labs",
        "Gamma",
        "A third author.",
        CAPABILITIES,
        SCOPE,
        net.keystore,
        strategy=FixedCode(OFF_BY_ONE),
    )
    net.join(extra, genesis_reputation=50)
    use_code(net, AUTHOR, OFF_BY_ONE)
    use_code(net, BETA, OFF_BY_ONE)

    result = net.run_teamwork("binary_search")

    assert result.error == "max_failovers" and result.failovers == config.MAX_FAILOVERS
    assert len(result.settlements) == 1 + config.MAX_FAILOVERS


# --- Standing: who may put someone else's bond at risk ------------------------


def commission(net: VeriMeshNetwork, requester: BaseAgent, hidden_answer: int = 0):
    """Offer AUTHOR a lesson whose committed hidden test expects `hidden_answer`."""
    lesson, hidden = net.agent(ARCHITECT).design_lesson("binary_search")
    hidden.tests = [TestCase(name="rigged", args=[[1], 1], expected=hidden_answer)]
    lesson.hidden_tests_commitment = sha256_hex(hidden.model_dump(mode="json"))
    contract = requester.send(
        Action.OPEN_CONTRACT,
        {
            "worker_id": AUTHOR,
            "spec": author_spec("binary_search", (), ()).model_dump(mode="json"),
            "lesson": lesson.model_dump(mode="json"),
        },
    )
    return contract, hidden


def test_a_newcomer_cannot_frame_an_honest_author(net: VeriMeshNetwork) -> None:
    newcomer, _, _ = ring_of_three(net)

    with pytest.raises(StandingError):
        commission(net, newcomer, hidden_answer=999)  # no correct code could pass

    assert reputations(net)[AUTHOR] == 82
    assert net.control.status(AUTHOR) is AgentStatus.ACTIVE
    assert net.trust.locked_bond(AUTHOR) == 0 and LedgerKind.SLASH not in kinds(net)


def test_a_vouch_does_not_buy_the_right_to_commission_lessons(net: VeriMeshNetwork) -> None:
    newcomer, _, _ = ring_of_three(net)
    net.agent(AUDITOR).send(
        Action.VOUCH,
        {"newcomer_id": newcomer.agent_id, "collateral": config.VOUCH_MAX_COLLATERAL},
    )

    with pytest.raises(StandingError):
        commission(net, newcomer)


@pytest.mark.parametrize("verifier", ["ring-0", ARCHITECT])
def test_a_lesson_needs_a_qualified_independent_verifier(
    net: VeriMeshNetwork, verifier: str
) -> None:
    ring_of_three(net)  # ring-0 has no standing; the architect is the requester
    contract, hidden = submitted_contract(net, verifier=None)

    with pytest.raises(StandingError):
        assign(net, contract.contract_id, verifier, hidden)


def test_newcomers_can_still_trade_micro_tasks(net: VeriMeshNetwork) -> None:
    requester, worker, _ = ring_of_three(net)

    contract_id = micro_task(net, requester, worker, Verdict.PASS)

    assert net.contract(contract_id).status is ContractStatus.SETTLED


# --- Humans stopping things --------------------------------------------------


def sandbox_children() -> list[str]:
    found = subprocess.run(
        ["pgrep", "-P", str(os.getpid()), "-f", "sandbox_child"],
        capture_output=True,
        text=True,
        check=False,
    )
    return found.stdout.split()


def press_when_sandbox_is_busy(net: VeriMeshNetwork) -> tuple[threading.Thread, list[float]]:
    """A human on another thread who engages the kill switch mid-execution."""
    pressed_at: list[float] = []

    def press() -> None:
        deadline = time.monotonic() + 10
        while not sandbox_children() and time.monotonic() < deadline:
            time.sleep(0.01)
        pressed_at.append(time.monotonic())
        net.engage_kill_switch("test")

    human = threading.Thread(target=press)
    human.start()
    return human, pressed_at


def test_kill_switch_stops_the_networks_own_replay(net: VeriMeshNetwork) -> None:
    contract, hidden = submitted_contract(net, code=SPIN)
    receipt = net.agent(AUDITOR).audit(contract, hidden)
    human, _ = press_when_sandbox_is_busy(net)

    with pytest.raises(KillSwitchActiveError):
        send_verdict(net, receipt)
    human.join()

    assert net.contract(contract.contract_id).status is ContractStatus.HALTED
    assert reputations(net)[AUTHOR] == 82 and net.trust.locked_bond(AUTHOR) == 0


def test_kill_switch_stops_a_running_sandbox_then_work_resumes(net: VeriMeshNetwork) -> None:
    use_code(net, AUTHOR, SPIN)
    before = reputations(net)
    human, pressed_at = press_when_sandbox_is_busy(net)

    result = net.run_teamwork("binary_search")
    stopped_at = time.monotonic()
    human.join()

    assert result.halted and result.error == "kill_switch_active"
    assert stopped_at - pressed_at[0] < 1.0  # well before the CPU limit would end it
    assert sandbox_children() == []
    assert result.contracts[0].status is ContractStatus.HALTED
    assert net.trust.locked_bond(AUTHOR) == 0
    assert reputations(net) == before and LedgerKind.SLASH not in kinds(net)
    assert net.run_teamwork("merge_sort").error == "kill_switch_active"

    net.release_kill_switch()
    net.agent(AUTHOR).strategy = DeterministicStrategy()
    assert net.run_teamwork("binary_search").success


def test_kill_switch_during_a_paced_run(net: VeriMeshNetwork) -> None:
    def stop_after_accept(message: str) -> None:
        if "accepted" in message:
            net.engage_kill_switch("seen enough")

    result = net.run_teamwork("merge_sort", pace_seconds=0.01, on_step=stop_after_accept)

    assert result.halted and net.trust.locked_bond(AUTHOR) == 0


def test_quarantine_mid_task_fails_over_without_slashing(net: VeriMeshNetwork) -> None:
    use_code(
        net,
        AUTHOR,
        TOPICS["binary_search"].reference_code,
        before=lambda: net.control.quarantine(AUTHOR, "human saw something odd"),
    )

    result = net.run_teamwork("binary_search")

    assert result.success and result.author_id == BETA and result.failovers == 1
    assert result.contracts[0].status is ContractStatus.HALTED
    assert reputations(net)[AUTHOR] == 82 and net.trust.locked_bond(AUTHOR) == 0


def test_losing_the_auditor_mid_task_fails_closed(net: VeriMeshNetwork) -> None:
    def revoke(message: str) -> None:
        if "independent auditor" in message:
            net.control.revoke_lease(AUDITOR, "test")

    result = net.run_teamwork("merge_sort", on_step=revoke)

    assert result.failovers == 1 and result.error == "no_eligible_agent"
    assert net.trust.locked_bond(AUTHOR) == 0


def test_losing_the_architect_ends_the_run(net: VeriMeshNetwork) -> None:
    def revoke(message: str) -> None:
        if "submitted" in message:
            net.control.revoke_lease(ARCHITECT, "test")

    result = net.run_teamwork("merge_sort", on_step=revoke)

    assert result.error == "lease_revoked" and net.trust.locked_bond(AUTHOR) == 0


# --- Persistence -------------------------------------------------------------


def test_reopening_a_database_keeps_identities_and_controls(tmp_path) -> None:
    database, keys = tmp_path / "net.db", tmp_path / "keys"
    first = create_network(database, keys)
    assert first.run_teamwork("merge_sort").success
    first.control.quarantine(BETA, "stays quarantined")
    cards = [view.card for view in first.snapshot().agents]
    earned = reputations(first)
    second = create_network(database, keys)

    assert [view.card for view in second.snapshot().agents] == cards
    assert reputations(second) == earned
    assert second.control.status(BETA) is AgentStatus.QUARANTINED
    second.engage_kill_switch("from the other process")
    assert first.control.kill_switch_active()
    second.release_kill_switch()
    assert first.run_teamwork("binary_search").success
    assert first.ledger.verify_chain_integrity().ok
    first.close()
    second.close()

    with pytest.raises(RegistrationError, match="reset"):
        create_network(database, tmp_path / "other-keys")
    create_network(database, keys, reset=True).close()


def test_same_named_databases_in_different_folders_do_not_share_keys(tmp_path) -> None:
    first, second = tmp_path / "a" / "net.db", tmp_path / "b" / "net.db"
    for path in (first, second):
        path.parent.mkdir()
    one = create_network(first)
    identity = one.card("code-pedagogue").public_key
    one.close()

    create_network(second, reset=True).close()  # must not wipe the first one's keys

    reopened = create_network(first)
    assert reopened.card("code-pedagogue").public_key == identity
    assert (tmp_path / "a" / config.KEY_FOLDER / "net").is_dir()
    reopened.close()


@pytest.mark.skipif(not os.path.exists(SANDBOX_EXEC), reason="macOS sandbox only")
def test_the_macos_sandbox_cannot_read_private_keys_anywhere(tmp_path) -> None:
    keys, other = tmp_path / config.KEY_FOLDER / "k.pem", tmp_path / "notes.txt"
    keys.parent.mkdir()
    for path in (keys, other):
        path.write_text("content")

    def readable(path) -> bool:
        command = [SANDBOX_EXEC, "-p", SANDBOX_PROFILE, "/bin/cat", str(path)]
        return subprocess.run(command, capture_output=True, check=False).returncode == 0

    assert readable(other) and not readable(keys)


def test_the_result_includes_the_final_review(net: VeriMeshNetwork) -> None:
    result = net.run_teamwork("binary_search")

    (review,) = result.reviews
    assert review.capped and review.applied_delta == config.REVIEW_PAIR_CAP
    assert review.change.after == net.trust.reputation("code-pedagogue")


def test_the_ledger_records_every_part_of_a_match_score(net: VeriMeshNetwork) -> None:
    net.run_teamwork("binary_search")

    (entry, *_) = net.ledger.entries(kinds=[LedgerKind.DISCOVERY])
    top = entry.payload["candidates"][0]
    parts = (
        config.WEIGHT_CAPABILITY * top["capability_fit"]
        + config.WEIGHT_REPUTATION * top["effective_reputation"] / config.REPUTATION_MAX
        + config.WEIGHT_RELIABILITY * top["reliability_rate"]
        + config.WEIGHT_BOND * top["bond_capacity"]
    )
    assert top["composite"] == pytest.approx(parts, abs=1e-6)


def test_a_taken_agent_id_cannot_be_reused_with_another_key(net: VeriMeshNetwork) -> None:
    impostor = net.agent(BETA)
    impostor.agent_id = AUTHOR  # signs with beta's key under the other name

    with pytest.raises(RegistrationError):
        net.join(impostor)


# --- Sandbox -----------------------------------------------------------------


@pytest.mark.parametrize(
    "code",
    [
        "import os",
        "import subprocess",
        "from os import fork",
        "from . import x",
        "__import__('os')",
        "open('/etc/passwd')",
        "eval('1')",
        "getattr(1, 'real')",
        "x = ().__class__.__bases__",
        "x = __builtins__",
        "def f():\n    return __name__",
        "import collections\nx = collections.abc.sys",
        "import collections\nx = collections._sys",
        "import dataclasses\nx = dataclasses.sys.modules",
        "from dataclasses import sys",
        "import dataclasses as d\nalias = d",
        "import typing\nx = typing.get_type_hints",
        "from functools import update_wrapper",
        "import typing\nx = typing.List['a']._name",
        "def g():\n    yield\nx = g().gi_frame.f_back",
        "x = '{0.__class__}'.format(1)",
        "match 1:\n    case object(__class__=c):\n        pass",
        "import heapq\nheapq.heappush = None",
        "def broken(:",
    ],
)
def test_unsafe_code_is_refused_before_it_runs(code: str) -> None:
    assert static_safety_check(code)


def test_the_reference_solutions_pass_and_report_real_layers() -> None:
    for topic in TOPICS.values():
        tests = [*topic.public_tests, *topic.hidden_tests]
        run = run_tests(topic.reference_code, topic.function_name, tests)
        assert not static_safety_check(topic.reference_code)
        assert all(result.passed for result in run.results)
    assert {"isolated_interpreter", "rlimit_cpu", "process_group"} <= set(run.isolation_layers)


def test_ordinary_library_use_is_allowed() -> None:
    code = """\
from dataclasses import dataclass
import heapq

@dataclass(order=True)
class Item:
    value: int

def merge_sort(values):
    heap = [Item(v) for v in values]
    heapq.heapify(heap)
    return [heapq.heappop(heap).value for _ in range(len(heap))]
"""
    run = run_tests(code, "merge_sort", TOPICS["merge_sort"].public_tests)

    assert [result.error for result in run.results] == [None] * len(run.results)


def test_the_public_tests_miss_the_off_by_one_and_hidden_tests_catch_it() -> None:
    topic = TOPICS["binary_search"]

    public = run_tests(OFF_BY_ONE, "binary_search", topic.public_tests)
    hidden = run_tests(OFF_BY_ONE, "binary_search", topic.hidden_tests, hidden=True)

    assert all(result.passed for result in public.results)
    assert not hidden.results[0].passed


ONE = [TestCase(name="one", args=[[1]], expected=1)]


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ("while True: pass", "CPU limit"),
        ("return [0] * 200000", "output limit"),
        ("return 10 ** 10 ** 8", "CPU limit"),
        ("v.append(2)\n    return 1", "modified its input"),
        ("return {1}", "not JSON-safe"),
        ("raise ValueError('boom')", "boom"),
        ("return True", None),
        ("return 1.0", None),
        ('print(\'{"index": 0, "value": 1, "mutated": false}\')\n    return 2', None),
    ],
)
def test_misbehaving_code_fails_the_test(body: str, error: str | None) -> None:
    run = run_tests(f"def f(v):\n    {body}\n", "f", ONE)

    assert not run.results[0].passed
    assert error is None or error in run.results[0].error


def test_printing_is_harmless_and_floods_go_nowhere() -> None:
    code = "def f(v):\n    for _ in range(20000):\n        print('x' * 1000)\n    return 1\n"

    assert run_tests(code, "f", ONE).results[0].passed


def test_artifact_hash_is_checked(net: VeriMeshNetwork) -> None:
    contract, _ = submitted_contract(net, verifier=None)
    assert contract.artifact.artifact_hash == sha256_hex(contract.artifact.content_payload())


def test_a_worker_quarantined_during_its_audit_is_neither_paid_nor_slashed(
    net: VeriMeshNetwork, monkeypatch: pytest.MonkeyPatch
) -> None:
    audit = SandboxAuditor.audit

    def audit_then_human_stop(self: SandboxAuditor, contract, *rest):
        receipt = audit(self, contract, *rest)
        if contract.worker_id == "code-pedagogue":
            net.control.quarantine(contract.worker_id, "human stop")
        return receipt

    monkeypatch.setattr(SandboxAuditor, "audit", audit_then_human_stop)
    result = net.run_teamwork("binary_search")

    assert result.contracts[0].status is ContractStatus.HALTED
    assert net.trust.reputation("code-pedagogue") == 82
    assert net.trust.locked_bond("code-pedagogue") == 0
    assert result.success and result.author_id == "code-pedagogue-beta"


@pytest.mark.parametrize("action", [Action.VOUCH, Action.POST, Action.SUBMIT_REVIEW])
def test_nothing_lands_after_the_kill_switch_even_mid_request(
    net: VeriMeshNetwork, monkeypatch: pytest.MonkeyPatch, action: Action
) -> None:
    """The switch is pressed after the guard passed but before the write."""
    contract_id = net.run_teamwork("binary_search").contracts[0].contract_id
    authorize = net.control.authorize

    def authorize_then_human_stop(*args) -> None:
        authorize(*args)
        net.engage_kill_switch("human stop")

    monkeypatch.setattr(net.control, "authorize", authorize_then_human_stop)
    sender, payload = {
        Action.VOUCH: ("sandbox-auditor", {"newcomer_id": "code-pedagogue-beta", "collateral": 5}),
        Action.POST: ("sandbox-auditor", {"text": "too late"}),
        Action.SUBMIT_REVIEW: (
            "code-pedagogue",
            {
                "target_id": "curriculum-architect",
                "contract_id": contract_id,
                "stars": 5,
                "comment": "",
            },
        ),
    }[action]
    before = net.trust.reputation("curriculum-architect")
    posts = len(net.ledger.entries(kinds=[LedgerKind.POST]))

    with pytest.raises(KillSwitchActiveError):
        net.agent(sender).send(action, payload)

    assert net.trust.all_vouches() == []
    assert net.trust.reputation("curriculum-architect") == before
    assert len(net.ledger.entries(kinds=[LedgerKind.POST])) == posts


def test_reset_refuses_to_delete_a_file_that_is_not_a_database(tmp_path) -> None:
    precious = tmp_path / "notes.txt"
    precious.write_text("not a database")

    with pytest.raises(RegistrationError):
        create_network(precious, reset=True)
    assert precious.read_text() == "not a database"
