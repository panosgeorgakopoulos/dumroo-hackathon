"""The humans' controls: kill switch, leases, quarantine, scopes and rate limits.

All state lives in SQLite, so a second process (or thread) sees a change at once.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Sequence

from src.core.config import LEASE_TTL_SECONDS
from src.core.exceptions import (
    KillSwitchActiveError,
    LeaseRevokedError,
    RateLimitError,
    ScopeViolationError,
)
from src.core.interfaces import Clock, DatabaseAPI, LedgerAPI
from src.core.models import (
    Action,
    AgentStatus,
    CapabilityLease,
    LedgerKind,
    PermissionScope,
    RiskTier,
    ScopeOverride,
)
from src.network.registry import AgentRegistry

KILL_SWITCH_KEY = "kill_switch"
RATE_WINDOW_SECONDS = 60.0


def narrow(scope: PermissionScope, override: ScopeOverride) -> PermissionScope:
    """Intersection of a scope and a restriction. Nothing here can add a permission."""
    tools, actions = override.allowed_tools, override.permitted_actions
    tier, rate = override.max_risk_tier, override.rate_limit_per_minute
    return PermissionScope(
        allowed_tools=[t for t in scope.allowed_tools if tools is None or t in tools],
        permitted_actions=[a for a in scope.permitted_actions if actions is None or a in actions],
        max_risk_tier=scope.max_risk_tier if tier is None else min(scope.max_risk_tier, tier),
        rate_limit_per_minute=scope.rate_limit_per_minute
        if rate is None
        else min(scope.rate_limit_per_minute, rate),
    )


class ControlPlane:
    def __init__(
        self,
        db: DatabaseAPI,
        ledger: LedgerAPI,
        registry: AgentRegistry,
        clock: Clock = time.time,
    ) -> None:
        self._db = db
        self._ledger = ledger
        self._registry = registry
        self._clock = clock

    # --- kill switch ---------------------------------------------------------

    def engage_kill_switch(self, reason: str, operator: str = "human:operator") -> None:
        self._set_kill_switch(True, reason, operator)

    def release_kill_switch(self, operator: str = "human:operator") -> None:
        self._set_kill_switch(False, None, operator)

    def kill_switch_active(self) -> bool:
        return self._kill_switch()[0]

    def kill_switch_reason(self) -> str | None:
        return self._kill_switch()[1]

    def _kill_switch(self) -> tuple[bool, str | None]:
        row = self._db.one("SELECT value FROM meta WHERE key = ?", (KILL_SWITCH_KEY,))
        if row is None:
            return False, None
        state = json.loads(row["value"])
        return state["active"], state["reason"]

    def _set_kill_switch(self, active: bool, reason: str | None, operator: str) -> None:
        state = {"active": active, "reason": reason}
        with self._db.transaction():
            self._db.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (KILL_SWITCH_KEY, json.dumps(state)),
            )
            self._ledger.append(LedgerKind.KILL_SWITCH, operator, "network", state)

    # --- leases and status ---------------------------------------------------

    def issue_lease(self, agent_id: str) -> CapabilityLease:
        now = self._clock()
        lease = CapabilityLease(
            lease_id=f"lease-{uuid.uuid4().hex}",
            agent_id=agent_id,
            issued_at=now,
            expires_at=now + LEASE_TTL_SECONDS,
        )
        with self._db.transaction():
            self._end_leases(agent_id, "replaced by a new lease")
            self._db.execute(
                "INSERT INTO leases (lease_id, agent_id, issued_at, expires_at, active) "
                "VALUES (?, ?, ?, ?, 1)",
                (lease.lease_id, agent_id, lease.issued_at, lease.expires_at),
            )
            self._ledger.append(
                LedgerKind.LEASE_ISSUED,
                "network",
                agent_id,
                {"lease_id": lease.lease_id, "expires_at": lease.expires_at},
            )
        return lease

    def active_lease(self, agent_id: str) -> CapabilityLease | None:
        row = self._db.one(
            "SELECT * FROM leases WHERE agent_id = ? AND active = 1 AND expires_at > ?",
            (agent_id, self._clock()),
        )
        return CapabilityLease(**dict(row)) if row else None

    def revoke_lease(self, agent_id: str, reason: str, operator: str = "human:operator") -> None:
        self._registry.card(agent_id)  # unknown agents raise
        with self._db.transaction():
            self._end_leases(agent_id, reason)
            if self.status(agent_id) is AgentStatus.ACTIVE:  # never soften a quarantine
                self._set_status(agent_id, AgentStatus.REVOKED, reason)
            self._ledger.append(LedgerKind.LEASE_REVOKED, operator, agent_id, {"reason": reason})

    def quarantine(self, agent_id: str, reason: str, operator: str = "human:operator") -> None:
        self._registry.card(agent_id)
        with self._db.transaction():
            self._end_leases(agent_id, reason)
            self._set_status(agent_id, AgentStatus.QUARANTINED, reason)
            self._ledger.append(LedgerKind.QUARANTINE, operator, agent_id, {"reason": reason})

    def restore(self, agent_id: str, operator: str = "human:operator") -> CapabilityLease:
        self._registry.card(agent_id)
        with self._db.transaction():
            self._set_status(agent_id, AgentStatus.ACTIVE, None)
            self._ledger.append(LedgerKind.RESTORE, operator, agent_id, {})
            return self.issue_lease(agent_id)

    def status(self, agent_id: str) -> AgentStatus:
        row = self._db.one("SELECT status FROM agent_status WHERE agent_id = ?", (agent_id,))
        return AgentStatus(row["status"]) if row else AgentStatus.ACTIVE

    def status_reason(self, agent_id: str) -> str | None:
        row = self._db.one("SELECT reason FROM agent_status WHERE agent_id = ?", (agent_id,))
        return row["reason"] if row else None

    def is_live(self, agent_id: str) -> bool:
        return self.status(agent_id) is AgentStatus.ACTIVE and bool(self.active_lease(agent_id))

    def _set_status(self, agent_id: str, status: AgentStatus, reason: str | None) -> None:
        self._db.execute(
            "INSERT INTO agent_status (agent_id, status, reason) VALUES (?, ?, ?) "
            "ON CONFLICT(agent_id) DO UPDATE SET status = excluded.status, "
            "reason = excluded.reason",
            (agent_id, status.value, reason),
        )

    def _end_leases(self, agent_id: str, reason: str) -> None:
        self._db.execute(
            "UPDATE leases SET active = 0, revoked_reason = ? WHERE agent_id = ? AND active = 1",
            (reason, agent_id),
        )

    # --- scopes --------------------------------------------------------------

    def tighten_scope(
        self, agent_id: str, override: ScopeOverride, operator: str = "human:operator"
    ) -> PermissionScope:
        """Restrictions accumulate. Only `clear_scope_override` loosens them."""
        card_scope = self._registry.card(agent_id).scope
        with self._db.transaction():
            previous = self._override(agent_id)
            effective = narrow(narrow(card_scope, previous), override)
            stored = ScopeOverride(**effective.model_dump())
            self._db.execute(
                "INSERT INTO scope_overrides (agent_id, override_json) VALUES (?, ?) "
                "ON CONFLICT(agent_id) DO UPDATE SET override_json = excluded.override_json",
                (agent_id, stored.model_dump_json()),
            )
            self._ledger.append(
                LedgerKind.SCOPE_CHANGED,
                operator,
                agent_id,
                {"effective_scope": effective.model_dump(mode="json")},
            )
        return effective

    def clear_scope_override(self, agent_id: str, operator: str = "human:operator") -> None:
        with self._db.transaction():
            self._db.execute("DELETE FROM scope_overrides WHERE agent_id = ?", (agent_id,))
            self._ledger.append(
                LedgerKind.SCOPE_CHANGED, operator, agent_id, {"override": "cleared"}
            )

    def effective_scope(self, agent_id: str) -> PermissionScope:
        return narrow(self._registry.card(agent_id).scope, self._override(agent_id))

    def _override(self, agent_id: str) -> ScopeOverride:
        row = self._db.one(
            "SELECT override_json FROM scope_overrides WHERE agent_id = ?", (agent_id,)
        )
        return ScopeOverride.model_validate_json(row["override_json"]) if row else ScopeOverride()

    # --- the guard -----------------------------------------------------------

    def authorize(
        self,
        agent_id: str,
        action: Action,
        lease_id: str,
        tools: Sequence[str] = (),
        risk_tier: RiskTier = RiskTier.READ_ONLY,
    ) -> None:
        with self._db.transaction():
            self.check_kill_switch()
            self._check_lease(agent_id, lease_id)
            scope = self.effective_scope(agent_id)
            if action not in scope.permitted_actions:
                raise ScopeViolationError(f"{agent_id} may not perform '{action.value}'")
            missing = [tool for tool in tools if tool not in scope.allowed_tools]
            if missing:
                raise ScopeViolationError(f"{agent_id} may not use: {', '.join(missing)}")
            if risk_tier > scope.max_risk_tier:
                raise ScopeViolationError(
                    f"{agent_id} is limited to risk tier {scope.max_risk_tier.value}, "
                    f"this needs {risk_tier.value}"
                )
            self._spend_rate_limit(agent_id, scope.rate_limit_per_minute)

    def check_live(self, agent_id: str) -> None:
        self.check_kill_switch()
        if not self.is_live(agent_id):
            raise LeaseRevokedError(f"{agent_id} no longer holds an active lease")

    def check_kill_switch(self) -> None:
        active, reason = self._kill_switch()
        if active:
            raise KillSwitchActiveError(f"the kill switch is engaged: {reason}")

    def _check_lease(self, agent_id: str, lease_id: str) -> None:
        status = self.status(agent_id)
        if status is not AgentStatus.ACTIVE:
            raise LeaseRevokedError(f"{agent_id} is {status.value}")
        lease = self.active_lease(agent_id)
        if lease is None or lease.lease_id != lease_id:
            raise LeaseRevokedError(f"{agent_id} did not present its current lease")

    def _spend_rate_limit(self, agent_id: str, limit: int) -> None:
        since = self._clock() - RATE_WINDOW_SECONDS
        self._db.execute("DELETE FROM action_log WHERE agent_id = ? AND at <= ?", (agent_id, since))
        row = self._db.one("SELECT COUNT(*) AS n FROM action_log WHERE agent_id = ?", (agent_id,))
        if row and row["n"] >= limit:
            raise RateLimitError(f"{agent_id} exceeded {limit} actions per minute")
        self._db.execute(
            "INSERT INTO action_log (agent_id, at) VALUES (?, ?)", (agent_id, self._clock())
        )
