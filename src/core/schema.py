"""SQLite schema. Rich objects are stored as JSON beside the columns we query on."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL              -- kill switch state, signed ledger head
);

-- registry (src/network/registry.py) ----------------------------------------
CREATE TABLE IF NOT EXISTS owners (
    owner_id TEXT PRIMARY KEY,
    public_key TEXT NOT NULL,
    registered_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS agents (
    agent_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL REFERENCES owners(owner_id),
    public_key TEXT NOT NULL UNIQUE, -- pinned at registration
    card_json TEXT NOT NULL,
    registered_at REAL NOT NULL
);

-- control plane (src/network/control.py) ------------------------------------
CREATE TABLE IF NOT EXISTS agent_status (
    agent_id TEXT PRIMARY KEY,
    status TEXT NOT NULL,
    reason TEXT
);
CREATE TABLE IF NOT EXISTS leases (
    lease_id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    issued_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    active INTEGER NOT NULL,
    revoked_reason TEXT
);
CREATE TABLE IF NOT EXISTS scope_overrides (
    agent_id TEXT PRIMARY KEY,
    override_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS action_log (  -- rate limiting
    agent_id TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_action_log ON action_log(agent_id, at);

-- discovery and orchestration (src/network/) --------------------------------
CREATE TABLE IF NOT EXISTS decisions (
    decision_id TEXT PRIMARY KEY,
    requester_id TEXT NOT NULL,
    decision_json TEXT NOT NULL,
    decided_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS contracts (
    contract_id TEXT PRIMARY KEY,
    workflow_id TEXT,
    requester_id TEXT NOT NULL,
    worker_id TEXT NOT NULL,
    status TEXT NOT NULL,
    contract_json TEXT NOT NULL,
    opened_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_contracts_worker ON contracts(worker_id, status);

-- crypto (src/crypto/identity.py) -------------------------------------------
CREATE TABLE IF NOT EXISTS nonces (
    sender_id TEXT NOT NULL,
    nonce TEXT NOT NULL,
    expires_at REAL NOT NULL,
    PRIMARY KEY (sender_id, nonce)
);

-- trust (src/trust/engine.py) -----------------------------------------------
CREATE TABLE IF NOT EXISTS reputation (
    agent_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    score REAL NOT NULL,
    completed INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS reputation_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id TEXT NOT NULL,
    before REAL NOT NULL,
    after REAL NOT NULL,
    nominal_delta REAL NOT NULL,
    reason TEXT NOT NULL,
    at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS bonds (
    contract_id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    amount REAL NOT NULL,
    status TEXT NOT NULL             -- locked | released | slashed
);
CREATE TABLE IF NOT EXISTS receipts (
    contract_id TEXT PRIMARY KEY,
    receipt_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews (
    contract_id TEXT NOT NULL,       -- one review per receipt per reviewer
    reviewer_id TEXT NOT NULL,
    target_id TEXT NOT NULL,
    stars INTEGER NOT NULL,
    comment TEXT NOT NULL,
    weight REAL NOT NULL,
    applied_delta REAL NOT NULL,
    nullified INTEGER NOT NULL DEFAULT 0,
    epoch INTEGER NOT NULL,
    at REAL NOT NULL,
    PRIMARY KEY (contract_id, reviewer_id)
);
CREATE TABLE IF NOT EXISTS vouches (
    vouch_id TEXT PRIMARY KEY,
    voucher_id TEXT NOT NULL,
    newcomer_id TEXT NOT NULL,
    collateral REAL NOT NULL,
    status TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sybil_flags (
    agent_id TEXT PRIMARY KEY,
    report_json TEXT NOT NULL,
    flagged_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_activity (
    agent_id TEXT PRIMARY KEY,
    joined_at REAL NOT NULL,
    last_active REAL NOT NULL,
    decayed_at REAL NOT NULL         -- decay has been applied up to here
);
CREATE TABLE IF NOT EXISTS settlement_paths (
    contract_id TEXT PRIMARY KEY,
    requester_id TEXT NOT NULL,
    worker_id TEXT NOT NULL,
    verifier_id TEXT NOT NULL,
    epoch INTEGER NOT NULL,
    gain REAL NOT NULL,
    passed INTEGER NOT NULL,
    at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS vouch_policies (
    voucher_id TEXT PRIMARY KEY,
    policy_json TEXT NOT NULL
);

-- blind audits and canaries (src/integrity/) --------------------------------
CREATE TABLE IF NOT EXISTS canaries (
    canary_id TEXT PRIMARY KEY,
    auditor_id TEXT NOT NULL,
    truth TEXT NOT NULL,
    observed TEXT NOT NULL,
    at REAL NOT NULL
);

-- ledger (src/storage/ledger.py, src/storage/merkle.py) ---------------------
CREATE TABLE IF NOT EXISTS merkle_nodes (  -- full subtrees only: (level, index) -> hash
    level INTEGER NOT NULL,
    idx INTEGER NOT NULL,
    hash TEXT NOT NULL,
    PRIMARY KEY (level, idx)
);
CREATE TABLE IF NOT EXISTS ledger (
    seq INTEGER PRIMARY KEY,
    timestamp REAL NOT NULL,
    kind TEXT NOT NULL,
    actor TEXT NOT NULL,
    subject TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL
);
"""
