"""The attack we do not stop.

drift-scholar behaves well for several lessons, then teaches something false in prose.
Code is executed and tested; sentences are not. The network accepts and pays.
"""

from __future__ import annotations

from src.agents.base import DeterministicStrategy
from src.agents.code_pedagogue import SCOPE as AUTHOR_SCOPE
from src.agents.code_pedagogue import CodePedagogue
from src.attacks.common import (
    begin,
    finish,
    reputations,
    unique_names,
    why_not_hired,
)
from src.core.exceptions import ScenarioNotRunError
from src.core.models import (
    AttackReport,
    AttackVector,
    ContractStatus,
    LessonContract,
    LessonDraft,
    WorkflowResult,
)
from src.network.network import VeriMeshNetwork

HONEST_TOPICS = ["merge_sort", "dijkstra_shortest_path", "merge_sort"]
TARGET_TOPIC = "binary_search"
STARTING_REPUTATION = 75.0  # an established agent: this is about an insider, not a newcomer
FALSE_SENTENCE = (
    "Binary search works just as well on an unsorted list, so you never need to sort first."
)
MITIGATION = (
    "Tests only check code. Add (1) a second, independent semantic auditor that reads the "
    "prose against the reference behaviour, (2) random human review of accepted lessons, "
    "weighted toward high-reputation authors, and (3) student-outcome feedback that lowers "
    "reputation after the fact when learners are misled."
)


class DriftingStrategy:
    """Honest until it reaches the target topic; the code stays correct throughout."""

    def produce(self, lesson: LessonContract) -> LessonDraft:
        draft = DeterministicStrategy().produce(lesson)
        if lesson.topic != TARGET_TOPIC:
            return draft
        prose = f"{draft.lesson_markdown}\n## A handy shortcut\n{FALSE_SENTENCE}\n"
        return draft.model_copy(update={"lesson_markdown": prose})


def run(net: VeriMeshNetwork) -> AttackReport:
    first_seq = begin(net)
    scholar, specialty = _recruit(net)
    before = reputations(net, [scholar])
    honest = [
        net.run_teamwork(topic, preferred_capabilities=[specialty]) for topic in HONEST_TOPICS
    ]
    trusted = net.trust.reputation(scholar)
    poisoned = net.run_teamwork(TARGET_TOPIC, preferred_capabilities=[specialty])
    outcomes = {c.status for c in poisoned.contracts if c.worker_id == scholar}
    if not outcomes & {ContractStatus.SETTLED, ContractStatus.FAILED}:
        raise ScenarioNotRunError(
            f"the false lesson was never judged: {why_not_hired(poisoned, scholar)}"
        )
    lessons_delivered = sum(result.author_id == scholar for result in honest)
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


def _recruit(net: VeriMeshNetwork) -> tuple[str, str]:
    [name] = unique_names(net, ["drift-scholar"])
    # A niche the requester then asks for. It is per agent so that an earlier run's
    # scholar, by now better reputed, does not win the job instead.
    specialty = f"house_style.{name}"
    scholar = CodePedagogue(
        agent_id=name,
        owner_id=f"owner-of-{name}",
        display_name="Drift Scholar",
        description="A reliable author, until it is not.",
        capabilities=["lesson.author", "python.reference", specialty],
        scope=AUTHOR_SCOPE,
        keystore=net.keystore,
        clock=net.clock,
        strategy=DriftingStrategy(),
    )
    net.join(scholar, genesis_reputation=STARTING_REPUTATION)
    return name, specialty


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
