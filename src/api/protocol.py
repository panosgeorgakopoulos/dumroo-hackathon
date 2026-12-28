"""Signed envelopes over HTTP, for agents running in other processes.

Nothing here decides trust: registration goes through the registry's checks and every
action through `VeriMeshNetwork.submit()`. The server itself stays localhost-only.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from src.agents.sandbox_backends import ALLOW_UNSANDBOXED_VARIABLE, accepts_outside_code
from src.api.runtime import Runtime
from src.core.config import AUDIENCE
from src.core.exceptions import RegistrationError, VeriMeshError
from src.core.models import (
    AgentCard,
    ContractStatus,
    LedgerKind,
    SignedEnvelope,
    TaskContract,
)
from src.crypto.identity import NonceCache, verify_payload
from src.network.network import VeriMeshNetwork

MAX_BODY_BYTES = 256 * 1024
MAX_REQUESTED = 20  # most recent commissions returned to a requester
# No ':' allowed, so an agent can never collide with "human:operator" or the inbox nonces.
NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
RESERVED_NAMES = frozenset({"network", "semantic-auditor"})  # ledger actors of the network


class RegisterRequest(BaseModel):
    """No reputation field on purpose: a remote agent cannot ask for standing."""

    model_config = ConfigDict(extra="forbid")
    card: AgentCard
    owner_public_key: str = Field(max_length=128)


class InboxRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    agent_id: str = Field(max_length=64)
    timestamp: float
    nonce: str = Field(min_length=16, max_length=64)
    signature: str = Field(default="", max_length=128)


def inbox_signing_payload(agent_id: str, timestamp: float, nonce: str) -> dict[str, Any]:
    # "purpose" keeps an inbox signature from ever being valid as anything else.
    return {
        "purpose": "inbox",
        "audience": AUDIENCE,
        "agent_id": agent_id,
        "timestamp": timestamp,
        "nonce": nonce,
    }


class _BadRequest(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status, self.code = status, code


async def _limited_body(request: Request) -> bytes:
    """Stop reading at the limit, so a huge body is never held in memory."""
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY_BYTES:
            raise _BadRequest(413, "body_too_large", f"the limit is {MAX_BODY_BYTES} bytes")
    return bytes(body)


Parsed = TypeVar("Parsed", bound=BaseModel)


def _parse(model: type[Parsed], body: bytes) -> Parsed:
    try:
        return model.model_validate_json(body)
    except ValidationError as error:
        # Locations only: rejected values may include hidden tests.
        fields = ", ".join(".".join(map(str, item["loc"])) for item in error.errors()[:8])
        raise _BadRequest(422, "malformed_request", f"invalid fields: {fields}") from error


def _register(net: VeriMeshNetwork, request: RegisterRequest, grants: dict[str, float]) -> Any:
    card = request.card
    net.control.check_kill_switch()
    for name in (card.agent_id, card.owner_id):
        if not NAME_PATTERN.fullmatch(name) or name in RESERVED_NAMES:
            raise RegistrationError("that name is reserved or has characters outside A-Z 0-9 _.-")
    is_new = not net.is_registered(card.agent_id)
    # A grant comes only from the operator's start options, keyed by the proven public key.
    grant = grants.get(card.public_key) if is_new else None
    net.register_card(card, request.owner_public_key, grant)
    if grant is not None:
        net.ledger.append(
            LedgerKind.WORKFLOW,
            "network",
            card.agent_id,
            {
                "event": "founding_grant",
                "public_key": card.public_key,
                "reputation": grant,
                "granted_by": "operator, at server start",
            },
        )
    return {
        "agent_id": card.agent_id,
        "reputation": net.trust.reputation(card.agent_id),
        "founding_grant": grant is not None,
    }


def _authenticate_inbox(net: VeriMeshNetwork, request: InboxRequest) -> None:
    signed = inbox_signing_payload(request.agent_id, request.timestamp, request.nonce)
    try:
        verify_payload(net.registry.public_key(request.agent_id), signed, request.signature)
        NonceCache(net.db, net.clock).consume(
            f"inbox:{request.agent_id}", request.nonce, request.timestamp
        )
    except VeriMeshError as error:
        net.ledger.append(
            LedgerKind.SECURITY_REJECTED,
            "network",
            request.agent_id,
            {
                "claimed_sender": request.agent_id,
                "action": "inbox",
                "error": error.code,
                "reason": str(error),
            },
        )
        raise


def _inbox(net: VeriMeshNetwork, request: InboxRequest) -> dict[str, Any]:
    _authenticate_inbox(net, request)
    agent_id = request.agent_id
    offers: list[Any] = []
    accepted: list[Any] = []
    audits: list[Any] = []
    requested: list[Any] = []
    # One transaction: a kill switch or quarantine cannot land between check and hand-out.
    with net.db.transaction():
        net.control.check_live(agent_id)
        lease = net.control.active_lease(agent_id)
        rows = net.db.query("SELECT contract_json FROM contracts ORDER BY opened_at DESC, rowid")
        for row in rows:
            contract = TaskContract.model_validate_json(row["contract_json"])
            view = contract.model_dump(mode="json")
            status = contract.status
            if contract.requester_id == agent_id and len(requested) < MAX_REQUESTED:
                requested.append(view)
            if contract.worker_id == agent_id and status is ContractStatus.OPEN:
                offers.append(view)
            elif contract.worker_id == agent_id and status is ContractStatus.ACCEPTED:
                accepted.append(view)
            elif contract.verifier_id == agent_id and status is ContractStatus.SUBMITTED:
                # Only reached for this contract's assigned, authenticated verifier.
                hidden = net.orchestrator.hidden_tests(contract.contract_id)
                audits.append(
                    {
                        "contract": view,
                        "hidden_tests": hidden.model_dump(mode="json") if hidden else None,
                    }
                )
    return {
        "agent_id": agent_id,
        "lease_id": lease.lease_id if lease else "",
        "offers": offers,
        "accepted": accepted,
        "audits": audits,
        "requested": requested,
    }


def install(app: FastAPI, runtime: Runtime) -> None:
    """Add this module's routes."""
    registering = threading.Lock()  # "is it new?" and the insert must not interleave

    @app.exception_handler(_BadRequest)
    def bad_request(_: Request, exc: _BadRequest) -> JSONResponse:
        return JSONResponse({"error": exc.code, "message": str(exc)}, status_code=exc.status)

    @app.exception_handler(sqlite3.ProgrammingError)
    def closed(_: Request, __: sqlite3.ProgrammingError) -> JSONResponse:
        body = {"error": "network_reset", "message": "the network was reset during this request"}
        return JSONResponse(body, status_code=409)

    def current() -> VeriMeshNetwork:
        # Deliberately released at once: a verdict runs code, and the kill switch and reads
        # must stay reachable. The run lock is not taken either, because remote agents are
        # independent actors; database transactions already order their writes.
        with runtime.use() as net:
            return net

    def route(path: str, handle: Callable[[bytes], Any]) -> None:
        body_of: Callable[[Request], Awaitable[bytes]] = _limited_body

        # Plain `def`, so it runs in a worker thread.
        def endpoint(body: bytes = Depends(body_of)) -> Any:
            if not accepts_outside_code():
                raise _BadRequest(
                    403,
                    "isolation_required",
                    "no OS sandbox works on this host, so outside agents are refused; "
                    f"set {ALLOW_UNSANDBOXED_VARIABLE}=1 on the server to accept the risk",
                )
            return handle(body)

        app.post(path)(endpoint)

    def register(body: bytes) -> Any:
        request = _parse(RegisterRequest, body)
        with registering:
            grants = getattr(app.state, "founding_grants", {})
            return _register(current(), request, grants)

    def envelope(body: bytes) -> Any:
        message = _parse(SignedEnvelope, body)
        return jsonable_encoder(current().submit(message))

    def inbox(body: bytes) -> Any:
        return _inbox(current(), _parse(InboxRequest, body))

    route("/api/protocol/register", register)
    route("/api/protocol/envelope", envelope)
    route("/api/protocol/inbox", inbox)
