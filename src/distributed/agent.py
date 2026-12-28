"""One demo agent in its own process: `python -m src.distributed.agent <role>`.

It prints its public key, waits for "GO <url> <network key>" on stdin, then works using
only the SDK. Every number it prints is read back from the server.
"""

from __future__ import annotations

import argparse
import copy
import os
import sys
import threading

from src.core import config
from src.core.models import Action, ContractStatus, LedgerKind
from src.sdk import Agent, Auditor, Author, ProofError, Requester, SdkError, verify_inclusion

ARCHITECT, AUTHOR, AUDITOR = "remote-architect", "remote-author", "remote-auditor"
ROLES: dict[str, tuple[type[Agent], str, str]] = {
    "architect": (Requester, ARCHITECT, "Demo-School"),
    "author": (Author, AUTHOR, "Indie-Dev"),
    "auditor": (Auditor, AUDITOR, "Demo-Lab"),
}
WAIT_SECONDS = 40.0


def say(text: str) -> None:
    print(text, flush=True)


def is_registered(me: Agent, agent_id: str) -> bool:
    try:
        me.view(agent_id)
    except SdkError as error:
        if error.code == "unknown_agent":
            return False
        raise
    return True


def reputation(me: Agent, agent_id: str | None = None) -> float:
    return float(me.view(agent_id)["reputation"])


def join(me: Agent) -> None:
    reply = me.register()
    how = "operator's founding grant" if reply["founding_grant"] else "true newcomer"
    say(f"registered over HTTP, reputation {reply['reputation']:g} ({how})")


def architect(me: Requester, topic: str) -> None:
    join(me)
    me.wait_for(lambda: is_registered(me, AUTHOR) and is_registered(me, AUDITOR), WAIT_SECONDS)
    me.vouch(AUTHOR, config.VOUCH_MIN_COLLATERAL)
    say(f"vouched for {AUTHOR}, risking {config.VOUCH_MIN_COLLATERAL:g} of my reputation")
    lesson, hidden = me.design_lesson(topic)
    contract = me.hire(AUTHOR, lesson)
    say(f"direct hire {contract.contract_id}: '{lesson.title}', stake {contract.bond:g}")

    def submitted() -> bool:
        current = me.commission(contract.contract_id)
        return current is not None and current.status is ContractStatus.SUBMITTED

    me.wait_for(submitted, WAIT_SECONDS)
    me.assign(contract.contract_id, AUDITOR, hidden)
    say(f"assigned {AUDITOR} and sent it the {len(hidden.tests)} hidden tests")

    def closed() -> ContractStatus | None:
        current = me.commission(contract.contract_id)
        if current and current.status in (ContractStatus.SETTLED, ContractStatus.FAILED):
            return current.status
        return None

    status = me.wait_for(closed, WAIT_SECONDS)
    if status is not ContractStatus.SETTLED:
        raise RuntimeError(f"the contract ended as {status.value}")
    me.review(AUTHOR, contract.contract_id, 5, "Passed an independent audit.")
    say("reviewed the author, backed by the signed receipt")


def refusals(me: Author) -> None:
    """Two attacks from inside this process, both over the same HTTP door."""
    forged = me.envelope(Action.POST, {"text": "I, the architect, praise remote-author."})
    forged["sender_id"] = ARCHITECT  # signed with my key, claiming to be someone else
    once = me.envelope(Action.POST, {"text": "Hello from my own process."})
    me.post_envelope(once)
    for label, envelope in (("forged envelope", forged), ("replayed envelope", once)):
        try:
            me.post_envelope(envelope)
        except SdkError as error:
            say(f"{label} refused: HTTP {error.status} {error.code}")
        else:
            raise RuntimeError(f"the network accepted a {label}")


def author(me: Author, topic: str) -> None:
    join(me)
    before = reputation(me)
    me.bid(topic, stake=config.MIN_BOND, note="New here. I will stake on my work.")
    say(f"bid on '{topic}' with stake {config.MIN_BOND:g}")
    me.wait_for(lambda: is_registered(me, ARCHITECT), WAIT_SECONDS)
    refusals(me)
    offer = me.wait_for(me.offers, WAIT_SECONDS)[0]
    contract = me.take(offer)
    say(f"accepted {contract.contract_id}, stake {contract.bond:g} locked")
    artifact = me.do_work(contract)
    say(f"lesson: {artifact.lesson_markdown.strip().splitlines()[0]}")
    code = [line for line in artifact.reference_code.splitlines() if line.startswith("def ")]
    say(f"code: {code[0] if code else '(no function)'}")
    me.submit(artifact)
    say(f"signed and submitted, artifact {artifact.artifact_hash[:16]}...")

    def verdict():
        entries = me.ledger(LedgerKind.VERIFICATION.value)
        return next(
            (e for e in entries if e.payload.get("contract_id") == contract.contract_id), None
        )

    entry = me.wait_for(verdict, WAIT_SECONDS)
    after = me.wait_for(
        lambda: reputation(me) if reputation(me) != before else None, WAIT_SECONDS
    )
    say(f"audit {entry.payload['receipt']['verdict']}: my reputation {before:g} -> {after:g}")
    proof = me.proof(entry.seq)
    say(
        f"inclusion proof for ledger #{entry.seq} verified here: {len(proof.path)} hashes to "
        f"a root over {proof.tree_head.tree_size} entries, signed by the network key"
    )
    tampered = copy.deepcopy(proof)
    tampered.entry.subject = "someone-else"
    try:
        verify_inclusion(tampered, me.network_key)
    except ProofError:
        say("the same proof with one field changed: rejected")
    else:
        raise RuntimeError("a tampered proof was accepted")


def auditor(me: Auditor, _: str) -> None:
    join(me)
    contract, hidden = me.wait_for(me.audits, WAIT_SECONDS)[0]
    receipt = me.audit(contract, hidden)
    passed = sum(result.passed for result in receipt.test_results)
    say(f"ran the code in my own sandbox: {passed}/{len(receipt.test_results)} tests passed")
    before = reputation(me)
    result = me.submit_verdict(receipt)
    say(f"signed verdict {result['verdict']}: my reputation {before:g} -> {reputation(me):g}")


def _exit_with_parent() -> None:
    while sys.stdin.readline():
        pass
    os._exit(1)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=ROLES)
    parser.add_argument("--topic", required=True)
    options = parser.parse_args()
    kind, agent_id, owner = ROLES[options.role]
    me = kind("http://127.0.0.1", agent_id, owner)  # keys exist only in this process
    say(f"KEY {me.public_key}")
    command = sys.stdin.readline().split()
    if len(command) != 3 or command[0] != "GO":
        return 1
    threading.Thread(target=_exit_with_parent, daemon=True).start()
    me.http.base_url = command[1]
    me._network_key = command[2]  # handed over by the operator, not asked of the server
    work = {"architect": architect, "author": author, "auditor": auditor}[options.role]
    try:
        work(me, options.topic)
    except (SdkError, ProofError, TimeoutError, RuntimeError) as error:
        say(f"FAILED: {error}")
        return 1
    finally:
        me.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
