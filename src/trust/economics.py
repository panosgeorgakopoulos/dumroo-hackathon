"""Pure economic formulas: no database. The engine and the arena's Monte Carlo share them."""

from __future__ import annotations

from src.core import config

RECENT_WINDOW = 10  # settlements looked at for the failure rate
# Across all workers, one (requester, verifier) pair pays in full this often per epoch.
# Twice the route allowance, so rotating through new accounts earns at most one extra route.
PAIR_FREE_REPEATS = 2 * config.PATH_FREE_REPEATS
DECAY_STEP_SECONDS = 24 * 3600.0  # decay is booked in whole days: one ledger entry, not many


def stake_price(
    base: float, risk_tier: int, verified: int, recent_failures: int, recent_total: int
) -> tuple[float, list[str]]:
    """What a worker must put at risk, with the reasons in plain language."""
    if base <= 0:
        return base, ["this task takes no stake"]
    reasons: list[str] = []
    price = base
    risk = config.STAKE_RISK_MULTIPLIER.get(risk_tier, max(config.STAKE_RISK_MULTIPLIER.values()))
    if risk != 1.0:
        price *= risk
        reasons.append(f"risk tier {risk_tier}: x{risk:g}")
    if recent_failures:
        rate = recent_failures / recent_total
        price *= 1.0 + config.STAKE_VOLATILITY_SURCHARGE * rate
        reasons.append(f"failed {recent_failures} of the last {recent_total} settlements")
    elif verified >= config.STAKE_VETERAN_TASKS:
        price *= config.STAKE_VETERAN_DISCOUNT
        reasons.append(f"proven: {verified} verified tasks and no recent failure")
    # A micro-task may stake less than MIN_BOND, so clamping must not raise its base.
    return max(min(base, config.MIN_BOND), min(price, config.MAX_BOND)), reasons


def _repeat_factor(prior: int, free: int) -> float:
    return 1.0 if prior < free else config.PATH_DECAY ** (prior - free + 1)


def flow_factor(prior_route: int, prior_pair: int) -> float:
    """Share of the normal gain, given earlier paid settlements this epoch.

    prior_route: same requester -> worker -> verifier. prior_pair: same requester and
    verifier, any worker. The stricter of the two applies.
    """
    return min(
        _repeat_factor(prior_route, config.PATH_FREE_REPEATS),
        _repeat_factor(prior_pair, PAIR_FREE_REPEATS),
    )


def decay_steps(idle_since: float, now: float) -> float:
    """Whole decay steps due since `idle_since`, in seconds."""
    return max(0.0, (now - idle_since) // DECAY_STEP_SECONDS * DECAY_STEP_SECONDS)


def decayed_score(score: float, seconds: float, committed: float = 0.0) -> float:
    """Halve the excess over baseline per half-life. Never raises a score, and never
    drops it under what is locked in stakes or pledged as collateral."""
    if score <= config.DECAY_BASELINE:
        return score
    excess = (score - config.DECAY_BASELINE) * 0.5 ** (seconds / config.DECAY_HALF_LIFE_SECONDS)
    return min(score, max(config.DECAY_BASELINE + excess, committed))
