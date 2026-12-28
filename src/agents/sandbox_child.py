"""Executes submitted code. Runs as its own process, started by sandbox.py.

Standalone on purpose: `python -I -S` cannot import the project. It reads one JSON
request on stdin and writes one JSON line per message on stdout.
"""

from __future__ import annotations

import builtins
import dataclasses
import json
import keyword
import os
import resource
import signal
import sys
import types
from typing import Any


class _Discard:
    """Swallows `print`, so submitted code cannot write into the result channel."""

    def write(self, text: str) -> int:
        return len(text)

    def flush(self) -> None:
        pass


def _send(message: dict[str, Any]) -> None:
    data = (json.dumps(message, allow_nan=False) + "\n").encode()
    while data:
        data = data[os.write(1, data) :]


def _limit(name: str, soft: int, hard: int) -> list[str]:
    """Apply one rlimit and report it only if the kernel accepted it."""
    try:
        resource.setrlimit(getattr(resource, f"RLIMIT_{name.upper()}"), (soft, hard))
    except (ValueError, OSError, AttributeError):
        return []
    return [f"rlimit_{name}"]


def _apply_limits(cpu_seconds: int, memory_bytes: int) -> list[str]:
    layers = _limit("cpu", cpu_seconds, cpu_seconds + 1)
    layers += _limit("fsize", 0, 0)
    layers += _limit("nofile", 64, 64)
    if _limit("as", memory_bytes, memory_bytes):  # refused on macOS
        layers.append("rlimit_memory")
    return layers


def _annotations(cls: Any) -> dict[str, Any]:
    """Read annotations the way `dataclass` itself does on this Python version."""
    if sys.version_info >= (3, 14):
        import annotationlib

        return annotationlib.get_annotations(cls, format=annotationlib.Format.FORWARDREF)
    return cls.__dict__.get("__annotations__", {})


def _checked_dataclass(cls: Any = None, /, **options: Any) -> Any:
    """`dataclasses.dataclass` writes field names into source code, so check them first."""
    if cls is None:
        return lambda decorated: _checked_dataclass(decorated, **options)
    for name in _annotations(cls):
        plain = type(name) is str and name.isidentifier() and not keyword.iskeyword(name)
        if not plain or name.startswith("__"):
            raise TypeError(f"field name is not a plain identifier: {str(name)[:60]!r}")
    return dataclasses.dataclass(cls, **options)


def _stable_hash(value: Any) -> int:
    """`hash` for values. Identity hashes are memory addresses and would not replay."""
    if builtins.type(value).__hash__ is object.__hash__ and value is not None:
        raise TypeError("hash of an object identity is not reproducible")
    return builtins.hash(value)


def _restricted_builtins(request: dict[str, Any]) -> dict[str, Any]:
    allowed: dict[str, list[str]] = request["allowed_members"]

    def guarded_import(
        name: str, globals: Any = None, locals: Any = None, fromlist: Any = (), level: int = 0
    ) -> Any:
        if name not in allowed or level:
            raise ImportError(f"import of '{name}' is not allowed")
        # A copy holding only the allowed members: `dataclasses.sys` does not exist here.
        real, view = builtins.__import__(name), types.ModuleType(name)
        for member in allowed[name]:
            if hasattr(real, member):
                view.__dict__[member] = getattr(real, member)
        if name == "dataclasses":
            view.__dict__["dataclass"] = _checked_dataclass
        return view

    safe = {
        name: value
        for name, value in vars(builtins).items()
        if name not in request["forbidden_names"]
    }
    safe["__import__"] = guarded_import
    safe["hash"] = _stable_hash
    return safe


def _plain(value: Any) -> Any:
    """Only exact built-in JSON types may leave: no subclasses with their own rules."""
    if type(value) in (type(None), bool, int, float, str):
        return value
    if type(value) in (list, tuple):
        return [_plain(item) for item in value]
    if type(value) is dict and all(type(key) is str for key in value):
        return {key: _plain(item) for key, item in value.items()}
    raise TypeError(f"result is not JSON-safe: {type(value).__name__}")


def _run_one(
    code: types.CodeType, function_name: str, args: list[Any], safe: dict[str, Any]
) -> dict[str, Any]:
    # A fresh module per test: no state leaks between tests, so a replay of one
    # test behaves exactly like the original run.
    module = types.ModuleType("submission")
    module.__dict__["__builtins__"] = dict(safe)
    sys.modules["submission"] = module  # dataclasses looks the module up
    exec(code, module.__dict__)
    before = json.dumps(args)
    value = _plain(module.__dict__[function_name](*args))
    try:
        mutated = json.dumps(args) != before
    except (TypeError, ValueError):
        mutated = True
    return {"value": value, "mutated": mutated}


def _test_process(
    write_end: int, request: dict[str, Any], args: list[Any], safe: dict[str, Any]
) -> None:
    """The forked process for one test. Never returns."""
    status = 1
    try:
        os.dup2(write_end, 1)  # its own channel: it cannot forge another test's result
        os.close(write_end)
        _limit("nproc", 0, 0)
        try:
            code = compile(request["code"], "submission", "exec")
            outcome = _run_one(code, request["function_name"], args, safe)
            _send(outcome)
        except BaseException as error:  # whatever the code raises is its own failure
            _send({"error": f"{type(error).__name__}: {str(error)[:200]}"})
        status = 0
    finally:
        os._exit(status)


def _run_forked(
    request: dict[str, Any], args: list[Any], safe: dict[str, Any]
) -> tuple[dict[str, Any], float]:
    """One test in a copy of this untouched process: nothing it changes outlives it."""
    read_end, write_end = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(read_end)
        _test_process(write_end, request, args, safe)
    os.close(write_end)
    data = bytearray()
    while len(data) <= request["output_bytes"] and (chunk := os.read(read_end, 65536)):
        data += chunk
    os.close(read_end)
    too_long = len(data) > request["output_bytes"]
    if too_long:
        os.kill(pid, signal.SIGKILL)
    _, status, usage = os.wait4(pid, 0)
    spent = usage.ru_utime + usage.ru_stime
    # The host polls memory, which a quick spike can slip past. The kernel's peak cannot.
    peak = usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)
    exit_code = os.waitstatus_to_exitcode(status)
    if peak > request["memory_bytes"]:
        return {"error": "memory limit exceeded"}, spent
    if too_long:
        return {"error": "output limit exceeded"}, spent
    if exit_code == -signal.SIGXCPU:
        return {"error": "timeout: exceeded the CPU limit"}, spent
    if exit_code or not data.endswith(b"\n"):
        return {"error": f"process stopped early (exit status {exit_code})"}, spent
    try:
        return json.loads(data), spent
    except ValueError:
        return {"error": "the test process sent an unreadable message"}, spent


def main() -> None:
    request = json.load(sys.stdin)
    sys.stdout = sys.stderr = _Discard()
    layers = _apply_limits(request["cpu_seconds"], request["memory_bytes"])
    layers += ["rlimit_nproc", "fork_per_test", "memory_peak_check", "restricted_builtins"]
    _send({"layers": layers})
    safe = _restricted_builtins(request)
    for name in request["allowed_members"]:
        __import__(name)  # loaded once here, so every fork starts with them
    budget = float(request["cpu_seconds"])  # shared by all tests, as one process had
    for index, args in enumerate(request["args"]):
        outcome, spent = _run_forked(request, args, safe)
        budget -= spent
        _send({**outcome, "index": index})
        if budget <= 0 or outcome.get("error") == "timeout: exceeded the CPU limit":
            for skipped in range(index + 1, len(request["args"])):
                _send({"index": skipped, "error": "timeout: exceeded the CPU limit"})
            break


if __name__ == "__main__":
    main()
