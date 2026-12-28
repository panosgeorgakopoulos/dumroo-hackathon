"""Stake pricing, path-flow caps, decay and vouch markets, on the real engine."""

from __future__ import annotations

import pytest

from src.core import config
from src.core.exceptions import InsufficientBondError, VouchError
from src.core.models import RiskTier, TaskSpec, VouchPolicy
from src.trust import economics
from tests.test_crypto_trust import World

DAY = 24 * 3600.0


def spec(bond: float = 8.0, tier: RiskTier = RiskTier.PRODUCE_CONTENT) -> TaskSpec:
    return TaskSpec(
        task_type="author_lesson",
        topic="t",
        required_capabilities=[],
        bond=bond,
        max_risk_tier=tier,
    )


@pytest.fixture
def world() -> World:
    w = World()
    w.add("req", 90)
    w.add("ver", 90)
    return w


def price(world: World, agent: str, **kwargs) -> float:
    return world.trust.quote_stake(agent, spec(**kwargs)).amount


# --- stakes ------------------------------------------------------------------


def test_newcomer_pays_base_and_risk_raises_it(world: World) -> None:
    world.add("new", 50)
    assert price(world, "new") == 8
    assert price(world, "new", tier=RiskTier(2)) == 10
    assert price(world, "new", bond=0) == 0
    assert price(world, "new", bond=0.5) == 0.5


def test_veteran_discount_then_failure_surcharge(world: World) -> None:
    world.add("w", 50)
    for _ in range(config.STAKE_VETERAN_TASKS):
        world.passed_task("req", "w", "ver")
    assert price(world, "w") == 8 * config.STAKE_VETERAN_DISCOUNT
    bad = world.contract("req", "w", "ver")
    world.trust.lock_bond(bad.contract_id, "w", 5)
    world.trust.settle_fraud(bad, "wrong")
    quote = world.trust.quote_stake("w", spec())
    assert quote.amount > 8 and "failed 1 of the last 6" in quote.reasons[0]
    world.clock.now += 365 * DAY  # waiting does not clear the record
    assert price(world, "w") == quote.amount
    for _ in range(3):  # nor does free work
        world.passed_task("req", "w", "ver", bond=0, task_type="micro")
    assert price(world, "w") == quote.amount


def test_price_above_free_reputation_cannot_be_locked(world: World) -> None:
    world.add("poor", 9)
    with pytest.raises(InsufficientBondError):
        world.trust.lock_bond("c", "poor", price(world, "poor", tier=RiskTier(2)))


# --- path flow ---------------------------------------------------------------


def pump(world: World, workers: list[str], jobs: int = 20) -> list[float]:
    for name in workers:
        world.add(name, 10)
    for _ in range(jobs):
        for name in workers:
            world.passed_task("req", name, "ver")
    return [world.trust.reputation(name) for name in workers]


def test_two_trusted_agents_cannot_pump_rotating_accounts(world: World) -> None:
    scores = pump(world, ["a", "b", "c"])  # 96.68 each before the cap
    assert max(scores) < 35
    gained = sum(scores) - 30
    assert gained <= (economics.PAIR_FREE_REPEATS + 1) * config.SUCCESS_GAIN_MAX


def test_repeat_route_is_discounted_and_says_so_until_next_epoch(world: World) -> None:
    world.add("w", 10)
    changes = []
    for _ in range(7):
        contract = world.contract("req", "w", "ver")
        changes.append(world.trust.settle_success(contract).changes[0])
    assert [c.reason for c in changes[:5]] == ["verified success"] * 5
    assert "paid 50.00%" in changes[5].reason and "paid 25.00%" in changes[6].reason
    world.clock.now += config.EPOCH_SECONDS
    again = world.trust.settle_success(world.contract("req", "w", "ver")).changes[0]
    assert again.reason == "verified success"


# --- decay -------------------------------------------------------------------


def test_half_life_is_exact_however_often_it_ticks(world: World) -> None:
    other = World()
    for w in (world, other):
        w.add("s", 90)
    start = world.clock.now
    for hour in range(1, 37 * 24 + 1):
        world.clock.now = start + hour * 3600
        world.trust.tick()
    other.clock.now = world.clock.now
    other.trust.tick()
    # 7 days grace, then one half-life of 30 days.
    assert world.trust.reputation("s") == pytest.approx(50)
    assert other.trust.reputation("s") == pytest.approx(50)


def test_decay_never_raises_or_breaks_stakes_and_work_resets_it(world: World) -> None:
    world.add("low", 3)
    world.add("staked", 80)
    world.trust.lock_bond("c", "staked", 70)
    world.clock.now += 3650 * DAY
    world.trust.tick()
    assert world.trust.reputation("low") == 3
    assert world.trust.reputation("staked") == 70
    assert world.trust.free_bond("staked") == 0


def test_work_books_owed_decay_before_resetting(world: World) -> None:
    world.add("s", 90)
    world.clock.now += 37 * DAY
    world.passed_task("req", "s", "ver")  # no tick first
    assert world.trust.reputation("s") == pytest.approx(50 + 4.5)


def test_agents_without_activity_rows_start_their_grace_now(world: World) -> None:
    world.add("s", 90)
    world.db.execute("DELETE FROM agent_activity")
    world.clock.now += 400 * DAY
    world.trust.tick()
    assert world.trust.reputation("s") == 90
    world.clock.now += 37 * DAY
    world.trust.tick()
    assert world.trust.reputation("s") == pytest.approx(50)


# --- vouching ----------------------------------------------------------------


def test_policy_limits_proteges_and_exposure(world: World) -> None:
    world.add("patron", 90)
    for name in ("p1", "p2"):
        world.add(name, 10)
    world.trust.set_vouch_policy(VouchPolicy(voucher_id="patron", max_at_risk=12))
    world.trust.vouch("patron", "p1", 10)
    with pytest.raises(VouchError, match="at risk"):
        world.trust.vouch("patron", "p2", 5)
    world.trust.set_vouch_policy(VouchPolicy(voucher_id="patron", max_proteges=1))
    with pytest.raises(VouchError, match="at most 1"):
        world.trust.vouch("patron", "p2", 5)


def test_dividend_only_for_outside_earning_work(world: World) -> None:
    world.add("patron", 80)
    world.add("p", 10)
    world.trust.vouch("patron", "p", 10)
    world.passed_task("req", "p", "ver", bond=0.5, task_type="micro")
    assert world.trust.reputation("patron") == 80
    world.passed_task("patron", "p", "ver")  # patron bought the job
    world.passed_task("req", "p", "patron")  # patron graded it
    assert world.trust.reputation("patron") == 80 + config.AUDIT_FEE
    before = world.trust.reputation("p")
    world.passed_task("req", "p", "ver")
    gain = world.trust.reputation("p") - before
    assert world.trust.reputation("patron") == pytest.approx(
        80 + config.AUDIT_FEE + gain * config.VOUCH_DIVIDEND_SHARE
    )


def test_punished_auditor_costs_its_vouchers(world: World) -> None:
    world.add("patron", 80)
    world.add("p", 50)
    world.trust.vouch("patron", "p", 10)
    world.trust.punish_auditor("p", "passed a bug")
    assert world.trust.reputation("patron") == 80 - 20
    assert not world.trust.active_vouches("p")
    assert price(world, "p") == 15
