"""A draw anyone can check and nobody can predict without the network key.

VRF-style, not a full RFC 9381 VRF: the proof is an Ed25519 signature. Ed25519 signing is
deterministic, so an honest network has one possible proof per input, but verification cannot
force that: whoever holds the key could grind other signatures or choose the pool.
"""

from __future__ import annotations

from collections.abc import Sequence

from src.core.exceptions import SignatureError
from src.core.interfaces import KeyPairAPI
from src.core.models import VrfDraw
from src.crypto.identity import sha256_hex, verify_payload

DOMAIN = "verimesh:vrf:v1"


def draw(key: KeyPairAPI, task_id: str, epoch_seed: str, pool: Sequence[str], k: int) -> VrfDraw:
    """Pick up to k of the pool. The seed must be fixed only after the work is committed."""
    proof = key.sign(_message(task_id, epoch_seed))
    output = sha256_hex(bytes.fromhex(proof))
    eligible = sorted(set(pool))
    return VrfDraw(
        task_id=task_id,
        epoch_seed=epoch_seed,
        public_key=key.public_key_hex,
        proof=proof,
        output=output,
        pool=eligible,
        chosen=_rank(output, eligible)[: max(0, k)],
    )


def verify_draw(draw: VrfDraw, network_public_key: str | None = None) -> None:
    """Recompute everything from public data. Pass the network key to pin who drew."""
    if network_public_key not in (None, draw.public_key):
        raise SignatureError("the draw was not made with the network key")
    verify_payload(draw.public_key, _message(draw.task_id, draw.epoch_seed), draw.proof)
    if draw.output != sha256_hex(bytes.fromhex(draw.proof)):
        raise SignatureError("the draw output does not come from its proof")
    if draw.pool != sorted(set(draw.pool)):
        raise SignatureError("the draw pool is not a sorted set")
    if draw.chosen != _rank(draw.output, draw.pool)[: len(draw.chosen)]:
        raise SignatureError("the chosen agents do not follow from the output")


def fraction(output: str) -> float:
    """The output as a number in [0, 1), for yes-or-no decisions."""
    return int(output[:13], 16) / 16**13


def _message(task_id: str, epoch_seed: str) -> dict[str, str]:
    return {"domain": DOMAIN, "task_id": task_id, "epoch_seed": epoch_seed}


def _rank(output: str, pool: Sequence[str]) -> list[str]:
    return sorted(pool, key=lambda agent_id: sha256_hex((output + agent_id).encode()))
