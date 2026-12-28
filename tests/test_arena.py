"""The red-team arena: parameters reach the attacks, metrics come from the ledger, and the
stress test runs on the real rules."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from src.agents.topics import get_topic
from src.api.server import create_app
from src.arena import live, monte_carlo
from src.attacks import bad_work, fake_reviews
from src.core import config
from src.core.exceptions import KillSwitchActiveError
from src.core.models import AgentStatus, ArenaParams, LedgerKind
from src.network.bootstrap import create_network
from src.network.network import VeriMeshNetwork
from src.trust import engine

SMALL = ArenaParams(sybil_count=3, collusion_size=1)


@pytest.fixture
def net() -> Iterator[VeriMeshNetwork]:
    network = create_network(":memory:")
    yield network
    network.close()


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(":memory:"), base_url="http://127.0.0.1") as test_client:
        yield test_client


def joined(net: VeriMeshNetwork, prefix: str) -> list[str]:
    genesis = net.ledger.entries(kinds=[LedgerKind.GENESIS])
    return [e.subject for e in genesis if e.subject.startswith(prefix)]


def test_params_reach_the_attacks_and_metrics_match_the_network(net: VeriMeshNetwork) -> None:
    net.integrity.canary_rate = 0.05
    before = {a.card.agent_id for a in net.snapshot().agents}
    result = live.run_live(net, ArenaParams(sybil_count=9, collusion_size=2, canary_rate=1.0))

    assert net.integrity.canary_rate == 0.05
    assert len(joined(net, "sockpuppet-")) == 9
    assert [r.attack for r in result.reports] == ["fake-reviews", "bad-work", "trusted-collusion"]
    assert result.defended == all(r.defended for r in result.reports)
    values = {m.key: m.value for m in result.metrics}
    attackers = [a for a in net.snapshot().agents if a.card.agent_id not in before]
    assert values["attackers_total"] == len(attackers)
    quarantined = sum(a.status == AgentStatus.QUARANTINED for a in attackers)
    assert quarantined <= values["attackers_caught"] <= len(attackers)
    assert values["steps_through"] == sum(not v.blocked for r in result.reports for v in r.vectors)
    assert values["canaries"] == len(result.canaries) > 0
    assert result.key_seqs == sorted(result.key_seqs) and result.key_seqs


def test_subtlety_chooses_the_submitted_code(net: VeriMeshNetwork) -> None:
    from src.integrity import mutants

    report = bad_work.run(net, subtlety=1.0)
    chosen = mutants.pick(bad_work.TOPIC, 1.0).code
    assert chosen != bad_work.BROKEN_CODE
    submitted = [net.contract(e.payload["contract_id"]).artifact
                 for e in net.ledger.entries(kinds=[LedgerKind.WORK_SUBMITTED])
                 if e.actor == report.attacker_id]
    assert submitted and submitted[0].reference_code == chosen


def test_canary_rate_is_restored_after_a_failure(
    net: VeriMeshNetwork, monkeypatch: pytest.MonkeyPatch
) -> None:
    net.integrity.canary_rate = 0.05

    def boom(*_: object, **__: object) -> None:
        assert net.integrity.canary_rate == 0.9
        raise RuntimeError("boom")

    monkeypatch.setattr(fake_reviews, "run", boom)
    with pytest.raises(RuntimeError):
        live.run_live(net, ArenaParams(canary_rate=0.9))
    assert net.integrity.canary_rate == 0.05


def test_kill_switch_mid_run_stops_the_arena(
    net: VeriMeshNetwork, monkeypatch: pytest.MonkeyPatch
) -> None:
    net.integrity.canary_rate = 0.05
    real = fake_reviews.run

    def stop_after(*args: object, **kwargs: object) -> object:
        report = real(*args, **kwargs)
        net.engage_kill_switch("test")
        return report

    monkeypatch.setattr(fake_reviews, "run", stop_after)
    with pytest.raises(KillSwitchActiveError):
        live.run_live(net, SMALL)
    assert not joined(net, "shortcut-bot")
    assert net.integrity.canary_rate == 0.05


def test_same_seed_same_result_and_real_formulas_are_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def run() -> dict:
        report = monte_carlo.simulate(ArenaParams(), 600, seed=7)
        return report.model_dump(exclude={"duration_ms"})

    first = run()
    assert first == run()
    assert sum(first["histogram"]) == 600
    low, high = first["ci95"]
    assert low <= first["survival_rate"] <= high
    monkeypatch.setattr(engine, "success_gain", lambda reputation: 40.0)
    assert run()["histogram"] != first["histogram"]


def test_wilson_interval() -> None:
    assert monte_carlo.wilson(50, 100) == pytest.approx([0.4038, 0.5962], abs=1e-4)
    low, high = monte_carlo.wilson(0, 100)
    assert low == pytest.approx(0, abs=1e-12) and high == pytest.approx(0.037, abs=1e-3)


def test_http_routes_validate_and_answer(client: TestClient) -> None:
    ok = client.post("/api/arena/monte-carlo", json={"trials": 30, "seed": 3, "sybil_count": 4})
    assert ok.status_code == 200 and ok.json()["trials"] == 30
    for bad in ({"trials": 9}, {"trials": 2001}, {"sybil_count": 13}, {"nonsense": 1}):
        assert client.post("/api/arena/monte-carlo", json=bad).status_code == 422, bad
    assert client.post("/api/arena/live", json={"canary_rate": 2}).status_code == 422
    client.post("/api/control/kill-switch", json={"active": True})
    stopped = client.post("/api/arena/live", json={})
    assert stopped.status_code == 409 and stopped.json()["error"] == "kill_switch_active"


def test_a_bug_is_caught_if_any_test_fails() -> None:
    topic = get_topic(bad_work.TOPIC)
    tests = len(topic.public_tests) + len(topic.hidden_tests)
    assert monte_carlo.detection_chance(0.9) == pytest.approx(1 - 0.9**tests)
    assert monte_carlo.detection_chance(1.0) == 0.0


@pytest.mark.parametrize("subtlety", [0.0, 0.6, 0.9])
def test_live_and_simulation_on_the_same_bad_lesson(subtlety: float) -> None:
    """Live always catches a graded mutant (each fails some test). The simulation draws, so
    it may miss, never more often than its stated model."""
    for _ in range(2):
        network = create_network(":memory:")
        try:
            assert bad_work.run(network, subtlety=subtlety).vectors[0].blocked
        finally:
            network.close()
    assert 0.75 < monte_carlo.detection_chance(subtlety) <= 1.0


def test_a_ring_that_plays_like_the_live_attack_is_caught_in_both(net: VeriMeshNetwork) -> None:
    assert fake_reviews.run(net, puppets=6).vectors[1].blocked
    assert monte_carlo._ring(7, 0, True, config.MIN_MICRO_BOND, False).caught


def test_small_gains_are_not_counted_as_meaningful() -> None:
    report = monte_carlo.simulate(ArenaParams(bug_subtlety=0.9), 600, seed=1)
    values = {m.key: m.value for m in report.metrics}
    assert 0 < values["meaningful_gain_rate"] < 100 * report.survival_rate
    assert values["median_survivor_gain"] >= 0
