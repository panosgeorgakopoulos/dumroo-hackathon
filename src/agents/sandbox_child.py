"""Executes submitted code. Runs as its own process, started by sandbox.py.

Standalone on purpose: `python -I -S` cannot import the project. It reads one JSON
request on stdin and writes one JSON line per message on stdout.
"""

from __future__ import annotations

import builtins
import json
import os
import resource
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
    layers += _limit("nproc", 0, 0)
    layers += _limit("nofile", 64, 64)
    if _limit("as", memory_bytes, memory_bytes):  # refused on macOS
        layers.append("rlimit_memory")
    return layers


def _restricted_builtins(request: dict[str, Any]) -> dict[str, Any]:
    allowed = set(request["allowed_imports"])

    def guarded_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name not in allowed:
            raise ImportError(f"import of '{name}' is not allowed")
        return builtins.__import__(name, *args, **kwargs)

    safe = {
        name: value
        for name, value in vars(builtins).items()
        if name not in request["forbidden_names"]
    }
    safe["__import__"] = guarded_import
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


def main() -> None:
    request = json.load(sys.stdin)
    sys.stdout = sys.stderr = _Discard()
    layers = _apply_limits(request["cpu_seconds"], request["memory_bytes"])
    _send({"layers": [*layers, "restricted_builtins"]})
    safe = _restricted_builtins(request)
    for index, args in enumerate(request["args"]):
        try:
            code = compile(request["code"], "submission", "exec")
            outcome = _run_one(code, request["function_name"], args, safe)
            _send({"index": index, **outcome})
        except BaseException as error:  # whatever the code raises is its own failure
            _send({"index": index, "error": f"{type(error).__name__}: {str(error)[:200]}"})


if __name__ == "__main__":
    main()
