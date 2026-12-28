"""Checks someone else's code and signs a verdict that the network can replay."""

from __future__ import annotations

import uuid

from src.agents.base import BaseAgent
from src.agents.sandbox import run_tests, static_safety_check
from src.core.interfaces import AbortCheck
from src.core.models import (
    Action,
    FraudProof,
    HiddenTestSuite,
    PermissionScope,
    RiskTier,
    TaskContract,
    TestResult,
    Verdict,
    VerificationReceipt,
)

CAPABILITIES = ["lesson.audit", "python.sandbox"]
SCOPE = PermissionScope(
    allowed_tools=["code_execution"],
    permitted_actions=[Action.SUBMIT_VERDICT, Action.SUBMIT_REVIEW, Action.VOUCH, Action.POST],
    max_risk_tier=RiskTier.EXECUTE_SANDBOXED,
    rate_limit_per_minute=120,
)


class SandboxAuditor(BaseAgent):
    def audit(
        self,
        contract: TaskContract,
        hidden_suite: HiddenTestSuite,
        abort_check: AbortCheck | None = None,
    ) -> VerificationReceipt:
        lesson, artifact = contract.lesson, contract.artifact
        if lesson is None or artifact is None:
            raise ValueError(f"contract {contract.contract_id} has nothing to audit")
        receipt = VerificationReceipt(
            receipt_id=f"vr-{uuid.uuid4().hex[:12]}",
            contract_id=contract.contract_id,
            auditor_id=self.agent_id,
            artifact_hash=artifact.artifact_hash,
            verdict=Verdict.PASS,
            safety_violations=static_safety_check(artifact.reference_code),
            issued_at=self.clock(),
        )
        proof = FraudProof(
            contract_id=contract.contract_id,
            accused_id=artifact.author_id,
            artifact_hash=artifact.artifact_hash,
            kind="unsafe_code",
            violations=receipt.safety_violations,
        )
        if not receipt.safety_violations:  # unsafe code is never executed
            for tests, hidden in ((lesson.public_tests, False), (hidden_suite.tests, True)):
                run = run_tests(
                    artifact.reference_code,
                    lesson.function_name,
                    tests,
                    hidden=hidden,
                    abort_check=abort_check,
                )
                receipt.test_results += run.results
                receipt.isolation_layers = run.isolation_layers
                receipt.duration_ms += run.duration_ms
        failure = _first_failure(receipt.test_results)
        if failure:
            every_test = [*lesson.public_tests, *hidden_suite.tests]
            proof.kind = "failing_test"
            proof.counterexample = next(t for t in every_test if t.name == failure.name)
            proof.observed, proof.error = failure.observed, failure.error
        if failure or receipt.safety_violations:
            receipt.verdict, receipt.fraud_proof = Verdict.FRAUD_PROOF, proof
        receipt.signature = self.key.sign(receipt.signing_payload())
        return receipt


def _first_failure(results: list[TestResult]) -> TestResult | None:
    return next((result for result in results if not result.passed), None)
