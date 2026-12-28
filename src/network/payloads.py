"""The shape of each action's payload. Anything else is refused before it does anything."""

from __future__ import annotations

from typing import Any

from pydantic import Field, ValidationError

from src.core.exceptions import ContractStateError
from src.core.models import (
    Action,
    HiddenTestSuite,
    LessonArtifact,
    LessonContract,
    Model,
    TaskSpec,
    VerificationReceipt,
)

MAX_POST_CHARS = 280


class Discover(Model):
    spec: TaskSpec


class OpenContract(Model):
    worker_id: str
    spec: TaskSpec
    lesson: LessonContract | None = None
    decision_id: str | None = None
    workflow_id: str | None = None
    replaces_contract_id: str | None = None


class AcceptContract(Model):
    contract_id: str


class SubmitWork(Model):
    contract_id: str
    artifact: LessonArtifact


class AssignVerifier(Model):
    contract_id: str
    verifier_id: str
    hidden_tests: HiddenTestSuite | None = None


class SubmitVerdict(Model):
    receipt: VerificationReceipt


class Review(Model):
    target_id: str
    contract_id: str
    stars: int = Field(ge=1, le=5)
    comment: str = ""


class Vouch(Model):
    newcomer_id: str
    collateral: float


class Post(Model):
    text: str = Field(min_length=1, max_length=MAX_POST_CHARS)


class Bid(Model):
    task_type: str = Field(max_length=40)
    topic: str = Field(max_length=80)
    stake: float = Field(ge=0.0, le=100.0)
    note: str = Field(default="", max_length=MAX_POST_CHARS)


class SetVouchPolicy(Model):
    max_proteges: int = Field(ge=0, le=10)
    max_at_risk: float = Field(ge=0.0, le=100.0)


SCHEMAS: dict[Action, type[Model]] = {
    Action.DISCOVER: Discover,
    Action.OPEN_CONTRACT: OpenContract,
    Action.ACCEPT_CONTRACT: AcceptContract,
    Action.SUBMIT_WORK: SubmitWork,
    Action.ASSIGN_VERIFIER: AssignVerifier,
    Action.SUBMIT_VERDICT: SubmitVerdict,
    Action.SUBMIT_REVIEW: Review,
    Action.VOUCH: Vouch,
    Action.POST: Post,
    Action.BID: Bid,
    Action.SET_VOUCH_POLICY: SetVouchPolicy,
}


def parse(action: Action, payload: dict[str, Any]) -> Any:
    try:
        return SCHEMAS[action].model_validate(payload)
    except ValidationError as error:
        # Field names only: the rejected values may include hidden tests.
        fields = ", ".join(".".join(map(str, item["loc"])) for item in error.errors())
        raise ContractStateError(f"malformed {action.value} payload: {fields}") from error
