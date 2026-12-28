"""Mission Control HTTP API and static UI. Routes are listed in ARCHITECTURE.md."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from pathlib import Path
from types import FrameType

from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from src.agents.topics import TOPICS
from src.api import arena, proofs, protocol
from src.api.events import ledger_stream
from src.api.runtime import BusyError, Runtime
from src.api.security import install_security
from src.attacks import ATTACKS
from src.core import config, exceptions
from src.core.models import (
    AgentView,
    AttackReport,
    LedgerEntry,
    LedgerKind,
    LedgerVerification,
    NetworkSnapshot,
    ScopeOverride,
    WorkflowResult,
)
from src.network.network import VeriMeshNetwork

WEB_DIR = Path(__file__).resolve().parents[1] / "web"
MAX_PACE_SECONDS = 5.0
MAX_SEQ = 2**63 - 1  # SQLite's largest integer

ERROR_STATUS: dict[type[exceptions.VeriMeshError], int] = {
    exceptions.UnknownAgentError: 404,
    exceptions.ScopeViolationError: 403,
    exceptions.RateLimitError: 429,
    exceptions.SignatureError: 400,
    exceptions.KillSwitchActiveError: 409,
    exceptions.LeaseRevokedError: 409,
    exceptions.ReplayAttackError: 409,
    exceptions.RegistrationError: 409,
    exceptions.ContractStateError: 409,
    exceptions.NoEligibleAgentError: 409,
    exceptions.SandboxError: 503,
}


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class KillSwitchRequest(Body):
    active: bool
    reason: str = Field(default="Operator pressed the kill switch", max_length=200)


class QuarantineRequest(Body):
    quarantined: bool
    reason: str = Field(default="Operator decision", max_length=200)


class ScopeRequest(ScopeOverride):
    clear: bool = False


class TeamworkRequest(Body):
    topic: str
    pace_seconds: float = Field(default=0.0, ge=0.0, le=MAX_PACE_SECONDS)


class StateResponse(NetworkSnapshot):
    running: str | None


class NotFoundError(Exception):
    def __init__(self, code: str, name: str, choices: Iterable[str]) -> None:
        super().__init__(f"'{name}' does not exist. Choose one of: {', '.join(choices)}.")
        self.code = code


def _printable(text: object) -> str:
    """Callers can send lone surrogates, which JSON accepts and UTF-8 cannot encode."""
    return str(text).encode("utf-8", "replace").decode()


def _error(status: int, code: str, message: str, **extra: object) -> JSONResponse:
    body = {"error": code, "message": _printable(message), **extra}
    return JSONResponse(body, status_code=status)


def _install_errors(app: FastAPI) -> None:
    @app.exception_handler(exceptions.VeriMeshError)
    def domain_error(_: Request, exc: exceptions.VeriMeshError) -> JSONResponse:
        return _error(ERROR_STATUS.get(type(exc), 400), exc.code, str(exc))

    @app.exception_handler(RequestValidationError)
    def invalid(_: Request, exc: RequestValidationError) -> JSONResponse:
        # The rejected input is not echoed: values such as NaN have no JSON form.
        detail = [
            {"loc": [_printable(part) for part in item["loc"]], "msg": _printable(item["msg"]),
             "type": item["type"]}
            for item in exc.errors()
        ]  # fmt: skip
        said = "; ".join(f"{'.'.join(item['loc'])}: {item['msg']}" for item in detail)
        return _error(422, "invalid_request", said, detail=detail)

    @app.exception_handler(NotFoundError)
    def not_found(_: Request, exc: NotFoundError) -> JSONResponse:
        return _error(404, exc.code, str(exc))

    @app.exception_handler(BusyError)
    def busy(_: Request, exc: BusyError) -> JSONResponse:
        return _error(409, "run_in_progress", str(exc))


def _state(runtime: Runtime) -> StateResponse:
    with runtime.use() as net:
        snapshot = net.snapshot()
    return StateResponse(**dict(snapshot), running=runtime.running)


def _agent_view(net: VeriMeshNetwork, agent_id: str) -> AgentView:
    for view in net.snapshot().agents:
        if view.card.agent_id == agent_id:
            return view
    raise exceptions.UnknownAgentError(f"No agent called '{agent_id}'.")


def _require_agent(net: VeriMeshNetwork, agent_id: str) -> None:
    if not net.is_registered(agent_id):
        raise exceptions.UnknownAgentError(f"No agent called '{agent_id}'.")


def _read_routes(app: FastAPI, runtime: Runtime) -> None:
    @app.get("/api/state")
    def state() -> StateResponse:
        return _state(runtime)

    @app.get("/api/topics")
    def topics() -> list[str]:
        return list(TOPICS)

    @app.get("/api/agents")
    def agents() -> list[AgentView]:
        return _state(runtime).agents

    @app.get("/api/agents/{agent_id}")
    def agent(agent_id: str) -> AgentView:
        with runtime.use() as net:
            return _agent_view(net, agent_id)

    @app.get("/api/ledger")
    def ledger(
        after_seq: int = Query(default=0, ge=0, le=MAX_SEQ),
        limit: int = Query(default=500, ge=1, le=5000),
        kind: list[LedgerKind] | None = Query(default=None),
    ) -> list[LedgerEntry]:
        with runtime.use() as net:
            return net.ledger.entries(after_seq=after_seq, limit=limit, kinds=kind)

    @app.get("/api/ledger/verify")
    def verify() -> LedgerVerification:
        with runtime.use() as net:
            return net.ledger.verify_chain_integrity()

    @app.get("/api/events")
    def events(
        request: Request,
        after_seq: int = Query(default=0, ge=0, le=MAX_SEQ),
        max_events: int | None = Query(default=None, ge=1),
    ) -> StreamingResponse:
        stream = ledger_stream(runtime, request, after_seq, max_events)
        return StreamingResponse(stream, media_type="text/event-stream")


def _control_routes(app: FastAPI, runtime: Runtime) -> None:
    @app.post("/api/control/kill-switch")
    def kill_switch(body: KillSwitchRequest) -> StateResponse:
        with runtime.use() as net:
            if body.active:
                net.engage_kill_switch(body.reason)
            else:
                net.release_kill_switch()
        return _state(runtime)

    @app.post("/api/control/agents/{agent_id}/quarantine")
    def quarantine(agent_id: str, body: QuarantineRequest) -> AgentView:
        with runtime.use() as net:
            _require_agent(net, agent_id)
            if body.quarantined:
                net.control.quarantine(agent_id, body.reason)
            else:
                net.control.restore(agent_id)
            return _agent_view(net, agent_id)

    @app.post("/api/control/agents/{agent_id}/scope")
    def scope(agent_id: str, body: ScopeRequest) -> AgentView:
        with runtime.use() as net:
            _require_agent(net, agent_id)
            if body.clear:
                net.control.clear_scope_override(agent_id)
            else:
                override = ScopeOverride(**body.model_dump(exclude={"clear"}))
                net.control.tighten_scope(agent_id, override)
            return _agent_view(net, agent_id)


def _run_routes(app: FastAPI, runtime: Runtime) -> None:
    # Plain `def` on purpose: FastAPI runs these in worker threads, so the kill
    # switch and every read stay reachable while a scenario is running.
    @app.post("/api/run/teamwork")
    def teamwork(body: TeamworkRequest) -> WorkflowResult:
        if body.topic not in TOPICS:
            raise NotFoundError("unknown_topic", body.topic, TOPICS)
        with runtime.run("teamwork") as net:
            return net.run_teamwork(body.topic, pace_seconds=body.pace_seconds)

    @app.post("/api/run/attack/{name}")
    def attack(name: str) -> AttackReport:
        if name not in ATTACKS:
            raise NotFoundError("unknown_attack", name, ATTACKS)
        with runtime.run(f"attack: {name}") as net:
            return ATTACKS[name](net)

    @app.post("/api/reset")
    def reset() -> StateResponse:
        runtime.reset()
        return _state(runtime)


def create_app(
    db_path: str | Path = config.DEFAULT_DB_PATH,
    key_dir: str | Path | None = None,
    canary_rate: float = 0.0,
) -> FastAPI:
    runtime = Runtime(db_path, key_dir, canary_rate)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        runtime.close()

    app = FastAPI(title="VeriMesh Mission Control", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.runtime = runtime
    install_security(app)
    _install_errors(app)
    _read_routes(app, runtime)
    _control_routes(app, runtime)
    _run_routes(app, runtime)
    for extension in (proofs, protocol, arena):
        extension.install(app, runtime)
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


def serve(db_path: str | Path, port: int = config.PORT) -> None:
    """Run on localhost only by default (or 0.0.0.0 when VERIMESH_PUBLIC=1)."""
    import os
    import uvicorn

    app = create_app(db_path, canary_rate=config.CANARY_RATE)

    class Server(uvicorn.Server):
        def handle_exit(self, sig: int, frame: FrameType | None) -> None:
            app.state.runtime.closing = True
            super().handle_exit(sig, frame)

    public = os.environ.get("VERIMESH_PUBLIC", "").lower() in {"1", "true", "yes"}
    host = os.environ.get("HOST", "0.0.0.0" if public else config.HOST)
    resolved_port = int(os.environ.get("PORT", str(port)))
    settings = uvicorn.Config(app, host=host, port=resolved_port, timeout_graceful_shutdown=5)
    Server(settings).run()
