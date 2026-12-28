"""Mission Control API, static UI, and the terminal runner."""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from src import cli
from src.agents.topics import TOPICS
from src.api.server import WEB_DIR, create_app
from src.attacks import ATTACKS
from src.core.models import Action
from src.network.bootstrap import create_network
from src.network.workflow import author_spec

TOPIC = next(iter(TOPICS))
AUTHOR = "code-pedagogue"
BACKUP = "code-pedagogue-beta"


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app(":memory:"), base_url="http://127.0.0.1") as test_client:
        yield test_client


def teamwork(client: TestClient, **extra: Any) -> dict[str, Any]:
    response = client.post("/api/run/teamwork", json={"topic": TOPIC, **extra})
    assert response.status_code == 200, response.text
    return response.json()


def events(client: TestClient, query: str, **headers: str) -> list[tuple[str, dict[str, Any]]]:
    """(event id, data) for each data message of a bounded stream."""
    response = client.get(f"/api/events?{query}", headers=headers)
    assert response.headers["content-type"].startswith("text/event-stream")
    found = []
    for block in response.text.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if "data" in fields:
            found.append((fields.get("id", fields.get("event", "")), json.loads(fields["data"])))
    return found


# --- Static UI -----------------------------------------------------------------


def test_ui_and_every_referenced_asset_are_served(client: TestClient) -> None:
    page = client.get("/")
    assert page.status_code == 200
    assert "default-src 'self'" in page.headers["content-security-policy"]
    assets = re.findall(r'(?:src|href)="([^"#]+)"', page.text)
    assert {"app.js", "styles.css", "favicon.svg"} <= set(assets)
    for asset in assets:
        assert client.get(f"/{asset}").status_code == 200, asset


def test_web_files_use_no_external_urls_or_inline_handlers() -> None:
    namespace = "http://www.w3.org/2000/svg"  # an XML name, never fetched
    ours = [p for p in WEB_DIR.rglob("*") if p.is_file() and "vendor" not in p.parts]
    for path in ours:
        text = path.read_text().replace(namespace, "")
        assert not re.search(r"https?://|url\(\s*['\"]?//|@import", text), path.name
        assert "innerHTML" not in text, path.name
    assert not re.search(r"\son\w+=", (WEB_DIR / "index.html").read_text())


# --- Reads ---------------------------------------------------------------------


def test_state_agents_and_topics(client: TestClient) -> None:
    state = client.get("/api/state").json()
    assert state["running"] is None and not state["kill_switch_active"]
    assert len(state["agents"]) == len(client.get("/api/agents").json()) == 5
    agent = client.get(f"/api/agents/{AUTHOR}").json()
    assert agent["signature_valid"] and agent["card"]["did"].startswith("did:verimesh:")
    assert client.get("/api/topics").json() == list(TOPICS)


def test_ledger_paging_filtering_and_verification(client: TestClient) -> None:
    everything = client.get("/api/ledger").json()
    assert [e["seq"] for e in client.get("/api/ledger?after_seq=2&limit=2").json()] == [3, 4]
    genesis = client.get("/api/ledger?kind=genesis").json()
    assert genesis and {e["kind"] for e in genesis} == {"genesis"}
    check = client.get("/api/ledger/verify").json()
    assert check["ok"] and check["entries"] == len(everything)
    assert client.get("/api/ledger?kind=nonsense").status_code == 422
    assert client.get("/api/ledger?limit=0").status_code == 422


def test_tampering_shows_as_a_broken_ledger(client: TestClient) -> None:
    with client.app.state.runtime.use() as net:
        net.db.execute("UPDATE ledger SET actor = 'forger' WHERE seq = 3")
    check = client.get("/api/ledger/verify").json()
    assert not check["ok"] and check["first_bad_seq"] == 3


@pytest.mark.parametrize(
    ("method", "path", "body", "status"),
    [
        ("get", "/api/agents/nobody", None, 404),
        ("post", "/api/control/agents/nobody/quarantine", {"quarantined": True}, 404),
        ("post", "/api/control/agents/nobody/scope", {"clear": True}, 404),
        ("post", "/api/run/teamwork", {"topic": "alchemy"}, 404),
        ("post", "/api/run/teamwork", {"topic": TOPIC, "pace_seconds": 600}, 422),
        ("post", "/api/run/attack/nothing", {}, 404),
        ("post", "/api/control/kill-switch", {"activ": True}, 422),
        ("post", f"/api/control/agents/{AUTHOR}/scope", {"rate_limit_per_minute": -1}, 422),
    ],
)
def test_bad_requests_are_refused(
    client: TestClient, method: str, path: str, body: dict[str, Any] | None, status: int
) -> None:
    response = client.request(method, path, json=body)
    assert response.status_code == status, response.text


# --- Scenarios -----------------------------------------------------------------


def test_teamwork_delivers_a_verified_lesson(client: TestClient) -> None:
    result = teamwork(client)
    assert result["success"] and result["author_id"] == AUTHOR
    assert result["artifact"]["artifact_hash"] and result["receipts"][0]["verdict"] == "PASS"
    assert result["decisions"][0]["candidates"] and result["lineage"]


@pytest.mark.parametrize("name", list(ATTACKS))
def test_attack_reports(client: TestClient, name: str) -> None:
    report = client.post(f"/api/run/attack/{name}").json()
    assert report["attack"] == name and report["vectors"]
    assert report["defended"] == all(v["blocked"] for v in report["vectors"])
    assert report["defended"] == (name != "residual-risk")
    assert client.get("/api/ledger/verify").json()["ok"]


def test_reset_gives_a_fresh_network(client: TestClient) -> None:
    before = client.get("/api/state").json()["ledger_head_seq"]
    teamwork(client)
    state = client.post("/api/reset").json()
    assert state["ledger_head_seq"] == before


# --- Human controls ------------------------------------------------------------


def test_kill_switch_blocks_work_until_released(client: TestClient) -> None:
    state = client.post("/api/control/kill-switch", json={"active": True}).json()
    assert state["kill_switch_active"] and state["kill_switch_reason"]
    assert teamwork(client)["halted"]
    client.post("/api/control/kill-switch", json={"active": False})
    assert teamwork(client)["success"]


def test_quarantine_is_respected_and_reversible(client: TestClient) -> None:
    path = f"/api/control/agents/{AUTHOR}/quarantine"
    view = client.post(path, json={"quarantined": True, "reason": "test"}).json()
    assert view["status"] == "quarantined" and view["lease"] is None
    assert teamwork(client)["author_id"] == BACKUP
    assert client.post(path, json={"quarantined": False}).json()["status"] == "active"


def test_tightened_scope_is_respected_by_discovery(client: TestClient) -> None:
    path = f"/api/control/agents/{AUTHOR}/scope"
    view = client.post(path, json={"allowed_tools": []}).json()
    assert view["scope_narrowed"] and view["effective_scope"]["allowed_tools"] == []
    result = teamwork(client)
    scores = {c["agent_id"]: c for c in result["decisions"][0]["candidates"]}
    assert result["author_id"] == BACKUP
    assert any(r.startswith("MISSING_SCOPE") for r in scores[AUTHOR]["exclusion_reasons"])
    assert not client.post(path, json={"clear": True}).json()["scope_narrowed"]


def test_controls_stay_reachable_during_a_run(client: TestClient) -> None:
    outcome: dict[str, Any] = {}
    worker = threading.Thread(target=lambda: outcome.update(teamwork(client, pace_seconds=2)))
    worker.start()
    deadline = time.monotonic() + 10
    while client.get("/api/state").json()["running"] is None:
        assert time.monotonic() < deadline, "the run never started"
        time.sleep(0.02)

    busy = client.post("/api/run/teamwork", json={"topic": TOPIC})
    assert busy.status_code == 409 and busy.json()["error"] == "run_in_progress"
    assert client.post("/api/run/attack/impersonation").status_code == 409
    assert client.post("/api/reset").status_code == 409
    assert client.post("/api/control/kill-switch", json={"active": True}).status_code == 200
    worker.join(timeout=20)
    assert not worker.is_alive()
    assert outcome["halted"] and not outcome["success"]
    assert client.get("/api/ledger?kind=slash").json() == []


# --- Local-only guard ----------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://localhost:9999"},
        {"Host": "evil.example"},
    ],
)
def test_foreign_callers_are_rejected(client: TestClient, headers: dict[str, str]) -> None:
    response = client.post("/api/control/kill-switch", json={"active": True}, headers=headers)
    assert response.status_code == 403
    assert not client.get("/api/state").json()["kill_switch_active"]


def test_the_panels_own_origin_is_accepted(client: TestClient) -> None:
    response = client.post(
        "/api/control/kill-switch", json={"active": True}, headers={"Origin": "http://127.0.0.1"}
    )
    assert response.status_code == 200


# --- Event stream --------------------------------------------------------------


def test_event_stream_is_bounded_and_resumes(client: TestClient) -> None:
    first = events(client, "max_events=3")
    assert [data["seq"] for _, data in first] == [1, 2, 3]
    resumed = events(client, "max_events=2", **{"Last-Event-ID": first[-1][0]})
    assert [data["seq"] for _, data in resumed] == [4, 5]
    head = client.get("/api/state").json()["ledger_head_seq"]
    assert [data["seq"] for _, data in events(client, f"after_seq={head - 1}&max_events=9")] == [head]


def test_event_stream_replays_after_a_network_reset(client: TestClient) -> None:
    old_id = events(client, "max_events=3")[-1][0]
    client.post("/api/reset")
    replayed = events(client, "max_events=2", **{"Last-Event-ID": old_id})
    assert [data["seq"] for _, data in replayed] == [1, 2]


# --- Terminal runner -----------------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [["teamwork"], ["kill-switch-demo"], *(["attack", name] for name in ATTACKS)],
    ids=" ".join,
)
def test_cli_commands_succeed(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main([*argv, "--db", ":memory:"]) == 0
    assert "LEDGER INTEGRITY: VERIFIED" in capsys.readouterr().out


def test_cli_demo_ends_with_the_ledger_verdict(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["demo", "--db", ":memory:"]) == 0
    output = capsys.readouterr().out
    assert output.rstrip().splitlines()[-1] == "LEDGER INTEGRITY: VERIFIED"
    assert "NOT DEFENDED" in output and "Discovery scorecard" in output


def test_cli_exits_nonzero_when_the_outcome_is_wrong(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setitem(cli.ATTACKS, "impersonation", cli.ATTACKS["residual-risk"])
    assert cli.main(["attack", "impersonation", "--db", ":memory:"]) == 1
    assert "NOT DEFENDED" in capsys.readouterr().out


def test_cli_rejects_unknown_commands(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as stop:
        cli.main(["attack", "nothing"])
    assert stop.value.code == 2


def test_agents_from_an_earlier_run_stay_controllable_after_a_restart(tmp_path) -> None:
    def start() -> TestClient:
        return TestClient(create_app(tmp_path / "net.db"), base_url="http://127.0.0.1")

    with start() as first:
        first.post("/api/run/attack/bad-work")
    with start() as second:
        response = second.post(
            "/api/control/agents/shortcut-bot/quarantine", json={"quarantined": False}
        )
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "active"


def test_work_orphaned_by_a_dead_server_is_released_on_the_next_start(tmp_path) -> None:
    net = create_network(tmp_path / "net.db")
    architect, author = net.agent("curriculum-architect"), net.agent(AUTHOR)
    lesson, _ = architect.design_lesson(TOPIC)
    order = {
        "worker_id": AUTHOR,
        "spec": author_spec(TOPIC, [], []).model_dump(mode="json"),
        "lesson": lesson.model_dump(mode="json"),
    }
    contract = architect.send(Action.OPEN_CONTRACT, order)
    author.send(Action.ACCEPT_CONTRACT, {"contract_id": contract.contract_id})
    net.close()  # the process dies here, with a stake locked

    with TestClient(create_app(tmp_path / "net.db"), base_url="http://127.0.0.1") as client:
        assert client.get(f"/api/agents/{AUTHOR}").json()["locked_bond"] == 0
        assert teamwork(client)["author_id"] == AUTHOR


def test_unreadable_databases_and_huge_numbers_are_handled(client: TestClient, tmp_path) -> None:
    garbage = tmp_path / "garbage.db"
    garbage.write_text("this is not a database, and it is long enough to be read as a header")

    assert cli.main(["teamwork", "--db", str(garbage)]) == 2
    assert cli.main(["demo", "--db", str(garbage)]) == 2
    assert garbage.exists()
    assert client.get("/api/ledger?after_seq=99999999999999999999").status_code == 422
