"""The server as its own process, with the operator's founding grants.

A grant gives one public key starting reputation when it first registers. It exists only
as a start option here: no request can create or change one.
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
from pathlib import Path

import uvicorn

from src.api.server import create_app
from src.core import config
from src.core.models import LedgerKind


def parse_grant(text: str) -> tuple[str, float]:
    public_key, _, score = text.partition("=")
    reputation = float(score)
    if len(bytes.fromhex(public_key)) != 32 or not 0 <= reputation <= config.REPUTATION_MAX:
        raise argparse.ArgumentTypeError("expected <64 hex public key>=<reputation 0..100>")
    return public_key, reputation


def _stop_with_parent(server: uvicorn.Server) -> None:
    # stdin closes when the parent goes away, however it died: no orphan server.
    while sys.stdin.buffer.read(1024):
        pass
    server.should_exit = True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--founder", type=parse_grant, action="append", default=[])
    parser.add_argument("--exit-with-parent", action="store_true")
    options = parser.parse_args()

    app = create_app(options.db)
    app.state.founding_grants = dict(options.founder)
    with app.state.runtime.use() as net:
        for public_key, reputation in options.founder:
            net.ledger.append(
                LedgerKind.WORKFLOW,
                "network",
                "network",
                {
                    "event": "founding_grant_declared",
                    "public_key": public_key,
                    "reputation": reputation,
                },
            )
            print(f"OPERATOR GRANT: reputation {reputation:g} for key {public_key[:16]}...")
        print(f"NETWORK_KEY {net.network_public_key}")
    print(f"pid {os.getpid()} listening on {config.HOST}:{options.port}", flush=True)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=config.HOST,
            port=options.port,
            log_level="warning",
            timeout_graceful_shutdown=2,
        )
    )
    if options.exit_with_parent:
        threading.Thread(target=_stop_with_parent, args=(server,), daemon=True).start()
    server.run()


if __name__ == "__main__":
    main()
