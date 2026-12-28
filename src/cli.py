"""Terminal runner: `python -m src.cli <command>`.

Every verdict printed here is derived from the result objects the network returns.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import threading
from collections.abc import Sequence
from pathlib import Path

from rich import box
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from src.agents.topics import TOPICS
from src.attacks import ATTACKS
from src.core import config
from src.core.exceptions import KillSwitchActiveError, VeriMeshError
from src.core.models import (
    Action,
    AttackReport,
    ClaimStatus,
    DiscoveryDecision,
    DualVerificationReceipt,
    LedgerKind,
    ReputationChange,
    VerificationReceipt,
    WorkflowResult,
)
from src.network.bootstrap import create_network
from src.network.network import VeriMeshNetwork

RESIDUAL = "residual-risk"  # the one scenario that is expected to get through
KILL_DEMO_PACE_SECONDS = 0.5


# --- Printing ------------------------------------------------------------------


def heading(console: Console, title: str) -> None:
    console.print()
    console.rule(f"[bold]{escape(title)}[/bold]", align="left")


def new_table(*columns: str) -> Table:
    table = Table(box=box.SIMPLE_HEAD, pad_edge=False)
    for number, column in enumerate(columns):
        table.add_column(column, overflow="fold", no_wrap=number == 0)
    return table


def mark(ok: bool, good: str = "PASS", bad: str = "FAIL") -> str:
    return f"[bold green]{good}[/bold green]" if ok else f"[bold red]{bad}[/bold red]"


def print_decision(console: Console, decision: DiscoveryDecision) -> None:
    console.print(f"\n[bold]Discovery scorecard[/bold] for {escape(decision.spec.task_type)}")
    table = new_table("Agent", "Fit", "Rep", "Reliab.", "Bond", "Score", "Outcome")
    for candidate in decision.candidates:
        if candidate.agent_id == decision.chosen_agent_id:
            outcome = "[bold green]hired[/bold green]"
        elif candidate.eligible:
            outcome = "eligible"
        else:
            # Codes only here; the rationale below explains each one in words.
            codes = (r.split(":", 1)[0] for r in candidate.exclusion_reasons)
            outcome = ", ".join(code.replace("_", " ").lower() for code in codes)
        table.add_row(
            escape(candidate.agent_id),
            f"{candidate.capability_fit:.2f}",
            f"{candidate.effective_reputation:.1f}",
            f"{candidate.reliability_rate:.2f}",
            f"{candidate.bond_capacity:.2f}",
            f"{candidate.composite:.3f}" if candidate.eligible else "-",
            outcome,
        )
    console.print(table)
    console.print(f"Why: {escape(decision.rationale)}")


def print_receipt(console: Console, receipt: VerificationReceipt) -> None:
    passed = sum(result.passed for result in receipt.test_results)
    hidden = sum(result.hidden for result in receipt.test_results)
    console.print(
        f"\n[bold]Verification[/bold] by {escape(receipt.auditor_id)}: {receipt.verdict.value}"
    )
    console.print(f"  tests passed {passed}/{len(receipt.test_results)} ({hidden} hidden)")
    console.print(f"  isolation: {escape(', '.join(receipt.isolation_layers) or 'none reported')}")
    for violation in receipt.safety_violations:
        console.print(f"  unsafe code: {escape(violation)}")


def print_dual(console: Console, dual: DualVerificationReceipt) -> None:
    """The network's own check of an audit: who was drawn, and what the prose claims."""
    console.print(
        f"\n[bold]Dual receipt[/bold]: code {dual.code_status.value}, "
        f"text {dual.semantic_status.value}, final {dual.final_verdict.value}"
    )
    if dual.draw:
        console.print(
            f"  blind draw {dual.draw.output[:16]}: {escape(', '.join(dual.draw.chosen) or 'nobody')}"
            f" from {len(dual.draw.pool)} independent auditor(s)"
        )
    for vote in dual.votes:
        console.print(f"  {vote.source} vote: {escape(vote.auditor_id)} said {vote.verdict.value}")
    for claim in dual.semantic.claims if dual.semantic else []:
        if claim.status is not ClaimStatus.UNVERIFIED:
            console.print(f"  {claim.status.value}: {escape(claim.claim)}")
            console.print(f"    {escape(claim.evidence)}")


def print_changes(console: Console, changes: Sequence[ReputationChange]) -> None:
    table = new_table("Agent", "Before", "After", "Reason")
    for change in changes:
        table.add_row(
            escape(change.agent_id),
            f"{change.before:.2f}",
            f"{change.after:.2f}",
            escape(change.reason),
        )
    console.print(table)


def print_lineage(console: Console, title: str, steps: Sequence[str]) -> None:
    console.print(f"[bold]{escape(title)}[/bold]")
    for number, step in enumerate(steps, start=1):
        console.print(f"  {number}. {escape(step)}")


def print_workflow(console: Console, result: WorkflowResult) -> None:
    for decision in result.decisions:
        print_decision(console, decision)
    for receipt in result.receipts:
        print_receipt(console, receipt)
    for settlement in result.settlements:
        if settlement.dual:
            print_dual(console, settlement.dual)
    changes = [c for s in result.settlements for c in s.changes]
    changes += [review.change for review in result.reviews]
    if changes:
        console.print("\n[bold]Reputation changes[/bold]")
        print_changes(console, changes)
    console.print("\n[bold]Contracts[/bold]")
    for contract in result.contracts:
        replaces = contract.replaces_contract_id
        lineage = f", replaces {replaces}" if replaces else ""
        console.print(
            f"  {contract.contract_id}: {escape(contract.worker_id)} is "
            f"{contract.status.value}{lineage}"
        )
    print_lineage(console, f"Lineage ({result.failovers} failover(s))", result.lineage)
    if result.success:
        console.print(f"\n{mark(True, 'DELIVERED')} {escape(result.message)}")
    else:
        label = "HALTED" if result.halted else "NOT DELIVERED"
        console.print(f"\n{mark(False, bad=label)} {escape(result.error or '')}: "
                      f"{escape(result.message)}")


def print_attack(console: Console, report: AttackReport) -> None:
    console.print(f"Attacker: {escape(report.attacker_id)}. {escape(report.attempted)}")
    for vector in report.vectors:
        outcome = mark(vector.blocked, "BLOCKED", "NOT BLOCKED")
        if vector.blocked and vector.observed != vector.expected_defense:
            outcome = "[yellow]NOT TESTED[/yellow]"  # harmless, but the defence was never tried
        console.print(f"\n{outcome}  [bold]{escape(vector.name)}[/bold]")
        console.print(f"  attempted: {escape(vector.attempted)}")
        console.print(
            f"  network:   {escape(vector.network_response)} ({escape(vector.observed)})"
        )
    if "lineage" in report.evidence:
        console.print()
        print_lineage(console, "How it unfolded", report.evidence["lineage"])
    table = new_table("Reputation", "Before", "After")
    for agent_id, before in report.reputation_before.items():
        after = report.reputation_after.get(agent_id)
        table.add_row(
            escape(agent_id), f"{before:.2f}", "-" if after is None else f"{after:.2f}"
        )
    console.print(table)
    console.print(f"Network response: {escape(report.network_response)}")
    console.print(f"Evidence hash: {report.evidence_hash}")
    if report.defended:
        console.print(f"Result: {mark(True, 'DEFENDED')}")
    else:
        console.print("Result: [bold yellow]NOT DEFENDED[/bold yellow]")
    if report.mitigation:
        console.print(f"[yellow]Mitigation:[/yellow] {escape(report.mitigation)}")


def print_ledger(console: Console, net: VeriMeshNetwork) -> bool:
    """The chain and tree must verify, and today's scores must follow from the history."""
    check = net.ledger.verify_chain_integrity()
    console.print(f"\n{check.entries} ledger entries, head {check.head_hash[:16]}")
    problem = None
    if check.ok:
        root = net.ledger.tree_head().root_hash
        console.print(f"Merkle root {root[:16]}, signed by the network")
        mismatches = net.ledger.audit_state().mismatches
        for bad in mismatches:
            line = f"{bad.agent_id} {bad.field}: ledger says {bad.ledger}, table says {bad.table}"
            console.print(f"  {line}", markup=False)
        if mismatches:
            problem = f": {len(mismatches)} score(s) do not match the recorded history"
    else:
        where = "" if check.first_bad_seq is None else f" at entry {check.first_bad_seq}"
        problem = f"{where}: {check.reason}"
    verdict = "VERIFIED" if problem is None else f"BROKEN{problem}"
    console.print(f"LEDGER INTEGRITY: {verdict}", markup=False, soft_wrap=True)
    return problem is None


# --- Scenarios -----------------------------------------------------------------


def run_teamwork(
    console: Console, net: VeriMeshNetwork, topic: str, pace: float = 0.0
) -> WorkflowResult:
    heading(console, f"Teamwork: {topic}")
    result = net.run_teamwork(
        topic,
        pace_seconds=pace,
        on_step=lambda step: console.print(f"  - {escape(step)}"),
    )
    print_workflow(console, result)
    return result


def run_attack(console: Console, net: VeriMeshNetwork, name: str) -> AttackReport:
    heading(console, f"Attack: {name}")
    report = ATTACKS[name](net)
    print_attack(console, report)
    return report


def as_expected(name: str, report: AttackReport) -> bool:
    return report.defended == (name != RESIDUAL)


def cmd_teamwork(console: Console, net: VeriMeshNetwork, args: argparse.Namespace) -> int:
    result = run_teamwork(console, net, args.topic)
    ledger_ok = print_ledger(console, net)
    return 0 if result.success and ledger_ok else 1


def cmd_attack(console: Console, net: VeriMeshNetwork, args: argparse.Namespace) -> int:
    report = run_attack(console, net, args.name)
    ledger_ok = print_ledger(console, net)
    return 0 if as_expected(args.name, report) and ledger_ok else 1


def cmd_demo(console: Console, net: VeriMeshNetwork, args: argparse.Namespace) -> int:
    teamwork = run_teamwork(console, net, args.topic)
    reports = {name: run_attack(console, net, name) for name in ATTACKS}

    heading(console, "Summary")
    table = new_table("Scenario", "Outcome", "As expected")
    outcome = "delivered" if teamwork.success else f"failed: {teamwork.error}"
    table.add_row("teamwork", escape(outcome), mark(teamwork.success, "yes", "NO"))
    for name, report in reports.items():
        blocked = sum(vector.blocked for vector in report.vectors)
        verdict = "defended" if report.defended else "NOT defended"
        table.add_row(
            name,
            f"{verdict}, {blocked}/{len(report.vectors)} vectors blocked",
            mark(as_expected(name, report), "yes", "NO"),
        )
    console.print(table)
    if RESIDUAL in reports and not reports[RESIDUAL].defended:
        console.print(f"[yellow]{RESIDUAL} is a known limit and is expected to get through.[/yellow]")
    matched = teamwork.success and all(as_expected(n, r) for n, r in reports.items())
    ledger_ok = print_ledger(console, net)
    return 0 if matched and ledger_ok else 1


def engage_when_bond_locked(
    net: VeriMeshNetwork, after_seq: int, finished: threading.Event
) -> None:
    """The "human operator": waits for real work to be under way, then pulls the switch."""
    while not finished.wait(0.02):
        if net.ledger.entries(after_seq=after_seq, limit=1, kinds=[LedgerKind.BOND_LOCKED]):
            net.engage_kill_switch("Operator stopped the network during a live task")
            return


def cmd_kill_switch_demo(
    console: Console, net: VeriMeshNetwork, args: argparse.Namespace
) -> int:
    head = net.ledger.head()
    start_seq = head.seq if head else 0
    finished = threading.Event()
    operator = threading.Thread(
        target=engage_when_bond_locked, args=(net, start_seq, finished), daemon=True
    )
    operator.start()
    try:
        halted = run_teamwork(console, net, args.topic, pace=KILL_DEMO_PACE_SECONDS)
    finally:
        finished.set()
        operator.join()

    new = net.ledger.entries(after_seq=start_seq)
    locked = [e for e in new if e.kind is LedgerKind.BOND_LOCKED]
    released = [e for e in new if e.kind is LedgerKind.BOND_RELEASED]
    slashed = [e for e in new if e.kind is LedgerKind.SLASH]
    still_locked = sum(net.trust.locked_bond(v.card.agent_id) for v in net.snapshot().agents)
    checks = {
        "The run was halted mid-task": halted.halted and net.control.kill_switch_active(),
        "The worker's bond was returned": bool(locked and released) and still_locked == 0,
        "Nobody was slashed": not slashed,
    }

    message = {"text": "Can anyone hear me?"}
    try:
        net.agent("curriculum-architect").send(Action.POST, message)
        checks["A signed message was refused while stopped"] = False
    except KillSwitchActiveError:
        checks["A signed message was refused while stopped"] = True

    heading(console, "Kill switch released")
    net.release_kill_switch()
    completed = run_teamwork(console, net, args.topic)
    checks["After release, a new run completed"] = completed.success

    heading(console, "Kill switch checks")
    for label, ok in checks.items():
        console.print(f"{mark(ok)}  {label}")
    ledger_ok = print_ledger(console, net)
    return 0 if all(checks.values()) and ledger_ok else 1


# --- Entry point ---------------------------------------------------------------

COMMANDS = {
    "demo": cmd_demo,
    "teamwork": cmd_teamwork,
    "attack": cmd_attack,
    "kill-switch-demo": cmd_kill_switch_demo,
}
ALWAYS_FRESH = frozenset({"demo", "kill-switch-demo"})


def _port(text: str) -> int:
    port = int(text)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("choose a port from 1 to 65535")
    return port


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--db", type=Path, default=config.DEFAULT_DB_PATH, help="database file (or :memory:)"
    )
    common.add_argument("--reset", action="store_true", help="start from a fresh network")

    parser = argparse.ArgumentParser(prog="python -m src.cli", description="VeriMesh runner")
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name: str, help_text: str) -> argparse.ArgumentParser:
        return commands.add_parser(name, parents=[common], help=help_text)

    topic = {"choices": list(TOPICS), "default": next(iter(TOPICS)), "help": "lesson topic"}
    add("demo", "teamwork, every attack and a ledger check").add_argument("--topic", **topic)
    add("teamwork", "three agents deliver a verified lesson").add_argument("--topic", **topic)
    add("attack", "run one attack").add_argument("name", choices=list(ATTACKS))
    add("kill-switch-demo", "halt real work mid-task").add_argument("--topic", **topic)
    add("demo-distributed", "agents as separate processes over signed HTTP").add_argument(
        "--topic", **topic
    )
    add("serve", "start Mission Control").add_argument(
        "--port", type=_port, default=config.PORT
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    console = Console(highlight=False)
    db_path = str(args.db)
    reset = args.reset or args.command in ALWAYS_FRESH
    try:
        if args.command == "serve":
            from src.api.server import serve

            if reset:
                create_network(db_path, reset=True).close()
            console.print(f"Mission Control: http://localhost:{args.port}  (Ctrl+C to stop)")
            serve(db_path, port=args.port)
            return 0
        if args.command == "demo-distributed":  # uses its own temporary database
            from src.distributed.demo import run

            return run(console, args.topic)
        net = create_network(db_path, reset=reset)
        net.integrity.canary_rate = config.CANARY_RATE
        try:
            return COMMANDS[args.command](console, net, args)
        finally:
            net.close()
    except VeriMeshError as error:
        console.print(f"[bold red]{error.code}[/bold red]: {escape(str(error))}")
        return 2
    except sqlite3.Error as error:
        console.print(f"[bold red]database error[/bold red]: {escape(str(error))} ({db_path})")
        return 2
    except KeyboardInterrupt:
        console.print("Stopped.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
