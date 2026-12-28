"""Hardening of the local code runner. Escape attempts only leave harmless markers."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from src.agents import sandbox
from src.agents.sandbox import run_tests, static_safety_check
from src.agents.topics import TOPICS
from src.core.exceptions import SandboxError
from src.core.models import TestCase

ONE = [TestCase(name="one", args=[[1]], expected=1)]

# An annotation name that is really an expression: dataclasses pastes it into __eq__.
INJECTED = "x if 0 else ().__class__.__name__"
SMUGGLE = """\
import dataclasses
def f(v):
    name = "x if 0 else ()." + "_" * 2 + "class" + "_" * 2 + "." + "_" * 2 + "name" + "_" * 2
    C = type("C", (), {"_" * 2 + "annotations" + "_" * 2: {name: int}})
    D = dataclasses.dataclass(init=False, repr=False)(C)
    return D() == D()
"""


def outcome(code: str, args: list | None = None):
    tests = [TestCase(name="t", args=args or [[1]], expected=None)]
    return run_tests(code, "f", tests).results[0]


def bypass_static_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox, "static_safety_check", lambda code: [])


# --- Finding 1: the AST check and the runtime disagree -------------------------


@pytest.mark.parametrize(
    "code",
    [
        SMUGGLE,
        "def f(v):\n    return type(v)",
        "kind = type",
        "x = '__class__'",
        "x = f'{1}__globals__'",
        "def m(*a, **k):\n    return 1\nclass C(metaclass=m):\n    pass",
        "def f(r):\n    return r.evaluate()",
    ],
)
def test_smuggling_routes_are_refused_statically(code: str) -> None:
    assert static_safety_check(code)


def test_the_child_has_no_type_even_if_the_static_check_misses_it(monkeypatch) -> None:
    bypass_static_check(monkeypatch)

    result = outcome(SMUGGLE)

    assert result.observed is None and "NameError" in result.error


def test_the_child_refuses_dataclass_annotation_names_that_are_code(monkeypatch) -> None:
    bypass_static_check(monkeypatch)
    code = f"""\
from dataclasses import dataclass
def f(v):
    class C:
        __annotations__ = {{{INJECTED!r}: int}}
    D = dataclass(init=False, repr=False)(C)
    return D() == D()
"""
    result = outcome(code)

    assert result.observed != "tuple" and "field name" in (result.error or "")


def test_imported_modules_only_expose_allowed_members(monkeypatch) -> None:
    bypass_static_check(monkeypatch)

    result = outcome("import dataclasses\ndef f(v):\n    return dataclasses.sys.platform")

    assert "AttributeError" in (result.error or "")


def test_validated_name_builders_reject_code() -> None:
    code = """\
from collections import namedtuple
def f(v):
    namedtuple("P", ["a=().count(1)"])
"""
    assert "ValueError" in outcome(code).error


def test_ordinary_dataclasses_still_work_including_hashing() -> None:
    code = """\
import dataclasses

def f(v):
    @dataclasses.dataclass(frozen=True)
    class P:
        x: int
        y: int = 2
    return len({P(1), P(1), P(2)})
"""
    assert outcome(code).observed == 2


# --- Finding 2: isolation must not fail open -----------------------------------


def without_os_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.agents import sandbox_backends as backends

    monkeypatch.setattr(backends, "_sandbox_exec_works", lambda: False)
    monkeypatch.setattr(backends, "_bwrap_prefix", lambda: None)
    monkeypatch.delenv("VERIMESH_REQUIRE_OS_SANDBOX", raising=False)


def test_missing_os_isolation_is_stated_in_the_layers(monkeypatch) -> None:
    without_os_isolation(monkeypatch)

    layers = run_tests("def f(v):\n    return 1\n", "f", ONE).isolation_layers

    assert "no_os_isolation" in layers and "macos_sandbox_exec" not in layers


def test_requiring_os_isolation_refuses_to_run_without_it(monkeypatch) -> None:
    without_os_isolation(monkeypatch)
    monkeypatch.setenv("VERIMESH_REQUIRE_OS_SANDBOX", "1")

    with pytest.raises(SandboxError, match="OS"):
        run_tests("def f(v):\n    return 1\n", "f", ONE)


# --- Finding 3: a replay must behave like the audit ----------------------------


def test_string_hashing_is_the_same_in_every_run() -> None:
    code = "def f(v):\n    return [hash('verimesh'), list({'a', 'b', 'c', 'd', 'e', 'g', 'h'})]\n"

    assert outcome(code).observed == outcome(code).observed


def test_addresses_are_not_readable_through_id() -> None:
    assert "NameError" in outcome("def f(v):\n    return id(v)").error
    assert "TypeError" in outcome("def f(v):\n    return hash(object())").error
    assert outcome("def f(v):\n    id = 3\n    return id").observed == 3


def test_one_test_cannot_leave_state_for_the_next() -> None:
    code = """\
import collections
def f(v):
    shared = collections.Counter
    try:
        shared.calls += 1
    except AttributeError:
        shared.calls = 1
    return shared.calls
"""
    tests = [TestCase(name=f"t{i}", args=[[i]], expected=1) for i in range(3)]

    assert [r.observed for r in run_tests(code, "f", tests).results] == [1, 1, 1]


def test_a_crash_in_one_test_does_not_hide_the_others() -> None:
    code = "def f(v):\n    return 10 ** 10 ** 8 if v == [0] else 1\n"
    tests = [ONE[0], TestCase(name="bad", args=[[0]], expected=1)]

    good, bad = run_tests(code, "f", tests).results

    assert good.passed and "CPU limit" in bad.error


# --- Pluggable backends ---------------------------------------------------------


def test_backends_are_selected_by_name(monkeypatch) -> None:
    from src.agents import sandbox_backends as backends

    assert backends.get_backend().name == "subprocess"
    assert not backends.BACKENDS["wasm"].available()
    for name in ("wasm", "no-such-backend"):
        monkeypatch.setenv("VERIMESH_SANDBOX_BACKEND", name)
        with pytest.raises(SandboxError, match=name):
            run_tests("def f(v):\n    return 1\n", "f", ONE)


def test_a_registered_backend_receives_the_job(monkeypatch) -> None:
    from src.agents import sandbox_backends as backends

    class Recording:
        name = "recording"
        jobs: list = []

        def available(self) -> bool:
            return True

        def isolation_layers(self) -> list[str]:
            return ["recorded"]

        def run(self, job, abort_check=None):
            self.jobs.append(job)
            messages = [{"layers": []}, {"index": 0, "value": 1, "mutated": False}]
            return backends.RawReply(messages, "")

    monkeypatch.setitem(backends.BACKENDS, "recording", Recording())
    monkeypatch.setenv("VERIMESH_SANDBOX_BACKEND", "recording")

    run = run_tests("def f(v):\n    return 1\n", "f", ONE)

    assert run.results[0].passed and "recorded" in run.isolation_layers
    assert Recording.jobs[0]["function_name"] == "f"


# --- Finding 5: memory -----------------------------------------------------------


@pytest.mark.skipif(sys.platform != "darwin", reason="Linux enforces RLIMIT_AS instead")
def test_a_memory_bomb_is_stopped_and_named() -> None:
    code = """\
def f(v):
    held = []
    for _ in range(40):
        held.append(bytes([1]) * (64 * 1024 * 1024))
    return 1
"""
    run = run_tests(code, "f", ONE)

    assert not run.results[0].passed and "memory limit" in run.results[0].error
    assert "memory_polled" in run.isolation_layers


# --- The OS layer keeps home and the project private -----------------------------


@pytest.mark.skipif(not os.path.exists(sandbox.SANDBOX_EXEC), reason="macOS sandbox only")
def test_the_child_process_cannot_read_home_or_project_files() -> None:
    """Stands in for escaped code: the same command line, running a plain `open`."""
    from src.agents import sandbox_backends as backends

    def readable(path: Path) -> bool:
        command = backends.SubprocessBackend()._command()[:-1]  # without the child script
        command += ["-c", "import sys; open(sys.argv[1]).read()", str(path)]
        return subprocess.run(command, capture_output=True, check=False, env={}).returncode == 0

    project = Path(__file__).resolve().parents[1]
    with (
        tempfile.TemporaryDirectory(dir=project) as in_project,
        tempfile.TemporaryDirectory(dir=Path.home()) as in_home,
        tempfile.TemporaryDirectory() as elsewhere,
    ):
        markers = [Path(folder) / "marker.txt" for folder in (in_project, in_home, elsewhere)]
        for marker in markers:
            marker.write_text("harmless")

        assert [readable(marker) for marker in markers] == [False, False, True]

    topic = TOPICS["binary_search"]
    tests = [*topic.public_tests, *topic.hidden_tests]
    run = run_tests(topic.reference_code, topic.function_name, tests)

    assert len(tests) == 14 and all(result.passed for result in run.results)
    assert "home_and_project_unreadable" in run.isolation_layers


@pytest.mark.skipif(not os.path.exists(sandbox.SANDBOX_EXEC), reason="macOS sandbox only")
def test_a_profile_that_cannot_start_python_falls_back_and_says_so(monkeypatch) -> None:
    from src.agents import sandbox_backends as backends

    monkeypatch.setattr(backends, "_private_profile", lambda: "(version 1)(deny default)")
    backends._private_profile_works.cache_clear()
    try:
        run = run_tests("def f(v):\n    return 1\n", "f", ONE)
    finally:
        backends._private_profile_works.cache_clear()

    assert run.results[0].passed and "macos_sandbox_exec" in run.isolation_layers
    assert "home_and_project_readable" in run.isolation_layers
