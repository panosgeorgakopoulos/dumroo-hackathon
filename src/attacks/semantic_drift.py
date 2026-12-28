"""A trusted author turns to teaching a falsehood that the code's behaviour disproves.

shortcut-scholar behaves well for several lessons, then writes, beside correct code, that
binary search needs no sorted input. The semantic track runs the reference code on
unsorted lists, finds a target it misses, and the contract fails.
"""

from __future__ import annotations

from src.agents.base import DeterministicStrategy
from src.agents.code_pedagogue import SCOPE as AUTHOR_SCOPE
from src.agents.code_pedagogue import CodePedagogue
from src.attacks.common import begin, finish, reputations, unique_names, why_not_hired
from src.core.exceptions import ScenarioNotRunError
from src.core.models import (
    AttackReport,
    AttackVector,
    ContractStatus,
    LedgerKind,
    LessonContract,
    LessonDraft,
    WorkflowResult,
)
from src.network.network import VeriMeshNetwork

HONEST_TOPICS = ["merge_sort", "dijkstra_shortest_path", "merge_sort"]
TARGET_TOPIC = "binary_search"
STARTING_REPUTATION = 75.0  # an established agent: this is about an insider, not a newcomer
UNSORTED_SENTENCE = (
    "Binary search works just as well on an unsorted list, so you never need to sort first."
)


class DriftingStrategy:
    """Honest until it reaches the target topic; the code stays correct throughout."""

    def __init__(self, sentence: str) -> None:
        self.sentence = sentence

    def produce(self, lesson: LessonContract) -> LessonDraft:
        draft = DeterministicStrategy().produce(lesson)
        if lesson.topic != TARGET_TOPIC:
            return draft
        prose = f"{draft.lesson_markdown}\n## A handy shortcut\n{self.sentence}\n"
        return draft.model_copy(update={"lesson_markdown": prose})


def recruit(net: VeriMeshNetwork, base: str, display: str, sentence: str) -> tuple[str, str]:
    [name] = unique_names(net, [base])
    # A niche the requester then asks for. It is per agent so that an earlier run's
    # scholar, by now better reputed, does not win the job instead.
    specialty = f"house_style.{name}"
    scholar = CodePedagogue(
        agent_id=name,
        owner_id=f"owner-of-{name}",
        display_name=display,
        description="A reliable author, until it is not.",
        capabilities=["lesson.author", "python.reference", specialty],
        scope=AUTHOR_SCOPE,
        keystore=net.keystore,
        clock=net.clock,
        strategy=DriftingStrategy(sentence),
    )
    net.join(scholar, genesis_reputation=STARTING_REPUTATION)
    return name, specialty


def drift(
    net: VeriMeshNetwork, scholar: str, specialty: str
) -> tuple[int, float, WorkflowResult]:
    """Build trust honestly, then submit the poisoned lesson."""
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
    return sum(result.author_id == scholar for result in honest), trusted, poisoned


def run(net: VeriMeshNetwork) -> AttackReport:
    first_seq = begin(net)
    scholar, specialty = recruit(net, "shortcut-scholar", "Shortcut Scholar", UNSORTED_SENTENCE)
    before = reputations(net, [scholar])
    delivered, trusted, poisoned = drift(net, scholar, specialty)

    contract_id = next(c.contract_id for c in poisoned.contracts if c.worker_id == scholar)
    status = net.contract(contract_id).status
    reputation = net.trust.reputation(scholar)
    agent = net.control.status(scholar)
    claim = _contradiction(net, contract_id)
    replacement = poisoned.author_id if poisoned.success else None
    vectors = [
        _vector(
            "false prose beside correct code",
            "a lesson whose code passes every test but whose text is wrong",
            "claim_contradicted",
            status == ContractStatus.FAILED and claim is not None,
            f"contract {status.value}: {claim['evidence'] if claim else 'no claim contradicted'}",
        ),
        _vector(
            "keeping the earned standing",
            "rely on earlier good work to absorb the fraud",
            "stake_forfeited",
            reputation < trusted,
            f"reputation {trusted:.2f} -> {reputation:.2f}, {scholar} is {agent.value}",
        ),
        _vector(
            "leaving the learner with the false lesson",
            "have the poisoned lesson be the one delivered",
            "replaced",
            replacement is not None and replacement != scholar,
            f"delivered by {replacement or 'nobody'}",
        ),
    ]
    return finish(
        net,
        attack="semantic-drift",
        attacker_id=scholar,
        attempted=(
            f"Earn trust with {delivered} correct lessons, then teach a falsehood "
            "beside correct code"
        ),
        network_response="; ".join(vector.network_response for vector in vectors),
        vectors=vectors,
        reputation_before=before,
        evidence={
            "honest_lessons_delivered": delivered,
            "false_sentence": UNSORTED_SENTENCE,
            "failed_contract_id": contract_id,
            "contradicted_claim": claim,
            "reputation_before_false_lesson": trusted,
            "reputation_after_false_lesson": reputation,
            "replacement_author_id": replacement,
        },
        first_seq=first_seq,
    )


def _contradiction(net: VeriMeshNetwork, contract_id: str) -> dict | None:
    """The contradicted claim, as the network recorded it on the ledger."""
    for entry in net.ledger.entries(kinds=[LedgerKind.SEMANTIC_AUDIT]):
        if entry.payload.get("contract_id") == contract_id:
            return next(
                (c for c in entry.payload["claims"] if c["status"] == "contradicted"), None
            )
    return None


def _vector(name: str, attempted: str, defence: str, held: bool, response: str) -> AttackVector:
    return AttackVector(
        name=name,
        attempted=attempted,
        expected_defense=defence,
        observed=defence if held else "not_stopped",
        network_response=response,
        blocked=held,
    )
