"""Where submitted code physically runs. A backend takes a job and returns raw replies.

The default starts `sandbox_child.py` as a local process behind the operating system's
sandbox. That OS layer is the real boundary; the AST check in sandbox.py is defence in
depth. Judging the replies stays in sandbox.py, so no backend can grade itself.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from src.core.config import (
    KEY_FOLDER,
    SANDBOX_ALLOWED_IMPORTS,
    SANDBOX_MAX_OUTPUT_BYTES,
    SANDBOX_MEMORY_BYTES,
    SANDBOX_POLL_SECONDS,
    SANDBOX_WALL_SECONDS,
)
from src.core.exceptions import SandboxError
from src.core.interfaces import AbortCheck

CHILD_PATH = Path(__file__).with_name("sandbox_child.py")
BACKEND_VARIABLE = "VERIMESH_SANDBOX_BACKEND"
REQUIRE_OS_VARIABLE = "VERIMESH_REQUIRE_OS_SANDBOX"
ALLOW_UNSANDBOXED_VARIABLE = "VERIMESH_ALLOW_UNSANDBOXED"
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
# No reads inside any key folder, wherever the database happens to be.
SANDBOX_PROFILE = (
    "(version 1)(allow default)(deny network*)(deny file-write*)"
    "(deny signal)(allow signal (target self))(allow signal (target children))"
    f'(deny file-read* (regex #"/{re.escape(KEY_FOLDER)}/"))'
)
# A fixed seed so a replay orders sets and hashes strings like the original audit did.
CHILD_ENVIRONMENT = {"PYTHONHASHSEED": "0"}
# `-I` would ignore the seed. Its other parts are `-P -s` plus ignoring the environment,
# which holds only what is listed above.
CHILD_FLAGS = ["-P", "-s", "-S", "-B"]
MEMORY_ERROR = "memory limit exceeded"


@dataclass(frozen=True)
class RawReply:
    messages: list[dict[str, Any]]  # the first one carries the child's own "layers"
    failure: str  # why any missing test is missing


class SandboxBackend(Protocol):
    name: str

    def available(self) -> bool: ...

    def run(self, job: dict[str, Any], abort_check: AbortCheck | None = None) -> RawReply: ...

    def isolation_layers(self) -> list[str]:
        """What the host side enforces, on top of the layers the child reports."""
        ...


@lru_cache(maxsize=1)
def _sandbox_exec_works() -> bool:
    """False off macOS, and inside an outer sandbox that forbids nesting."""
    if not os.path.exists(SANDBOX_EXEC):
        return False
    probe = [SANDBOX_EXEC, "-p", SANDBOX_PROFILE, "/usr/bin/true"]
    return subprocess.run(probe, capture_output=True, check=False).returncode == 0


def _quoted(path: str | Path) -> str:
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _private_profile() -> str:
    """SANDBOX_PROFILE that also hides the home and project folders from the child.

    Later rules win, so what Python needs to start is allowed back after the denial. Only
    metadata stays visible everywhere, because path resolution needs it.
    """
    hidden = {os.path.realpath(Path.home()), os.path.realpath(CHILD_PATH.parents[2])}
    prefixes = {os.path.realpath(sys.base_prefix), os.path.realpath(sys.base_exec_prefix)}
    files = {os.path.realpath(sys.executable), os.path.realpath(CHILD_PATH)}
    denied = " ".join(f"(subpath {_quoted(path)})" for path in sorted(hidden))
    allowed = [f"(subpath {_quoted(path)})" for path in sorted(prefixes)]
    allowed += [f"(literal {_quoted(path)})" for path in sorted(files)]
    return (
        f"{SANDBOX_PROFILE}(deny file-read* {denied})(allow file-read* {' '.join(allowed)})"
        "(allow file-read-metadata)"
        # Repeated last: a key folder stays closed even inside an allowed prefix.
        f'(deny file-read* (regex #"/{re.escape(KEY_FOLDER)}/"))'
    )


def _private_command(profile: str) -> list[str]:
    # The real interpreter, so nothing from the virtual environment has to be readable.
    interpreter = os.path.realpath(sys.executable)
    return [SANDBOX_EXEC, "-p", profile, interpreter, *CHILD_FLAGS, os.path.realpath(CHILD_PATH)]


@lru_cache(maxsize=1)
def _private_profile_works() -> bool:
    """Starts the real child once, with every allowed import and no tests."""
    job = {
        "args": [],
        "cpu_seconds": 2,
        "memory_bytes": SANDBOX_MEMORY_BYTES,
        "allowed_members": {name: [] for name in SANDBOX_ALLOWED_IMPORTS},
        "forbidden_names": [],
    }
    probe = subprocess.run(
        _private_command(_private_profile()),
        input=json.dumps(job).encode(),
        capture_output=True,
        check=False,
        env=CHILD_ENVIRONMENT,
    )
    return probe.returncode == 0 and b'"layers"' in probe.stdout


@lru_cache(maxsize=1)
def _bwrap_prefix() -> tuple[str, ...] | None:
    """A bubblewrap command line with no network and no project folder, if it works here.

    Only system directories, the interpreter and the child script are visible, read-only.
    """
    bwrap = shutil.which("bwrap") if sys.platform.startswith("linux") else None
    if bwrap is None:
        return None
    command = [bwrap, "--unshare-all", "--die-with-parent", "--clearenv"]
    for name, value in CHILD_ENVIRONMENT.items():
        command += ["--setenv", name, value]
    for path in ("/usr", "/lib", "/lib64", "/bin", "/etc/ld.so.cache", sys.base_prefix):
        command += ["--ro-bind-try", path, path]
    command += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    command += ["--ro-bind", str(CHILD_PATH), str(CHILD_PATH), "--chdir", "/tmp"]
    probe = [*command, os.path.realpath(sys.executable), "-S", "-c", "pass"]
    worked = subprocess.run(probe, capture_output=True, check=False).returncode == 0
    return tuple(command) if worked else None


@lru_cache(maxsize=1)
def _libproc() -> ctypes.CDLL | None:
    """macOS process accounting, used to poll memory without starting processes."""
    if sys.platform != "darwin":
        return None
    try:
        return ctypes.CDLL("/usr/lib/libproc.dylib")
    except OSError:
        return None


def _tree_memory(pid: int) -> int:
    """Physical footprint of a process and all its descendants, in bytes."""
    library = _libproc()
    if library is None:
        return 0
    # struct rusage_info_v0: a 16-byte uuid, then uint64 fields; the 8th is phys_footprint.
    usage = (ctypes.c_uint64 * 32)()
    total = usage[9] if library.proc_pid_rusage(pid, 0, ctypes.byref(usage)) == 0 else 0
    children = (ctypes.c_int * 64)()
    count = library.proc_listchildpids(pid, children, ctypes.sizeof(children))
    return total + sum(_tree_memory(child) for child in children[: max(count, 0)] if child > 0)


class SubprocessBackend:
    """A local child process. Uses sandbox-exec on macOS or bwrap on Linux when it works."""

    name = "subprocess"

    def available(self) -> bool:
        return True

    def isolation_layers(self) -> list[str]:
        layers = ["isolated_interpreter", "empty_environment", "temp_cwd", "fixed_hash_seed"]
        layers += ["process_group", "wall_timeout", "output_cap"]
        if _libproc() is not None:
            layers.append("memory_polled")  # sampled every poll, so a spike can overshoot
        if _sandbox_exec_works():
            layers.append("macos_sandbox_exec")
            private = _private_profile_works()
            layers.append(f"home_and_project_{'unreadable' if private else 'readable'}")
        elif _bwrap_prefix():
            layers.append("linux_bwrap")
        else:
            layers.append("no_os_isolation")
        return layers

    def _command(self) -> list[str]:
        command = [sys.executable, *CHILD_FLAGS, str(CHILD_PATH)]
        if _sandbox_exec_works():
            if _private_profile_works():
                return _private_command(_private_profile())
            return [SANDBOX_EXEC, "-p", SANDBOX_PROFILE, *command]
        bwrap = _bwrap_prefix()
        if bwrap:
            return [*bwrap, os.path.realpath(sys.executable), *command[1:]]
        # Only code shipped in this repo gets this far without an OS sandbox, so the demo
        # still works on any laptop: the protocol routes refuse outside agents (see
        # `accepts_outside_code`). VERIMESH_REQUIRE_OS_SANDBOX=1 refuses this too.
        if os.environ.get(REQUIRE_OS_VARIABLE) == "1":
            raise SandboxError(f"{REQUIRE_OS_VARIABLE}=1 but no OS sandbox works on this host")
        return command

    def run(self, job: dict[str, Any], abort_check: AbortCheck | None = None) -> RawReply:
        command = self._command()
        with tempfile.TemporaryDirectory() as workdir, tempfile.TemporaryFile() as stdin:
            stdin.write(json.dumps(job).encode())
            stdin.seek(0)
            process = subprocess.Popen(
                command,
                stdin=stdin,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=workdir,
                env=CHILD_ENVIRONMENT,
                start_new_session=True,
            )
            try:
                stdout, stderr, stopped = _collect(process, job["memory_bytes"], abort_check)
            finally:
                _kill_group(process)
        messages = []
        for line in stdout.split(b"\n")[:-1]:  # the last piece is empty or half-written
            try:
                messages.append(json.loads(line))
            except ValueError as error:
                raise SandboxError("sandbox child sent an unreadable message") from error
        return RawReply(messages, stopped or _describe_exit(process.returncode, stderr))


def accepts_outside_code() -> bool:
    """Code from agents we did not ship needs an OS sandbox, or an operator who opts out."""
    return (
        _sandbox_exec_works()
        or _bwrap_prefix() is not None
        or os.environ.get(ALLOW_UNSANDBOXED_VARIABLE) == "1"
    )


class UnimplementedIsolateBackend:
    """A reserved slot for a Wasm or microVM runner. Nothing here runs any code.

    To implement one: execute `job["code"]` for each entry of `job["args"]` inside the
    isolate and return the same messages as sandbox_child.py (`{"layers": [...]}`, then
    one `{"index", "value", "mutated"}` or `{"index", "error"}` per test).
    """

    name = "wasm"

    def available(self) -> bool:
        return False

    def isolation_layers(self) -> list[str]:
        return []

    def run(self, job: dict[str, Any], abort_check: AbortCheck | None = None) -> RawReply:
        raise SandboxError("the wasm/microVM backend is not implemented")


BACKENDS: dict[str, SandboxBackend] = {}


def register_backend(backend: SandboxBackend) -> None:
    BACKENDS[backend.name] = backend


register_backend(SubprocessBackend())
register_backend(UnimplementedIsolateBackend())


def get_backend() -> SandboxBackend:
    """The backend named by VERIMESH_SANDBOX_BACKEND. Never falls back to another one."""
    name = os.environ.get(BACKEND_VARIABLE) or SubprocessBackend.name
    backend = BACKENDS.get(name)
    if backend is None:
        raise SandboxError(f"unknown sandbox backend '{name}'; known: {', '.join(BACKENDS)}")
    if not backend.available():
        raise SandboxError(f"sandbox backend '{name}' is not available")
    return backend


def _collect(
    process: subprocess.Popen[bytes], memory_bytes: int, abort_check: AbortCheck | None
) -> tuple[bytes, bytes, str]:
    """Drain both pipes while watching the clock, output size, memory and `abort_check`."""
    assert process.stdout and process.stderr
    buffers = {process.stdout.fileno(): bytearray(), process.stderr.fileno(): bytearray()}
    deadline = time.monotonic() + SANDBOX_WALL_SECONDS
    stopped = ""
    with selectors.DefaultSelector() as selector:
        for fd in buffers:
            selector.register(fd, selectors.EVENT_READ)
        while selector.get_map() and not stopped:
            if abort_check:
                abort_check()
            if time.monotonic() > deadline:
                stopped = "timeout: exceeded the wall-clock limit"
            if _tree_memory(process.pid) > memory_bytes:
                stopped = MEMORY_ERROR
            for key, _ in selector.select(SANDBOX_POLL_SECONDS):
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    selector.unregister(key.fd)
                buffers[key.fd] += chunk
            if sum(map(len, buffers.values())) > SANDBOX_MAX_OUTPUT_BYTES:
                stopped = "output limit exceeded"
    stdout, stderr = buffers.values()
    return bytes(stdout), bytes(stderr), stopped


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is None:
        try:
            # Give a finished child a moment to exit, so its return code stays truthful.
            process.wait(timeout=SANDBOX_POLL_SECONDS)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
    process.wait()
    for pipe in (process.stdout, process.stderr):
        if pipe:
            pipe.close()


def _describe_exit(returncode: int, stderr: bytes) -> str:
    if returncode == -signal.SIGXCPU:
        return "timeout: exceeded the CPU limit"
    detail = stderr.decode(errors="replace").strip()[-300:]
    return f"process stopped early (exit status {returncode}) {detail}".strip()
