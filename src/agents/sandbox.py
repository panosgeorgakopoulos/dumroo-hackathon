"""Runs untrusted lesson code: an AST allowlist first, then a locked-down child process.

The child never receives expected values. It only returns what the code produced,
and the comparison happens here.
"""

from __future__ import annotations

import ast
import json
import math
import os
import re
import selectors
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from src.core.config import (
    KEY_FOLDER,
    SANDBOX_ALLOWED_IMPORTS,
    SANDBOX_CPU_SECONDS,
    SANDBOX_MAX_OUTPUT_BYTES,
    SANDBOX_MEMORY_BYTES,
    SANDBOX_POLL_SECONDS,
    SANDBOX_WALL_SECONDS,
)
from src.core.exceptions import SandboxError
from src.core.interfaces import AbortCheck
from src.core.models import TestCase, TestResult

CHILD_PATH = Path(__file__).with_name("sandbox_child.py")
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
# No reads inside any key folder, wherever the database happens to be.
SANDBOX_PROFILE = (
    "(version 1)(allow default)(deny network*)(deny file-write*)"
    f'(deny file-read* (regex #"/{re.escape(KEY_FOLDER)}/"))'
)
MAX_CODE_CHARS = 20_000

FORBIDDEN_NAMES = frozenset(
    "eval exec compile open input breakpoint globals locals vars getattr setattr delattr "
    "exit quit help".split()
)
# Attributes that reach interpreter frames, or look up other attributes by string.
FORBIDDEN_ATTRIBUTES = frozenset(
    "gi_frame gi_code gi_yieldfrom cr_frame cr_code ag_frame ag_code f_back f_globals "
    "f_locals f_builtins f_code tb_frame tb_next format format_map mro".split()
)
# Allowed modules re-export others (`dataclasses.sys`), so members are allowlisted too.
ALLOWED_MEMBERS: dict[str, frozenset[str]] = {
    module: frozenset(names.split())
    for module, names in {
        "bisect": "bisect bisect_left bisect_right insort insort_left insort_right",
        "collections": "Counter OrderedDict defaultdict deque namedtuple",
        "dataclasses": "asdict astuple dataclass field replace",
        "functools": "cache cmp_to_key lru_cache partial reduce total_ordering",
        "heapq": "heapify heappop heappush heappushpop heapreplace merge nlargest nsmallest",
        "itertools": "accumulate chain combinations count cycle dropwhile groupby islice "
        "pairwise permutations product repeat starmap takewhile zip_longest",
        "typing": "Any Callable DefaultDict Deque Dict Final Generic Hashable Iterable "
        "Iterator List Literal NamedTuple Optional Sequence Set Tuple TypeVar Union",
    }.items()
}
ALLOWED_MEMBERS["math"] = frozenset(name for name in dir(math) if not name.startswith("_"))
assert set(ALLOWED_MEMBERS) == SANDBOX_ALLOWED_IMPORTS, "every allowed import needs a member list"

# Anything not listed is refused. `match` is left out on purpose: its class patterns
# read attributes named by plain strings, which the checks below cannot see.
ALLOWED_NODES: tuple[type[ast.AST], ...] = (
    ast.Module, ast.FunctionDef, ast.ClassDef, ast.Lambda, ast.arguments, ast.arg,
    ast.keyword, ast.alias, ast.Import, ast.ImportFrom, ast.Return, ast.Delete, ast.Assign,
    ast.AugAssign, ast.AnnAssign, ast.For, ast.While, ast.If, ast.With, ast.withitem,
    ast.Raise, ast.Try, ast.ExceptHandler, ast.Assert, ast.Global, ast.Nonlocal, ast.Expr,
    ast.Pass, ast.Break, ast.Continue, ast.BoolOp, ast.NamedExpr, ast.BinOp, ast.UnaryOp,
    ast.IfExp, ast.Dict, ast.Set, ast.ListComp, ast.SetComp, ast.DictComp,
    ast.GeneratorExp, ast.comprehension, ast.Yield, ast.YieldFrom, ast.Compare, ast.Call,
    ast.FormattedValue, ast.JoinedStr, ast.Constant, ast.Attribute, ast.Subscript,
    ast.Starred, ast.Name, ast.List, ast.Tuple, ast.Slice, ast.expr_context, ast.boolop,
    ast.operator, ast.unaryop, ast.cmpop,
)  # fmt: skip


@dataclass(frozen=True)
class SandboxRun:
    results: list[TestResult]
    isolation_layers: list[str]
    duration_ms: float


def static_safety_check(code: str) -> list[str]:
    """Every rule the code breaks, as readable strings. Empty means it may run."""
    if len(code) > MAX_CODE_CHARS:
        return [f"code is longer than {MAX_CODE_CHARS} characters"]
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as error:
        return [f"syntax error: {error}"]
    nodes = list(ast.walk(tree))
    modules = _imported_module_names(nodes)
    # A module name may only be used as `module.member`, never passed around.
    member_bases = {id(node.value) for node in nodes if isinstance(node, ast.Attribute)}
    violations: list[str] = []
    for node in nodes:
        if not isinstance(node, ALLOWED_NODES):
            violations.append(f"forbidden syntax: {type(node).__name__}")
            continue
        violations += _check_imports(node)
        violations += _check_identifiers(node)
        if isinstance(node, ast.Attribute):
            violations += _check_attribute(node, modules)
        if isinstance(node, ast.Name) and node.id in modules and id(node) not in member_bases:
            violations.append(f"module '{node.id}' used as a value")
    return list(dict.fromkeys(violations))


def _imported_module_names(nodes: list[ast.AST]) -> dict[str, str]:
    """Local name -> module, for every `import x [as y]` anywhere in the code."""
    return {
        alias.asname or alias.name: alias.name
        for node in nodes
        if isinstance(node, ast.Import)
        for alias in node.names
    }


def _check_imports(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Import):
        return [
            f"forbidden import: {alias.name}"
            for alias in node.names
            if alias.name not in SANDBOX_ALLOWED_IMPORTS
        ]
    if isinstance(node, ast.ImportFrom):
        module = node.module or ""
        if node.level or module not in SANDBOX_ALLOWED_IMPORTS:
            return [f"forbidden import: {'.' * node.level}{module}"]
        return [
            f"forbidden import: {module}.{alias.name}"
            for alias in node.names
            if alias.name not in ALLOWED_MEMBERS[module]
        ]
    return []


def _check_identifiers(node: ast.AST) -> list[str]:
    """Dunder and forbidden names, wherever the syntax tree spells an identifier."""
    names: list[str] = []
    if isinstance(node, ast.Name):
        names = [node.id]
    elif isinstance(node, (ast.FunctionDef, ast.ClassDef)):
        names = [node.name]
    elif isinstance(node, ast.arg):
        names = [node.arg]
    elif isinstance(node, ast.keyword):
        names = [node.arg or ""]
    elif isinstance(node, ast.alias):
        names = [node.name, node.asname or ""]
    elif isinstance(node, ast.ExceptHandler):
        names = [node.name or ""]
    elif isinstance(node, (ast.Global, ast.Nonlocal)):
        names = node.names
    return [
        f"forbidden name: {name}"
        for name in names
        if name.startswith("__") or name in FORBIDDEN_NAMES
    ]


def _check_attribute(node: ast.Attribute, modules: dict[str, str]) -> list[str]:
    # Every underscore attribute is refused: private helpers can evaluate strings.
    if node.attr.startswith("_") or node.attr in FORBIDDEN_ATTRIBUTES:
        return [f"forbidden attribute: .{node.attr}"]
    base = node.value
    if isinstance(base, ast.Name) and base.id in modules:
        module = modules[base.id]
        if not isinstance(node.ctx, ast.Load):
            return [f"modifying module '{module}' is forbidden"]
        if node.attr not in ALLOWED_MEMBERS.get(module, frozenset()):
            return [f"forbidden attribute: {module}.{node.attr}"]
    return []


def run_tests(
    code: str,
    function_name: str,
    tests: Sequence[TestCase],
    *,
    hidden: bool = False,
    abort_check: AbortCheck | None = None,
) -> SandboxRun:
    """Run `function_name` from `code` on every test's args and judge the outputs.

    Anything the submitted code does wrong is a failed test. Only a failure of the
    sandbox itself raises SandboxError. `abort_check` may raise to kill the run.
    """
    started = time.perf_counter()
    violations = static_safety_check(code)
    if violations:
        error = "unsafe code: " + "; ".join(violations)
        results = [_failed(test, hidden, error) for test in tests]
        return SandboxRun(results, ["ast_allowlist"], _elapsed_ms(started))
    if abort_check:
        abort_check()
    request = {
        "code": code,
        "function_name": function_name,
        "args": [test.args for test in tests],
        "cpu_seconds": SANDBOX_CPU_SECONDS,
        "memory_bytes": SANDBOX_MEMORY_BYTES,
        "allowed_imports": sorted(SANDBOX_ALLOWED_IMPORTS),
        "forbidden_names": sorted(FORBIDDEN_NAMES),
    }
    messages, failure = _run_child(request, abort_check)
    if not messages or "layers" not in messages[0]:
        raise SandboxError(f"sandbox child did not start: {failure}")
    outcomes = {message["index"]: message for message in messages[1:]}
    results = [
        _judge(test, hidden, outcomes.get(index), failure) for index, test in enumerate(tests)
    ]
    layers = ["ast_allowlist", "isolated_interpreter", "empty_environment", "temp_cwd"]
    layers += ["process_group", "wall_timeout", "output_cap", *messages[0]["layers"]]
    if _sandbox_exec_works():
        layers.append("macos_sandbox_exec")
    return SandboxRun(results, layers, _elapsed_ms(started))


@lru_cache(maxsize=1)
def _sandbox_exec_works() -> bool:
    """False off macOS, and inside an outer sandbox that forbids nesting."""
    if not os.path.exists(SANDBOX_EXEC):
        return False
    probe = [SANDBOX_EXEC, "-p", SANDBOX_PROFILE, "/usr/bin/true"]
    return subprocess.run(probe, capture_output=True, check=False).returncode == 0


def _child_command() -> list[str]:
    command = [sys.executable, "-I", "-S", "-B", str(CHILD_PATH)]
    if _sandbox_exec_works():
        return [SANDBOX_EXEC, "-p", SANDBOX_PROFILE, *command]
    return command


def _run_child(
    request: dict[str, Any], abort_check: AbortCheck | None
) -> tuple[list[dict[str, Any]], str]:
    """Returns the child's messages and why any missing test is missing."""
    with tempfile.TemporaryDirectory() as workdir, tempfile.TemporaryFile() as stdin:
        stdin.write(json.dumps(request).encode())
        stdin.seek(0)
        process = subprocess.Popen(
            _child_command(),
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=workdir,
            env={},
            start_new_session=True,
        )
        try:
            stdout, stderr, stopped = _collect(process, abort_check)
        finally:
            _kill_group(process)
    messages = []
    for line in stdout.split(b"\n")[:-1]:  # the last piece is empty or half-written
        try:
            messages.append(json.loads(line))
        except ValueError as error:
            raise SandboxError("sandbox child sent an unreadable message") from error
    failure = stopped or _describe_exit(process.returncode, stderr)
    return messages, failure


def _collect(
    process: subprocess.Popen[bytes], abort_check: AbortCheck | None
) -> tuple[bytes, bytes, str]:
    """Drain both pipes while watching the clock, the output size and `abort_check`."""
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


def _judge(
    test: TestCase, hidden: bool, outcome: dict[str, Any] | None, failure: str
) -> TestResult:
    if outcome is None:
        return _failed(test, hidden, failure)
    if "error" in outcome:
        return _failed(test, hidden, outcome["error"])
    observed = outcome["value"]
    error = "the function modified its input" if outcome["mutated"] else None
    return TestResult(
        name=test.name,
        hidden=hidden,
        passed=error is None and _same(test.expected, observed),
        expected=test.expected,
        observed=observed,
        error=error,
    )


def _same(expected: Any, observed: Any) -> bool:
    """Equality that does not treat True as 1, or 1.0 as an integer index."""
    if isinstance(expected, float) and type(observed) is int:
        return expected == observed
    if isinstance(expected, (list, tuple)):
        return (
            type(observed) is list
            and len(observed) == len(expected)
            and all(map(_same, expected, observed))
        )
    if isinstance(expected, dict):
        return (
            type(observed) is dict
            and observed.keys() == expected.keys()
            and all(_same(value, observed[key]) for key, value in expected.items())
        )
    return type(observed) is type(expected) and observed == expected


def _failed(test: TestCase, hidden: bool, error: str) -> TestResult:
    return TestResult(
        name=test.name, hidden=hidden, passed=False, expected=test.expected, error=error
    )


def _elapsed_ms(started: float) -> float:
    return (time.perf_counter() - started) * 1000
