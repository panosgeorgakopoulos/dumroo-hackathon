"""Check a ledger inclusion proof on the client, without trusting the server."""

from __future__ import annotations

from src.core.exceptions import SignatureError
from src.core.models import InclusionProof
from src.storage.merkle import verify_proof


class ProofError(SignatureError):
    """The proof does not show that this entry is in the network's signed log."""

    code = "proof_invalid"


def verify_inclusion(proof: InclusionProof, network_public_key: str) -> None:
    """Raise unless `proof.entry` is in a tree signed by `network_public_key`.

    Pass a key you obtained yourself: the one inside the proof is only the server's claim.
    """
    if not verify_proof(proof, network_public_key):
        raise ProofError(f"the proof for ledger entry {proof.entry.seq} does not verify")
