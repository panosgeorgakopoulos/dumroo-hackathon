"""Shared data contracts. Everything that crosses a module boundary is defined here."""

from __future__ import annotations

from enum import IntEnum, StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

MAX_LESSON_CHARS = 20_000  # lesson text comes from other agents: bound the work it can cause


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- Enumerations ------------------------------------------------------------


class RiskTier(IntEnum):
    READ_ONLY = 0
    PRODUCE_CONTENT = 1
    EXECUTE_SANDBOXED = 2
    PRIVILEGED = 3


class Action(StrEnum):
    """Everything an agent can ask the network to do. Payloads: see ARCHITECTURE.md."""

    DISCOVER = "discover"
    OPEN_CONTRACT = "open_contract"
    ACCEPT_CONTRACT = "accept_contract"
    SUBMIT_WORK = "submit_work"
    ASSIGN_VERIFIER = "assign_verifier"
    SUBMIT_VERDICT = "submit_verdict"
    SUBMIT_REVIEW = "submit_review"
    VOUCH = "vouch"
    POST = "post"
    BID = "bid"
    SET_VOUCH_POLICY = "set_vouch_policy"


class AgentStatus(StrEnum):
    ACTIVE = "active"
    QUARANTINED = "quarantined"
    REVOKED = "revoked"  # lease revoked by a human, without a fraud finding


class ContractStatus(StrEnum):
    OPEN = "open"
    ACCEPTED = "accepted"
    SUBMITTED = "submitted"
    SETTLED = "settled"
    FAILED = "failed"
    HALTED = "halted"  # stopped by a human or a lost lease: bond returned, no slash


class Verdict(StrEnum):
    PASS = "PASS"
    FRAUD_PROOF = "FRAUD_PROOF"


class VouchStatus(StrEnum):
    ACTIVE = "active"
    BURNED = "burned"


class LedgerKind(StrEnum):
    GENESIS = "genesis"
    OWNER_REGISTERED = "owner_registered"
    AGENT_REGISTERED = "agent_registered"
    LEASE_ISSUED = "lease_issued"
    LEASE_REVOKED = "lease_revoked"
    DISCOVERY = "discovery"
    CONTRACT_OPENED = "contract_opened"
    BOND_LOCKED = "bond_locked"
    BOND_RELEASED = "bond_released"
    WORK_SUBMITTED = "work_submitted"
    VERIFIER_ASSIGNED = "verifier_assigned"
    VERIFICATION = "verification"
    FRAUD_PROOF = "fraud_proof"
    SETTLED = "settled"
    REPUTATION = "reputation"
    REVIEW = "review"
    VOUCH = "vouch"
    SLASH = "slash"
    SYBIL_FLAGGED = "sybil_flagged"
    SECURITY_REJECTED = "security_rejected"
    FAILOVER = "failover"
    KILL_SWITCH = "kill_switch"
    QUARANTINE = "quarantine"
    RESTORE = "restore"
    SCOPE_CHANGED = "scope_changed"
    POST = "post"
    WORKFLOW = "workflow"
    ATTACK_REPORT = "attack_report"
    BLIND_AUDIT = "blind_audit"
    SEMANTIC_AUDIT = "semantic_audit"
    CANARY = "canary"
    VOUCH_POLICY = "vouch_policy"
    BID = "bid"


# --- Identity and permissions ------------------------------------------------


class PermissionScope(Model):
    allowed_tools: list[str]
    permitted_actions: list[Action]
    max_risk_tier: RiskTier
    rate_limit_per_minute: int = Field(ge=0)


class ScopeOverride(Model):
    """A human restriction. `None` leaves the card's value. It can only narrow."""

    allowed_tools: list[str] | None = None
    permitted_actions: list[Action] | None = None
    max_risk_tier: RiskTier | None = None
    rate_limit_per_minute: int | None = Field(default=None, ge=0)


class AgentCard(Model):
    """A2A-style card: signed by the agent, countersigned by its owner."""

    agent_id: str
    did: str
    public_key: str  # hex Ed25519
    owner_id: str
    display_name: str
    description: str
    capabilities: list[str]
    scope: PermissionScope
    max_concurrent_tasks: int = Field(default=1, ge=1)
    issued_at: float
    agent_signature: str = ""
    owner_signature: str = ""

    def signing_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude={"agent_signature", "owner_signature"})


class CapabilityLease(Model):
    lease_id: str
    agent_id: str
    issued_at: float
    expires_at: float
    active: bool = True
    revoked_reason: str | None = None


class SignedEnvelope(Model):
    """The only way an agent can act on the network."""

    sender_id: str
    action: Action
    payload: dict[str, Any]
    audience: str
    lease_id: str
    nonce: str
    timestamp: float
    signature: str = ""

    def signing_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude={"signature"})


# --- Discovery ---------------------------------------------------------------


class TaskSpec(Model):
    task_type: str  # "author_lesson" | "audit_lesson" | "micro"
    topic: str
    required_capabilities: list[str]
    preferred_capabilities: list[str] = []
    required_tools: list[str] = []
    required_actions: list[Action] = []
    max_risk_tier: RiskTier = RiskTier.PRODUCE_CONTENT  # cards asking for more are over-scoped
    min_trust_score: float = 0.0
    bond: float = 0.0
    exclude_owner_ids: list[str] = []  # separation of duties
    exclude_agent_ids: list[str] = []


class CandidateScore(Model):
    agent_id: str
    owner_id: str
    eligible: bool
    exclusion_reasons: list[str] = []  # e.g. "OWNER_CONFLICT: shares owner X"
    capability_fit: float = 0.0
    reputation: float = 0.0
    effective_reputation: float = 0.0  # includes vouch lift
    reliability_rate: float = 0.0
    bond_capacity: float = 0.0
    composite: float = 0.0
    vouched_by: list[str] = []


class DiscoveryDecision(Model):
    decision_id: str
    requester_id: str
    spec: TaskSpec
    candidates: list[CandidateScore]  # eligible first, best first
    chosen_agent_id: str | None
    rationale: str  # human-readable "why B over C and D"
    decided_at: float


# --- Work --------------------------------------------------------------------


class TestCase(Model):
    __test__ = False  # stop pytest collecting this class

    name: str
    args: list[Any]  # JSON-safe positional arguments
    expected: Any


class HiddenTestSuite(Model):
    """Sent to the auditor only. The author sees just the commitment hash."""

    salt: str
    tests: list[TestCase]


class LessonContract(Model):
    topic: str
    title: str
    learning_objectives: list[str]
    function_name: str
    signature_spec: str
    edge_case_requirements: list[str]
    public_tests: list[TestCase]
    hidden_tests_commitment: str  # sha256 of the canonical HiddenTestSuite


class LessonDraft(Model):
    """What a LessonStrategy (deterministic or LLM) returns."""

    lesson_markdown: str = Field(max_length=MAX_LESSON_CHARS)
    reference_code: str
    exercises: list[str]


class LessonArtifact(Model):
    contract_id: str
    author_id: str
    topic: str
    lesson_markdown: str = Field(max_length=MAX_LESSON_CHARS)
    reference_code: str
    exercises: list[str]
    status: str = "completed"
    artifact_hash: str = ""  # sha256 of content_payload()

    def content_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude={"artifact_hash"})


class TaskContract(Model):
    contract_id: str
    workflow_id: str | None = None
    requester_id: str
    worker_id: str
    verifier_id: str | None = None
    spec: TaskSpec
    lesson: LessonContract | None = None
    decision_id: str | None = None  # None means a direct hire, without discovery
    replaces_contract_id: str | None = None  # failover lineage
    bond: float = 0.0
    status: ContractStatus = ContractStatus.OPEN
    artifact: LessonArtifact | None = None
    opened_at: float
    closed_at: float | None = None


# --- Verification ------------------------------------------------------------


class TestResult(Model):
    __test__ = False

    name: str
    hidden: bool
    passed: bool
    expected: Any = None
    observed: Any = None
    error: str | None = None


class FraudProof(Model):
    """Evidence anyone can replay: either forbidden code, or a failing test case."""

    contract_id: str
    accused_id: str
    artifact_hash: str
    kind: str  # "failing_test" | "unsafe_code"
    violations: list[str] = []
    counterexample: TestCase | None = None
    observed: Any = None
    error: str | None = None


class VerificationReceipt(Model):
    """Signed by the auditor."""

    receipt_id: str
    contract_id: str
    auditor_id: str
    artifact_hash: str
    verdict: Verdict
    safety_violations: list[str] = []
    test_results: list[TestResult] = []
    isolation_layers: list[str] = []
    duration_ms: float = 0.0
    fraud_proof: FraudProof | None = None
    issued_at: float
    signature: str = ""

    def signing_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude={"signature"})


class TaskReceipt(Model):
    """Signed by the network at settlement. Without one, nobody can post a review."""

    receipt_id: str
    contract_id: str
    requester_id: str
    worker_id: str
    verifier_id: str
    verdict: Verdict
    stake: float
    verifier_qualified: bool
    settled_at: float
    network_signature: str = ""

    def signing_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude={"network_signature"})


# --- Trust -------------------------------------------------------------------


class ReputationChange(Model):
    agent_id: str
    before: float
    after: float
    nominal_delta: float  # before clamping to [0, 100]
    reason: str


class VrfDraw(Model):
    """A blind draw anyone can check: `proof` signs (task_id, epoch_seed), output = sha256(proof)."""

    task_id: str
    epoch_seed: str
    public_key: str
    proof: str
    output: str
    pool: list[str]  # eligible agents, sorted
    chosen: list[str]


class ClaimStatus(StrEnum):
    SUPPORTED = "supported"
    CONTRADICTED = "contradicted"
    UNVERIFIED = "unverified"  # the engine has no way to check this kind of claim


class ClaimCheck(Model):
    claim: str  # the sentence, as written in the lesson
    kind: str  # "complexity" | "precondition" | "control_flow" | "edge_case" | "behaviour"
    status: ClaimStatus
    evidence: str
    counterexample: TestCase | None = None  # an input whose real output disproves the claim
    observed: Any = None


class SemanticReport(Model):
    engine: str
    status: ClaimStatus  # CONTRADICTED if any claim is; else SUPPORTED if any is
    claims: list[ClaimCheck] = []


class AuditVote(Model):
    auditor_id: str
    source: str  # "assigned" | "blind" | "network"
    verdict: Verdict
    receipt_id: str | None = None


class DualVerificationReceipt(Model):
    """Both tracks of one audit, signed by the network."""

    receipt_id: str
    contract_id: str
    artifact_hash: str
    code_status: Verdict
    semantic_status: ClaimStatus
    final_verdict: Verdict
    draw: VrfDraw | None = None
    votes: list[AuditVote] = []
    semantic: SemanticReport | None = None
    issued_at: float
    network_signature: str = ""

    def signing_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude={"network_signature"})


class CanaryResult(Model):
    canary_id: str
    auditor_id: str
    truth: Verdict
    observed: Verdict
    caught: bool  # the auditor got a known answer wrong
    mutant: str | None = None
    changes: list[ReputationChange] = []


class StakeQuote(Model):
    """What one agent must put at risk for one task, and why."""

    agent_id: str
    base: float
    amount: float
    multiplier: float
    reasons: list[str]


class VouchPolicy(Model):
    voucher_id: str
    max_proteges: int = Field(default=3, ge=0, le=10)
    max_at_risk: float = Field(default=45.0, ge=0.0, le=100.0)


class SettlementResult(Model):
    contract_id: str
    verdict: Verdict
    receipt: TaskReceipt
    changes: list[ReputationChange]
    quarantine: list[str] = []  # agents the control plane must now quarantine
    dual: DualVerificationReceipt | None = None


class ReviewSubmission(Model):
    reviewer_id: str
    target_id: str
    contract_id: str
    stars: int = Field(ge=1, le=5)
    comment: str = ""


class SybilReport(Model):
    members: list[str]
    flagged: bool
    internal_reviews: int
    density: float
    reciprocity: float
    conductance: float
    owner_concentration: float
    median_stake: float
    qualified_receipt_share: float
    reasons: list[str]
    nullified_gain: float = 0.0
    changes: list[ReputationChange] = []


class ReviewOutcome(Model):
    review: ReviewSubmission
    weight: float
    raw_delta: float
    applied_delta: float
    capped: bool
    change: ReputationChange
    sybil_report: SybilReport | None = None  # set when this review exposed a ring


class VouchRecord(Model):
    vouch_id: str
    voucher_id: str
    newcomer_id: str
    collateral: float
    status: VouchStatus = VouchStatus.ACTIVE
    created_at: float


# --- Ledger ------------------------------------------------------------------


class LedgerEntry(Model):
    seq: int
    timestamp: float
    kind: LedgerKind
    actor: str
    subject: str
    payload: dict[str, Any]
    prev_hash: str
    entry_hash: str


class LedgerVerification(Model):
    ok: bool
    entries: int
    head_hash: str
    first_bad_seq: int | None = None
    reason: str = "chain intact"


class SignedTreeHead(Model):
    """The network's signature over the whole log at one size."""

    tree_size: int
    root_hash: str
    head_hash: str  # entry_hash of the last entry, tying the tree to the chain
    timestamp: float
    signature: str = ""

    def signing_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude={"signature"})


class ProofStep(Model):
    side: str  # "left" | "right": where the sibling sits
    hash: str


class InclusionProof(Model):
    """Everything needed to check one entry without trusting the server."""

    entry: LedgerEntry
    preimage: str  # canonical JSON text whose sha256 is entry.entry_hash
    leaf_hash: str  # sha256(0x00 || entry_hash bytes)
    path: list[ProofStep]  # parent = sha256(0x01 || left || right)
    tree_head: SignedTreeHead
    tree_head_payload: str  # canonical JSON text covered by tree_head.signature
    network_public_key: str


# --- Red-team arena ----------------------------------------------------------


class ArenaParams(Model):
    sybil_count: int = Field(default=6, ge=2, le=12)
    collusion_size: int = Field(default=3, ge=1, le=6)  # newcomers a trusted pair tries to lift
    canary_rate: float = Field(default=0.2, ge=0.0, le=1.0)
    bug_subtlety: float = Field(default=0.6, ge=0.0, le=1.0)


class ArenaMetric(Model):
    key: str
    label: str
    value: float
    unit: str = ""  # "", "%", "rep", "s"
    good: bool | None = None  # None means neutral


class MonteCarloReport(Model):
    params: ArenaParams
    trials: int
    seed: int
    model: str  # one sentence: which rules are real, what is simulated
    survival_rate: float  # share of trials where an attacker ends above its start and unflagged
    ci95: list[float]  # [low, high]
    metrics: list[ArenaMetric]
    histogram: list[int]  # best attacker's final reputation, ten bins from 0 to 100
    duration_ms: float


# --- Results shown to humans -------------------------------------------------


class WorkflowResult(Model):
    workflow_id: str
    topic: str
    success: bool
    halted: bool = False
    error: str | None = None  # exception `code` when not successful
    message: str = ""
    architect_id: str
    author_id: str | None = None  # the author whose work was accepted
    auditor_id: str | None = None
    decisions: list[DiscoveryDecision] = []
    contracts: list[TaskContract] = []
    receipts: list[VerificationReceipt] = []
    settlements: list[SettlementResult] = []
    reviews: list[ReviewOutcome] = []
    artifact: LessonArtifact | None = None
    lineage: list[str] = []  # human-readable steps, including failover
    failovers: int = 0


class AttackVector(Model):
    name: str
    attempted: str
    expected_defense: str  # exception code, or "none" when we expect no defence
    observed: str  # exception code or outcome actually seen
    network_response: str
    blocked: bool  # computed from what happened, never hard-coded


class AttackReport(Model):
    attack: str
    attacker_id: str
    attempted: str
    network_response: str
    vectors: list[AttackVector]
    reputation_before: dict[str, float]
    reputation_after: dict[str, float]
    defended: bool  # all(vector.blocked)
    evidence: dict[str, Any] = {}
    evidence_hash: str = ""  # sha256 of canonical evidence
    ledger_seqs: list[int] = []  # first and last ledger entries produced by the run
    mitigation: str | None = None  # filled in for honest failures


class AgentView(Model):
    card: AgentCard
    status: AgentStatus
    status_reason: str | None = None
    reputation: float
    effective_reputation: float
    reliability_rate: float
    review_weight: float
    locked_bond: float
    open_contracts: int
    lease: CapabilityLease | None
    effective_scope: PermissionScope
    scope_narrowed: bool
    signature_valid: bool


class ReviewEdge(Model):
    reviewer_id: str
    target_id: str
    count: int
    nullified: bool


class NetworkSnapshot(Model):
    kill_switch_active: bool
    kill_switch_reason: str | None
    agents: list[AgentView]
    vouches: list[VouchRecord]
    review_edges: list[ReviewEdge]
    ledger_head_seq: int
    ledger_head_hash: str
    network_public_key: str


class ArenaLiveReport(Model):
    """A tuned attack run for real, through the front door of the live network."""

    params: ArenaParams
    reports: list[AttackReport]
    canaries: list[CanaryResult] = []
    metrics: list[ArenaMetric]
    key_seqs: list[int]  # ledger entries worth opening in the proof inspector
    defended: bool
