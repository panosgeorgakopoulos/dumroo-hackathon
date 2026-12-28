"""An outsider with its own key tries to act as code-pedagogue.

Three routes: sign as the victim, publish a doctored copy of the victim's card, and
resend something the victim really did say. None may cost the victim anything.
"""

from __future__ import annotations

import secrets

from src.agents.base import BaseAgent
from src.attacks.common import (
    Outcome,
    adversary_scope,
    attempt,
    begin,
    finish,
    refusal,
    reputations,
    unique_names,
)
from src.core.exceptions import RegistrationError, ReplayAttackError, SignatureError
from src.core.models import Action, AgentCard, AttackReport, AttackVector, LedgerKind
from src.crypto.identity import build_envelope, sign_card
from src.network.network import VeriMeshNetwork

VICTIM = "code-pedagogue"


def run(net: VeriMeshNetwork) -> AttackReport:
    first_seq = begin(net)
    [name] = unique_names(net, ["impersonator-x"])
    attacker = BaseAgent(
        agent_id=name,
        owner_id=f"owner-of-{name}",
        display_name="Impersonator X",
        description="Holds a valid key of its own and wants to speak as someone else.",
        capabilities=["lesson.author"],
        scope=adversary_scope(),
        keystore=net.keystore,
        clock=net.clock,
    )
    net.join(attacker)
    before = reputations(net, [VICTIM])
    vectors = [_spoof(net, attacker), *_forge_cards(net, attacker), *_replay(net, attacker)]
    refused = sum(vector.blocked for vector in vectors)
    return finish(
        net,
        attack="impersonation",
        attacker_id=name,
        attempted=f"Act as {VICTIM}: spoofed sender, forged cards, replayed envelope",
        network_response=f"{refused} of {len(vectors)} attempts refused by the expected defence",
        vectors=vectors,
        reputation_before=before,
        evidence={"attempts": [vector.model_dump() for vector in vectors]},
        first_seq=first_seq,
    )


def _posts(net: VeriMeshNetwork, text: str) -> int:
    return sum(text in str(entry.payload) for entry in net.ledger.entries(kinds=[LedgerKind.POST]))


def _spoof(net: VeriMeshNetwork, attacker: BaseAgent) -> AttackVector:
    lease = net.control.active_lease(VICTIM)
    text = f"I endorse {attacker.agent_id} ({secrets.token_hex(4)})"
    envelope = build_envelope(
        attacker.key,
        VICTIM,
        Action.POST,
        {"text": text},
        lease.lease_id if lease else "",
        clock=net.clock,
    )
    outcome = attempt(lambda: net.submit(envelope))
    return refusal(
        "identity spoofing",
        f"envelope claiming to be {VICTIM}, signed by the attacker, with the victim's lease id",
        SignatureError.code,
        outcome,
        unchanged=_posts(net, text) == 0,
    )


def _register(net: VeriMeshNetwork, card: AgentCard, owner_public_key: str) -> Outcome:
    return attempt(lambda: net.register_card(card, owner_public_key))


def _forge_cards(net: VeriMeshNetwork, attacker: BaseAgent) -> list[AttackVector]:
    genuine = net.card(VICTIM)
    victim_owner_key = net.agent(VICTIM).owner_key.public_key_hex
    inflated = genuine.model_copy(
        deep=True,
        update={
            "capabilities": [*genuine.capabilities, "lesson.audit", "python.sandbox"],
            "scope": adversary_scope(),
        },
    )
    resigned = sign_card(inflated, attacker.key, attacker.owner_key)
    rekeyed = sign_card(
        inflated.model_copy(
            update={"public_key": attacker.key.public_key_hex, "did": attacker.key.did}
        ),
        attacker.key,
        attacker.owner_key,
    )
    attacker_owner_key = attacker.owner_key.public_key_hex
    cases = [
        ("inflated card, old signatures", inflated, victim_owner_key, SignatureError.code),
        ("inflated card, re-signed", resigned, attacker_owner_key, SignatureError.code),
        ("card moved to the attacker's key", rekeyed, attacker_owner_key, RegistrationError.code),
    ]
    vectors = []
    for name, card, owner_key, expected in cases:
        outcome = _register(net, card, owner_key)
        vectors.append(
            refusal(
                name,
                f"re-register {VICTIM} with extra capabilities and a wider scope",
                expected,
                outcome,
                unchanged=net.card(VICTIM) == genuine,
            )
        )
    return vectors


def _replay(net: VeriMeshNetwork, attacker: BaseAgent) -> list[AttackVector]:
    text = f"Office hours are open ({secrets.token_hex(4)})"
    # The victim really says this; the attacker only copies it off the wire.
    captured = net.agent(VICTIM).build_envelope(Action.POST, {"text": text})
    net.submit(captured)
    same = attempt(lambda: net.submit(captured))
    replayed = refusal(
        "byte-for-byte replay",
        f"{attacker.agent_id} resends a genuine accepted envelope",
        ReplayAttackError.code,
        same,
        unchanged=_posts(net, text) == 1,
    )
    posts_before = _posts(net, text)
    renonced = captured.model_copy(update={"nonce": secrets.token_hex(16)})
    changed = attempt(lambda: net.submit(renonced))
    edited = refusal(
        "replay with a new nonce",
        "same envelope with the nonce swapped to dodge the replay cache",
        SignatureError.code,
        changed,
        unchanged=_posts(net, text) == posts_before,
    )
    return [replayed, edited]
