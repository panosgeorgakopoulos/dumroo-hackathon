"""Who is on the network: owners, their agents' signed cards, and the pinned keys."""

from __future__ import annotations

import time

from src.core.exceptions import RegistrationError, SignatureError, UnknownAgentError
from src.core.interfaces import Clock, DatabaseAPI, LedgerAPI
from src.core.models import AgentCard, LedgerKind
from src.crypto.identity import verify_card


class AgentRegistry:
    def __init__(self, db: DatabaseAPI, ledger: LedgerAPI, clock: Clock = time.time) -> None:
        self._db = db
        self._ledger = ledger
        self._clock = clock

    def register(self, card: AgentCard, owner_public_key: str) -> None:
        """Add an agent, or update its card. Keys are pinned by the first registration."""
        try:
            verify_card(card, owner_public_key)
            with self._db.transaction():
                self._check_pins(card, owner_public_key)
                self._store(card, owner_public_key)
        except (SignatureError, RegistrationError) as error:
            self._ledger.append(
                LedgerKind.SECURITY_REJECTED,
                "network",
                card.agent_id,
                {
                    "claimed_sender": card.agent_id,
                    "action": "register",
                    "error": error.code,
                    "reason": str(error),
                },
            )
            raise

    def has(self, agent_id: str) -> bool:
        return self._db.one("SELECT 1 FROM agents WHERE agent_id = ?", (agent_id,)) is not None

    def card(self, agent_id: str) -> AgentCard:
        row = self._db.one("SELECT card_json FROM agents WHERE agent_id = ?", (agent_id,))
        if row is None:
            raise UnknownAgentError(f"no agent '{agent_id}' is registered")
        return AgentCard.model_validate_json(row["card_json"])

    def cards(self) -> list[AgentCard]:
        rows = self._db.query("SELECT card_json FROM agents ORDER BY agent_id")
        return [AgentCard.model_validate_json(row["card_json"]) for row in rows]

    def public_key(self, agent_id: str) -> str:
        """The pinned key: messages are verified against this, never against the card."""
        row = self._db.one("SELECT public_key FROM agents WHERE agent_id = ?", (agent_id,))
        if row is None:
            raise UnknownAgentError(f"no agent '{agent_id}' is registered")
        return row["public_key"]

    def owner_public_key(self, owner_id: str) -> str | None:
        row = self._db.one("SELECT public_key FROM owners WHERE owner_id = ?", (owner_id,))
        return row["public_key"] if row else None

    def signature_valid(self, card: AgentCard) -> bool:
        owner_key = self.owner_public_key(card.owner_id)
        if owner_key is None or card.public_key != self.public_key(card.agent_id):
            return False
        try:
            verify_card(card, owner_key)
        except SignatureError:
            return False
        return True

    def _check_pins(self, card: AgentCard, owner_public_key: str) -> None:
        pinned_owner = self.owner_public_key(card.owner_id)
        if pinned_owner not in (None, owner_public_key):
            raise RegistrationError(f"owner '{card.owner_id}' is registered with a different key")
        holder = self._db.one(
            "SELECT agent_id FROM agents WHERE public_key = ?", (card.public_key,)
        )
        if holder and holder["agent_id"] != card.agent_id:
            raise RegistrationError(f"that key already belongs to '{holder['agent_id']}'")
        if not self.has(card.agent_id):
            return
        current = self.card(card.agent_id)
        if (current.public_key, current.owner_id) != (card.public_key, card.owner_id):
            raise RegistrationError(f"agent_id '{card.agent_id}' is taken by another key or owner")
        if card.issued_at < current.issued_at:
            raise RegistrationError(f"the card for '{card.agent_id}' is older than the stored one")

    def _store(self, card: AgentCard, owner_public_key: str) -> None:
        now = self._clock()
        if self.owner_public_key(card.owner_id) is None:
            self._db.execute(
                "INSERT INTO owners (owner_id, public_key, registered_at) VALUES (?, ?, ?)",
                (card.owner_id, owner_public_key, now),
            )
            self._ledger.append(
                LedgerKind.OWNER_REGISTERED,
                "network",
                card.owner_id,
                {"public_key": owner_public_key},
            )
        self._db.execute(
            "INSERT INTO agents (agent_id, owner_id, public_key, card_json, registered_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(agent_id) DO UPDATE SET card_json = excluded.card_json",
            (card.agent_id, card.owner_id, card.public_key, card.model_dump_json(), now),
        )
        self._ledger.append(
            LedgerKind.AGENT_REGISTERED,
            card.owner_id,
            card.agent_id,
            {"did": card.did, "capabilities": card.capabilities},
        )
