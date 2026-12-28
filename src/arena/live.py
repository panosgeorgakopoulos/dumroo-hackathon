"""Tuned attacks on the live network. Every number here is read back from the ledger."""

from __future__ import annotations

import time

from src.attacks import bad_work, fake_reviews
from src.core.exceptions import ScenarioNotRunError
from src.core.models import (
    AgentStatus,
    ArenaLiveReport,
    ArenaMetric,
    ArenaParams,
    AttackReport,
    CanaryResult,
    LedgerEntry,
    LedgerKind,
)
from src.network.network import VeriMeshNetwork

COLLUSION_ROUNDS = 6  # fewer than the attack's default, to keep a live run short
KEY_KINDS = (
    LedgerKind.SYBIL_FLAGGED,
    LedgerKind.FRAUD_PROOF,
    LedgerKind.SLASH,
    LedgerKind.BLIND_AUDIT,
    LedgerKind.CANARY,
)
KEYS_PER_KIND = 4


def run_live(net: VeriMeshNetwork, params: ArenaParams) -> ArenaLiveReport:
    """Run the three tunable attacks through the front door.

    A kill switch pressed mid-run raises KillSwitchActiveError: a partial report would
    credit defences with refusals that were really the switch.
    """
    # Imported here so that the server can start without loading the attack.
    from src.attacks import trusted_collusion

    started = time.perf_counter()
    net.control.check_kill_switch()
    head = net.ledger.head()
    first_seq = head.seq if head else 0
    attacks = (
        lambda: fake_reviews.run(net, puppets=params.sybil_count),
        lambda: bad_work.run(net, subtlety=params.bug_subtlety),
        lambda: trusted_collusion.run(
            net, collusion_size=params.collusion_size, rounds=COLLUSION_ROUNDS
        ),
    )
    reports: list[AttackReport] = []
    not_run = 0
    previous_rate = net.integrity.canary_rate
    net.integrity.canary_rate = params.canary_rate
    try:
        for attack in attacks:
            try:
                reports.append(attack())
            except ScenarioNotRunError:
                not_run += 1  # reported as a metric; it is never counted as defended
            # Attacks swallow refusals, so ask the switch itself.
            net.control.check_kill_switch()
    finally:
        net.integrity.canary_rate = previous_rate
    entries = net.ledger.entries(after_seq=first_seq, limit=100_000)
    canaries = _canaries(entries)
    elapsed = time.perf_counter() - started
    return ArenaLiveReport(
        params=params,
        reports=reports,
        canaries=canaries,
        metrics=_metrics(net, reports, entries, canaries, not_run, elapsed),
        key_seqs=_key_seqs(entries),
        defended=not not_run and all(report.defended for report in reports),
    )


def _canaries(entries: list[LedgerEntry]) -> list[CanaryResult]:
    return [
        CanaryResult(
            auditor_id=entry.subject,
            **{k: entry.payload[k] for k in ("canary_id", "truth", "observed", "caught", "mutant")},
        )
        for entry in entries
        if entry.kind == LedgerKind.CANARY
    ]


def _key_seqs(entries: list[LedgerEntry]) -> list[int]:
    seqs: list[int] = []
    for kind in KEY_KINDS:
        seqs += [entry.seq for entry in entries if entry.kind == kind][:KEYS_PER_KIND]
    return sorted(seqs)


def _sanctioned(entry: LedgerEntry) -> list[str]:
    """Who this entry punishes, if anyone."""
    if entry.kind in (LedgerKind.SLASH, LedgerKind.QUARANTINE):
        return [entry.subject]
    if entry.kind == LedgerKind.SYBIL_FLAGGED:
        return list(entry.payload["members"])
    return []


def _metrics(
    net: VeriMeshNetwork,
    reports: list[AttackReport],
    entries: list[LedgerEntry],
    canaries: list[CanaryResult],
    not_run: int,
    elapsed: float,
) -> list[ArenaMetric]:
    # Every account created during the run belongs to an attacker.
    genesis = {e.subject: e for e in entries if e.kind == LedgerKind.GENESIS}
    attackers = set(genesis)
    sanctioned = {agent for entry in entries for agent in _sanctioned(entry)}
    caught = attackers & (
        sanctioned | {a for a in attackers if net.control.status(a) == AgentStatus.QUARANTINED}
    )
    start = {a: float(e.payload["reputation"]) for a, e in genesis.items()}
    peak = dict(start)
    for entry in entries:
        if entry.kind == LedgerKind.REPUTATION and entry.subject in attackers:
            peak[entry.subject] = max(peak[entry.subject], float(entry.payload["after"]))
    accepted = sum(
        1
        for e in entries
        if e.kind == LedgerKind.SETTLED
        and e.subject in attackers
        and e.payload["verdict"] == "pass"
        and net.contract(e.payload["contract_id"]).spec.task_type != "micro"
    )
    delays = []
    for report in reports:
        first, last = report.ledger_seqs
        hit = next(
            (e.seq for e in entries if first <= e.seq <= last and attackers & set(_sanctioned(e))),
            None,
        )
        if hit is not None:
            delays.append(hit - first)
    vectors = [vector for report in reports for vector in report.vectors]
    through = sum(not vector.blocked for vector in vectors)
    harmed = len(sanctioned - attackers)

    def metric(key: str, label: str, value: float, unit: str = "", good: bool | None = None):
        return ArenaMetric(key=key, label=label, value=round(value, 2), unit=unit, good=good)

    found = [
        metric("attackers_total", "Attacker accounts", len(attackers)),
        metric("attackers_caught", "Attacker accounts sanctioned", len(caught)),
        metric("peak_reputation", "Highest attacker reputation", max(peak.values(), default=0),
               "rep"),
        metric("peak_gain", "Largest reputation gain by an attacker",
               max((peak[a] - start[a] for a in attackers), default=0), "rep"),
        metric("steps_through", "Attack steps that got through", through, good=through == 0),
        metric("lessons_accepted", "Attacker lesson jobs accepted", accepted),
        metric("honest_harmed", "Honest agents sanctioned", harmed, good=harmed == 0),
        metric("canaries", "Canaries seen", len(canaries)),
        metric("canaries_failed", "Canaries an auditor failed", sum(c.caught for c in canaries)),
        metric("attacks_run", "Attacks completed", len(reports), good=not not_run),
        metric("run_time", "Run time", elapsed, "s"),
    ]
    if delays:  # no detection, no number
        found.append(
            metric("detection_entries", "Slowest first sanction, in ledger entries", max(delays))
        )
    return found
