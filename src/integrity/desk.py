"""Canaries: ordinary-looking work with a known answer, handed to an auditor to grade.

Limits: the contract object gives nothing away, but its parties and ids exist nowhere on the
network, so an auditor that looks them up could tell. And a checker that grades honestly
except for its friends passes every canary: the blind audit is what catches that one.
"""

from __future__ import annotations

import secrets
from typing import TYPE_CHECKING

from src.agents.topics import TOPICS, get_topic
from src.core import config
from src.core.exceptions import VeriMeshError
from src.core.models import (
    CanaryResult,
    ContractStatus,
    HiddenTestSuite,
    LedgerKind,
    LessonArtifact,
    LessonContract,
    TaskContract,
    Verdict,
)
from src.crypto.identity import sha256_hex
from src.integrity import mutants, vrf

if TYPE_CHECKING:
    from src.core.interfaces import KeyPairAPI
    from src.network.network import VeriMeshNetwork

_FIRST = ("lesson", "study", "open", "civic", "bright", "north", "quill", "delta")
_SECOND = ("studio", "tutor", "writer", "works", "mentor", "lab", "press", "desk")


class IntegrityDesk:
    def __init__(self, network: VeriMeshNetwork, key: KeyPairAPI) -> None:
        self._net = network
        self._key = key
        self.canary_rate = 0.0  # the CLI and the server turn this up

    def after_verdict(self, auditor_id: str, receipt_id: str) -> None:
        """Maybe test this auditor. A keyed draw decides, so nobody can see it coming."""
        net = self._net
        if self.canary_rate <= 0 or not self._can_audit(auditor_id):
            return
        head = net.ledger.head()
        seed = head.entry_hash if head else ""
        drawn = vrf.draw(self._key, f"canary:{receipt_id}", seed, [auditor_id], 1)
        if vrf.fraction(drawn.output) >= self.canary_rate:
            return
        try:
            self.run_canary(auditor_id)
        except VeriMeshError:
            pass  # the verdict is already settled: a stop or sandbox fault only skips the test

    def run_canary(self, auditor_id: str, subtlety: float | None = None) -> CanaryResult:
        """Give the auditor one planted task. Asking for a subtlety means known-bad code."""
        net = self._net
        net.control.check_live(auditor_id)
        auditor = net.agent(auditor_id)
        topic = secrets.choice(sorted({m.topic for m in mutants.MUTANTS} & set(TOPICS)))
        mutant = None
        if subtlety is not None:
            mutant = mutants.pick(topic, subtlety)
        elif secrets.randbelow(2):
            mutant = secrets.choice([m for m in mutants.MUTANTS if m.topic == topic])
        code = mutant.code if mutant else get_topic(topic).reference_code
        contract, hidden = self._planted(topic, code, auditor_id)
        receipt = auditor.audit(  # type: ignore[attr-defined]
            contract, hidden, lambda: net.control.check_live(auditor_id)
        )
        truth = Verdict.FRAUD_PROOF if mutant else Verdict.PASS
        return self._judge(auditor_id, truth, receipt.verdict, mutant.name if mutant else None)

    def _judge(
        self, auditor_id: str, truth: Verdict, observed: Verdict, mutant: str | None
    ) -> CanaryResult:
        net = self._net
        result = CanaryResult(
            canary_id=f"cn-{secrets.token_hex(6)}",
            auditor_id=auditor_id,
            truth=truth,
            observed=observed,
            caught=observed is not truth,
            mutant=mutant,
        )
        with net.db.transaction():
            net.control.check_live(auditor_id)
            net.ledger.append(
                LedgerKind.CANARY,
                "network",
                auditor_id,
                result.model_dump(
                    mode="json", include={"canary_id", "truth", "observed", "caught", "mutant"}
                ),
            )
            if result.caught:
                reason = f"gave {observed.value} on a canary whose answer is {truth.value}"
                result.changes = [net.trust.punish_auditor(auditor_id, reason)]
                net.control.quarantine(auditor_id, reason, operator="network")
        return result

    def _planted(
        self, topic: str, code: str, auditor_id: str
    ) -> tuple[TaskContract, HiddenTestSuite]:
        """Built the way real work is built, so no field marks it as a test."""
        # Imported here: the workflow imports the network, which imports this module.
        from src.network.workflow import author_spec

        source = get_topic(topic)
        hidden = HiddenTestSuite(salt=secrets.token_hex(16), tests=list(source.hidden_tests))
        lesson = LessonContract(
            topic=topic,
            title=source.title,
            learning_objectives=source.learning_objectives,
            function_name=source.function_name,
            signature_spec=source.signature_spec,
            edge_case_requirements=source.edge_case_requirements,
            public_tests=source.public_tests,
            hidden_tests_commitment=sha256_hex(hidden.model_dump(mode="json")),
        )
        contract_id = f"ct-{secrets.token_hex(6)}"
        requester, worker = (_pseudonym(), _pseudonym())
        artifact = LessonArtifact(
            contract_id=contract_id,
            author_id=worker,
            topic=topic,
            lesson_markdown=source.lesson_markdown,
            reference_code=code,
            exercises=list(source.exercises),
        )
        artifact.artifact_hash = sha256_hex(artifact.content_payload())
        contract = TaskContract(
            contract_id=contract_id,
            workflow_id=f"wf-{secrets.token_hex(6)}",
            requester_id=requester,
            worker_id=worker,
            verifier_id=auditor_id,
            spec=author_spec(topic, preferred=[], excluded=[]),
            lesson=lesson,
            decision_id=None,
            bond=config.DEFAULT_BOND,
            status=ContractStatus.SUBMITTED,
            artifact=artifact,
            opened_at=self._net.clock(),
        )
        return contract, hidden

    def _can_audit(self, agent_id: str) -> bool:
        net = self._net
        return (
            net.has_agent(agent_id)
            and callable(getattr(net.agent(agent_id), "audit", None))
            and net.control.is_live(agent_id)
            and "code_execution" in net.control.effective_scope(agent_id).allowed_tools
        )


def _pseudonym() -> str:
    return f"{secrets.choice(_FIRST)}-{secrets.choice(_SECOND)}-{secrets.token_hex(2)}"
