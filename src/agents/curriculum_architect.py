"""Designs the lesson and its tests, hires others, and reviews what they deliver."""

from __future__ import annotations

import secrets

from src.agents.base import BaseAgent
from src.agents.topics import get_topic
from src.core.models import Action, HiddenTestSuite, LessonContract, PermissionScope, RiskTier
from src.crypto.identity import sha256_hex

CAPABILITIES = ["curriculum.design", "task.orchestration"]
SCOPE = PermissionScope(
    allowed_tools=["registry_query", "content_authoring"],
    permitted_actions=[
        Action.DISCOVER,
        Action.OPEN_CONTRACT,
        Action.ASSIGN_VERIFIER,
        Action.SUBMIT_REVIEW,
        Action.VOUCH,
        Action.POST,
    ],
    max_risk_tier=RiskTier.PRODUCE_CONTENT,
    rate_limit_per_minute=600,  # it opens every job, so repeated demo runs all land on it
)


class CurriculumArchitect(BaseAgent):
    def design_lesson(self, topic: str) -> tuple[LessonContract, HiddenTestSuite]:
        source = get_topic(topic)
        # The salt stops an author from guessing the suite behind the public hash.
        hidden = HiddenTestSuite(salt=secrets.token_hex(16), tests=list(source.hidden_tests))
        lesson = LessonContract(
            topic=topic,
            title=source.title,
            learning_objectives=source.learning_objectives,
            function_name=source.function_name,
            signature_spec=source.signature_spec,
            edge_case_requirements=source.edge_case_requirements,
            public_tests=source.public_tests,
            hidden_tests_commitment=sha256_hex(hidden.model_dump(mode="json")),
        )
        return lesson, hidden
