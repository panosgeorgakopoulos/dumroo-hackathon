"""Check claims against the reference code: its syntax tree and real sandbox runs.

CONTRADICTED always rests on evidence (an input whose real output disproves the claim,
or a structural fact). SUPPORTED means "holds on the probes", not "proved".
Anything this module cannot decide is UNVERIFIED.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from src.agents.sandbox import run_tests
from src.core.exceptions import SandboxError
from src.core.interfaces import AbortCheck
from src.core.models import (
    ClaimCheck,
    ClaimStatus,
    LessonArtifact,
    LessonContract,
    TestCase,
    TestResult,
)
from src.semantics import structure
from src.semantics.claims import Claim

SEARCH, TRANSFORM, GRAPH = "search", "transform", "graph"
_SIZES = (64, 1024)
_MUTATED = "the function modified its input"

Verdict = tuple[ClaimStatus, str, TestCase | None, Any]


def _is_search(args: list[Any], expected: Any) -> bool:
    values, target = args
    if not isinstance(values, list) or type(target) is not int or type(expected) is not int:
        return False
    if expected == -1:
        return target not in values
    return 0 <= expected < len(values) and values[expected] == target


def _is_sort(args: list[Any], expected: Any) -> bool:
    return isinstance(args[0], list) and expected == sorted(args[0])


def _is_distances(args: list[Any], expected: Any) -> bool:
    graph, start = args
    return isinstance(graph, dict) and isinstance(expected, dict) and expected.get(start) == 0


def shape_of(lesson: LessonContract) -> str:
    """What the function does, read from every public test. Unknown means no probing.

    Arguments alone are not enough: reversing a list looks just like sorting one.
    """
    kinds = ((SEARCH, 2, _is_search), (TRANSFORM, 1, _is_sort), (GRAPH, 2, _is_distances))
    tests = lesson.public_tests
    for shape, arity, fits in kinds:
        try:
            if tests and all(len(t.args) == arity and fits(t.args, t.expected) for t in tests):
                return shape
        except TypeError:  # values that cannot be compared or hashed
            continue
    return ""


def _first(values: list[int], target: int) -> int:
    return values.index(target) if target in values else -1


def _probe(name: str, expected: Any, *args: Any) -> TestCase:
    return TestCase(name=name, args=list(args), expected=expected)


def probes(shape: str, group: str) -> list[TestCase]:
    """Inputs for one group of claims. `expected` is what a correct function gives."""
    if shape == SEARCH:
        if group == "unsorted":
            lists = ([9, 2, 7, 4, 1], [5, 9, 1, 3], [8, 6, 4, 2], [3, 1, 2])
            return [
                _probe(f"unsorted_{i}_{t}", _first(v, t), v, t)
                for i, v in enumerate(lists)
                for t in v
            ]
        return [
            _probe("absent", -1, [1, 3, 5], 4),
            _probe("empty", -1, [], 4),
            _probe("first_duplicate", 1, [1, 2, 2, 2, 3], 2),
            _probe("present", 2, [1, 3, 5, 7], 5),
        ]
    if shape == TRANSFORM:
        lists = {
            "unsorted": [5, 2, 8, 1, 4],
            "duplicates": [3, 1, 3, 2, 1],
            "empty": [],
            "stable": [2.0, 1, 2, 1.0],  # equal keys stay distinguishable through JSON
        }
        return [_probe(name, sorted(values), values) for name, values in lists.items()]
    if shape == GRAPH:
        negative = {"A": [["B", 2], ["C", 5]], "B": [["D", 1]], "C": [["B", -4]], "D": []}
        return [
            _probe("negative_edge", {"A": 0, "B": 1, "C": 5, "D": 2}, negative, "A"),
            _probe("unreachable", {"A": 0, "B": 1}, {"A": [["B", 1]], "C": []}, "A"),
        ]
    return []


class Verifier:
    """One lesson's worth of checking: each probe group is run at most once."""

    def __init__(
        self,
        lesson: LessonContract,
        artifact: LessonArtifact,
        abort_check: AbortCheck | None = None,
    ) -> None:
        self.code = artifact.reference_code
        self.function = lesson.function_name
        self.shape = shape_of(lesson)
        self.abort_check = abort_check
        self.facts = structure.read(self.code, self.function)
        self._runs: dict[str, dict[str, tuple[TestCase, TestResult]]] = {}
        self._counts: list[int] | None = None
        self._verdicts: dict[tuple[str, str, bool], Verdict] = {}
        self._examples: dict[str, tuple[TestCase, TestResult]] = {}

    def check(self, claim: Claim) -> ClaimCheck:
        # The sentence plays no part in the verdict, so a repeated claim costs nothing.
        key = (claim.prop, claim.value, claim.negated)
        if key not in self._verdicts:
            self._verdicts[key] = self._decide(claim)
        status, evidence, case, observed = self._verdicts[key]
        return ClaimCheck(
            claim=claim.sentence,
            kind=claim.kind,
            status=status,
            evidence=evidence,
            counterexample=case,
            observed=observed,
        )

    def _decide(self, claim: Claim) -> Verdict:
        handler: Callable[[Claim], Verdict | None] = getattr(self, f"_{claim.kind}")
        try:
            verdict = handler(claim) if self.facts else None
        except (SandboxError, ValueError, TypeError, KeyError, RecursionError) as error:
            verdict = _unknown(f"could not be run: {type(error).__name__}")
        return verdict or _unknown("no sound way to check this here")

    # --- running ---------------------------------------------------------------

    def load_examples(self, claims: list[Claim]) -> None:
        """Run all worked examples together, so padding a lesson with them hides nothing."""
        cases = {}
        for value in {claim.value for claim in claims if claim.prop == "example"}:
            try:
                case = self._example_case(value)
            except ValueError:
                continue
            if case:
                cases[value] = case
        if cases:
            run = run_tests(
                self.code, self.function, list(cases.values()), abort_check=self.abort_check
            )
            self._examples = dict(
                zip(cases, zip(cases.values(), run.results, strict=True), strict=True)
            )

    def _run(self, group: str) -> dict[str, tuple[TestCase, TestResult]]:
        if group not in self._runs:
            cases = probes(self.shape, group)
            results = []
            if cases:
                results = run_tests(
                    self.code, self.function, cases, abort_check=self.abort_check
                ).results
            self._runs[group] = {c.name: (c, r) for c, r in zip(cases, results, strict=True)}
        return self._runs[group]

    def _case(self, name: str) -> tuple[TestCase, TestResult] | None:
        """One probe's result; None if it did not run to a value."""
        pair = self._run("unsorted" if name.startswith("unsorted_") else "basic").get(name)
        if pair is None or (pair[1].error and pair[1].error != _MUTATED):
            return None
        return pair

    # --- preconditions ---------------------------------------------------------

    def _precondition(self, claim: Claim) -> Verdict | None:
        if claim.prop.startswith("order"):
            says_free = (claim.prop == "order_free") != claim.negated
            return self._order(says_free)
        if self.shape != GRAPH or (pair := self._case("negative_edge")) is None:
            return None
        case, result = pair
        says_ok = (claim.prop == "negative_ok") != claim.negated
        if result.passed:
            return _holds("correct on a graph with a negative edge") if says_ok else None
        if says_ok:
            return _broken("wrong distances with a negative edge", case, result)
        return _holds(f"a negative edge gives wrong distances: {result.observed}")

    def _order(self, says_free: bool) -> Verdict | None:
        if self.shape == SEARCH:
            runs = self._run("unsorted").values()
            # Any position of the target counts: only "not found / wrong place" is failure.
            wrong = [(c, r) for c, r in runs if not _finds(c, r)]
        elif self.shape == TRANSFORM:
            pair = self._case("unsorted")
            wrong = [] if pair is None or pair[1].passed else [pair]
            if pair is None:
                return None
        else:
            return None
        if wrong:
            case, result = wrong[0]
            if says_free:
                return _broken("fails on unsorted input", case, result)
            return _holds(f"fails on unsorted input {case.args}: got {result.observed}")
        if says_free:
            return _holds("correct on every unsorted probe")
        if self.shape == TRANSFORM:
            case, result = self._case("unsorted")  # type: ignore[misc]
            return _broken("sorts unsorted input, so none is required", case, result)
        return None

    # --- complexity ------------------------------------------------------------

    def _step_counts(self) -> list[int]:
        """Loop passes plus calls at two sizes. A lower bound on the real work."""
        if self._counts is None:
            cases = []
            for size in _SIZES:
                values = list(range(size))
                if self.shape == SEARCH:
                    cases.append(_probe(f"n{size}", 0, values, size))
                elif self.shape == TRANSFORM:
                    cases.append(_probe(f"n{size}", 0, values[::-1]))
                elif self.shape == GRAPH:
                    chain = {str(i): [[str(i + 1), 1]] for i in range(size)}
                    cases.append(_probe(f"n{size}", 0, chain, "0"))
            code = structure.counting_code(self.code, self.function)
            run = run_tests(code, "counted_run", cases, abort_check=self.abort_check)
            seen = [r.observed for r in run.results]
            self._counts = seen if all(type(v) is int for v in seen) else []
        return self._counts

    def _complexity(self, claim: Claim) -> Verdict | None:
        assert self.facts
        return self._space(claim) if claim.prop == "space" else self._time(claim)

    def _time(self, claim: Claim) -> Verdict | None:
        assert self.facts
        shape, said = self.facts.shape, claim.value
        if not shape or not (counts := self._step_counts()):
            return None
        small, large = counts
        ratio = large / max(small, 1)
        seen = f"steps at n={_SIZES[0]}: {small}, at n={_SIZES[1]}: {large}"
        # The measurement must agree with the shape read from the code (16x larger input).
        low, high = {"log n": (1, 3), "n log n": (16, 30), "heap": (8, 24)}[shape]
        if not low <= ratio <= high:
            return None
        if shape == "heap":
            if "log" in said and ("e" in said or "n" in said):
                matches = said not in ("log n", "log v", "log e")
            elif said in ("1", "log n", "log v", "n", "v", "e", "v+e", "v + e"):
                matches = False
            else:
                return None
            name = "a heap inside the loop, O((V+E) log E)"
        else:
            matches = said == shape
            name = f"O({shape})"
        fact = f"the code is {name}; {seen}"
        return _judge_fact(matches != claim.negated, fact)

    def _space(self, claim: Claim) -> Verdict | None:
        assert self.facts
        said = claim.value
        if self.shape == TRANSFORM:
            pair = self._case("unsorted")
            copies = pair and not pair[1].error and len(pair[1].observed) == len(pair[0].args[0])
            if copies and said in ("1", "log n"):
                fact = "it returns a new list as long as the input, so memory is at least O(n)"
                return _judge_fact(claim.negated, fact)
            if self.facts.shape == "n log n" and said == "n":
                return _judge_fact(not claim.negated, "slices and a merged list: O(n) memory")
        if self.shape == SEARCH and not (self.facts.allocates or self.facts.recursive):
            return _judge_fact((said == "1") != claim.negated, "no lists or recursion: O(1) memory")
        return None

    # --- control flow ----------------------------------------------------------

    def _control_flow(self, claim: Claim) -> Verdict | None:
        assert self.facts
        if claim.prop == "uses_heap":
            fact = f"the code {'calls' if self.facts.uses_heap else 'never calls'} a heap"
            return _judge_fact(self.facts.uses_heap != claim.negated, fact)
        says_recursive = (claim.prop == "recursive") != claim.negated
        fact = f"{self.function} {'calls' if self.facts.recursive else 'does not call'} itself"
        return _judge_fact(says_recursive == self.facts.recursive, fact)

    # --- edge cases and behaviour ----------------------------------------------

    def _edge_case(self, claim: Claim) -> Verdict | None:
        prop = claim.prop
        if prop == "mutates":
            return self._mutation(not claim.negated)
        if prop.startswith("unreachable"):
            if self.shape != GRAPH or (pair := self._case("unreachable")) is None:
                return None
            case, result = pair
            observed = result.observed
            omitted = isinstance(observed, dict) and "C" not in observed
            if prop == "unreachable_omitted":
                return _outcome(omitted, "unreachable node C", case, result)
            said = {"-1": -1, "0": 0, "none": None}
            if claim.value not in said:  # infinity has no JSON form
                holds = not omitted and isinstance(observed, dict) and observed["C"] is None
                if not omitted:
                    return None
                return _outcome(holds != claim.negated, "unreachable node C", case, result)
            holds = not omitted and observed.get("C") == said[claim.value]
            return _outcome(holds != claim.negated, "unreachable node C", case, result)
        name = "absent" if prop == "absent_returns" else "empty"
        if (self.shape == GRAPH) or (name == "absent" and self.shape != SEARCH):
            return None
        pair = self._run("basic").get(name)
        if pair is None:
            return None
        case, result = pair
        if prop == "empty_raises":
            raised = bool(result.error and result.error != _MUTATED and result.observed is None)
            return _outcome(raised != claim.negated, "empty input", case, result)
        said: dict[str, Any] = {"none": None, "null": None, "an empty list": []}
        if claim.value.lstrip("-").isdigit():
            said[claim.value] = int(claim.value)
        if claim.value not in said or result.error:
            return None
        holds = (result.observed == said[claim.value]) != claim.negated
        case = case.model_copy(update={"expected": said[claim.value]})
        return _outcome(holds, f"{name} input", case, result)

    def _mutation(self, says_mutates: bool) -> Verdict | None:
        group = "unsorted" if self.shape == SEARCH else "basic"
        runs = list(self._run(group).values())
        if not runs:
            return None
        changed = [(c, r) for c, r in runs if r.error == _MUTATED]
        if changed and not says_mutates:
            return _broken("the arguments are modified", *changed[0])
        if not changed and says_mutates:
            return _broken("the arguments are never modified", *runs[0])
        return _holds("arguments were " + ("modified" if changed else "left unchanged"))

    def _behaviour(self, claim: Claim) -> Verdict | None:
        prop = claim.prop
        if prop == "example":
            return self._example(claim.value)
        if prop == "occurrence":
            if self.shape != SEARCH or (pair := self._case("first_duplicate")) is None:
                return None
            case, result = pair
            wanted = 1 if claim.value == "first" else 3
            case = case.model_copy(update={"expected": wanted})
            holds = (result.observed == wanted) != claim.negated
            return _outcome(holds, "duplicates", case, result)
        if self.shape != TRANSFORM:
            return None
        name = {"keeps_duplicates": "duplicates", "removes_duplicates": "duplicates",
                "stable": "stable"}.get(prop, "unsorted")  # fmt: skip
        if (pair := self._case(name)) is None:
            return None
        case, result = pair
        values, observed = case.args[0], result.observed
        if prop == "new_list":
            holds = result.error != _MUTATED and isinstance(observed, list)
        elif prop == "order_of_output":
            wanted = sorted(values, reverse=claim.value == "descending")
            case = case.model_copy(update={"expected": wanted})
            holds = observed == wanted
        elif prop == "keeps_duplicates":
            holds = sorted(observed) == sorted(values)
        elif prop == "removes_duplicates":
            case = case.model_copy(update={"expected": sorted(set(values))})
            holds = sorted(observed) == sorted(set(values))
        else:
            holds = [repr(v) for v in observed] == [repr(v) for v in sorted(values)]
        return _outcome(holds != claim.negated, name, case, result)

    def _example(self, value: str) -> Verdict | None:
        if value not in self._examples:
            return None
        case, result = self._examples[value]
        return _outcome(result.passed, "the worked example", case, result)

    def _example_case(self, value: str) -> TestCase | None:
        first, target, answer = value.split("|")
        values = [int(v) for v in first.strip("[] ").split(",")]
        if first.startswith("[["):
            values = values[:1]
        expected: Any
        if target and self.shape == SEARCH:
            args, expected = [values, int(target)], int(answer)
        elif not target and self.shape == TRANSFORM:
            args = [values]
            expected = [int(v) for v in answer.strip("[] ").split(",")]
        else:
            return None
        return _probe("worked_example", expected, *args)


def _finds(case: TestCase, result: TestResult) -> bool:
    values, target = case.args
    index = result.observed
    return type(index) is int and 0 <= index < len(values) and values[index] == target


def _holds(evidence: str) -> Verdict:
    return ClaimStatus.SUPPORTED, evidence, None, None


def _unknown(evidence: str) -> Verdict:
    return ClaimStatus.UNVERIFIED, evidence, None, None


def _broken(evidence: str, case: TestCase, result: TestResult) -> Verdict:
    shown = f"{evidence}: args {case.args} gave {result.observed!r}"
    return ClaimStatus.CONTRADICTED, shown, case, result.observed


def _judge_fact(holds: bool, fact: str) -> Verdict:
    """A verdict that rests on the code's structure, with no single counterexample."""
    return (ClaimStatus.SUPPORTED if holds else ClaimStatus.CONTRADICTED), fact, None, None


def _outcome(holds: bool, what: str, case: TestCase, result: TestResult) -> Verdict:
    if holds:
        return _holds(f"confirmed by running {what}: {result.observed!r}")
    return _broken(f"disproved by running {what}", case, result)
