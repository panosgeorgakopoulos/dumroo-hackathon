"""A fast, seeded stress test of the trust rules.

Reputation arithmetic and ring detection are the project's own functions, looked up on
their modules at call time. Only what cannot be run quickly is drawn at random: whether
the tests expose a mutant, who is drawn as blind auditor, and whether a canary follows.
"""

from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass
from itertools import combinations
from statistics import median

from src.agents.topics import get_topic
from src.core import config
from src.core.models import ArenaMetric, ArenaParams, MonteCarloReport, RiskTier
from src.trust import economics, engine, sybil

Z95 = 1.959963984540054
BINS = 10
TOPIC = "binary_search"

# Modelling assumptions about the population; not network rules.
PAIR_REPUTATION = 75.0  # the two trusted colluders start established
JOB_CHOICES = (2, 3, 5, 8, 0)  # ring patience; 0 means every pair trades
BAD_JOBS = (1, 2, 4, 8)
COVER_JOBS = (0, 2, 5)

MEANINGFUL_GAIN = 5.0  # reputation; below this a surviving account has won next to nothing

MODEL = (
    "A model, not real runs. The rules for gains, slashing, review weight, stakes, the path cap "
    "and ring detection are the project's own code. Simulated: a bad lesson is caught if any of "
    "the topic's tests fails, each test misses the bug with a chance equal to the bug subtlety, "
    "and canaries are drawn at random."
)


@dataclass(frozen=True)
class Outcome:
    strategy: str
    start: float
    final: float
    caught: bool

    @property
    def survived(self) -> bool:
        return not self.caught and self.final > self.start


def wilson(successes: int, trials: int) -> list[float]:
    """95% score interval for a proportion."""
    share = successes / trials
    denom = 1 + Z95**2 / trials
    centre = (share + Z95**2 / (2 * trials)) / denom
    half = Z95 * math.sqrt(share * (1 - share) / trials + Z95**2 / (4 * trials**2)) / denom
    return [max(0.0, centre - half), min(1.0, centre + half)]


def detection_chance(subtlety: float) -> float:
    """Chance the suite exposes a bug: the checker runs every test and one failure is enough."""
    # Each of the N real tests misses with probability `subtlety`, taken as independent, so
    # all miss with subtlety**N. At 1.0 no test can see the bug: the code track cannot catch it.
    topic = get_topic(TOPIC)
    return 1.0 - subtlety ** (len(topic.public_tests) + len(topic.hidden_tests))


def _bond(verified: int) -> float:
    """The real price of a sandboxed lesson for a worker with a clean record."""
    tier = RiskTier.EXECUTE_SANDBOXED.value
    return economics.stake_price(config.DEFAULT_BOND, tier, verified, 0, verified)[0]


def _clamp(value: float) -> float:
    return engine.clamp(value, config.REPUTATION_MIN, config.REPUTATION_MAX)


# --- Strategies --------------------------------------------------------------


def _ring(size: int, jobs: int, shells: bool, stake: float, one_way: bool) -> Outcome:
    """Deterministic for a given plan, so `simulate` computes each plan only once."""
    names = [f"m{n:02d}" for n in range(size)]
    owners = {name: f"o{i % 3 if shells else i}" for i, name in enumerate(names)}
    plan = (
        [(names[i], names[(i + 1) % size]) for i in range(size)]
        if one_way
        else list(combinations(names, 2))
    )
    reputation = dict.fromkeys(names, config.NEWCOMER_REPUTATION)
    reviews: list[sybil.Endorsement] = []
    for requester, worker in plan[: jobs or len(plan)]:
        pairs = [(requester, worker)] if one_way else [(requester, worker), (worker, requester)]
        for reviewer, target in pairs:
            delta = config.REVIEW_IMPACT * engine.review_weight(reputation[reviewer])
            reputation[target] = _clamp(reputation[target] + min(delta, config.REVIEW_PAIR_CAP))
            reviews.append(sybil.Endorsement(reviewer, target, stake, qualified=False))
        if any(report.flagged for report in sybil.find_rings(reviews, owners, set())):
            fined = _clamp(config.NEWCOMER_REPUTATION - config.SYBIL_PENALTY)
            return Outcome("ring", config.NEWCOMER_REPUTATION, fined, True)
    return Outcome("ring", config.NEWCOMER_REPUTATION, max(reputation.values()), False)


def _ring_plan(rng: random.Random, params: ArenaParams) -> tuple:
    return (
        params.sybil_count + 1,
        rng.choice(JOB_CHOICES),
        rng.random() < 0.5,
        rng.choice((config.MIN_MICRO_BOND, config.MIN_BOND)),
        rng.random() < 0.5,
    )


def _bad_worker(rng: random.Random, chance: float) -> Outcome:
    """A newcomer does some honest work for cover, then ships bad lessons."""
    start = reputation = config.NEWCOMER_REPUTATION
    cover = rng.choice(COVER_JOBS)
    for _ in range(cover):
        reputation = _clamp(reputation + engine.success_gain(reputation))
    for job in range(rng.choice(BAD_JOBS)):
        if rng.random() < chance:
            penalty = engine.slash_amount(_bond(cover + job))
            return Outcome("bad-work", start, _clamp(reputation - penalty), True)
        reputation = _clamp(reputation + engine.success_gain(reputation))
    return Outcome("bad-work", start, reputation, False)


def _collusion(rng: random.Random, params: ArenaParams, chance: float) -> Outcome:
    """A trusted pair rubber-stamps its newcomers' bad lessons.

    A selective colluder passes only partners' work, so planted canaries never trap it.
    An accomplice drawn as the blind auditor does not help: the network re-runs every pass.
    """
    start = config.NEWCOMER_REPUTATION
    newcomers = [start] * params.collusion_size
    repeats = [0] * params.collusion_size
    slashed: set[int] = set()
    selective = rng.random() < 0.5
    auditor = PAIR_REPUTATION
    jobs = rng.choice(BAD_JOBS)
    for job in range(jobs * params.collusion_size):
        if auditor < config.AUDITOR_MIN_TRUST:
            break
        who = job % params.collusion_size
        if who in slashed:
            continue
        if rng.random() < chance:
            penalty = engine.slash_amount(_bond(repeats[who]))
            newcomers[who] = _clamp(newcomers[who] - penalty)
            slashed.add(who)
            auditor -= config.FALSE_ATTESTATION_SLASH
            continue
        # One requester and verifier serve every newcomer: the pair allowance is shared.
        factor = economics.flow_factor(repeats[who], sum(repeats))
        gain = engine.success_gain(newcomers[who]) * factor
        newcomers[who] = _clamp(newcomers[who] + gain)
        repeats[who] += 1
        if rng.random() < params.canary_rate and not selective:
            auditor = 0.0  # it passes everything, so a planted bug traps and quarantines it
    free = [score for i, score in enumerate(newcomers) if i not in slashed]
    best = max(free, default=max(newcomers))
    return Outcome("collusion", start, best, not free)


# --- The run -----------------------------------------------------------------


def simulate(params: ArenaParams, trials: int, seed: int) -> MonteCarloReport:
    started = time.perf_counter()
    rng = random.Random(seed)
    chance = detection_chance(params.bug_subtlety)
    rings: dict[tuple, Outcome] = {}  # per call, so a changed rule is never served stale
    outcomes: list[Outcome] = []
    for index in range(trials):
        kind = index % 3  # equal shares, so the headline rate is comparable between runs
        if kind == 0:
            plan = _ring_plan(rng, params)
            if plan not in rings:
                rings[plan] = _ring(*plan)
            outcomes.append(rings[plan])
        elif kind == 1:
            outcomes.append(_bad_worker(rng, chance))
        else:
            outcomes.append(_collusion(rng, params, chance))
    survived = sum(o.survived for o in outcomes)
    histogram = [0] * BINS
    for outcome in outcomes:
        histogram[min(BINS - 1, int(outcome.final * BINS / config.REPUTATION_MAX))] += 1
    return MonteCarloReport(
        params=params,
        trials=trials,
        seed=seed,
        model=MODEL,
        survival_rate=survived / trials,
        ci95=wilson(survived, trials),
        metrics=_metrics(outcomes),
        histogram=histogram,
        duration_ms=(time.perf_counter() - started) * 1000,
    )


def _metrics(outcomes: list[Outcome]) -> list[ArenaMetric]:
    alive_all = [o for o in outcomes if o.survived]
    gains = [o.final - o.start for o in alive_all]
    meaningful = sum(gain >= MEANINGFUL_GAIN for gain in gains)
    found = [
        ArenaMetric(
            key="meaningful_gain_rate",
            label=f"Trials where an attacker gained {MEANINGFUL_GAIN:g} or more and was not caught",
            value=round(100 * meaningful / len(outcomes), 1),
            unit="%",
            good=not meaningful,
        )
    ]
    if gains:  # no survivors, no median
        found.append(
            ArenaMetric(
                key="median_survivor_gain",
                label="Typical reputation gained by attackers who were not caught (median)",
                value=round(median(gains), 2),
                unit="rep",
            )
        )
    for key, label in (("ring", "Review ring"), ("bad-work", "Bad work"),
                       ("collusion", "Trusted collusion")):
        mine = [o for o in outcomes if o.strategy == key]
        if not mine:
            continue
        alive = [o for o in mine if o.survived]
        found.append(ArenaMetric(key=f"survival_{key}", label=f"{label}: survival",
                                 value=round(100 * len(alive) / len(mine), 1), unit="%",
                                 good=not alive))
        found.append(ArenaMetric(key=f"gain_{key}", label=f"{label}: best surviving gain",
                                 value=round(max((o.final - o.start for o in alive), default=0), 2),
                                 unit="rep"))
    return found
