"""Four real processes: a server and three agents that only talk signed HTTP to it.

This file plays the operator. It starts the children, hands the agents' public keys to the
server as founding grants, relays their output, and cleans up after itself.
"""

from __future__ import annotations

import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
from rich.console import Console

from src.agents.topics import TOPICS
from src.core import config

TIMEOUT_SECONDS = 60.0
STOP_GRACE_SECONDS = 4.0
# The architect and auditor need standing (60+). The author gets no grant at all.
GRANTS = {"architect": 75.0, "auditor": 90.0}
ROLES = ("architect", "author", "auditor")


class DemoFailed(Exception):
    pass


class _Child:
    def __init__(self, name: str, arguments: list[str], lines: queue.Queue) -> None:
        self.name = name
        self.process = subprocess.Popen(
            [sys.executable, "-u", "-m", *arguments],
            cwd=config.ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.reader = threading.Thread(target=self._read, args=(lines,), daemon=True)
        self.reader.start()

    def _read(self, lines: queue.Queue) -> None:
        assert self.process.stdout
        for line in self.process.stdout:
            lines.put((self, line.rstrip("\n")))

    def tell(self, text: str) -> None:
        assert self.process.stdin
        self.process.stdin.write(text + "\n")
        self.process.stdin.flush()

    def stop(self) -> None:
        if self.process.stdin:
            try:
                self.process.stdin.close()  # the polite signal: each child exits on EOF
            except OSError:
                pass
        try:
            self.process.wait(STOP_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.reader.join(1.0)


class _Stage:
    def __init__(self, console: Console) -> None:
        self.console = console
        self.lines: queue.Queue = queue.Queue()
        self.children: list[_Child] = []
        self.values: dict[tuple[str, str], str] = {}  # (child, "KEY"/"NETWORK_KEY") -> value
        self.deadline = time.monotonic() + TIMEOUT_SECONDS

    def say(self, name: str, pid: int, text: str) -> None:
        self.console.print(f"[{name} pid {pid}] {text}", markup=False, highlight=False)

    def start(self, name: str, *arguments: str) -> _Child:
        child = _Child(name, list(arguments), self.lines)
        self.children.append(child)
        return child

    def pump(self, wait: float = 0.05) -> None:
        """Print what the children said, and remember the values meant for the operator."""
        if time.monotonic() > self.deadline:
            raise DemoFailed(f"not finished after {TIMEOUT_SECONDS:g} seconds")
        try:
            child, line = self.lines.get(timeout=wait)
        except queue.Empty:
            return
        self._show(child, line)

    def _show(self, child: _Child, line: str) -> None:
        word, _, rest = line.partition(" ")
        if word in ("KEY", "NETWORK_KEY"):
            self.values[child.name, word] = rest
            line = f"public key {rest[:16]}... (private key stays in this process)"
            if word == "NETWORK_KEY":
                line = f"network public key {rest[:16]}..."
        self.say(child.name, child.process.pid, line)

    def wait_value(self, child: _Child, word: str) -> str:
        while (child.name, word) not in self.values:
            if child.process.poll() is not None and self.lines.empty():
                raise DemoFailed(f"the {child.name} process exited early")
            self.pump()
        return self.values[child.name, word]

    def close(self) -> None:
        for child in self.children:  # only processes we started
            child.stop()
        while not self.lines.empty():
            self._show(*self.lines.get())


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind((config.HOST, 0))
        return probe.getsockname()[1]


def _wait_until_up(stage: _Stage, server: _Child, http: httpx.Client) -> None:
    while True:
        stage.pump()
        if server.process.poll() is not None:
            raise DemoFailed("the server process exited early")
        try:
            http.get("/api/topics").raise_for_status()
            return
        except httpx.HTTPError:
            pass


def _play(stage: _Stage, topic: str, folder: Path) -> None:
    agents = {
        role: stage.start(role, "src.distributed.agent", role, "--topic", topic) for role in ROLES
    }
    keys = {role: stage.wait_value(child, "KEY") for role, child in agents.items()}
    port = _free_port()
    url = f"http://{config.HOST}:{port}"
    grants = [f"--founder={keys[role]}={score:g}" for role, score in GRANTS.items()]
    server = stage.start(
        "server",
        "src.distributed.server",
        f"--port={port}",
        f"--db={folder / 'demo.db'}",
        "--exit-with-parent",
        *grants,
    )
    network_key = stage.wait_value(server, "NETWORK_KEY")
    with httpx.Client(base_url=url, timeout=10, trust_env=False) as http:
        _wait_until_up(stage, server, http)
        for child in agents.values():
            child.tell(f"GO {url} {network_key}")
        while any(child.process.poll() is None for child in agents.values()):
            if server.process.poll() is not None:
                raise DemoFailed("the server process exited early")
            stage.pump()
        for child in agents.values():
            child.reader.join(1.0)
        while not stage.lines.empty():
            stage.pump()
        failed = [role for role, child in agents.items() if child.process.returncode != 0]
        if failed:
            raise DemoFailed(f"failed: {', '.join(failed)}")
        _summary(stage, http)


def _summary(stage: _Stage, http: httpx.Client) -> None:
    stage.console.print("\nReputation as the server reports it", markup=False)
    for role in ROLES:
        view = http.get(f"/api/agents/remote-{role}").raise_for_status().json()
        start = GRANTS.get(role, config.NEWCOMER_REPUTATION)
        how = "granted" if role in GRANTS else "newcomer"
        stage.console.print(
            f"  {view['card']['agent_id']:<17} {start:g} ({how}) -> {view['reputation']:g}",
            markup=False,
            highlight=False,
        )
    chain = http.get("/api/ledger/verify").raise_for_status().json()
    if not chain["ok"]:
        raise DemoFailed(f"ledger check failed: {chain['reason']}")
    stage.console.print(f"  ledger: {chain['entries']} entries, chain intact", markup=False)


def run(console: Console, topic: str) -> int:
    if topic not in TOPICS:
        console.print(f"Unknown topic. Choose one of: {', '.join(TOPICS)}", markup=False)
        return 2
    started = time.monotonic()
    console.print(
        "Four processes on this machine. Agents reach the server only by signed HTTP.\n",
        markup=False,
    )
    stage = _Stage(console)
    code = 1
    with tempfile.TemporaryDirectory(prefix="verimesh-demo-") as folder:
        try:
            _play(stage, topic, Path(folder))
            code = 0
        except DemoFailed as error:
            console.print(f"demo failed: {error}", markup=False)
        except KeyboardInterrupt:
            console.print("interrupted, stopping the child processes", markup=False)
            code = 130
        finally:  # before the folder goes, so nothing is still writing into it
            stage.close()
    console.print(f"finished in {time.monotonic() - started:.1f}s (exit {code})", markup=False)
    return code
