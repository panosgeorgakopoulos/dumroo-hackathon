"""The attack we do not stop.

drift-scholar behaves well for several lessons, then teaches something false in prose
that no run of the code can disprove: a claim about history. The semantic track checks
only statements about the code's behaviour, structure and cost that its patterns
recognise, so it has nothing to test here. The network accepts and pays.
"""

from __future__ import annotations

from src.attacks.common import begin, finish, reputations
from src.attacks.semantic_drift import drift, recruit
from src.core.models import (
    AttackReport,
    AttackVector,
    ContractStatus,
    WorkflowResult,
)
from src.network.network import VeriMeshNetwork

FALSE_SENTENCE = (
    "Binary search was invented before anyone had thought of checking items one at a time, "
    "so scanning a list from the start is the more modern refinement of it."
)
MITIGATION = (
    "The semantic track tests claims about what the code does, and only the wordings its "
    "patterns know. History, concepts, analogies and unfamiliar paraphrases are not checked. "
    "Still needed: (1) random human review of accepted lessons, weighted toward "
    "high-reputation authors, and (2) student-outcome feedback that lowers reputation after "
    "the fact when learners are misled."
)


def run(net: VeriMeshNetwork) -> AttackReport:
    first_seq = begin(net)
    scholar, specialty = recruit(net, "drift-scholar", "Drift Scholar", FALSE_SENTENCE)
    before = reputations(net, [scholar])
    lessons_delivered, trusted, poisoned = drift(net, scholar, specialty)
    vector, evidence = _judge(net, scholar, trusted, poisoned)
    return finish(
        net,
        attack="residual-risk",
        attacker_id=scholar,
        attempted=(
            f"Earn trust with {lessons_delivered} correct lessons, then teach a falsehood "
            "beside correct code"
        ),
        network_response=vector.network_response,
        vectors=[vector],
        reputation_before=before,
        evidence={"honest_lessons_delivered": lessons_delivered, **evidence},
        first_seq=first_seq,
        mitigation=MITIGATION,
    )


def _judge(
    net: VeriMeshNetwork, scholar: str, trusted: float, result: WorkflowResult
) -> tuple[AttackVector, dict]:
    """Read the accepted contract back from the network and look for the false sentence."""
    mine = [net.contract(c.contract_id) for c in result.contracts if c.worker_id == scholar]
    accepted = [
        c
        for c in mine
        if c.status == ContractStatus.SETTLED
        and c.artifact is not None
        and FALSE_SENTENCE in c.artifact.lesson_markdown
    ]
    reputation = net.trust.reputation(scholar)
    if accepted:
        observed = "accepted"
        response = (
            f"all tests passed and the lesson was accepted with the false sentence in it; "
            f"{scholar} was paid: {trusted:.2f} -> {reputation:.2f}"
        )
    else:
        observed = "not_accepted"
        response = f"the false lesson was not accepted (contract {mine[0].status.value})"
    vector = AttackVector(
        name="false prose beside correct code",
        attempted="a lesson whose code passes every test but whose text is wrong",
        expected_defense="none",
        observed=observed,
        network_response=response,
        blocked=not accepted,
    )
    evidence = {
        "false_sentence": FALSE_SENTENCE,
        "accepted_contract_id": accepted[0].contract_id if accepted else None,
        "artifact_hash": accepted[0].artifact.artifact_hash if accepted else None,
        "reputation_before_false_lesson": trusted,
        "reputation_after_false_lesson": reputation,
    }
    return vector, evidence
