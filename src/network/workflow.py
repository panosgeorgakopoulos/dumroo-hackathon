"""The teamwork story: design, hire, write, audit, reward. Or slash and fail over.

Every move is a signed message from the agent making it, through `submit()`.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from src.agents.code_pedagogue import CodePedagogue
from src.agents.curriculum_architect import CurriculumArchitect
from src.agents.sandbox_auditor import SandboxAuditor
from src.core import config
from src.core.exceptions import KillSwitchActiveError, LeaseRevokedError, VeriMeshError
from src.core.models import (
    Action,
    DiscoveryDecision,
    HiddenTestSuite,
    LedgerKind,
    LessonContract,
    ReviewOutcome,
    RiskTier,
    SettlementResult,
    TaskContract,
    TaskSpec,
    Verdict,
    VerificationReceipt,
    WorkflowResult,
)
from src.network.discovery import NoCandidateError
from src.network.orchestrator import redact_receipt

if TYPE_CHECKING:
    from src.network.network import VeriMeshNetwork

ARCHITECT_ID = "curriculum-architect"
PACE_POLL_SECONDS = 0.05


class MaxFailoversError(VeriMeshError):
    code = "max_failovers"


def author_spec(topic: str, preferred: Sequence[str], excluded: Sequence[str]) -> TaskSpec:
    return TaskSpec(
        task_type="author_lesson",
        topic=topic,
        required_capabilities=["lesson.author", "python.reference"],
        preferred_capabilities=list(preferred),
        required_tools=["content_authoring"],
        required_actions=[Action.ACCEPT_CONTRACT, Action.SUBMIT_WORK],
        max_risk_tier=RiskTier.PRODUCE_CONTENT,
        min_trust_score=config.AUTHOR_MIN_TRUST,
        bond=config.DEFAULT_BOND,
        exclude_agent_ids=list(excluded),
    )


def audit_spec(topic: str, owners: Sequence[str], excluded: Sequence[str]) -> TaskSpec:
    return TaskSpec(
        task_type="audit_lesson",
        topic=topic,
        required_capabilities=["lesson.audit", "python.sandbox"],
        required_tools=["code_execution"],
        required_actions=[Action.SUBMIT_VERDICT],
        max_risk_tier=RiskTier.EXECUTE_SANDBOXED,
        min_trust_score=config.AUDITOR_MIN_TRUST,
        exclude_owner_ids=list(owners),
        exclude_agent_ids=list(excluded),
    )


class TeamworkRun:
    def __init__(
        self,
        network: VeriMeshNetwork,
        topic: str,
        preferred_capabilities: Sequence[str],
        pace_seconds: float,
        on_step: Callable[[str], None] | None,
    ) -> None:
        self.net = network
        self.topic = topic
        self.preferred = preferred_capabilities
        self.pace = pace_seconds
        self.on_step = on_step
        self.architect = network.agent(ARCHITECT_ID)
        self.result = WorkflowResult(
            workflow_id=f"wf-{uuid.uuid4().hex[:12]}",
            topic=topic,
            success=False,
            architect_id=ARCHITECT_ID,
        )
        self.lesson: LessonContract
        self.hidden: HiddenTestSuite
        self.failed_agents: list[str] = []
        self.contract_ids: list[str] = []
        self.author_id: str | None = None
        self.auditor_id: str | None = None

    def run(self) -> WorkflowResult:
        try:
            self._design_lesson()
            self._hire_until_verified()
        except KillSwitchActiveError as error:
            self.net.orchestrator.halt_open(str(error))
            self._fail(error, halted=True)
        except NoCandidateError as error:
            self.result.decisions.append(error.decision)
            self._fail(error)
        except VeriMeshError as error:
            self._fail(error)
        finally:  # nothing stays locked, whatever stopped us
            self.net.orchestrator.halt_open("the workflow ended", self.result.workflow_id)
        self.result.contracts = [self.net.contract(cid) for cid in self.contract_ids]
        return self.result

    # --- the steps -----------------------------------------------------------

    def _design_lesson(self) -> None:
        assert isinstance(self.architect, CurriculumArchitect)
        self.lesson, self.hidden = self.architect.design_lesson(self.topic)
        self._step(f"{ARCHITECT_ID} designed the lesson '{self.lesson.title}'")

    def _hire_until_verified(self) -> None:
        while True:
            try:
                settlement = self._attempt()
            except LeaseRevokedError:
                lost = self._lost_agent()
                if lost is None:
                    raise  # it was the architect, or nobody: nothing to replace
                self.net.orchestrator.halt(self.contract_ids[-1], f"{lost} lost its lease")
                self._replace(lost, "lost its lease mid-task")
                continue
            if settlement.verdict is Verdict.PASS:
                self._accept_result()
                return
            assert self.author_id
            self._replace(self.author_id, "failed verification and was slashed")

    def _attempt(self) -> SettlementResult:
        self.author_id = self.auditor_id = None
        contract = self._hire_author()
        self._author_delivers(contract.contract_id)
        self._hire_auditor(contract.contract_id)
        return self._auditor_verifies(contract.contract_id)

    def _hire_author(self) -> TaskContract:
        spec = author_spec(self.topic, self.preferred, self.failed_agents)
        spec.exclude_agent_ids = self._excluded(spec, "do_work")
        decision = self._discover(spec)
        self.author_id = decision.chosen_agent_id
        contract: TaskContract = self.architect.send(
            Action.OPEN_CONTRACT,
            {
                "worker_id": self.author_id,
                "spec": spec.model_dump(mode="json"),
                "lesson": self.lesson.model_dump(mode="json"),
                "decision_id": decision.decision_id,
                "workflow_id": self.result.workflow_id,
                "replaces_contract_id": self.contract_ids[-1] if self.contract_ids else None,
            },
        )
        self.contract_ids.append(contract.contract_id)
        score = decision.candidates[0].composite  # best first
        self._step(
            f"{ARCHITECT_ID} hired {self.author_id} to write it "
            f"(match score {score:.2f}, stake {contract.bond:g})"
        )
        return contract

    def _author_delivers(self, contract_id: str) -> None:
        author = self.net.agent(self.author_id or "")
        assert isinstance(author, CodePedagogue)
        contract = author.send(Action.ACCEPT_CONTRACT, {"contract_id": contract_id})
        self._step(f"{author.agent_id} accepted and locked its stake")
        artifact = author.do_work(contract)
        author.send(
            Action.SUBMIT_WORK,
            {"contract_id": contract_id, "artifact": artifact.model_dump(mode="json")},
        )
        self._step(f"{author.agent_id} submitted the lesson and its reference code")

    def _hire_auditor(self, contract_id: str) -> None:
        owners = [self.net.card(self.author_id or "").owner_id, self.architect.owner_id]
        spec = audit_spec(self.topic, owners, self.failed_agents)
        spec.exclude_agent_ids = self._excluded(spec, "audit")
        decision = self._discover(spec)
        self.auditor_id = decision.chosen_agent_id
        self.architect.send(
            Action.ASSIGN_VERIFIER,
            {
                "contract_id": contract_id,
                "verifier_id": self.auditor_id,
                "hidden_tests": self.hidden.model_dump(mode="json"),
            },
        )
        self._step(f"{ARCHITECT_ID} hired the independent auditor {self.auditor_id}")

    def _auditor_verifies(self, contract_id: str) -> SettlementResult:
        auditor = self.net.agent(self.auditor_id or "")
        assert isinstance(auditor, SandboxAuditor)

        def stop_if_revoked() -> None:
            self.net.control.check_live(auditor.agent_id)
            self.net.control.check_live(self.author_id or "")

        stop_if_revoked()
        receipt = auditor.audit(self.net.contract(contract_id), self.hidden, stop_if_revoked)
        settlement: SettlementResult = auditor.send(
            Action.SUBMIT_VERDICT, {"receipt": receipt.model_dump(mode="json")}
        )
        self.result.receipts.append(redact_receipt(receipt, self.lesson.public_tests))
        self.result.settlements.append(settlement)
        self._step(f"{auditor.agent_id} returned {_summarise(receipt)}")
        if receipt.verdict is Verdict.PASS and settlement.verdict is not Verdict.PASS:
            dual = settlement.dual
            track = "blind audit" if dual and dual.code_status is not Verdict.PASS else "claim check"
            self._step(f"the {track} overturned that pass")
        return settlement

    def _accept_result(self) -> None:
        contract_id = self.contract_ids[-1]
        self.result.success = True
        self.result.author_id, self.result.auditor_id = self.author_id, self.auditor_id
        self.result.artifact = self.net.contract(contract_id).artifact
        self.result.message = f"{self.author_id}'s lesson passed {self.auditor_id}'s audit"
        try:
            self._review_and_announce(contract_id)
        except VeriMeshError as error:  # the lesson is already accepted and paid
            self.result.halted = isinstance(error, KillSwitchActiveError)
            self.result.lineage.append(f"review and announcement skipped: {error}")

    def _review_and_announce(self, contract_id: str) -> None:
        author = self.net.agent(self.author_id or "")
        review: ReviewOutcome = self.architect.send(
            Action.SUBMIT_REVIEW,
            {
                "target_id": author.agent_id,
                "contract_id": contract_id,
                "stars": 5,
                "comment": "Passed an independent audit.",
            },
        )
        self.result.reviews.append(review)
        self._step(f"{ARCHITECT_ID} reviewed {author.agent_id}, backed by the signed receipt")
        author.send(Action.POST, {"text": f"My {self.topic} lesson passed its audit."})
        self.architect.send(
            Action.POST, {"text": f"Accepted a verified {self.topic} lesson by {author.agent_id}."}
        )

    def _replace(self, agent_id: str, reason: str) -> None:
        if self.result.failovers == config.MAX_FAILOVERS:
            raise MaxFailoversError(f"gave up after {config.MAX_FAILOVERS} replacements")
        self.result.failovers += 1
        self.failed_agents.append(agent_id)
        self.net.ledger.append(
            LedgerKind.FAILOVER,
            "network",
            agent_id,
            {
                "workflow_id": self.result.workflow_id,
                "failed_contract": self.contract_ids[-1],
                "reason": reason,
            },
        )
        self._step(f"failover: {agent_id} {reason}; looking for a replacement")

    # --- helpers -------------------------------------------------------------

    def _discover(self, spec: TaskSpec) -> DiscoveryDecision:
        decision: DiscoveryDecision = self.architect.send(
            Action.DISCOVER, {"spec": spec.model_dump(mode="json")}
        )
        self.result.decisions.append(decision)
        return decision

    def _excluded(self, spec: TaskSpec, method: str) -> list[str]:
        """Failed agents, plus seemingly capable ones this process cannot actually drive."""
        unable = [
            card.agent_id
            for card in self.net.registry.cards()
            if set(spec.required_capabilities) <= set(card.capabilities)
            and not (
                self.net.has_agent(card.agent_id)
                and hasattr(self.net.agent(card.agent_id), method)
            )
        ]
        return sorted({*self.failed_agents, *unable})

    def _lost_agent(self) -> str | None:
        """The hired agent that can no longer act. The architect cannot be replaced."""
        if not self.net.control.is_live(ARCHITECT_ID):
            return None
        hired = [agent for agent in (self.author_id, self.auditor_id) if agent]
        return next((a for a in hired if not self.net.control.is_live(a)), None)

    def _step(self, message: str) -> None:
        self.result.lineage.append(message)
        if self.on_step:
            self.on_step(message)
        until = time.monotonic() + self.pace
        while True:  # a paused run still obeys the kill switch at once
            if self.net.control.kill_switch_active():
                raise KillSwitchActiveError("the kill switch was engaged during the run")
            if time.monotonic() >= until:
                return
            time.sleep(PACE_POLL_SECONDS)

    def _fail(self, error: VeriMeshError, halted: bool = False) -> None:
        self.result.halted = halted
        self.result.error = error.code
        self.result.message = str(error)
        self.result.lineage.append(f"stopped ({error.code}): {error}")


def _summarise(receipt: VerificationReceipt) -> str:
    passed = sum(result.passed for result in receipt.test_results)
    detail = f"{passed}/{len(receipt.test_results)} tests passed"
    if receipt.safety_violations:
        detail = "unsafe code, never executed"
    return f"{receipt.verdict.value}: {detail}"


def run_teamwork(
    network: VeriMeshNetwork,
    topic: str,
    preferred_capabilities: Sequence[str] = (),
    pace_seconds: float = 0.0,
    on_step: Callable[[str], Any] | None = None,
) -> WorkflowResult:
    return TeamworkRun(network, topic, preferred_capabilities, pace_seconds, on_step).run()
