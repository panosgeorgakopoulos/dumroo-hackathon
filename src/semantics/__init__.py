"""The semantic track: does the prose of a lesson agree with its code?"""

from __future__ import annotations

from collections import OrderedDict

from src.core.interfaces import AbortCheck
from src.core.models import LessonArtifact, LessonContract, SemanticReport
from src.crypto.identity import sha256_hex
from src.semantics.engine import DeterministicEngine, LLMEngine, SemanticEngine

__all__ = ["DeterministicEngine", "LLMEngine", "SemanticEngine", "audit_lesson"]


CACHE_SIZE = 64
_reports: OrderedDict[str, SemanticReport] = OrderedDict()


def audit_lesson(
    lesson: LessonContract, artifact: LessonArtifact, abort_check: AbortCheck | None = None
) -> SemanticReport:
    """Extract checkable claims and test each against the AST and real executions.

    The engine is deterministic, so the same lesson, text and code get the same report.
    """
    if abort_check:
        abort_check()  # a stop applies even when the answer is already known
    key = sha256_hex(
        [lesson.model_dump(mode="json"), artifact.lesson_markdown, artifact.reference_code]
    )
    report = _reports.get(key)
    if report is None:
        report = DeterministicEngine().audit(lesson, artifact, abort_check)
        _reports[key] = report
        while len(_reports) > CACHE_SIZE:
            _reports.popitem(last=False)
    return report.model_copy(deep=True)
