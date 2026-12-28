"""What the trust layer needs from storage and keys, and what it offers in return.

Concrete classes match these Protocols structurally and do not inherit. Each docstring
names the implementation.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from sqlite3 import Row
from typing import Any, Protocol

from src.core.models import (
    LedgerEntry,
    LedgerKind,
    LedgerVerification,
    LessonContract,
    LessonDraft,
    ReputationChange,
    ReviewOutcome,
    ReviewSubmission,
    SettlementResult,
    StakeQuote,
    SybilReport,
    TaskContract,
    TaskSpec,
    VouchPolicy,
    VouchRecord,
)

Clock = Callable[[], float]  # unix seconds; `time.time` in production, a fake in tests
AbortCheck = Callable[[], None]  # raises to stop a running sandbox


class DatabaseAPI(Protocol):
    """`Database(path: Path | str)` in src/storage/db.py. ":memory:" is allowed.

    One connection (check_same_thread=False) behind an RLock, WAL mode for files.
    `transaction()` is re-entrant: only the outermost level runs BEGIN IMMEDIATE and
    COMMIT, and an exception rolls the whole thing back. `execute` outside a
    transaction commits on its own.
    """

    def transaction(self) -> AbstractContextManager[None]: ...
    def execute(self, sql: str, params: Sequence[Any] = ()) -> None: ...
    def query(self, sql: str, params: Sequence[Any] = ()) -> list[Row]: ...
    def one(self, sql: str, params: Sequence[Any] = ()) -> Row | None: ...
    def close(self) -> None: ...


class KeyPairAPI(Protocol):
    """`KeyPair` in src/crypto/identity.py, with `KeyPair.generate()`."""

    @property
    def public_key_hex(self) -> str: ...
    @property
    def did(self) -> str: ...
    def sign(self, payload: Mapping[str, Any]) -> str: ...


class KeyStoreAPI(Protocol):
    """`KeyStore(directory: Path | None)` in src/crypto/identity.py.

    None keeps keys in memory (tests). Files are PEM, mode 0600, in a 0700 directory.
    """

    def load_or_create(self, name: str) -> KeyPairAPI: ...
    def wipe(self) -> None: ...


class LedgerAPI(Protocol):
    """`Ledger(db, network_key, clock=time.time)` in src/storage/ledger.py.

    Each append also stores a network-signed head (seq + hash) in `meta`, which is how
    `verify_chain_integrity` detects rows deleted from the end.
    """

    def append(
        self, kind: LedgerKind, actor: str, subject: str, payload: Mapping[str, Any]
    ) -> LedgerEntry: ...
    def entries(
        self,
        after_seq: int = 0,
        limit: int | None = None,
        kinds: Iterable[LedgerKind] | None = None,
    ) -> list[LedgerEntry]: ...
    def head(self) -> LedgerEntry | None: ...
    def verify_chain_integrity(self) -> LedgerVerification: ...


class TrustEngineAPI(Protocol):
    """`TrustEngine(db, ledger, network_key, clock=time.time)` in src/trust/engine.py.

    Owns every reputation number and writes its own ledger entries. It never changes
    agent status: it returns who should be quarantined, and the network does it.
    """

    def init_agent(
        self, agent_id: str, owner_id: str, genesis_reputation: float | None = None
    ) -> None: ...

    # reads
    def reputation(self, agent_id: str) -> float: ...
    def effective_reputation(self, agent_id: str) -> float: ...
    def reliability_rate(self, agent_id: str) -> float: ...
    def review_weight(self, agent_id: str) -> float: ...
    def locked_bond(self, agent_id: str) -> float: ...
    def free_bond(self, agent_id: str) -> float: ...
    def bond_capacity(self, agent_id: str) -> float: ...
    def is_qualified_verifier(self, contract: TaskContract, verifier_id: str) -> bool: ...
    def active_vouches(self, newcomer_id: str | None = None) -> list[VouchRecord]: ...
    def all_vouches(self) -> list[VouchRecord]: ...
    def is_sybil_flagged(self, agent_id: str) -> bool: ...

    # writes
    def lock_bond(self, contract_id: str, agent_id: str, amount: float) -> None: ...
    def release_bond(self, contract_id: str) -> None: ...
    def settle_success(self, contract: TaskContract) -> SettlementResult: ...
    def settle_fraud(
        self, contract: TaskContract, reason: str, *, lenient: bool = False
    ) -> SettlementResult: ...
    def submit_review(self, review: ReviewSubmission) -> ReviewOutcome: ...
    def vouch(self, voucher_id: str, newcomer_id: str, collateral: float) -> VouchRecord: ...
    def set_vouch_policy(self, policy: VouchPolicy) -> VouchPolicy: ...
    def vouch_policy(self, voucher_id: str) -> VouchPolicy: ...
    def quote_stake(self, agent_id: str, spec: TaskSpec) -> StakeQuote: ...
    def punish_auditor(self, agent_id: str, reason: str) -> ReputationChange: ...
    def tick(self) -> None: ...
    def detect_sybil_clusters(self) -> list[SybilReport]: ...


class LessonStrategy(Protocol):
    """The LLM hook (src/agents/base.py). The default is a deterministic local engine."""

    def produce(self, lesson: LessonContract) -> LessonDraft: ...
