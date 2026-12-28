"""Merkle proofs over HTTP."""

from __future__ import annotations

from fastapi import FastAPI, Path, Query
from fastapi.responses import JSONResponse

from src.api.runtime import Runtime
from src.core.models import InclusionProof, SignedTreeHead
from src.crypto.identity import canonical_json
from src.storage.ledger import (
    ConsistencyProof,
    EntryNotFoundError,
    LedgerTreeError,
    StateAudit,
    TreeRangeError,
)

MAX_SEQ = 2**63 - 1  # larger numbers overflow SQLite
STATUS = {EntryNotFoundError: 404, TreeRangeError: 422, LedgerTreeError: 409}


class TreeHeadResponse(SignedTreeHead):
    network_public_key: str
    tree_head_payload: str  # canonical JSON text covered by `signature`


def install(app: FastAPI, runtime: Runtime) -> None:
    """Add this module's routes."""
    for error_type, status in STATUS.items():
        app.add_exception_handler(error_type, _handler(status))

    @app.get("/api/ledger/proof/{seq}")
    def proof(seq: int = Path(ge=1, le=MAX_SEQ)) -> InclusionProof:
        with runtime.use() as net:
            return net.ledger.prove(seq)

    @app.get("/api/ledger/sth")
    def tree_head() -> TreeHeadResponse:
        with runtime.use() as net:
            head = net.ledger.tree_head()
            key = net.ledger.public_key_hex
        payload = canonical_json(head.signing_payload()).decode()
        return TreeHeadResponse(**dict(head), network_public_key=key, tree_head_payload=payload)

    @app.get("/api/ledger/consistency")
    def consistency(
        first: int = Query(ge=1, le=MAX_SEQ),
        second: int | None = Query(default=None, ge=1, le=MAX_SEQ),
    ) -> ConsistencyProof:
        with runtime.use() as net:
            return net.ledger.prove_consistency(first, second)

    @app.get("/api/ledger/audit-state")
    def audit_state() -> StateAudit:
        with runtime.use() as net:
            return net.ledger.audit_state()


def _handler(status: int):
    def respond(_: object, exc: Exception) -> JSONResponse:
        code = getattr(exc, "code", "verimesh_error")
        return JSONResponse({"error": code, "message": str(exc)}, status_code=status)

    return respond
