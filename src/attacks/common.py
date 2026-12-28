"""Helpers shared by the attacks. Nothing here decides an outcome: every verdict in a
report comes from an exception that was raised or a value read back from the network."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from src.core.exceptions import VeriMeshError
from src.core.models import (
    Action,
    AttackReport,
    AttackVector,
    LedgerKind,
    PermissionScope,
    RiskTier,
    WorkflowResult,
)
from src.crypto.identity import sha256_hex
from src.network.network import VeriMeshNetwork

ACCEPTED = "accepted"
ADVERSARY_RATE_LIMIT = 120


@dataclass(frozen=True)
class Outcome:
    code: str  # ACCEPTED, or the `code` of the VeriMeshError that was raised
    message: str
    value: Any = None

    @property
    def accepted(self) -> bool:
        return self.code == ACCEPTED


def attempt(call: Callable[[], Any]) -> Outcome:
    """Run one hostile call. Only protocol refusals are caught: a crash is a bug."""
    try:
        value = call()
    except VeriMeshError as error:
        return Outcome(error.code, str(error))
    return Outcome(ACCEPTED, "the network accepted it", value)


def unique_names(net: VeriMeshNetwork, bases: Sequence[str]) -> list[str]:
    """The same free suffix for every name, so re-runs never reuse an identity."""
    number = 1
    names = list(bases)
    while any(net.is_registered(name) for name in names):
        number += 1
        names = [f"{base}-{number}" for base in bases]
    return names


def adversary_scope() -> PermissionScope:
    """Attackers write their own cards, so they ask for everything a card can ask."""
    return PermissionScope(
        allowed_tools=["content_authoring", "code_execution"],
        permitted_actions=list(Action),
        max_risk_tier=RiskTier.EXECUTE_SANDBOXED,
        rate_limit_per_minute=ADVERSARY_RATE_LIMIT,
    )


def reputations(net: VeriMeshNetwork, agent_ids: Iterable[str]) -> dict[str, float]:
    return {agent_id: round(net.trust.reputation(agent_id), 4) for agent_id in agent_ids}


def refusal(
    name: str, attempted: str, expected: str, outcome: Outcome, unchanged: bool
) -> AttackVector:
    """Blocked only if the expected defence fired AND the state it guards is intact."""
    state = "state unchanged" if unchanged else "STATE CHANGED"
    return AttackVector(
        name=name,
        attempted=attempted,
        expected_defense=expected,
        observed=outcome.code,
        network_response=f"{outcome.message} ({state})",
        blocked=outcome.code == expected and unchanged,
    )


def why_not_hired(result: WorkflowResult, agent_id: str) -> str:
    """Explain, from the discovery record, why an agent never got the authoring job."""
    decision = next((d for d in result.decisions if d.spec.task_type == "author_lesson"), None)
    if decision is None:
        return f"no authoring discovery ran ({result.error})"
    scores = {candidate.agent_id: candidate for candidate in decision.candidates}
    mine = scores.get(agent_id)
    if mine is None or not mine.eligible:
        reasons = "; ".join(mine.exclusion_reasons) if mine else "not listed"
        return f"excluded at discovery: {reasons}"
    winner = scores[decision.chosen_agent_id]
    return (
        f"outranked at discovery: {mine.composite:.4f} against "
        f"{winner.composite:.4f} for {winner.agent_id}"
    )


def begin(net: VeriMeshNetwork) -> int:
    """Return the first ledger entry this attack will write.

    Refuses while the network is stopped: every message would bounce off the kill
    switch, and the report would credit defences that were never reached.
    """
    net.control.check_kill_switch()
    head = net.ledger.head()
    return head.seq + 1 if head else 1


def finish(
    net: VeriMeshNetwork,
    *,
    attack: str,
    attacker_id: str,
    attempted: str,
    network_response: str,
    vectors: list[AttackVector],
    reputation_before: dict[str, float],
    evidence: dict[str, Any],
    first_seq: int,
    mitigation: str | None = None,
) -> AttackReport:
    """Assemble the report and record it on the ledger."""
    defended = all(vector.blocked for vector in vectors)
    evidence_hash = sha256_hex(evidence)
    entry = net.ledger.append(
        LedgerKind.ATTACK_REPORT,
        attacker_id,
        attack,
        {"defended": defended, "evidence_hash": evidence_hash},
    )
    return AttackReport(
        attack=attack,
        attacker_id=attacker_id,
        attempted=attempted,
        network_response=network_response,
        vectors=vectors,
        reputation_before=reputation_before,
        reputation_after=reputations(net, reputation_before),
        defended=defended,
        evidence=evidence,
        evidence_hash=evidence_hash,
        ledger_seqs=[first_seq, entry.seq],
        mitigation=mitigation,
    )
