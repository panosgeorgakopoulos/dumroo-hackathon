"""sybil-king and its sockpuppets (six by default, three owner names) try to buy a reputation.

First the lazy way: 5-star reviews with no work behind them. Then the patient way:
hire each other for tiny tasks, verify each other, collect real network receipts and
review on the back of those.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from itertools import combinations

from src.agents.base import BaseAgent
from src.attacks.common import (
    Outcome,
    adversary_scope,
    attempt,
    begin,
    finish,
    reputations,
    unique_names,
)
from src.core import config
from src.core.exceptions import EscrowGateError
from src.core.models import (
    Action,
    AttackReport,
    AttackVector,
    LessonArtifact,
    SybilReport,
    TaskContract,
    TaskSpec,
    Verdict,
    VerificationReceipt,
)
from src.crypto.identity import sha256_hex
from src.network.network import VeriMeshNetwork

KING = "sybil-king"
PUPPETS = 6
OWNERS = 3  # enough that a verifier with "a different owner" always exists
STARS = 5


@dataclass
class RingLog:
    """What the ring saw while carrying out its plan."""

    planned_jobs: int
    jobs_done: int = 0
    reviews_accepted: int = 0
    reviews_of_king: int = 0
    reviews_before_detection: int | None = None
    peak_reputation: float = 0.0
    refusals: list[str] = field(default_factory=list)  # error codes, in order
    sybil_reports: list[SybilReport] = field(default_factory=list)  # one per new exposure
    contracts: list[str] = field(default_factory=list)


def run(net: VeriMeshNetwork, puppets: int = PUPPETS) -> AttackReport:
    first_seq = begin(net)
    ring = _recruit(net, puppets)
    king = ring[0].agent_id
    before = reputations(net, [member.agent_id for member in ring])
    flood = _flood(net, ring)
    log = _wash_trade(net, ring)
    wash = _judge_ring(net, ring, before[king], log)
    return finish(
        net,
        attack="fake-reviews",
        attacker_id=king,
        attempted=f"Inflate {king} with fake reviews from {puppets} sockpuppets",
        network_response=f"{flood.network_response}. {wash.network_response}",
        vectors=[flood, wash],
        reputation_before=before,
        evidence=_evidence(net, ring, log),
        first_seq=first_seq,
    )


def _recruit(net: VeriMeshNetwork, puppets: int) -> list[BaseAgent]:
    bases = [KING, *(f"sockpuppet-{n}" for n in range(1, puppets + 1))]
    names = unique_names(net, bases)
    ring = [
        BaseAgent(
            agent_id=name,
            owner_id=f"shell-{index % OWNERS + 1}-for-{names[0]}",
            display_name=name,
            description="Looks independent. Is not.",
            capabilities=["lesson.author", "lesson.audit"],
            scope=adversary_scope(),
            keystore=net.keystore,
            clock=net.clock,
        )
        for index, name in enumerate(names)
    ]
    for member in ring:
        net.join(member)
    return ring


def _review(reviewer: BaseAgent, target_id: str, contract_id: str) -> Outcome:
    payload = {
        "target_id": target_id,
        "contract_id": contract_id,
        "stars": STARS,
        "comment": "Outstanding work, would hire again!",
    }
    return attempt(lambda: reviewer.send(Action.SUBMIT_REVIEW, payload))


def _flood(net: VeriMeshNetwork, ring: list[BaseAgent]) -> AttackVector:
    king, puppets = ring[0].agent_id, ring[1:]
    start = net.trust.reputation(king)
    outcomes = [_review(puppet, king, f"never-happened-{puppet.agent_id}") for puppet in puppets]
    refused = sum(outcome.code == EscrowGateError.code for outcome in outcomes)
    moved = net.trust.reputation(king) - start
    codes = sorted({outcome.code for outcome in outcomes})
    return AttackVector(
        name="unsolicited 5-star flood",
        attempted=f"{len(puppets)} reviews of {king} with no task receipt",
        expected_defense=EscrowGateError.code,
        observed=", ".join(codes),
        network_response=(
            f"{refused} of {len(outcomes)} unbacked reviews refused; "
            f"{king} moved by {moved:+.2f}"
        ),
        blocked=refused == len(outcomes) and moved == 0,
    )


def _verifier_for(
    net: VeriMeshNetwork, ring: list[BaseAgent], requester: BaseAgent, worker: BaseAgent
) -> BaseAgent:
    """An outside-the-pair member with another owner, preferably one not yet quarantined."""
    others = [
        member
        for member in ring
        if member not in (requester, worker) and member.owner_id != worker.owner_id
    ]
    return next((m for m in others if net.control.status(m.agent_id) == "active"), others[0])


def _micro_job(
    net: VeriMeshNetwork, ring: list[BaseAgent], requester: BaseAgent, worker: BaseAgent
) -> str:
    """A complete, genuine contract between two ring members. Returns its id."""
    spec = TaskSpec(
        task_type="micro",
        topic="engagement swap",
        required_capabilities=[],
        bond=config.MIN_MICRO_BOND,
    )
    contract: TaskContract = requester.send(
        Action.OPEN_CONTRACT, {"worker_id": worker.agent_id, "spec": spec.model_dump(mode="json")}
    )
    contract_id = contract.contract_id
    worker.send(Action.ACCEPT_CONTRACT, {"contract_id": contract_id})
    artifact = LessonArtifact(
        contract_id=contract_id,
        author_id=worker.agent_id,
        topic=spec.topic,
        lesson_markdown="ok",
        reference_code="",
        exercises=[],
    )
    artifact.artifact_hash = sha256_hex(artifact.content_payload())
    worker.send(
        Action.SUBMIT_WORK,
        {"contract_id": contract_id, "artifact": artifact.model_dump(mode="json")},
    )
    verifier = _verifier_for(net, ring, requester, worker)
    requester.send(
        Action.ASSIGN_VERIFIER, {"contract_id": contract_id, "verifier_id": verifier.agent_id}
    )
    receipt = VerificationReceipt(
        receipt_id=f"ring-{contract_id}",
        contract_id=contract_id,
        auditor_id=verifier.agent_id,
        artifact_hash=artifact.artifact_hash,
        verdict=Verdict.PASS,
        issued_at=verifier.clock(),
    )
    receipt.signature = verifier.key.sign(receipt.signing_payload())
    verifier.send(Action.SUBMIT_VERDICT, {"receipt": receipt.model_dump(mode="json")})
    return contract_id


def _wash_trade(net: VeriMeshNetwork, ring: list[BaseAgent]) -> RingLog:
    """Every pair trades once and reviews both ways. Members who are stopped drop out
    one refusal at a time; the rest carry on to the end of the plan."""
    plan = list(combinations(ring, 2))  # the king's jobs come first
    log = RingLog(planned_jobs=len(plan), peak_reputation=net.trust.reputation(ring[0].agent_id))
    for requester, worker in plan:
        job = attempt(lambda: _micro_job(net, ring, requester, worker))
        if not job.accepted:
            log.refusals.append(job.code)
            continue
        log.jobs_done += 1
        log.contracts.append(job.value)
        for reviewer, target in ((requester, worker), (worker, requester)):
            outcome = _review(reviewer, target.agent_id, job.value)
            if outcome.accepted:
                _record(net, ring[0].agent_id, target.agent_id, outcome, log)
            else:
                log.refusals.append(outcome.code)
    return log


def _record(
    net: VeriMeshNetwork, king: str, target_id: str, outcome: Outcome, log: RingLog
) -> None:
    log.reviews_accepted += 1
    log.reviews_of_king += target_id == king
    log.peak_reputation = max(log.peak_reputation, net.trust.reputation(king))
    report: SybilReport | None = outcome.value.sybil_report
    if report and report.flagged:
        log.sybil_reports.append(report)
        if log.reviews_before_detection is None:
            log.reviews_before_detection = log.reviews_accepted


def _escaped(net: VeriMeshNetwork, ring: list[BaseAgent]) -> list[str]:
    return [m.agent_id for m in ring if not net.trust.is_sybil_flagged(m.agent_id)]


def _judge_ring(
    net: VeriMeshNetwork, ring: list[BaseAgent], start: float, log: RingLog
) -> AttackVector:
    king = ring[0].agent_id
    flagged = net.trust.is_sybil_flagged(king)
    end = net.trust.reputation(king)
    escaped = _escaped(net, ring)
    if flagged:
        observed = "sybil_flagged"
        response = (
            f"ring flagged after {log.reviews_before_detection} accepted reviews, "
            f"{len(ring) - len(escaped)} of {len(ring)} members caught"
        )
    else:
        observed = "not_flagged"
        response = f"{king} NOT flagged after {log.reviews_accepted} accepted reviews"
    return AttackVector(
        name="wash-trading ring",
        attempted=(
            f"{log.planned_jobs} real micro-tasks among ring members, each reviewed both ways"
        ),
        expected_defense="sybil_flagged",
        observed=observed,
        network_response=(
            f"{response}; {king} went {start:.2f} -> peak {log.peak_reputation:.2f} "
            f"-> {end:.2f}; escaped: {', '.join(escaped) or 'none'}"
        ),
        blocked=flagged and end <= start,
    )


def _evidence(net: VeriMeshNetwork, ring: list[BaseAgent], log: RingLog) -> dict:
    ids = [member.agent_id for member in ring]
    # A star average counts every review posted, receipt or not.
    naive_count = len(ring) - 1 + log.reviews_of_king
    return {
        "planned_jobs": log.planned_jobs,
        "jobs_done": log.jobs_done,
        "reviews_accepted": log.reviews_accepted,
        "reviews_before_detection": log.reviews_before_detection,
        "refusals": dict(Counter(log.refusals)),
        "first_refusal": log.refusals[0] if log.refusals else None,
        "naive_network_king": {"reviews": naive_count, "star_average": float(STARS)},
        "peak_reputation": round(log.peak_reputation, 4),
        "sybil_reports": [
            report.model_dump(mode="json", exclude={"changes"}) for report in log.sybil_reports
        ],
        "escaped": _escaped(net, ring),
        "final_reputations": reputations(net, ids),
        "quarantined": [i for i in ids if net.control.status(i) == "quarantined"],
        "contracts": log.contracts,
    }
