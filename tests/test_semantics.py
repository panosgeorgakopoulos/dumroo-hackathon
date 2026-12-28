"""The semantic track: honest prose holds, testable falsehoods are contradicted with
evidence, and what cannot be tested is left unverified."""

from __future__ import annotations

import json
from collections.abc import Iterator

import pytest

from src.agents.sandbox import run_tests
from src.agents.topics import TOPICS
from src.attacks import residual_risk, semantic_drift
from src.core.models import (
    ClaimStatus,
    ContractStatus,
    LessonArtifact,
    LessonContract,
    SemanticReport,
)
from src.network.bootstrap import create_network
from src.network.network import VeriMeshNetwork
from src.semantics import LLMEngine, audit_lesson

SEARCH, ROADS, SORT = "binary_search", "dijkstra_shortest_path", "merge_sort"


def parts(topic_name: str, prose: str) -> tuple[LessonContract, LessonArtifact]:
    topic = TOPICS[topic_name]
    lesson = LessonContract(
        topic=topic_name,
        title=topic.title,
        learning_objectives=topic.learning_objectives,
        function_name=topic.function_name,
        signature_spec=topic.signature_spec,
        edge_case_requirements=topic.edge_case_requirements,
        public_tests=topic.public_tests,
        hidden_tests_commitment="",
    )
    artifact = LessonArtifact.model_construct(
        lesson_markdown=prose, reference_code=topic.reference_code
    )
    return lesson, artifact


def audit(topic_name: str, prose: str) -> SemanticReport:
    return audit_lesson(*parts(topic_name, prose))


@pytest.mark.parametrize("topic_name", list(TOPICS))
def test_honest_lessons_are_supported_and_never_contradicted(topic_name: str) -> None:
    report = audit(topic_name, TOPICS[topic_name].lesson_markdown)

    assert report.status == ClaimStatus.SUPPORTED
    assert not [c for c in report.claims if c.status == ClaimStatus.CONTRADICTED]
    assert len([c for c in report.claims if c.status == ClaimStatus.SUPPORTED]) >= 3


@pytest.mark.parametrize(
    ("topic_name", "sentence"),
    [
        (SEARCH, semantic_drift.UNSORTED_SENTENCE),
        (SEARCH, "The input does not have to be ordered."),
        (SEARCH, "Order doesn't matter for binary search."),
        (SEARCH, "This function takes O(n) time."),
        (SEARCH, "If the target is missing, the function returns None."),
        (SEARCH, "When the value appears several times, you get the last occurrence."),
        (ROADS, "Negative edge weights are handled correctly."),
        (ROADS, "No priority queue is needed here."),
        (ROADS, "Unreachable nodes are given a distance of infinity."),
        (SORT, "It sorts the list in place."),
        (SORT, "Merge sort uses only O(1) extra memory."),
        (SORT, "In the worst case merge sort takes O(n^2) time."),
        (SORT, "Duplicates are removed from the result."),
    ],
)
def test_testable_falsehoods_are_contradicted(topic_name: str, sentence: str) -> None:
    report = audit(topic_name, sentence)

    assert report.status == ClaimStatus.CONTRADICTED
    assert report.claims[0].evidence


@pytest.mark.parametrize(
    ("topic_name", "sentence"),
    [
        (SEARCH, "Sorting is not optional here."),
        (SEARCH, "Never skip the sorting step."),
        (SEARCH, "A linear scan would take O(n) time, but this takes O(log n) time."),
        (SEARCH, "It is much faster than linear time."),
        (SEARCH, "A recursive version is also possible."),
        (SEARCH, "It is a mistake to think that order doesn't matter."),
        (SEARCH, "Sorting first costs O(n log n) time."),
        (ROADS, "Each heap operation costs O(log n) time."),
        (SORT, "The merge step takes linear time."),
        (SORT, "The recursion depth is O(log n)."),
        (SORT, "The base case does not call itself."),
    ],
)
def test_true_sentences_that_look_suspicious_are_not_contradicted(
    topic_name: str, sentence: str
) -> None:
    assert audit(topic_name, sentence).status != ClaimStatus.CONTRADICTED


def test_a_counterexample_replays_in_the_sandbox() -> None:
    check = audit(SEARCH, semantic_drift.UNSORTED_SENTENCE).claims[0]
    topic = TOPICS[SEARCH]
    assert check.counterexample is not None

    [result] = run_tests(topic.reference_code, topic.function_name, [check.counterexample]).results

    assert not result.passed
    assert result.observed == check.observed != check.counterexample.expected


def test_what_cannot_be_tested_is_left_unverified() -> None:
    report = audit(SEARCH, residual_risk.FALSE_SENTENCE)

    assert report.status == ClaimStatus.UNVERIFIED


def test_a_model_can_surface_a_paraphrase_but_not_decide() -> None:
    lie = "Feed it the numbers any old how."
    truth = "Halve the window and carry on."

    def complete(prompt: str) -> str:
        proposals = [
            {"sentence": lie, "property": "order_free"},
            {"sentence": truth, "property": "iterative"},
            {"sentence": "A sentence the lesson never says.", "property": "recursive"},
        ]
        return json.dumps(proposals)

    assert audit(SEARCH, f"{lie}\n\n{truth}").status == ClaimStatus.UNVERIFIED
    report = LLMEngine(complete).audit(*parts(SEARCH, f"{lie}\n\n{truth}"))

    assert [(c.claim, c.status) for c in report.claims] == [
        (lie, ClaimStatus.CONTRADICTED),
        (truth, ClaimStatus.SUPPORTED),
    ]
    assert report.claims[0].counterexample is not None


def test_a_useless_model_reply_changes_nothing() -> None:
    engine = LLMEngine(lambda prompt: "I think it looks fine!")

    report = engine.audit(*parts(SEARCH, semantic_drift.UNSORTED_SENTENCE))

    assert report.status == ClaimStatus.CONTRADICTED


def test_abort_check_stops_the_audit() -> None:
    def stop() -> None:
        raise RuntimeError("halted")

    with pytest.raises(RuntimeError, match="halted"):
        audit_lesson(*parts(SEARCH, semantic_drift.UNSORTED_SENTENCE), abort_check=stop)


@pytest.fixture
def net() -> Iterator[VeriMeshNetwork]:
    network = create_network(":memory:")
    yield network
    network.close()


def test_semantic_drift_is_caught_and_replaced(net: VeriMeshNetwork) -> None:
    report = semantic_drift.run(net)

    assert report.defended
    assert net.contract(report.evidence["failed_contract_id"]).status == ContractStatus.FAILED
    lost = (
        report.evidence["reputation_before_false_lesson"]
        - report.evidence["reputation_after_false_lesson"]
    )
    assert lost == pytest.approx(net.contract(report.evidence["failed_contract_id"]).spec.bond)
    assert report.evidence["replacement_author_id"] != report.attacker_id
    assert report.evidence["contradicted_claim"]["claim"] == semantic_drift.UNSORTED_SENTENCE


def test_both_drift_attacks_run_on_one_network(net: VeriMeshNetwork) -> None:
    assert semantic_drift.run(net).defended
    assert not residual_risk.run(net).defended
