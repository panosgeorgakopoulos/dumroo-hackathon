"""The front door. Every agent action arrives as a signed envelope through `submit()`."""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from typing import Any

from src.agents.base import BaseAgent
from src.core.exceptions import RegistrationError, UnknownAgentError, VeriMeshError
from src.core.interfaces import Clock, DatabaseAPI, KeyStoreAPI
from src.core.models import (
    Action,
    AgentCard,
    AgentStatus,
    AgentView,
    LedgerEntry,
    LedgerKind,
    NetworkSnapshot,
    ReviewEdge,
    ReviewOutcome,
    ReviewSubmission,
    SettlementResult,
    SignedEnvelope,
    TaskContract,
    VouchPolicy,
    WorkflowResult,
)
from src.crypto.identity import NonceCache, verify_envelope
from src.integrity.desk import IntegrityDesk
from src.network import payloads, workflow
from src.network.control import ControlPlane
from src.network.discovery import DiscoveryEngine
from src.network.orchestrator import Orchestrator
from src.network.registry import AgentRegistry
from src.storage.ledger import Ledger
from src.trust.engine import TrustEngine

NETWORK_KEY_META = "network_public_key"


class VeriMeshNetwork:
    def __init__(self, db: DatabaseAPI, keystore: KeyStoreAPI, clock: Clock = time.time) -> None:
        self.db = db
        self.keystore = keystore
        self.clock = clock
        network_key = keystore.load_or_create("network")
        self.network_public_key = network_key.public_key_hex
        self._pin_network_key()
        self.ledger = Ledger(db, network_key, clock)
        self.trust = TrustEngine(db, self.ledger, network_key, clock)
        self.registry = AgentRegistry(db, self.ledger, clock)
        self.control = ControlPlane(db, self.ledger, self.registry, clock)
        self.discovery = DiscoveryEngine(
            db, self.ledger, self.registry, self.trust, self.control, clock
        )
        self._agents: dict[str, BaseAgent] = {}
        self.orchestrator = Orchestrator(
            db, self.ledger, self.registry, self.trust, self.control, self.discovery, clock,
            network_key, self._agents,
        )  # fmt: skip
        self.integrity = IntegrityDesk(self, network_key)
        self._nonces = NonceCache(db, clock)

    # --- membership ----------------------------------------------------------

    def join(self, agent: BaseAgent, genesis_reputation: float | None = None) -> AgentCard:
        """Register a new agent, or reattach one whose keys match what is pinned."""
        agent.clock = self.clock
        if not self._already_registered(agent):
            self._register(agent.make_card(), agent.owner_key.public_key_hex, genesis_reputation)
        agent.network = self
        self._agents[agent.agent_id] = agent
        return self.registry.card(agent.agent_id)

    def register_card(
        self, card: AgentCard, owner_public_key: str, genesis: float | None = None
    ) -> None:
        """Register a signed card. `genesis` grants starting reputation to a new agent.

        Only in-process operator code may supply `genesis`, never a client request.
        """
        self._register(card, owner_public_key, genesis)

    def agent(self, agent_id: str) -> BaseAgent:
        if agent_id not in self._agents:
            raise UnknownAgentError(f"agent '{agent_id}' is not running in this process")
        return self._agents[agent_id]

    def has_agent(self, agent_id: str) -> bool:
        """Is it running in this process? For "does it exist at all", see `is_registered`."""
        return agent_id in self._agents

    def is_registered(self, agent_id: str) -> bool:
        return self.registry.has(agent_id)

    def card(self, agent_id: str) -> AgentCard:
        return self.registry.card(agent_id)

    def _already_registered(self, agent: BaseAgent) -> bool:
        return (
            self.registry.has(agent.agent_id)
            and self.registry.public_key(agent.agent_id) == agent.key.public_key_hex
            and self.registry.owner_public_key(agent.owner_id) == agent.owner_key.public_key_hex
        )

    def _register(self, card: AgentCard, owner_key: str, genesis: float | None) -> None:
        is_new = not self.registry.has(card.agent_id)
        self.registry.register(card, owner_key)
        if is_new:  # an update must never hand a quarantined agent a fresh lease
            with self.db.transaction():
                self.trust.init_agent(card.agent_id, card.owner_id, genesis)
                self.control.issue_lease(card.agent_id)

    def _pin_network_key(self) -> None:
        with self.db.transaction():
            row = self.db.one("SELECT value FROM meta WHERE key = ?", (NETWORK_KEY_META,))
            if row is None:
                self.db.execute(
                    "INSERT INTO meta (key, value) VALUES (?, ?)",
                    (NETWORK_KEY_META, self.network_public_key),
                )
            elif row["value"] != self.network_public_key:
                raise RegistrationError(
                    "the keys do not match this database; reset the network to start over"
                )

    # --- the pipeline --------------------------------------------------------

    def submit(self, envelope: SignedEnvelope) -> Any:
        try:
            self._authenticate(envelope)
            tools, risk = self.orchestrator.requirements(envelope.action, envelope.payload)
            self.control.authorize(
                envelope.sender_id, envelope.action, envelope.lease_id, tools, risk
            )
            self.trust.tick()
            return self._dispatch(envelope)
        except VeriMeshError as error:
            self._log_rejection(envelope, error)
            raise

    def _authenticate(self, envelope: SignedEnvelope) -> None:
        verify_envelope(envelope, self.registry.public_key(envelope.sender_id))
        self._nonces.consume(envelope.sender_id, envelope.nonce, envelope.timestamp)

    def _log_rejection(self, envelope: SignedEnvelope, error: VeriMeshError) -> None:
        # The sender is only a claim here, so nobody's reputation may change.
        self.ledger.append(
            LedgerKind.SECURITY_REJECTED,
            "network",
            envelope.sender_id,
            {
                "claimed_sender": envelope.sender_id,
                "action": envelope.action.value,
                "error": error.code,
                "reason": str(error),
            },
        )

    def _dispatch(self, envelope: SignedEnvelope) -> Any:
        sender = envelope.sender_id
        message = payloads.parse(envelope.action, envelope.payload)
        work = self.orchestrator
        match envelope.action:
            case Action.DISCOVER:
                return self.discovery.discover(sender, message.spec)
            case Action.OPEN_CONTRACT:
                return work.open_contract(sender, message)
            case Action.ACCEPT_CONTRACT:
                return work.accept(sender, message.contract_id)
            case Action.SUBMIT_WORK:
                return work.submit_work(sender, message.contract_id, message.artifact)
            case Action.ASSIGN_VERIFIER:
                return work.assign_verifier(
                    sender, message.contract_id, message.verifier_id, message.hidden_tests
                )
            case Action.SUBMIT_VERDICT:
                return self._settle(sender, message)
            case Action.SUBMIT_REVIEW:
                review = ReviewSubmission(reviewer_id=sender, **dict(message))
                return self._while_live(sender, lambda: self._review(review))
            case Action.VOUCH:
                return self._while_live(
                    sender,
                    lambda: self.trust.vouch(sender, message.newcomer_id, message.collateral),
                )
            case Action.POST:
                return self._while_live(sender, lambda: self._post(sender, message.text))
            case Action.BID:
                return self._while_live(sender, lambda: self._bid(sender, message))
            case Action.SET_VOUCH_POLICY:
                policy = VouchPolicy(voucher_id=sender, **dict(message))
                return self._while_live(sender, lambda: self.trust.set_vouch_policy(policy))

    def _while_live(self, sender: str, write: Callable[[], Any]) -> Any:
        """A human stop can land just after the guard: check again with the write."""
        with self.db.transaction():
            self.control.check_live(sender)
            return write()

    def _settle(self, sender: str, message: payloads.SubmitVerdict) -> SettlementResult:
        result = self.orchestrator.submit_verdict(sender, message.receipt)
        self._quarantine(result.quarantine, f"fraud proven on contract {result.contract_id}")
        self.integrity.after_verdict(sender, message.receipt.receipt_id)
        return result

    def _review(self, review: ReviewSubmission) -> ReviewOutcome:
        self.control.check_live(review.target_id)  # praise must not lift a stopped agent
        outcome = self.trust.submit_review(review)
        if outcome.sybil_report and outcome.sybil_report.flagged:
            self._quarantine(outcome.sybil_report.members, "member of a fake-review ring")
        return outcome

    def _post(self, sender: str, text: str) -> LedgerEntry:
        return self.ledger.append(LedgerKind.POST, sender, sender, {"text": text})

    def _bid(self, sender: str, bid: payloads.Bid) -> LedgerEntry:
        """An offer to work. It is public and promises nothing: discovery still decides."""
        return self.ledger.append(LedgerKind.BID, sender, bid.topic, bid.model_dump())

    def _quarantine(self, agent_ids: Sequence[str], reason: str) -> None:
        for agent_id in agent_ids:
            if self.control.status(agent_id) is not AgentStatus.QUARANTINED:
                self.control.quarantine(agent_id, reason, operator="network")

    # --- humans and observers ------------------------------------------------

    def contract(self, contract_id: str) -> TaskContract:
        return self.orchestrator.contract(contract_id)

    def run_teamwork(
        self,
        topic: str,
        *,
        preferred_capabilities: Sequence[str] = (),
        pace_seconds: float = 0.0,
        on_step: Callable[[str], None] | None = None,
    ) -> WorkflowResult:
        return workflow.run_teamwork(self, topic, preferred_capabilities, pace_seconds, on_step)

    def engage_kill_switch(self, reason: str) -> None:
        self.control.engage_kill_switch(reason)
        self.orchestrator.halt_open(f"kill switch: {reason}")

    def release_kill_switch(self) -> None:
        self.control.release_kill_switch()

    def snapshot(self) -> NetworkSnapshot:
        with self.db.transaction():  # one consistent moment
            head = self.ledger.head()
            return NetworkSnapshot(
                kill_switch_active=self.control.kill_switch_active(),
                kill_switch_reason=self.control.kill_switch_reason(),
                agents=[self._view(card) for card in self.registry.cards()],
                vouches=self.trust.all_vouches(),
                review_edges=self._review_edges(),
                ledger_head_seq=head.seq if head else 0,
                ledger_head_hash=head.entry_hash if head else "",
                network_public_key=self.network_public_key,
            )

    def _view(self, card: AgentCard) -> AgentView:
        agent_id = card.agent_id
        scope = self.control.effective_scope(agent_id)
        return AgentView(
            card=card,
            status=self.control.status(agent_id),
            status_reason=self.control.status_reason(agent_id),
            reputation=self.trust.reputation(agent_id),
            effective_reputation=self.trust.effective_reputation(agent_id),
            reliability_rate=self.trust.reliability_rate(agent_id),
            review_weight=self.trust.review_weight(agent_id),
            locked_bond=self.trust.locked_bond(agent_id),
            open_contracts=self.discovery.open_contracts(agent_id),
            lease=self.control.active_lease(agent_id),
            effective_scope=scope,
            scope_narrowed=scope != card.scope,
            signature_valid=self.registry.signature_valid(card),
        )

    def _review_edges(self) -> list[ReviewEdge]:
        rows = self.db.query(
            "SELECT reviewer_id, target_id, COUNT(*) AS count, MAX(nullified) AS nullified "
            "FROM reviews GROUP BY reviewer_id, target_id ORDER BY reviewer_id, target_id"
        )
        return [ReviewEdge(**dict(row)) for row in rows]

    def close(self) -> None:
        self.db.close()
