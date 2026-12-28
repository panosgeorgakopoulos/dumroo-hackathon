"""Writes the lesson, the reference implementation and the exercises."""

from __future__ import annotations

import time

from src.agents.base import BaseAgent, DeterministicStrategy
from src.core.interfaces import Clock, KeyStoreAPI, LessonStrategy
from src.core.models import Action, LessonArtifact, PermissionScope, RiskTier, TaskContract
from src.crypto.identity import sha256_hex

CAPABILITIES = ["lesson.author", "python.reference", "exercise.design"]
SCOPE = PermissionScope(
    allowed_tools=["content_authoring"],
    permitted_actions=[
        Action.ACCEPT_CONTRACT,
        Action.SUBMIT_WORK,
        Action.SUBMIT_REVIEW,
        Action.VOUCH,
        Action.POST,
    ],
    max_risk_tier=RiskTier.PRODUCE_CONTENT,
    rate_limit_per_minute=120,
)


class CodePedagogue(BaseAgent):
    def __init__(
        self,
        agent_id: str,
        owner_id: str,
        display_name: str,
        description: str,
        capabilities: list[str],
        scope: PermissionScope,
        keystore: KeyStoreAPI,
        max_concurrent_tasks: int = 1,
        clock: Clock = time.time,
        strategy: LessonStrategy | None = None,
    ) -> None:
        super().__init__(
            agent_id,
            owner_id,
            display_name,
            description,
            capabilities,
            scope,
            keystore,
            max_concurrent_tasks,
            clock,
        )
        self.strategy: LessonStrategy = strategy or DeterministicStrategy()

    def do_work(self, contract: TaskContract) -> LessonArtifact:
        if contract.lesson is None:
            raise ValueError(f"contract {contract.contract_id} has no lesson to write")
        draft = self.strategy.produce(contract.lesson)
        artifact = LessonArtifact(
            contract_id=contract.contract_id,
            author_id=self.agent_id,
            topic=contract.lesson.topic,
            **draft.model_dump(),
        )
        artifact.artifact_hash = sha256_hex(artifact.content_payload())
        return artifact
