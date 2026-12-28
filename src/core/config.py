"""Every tunable number in VeriMesh lives here.

Changing the trust model in a live session should mean editing this file only.
"""

from pathlib import Path

# --- Storage -----------------------------------------------------------------
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = ROOT / "verimesh.db"
KEY_FOLDER = ".verimesh"  # private keys go here, beside the database they belong to

# --- Signed messages ---------------------------------------------------------
DID_PREFIX = "did:verimesh:"
AUDIENCE = "verimesh:mainnet"  # bound into every signature: no cross-network replay
NONCE_TTL_SECONDS = 120.0  # an envelope older than this is stale
CLOCK_SKEW_SECONDS = 5.0  # tolerated "from the future" drift
LEASE_TTL_SECONDS = 24 * 3600.0

# --- Reputation --------------------------------------------------------------
REPUTATION_MIN = 0.0
REPUTATION_MAX = 100.0
NEWCOMER_REPUTATION = 10.0

# Verified success pays SUCCESS_GAIN_MAX at reputation 0, sliding to _MIN at 100.
SUCCESS_GAIN_MAX = 6.0
SUCCESS_GAIN_MIN = 3.0
AUDIT_FEE = 0.5  # paid whatever the verdict, so auditors have no preferred outcome

# --- Reviews -----------------------------------------------------------------
REVIEW_IMPACT = 4.0  # delta = IMPACT * weight * (stars - 3) / 2
REVIEW_WEIGHT_FLOOR = 0.01  # weight = max(FLOOR, (reviewer_reputation / 100) ** 2)
REVIEW_PAIR_CAP = 1.5  # max |delta| per (reviewer, target) per epoch
EPOCH_SECONDS = 3600.0

# --- Bonds and slashing ------------------------------------------------------
MIN_BOND = 5.0  # for work hired through discovery
MAX_BOND = 15.0
DEFAULT_BOND = 8.0
MIN_MICRO_BOND = 0.5  # directly-hired micro-tasks may stake this little
SLASH_MULTIPLIER = 3.0  # slash = clamp(MULTIPLIER * bond, SLASH_MIN, SLASH_MAX)
SLASH_MIN = 15.0
SLASH_MAX = 25.0

# --- Vouching (social collateral) --------------------------------------------
VOUCHER_MIN_REPUTATION = 60.0
VOUCH_LIFT = 3.0  # effective = reputation + collateral * LIFT, capped below
VOUCH_EFFECTIVE_CAP = 55.0  # below AUDITOR_MIN_TRUST: a vouch never makes an auditor
VOUCH_MIN_COLLATERAL = 5.0
VOUCH_MAX_COLLATERAL = 15.0
VOUCHER_MAX_ACTIVE = 3
VOUCHER_SLASH_RATIO = 0.5  # voucher loses this share of the actor's nominal slash

VOUCH_DIVIDEND_SHARE = 0.05  # voucher's share of what a protege earns from verified work

# --- Stake pricing (src/trust/economics.py) ----------------------------------
STAKE_VETERAN_TASKS = 5  # verified tasks before friction starts to fall
STAKE_VETERAN_DISCOUNT = 0.625  # a proven agent stakes this share of the base
STAKE_VOLATILITY_SURCHARGE = 1.0  # extra share of the base at a 100% recent failure rate
STAKE_RISK_MULTIPLIER = {0: 1.0, 1: 1.0, 2: 1.25, 3: 1.75}

# --- Decay towards the baseline ----------------------------------------------
DECAY_GRACE_SECONDS = 7 * 24 * 3600.0  # no decay while an agent is this recently active
DECAY_HALF_LIFE_SECONDS = 30 * 24 * 3600.0  # then half the excess over baseline goes per half-life
DECAY_BASELINE = 10.0

# --- Path flow: the same requester -> worker -> verifier route -----------------
PATH_FREE_REPEATS = 5  # full pay for this many settlements per route per epoch
PATH_DECAY = 0.5  # then each further repeat pays this share of the one before

# --- Blind audits and canaries (src/integrity/) --------------------------------
BLIND_AUDITORS = 1  # drawn per passed audit
BLIND_AUDITORS_HIGH_RISK = 2  # with the assigned auditor, a committee of three
CANARY_RATE = 0.2  # share of audits followed by a planted task, in the CLI and the server
# The claim reader can misread a true sentence, so its word alone is not a career's end:
# below this many false claims an author loses the job and the stake, and nothing more.
FALSE_CLAIM_STRIKES = 2
FALSE_ATTESTATION_SLASH = 40.0  # an auditor passed work that provably fails

# --- Discovery ---------------------------------------------------------------
AUTHOR_MIN_TRUST = 40.0
AUDITOR_MIN_TRUST = 60.0  # also the bar for a verifier to count as "qualified"
# Whoever writes the hidden tests can get a worker slashed, so that takes standing too.
REQUESTER_MIN_TRUST = 60.0
WEIGHT_CAPABILITY = 0.40
WEIGHT_REPUTATION = 0.30
WEIGHT_RELIABILITY = 0.20
WEIGHT_BOND = 0.10
# capability_fit = REQUIRED_SHARE + (1 - REQUIRED_SHARE) * matched_preferred / preferred
CAPABILITY_REQUIRED_SHARE = 0.6

# --- Sybil-ring detector -----------------------------------------------------
SYBIL_MIN_CLUSTER = 3
SYBIL_MIN_INTERNAL_REVIEWS = 6
SYBIL_MIN_DENSITY = 0.4  # internal edges / possible internal edges
SYBIL_MAX_CONDUCTANCE = 0.25  # share of the cluster's review edges crossing its border
SYBIL_OWNER_CONCENTRATION = 0.4  # share of members under the most common owner
SYBIL_PENALTY = 15.0

# --- Orchestration -----------------------------------------------------------
MAX_FAILOVERS = 2

# --- Sandbox -----------------------------------------------------------------
SANDBOX_CPU_SECONDS = 2
SANDBOX_WALL_SECONDS = 5.0
SANDBOX_MEMORY_BYTES = 512 * 1024 * 1024  # RLIMIT_AS on Linux; polled, with a peak check, on macOS
SANDBOX_MAX_OUTPUT_BYTES = 256 * 1024
SANDBOX_POLL_SECONDS = 0.05  # how often a running sandbox checks the kill switch
SANDBOX_ALLOWED_IMPORTS = frozenset(
    {"bisect", "collections", "dataclasses", "functools", "heapq", "itertools", "math", "typing"}
)

# --- Server ------------------------------------------------------------------
HOST = "127.0.0.1"  # the control panel has no login: never bind it publicly
PORT = 8000
