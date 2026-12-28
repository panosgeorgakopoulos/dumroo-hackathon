"""Every reputation rule. Each public write is one transaction with its ledger entries."""

from __future__ import annotations

import math
import time
import uuid
from collections.abc import Sequence
from typing import Any

from src.core import config
from src.core.exceptions import (
    ContractStateError,
    EscrowGateError,
    InsufficientBondError,
    RegistrationError,
    SignatureError,
    SybilClusterError,
    UnknownAgentError,
    VouchError,
)
from src.core.interfaces import Clock, DatabaseAPI, KeyPairAPI, LedgerAPI
from src.core.models import (
    LedgerKind,
    ReputationChange,
    ReviewOutcome,
    ReviewSubmission,
    SettlementResult,
    SybilReport,
    TaskContract,
    TaskReceipt,
    Verdict,
    VouchRecord,
    VouchStatus,
)
from src.crypto.identity import verify_payload
from src.trust import sybil

NETWORK = "network"  # ledger actor for decisions the network itself makes


# --- Pure formulas -----------------------------------------------------------


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def review_weight(reputation: float) -> float:
    """Quadratic, so a low-reputation swarm has almost no voice."""
    return max(config.REVIEW_WEIGHT_FLOOR, (reputation / config.REPUTATION_MAX) ** 2)


def success_gain(reputation: float) -> float:
    """Reward for verified work, shrinking as reputation grows."""
    spread = config.SUCCESS_GAIN_MAX - config.SUCCESS_GAIN_MIN
    return config.SUCCESS_GAIN_MAX - spread * reputation / config.REPUTATION_MAX


def slash_amount(bond: float) -> float:
    return clamp(config.SLASH_MULTIPLIER * bond, config.SLASH_MIN, config.SLASH_MAX)


# --- Engine ------------------------------------------------------------------


class TrustEngine:
    def __init__(
        self,
        db: DatabaseAPI,
        ledger: LedgerAPI,
        network_key: KeyPairAPI,
        clock: Clock = time.time,
    ) -> None:
        self._db = db
        self._ledger = ledger
        self._key = network_key
        self._clock = clock

    def init_agent(
        self, agent_id: str, owner_id: str, genesis_reputation: float | None = None
    ) -> None:
        score = config.NEWCOMER_REPUTATION if genesis_reputation is None else genesis_reputation
        if not config.REPUTATION_MIN <= score <= config.REPUTATION_MAX:
            raise ValueError(f"genesis reputation out of range: {score}")
        with self._db.transaction():
            row = self._db.one("SELECT owner_id FROM reputation WHERE agent_id = ?", (agent_id,))
            if row is not None:
                if row["owner_id"] != owner_id:
                    raise RegistrationError(f"{agent_id} already belongs to another owner")
                return  # restoring an existing agent never resets its record
            self._db.execute(
                "INSERT INTO reputation (agent_id, owner_id, score) VALUES (?, ?, ?)",
                (agent_id, owner_id, score),
            )
            self._log(LedgerKind.GENESIS, agent_id, {"owner_id": owner_id, "reputation": score})

    # --- reads ---------------------------------------------------------------

    def reputation(self, agent_id: str) -> float:
        return float(self._agent(agent_id)["score"])

    def effective_reputation(self, agent_id: str) -> float:
        """Reputation plus vouch lift. The lift opens doors but adds no review power."""
        real = self.reputation(agent_id)
        collateral = sum(v.collateral for v in self.active_vouches(agent_id))
        lifted = min(config.VOUCH_EFFECTIVE_CAP, real + collateral * config.VOUCH_LIFT)
        return max(real, lifted)

    def reliability_rate(self, agent_id: str) -> float:
        row = self._agent(agent_id)
        return (row["completed"] + 1) / (row["completed"] + row["failed"] + 2)

    def review_weight(self, agent_id: str) -> float:
        return review_weight(self.reputation(agent_id))

    def locked_bond(self, agent_id: str) -> float:
        row = self._db.one(
            "SELECT TOTAL(amount) AS total FROM bonds WHERE agent_id = ? AND status = 'locked'",
            (agent_id,),
        )
        return float(row["total"]) if row else 0.0

    def free_bond(self, agent_id: str) -> float:
        pledged = self._db.one(
            "SELECT TOTAL(collateral) AS total FROM vouches WHERE voucher_id = ? AND status = ?",
            (agent_id, VouchStatus.ACTIVE.value),
        )
        collateral = float(pledged["total"]) if pledged else 0.0
        return max(0.0, self.reputation(agent_id) - self.locked_bond(agent_id) - collateral)

    def bond_capacity(self, agent_id: str) -> float:
        return min(1.0, self.free_bond(agent_id) / config.MAX_BOND)

    def is_qualified_verifier(self, contract: TaskContract, verifier_id: str) -> bool:
        verifier = self._agent(verifier_id)
        parties = {
            self._agent(contract.requester_id)["owner_id"],
            self._agent(contract.worker_id)["owner_id"],
        }
        return (
            verifier["score"] >= config.AUDITOR_MIN_TRUST and verifier["owner_id"] not in parties
        )

    def active_vouches(self, newcomer_id: str | None = None) -> list[VouchRecord]:
        return [
            v
            for v in self.all_vouches()
            if v.status == VouchStatus.ACTIVE and newcomer_id in (None, v.newcomer_id)
        ]

    def all_vouches(self) -> list[VouchRecord]:
        rows = self._db.query("SELECT * FROM vouches ORDER BY created_at, rowid")
        return [VouchRecord(**dict(row)) for row in rows]

    def is_sybil_flagged(self, agent_id: str) -> bool:
        return agent_id in self._flagged()

    # --- bonds ---------------------------------------------------------------

    def lock_bond(self, contract_id: str, agent_id: str, amount: float) -> None:
        with self._db.transaction():
            if self._bond(contract_id) is not None:
                raise ContractStateError(f"a bond already exists for {contract_id}")
            free = self.free_bond(agent_id)
            if not 0 <= amount <= free:
                raise InsufficientBondError(f"{agent_id} cannot lock {amount:g}: free {free:g}")
            self._db.execute(
                "INSERT INTO bonds VALUES (?, ?, ?, 'locked')", (contract_id, agent_id, amount)
            )
            self._log(
                LedgerKind.BOND_LOCKED, agent_id, {"contract_id": contract_id, "amount": amount}
            )

    def release_bond(self, contract_id: str) -> None:
        """Return a locked bond. Does nothing if there is none to return."""
        with self._db.transaction():
            bond = self._bond(contract_id)
            if bond is None or bond["status"] != "locked":
                return
            self._set_bond(contract_id, "released")
            self._log(
                LedgerKind.BOND_RELEASED,
                bond["agent_id"],
                {"contract_id": contract_id, "amount": bond["amount"]},
            )

    # --- settlement ----------------------------------------------------------

    def settle_success(self, contract: TaskContract) -> SettlementResult:
        with self._db.transaction():
            verifier_id, stake = self._check_settleable(contract)
            qualified = self.is_qualified_verifier(contract, verifier_id)
            worker = contract.worker_id
            # A micro-task can never be slashed, so it earns nothing: no risk, no reward.
            slashable = contract.spec.task_type != "micro"
            earns = qualified and slashable
            gain = success_gain(self.reputation(worker)) if earns else 0.0
            if earns:
                reason = "verified success"
            elif slashable:
                reason = "success, but verifier not qualified"
            else:
                reason = "micro-tasks earn no reputation"
            changes = [self._change(worker, gain, reason)]
            if earns:  # unchecked work must not improve reliability either
                self._db.execute(
                    "UPDATE reputation SET completed = completed + 1 WHERE agent_id = ?",
                    (worker,),
                )
            self.release_bond(contract.contract_id)
            changes += self._pay_auditor(contract, verifier_id, qualified)
            receipt = self._issue_receipt(contract, verifier_id, Verdict.PASS, stake, qualified)
        return SettlementResult(
            contract_id=contract.contract_id,
            verdict=Verdict.PASS,
            receipt=receipt,
            changes=changes,
        )

    def settle_fraud(self, contract: TaskContract, reason: str) -> SettlementResult:
        """The caller has already replayed the fraud proof."""
        with self._db.transaction():
            verifier_id, stake = self._check_settleable(contract)
            qualified = self.is_qualified_verifier(contract, verifier_id)
            worker = contract.worker_id
            penalty = slash_amount(stake)
            self._set_bond(contract.contract_id, "slashed")
            self._log(
                LedgerKind.SLASH,
                worker,
                {"contract_id": contract.contract_id, "amount": penalty, "reason": reason},
            )
            changes = [self._change(worker, -penalty, f"fraud: {reason}")]
            self._db.execute(
                "UPDATE reputation SET failed = failed + 1 WHERE agent_id = ?", (worker,)
            )
            changes += self._burn_vouches(worker, penalty)
            changes += self._pay_auditor(contract, verifier_id, qualified)
            receipt = self._issue_receipt(
                contract, verifier_id, Verdict.FRAUD_PROOF, stake, qualified
            )
        return SettlementResult(
            contract_id=contract.contract_id,
            verdict=Verdict.FRAUD_PROOF,
            receipt=receipt,
            changes=changes,
            quarantine=[worker],
        )

    def _check_settleable(self, contract: TaskContract) -> tuple[str, float]:
        """Return (verifier_id, escrowed stake), or refuse."""
        contract_id = contract.contract_id
        if self._db.one("SELECT 1 FROM receipts WHERE contract_id = ?", (contract_id,)):
            raise ContractStateError(f"{contract_id} is already settled")
        if contract.verifier_id is None:
            raise ContractStateError(f"{contract_id} has no verifier")
        bond = self._bond(contract_id)
        if bond is None:
            return contract.verifier_id, 0.0
        if bond["status"] != "locked" or bond["agent_id"] != contract.worker_id:
            raise ContractStateError(f"{contract_id} has no live bond from its worker")
        # The stake is what was really escrowed, not what the contract claims.
        return contract.verifier_id, float(bond["amount"])

    def _pay_auditor(
        self, contract: TaskContract, verifier_id: str, qualified: bool
    ) -> list[ReputationChange]:
        if not qualified or contract.spec.task_type == "micro":
            return []
        return [self._change(verifier_id, config.AUDIT_FEE, "audit fee")]

    def _burn_vouches(self, newcomer_id: str, penalty: float) -> list[ReputationChange]:
        changes: list[ReputationChange] = []
        loss = penalty * config.VOUCHER_SLASH_RATIO
        for vouch in self.active_vouches(newcomer_id):
            self._db.execute(
                "UPDATE vouches SET status = ? WHERE vouch_id = ?",
                (VouchStatus.BURNED.value, vouch.vouch_id),
            )
            details = {"vouch_id": vouch.vouch_id, "newcomer_id": newcomer_id}
            self._log(LedgerKind.VOUCH, vouch.voucher_id, {**details, "status": "burned"})
            self._log(LedgerKind.SLASH, vouch.voucher_id, {**details, "amount": loss})
            changes.append(
                self._change(vouch.voucher_id, -loss, f"vouched for {newcomer_id}, who cheated")
            )
        return changes

    def _issue_receipt(
        self,
        contract: TaskContract,
        verifier_id: str,
        verdict: Verdict,
        stake: float,
        qualified: bool,
    ) -> TaskReceipt:
        receipt = TaskReceipt(
            receipt_id=f"rcpt-{uuid.uuid4().hex}",
            contract_id=contract.contract_id,
            requester_id=contract.requester_id,
            worker_id=contract.worker_id,
            verifier_id=verifier_id,
            verdict=verdict,
            stake=stake,
            verifier_qualified=qualified,
            settled_at=self._clock(),
        )
        signature = self._key.sign(receipt.signing_payload())
        receipt = receipt.model_copy(update={"network_signature": signature})
        self._db.execute(
            "INSERT INTO receipts VALUES (?, ?)", (contract.contract_id, receipt.model_dump_json())
        )
        self._log(LedgerKind.SETTLED, contract.worker_id, receipt.model_dump(mode="json"))
        return receipt

    # --- reviews -------------------------------------------------------------

    def submit_review(self, review: ReviewSubmission) -> ReviewOutcome:
        with self._db.transaction():
            flagged = self._flagged()
            if review.reviewer_id in flagged and review.target_id in flagged:
                raise SybilClusterError("reviewer and target belong to a flagged ring")
            self._check_escrow(review)
            weight = review_weight(self.reputation(review.reviewer_id))
            raw = config.REVIEW_IMPACT * weight * (review.stars - 3) / 2
            epoch = int(self._clock() // config.EPOCH_SECONDS)
            allowed = self._pair_budget(review.reviewer_id, review.target_id, epoch)
            limited = clamp(raw, -allowed, allowed)
            change = self._change(review.target_id, limited, f"review by {review.reviewer_id}")
            applied = change.after - change.before
            self._db.execute(
                "INSERT INTO reviews VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
                (
                    review.contract_id,
                    review.reviewer_id,
                    review.target_id,
                    review.stars,
                    review.comment,
                    weight,
                    applied,
                    epoch,
                    self._clock(),
                ),
            )
            self._log(
                LedgerKind.REVIEW,
                review.target_id,
                {**review.model_dump(), "weight": weight, "applied_delta": applied},
                actor=review.reviewer_id,
            )
            exposed = [r for r in self.detect_sybil_clusters() if r.flagged]
        return ReviewOutcome(
            review=review,
            weight=weight,
            raw_delta=raw,
            applied_delta=applied,
            capped=abs(limited) < abs(raw),
            change=change,
            sybil_report=_merge(exposed) if exposed else None,
        )

    def _check_escrow(self, review: ReviewSubmission) -> None:
        """A review must be backed by a staked, passed, network-signed task."""
        row = self._db.one(
            "SELECT receipt_json FROM receipts WHERE contract_id = ?", (review.contract_id,)
        )
        if row is None:
            raise EscrowGateError("no settled task receipt for this contract")
        try:
            receipt = TaskReceipt.model_validate_json(row["receipt_json"])
            verify_payload(
                self._key.public_key_hex, receipt.signing_payload(), receipt.network_signature
            )
        except (ValueError, SignatureError) as error:
            raise EscrowGateError("receipt is not signed by the network") from error
        if receipt.contract_id != review.contract_id:
            raise EscrowGateError("receipt belongs to another contract")
        if receipt.verdict != Verdict.PASS:
            raise EscrowGateError("the task did not pass verification")
        if receipt.stake <= 0:
            raise EscrowGateError("nothing was staked on this task")
        pair = (review.reviewer_id, review.target_id)
        parties = (receipt.requester_id, receipt.worker_id)
        if review.reviewer_id == review.target_id or pair not in (parties, parties[::-1]):
            raise EscrowGateError("reviewer and target were not the two parties to the task")
        if self._db.one(
            "SELECT 1 FROM reviews WHERE contract_id = ? AND reviewer_id = ?",
            (review.contract_id, review.reviewer_id),
        ):
            raise EscrowGateError("this receipt was already used by this reviewer")

    def _pair_budget(self, reviewer_id: str, target_id: str, epoch: int) -> float:
        """How far this reviewer may still move this target in this epoch."""
        row = self._db.one(
            "SELECT TOTAL(ABS(applied_delta)) AS used FROM reviews "
            "WHERE reviewer_id = ? AND target_id = ? AND epoch = ?",
            (reviewer_id, target_id, epoch),
        )
        return max(0.0, config.REVIEW_PAIR_CAP - (float(row["used"]) if row else 0.0))

    # --- vouching ------------------------------------------------------------

    def vouch(self, voucher_id: str, newcomer_id: str, collateral: float) -> VouchRecord:
        with self._db.transaction():
            self._check_vouch(voucher_id, newcomer_id, collateral)
            record = VouchRecord(
                vouch_id=f"vouch-{uuid.uuid4().hex}",
                voucher_id=voucher_id,
                newcomer_id=newcomer_id,
                collateral=collateral,
                created_at=self._clock(),
            )
            self._db.execute(
                "INSERT INTO vouches VALUES (?, ?, ?, ?, ?, ?)",
                (
                    record.vouch_id,
                    voucher_id,
                    newcomer_id,
                    collateral,
                    record.status.value,
                    record.created_at,
                ),
            )
            self._log(
                LedgerKind.VOUCH, newcomer_id, record.model_dump(mode="json"), actor=voucher_id
            )
        return record

    def _check_vouch(self, voucher_id: str, newcomer_id: str, collateral: float) -> None:
        try:
            voucher, newcomer = self._agent(voucher_id), self._agent(newcomer_id)
        except UnknownAgentError as error:
            raise VouchError(str(error)) from error
        if voucher_id == newcomer_id:
            raise VouchError("an agent cannot vouch for itself")
        if voucher["owner_id"] == newcomer["owner_id"]:
            raise VouchError("voucher and newcomer share an owner")
        if {voucher_id, newcomer_id} & self._flagged():
            raise VouchError("flagged ring members cannot vouch or be vouched for")
        if voucher["score"] < config.VOUCHER_MIN_REPUTATION:
            raise VouchError(f"voucher needs reputation {config.VOUCHER_MIN_REPUTATION:g}")
        if not (
            math.isfinite(collateral)
            and config.VOUCH_MIN_COLLATERAL <= collateral <= config.VOUCH_MAX_COLLATERAL
        ):
            raise VouchError(
                f"collateral must be {config.VOUCH_MIN_COLLATERAL:g}"
                f" to {config.VOUCH_MAX_COLLATERAL:g}"
            )
        if collateral > self.free_bond(voucher_id):
            raise VouchError("voucher does not have that much free bond")
        active = [v for v in self.active_vouches() if v.voucher_id == voucher_id]
        if any(v.newcomer_id == newcomer_id for v in active):
            raise VouchError("this vouch is already active")
        if len(active) >= config.VOUCHER_MAX_ACTIVE:
            raise VouchError(f"at most {config.VOUCHER_MAX_ACTIVE} active vouches")

    # --- Sybil rings ---------------------------------------------------------

    def detect_sybil_clusters(self) -> list[SybilReport]:
        """Report every candidate ring and punish the flagged ones."""
        with self._db.transaction():
            reviews = self._endorsements()
            owners = {
                row["agent_id"]: row["owner_id"]
                for row in self._db.query("SELECT agent_id, owner_id FROM reputation")
            }
            reports = [
                self._punish(r) if r.flagged else r
                for r in sybil.find_rings(reviews, owners, self._flagged())
            ]
            late = sybil.find_accomplices(reviews, owners, self._flagged())
            if late is not None:
                reports.append(self._punish(late))
        return reports

    def _endorsements(self) -> list[sybil.Endorsement]:
        rows = self._db.query(
            "SELECT v.reviewer_id, v.target_id, r.receipt_json FROM reviews v "
            "JOIN receipts r USING (contract_id) WHERE v.stars >= 4"
        )
        endorsements = []
        for row in rows:
            receipt = TaskReceipt.model_validate_json(row["receipt_json"])
            endorsements.append(
                sybil.Endorsement(
                    reviewer=row["reviewer_id"],
                    target=row["target_id"],
                    stake=receipt.stake,
                    qualified=receipt.verifier_qualified,
                )
            )
        return endorsements

    def _punish(self, report: SybilReport) -> SybilReport:
        """Undo what members gained from each other, then fine each new member."""
        changes, nullified = self._nullify_ring_reviews(self._flagged() | set(report.members))
        changes += [
            self._change(agent_id, -config.SYBIL_PENALTY, "Sybil ring penalty")
            for agent_id in report.members
        ]
        report = report.model_copy(update={"nullified_gain": nullified, "changes": changes})
        for agent_id in report.members:
            self._db.execute(
                "INSERT INTO sybil_flags VALUES (?, ?, ?)",
                (agent_id, report.model_dump_json(), self._clock()),
            )
        subject = ",".join(report.members)
        self._log(LedgerKind.SYBIL_FLAGGED, subject, report.model_dump(mode="json"))
        return report

    def _nullify_ring_reviews(self, ring: set[str]) -> tuple[list[ReputationChange], float]:
        rows = [
            row
            for row in self._db.query("SELECT rowid, * FROM reviews WHERE nullified = 0")
            if row["reviewer_id"] in ring and row["target_id"] in ring
        ]
        totals: dict[str, float] = {}
        for row in rows:
            totals[row["target_id"]] = totals.get(row["target_id"], 0.0) + row["applied_delta"]
            self._db.execute("UPDATE reviews SET nullified = 1 WHERE rowid = ?", (row["rowid"],))
        changes = [
            self._change(agent_id, -total, "ring reviews nullified")
            for agent_id, total in sorted(totals.items())
        ]
        return changes, sum(totals.values())

    # --- internals -----------------------------------------------------------

    def _agent(self, agent_id: str) -> Any:
        row = self._db.one("SELECT * FROM reputation WHERE agent_id = ?", (agent_id,))
        if row is None:
            raise UnknownAgentError(f"unknown agent: {agent_id}")
        return row

    def _bond(self, contract_id: str) -> Any:
        return self._db.one("SELECT * FROM bonds WHERE contract_id = ?", (contract_id,))

    def _set_bond(self, contract_id: str, status: str) -> None:
        self._db.execute("UPDATE bonds SET status = ? WHERE contract_id = ?", (status, contract_id))

    def _flagged(self) -> set[str]:
        return {row["agent_id"] for row in self._db.query("SELECT agent_id FROM sybil_flags")}

    def _change(self, agent_id: str, delta: float, reason: str) -> ReputationChange:
        """The only place a reputation score is written."""
        before = self.reputation(agent_id)
        after = clamp(before + delta, config.REPUTATION_MIN, config.REPUTATION_MAX)
        change = ReputationChange(
            agent_id=agent_id, before=before, after=after, nominal_delta=delta, reason=reason
        )
        self._db.execute("UPDATE reputation SET score = ? WHERE agent_id = ?", (after, agent_id))
        self._db.execute(
            "INSERT INTO reputation_events (agent_id, before, after, nominal_delta, reason, at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (agent_id, before, after, delta, reason, self._clock()),
        )
        self._log(LedgerKind.REPUTATION, agent_id, change.model_dump())
        return change

    def _log(
        self, kind: LedgerKind, subject: str, payload: dict[str, Any], actor: str = NETWORK
    ) -> None:
        self._ledger.append(kind, actor, subject, payload)


def _merge(reports: Sequence[SybilReport]) -> SybilReport:
    """One review can expose a ring and its accomplices at once: report them together."""
    return reports[0].model_copy(
        update={
            "members": sorted({m for r in reports for m in r.members}),
            "reasons": [reason for r in reports for reason in r.reasons],
            "nullified_gain": sum(r.nullified_gain for r in reports),
            "changes": [change for r in reports for change in r.changes],
        }
    )
