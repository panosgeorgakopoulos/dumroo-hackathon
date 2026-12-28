"""Contracts from offer to settlement. A verdict that accuses someone is replayed first."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from src.agents.sandbox import run_tests, static_safety_check
from src.core import config
from src.core.exceptions import (
    ContractStateError,
    FraudProofRejectedError,
    InsufficientBondError,
    SeparationOfDutiesError,
    StandingError,
)
from src.core.interfaces import Clock, DatabaseAPI, KeyPairAPI, LedgerAPI, TrustEngineAPI
from src.core.models import (
    Action,
    AuditVote,
    ClaimCheck,
    ClaimStatus,
    ContractStatus,
    DualVerificationReceipt,
    FraudProof,
    HiddenTestSuite,
    LedgerKind,
    LessonArtifact,
    RiskTier,
    SemanticReport,
    SettlementResult,
    TaskContract,
    TestCase,
    Verdict,
    VerificationReceipt,
)
from src.crypto.identity import canonical_json, sha256_hex, verify_payload
from src.integrity.blind import BlindPanel, Replayed, SecondLook
from src.network.control import ControlPlane
from src.network.discovery import DiscoveryEngine
from src.network.payloads import OpenContract
from src.network.registry import AgentRegistry
from src.semantics import audit_lesson

if TYPE_CHECKING:
    from src.agents.base import BaseAgent

OPEN_STATUSES = (ContractStatus.OPEN, ContractStatus.ACCEPTED, ContractStatus.SUBMITTED)
VERIFY_TOOLS = ("code_execution",)
AUTHOR_TOOL = "content_authoring"
REPLAYS = 3  # code that passes once may still fail: try again before calling it a false alarm
MAX_LOGGED_CHARS = 500  # claims and evidence come from agent-written prose


class Orchestrator:
    def __init__(
        self,
        db: DatabaseAPI,
        ledger: LedgerAPI,
        registry: AgentRegistry,
        trust: TrustEngineAPI,
        control: ControlPlane,
        discovery: DiscoveryEngine,
        clock: Clock,
        network_key: KeyPairAPI,
        agents: Mapping[str, BaseAgent],
    ) -> None:
        self._db = db
        self._ledger = ledger
        self._registry = registry
        self._trust = trust
        self._control = control
        self._discovery = discovery
        self._clock = clock
        self._hidden: dict[str, HiddenTestSuite] = {}  # in memory only, on purpose
        self._key = network_key
        self._panel = BlindPanel(db, registry, trust, control, network_key, agents)

    def contract(self, contract_id: str) -> TaskContract:
        row = self._db.one(
            "SELECT contract_json FROM contracts WHERE contract_id = ?", (contract_id,)
        )
        if row is None:
            raise ContractStateError(f"no contract '{contract_id}'")
        return TaskContract.model_validate_json(row["contract_json"])

    def hidden_tests(self, contract_id: str) -> HiddenTestSuite | None:
        """The committed hidden suite, while the contract is open.

        Callers must already have checked that the asker is the assigned verifier.
        """
        return self._hidden.get(contract_id)

    def requirements(
        self, action: Action, payload: dict[str, Any]
    ) -> tuple[Sequence[str], RiskTier]:
        """The tools and risk tier the guard must check before this action."""
        nothing: tuple[Sequence[str], RiskTier] = ((), RiskTier.READ_ONLY)
        if action not in (Action.ACCEPT_CONTRACT, Action.SUBMIT_WORK, Action.SUBMIT_VERDICT):
            return nothing
        receipt = payload.get("receipt")
        source = receipt if isinstance(receipt, dict) else payload
        row = self._db.one(
            "SELECT contract_json FROM contracts WHERE contract_id = ?",
            (str(source.get("contract_id")),),
        )
        if row is None:
            return nothing  # the handler refuses an unknown contract
        contract = TaskContract.model_validate_json(row["contract_json"])
        if action is Action.SUBMIT_VERDICT:
            return (VERIFY_TOOLS, RiskTier.EXECUTE_SANDBOXED) if contract.lesson else nothing
        tools = contract.spec.required_tools
        if contract.lesson:
            # The requester writes the spec, so it must not be able to ask for less than
            # writing a lesson really takes.
            tools = list(dict.fromkeys([AUTHOR_TOOL, *tools]))
            return tools, max(RiskTier.PRODUCE_CONTENT, contract.spec.max_risk_tier)
        return tools, contract.spec.max_risk_tier if tools else RiskTier.READ_ONLY

    # --- lifecycle -----------------------------------------------------------

    def open_contract(self, requester_id: str, order: OpenContract) -> TaskContract:
        with self._db.transaction():
            self._control.check_live(requester_id)
            self._check_order(requester_id, order)
            contract = TaskContract(
                contract_id=f"ct-{uuid.uuid4().hex[:12]}",
                requester_id=requester_id,
                bond=self._price(order),
                opened_at=self._clock(),
                **dict(order),
            )
            self._save(contract)
            self._log(
                LedgerKind.CONTRACT_OPENED,
                requester_id,
                contract,
                worker_id=contract.worker_id,
                task_type=contract.spec.task_type,
                topic=contract.spec.topic,
                bond=contract.bond,
                decision_id=contract.decision_id,
                replaces_contract_id=contract.replaces_contract_id,
            )
        return contract

    def accept(self, worker_id: str, contract_id: str) -> TaskContract:
        with self._db.transaction():
            self._control.check_live(worker_id)
            contract = self._expect(contract_id, ContractStatus.OPEN, worker_id=worker_id)
            self._trust.lock_bond(contract_id, worker_id, contract.bond)
            return self._advance(contract, status=ContractStatus.ACCEPTED)

    def submit_work(
        self, worker_id: str, contract_id: str, artifact: LessonArtifact
    ) -> TaskContract:
        with self._db.transaction():
            self._control.check_live(worker_id)
            contract = self._expect(contract_id, ContractStatus.ACCEPTED, worker_id=worker_id)
            if (artifact.contract_id, artifact.author_id) != (contract_id, worker_id):
                raise ContractStateError("the artifact names another contract or author")
            if artifact.artifact_hash != sha256_hex(artifact.content_payload()):
                raise ContractStateError("the artifact hash does not match its content")
            contract = self._advance(
                contract, status=ContractStatus.SUBMITTED, artifact=artifact
            )
            self._log(
                LedgerKind.WORK_SUBMITTED,
                worker_id,
                contract,
                artifact_hash=artifact.artifact_hash,
            )
        return contract

    def assign_verifier(
        self,
        requester_id: str,
        contract_id: str,
        verifier_id: str,
        hidden_tests: HiddenTestSuite | None = None,
    ) -> TaskContract:
        with self._db.transaction():
            self._control.check_live(requester_id)
            contract = self._expect(
                contract_id, ContractStatus.SUBMITTED, requester_id=requester_id
            )
            if contract.verifier_id is not None:
                raise ContractStateError("a verifier is already assigned")
            self._check_separation(contract.worker_id, verifier_id)
            if contract.lesson:
                if not self._trust.is_qualified_verifier(contract, verifier_id):
                    raise StandingError(
                        f"{verifier_id} is not a qualified, independent verifier"
                    )
                committed = contract.lesson.hidden_tests_commitment
                if hidden_tests is None or committed != sha256_hex(
                    hidden_tests.model_dump(mode="json")
                ):
                    raise ContractStateError("hidden tests do not match the commitment")
                self._hidden[contract_id] = hidden_tests
            contract = self._advance(contract, verifier_id=verifier_id)
            self._log(
                LedgerKind.VERIFIER_ASSIGNED, requester_id, contract, verifier_id=verifier_id
            )
        return contract

    def submit_verdict(self, verifier_id: str, receipt: VerificationReceipt) -> SettlementResult:
        contract = self._check_verdict(verifier_id, receipt)
        proof, reason, look, semantic = None, "", None, None
        # Everything here runs code, so it happens outside any transaction: humans must
        # never be blocked by it.
        if receipt.verdict is Verdict.FRAUD_PROOF:
            proof = receipt.fraud_proof
            reason = self._replay(contract, proof).reason
        elif contract.lesson:
            look = self._second_look(contract)
            if look.disproof is None:
                assert contract.artifact
                semantic = audit_lesson(
                    contract.lesson, contract.artifact, lambda: self._check_all_live(contract)
                )
        with self._db.transaction():
            self._check_all_live(contract)
            contract = self._expect(
                contract.contract_id, ContractStatus.SUBMITTED, verifier_id=verifier_id
            )
            public = contract.lesson.public_tests if contract.lesson else []
            self._log(
                LedgerKind.VERIFICATION,
                verifier_id,
                contract,
                receipt=redact_receipt(receipt, public).model_dump(mode="json"),
            )
            if look:
                return self._settle_passed(contract, receipt, look, semantic)
            if proof is None:
                result = self._trust.settle_success(contract)
                self._close(contract, ContractStatus.SETTLED)
            else:
                self._log_fraud(contract, verifier_id, proof.kind, reason)
                result = self._trust.settle_fraud(contract, reason)
                self._close(contract, ContractStatus.FAILED)
        return result

    # --- the second look -----------------------------------------------------

    def _second_look(self, contract: TaskContract) -> SecondLook:
        hidden = self._hidden.get(contract.contract_id)
        if hidden is None:
            raise ContractStateError("the hidden tests are no longer held: nobody can re-check")
        head = self._ledger.head()  # fixed only now, after the work was committed
        return self._panel.look(
            contract,
            hidden,
            head.entry_hash if head else "",
            lambda item, proof: self._replay(item, proof, thorough=True),
            lambda: self._check_all_live(contract),
        )

    def _settle_passed(
        self,
        contract: TaskContract,
        receipt: VerificationReceipt,
        look: SecondLook,
        semantic: SemanticReport | None,
    ) -> SettlementResult:
        """Settle a PASS after both tracks. Runs inside the verdict's transaction."""
        verifier_id = receipt.auditor_id
        disproof, false_claim = look.disproof, _false_claim(semantic)
        final = Verdict.FRAUD_PROOF if disproof or false_claim else Verdict.PASS
        assigned = AuditVote(
            auditor_id=verifier_id,
            source="assigned",
            verdict=receipt.verdict,
            receipt_id=receipt.receipt_id,
        )
        dual = self._sign_dual(
            DualVerificationReceipt(
                receipt_id=f"dr-{uuid.uuid4().hex[:12]}",
                contract_id=contract.contract_id,
                artifact_hash=receipt.artifact_hash,
                code_status=Verdict.FRAUD_PROOF if disproof else Verdict.PASS,
                semantic_status=semantic.status if semantic else ClaimStatus.UNVERIFIED,
                final_verdict=final,
                draw=look.draw,
                votes=[assigned, *look.votes],
                semantic=semantic,
                issued_at=self._clock(),
            )
        )
        if semantic:
            self._log_semantic(contract, semantic)
        self._ledger.append(
            LedgerKind.BLIND_AUDIT,
            "network",
            contract.worker_id,
            dual.model_dump(
                mode="json",
                include={
                    "contract_id",
                    "code_status",
                    "semantic_status",
                    "final_verdict",
                    "draw",
                    "votes",
                },
            ),
        )
        punished = []
        if disproof:
            reason = disproof.replayed.reason
            self._log_fraud(contract, disproof.accuser, disproof.kind, reason)
            # Before the settlement, so a false PASS is never also paid an audit fee. Code
            # that only fails sometimes is the worker's fault, not an auditor's.
            if disproof.replayed.consistent:
                blind = [vote.auditor_id for vote in look.votes
                         if vote.source == "blind" and vote.verdict is Verdict.PASS]  # fmt: skip
                punished = [
                    self._trust.punish_auditor(auditor, f"passed work that fails: {reason}")
                    for auditor in (verifier_id, *blind)
                ]
            result = self._trust.settle_fraud(contract, reason)
        elif false_claim:
            # The assigned auditor checked the code, not the prose: nothing against it.
            reason = f"false claim: {false_claim.claim[:MAX_LOGGED_CHARS]}"
            self._log_fraud(contract, "semantic-auditor", "false_claim", reason)
            strikes = self._false_claims_by(contract.worker_id)  # this one included
            result = self._trust.settle_fraud(
                contract, reason, lenient=strikes < config.FALSE_CLAIM_STRIKES
            )
        else:
            result = self._trust.settle_success(contract)
        passed = final is Verdict.PASS
        self._close(contract, ContractStatus.SETTLED if passed else ContractStatus.FAILED)
        return result.model_copy(
            update={
                "dual": dual,
                "changes": [*punished, *result.changes],
                "quarantine": [*result.quarantine, *(change.agent_id for change in punished)],
            }
        )

    def _false_claims_by(self, worker_id: str) -> int:
        proofs = self._ledger.entries(kinds=[LedgerKind.FRAUD_PROOF])
        return sum(
            entry.payload["proof_kind"] == "false_claim"
            and entry.payload["accused_id"] == worker_id
            for entry in proofs
        )

    def _sign_dual(self, dual: DualVerificationReceipt) -> DualVerificationReceipt:
        signature = self._key.sign(dual.signing_payload())
        return dual.model_copy(update={"network_signature": signature})

    def _log_fraud(self, contract: TaskContract, actor: str, kind: str, reason: str) -> None:
        self._log(
            LedgerKind.FRAUD_PROOF,
            actor,
            contract,
            accused_id=contract.worker_id,
            proof_kind=kind,
            reason=reason,
            replayed=True,
        )

    def _log_semantic(self, contract: TaskContract, report: SemanticReport) -> None:
        claims = [
            {
                "claim": check.claim[:MAX_LOGGED_CHARS],
                "kind": check.kind,
                "status": check.status.value,
                "evidence": check.evidence[:MAX_LOGGED_CHARS],
            }
            for check in report.claims
        ]
        self._log(
            LedgerKind.SEMANTIC_AUDIT,
            "semantic-auditor",
            contract,
            engine=report.engine,
            status=report.status.value,
            claims=claims,
        )

    # --- halting -------------------------------------------------------------

    def halt(self, contract_id: str, reason: str) -> None:
        """Stop unfinished work: the bond goes back and nobody is slashed."""
        with self._db.transaction():
            contract = self.contract(contract_id)
            if contract.status not in OPEN_STATUSES:
                return
            self._trust.release_bond(contract_id)
            self._close(contract, ContractStatus.HALTED)
            self._log(LedgerKind.WORKFLOW, "network", contract, event="halted", reason=reason)

    def halt_open(self, reason: str, workflow_id: str | None = None) -> None:
        """Halt every unfinished contract, or only those of one workflow."""
        rows = self._db.query(
            "SELECT contract_id, workflow_id FROM contracts WHERE status IN (?, ?, ?)",
            tuple(status.value for status in OPEN_STATUSES),
        )
        for row in rows:
            if workflow_id in (None, row["workflow_id"]):
                self.halt(row["contract_id"], reason)

    # --- checks --------------------------------------------------------------

    def _check_order(self, requester_id: str, order: OpenContract) -> None:
        spec = order.spec
        self._registry.card(order.worker_id)  # unknown workers raise
        if order.worker_id == requester_id:
            raise SeparationOfDutiesError("an agent cannot hire itself")
        micro = spec.task_type == "micro"
        if micro == (order.lesson is not None):
            raise ContractStateError("lesson work needs a lesson, a micro-task must not have one")
        minimum = config.MIN_MICRO_BOND if micro else config.MIN_BOND
        if not minimum <= spec.bond <= config.MAX_BOND:
            raise InsufficientBondError(
                f"the stake must be between {minimum:g} and {config.MAX_BOND:g}"
            )
        if not micro:
            self._check_standing(requester_id)
        if order.decision_id is None:
            return  # a direct hire
        decision = self._discovery.decision(order.decision_id)
        if decision is None or (
            decision.requester_id,
            decision.chosen_agent_id,
            decision.spec,
        ) != (requester_id, order.worker_id, spec):
            raise ContractStateError("this order does not match the discovery decision it cites")

    def _price(self, order: OpenContract) -> float:
        """The spec's bond is the base price. This worker's record sets the real one."""
        if order.spec.task_type == "micro":
            return order.spec.bond
        return self._trust.quote_stake(order.worker_id, order.spec).amount

    def _check_standing(self, requester_id: str) -> None:
        """The requester writes the hidden tests, so can get the worker slashed."""
        # Real reputation on purpose: a vouch must not buy this power.
        if self._trust.reputation(requester_id) < config.REQUESTER_MIN_TRUST:
            raise StandingError(
                f"{requester_id} needs reputation {config.REQUESTER_MIN_TRUST:g} "
                "to commission work that can be slashed"
            )

    def _check_parties_live(self, contract: TaskContract) -> None:
        """A human stop on either side means nobody is paid or slashed."""
        for agent_id in (contract.verifier_id, contract.worker_id):
            self._control.check_live(agent_id or "")

    def _check_all_live(self, contract: TaskContract) -> None:
        self._check_parties_live(contract)
        self._control.check_live(contract.requester_id)

    def _check_separation(self, worker_id: str, verifier_id: str) -> None:
        worker = self._registry.card(worker_id)
        verifier = self._registry.card(verifier_id)
        if verifier_id == worker_id or verifier.owner_id == worker.owner_id:
            raise SeparationOfDutiesError(
                f"{verifier_id} and {worker_id} belong to the same owner"
            )

    def _check_verdict(self, verifier_id: str, receipt: VerificationReceipt) -> TaskContract:
        contract = self._expect(
            receipt.contract_id, ContractStatus.SUBMITTED, verifier_id=verifier_id
        )
        if receipt.auditor_id != verifier_id or contract.artifact is None:
            raise ContractStateError("the receipt is not from the assigned verifier")
        if receipt.artifact_hash != contract.artifact.artifact_hash:
            raise ContractStateError("the receipt is about different work")
        verify_payload(
            self._registry.public_key(verifier_id), receipt.signing_payload(), receipt.signature
        )
        return contract

    def _replay(
        self, contract: TaskContract, proof: FraudProof | None, thorough: bool = False
    ) -> Replayed:
        """Reproduce the accusation ourselves, or refuse it.

        `thorough` runs every replay, to learn whether the failure is repeatable.
        """
        lesson, artifact = contract.lesson, contract.artifact
        if lesson is None or artifact is None or proof is None:
            raise FraudProofRejectedError("there is no evidence that can be replayed")
        if (proof.contract_id, proof.accused_id, proof.artifact_hash) != (
            contract.contract_id,
            contract.worker_id,
            artifact.artifact_hash,
        ):
            raise FraudProofRejectedError("the proof is about different work")
        if proof.kind == "unsafe_code":
            violations = static_safety_check(artifact.reference_code)
            if not violations:
                raise FraudProofRejectedError("the code passes the safety check")
            return Replayed("unsafe code: " + "; ".join(violations), consistent=True)
        case = proof.counterexample
        if proof.kind != "failing_test" or case is None:
            raise FraudProofRejectedError("there is no counterexample to replay")
        hidden = self._hidden.get(contract.contract_id)
        committed = [*lesson.public_tests, *(hidden.tests if hidden else [])]
        if _fingerprint(case) not in map(_fingerprint, committed):
            raise FraudProofRejectedError("the counterexample is not one of the agreed tests")
        outcomes: list[bool] = []
        for _ in range(REPLAYS):
            run = run_tests(
                artifact.reference_code,
                lesson.function_name,
                [case],
                abort_check=lambda: self._check_parties_live(contract),
            )
            outcomes.append(run.results[0].passed)
            if not thorough and not outcomes[-1]:
                break
        if all(outcomes):
            raise FraudProofRejectedError("the code passes the counterexample on replay")
        if any(outcomes):
            return Replayed(f"non-deterministic code at test '{case.name}'", consistent=False)
        return Replayed(f"failed test '{case.name}'", consistent=True)

    def _expect(self, contract_id: str, status: ContractStatus, **party: str) -> TaskContract:
        contract = self.contract(contract_id)
        if contract.status is not status:
            raise ContractStateError(
                f"contract is {contract.status.value}, this step needs {status.value}"
            )
        ((role, agent_id),) = party.items()
        if getattr(contract, role) != agent_id:
            raise ContractStateError(f"{agent_id} is not the {role[:-3]} of this contract")
        return contract

    # --- storage -------------------------------------------------------------

    def _save(self, contract: TaskContract) -> None:
        self._db.execute(
            "INSERT OR REPLACE INTO contracts (contract_id, workflow_id, requester_id, "
            "worker_id, status, contract_json, opened_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                contract.contract_id,
                contract.workflow_id,
                contract.requester_id,
                contract.worker_id,
                contract.status.value,
                contract.model_dump_json(),
                contract.opened_at,
            ),
        )

    def _advance(self, contract: TaskContract, **changes: Any) -> TaskContract:
        updated = contract.model_copy(update=changes)
        self._save(updated)
        return updated

    def _close(self, contract: TaskContract, status: ContractStatus) -> None:
        self._advance(contract, status=status, closed_at=self._clock())
        self._hidden.pop(contract.contract_id, None)

    def _log(
        self, kind: LedgerKind, actor: str, contract: TaskContract, **details: Any
    ) -> None:
        payload = {"contract_id": contract.contract_id, **details}
        self._ledger.append(kind, actor, contract.worker_id, payload)


def _fingerprint(case: TestCase) -> bytes:
    """Exact identity: plain `==` would treat True as 1."""
    return canonical_json(case.model_dump(mode="json"))


def _false_claim(report: SemanticReport | None) -> ClaimCheck | None:
    """A contradiction only counts when there is something to show for it."""
    if report is None or report.status is not ClaimStatus.CONTRADICTED:
        return None
    return next(
        (
            check
            for check in report.claims
            if check.status is ClaimStatus.CONTRADICTED
            and (check.counterexample is not None or check.evidence.strip())
        ),
        None,
    )


def redact_receipt(
    receipt: VerificationReceipt, public_tests: list[TestCase]
) -> VerificationReceipt:
    """The copy safe to publish: hidden tests keep their name and outcome, nothing else.

    The signature covers the original, so it will not verify on this copy.
    """
    public = {case.name for case in public_tests}
    results = [
        result
        if result.name in public and not result.hidden
        else result.model_copy(update={"expected": None, "observed": None, "error": None})
        for result in receipt.test_results
    ]
    proof = receipt.fraud_proof
    case = proof.counterexample if proof else None
    if proof and case and _fingerprint(case) not in map(_fingerprint, public_tests):
        blank = TestCase(name=case.name, args=[], expected=None)
        proof = proof.model_copy(
            update={"counterexample": blank, "observed": None, "error": None}
        )
    return receipt.model_copy(update={"test_results": results, "fraud_proof": proof})
