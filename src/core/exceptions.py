"""Domain errors. Each protocol defence raises its own type, so tests and attack
reports can assert *which* defence fired rather than matching on text."""


class VeriMeshError(Exception):
    """Base class. `code` is a stable identifier used in the ledger and the API."""

    code = "verimesh_error"


class SignatureError(VeriMeshError):
    """A signature, DID, or pinned key does not match the payload."""

    code = "signature_invalid"


class ReplayAttackError(VeriMeshError):
    """The nonce was already used, or the timestamp is outside the valid window."""

    code = "replay_detected"


class UnknownAgentError(VeriMeshError):
    code = "unknown_agent"


class RegistrationError(VeriMeshError):
    """The agent ID is taken by another key, or the owner is unknown."""

    code = "registration_refused"


class LeaseRevokedError(VeriMeshError):
    """The agent's capability lease is missing, expired, or revoked."""

    code = "lease_revoked"


class KillSwitchActiveError(VeriMeshError):
    code = "kill_switch_active"


class ScopeViolationError(VeriMeshError):
    """The action, tool, or risk tier is outside the agent's effective scope."""

    code = "scope_violation"


class RateLimitError(VeriMeshError):
    code = "rate_limited"


class EscrowGateError(VeriMeshError):
    """A review is not backed by a settled, network-signed, staked task receipt."""

    code = "escrow_gate"


class SybilClusterError(VeriMeshError):
    """The reviewer and target belong to a flagged collusion ring."""

    code = "sybil_cluster"


class InsufficientBondError(VeriMeshError):
    code = "insufficient_bond"


class VouchError(VeriMeshError):
    code = "vouch_refused"


class ContractStateError(VeriMeshError):
    """The contract is not in the right state, or the sender is not the right party."""

    code = "contract_state"


class SeparationOfDutiesError(VeriMeshError):
    """The verifier shares an owner with the worker, or is the worker."""

    code = "separation_of_duties"


class StandingError(VeriMeshError):
    """The requester or verifier lacks the reputation to put someone else's bond at risk."""

    code = "standing_required"


class NoEligibleAgentError(VeriMeshError):
    code = "no_eligible_agent"


class FraudProofRejectedError(VeriMeshError):
    """The network replayed the counterexample and could not reproduce the failure."""

    code = "fraud_proof_rejected"


class ScenarioNotRunError(VeriMeshError):
    """An attack never got far enough to be tested, so there is nothing to report."""

    code = "scenario_not_run"


class SandboxError(VeriMeshError):
    """The sandbox itself failed. This is never the worker's fault, so never a slash."""

    code = "sandbox_error"
