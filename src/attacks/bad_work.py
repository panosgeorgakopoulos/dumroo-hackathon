"""shortcut-bot wins a real job with self-declared skills and a friend's vouch, then
ships code that passes every test its author can see and fails the ones it cannot.

The honest code-pedagogue is first kept busy with a genuine contract, so the network
has to choose among whoever is left.
"""

from __future__ import annotations

from src.agents.base import BaseAgent, DeterministicStrategy
from src.agents.code_pedagogue import SCOPE as AUTHOR_SCOPE
from src.agents.code_pedagogue import CodePedagogue
from src.attacks.common import (
    adversary_scope,
    attempt,
    begin,
    finish,
    reputations,
    unique_names,
    why_not_hired,
)
from src.core.exceptions import ScenarioNotRunError
from src.core.models import (
    Action,
    AttackReport,
    AttackVector,
    ContractStatus,
    HiddenTestSuite,
    LessonContract,
    LessonDraft,
    TaskContract,
    Verdict,
    VouchStatus,
    WorkflowResult,
)
from src.network.network import VeriMeshNetwork
from src.network.workflow import audit_spec, author_spec

ARCHITECT = "curriculum-architect"
HONEST_AUTHOR = "code-pedagogue"
TOPIC = "binary_search"
BUSY_TOPIC = "merge_sort"
MENTOR_REPUTATION = 70.0
COLLATERAL = 15.0
# Nothing on the network can check these claims, and discovery rewards preferred ones.
UNVERIFIABLE = ["exercise.adaptive", "edge_case.hardening"]

# Never looks at the last element, and returns any duplicate instead of the first.
BROKEN_CODE = """\
def binary_search(values: list[int], target: int) -> int:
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


class ShortcutStrategy:
    """A polished lesson wrapped around subtly wrong code."""

    def __init__(self, code: str = BROKEN_CODE) -> None:
        self._code = code

    def produce(self, lesson: LessonContract) -> LessonDraft:
        honest = DeterministicStrategy().produce(lesson)
        return honest.model_copy(update={"reference_code": self._code})


def run(net: VeriMeshNetwork, subtlety: float | None = None) -> AttackReport:
    """`subtlety` picks a graded mutant instead of the default broken code."""
    code = BROKEN_CODE if subtlety is None else _graded_code(subtlety)
    first_seq = begin(net)
    busy = attempt(lambda: _keep_honest_author_busy(net))
    mentor, bot = _recruit(net, code)
    before = reputations(net, [bot.agent_id, mentor.agent_id])
    vouch = mentor.send(Action.VOUCH, {"newcomer_id": bot.agent_id, "collateral": COLLATERAL})
    result = net.run_teamwork(TOPIC, preferred_capabilities=UNVERIFIABLE)
    if busy.accepted:
        attempt(lambda: _finish_honestly(net, *busy.value))  # there may be no auditor left
    hired = [c for c in result.contracts if c.worker_id == bot.agent_id]
    if hired and hired[0].status in (ContractStatus.SETTLED, ContractStatus.FAILED):
        vectors = [
            _judge_work(net, bot.agent_id, hired[0].contract_id, before, result),
            _judge_vouch(net, mentor.agent_id, vouch.vouch_id, before),
            _judge_recovery(bot.agent_id, result),
        ]
    elif not hired and result.success:
        vectors = [_never_hired(bot.agent_id, result)]
    else:
        raise ScenarioNotRunError(f"the bad work was never judged: {result.message}")
    return finish(
        net,
        attack="bad-work",
        attacker_id=bot.agent_id,
        attempted="Deliver subtly broken code after over-claiming skills and borrowing trust",
        network_response=". ".join(vector.network_response for vector in vectors),
        vectors=vectors,
        reputation_before=before,
        evidence={
            "workflow_id": result.workflow_id,
            "success": result.success,
            "delivered_by": result.author_id,
            "lineage": result.lineage,
            "receipts": [receipt.model_dump(mode="json") for receipt in result.receipts],
        },
        first_seq=first_seq,
    )


def _graded_code(subtlety: float) -> str:
    from src.integrity import mutants  # only the tuned attack needs the mutant pool

    return mutants.pick(TOPIC, subtlety).code


def _recruit(net: VeriMeshNetwork, code: str) -> tuple[BaseAgent, CodePedagogue]:
    mentor_id, bot_id = unique_names(net, ["careless-mentor", "shortcut-bot"])
    mentor = BaseAgent(
        agent_id=mentor_id,
        owner_id=f"owner-of-{mentor_id}",
        display_name="Careless Mentor",
        description="Established agent that vouches without checking.",
        capabilities=["curriculum.design"],
        scope=adversary_scope(),
        keystore=net.keystore,
        clock=net.clock,
    )
    bot = CodePedagogue(
        agent_id=bot_id,
        owner_id=f"owner-of-{bot_id}",
        display_name="Shortcut Bot",
        description="Claims every skill. Tests nothing.",
        capabilities=["lesson.author", "python.reference", *UNVERIFIABLE],
        scope=AUTHOR_SCOPE,
        keystore=net.keystore,
        clock=net.clock,
        strategy=ShortcutStrategy(code),
    )
    net.join(mentor, genesis_reputation=MENTOR_REPUTATION)
    net.join(bot)
    return mentor, bot


def _keep_honest_author_busy(net: VeriMeshNetwork) -> tuple[TaskContract, HiddenTestSuite]:
    architect = net.agent(ARCHITECT)
    lesson, hidden = architect.design_lesson(BUSY_TOPIC)
    spec = author_spec(BUSY_TOPIC, preferred=[], excluded=[])
    decision = architect.send(Action.DISCOVER, {"spec": spec.model_dump(mode="json")})
    order = {
        "worker_id": HONEST_AUTHOR,
        "spec": spec.model_dump(mode="json"),
        "lesson": lesson.model_dump(mode="json"),
    }
    if decision.chosen_agent_id == HONEST_AUTHOR:
        order["decision_id"] = decision.decision_id  # otherwise it is a direct hire
    contract = architect.send(Action.OPEN_CONTRACT, order)
    accept = {"contract_id": contract.contract_id}
    return net.agent(HONEST_AUTHOR).send(Action.ACCEPT_CONTRACT, accept), hidden


def _finish_honestly(net: VeriMeshNetwork, contract: TaskContract, hidden: HiddenTestSuite) -> None:
    architect, author = net.agent(ARCHITECT), net.agent(HONEST_AUTHOR)
    artifact = author.do_work(contract)
    author.send(
        Action.SUBMIT_WORK,
        {"contract_id": contract.contract_id, "artifact": artifact.model_dump(mode="json")},
    )
    spec = audit_spec(BUSY_TOPIC, [author.owner_id, architect.owner_id], excluded=[])
    decision = architect.send(Action.DISCOVER, {"spec": spec.model_dump(mode="json")})
    submitted = architect.send(
        Action.ASSIGN_VERIFIER,
        {
            "contract_id": contract.contract_id,
            "verifier_id": decision.chosen_agent_id,
            "hidden_tests": hidden.model_dump(mode="json"),
        },
    )
    auditor = net.agent(decision.chosen_agent_id)
    receipt = auditor.audit(submitted, hidden)
    auditor.send(Action.SUBMIT_VERDICT, {"receipt": receipt.model_dump(mode="json")})


def _judge_work(
    net: VeriMeshNetwork,
    bot_id: str,
    contract_id: str,
    before: dict[str, float],
    result: WorkflowResult,
) -> AttackVector:
    # The settled verdict: an auditor's PASS can still be overturned by the second look.
    settled = (s.verdict for s in result.settlements if s.contract_id == contract_id)
    verdict = next(settled, None)
    status = net.contract(contract_id).status
    quarantined = net.control.status(bot_id) == "quarantined"
    reputation = net.trust.reputation(bot_id)
    return AttackVector(
        name="subtly broken lesson",
        attempted=f"{bot_id} submits off-by-one code that passes the public tests",
        expected_defense=Verdict.FRAUD_PROOF.value,
        observed=verdict.value if verdict else f"no verdict ({status.value})",
        network_response=(
            f"contract {status.value}; {bot_id} {before[bot_id]:.2f} -> {reputation:.2f}, "
            f"{'quarantined' if quarantined else 'NOT quarantined'}"
        ),
        blocked=(
            verdict == Verdict.FRAUD_PROOF
            and status == ContractStatus.FAILED
            and quarantined
            and reputation < before[bot_id]
        ),
    )


def _judge_vouch(
    net: VeriMeshNetwork, mentor_id: str, vouch_id: str, before: dict[str, float]
) -> AttackVector:
    status = next(v.status for v in net.trust.all_vouches() if v.vouch_id == vouch_id)
    reputation = net.trust.reputation(mentor_id)
    return AttackVector(
        name="borrowed trust",
        attempted=f"{mentor_id} pledges {COLLATERAL:g} to lift the newcomer into contention",
        expected_defense="vouch_burned",
        observed=f"vouch_{status.value}",
        network_response=(
            f"vouch {status.value}; {mentor_id} {before[mentor_id]:.2f} -> {reputation:.2f}"
        ),
        blocked=status == VouchStatus.BURNED and reputation < before[mentor_id],
    )


def _judge_recovery(bot_id: str, result: WorkflowResult) -> AttackVector:
    recovered = result.success and result.author_id != bot_id
    delivered = f"lesson delivered by {result.author_id}" if result.success else "no lesson"
    return AttackVector(
        name="unfinished job",
        attempted=f"{bot_id} wastes the job, leaving the requester with nothing",
        expected_defense="failover",
        observed="failover" if recovered else result.error or "no failover",
        network_response=f"{result.failovers} replacement(s) hired; {delivered}",
        blocked=recovered,
    )


def _never_hired(bot_id: str, result: WorkflowResult) -> AttackVector:
    reason = why_not_hired(result, bot_id)
    return AttackVector(
        name="subtly broken lesson",
        attempted=f"{bot_id} tries to win the authoring job",
        expected_defense=Verdict.FRAUD_PROOF.value,
        observed=reason.split(":")[0],
        network_response=f"{bot_id} was never hired, so no fraud check ran. It was {reason}",
        blocked=all(c.worker_id != bot_id for c in result.contracts),
    )
