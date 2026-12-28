"""The second look at a passed audit: auditors nobody could choose or predict."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from src.agents.sandbox import run_tests, static_safety_check
from src.core import config
from src.core.exceptions import FraudProofRejectedError, SignatureError
from src.core.interfaces import AbortCheck, DatabaseAPI, KeyPairAPI, TrustEngineAPI
from src.core.models import (
    AuditVote,
    FraudProof,
    HiddenTestSuite,
    RiskTier,
    TaskContract,
    Verdict,
    VrfDraw,
)
from src.crypto.identity import verify_payload
from src.integrity import vrf
from src.network.control import ControlPlane
from src.network.registry import AgentRegistry

if TYPE_CHECKING:
    from src.agents.base import BaseAgent


@dataclass(frozen=True)
class Replayed:
    """What the network itself reproduced."""

    reason: str
    consistent: bool  # failed every time: an honest first auditor would have seen it


@dataclass
class Disproof:
    accuser: str
    kind: str
    replayed: Replayed


@dataclass
class SecondLook:
    draw: VrfDraw | None
    votes: list[AuditVote] = field(default_factory=list)
    disproof: Disproof | None = None


Replay = Callable[[TaskContract, FraudProof], Replayed]


class BlindPanel:
    def __init__(
        self,
        db: DatabaseAPI,
        registry: AgentRegistry,
        trust: TrustEngineAPI,
        control: ControlPlane,
        key: KeyPairAPI,
        agents: Mapping[str, BaseAgent],
    ) -> None:
        self._db = db
        self._registry = registry
        self._trust = trust
        self._control = control
        self._key = key
        self._agents = agents  # the live mapping of agents running in this process

    def eligible(self, contract: TaskContract) -> list[str]:
        """Who may grade this blind: independent of every party, and able to run code."""
        taken = {
            self._registry.card(agent_id).owner_id
            for agent_id in (contract.requester_id, contract.worker_id, contract.verifier_id)
            if agent_id
        }
        return sorted(
            agent_id
            for agent_id, agent in list(self._agents.items())
            if callable(getattr(agent, "audit", None))
            and self._registry.card(agent_id).owner_id not in taken
            and self._control.is_live(agent_id)
            and self._may_execute(agent_id)
            and self._trust.is_qualified_verifier(contract, agent_id)
            and not self._trust.is_sybil_flagged(agent_id)
        )

    def size(self, contract: TaskContract) -> int:
        row = self._db.one(
            "SELECT completed + failed AS n FROM reputation WHERE agent_id = ?",
            (contract.worker_id,),
        )
        untested = not row or not row["n"]
        risky = contract.spec.max_risk_tier >= RiskTier.EXECUTE_SANDBOXED
        return config.BLIND_AUDITORS_HIGH_RISK if risky or untested else config.BLIND_AUDITORS

    def look(
        self,
        contract: TaskContract,
        hidden: HiddenTestSuite,
        epoch_seed: str,
        replay: Replay,
        abort_check: AbortCheck,
    ) -> SecondLook:
        """Run the drawn auditors. Runs code, so never call this inside a transaction."""
        drawn = vrf.draw(
            self._key, contract.contract_id, epoch_seed, self.eligible(contract),
            self.size(contract),
        )  # fmt: skip
        result = SecondLook(draw=drawn)
        for agent_id in drawn.chosen:
            abort_check()
            self._hear(agent_id, contract, hidden, replay, abort_check, result)
        if result.disproof is None:  # drawn auditors can collude too: a PASS is never enough
            self._rerun(contract, hidden, replay, abort_check, result)
        return result

    def _hear(
        self,
        agent_id: str,
        contract: TaskContract,
        hidden: HiddenTestSuite,
        replay: Replay,
        abort_check: AbortCheck,
        result: SecondLook,
    ) -> None:
        receipt = self._agents[agent_id].audit(  # type: ignore[attr-defined]
            contract.model_copy(deep=True), hidden.model_copy(deep=True), abort_check
        )
        assert contract.artifact
        if (receipt.auditor_id, receipt.contract_id, receipt.artifact_hash) != (
            agent_id,
            contract.contract_id,
            contract.artifact.artifact_hash,
        ) or not self._control.is_live(agent_id):
            return
        try:
            verify_payload(
                self._registry.public_key(agent_id), receipt.signing_payload(), receipt.signature
            )
        except SignatureError:
            return
        result.votes.append(
            AuditVote(
                auditor_id=agent_id,
                source="blind",
                verdict=receipt.verdict,
                receipt_id=receipt.receipt_id,
            )
        )
        proof = receipt.fraud_proof
        if receipt.verdict is Verdict.FRAUD_PROOF and proof and result.disproof is None:
            try:  # evidence outranks votes, but only evidence the network can reproduce
                result.disproof = Disproof(agent_id, proof.kind, replay(contract, proof))
            except FraudProofRejectedError:
                pass

    def _rerun(
        self,
        contract: TaskContract,
        hidden: HiddenTestSuite,
        replay: Replay,
        abort_check: AbortCheck,
        result: SecondLook,
    ) -> None:
        """No auditor disproved it: the network grades the committed tests itself."""
        lesson, artifact = contract.lesson, contract.artifact
        assert lesson and artifact
        proof = FraudProof(
            contract_id=contract.contract_id,
            accused_id=contract.worker_id,
            artifact_hash=artifact.artifact_hash,
            kind="unsafe_code",
            violations=static_safety_check(artifact.reference_code),
        )
        failed = bool(proof.violations)
        if not failed:
            tests = [*lesson.public_tests, *hidden.tests]
            run = run_tests(
                artifact.reference_code, lesson.function_name, tests, abort_check=abort_check
            )
            for test, outcome in zip(tests, run.results, strict=True):
                if not outcome.passed:
                    proof.kind, proof.counterexample, failed = "failing_test", test, True
                    break
        verdict = Verdict.FRAUD_PROOF if failed else Verdict.PASS
        result.votes.append(AuditVote(auditor_id="network", source="network", verdict=verdict))
        if failed:
            try:
                result.disproof = Disproof("network", proof.kind, replay(contract, proof))
            except FraudProofRejectedError:
                pass  # it did not fail again, and _replay has already tried three times

    def _may_execute(self, agent_id: str) -> bool:
        scope = self._control.effective_scope(agent_id)
        return (
            "code_execution" in scope.allowed_tools
            and scope.max_risk_tier >= RiskTier.EXECUTE_SANDBOXED
        )
