"""Shared server state: the live network, the run lock, and safe reset."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from src.network.bootstrap import create_network
from src.network.network import VeriMeshNetwork


class BusyError(Exception):
    """Another scenario is running. Only one may run at a time."""


class Runtime:
    """Owns the network instance so `/api/reset` can swap it under readers safely.

    `use()` guards short operations (reads and human controls). `run()` guards a
    scenario and does not hold `use()`, so the kill switch stays reachable.
    """

    def __init__(
        self, db_path: str | Path, key_dir: str | Path | None, canary_rate: float = 0.0
    ) -> None:
        self._db_path = db_path
        self._key_dir = key_dir
        self._canary_rate = canary_rate
        self._access = threading.RLock()
        self._run_lock = threading.Lock()
        self._network = self._open(reset=False)
        self.generation = uuid.uuid4().hex[:8]  # changes whenever the ledger restarts
        self.running: str | None = None
        self.closing = False

    def _open(self, *, reset: bool) -> VeriMeshNetwork:
        network = create_network(self._db_path, key_dir=self._key_dir, reset=reset)
        # A server that died mid-task left stakes locked, and nobody can finish that work.
        network.orchestrator.halt_open("left unfinished by an earlier server")
        network.integrity.canary_rate = self._canary_rate
        return network

    @contextmanager
    def use(self) -> Iterator[VeriMeshNetwork]:
        with self._access:
            yield self._network

    @contextmanager
    def run(self, label: str) -> Iterator[VeriMeshNetwork]:
        if not self._run_lock.acquire(blocking=False):
            raise BusyError(
                f"'{self.running}' is still running. Wait for it to finish, "
                "or use the kill switch to halt it."
            )
        self.running = label
        try:
            yield self._network
        finally:
            self.running = None
            self._run_lock.release()

    def reset(self) -> None:
        with self.run("reset"), self._access:
            self._network.close()
            self._network = self._open(reset=True)
            self.generation = uuid.uuid4().hex[:8]

    def close(self) -> None:
        self.closing = True
        with self._access:
            self._network.close()
