"""The red-team arena."""

from __future__ import annotations

from fastapi import FastAPI
from pydantic import Field

from src.api.runtime import Runtime
from src.arena import live, monte_carlo
from src.core.models import ArenaLiveReport, ArenaParams, MonteCarloReport


class MonteCarloRequest(ArenaParams):
    trials: int = Field(default=600, ge=10, le=2000)
    seed: int = Field(default=1, ge=0, le=2**32 - 1)


def install(app: FastAPI, runtime: Runtime) -> None:
    """Add this module's routes."""

    # Plain `def`: worker threads keep the event loop and the kill switch free.
    @app.post("/api/arena/live")
    def arena_live(body: ArenaParams) -> ArenaLiveReport:
        with runtime.run("arena") as net:
            return live.run_live(net, body)

    @app.post("/api/arena/monte-carlo")
    def arena_monte_carlo(body: MonteCarloRequest) -> MonteCarloReport:
        params = ArenaParams(**body.model_dump(exclude={"trials", "seed"}))
        return monte_carlo.simulate(params, body.trials, body.seed)
