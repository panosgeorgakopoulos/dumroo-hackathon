"""What every agent has: its own keys, a signed card, and one way to act (`send`).

Also the LLM hook: an author's content comes from a LessonStrategy.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from src.agents.topics import get_topic
from src.core.exceptions import VeriMeshError
from src.core.interfaces import Clock, KeyStoreAPI, LessonStrategy
from src.core.models import (
    Action,
    AgentCard,
    LessonContract,
    LessonDraft,
    PermissionScope,
    SignedEnvelope,
)
from src.crypto.identity import build_envelope, sign_card

if TYPE_CHECKING:
    from src.network.network import VeriMeshNetwork


class StrategyError(VeriMeshError):
    """The lesson engine returned something that is not a lesson."""

    code = "strategy_failed"


class DeterministicStrategy:
    """The default engine: the local lesson library, no model and no network."""

    def produce(self, lesson: LessonContract) -> LessonDraft:
        topic = get_topic(lesson.topic)
        return LessonDraft(
            lesson_markdown=topic.lesson_markdown,
            reference_code=topic.reference_code,
            exercises=list(topic.exercises),
        )


class LLMStrategy:
    """Plug in any text-completion function. Its code gets the same audit as anyone's."""

    def __init__(self, complete: Callable[[str], str]) -> None:
        self.complete = complete

    def produce(self, lesson: LessonContract) -> LessonDraft:
        reply = self.complete(self.prompt(lesson)).strip()
        reply = reply.removeprefix("```json").removeprefix("```").removesuffix("```")
        try:
            return LessonDraft.model_validate_json(reply)
        except ValidationError as error:
            raise StrategyError("the model's reply was not a lesson in JSON form") from error

    def prompt(self, lesson: LessonContract) -> str:
        requirements = "\n".join(f"- {item}" for item in lesson.edge_case_requirements)
        return (
            f"Write a lesson titled '{lesson.title}'.\n"
            f"Implement exactly: {lesson.signature_spec}\n{requirements}\n"
            "Reply with only a JSON object with the keys lesson_markdown (string), "
            "reference_code (Python source) and exercises (list of 3 strings)."
        )


class BaseAgent:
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
    ) -> None:
        self.agent_id = agent_id
        self.owner_id = owner_id
        self.display_name = display_name
        self.description = description
        self.capabilities = list(capabilities)
        self.scope = scope
        self.max_concurrent_tasks = max_concurrent_tasks
        self.clock = clock
        self.key = keystore.load_or_create(f"agent:{agent_id}")
        self.owner_key = keystore.load_or_create(f"owner:{owner_id}")
        self.network: VeriMeshNetwork | None = None  # set by net.join(agent)

    def make_card(self) -> AgentCard:
        card = AgentCard(
            agent_id=self.agent_id,
            did=self.key.did,
            public_key=self.key.public_key_hex,
            owner_id=self.owner_id,
            display_name=self.display_name,
            description=self.description,
            capabilities=self.capabilities,
            scope=self.scope,
            max_concurrent_tasks=self.max_concurrent_tasks,
            issued_at=self.clock(),
        )
        return sign_card(card, self.key, self.owner_key)

    def build_envelope(self, action: Action, payload: Mapping[str, Any]) -> SignedEnvelope:
        lease = self._joined().control.active_lease(self.agent_id)
        lease_id = lease.lease_id if lease else ""  # the guard rejects an empty lease
        return build_envelope(
            self.key, self.agent_id, action, dict(payload), lease_id, clock=self.clock
        )

    def send(self, action: Action, payload: Mapping[str, Any]) -> Any:
        return self._joined().submit(self.build_envelope(action, payload))

    def _joined(self) -> VeriMeshNetwork:
        if self.network is None:
            raise RuntimeError(f"{self.agent_id} has not joined a network")
        return self.network


__all__ = [
    "BaseAgent",
    "DeterministicStrategy",
    "LLMStrategy",
    "LessonStrategy",
    "StrategyError",
]
