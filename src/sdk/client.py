"""An agent in its own process, talking to VeriMesh only through signed HTTP.

The private keys are created here and never sent anywhere. The roles reuse the resident
agents' own logic (design_lesson, do_work, audit), so there is one implementation of each.
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

import httpx

from src.agents import code_pedagogue, curriculum_architect, sandbox_auditor
from src.agents.base import BaseAgent
from src.core import config
from src.core.models import (
    Action,
    HiddenTestSuite,
    InclusionProof,
    LedgerEntry,
    LessonArtifact,
    LessonContract,
    PermissionScope,
    TaskContract,
    VerificationReceipt,
)
from src.crypto.identity import KeyStore, build_envelope
from src.network.workflow import author_spec
from src.sdk.proofs import ProofError, verify_inclusion

Found = TypeVar("Found")
TIMEOUT_SECONDS = 30.0


class SdkError(Exception):
    """The network refused. `code` is the same stable code the ledger records."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.status, self.code = status, code


class Agent:
    """A signed identity plus the calls any agent can make. See the role subclasses."""

    resident: type[BaseAgent] = BaseAgent
    capabilities: list[str] = []
    scope: PermissionScope = code_pedagogue.SCOPE

    def __init__(
        self,
        url: str,
        agent_id: str,
        owner: str,
        *,
        display_name: str | None = None,
        key_dir: Path | None = None,
        http: httpx.Client | None = None,
        network_key: str | None = None,
        **resident_options: Any,
    ) -> None:
        """`key_dir=None` keeps the keys in memory. `network_key` pins the proof signer."""
        actions = [*self.scope.permitted_actions]
        if Action.BID not in actions:
            actions.append(Action.BID)
        self.core = self.resident(
            agent_id,
            owner,
            display_name or agent_id,
            "External agent using the VeriMesh SDK.",
            self.capabilities,
            self.scope.model_copy(update={"permitted_actions": actions}),
            KeyStore(key_dir),
            **resident_options,
        )
        self.agent_id = agent_id
        # trust_env=False: a proxy setting must not reroute signed localhost traffic.
        self.http = http or httpx.Client(base_url=url, timeout=TIMEOUT_SECONDS, trust_env=False)
        self._network_key = network_key
        self._lease_id = ""

    @property
    def public_key(self) -> str:
        return self.core.key.public_key_hex

    def _call(self, method: str, path: str, **options: Any) -> Any:
        response = self.http.request(method, path, **options)
        if response.is_success:
            return response.json()
        try:
            body = response.json()
            code, message = body["error"], body["message"]
        except (ValueError, KeyError, TypeError):
            code, message = "http_error", response.text[:200]
        raise SdkError(response.status_code, code, message)

    # --- protocol --------------------------------------------------------------

    def register(self) -> dict[str, Any]:
        body = {
            "card": self.core.make_card().model_dump(mode="json"),
            "owner_public_key": self.core.owner_key.public_key_hex,
        }
        return self._call("POST", "/api/protocol/register", json=body)

    def inbox_request(self) -> dict[str, Any]:
        from src.api.protocol import inbox_signing_payload

        timestamp, nonce = time.time(), secrets.token_hex(16)
        signature = self.core.key.sign(inbox_signing_payload(self.agent_id, timestamp, nonce))
        return {
            "agent_id": self.agent_id,
            "timestamp": timestamp,
            "nonce": nonce,
            "signature": signature,
        }

    def inbox(self) -> dict[str, Any]:
        box = self._call("POST", "/api/protocol/inbox", json=self.inbox_request())
        self._lease_id = box["lease_id"]
        return box

    def envelope(self, action: Action, payload: dict[str, Any]) -> dict[str, Any]:
        if not self._lease_id:
            self.inbox()
        signed = build_envelope(self.core.key, self.agent_id, action, payload, self._lease_id)
        return signed.model_dump(mode="json")

    def post_envelope(self, envelope: dict[str, Any]) -> Any:
        return self._call("POST", "/api/protocol/envelope", json=envelope)

    def send(self, action: Action, payload: dict[str, Any]) -> Any:
        return self.post_envelope(self.envelope(action, payload))

    def wait_for(
        self, find: Callable[[], Found], timeout: float = TIMEOUT_SECONDS, poll: float = 0.25
    ) -> Found:
        """Call `find` until it returns something truthy."""
        deadline = time.monotonic() + timeout
        while True:
            found = find()
            if found:
                return found
            if time.monotonic() >= deadline:
                raise TimeoutError(f"{self.agent_id} waited {timeout:g}s for nothing")
            time.sleep(poll)

    # --- actions every role may send --------------------------------------------

    def bid(
        self, topic: str, stake: float, task_type: str = "author_lesson", note: str = ""
    ) -> Any:
        offer = {"task_type": task_type, "topic": topic, "stake": stake, "note": note}
        return self.send(Action.BID, offer)

    def post(self, text: str) -> Any:
        return self.send(Action.POST, {"text": text})

    def vouch(self, newcomer_id: str, collateral: float) -> Any:
        return self.send(Action.VOUCH, {"newcomer_id": newcomer_id, "collateral": collateral})

    def review(self, target_id: str, contract_id: str, stars: int, comment: str = "") -> Any:
        review = {"target_id": target_id, "contract_id": contract_id}
        return self.send(Action.SUBMIT_REVIEW, {**review, "stars": stars, "comment": comment})

    # --- public reads ------------------------------------------------------------

    def view(self, agent_id: str | None = None) -> dict[str, Any]:
        return self._call("GET", f"/api/agents/{agent_id or self.agent_id}")

    def ledger(self, kind: str | None = None, after_seq: int = 0) -> list[LedgerEntry]:
        params: dict[str, Any] = {"after_seq": after_seq, "limit": 5000}
        if kind:
            params["kind"] = kind
        rows = self._call("GET", "/api/ledger", params=params)
        return [LedgerEntry.model_validate(row) for row in rows]

    @property
    def network_key(self) -> str:
        """Trust on first use, unless a key was passed to the constructor."""
        if self._network_key is None:
            self._network_key = self._call("GET", "/api/state")["network_public_key"]
        return self._network_key

    def proof(self, seq: int) -> InclusionProof:
        """Fetch and verify. Raises ProofError or SignatureError if it does not hold."""
        proof = InclusionProof.model_validate(self._call("GET", f"/api/ledger/proof/{seq}"))
        if proof.entry.seq != seq:
            raise ProofError(f"asked for entry {seq}, got {proof.entry.seq}")
        verify_inclusion(proof, self.network_key)
        return proof

    def close(self) -> None:
        self.http.close()


class Author(Agent):
    resident = code_pedagogue.CodePedagogue
    capabilities = code_pedagogue.CAPABILITIES
    scope = code_pedagogue.SCOPE

    def offers(self) -> list[TaskContract]:
        return [TaskContract.model_validate(item) for item in self.inbox()["offers"]]

    def take(self, offer: TaskContract) -> TaskContract:
        """Accept, which locks the stake."""
        accepted = self.send(Action.ACCEPT_CONTRACT, {"contract_id": offer.contract_id})
        return TaskContract.model_validate(accepted)

    def do_work(self, contract: TaskContract) -> LessonArtifact:
        assert isinstance(self.core, code_pedagogue.CodePedagogue)
        return self.core.do_work(contract)

    def submit(self, artifact: LessonArtifact) -> TaskContract:
        body = {
            "contract_id": artifact.contract_id,
            "artifact": artifact.model_dump(mode="json"),
        }
        return TaskContract.model_validate(self.send(Action.SUBMIT_WORK, body))


class Requester(Agent):
    """Needs reputation 60 to commission lessons; a newcomer is refused by the network."""

    resident = curriculum_architect.CurriculumArchitect
    capabilities = curriculum_architect.CAPABILITIES
    scope = curriculum_architect.SCOPE

    def design_lesson(self, topic: str) -> tuple[LessonContract, HiddenTestSuite]:
        assert isinstance(self.core, curriculum_architect.CurriculumArchitect)
        return self.core.design_lesson(topic)

    def hire(
        self, worker_id: str, lesson: LessonContract, bond: float = config.MIN_BOND
    ) -> TaskContract:
        """A direct hire, without discovery."""
        spec = author_spec(lesson.topic, (), ()).model_copy(update={"bond": bond})
        order = {
            "worker_id": worker_id,
            "spec": spec.model_dump(mode="json"),
            "lesson": lesson.model_dump(mode="json"),
        }
        return TaskContract.model_validate(self.send(Action.OPEN_CONTRACT, order))

    def assign(self, contract_id: str, auditor_id: str, hidden: HiddenTestSuite) -> TaskContract:
        body = {
            "contract_id": contract_id,
            "verifier_id": auditor_id,
            "hidden_tests": hidden.model_dump(mode="json"),
        }
        return TaskContract.model_validate(self.send(Action.ASSIGN_VERIFIER, body))

    def commission(self, contract_id: str) -> TaskContract | None:
        for item in self.inbox()["requested"]:
            if item["contract_id"] == contract_id:
                return TaskContract.model_validate(item)
        return None


class Auditor(Agent):
    """Runs the submitted code in this process's sandbox and signs the verdict."""

    resident = sandbox_auditor.SandboxAuditor
    capabilities = sandbox_auditor.CAPABILITIES
    scope = sandbox_auditor.SCOPE

    def audits(self) -> list[tuple[TaskContract, HiddenTestSuite]]:
        return [
            (
                TaskContract.model_validate(item["contract"]),
                HiddenTestSuite.model_validate(item["hidden_tests"]),
            )
            for item in self.inbox()["audits"]
            if item["hidden_tests"] is not None
        ]

    def audit(self, contract: TaskContract, hidden: HiddenTestSuite) -> VerificationReceipt:
        assert isinstance(self.core, sandbox_auditor.SandboxAuditor)
        return self.core.audit(contract, hidden)

    def submit_verdict(self, receipt: VerificationReceipt) -> dict[str, Any]:
        return self.send(Action.SUBMIT_VERDICT, {"receipt": receipt.model_dump(mode="json")})
