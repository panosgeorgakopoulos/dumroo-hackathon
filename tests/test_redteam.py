"""Holes our own red team found in the finished build. Each test failed before its fix."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from src import cli
from src.agents import sandbox_backends
from src.agents.sandbox_auditor import SandboxAuditor
from src.api.server import create_app
from src.attacks.bad_work import ShortcutStrategy
from src.core import config
from src.core.exceptions import LeaseRevokedError, RegistrationError
from src.core.models import (
    Action,
    AgentStatus,
    ClaimStatus,
    LessonArtifact,
    LessonContract,
    ScopeOverride,
    TestCase,
    Verdict,
)
from src.network.bootstrap import create_network
from src.network.network import VeriMeshNetwork
from src.network.workflow import author_spec
from src.semantics import audit_lesson

WORKER, AUDITOR, SECOND = "code-pedagogue-beta", "sandbox-auditor", "opentutor-qa"
FALSE = "Binary search works just as well on an unsorted list, so you never need to sort first."


@pytest.fixture
def net() -> Iterator[VeriMeshNetwork]:
    network = create_network(":memory:")
    yield network
    network.close()


class RubberStamp(SandboxAuditor):
    def audit(self, contract, hidden_suite, abort_check=None):
        receipt = super().audit(contract, hidden_suite, abort_check)
        receipt.verdict, receipt.fraud_proof = Verdict.PASS, None
        receipt.signature = self.key.sign(receipt.signing_payload())
        return receipt


def submitted(net: VeriMeshNetwork):
    """A lesson by an author whose owner has no auditor, ready for its verdict."""
    architect, author = net.agent("curriculum-architect"), net.agent(WORKER)
    lesson, hidden = architect.design_lesson("binary_search")
    spec = author_spec("binary_search", preferred=[], excluded=[])
    contract = architect.send(
        Action.OPEN_CONTRACT,
        {
            "worker_id": WORKER,
            "spec": spec.model_dump(mode="json"),
            "lesson": lesson.model_dump(mode="json"),
        },
    )
    contract = author.send(Action.ACCEPT_CONTRACT, {"contract_id": contract.contract_id})
    author.send(
        Action.SUBMIT_WORK,
        {
            "contract_id": contract.contract_id,
            "artifact": author.do_work(contract).model_dump(mode="json"),
        },
    )
    contract = architect.send(
        Action.ASSIGN_VERIFIER,
        {
            "contract_id": contract.contract_id,
            "verifier_id": AUDITOR,
            "hidden_tests": hidden.model_dump(mode="json"),
        },
    )
    return contract, hidden


def settle(net: VeriMeshNetwork, contract, hidden):
    auditor = net.agent(AUDITOR)
    receipt = auditor.audit(contract, hidden)
    return auditor.send(Action.SUBMIT_VERDICT, {"receipt": receipt.model_dump(mode="json")})


def test_a_blind_auditor_inside_the_ring_cannot_rescue_a_forged_pass(
    net: VeriMeshNetwork,
) -> None:
    net.agent(WORKER).strategy = ShortcutStrategy()
    for checker in (AUDITOR, SECOND):
        net.agent(checker).__class__ = RubberStamp
    before = {agent: net.trust.reputation(agent) for agent in (AUDITOR, SECOND)}

    result = settle(net, *submitted(net))

    assert [(v.source, v.verdict) for v in result.dual.votes] == [
        ("assigned", Verdict.PASS),
        ("blind", Verdict.PASS),
        ("network", Verdict.FRAUD_PROOF),
    ]
    assert result.verdict is Verdict.FRAUD_PROOF
    for checker, reputation in before.items():
        assert net.trust.reputation(checker) == reputation - config.FALSE_ATTESTATION_SLASH
        assert net.control.status(checker) is AgentStatus.QUARANTINED


def test_a_quarantined_requester_cannot_have_a_worker_slashed(net: VeriMeshNetwork) -> None:
    net.agent(WORKER).strategy = ShortcutStrategy()
    contract, hidden = submitted(net)
    receipt = net.agent(AUDITOR).audit(contract, hidden)
    before = net.trust.reputation(WORKER)
    net.control.quarantine("curriculum-architect", "human stop")

    with pytest.raises(LeaseRevokedError):
        net.agent(AUDITOR).send(
            Action.SUBMIT_VERDICT, {"receipt": receipt.model_dump(mode="json")}
        )
    assert net.trust.reputation(WORKER) == before


def test_the_vouch_of_a_quarantined_agent_lifts_nobody(net: VeriMeshNetwork) -> None:
    net.trust.init_agent("newcomer", "Someone", 10.0)
    net.trust.vouch(SECOND, "newcomer", 10.0)
    assert net.trust.effective_reputation("newcomer") > 10.0
    net.control.quarantine(SECOND, "human stop")
    assert net.trust.effective_reputation("newcomer") == 10.0


def test_a_canary_respects_a_human_limit_on_running_code(net: VeriMeshNetwork) -> None:
    net.integrity.canary_rate = 1.0
    net.control.tighten_scope(AUDITOR, ScopeOverride(allowed_tools=["submit_verdict"]))
    assert not net.integrity._can_audit(AUDITOR)


# --- the claim checker -------------------------------------------------------


def lesson_about(net: VeriMeshNetwork, text: str) -> tuple[LessonContract, LessonArtifact]:
    contract, _ = submitted(net)
    return contract.lesson, contract.artifact.model_copy(update={"lesson_markdown": text})


@pytest.mark.parametrize(
    "padding",
    [
        "\n".join(f"In case {n} the list must be sorted." for n in range(300)),
        "\n\n".join(f"Find {n} in [{n}, {n + 1}, {n + 2}]: the answer is 0" for n in range(1, 300)),
    ],
    ids=["repeated claims", "worked examples"],
)
def test_padding_cannot_push_a_false_claim_out_of_sight(
    net: VeriMeshNetwork, padding: str
) -> None:
    report = audit_lesson(*lesson_about(net, f"{padding}\n\n{FALSE}"))
    assert report.status is ClaimStatus.CONTRADICTED
    assert report.claims[0].claim == FALSE


def test_true_sentences_about_other_list_functions_are_not_punished(
    net: VeriMeshNetwork,
) -> None:
    """Reversing a list takes the same arguments as sorting one, and is not a broken sort."""
    lesson, artifact = lesson_about(net, "This function works with a list in any order.")
    lesson = lesson.model_copy(
        update={
            "function_name": "reverse_list",
            "public_tests": [
                TestCase(name="short", args=[[1, 2]], expected=[2, 1]),
                TestCase(name="empty", args=[[]], expected=[]),
            ],
        }
    )
    code = "def reverse_list(values):\n    return values[::-1]\n"
    artifact = artifact.model_copy(update={"reference_code": code})
    assert audit_lesson(lesson, artifact).status is not ClaimStatus.CONTRADICTED


# --- the control panel and the command line ----------------------------------


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/control/kill-switch", '{"active": NaN}'),
        ("/api/control/kill-switch", '{"active": 1e400}'),
        ("/api/run/teamwork", '{"topic": "\\ud800"}'),
    ],
)
def test_unencodable_input_is_refused_and_not_a_crash(path: str, body: str) -> None:
    with TestClient(create_app(":memory:"), base_url="http://localhost") as client:
        reply = client.post(path, content=body, headers={"content-type": "application/json"})
        assert reply.status_code in (404, 422)
        assert reply.json()["error"]
        reply = client.post("/api/control/kill-switch", headers={"origin": "http://["})
        assert reply.status_code == 403


def test_a_database_in_use_is_not_erased(tmp_path) -> None:
    path = tmp_path / "net.db"
    running = create_network(path)
    entries = len(running.ledger.entries())
    with pytest.raises(RegistrationError, match="open in another program"):
        create_network(path, reset=True)
    assert len(running.ledger.entries()) == entries
    running.close()
    create_network(path, reset=True).close()


def test_an_impossible_port_is_a_usage_error() -> None:
    with pytest.raises(SystemExit) as stop:
        cli.main(["serve", "--port", "99999"])
    assert stop.value.code == 2


@pytest.mark.parametrize("path", ["register", "envelope", "inbox"])
def test_outside_agents_are_refused_where_no_os_sandbox_works(
    path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sandbox_backends, "_sandbox_exec_works", lambda: False)
    monkeypatch.setattr(sandbox_backends, "_bwrap_prefix", lambda: None)
    monkeypatch.delenv("VERIMESH_ALLOW_UNSANDBOXED", raising=False)
    with TestClient(create_app(":memory:"), base_url="http://localhost") as client:
        reply = client.post(f"/api/protocol/{path}", content="{}")
        assert (reply.status_code, reply.json()["error"]) == (403, "isolation_required")
        monkeypatch.setenv("VERIMESH_ALLOW_UNSANDBOXED", "1")  # the operator accepts the risk
        assert client.post(f"/api/protocol/{path}", content="{}").status_code == 422
