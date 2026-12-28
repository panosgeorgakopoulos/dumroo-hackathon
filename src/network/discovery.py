"""Finds the right agent for a task and explains the choice in plain words."""

from __future__ import annotations

import time
import uuid

from src.core import config
from src.core.exceptions import NoEligibleAgentError
from src.core.interfaces import Clock, DatabaseAPI, LedgerAPI, TrustEngineAPI
from src.core.models import (
    AgentCard,
    AgentStatus,
    CandidateScore,
    ContractStatus,
    DiscoveryDecision,
    LedgerKind,
    TaskContract,
    TaskSpec,
)
from src.network.control import ControlPlane
from src.network.registry import AgentRegistry


class NoCandidateError(NoEligibleAgentError):
    """Carries the decision, so a caller can show why everyone was turned down."""

    def __init__(self, decision: DiscoveryDecision) -> None:
        super().__init__(decision.rationale)
        self.decision = decision


class DiscoveryEngine:
    def __init__(
        self,
        db: DatabaseAPI,
        ledger: LedgerAPI,
        registry: AgentRegistry,
        trust: TrustEngineAPI,
        control: ControlPlane,
        clock: Clock = time.time,
    ) -> None:
        self._db = db
        self._ledger = ledger
        self._registry = registry
        self._trust = trust
        self._control = control
        self._clock = clock

    def discover(self, requester_id: str, spec: TaskSpec) -> DiscoveryDecision:
        candidates = [self._assess(card, requester_id, spec) for card in self._registry.cards()]
        candidates.sort(
            key=lambda c: (not c.eligible, -c.composite, -c.reputation, c.agent_id)
        )
        chosen = candidates[0] if candidates and candidates[0].eligible else None
        decision = DiscoveryDecision(
            decision_id=f"dec-{uuid.uuid4().hex[:12]}",
            requester_id=requester_id,
            spec=spec,
            candidates=candidates,
            chosen_agent_id=chosen.agent_id if chosen else None,
            rationale=explain(spec, candidates, chosen),
            decided_at=self._clock(),
        )
        self._record(decision)
        if chosen is None:
            raise NoCandidateError(decision)
        return decision

    def decision(self, decision_id: str) -> DiscoveryDecision | None:
        row = self._db.one(
            "SELECT decision_json FROM decisions WHERE decision_id = ?", (decision_id,)
        )
        return DiscoveryDecision.model_validate_json(row["decision_json"]) if row else None

    def open_contracts(self, agent_id: str) -> int:
        """Work an agent has committed to. An unaccepted offer does not count."""
        rows = self._db.query(
            "SELECT contract_json FROM contracts WHERE status IN (?, ?)",
            (ContractStatus.ACCEPTED.value, ContractStatus.SUBMITTED.value),
        )
        contracts = [TaskContract.model_validate_json(row["contract_json"]) for row in rows]
        return sum(agent_id in (c.worker_id, c.verifier_id) for c in contracts)

    def _assess(self, card: AgentCard, requester_id: str, spec: TaskSpec) -> CandidateScore:
        reputation = self._trust.reputation(card.agent_id)
        effective = self._trust.effective_reputation(card.agent_id)
        reliability = self._trust.reliability_rate(card.agent_id)
        bond_capacity = self._trust.bond_capacity(card.agent_id)
        fit = _capability_fit(card, spec)
        composite = (
            config.WEIGHT_CAPABILITY * fit
            + config.WEIGHT_REPUTATION * effective / config.REPUTATION_MAX
            + config.WEIGHT_RELIABILITY * reliability
            + config.WEIGHT_BOND * bond_capacity
        )
        reasons = self._exclusions(card, requester_id, spec, effective)
        return CandidateScore(
            agent_id=card.agent_id,
            owner_id=card.owner_id,
            eligible=not reasons,
            exclusion_reasons=reasons,
            capability_fit=fit,
            reputation=reputation,
            effective_reputation=effective,
            reliability_rate=reliability,
            bond_capacity=bond_capacity,
            composite=round(composite, 6),
            vouched_by=[v.voucher_id for v in self._trust.active_vouches(card.agent_id)],
        )

    def _exclusions(
        self, card: AgentCard, requester_id: str, spec: TaskSpec, effective: float
    ) -> list[str]:
        """Every rule the candidate breaks, not just the first one."""
        agent_id = card.agent_id
        scope = self._control.effective_scope(agent_id)
        reasons: list[str] = []
        if agent_id == requester_id:
            reasons.append("SELF: an agent cannot hire itself")
        if agent_id in spec.exclude_agent_ids:
            reasons.append("EXCLUDED: ruled out for this task")
        if not self._registry.signature_valid(card):
            reasons.append("INVALID_SIGNATURE: its profile is not properly signed")
        status = self._control.status(agent_id)
        if status is not AgentStatus.ACTIVE:
            reasons.append(f"NOT_ACTIVE: it is {status.value}")
        if self._control.active_lease(agent_id) is None:
            reasons.append("NO_LEASE: it has no permission lease right now")
        missing = sorted(set(spec.required_capabilities) - set(card.capabilities))
        if missing:
            reasons.append(f"MISSING_CAPABILITY: lacks {', '.join(missing)}")
        lacking = [t for t in spec.required_tools if t not in scope.allowed_tools]
        lacking += [a.value for a in spec.required_actions if a not in scope.permitted_actions]
        if spec.required_tools and scope.max_risk_tier < spec.max_risk_tier:
            lacking.append(f"risk tier {spec.max_risk_tier.value}")
        if lacking:
            reasons.append(f"MISSING_SCOPE: not allowed to use {', '.join(lacking)}")
        if card.scope.max_risk_tier > spec.max_risk_tier:
            reasons.append("OVER_SCOPED: it holds more power than this task should be given")
        if card.owner_id in spec.exclude_owner_ids:
            reasons.append(f"OWNER_CONFLICT: shares owner {card.owner_id} with a party to the work")
        if effective < spec.min_trust_score:
            reasons.append(
                f"BELOW_MIN_TRUST: trust {effective:.0f} is under the required "
                f"{spec.min_trust_score:.0f}"
            )
        # The price this agent will really be asked for, not the spec's base price.
        stake = (
            spec.bond
            # A base over the cap must not be clamped down into something affordable.
            if spec.task_type == "micro" or spec.bond > config.MAX_BOND
            else self._trust.quote_stake(agent_id, spec).amount
        )
        if stake > 0 and self._trust.free_bond(agent_id) < stake:
            reasons.append(f"INSUFFICIENT_BOND: cannot put up a stake of {stake:g}")
        if self.open_contracts(agent_id) >= card.max_concurrent_tasks:
            reasons.append("AT_CAPACITY: already busy with other contracts")
        if self._trust.is_sybil_flagged(agent_id):
            reasons.append("SYBIL_FLAGGED: part of a detected fake-review ring")
        return reasons

    def _record(self, decision: DiscoveryDecision) -> None:
        with self._db.transaction():
            self._db.execute(
                "INSERT INTO decisions (decision_id, requester_id, decision_json, decided_at) "
                "VALUES (?, ?, ?, ?)",
                (
                    decision.decision_id,
                    decision.requester_id,
                    decision.model_dump_json(),
                    decision.decided_at,
                ),
            )
            self._ledger.append(
                LedgerKind.DISCOVERY,
                decision.requester_id,
                decision.chosen_agent_id or "nobody",
                {
                    "decision_id": decision.decision_id,
                    "topic": decision.spec.topic,
                    "rationale": decision.rationale,
                    "candidates": [
                        {
                            "agent_id": c.agent_id,
                            "eligible": c.eligible,
                            "composite": c.composite,
                            "capability_fit": c.capability_fit,
                            "effective_reputation": c.effective_reputation,
                            "reliability_rate": c.reliability_rate,
                            "bond_capacity": c.bond_capacity,
                            "exclusion_reasons": c.exclusion_reasons,
                        }
                        for c in decision.candidates
                    ],
                },
            )


def _capability_fit(card: AgentCard, spec: TaskSpec) -> float:
    if not set(spec.required_capabilities) <= set(card.capabilities):
        return 0.0
    preferred = set(spec.preferred_capabilities)
    matched = len(preferred & set(card.capabilities)) / len(preferred) if preferred else 1.0
    return config.CAPABILITY_REQUIRED_SHARE + (1 - config.CAPABILITY_REQUIRED_SHARE) * matched


def _numbers(c: CandidateScore) -> str:
    return (
        f"score {c.composite:.2f} out of 1 (skills match {c.capability_fit:.0%}, "
        f"trust {c.effective_reputation:.0f}/100, track record {c.reliability_rate:.0%}, "
        f"room to stake {c.bond_capacity:.0%})"
    )


def explain(
    spec: TaskSpec, candidates: list[CandidateScore], chosen: CandidateScore | None
) -> str:
    """Why this winner, and why not each of the others."""
    job = f"{spec.task_type} on '{spec.topic}'"
    if chosen is None:
        lines = [f"Nobody can take the job ({job}). No rule was relaxed to fill it."]
    else:
        lines = [f"Chose {chosen.agent_id} for the job ({job}): {_numbers(chosen)}."]
    for other in candidates:
        if other is chosen:
            continue
        if other.eligible and chosen:
            line = f"- {other.agent_id} also qualified but ranked lower: {_numbers(other)}."
            if other.composite == chosen.composite:
                line += " A tie is settled by trust, then name."
            lines.append(line)
        else:
            why = "; ".join(reason.split(": ", 1)[1] for reason in other.exclusion_reasons)
            lines.append(f"- {other.agent_id} was not considered: {why}.")
    return "\n".join(lines)
