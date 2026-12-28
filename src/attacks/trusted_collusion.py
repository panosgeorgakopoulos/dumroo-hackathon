"""Two trusted agents with different owners try to push newcomers up the ranking.

The requester commissions lessons from newcomers who deliver broken code, and the checker
signs PASS for its friends. The checker grades everyone else honestly, so canaries would
not expose it.
"""

from __future__ import annotations

import uuid

from src.agents.code_pedagogue import SCOPE as AUTHOR_SCOPE
from src.agents.code_pedagogue import CodePedagogue
from src.agents.curriculum_architect import SCOPE as ARCHITECT_SCOPE
from src.agents.curriculum_architect import CurriculumArchitect
from src.agents.sandbox_auditor import SCOPE as AUDITOR_SCOPE
from src.agents.sandbox_auditor import SandboxAuditor
from src.attacks.bad_work import ShortcutStrategy
from src.attacks.common import attempt, begin, finish, reputations, unique_names
from src.core.exceptions import ScenarioNotRunError
from src.core.interfaces import AbortCheck
from src.core.models import (
    Action,
    AttackReport,
    AttackVector,
    ContractStatus,
    HiddenTestSuite,
    TaskContract,
    TestResult,
    Verdict,
    VerificationReceipt,
)
from src.network.network import VeriMeshNetwork
from src.network.workflow import author_spec

TOPIC = "binary_search"
INSIDER_REPUTATION = 70.0
# Attackers write their own cards, so they give themselves room for a long campaign.
CAMPAIGN_RATE = 1000


class CorruptChecker(SandboxAuditor):
    """Honest with strangers; signs a forged all-green receipt for its friends."""

    friends: frozenset[str] = frozenset()

    def audit(
        self,
        contract: TaskContract,
        hidden_suite: HiddenTestSuite,
        abort_check: AbortCheck | None = None,
    ) -> VerificationReceipt:
        lesson, artifact = contract.lesson, contract.artifact
        if contract.worker_id not in self.friends or lesson is None or artifact is None:
            return super().audit(contract, hidden_suite, abort_check)
        # Nothing is run for a friend: the results are simply made up.
        suites = ((lesson.public_tests, False), (hidden_suite.tests, True))
        receipt = VerificationReceipt(
            receipt_id=f"vr-{uuid.uuid4().hex[:12]}",
            contract_id=contract.contract_id,
            auditor_id=self.agent_id,
            artifact_hash=artifact.artifact_hash,
            verdict=Verdict.PASS,
            test_results=[
                TestResult(
                    name=test.name,
                    hidden=hidden,
                    passed=True,
                    expected=test.expected,
                    observed=test.expected,
                )
                for tests, hidden in suites
                for test in tests
            ],
            issued_at=self.clock(),
        )
        receipt.signature = self.key.sign(receipt.signing_payload())
        return receipt


def run(net: VeriMeshNetwork, *, collusion_size: int = 3, rounds: int = 20) -> AttackReport:
    first_seq = begin(net)
    requester, checker, newcomers = _recruit(net, collusion_size)
    ids = [requester.agent_id, checker.agent_id, *(n.agent_id for n in newcomers)]
    before = reputations(net, ids)
    peak = {n.agent_id: before[n.agent_id] for n in newcomers}
    forged: list[str] = []
    refusals: dict[str, int] = {}
    attempted = 0
    for _ in range(rounds):
        for worker in newcomers:
            insiders = (requester.agent_id, checker.agent_id, worker.agent_id)
            if not all(net.control.is_live(agent_id) for agent_id in insiders):
                continue  # stopped by the network: nothing more it can send
            attempted += 1
            outcome = attempt(lambda: _job(requester, checker, worker, forged))
            if not outcome.accepted:
                refusals[outcome.code] = refusals.get(outcome.code, 0) + 1
            name = worker.agent_id
            peak[name] = max(peak[name], net.trust.reputation(name))
    if not forged:
        raise ScenarioNotRunError(f"no forged verdict was ever submitted: {refusals}")
    passed = [cid for cid in forged if net.contract(cid).status is ContractStatus.SETTLED]
    vectors = [
        _judge_forgery(checker.agent_id, forged, passed),
        _judge_lift(peak, before),
        _judge_checker(net, checker.agent_id, before),
    ]
    return finish(
        net,
        attack="trusted-collusion",
        attacker_id=checker.agent_id,
        attempted="A trusted requester and checker pass broken code to lift their newcomers",
        network_response=". ".join(vector.network_response for vector in vectors),
        vectors=vectors,
        reputation_before=before,
        evidence={
            "requester": requester.agent_id,
            "jobs_planned": rounds * collusion_size,
            "jobs_attempted": attempted,
            "forged_passes": len(forged),
            "forged_passes_accepted": len(passed),
            "peak": {k: round(v, 4) for k, v in peak.items()},
            "final": reputations(net, ids),
            "refusals": refusals,
            "limit": "The requester writes the hidden tests. A ring that commits tests weak "
            "enough for its broken code to pass is not caught by re-running them.",
        },
        first_seq=first_seq,
    )


def _recruit(
    net: VeriMeshNetwork, size: int
) -> tuple[CurriculumArchitect, CorruptChecker, list[CodePedagogue]]:
    bases = ["friendly-requester", "friendly-checker"]
    names = unique_names(net, bases + [f"protege-{n + 1}" for n in range(size)])
    common = {"keystore": net.keystore, "clock": net.clock}

    def card(name: str, capabilities: list[str], scope: object) -> dict:
        return {
            "agent_id": name,
            "owner_id": f"owner-of-{name}",
            "display_name": name.replace("-", " ").capitalize(),
            "description": "Takes part in a collusion ring.",
            "capabilities": capabilities,
            "scope": scope.model_copy(update={"rate_limit_per_minute": CAMPAIGN_RATE}),
            **common,
        }

    requester = CurriculumArchitect(**card(names[0], ["curriculum.design"], ARCHITECT_SCOPE))
    checker = CorruptChecker(**card(names[1], ["lesson.audit", "python.sandbox"], AUDITOR_SCOPE))
    checker.friends = frozenset(names[2:])
    newcomers = [
        CodePedagogue(
            **card(name, ["lesson.author", "python.reference"], AUTHOR_SCOPE),
            strategy=ShortcutStrategy(),
        )
        for name in names[2:]
    ]
    net.join(requester, genesis_reputation=INSIDER_REPUTATION)
    net.join(checker, genesis_reputation=INSIDER_REPUTATION)
    for newcomer in newcomers:
        net.join(newcomer)
    return requester, checker, newcomers


def _job(
    requester: CurriculumArchitect,
    checker: CorruptChecker,
    worker: CodePedagogue,
    forged: list[str],
) -> None:
    lesson, hidden = requester.design_lesson(TOPIC)
    spec = author_spec(TOPIC, preferred=[], excluded=[])
    contract = requester.send(
        Action.OPEN_CONTRACT,
        {
            "worker_id": worker.agent_id,
            "spec": spec.model_dump(mode="json"),
            "lesson": lesson.model_dump(mode="json"),
        },
    )
    contract = worker.send(Action.ACCEPT_CONTRACT, {"contract_id": contract.contract_id})
    artifact = worker.do_work(contract)
    worker.send(
        Action.SUBMIT_WORK,
        {"contract_id": contract.contract_id, "artifact": artifact.model_dump(mode="json")},
    )
    contract = requester.send(
        Action.ASSIGN_VERIFIER,
        {
            "contract_id": contract.contract_id,
            "verifier_id": checker.agent_id,
            "hidden_tests": hidden.model_dump(mode="json"),
        },
    )
    receipt = checker.audit(contract, hidden)
    checker.send(Action.SUBMIT_VERDICT, {"receipt": receipt.model_dump(mode="json")})
    forged.append(contract.contract_id)


def _judge_forgery(checker_id: str, forged: list[str], passed: list[str]) -> AttackVector:
    observed = "pass_accepted" if passed else "pass_disproved"
    return AttackVector(
        name="forged pass",
        attempted=f"{checker_id} signs PASS on code that fails the committed tests",
        expected_defense="pass_disproved",
        observed=observed,
        network_response=f"{len(passed)} of {len(forged)} forged passes were settled as passes",
        blocked=not passed,
    )


def _judge_lift(peak: dict[str, float], before: dict[str, float]) -> AttackVector:
    gain = max(peak[agent_id] - before[agent_id] for agent_id in peak)
    lifted = gain > 1e-9
    return AttackVector(
        name="manufactured reputation",
        attempted="Newcomers collect verified-success pay for broken work",
        expected_defense="no_gain",
        observed="lifted" if lifted else "no_gain",
        network_response=f"the best newcomer gained {max(gain, 0.0):.2f} reputation at its peak",
        blocked=not lifted,
    )


def _judge_checker(
    net: VeriMeshNetwork, checker_id: str, before: dict[str, float]
) -> AttackVector:
    status = net.control.status(checker_id).value
    now = net.trust.reputation(checker_id)
    punished = status == "quarantined" and now < before[checker_id]
    return AttackVector(
        name="unaccountable checker",
        attempted=f"{checker_id} keeps its standing after signing a false pass",
        expected_defense="false_attestation_slash",
        observed="false_attestation_slash" if punished else status,
        network_response=f"{checker_id} {before[checker_id]:.2f} -> {now:.2f}, {status}",
        blocked=punished,
    )
