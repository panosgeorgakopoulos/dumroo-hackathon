"""Agents joining over signed HTTP: the protocol routes, the SDK and the process demo."""

from __future__ import annotations

import io
import threading
import time
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from rich.console import Console

from src.api import protocol
from src.api.server import create_app
from src.core.models import Action, ContractStatus, LedgerKind
from src.distributed.demo import run
from src.sdk import Agent, Auditor, Author, Requester, SdkError

TOPIC = "binary_search"


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path / "sdk.db")


@pytest.fixture
def http(app) -> Iterator[TestClient]:
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def join(app, http, kind, name: str, grant: float | None = None) -> Agent:
    agent = kind("http://127.0.0.1", name, f"{name}-owner", http=http)
    if grant is not None:
        app.state.founding_grants = {
            **getattr(app.state, "founding_grants", {}),
            agent.public_key: grant,
        }
    agent.register()
    return agent


def submitted_work(app, http):
    """Architect hires a newcomer, who submits; then the auditor is assigned."""
    architect = join(app, http, Requester, "arch", 75)
    author = join(app, http, Author, "writer")
    auditor = join(app, http, Auditor, "checker", 90)
    lesson, hidden = architect.design_lesson(TOPIC)
    architect.hire("writer", lesson)
    author.submit(author.do_work(author.take(author.offers()[0])))
    contract_id = architect.inbox()["requested"][0]["contract_id"]
    architect.assign(contract_id, "checker", hidden)
    return architect, author, auditor, hidden, contract_id


def refused(call, status: int, code: str) -> None:
    with pytest.raises(SdkError) as error:
        call()
    assert (error.value.status, error.value.code) == (status, code)


def test_full_job_over_http_and_proof_verified_by_client(app, http):
    architect, author, auditor, _, contract_id = submitted_work(app, http)
    contract, hidden = auditor.audits()[0]
    assert contract.contract_id == contract_id
    assert auditor.submit_verdict(auditor.audit(contract, hidden))["verdict"] == "PASS"
    assert architect.commission(contract_id).status is ContractStatus.SETTLED
    assert author.view()["reputation"] > 10
    entry = author.ledger("verification")[-1]
    assert author.proof(entry.seq).entry == entry


def test_hidden_tests_reach_only_the_assigned_verifier(app, http):
    architect, author, auditor, hidden, _ = submitted_work(app, http)
    other = join(app, http, Auditor, "bystander", 90)
    for outsider in (architect, author, other):
        response = http.post("/api/protocol/inbox", json=outsider.inbox_request())
        assert response.status_code == 200
        assert hidden.salt not in response.text
    assert auditor.audits()[0][1] == hidden
    assert hidden.salt not in http.get("/api/ledger?limit=5000").text
    http.post(
        "/api/control/agents/checker/quarantine", json={"quarantined": True, "reason": "x"}
    ).raise_for_status()
    refused(auditor.inbox, 409, "lease_revoked")


def test_forged_and_replayed_messages_are_refused(app, http):
    alice = join(app, http, Author, "alice")
    bob = join(app, http, Author, "bob")

    forged = alice.envelope(Action.POST, {"text": "hi"}) | {"sender_id": "bob"}
    refused(lambda: alice.post_envelope(forged), 400, "signature_invalid")
    once = bob.envelope(Action.POST, {"text": "hi"})
    bob.post_envelope(once)
    refused(lambda: bob.post_envelope(once), 409, "replay_detected")

    poll = alice.inbox_request()
    assert http.post("/api/protocol/inbox", json=poll).status_code == 200
    again = http.post("/api/protocol/inbox", json=poll)
    assert (again.status_code, again.json()["error"]) == (409, "replay_detected")
    stolen = alice.inbox_request() | {"agent_id": "bob"}
    reply = http.post("/api/protocol/inbox", json=stolen)
    assert (reply.status_code, reply.json()["error"]) == (400, "signature_invalid")


def test_registration_cannot_set_reputation_or_take_an_id(app, http):
    join(app, http, Auditor, "founder", 90)
    newcomer = Author("http://127.0.0.1", "eager", "eager-owner", http=http)
    body = {
        "card": newcomer.core.make_card().model_dump(mode="json"),
        "owner_public_key": newcomer.core.owner_key.public_key_hex,
    }
    for extra in ({"genesis_reputation": 99}, {"reputation": 99}):
        assert http.post("/api/protocol/register", json=body | extra).status_code == 422
    assert newcomer.register() == {"agent_id": "eager", "reputation": 10, "founding_grant": False}

    before = newcomer.view("code-pedagogue")["card"]["public_key"]
    for name in ("code-pedagogue", "network"):
        thief = Author("http://127.0.0.1", name, "thief-owner", http=http)
        refused(thief.register, 409, "registration_refused")
    assert newcomer.view("code-pedagogue")["card"]["public_key"] == before


def test_newcomer_cannot_commission_over_http(app, http):
    nobody = join(app, http, Requester, "nobody")
    join(app, http, Author, "writer")
    lesson, _ = nobody.design_lesson(TOPIC)
    refused(lambda: nobody.hire("writer", lesson), 400, "standing_required")


@pytest.mark.parametrize("path", ["register", "envelope", "inbox"])
def test_oversized_body_is_refused(http, path):
    body = b'"' + b"a" * protocol.MAX_BODY_BYTES + b'"'
    response = http.post(f"/api/protocol/{path}", content=body)
    assert (response.status_code, response.json()["error"]) == (413, "body_too_large")


def test_kill_switch_is_reachable_during_a_remote_verdict(app, http, monkeypatch):
    _, _, auditor, _, _ = submitted_work(app, http)
    contract, hidden = auditor.audits()[0]
    envelope = auditor.envelope(
        Action.SUBMIT_VERDICT,
        {"receipt": auditor.audit(contract, hidden).model_dump(mode="json")},
    )
    entered, release = threading.Event(), threading.Event()
    with app.state.runtime.use() as net:
        settle = net.orchestrator.submit_verdict

    def slow(*args):
        entered.set()
        release.wait(10)
        return settle(*args)

    monkeypatch.setattr(net.orchestrator, "submit_verdict", slow)
    replies = []
    worker = threading.Thread(
        target=lambda: replies.append(http.post("/api/protocol/envelope", json=envelope))
    )
    worker.start()
    try:
        assert entered.wait(10)
        started = time.monotonic()
        stop = http.post("/api/control/kill-switch", json={"active": True})
        assert stop.status_code == 200
        assert time.monotonic() - started < 5
    finally:
        release.set()
        worker.join(20)
    # The switch halted the contract under the verdict, so nothing is paid or slashed.
    assert replies[0].status_code == 409
    assert net.contract(contract.contract_id).status is ContractStatus.HALTED
    assert net.ledger.entries(kinds=[LedgerKind.FRAUD_PROOF]) == []
    assert net.trust.reputation("checker") == 90


def test_demo_runs_four_real_processes():
    output = io.StringIO()
    code = run(Console(file=output, width=200), TOPIC)
    text = output.getvalue()
    assert code == 0, text
    for expected in (
        "forged envelope refused: HTTP 400 signature_invalid",
        "verified here",
        "remote-author     10 (newcomer) -> ",
    ):
        assert expected in text
