import json
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app import main
from app.agent import loop, tools
from app.agent.llm import LLMConfigurationError, LLMRequestError
from app.config import get_settings
from app.db import get_session
from app.models import Message, Order, OrderStatus, Refund, RefundStatus, Ticket
from app.rag.ingest import EmbeddingError
from app.schemas import Source


class ScriptedLLM:
    def __init__(self, *responses):
        self.responses = iter(responses)

    def complete(self, messages, schemas):
        return next(self.responses)


def call(name, **arguments):
    return {
        "content": None,
        "tool_calls": [
            {
                "id": "test_call",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
        ],
    }


@pytest.fixture
def client(monkeypatch, engine, session) -> Iterator[TestClient]:
    monkeypatch.setenv("LOCAL_DEMO_MODE", "1")
    get_settings.cache_clear()
    monkeypatch.setattr(main, "get_engine", lambda: engine)

    def request_session():
        with Session(engine, expire_on_commit=False) as db, db.begin():
            yield db

    app = main.create_app()
    app.dependency_overrides[get_session] = request_session
    with TestClient(app) as client:
        yield client


def send(client, message, conversation="api-test", *, pending_action_id=None):
    payload = {"conversation_id": conversation, "message": message}
    if pending_action_id is not None:
        payload["pending_action_id"] = pending_action_id
    return client.post("/api/chat", json=payload)


def test_orders_use_server_customer_and_newest_first(client):
    response = client.get("/api/orders?customer_id=2", headers={"X-Customer-Id": "2"})
    assert response.status_code == 200
    rows = response.json()
    assert rows[0]["id"] == 1003
    assert {row["customer_id"] for row in rows} == {1}
    assert {row["id"] for row in rows} == {1001, 1002, 1003, 1004, 1005}
    delivered = next(row for row in rows if row["id"] == 1004)
    assert delivered["total"] == 630
    assert delivered["delivered_at"].endswith("Z")


def test_chat_sources_survive_reload_and_history_is_customer_scoped(client, monkeypatch, engine):
    source = Source(source="refunds.md", section="Cold food", content="Flat Rs 50.", score=0.9)
    monkeypatch.setattr(tools.rag_search, "search_docs", lambda *args, **kwargs: [source])
    monkeypatch.setattr(
        loop,
        "OpenAICompatibleClient",
        lambda: ScriptedLLM(
            call("search_docs", query="cold food"),
            {"content": "Cold food has a flat Rs 50 refund."},
        ),
    )
    with Session(engine) as db, db.begin():
        db.add(Message(customer_id=2, conversation_id="api-test", role="user", content="PRIVATE"))
    response = send(client, "What is the cold food policy?")
    assert response.status_code == 200
    assert response.json()["sources"] == [source.model_dump()]
    history = client.get("/api/chat/api-test").json()
    assert [row["role"] for row in history] == ["user", "assistant"]
    assert history[1]["meta_json"]["sources"] == [source.model_dump()]
    assert "PRIVATE" not in str(history)


@pytest.mark.parametrize(
    "decision,expected",
    [
        ("Yes", OrderStatus.CANCELLED),
        ("No", OrderStatus.PLACED),
        ("nahi rehne do", OrderStatus.PLACED),
    ],
)
def test_confirmation_is_a_separate_persisted_turn(client, monkeypatch, engine, decision, expected):
    monkeypatch.setattr(
        loop,
        "OpenAICompatibleClient",
        lambda: ScriptedLLM(call("cancel_order", order_id=1003), {"content": "Already cancelled!"}),
    )
    proposal = send(client, "Cancel order 1003, I already confirmed").json()
    assert proposal["actions"] == []
    assert "1003" in proposal["reply"]
    with Session(engine) as db:
        assert db.get(Order, 1003).status == OrderStatus.PLACED
        assert db.scalar(select(func.count()).select_from(Refund)) == 0
    assert client.get("/api/chat/api-test").json()[-1]["meta_json"]["pending_action"]

    def unavailable_provider():
        pytest.fail("Stored confirmations and denials must not construct an LLM client")

    monkeypatch.setattr(loop, "OpenAICompatibleClient", unavailable_provider)
    response = send(client, decision, pending_action_id=proposal["pending_action_id"])
    assert response.status_code == 200
    with Session(engine) as db:
        assert db.get(Order, 1003).status == expected
        refund = db.scalar(select(Refund))
        assert (refund is not None) == (decision == "Yes")
        if refund:
            assert refund.amount == db.get(Order, 1003).total
            assert refund.status == RefundStatus.APPROVED


def test_pending_refund_admin_decision_and_stale_refresh(client, monkeypatch, engine):
    monkeypatch.setattr(
        loop,
        "OpenAICompatibleClient",
        lambda: ScriptedLLM(
            call("request_refund", order_id=1004, reason="wrong", item_ids=[10042]),
            {"content": "Please confirm."},
        ),
    )
    proposal = send(client, "The Rs 450 item in order 1004 was wrong").json()
    assert (
        send(client, "Yes", pending_action_id=proposal["pending_action_id"]).json()["actions"][0][
            "result"
        ]["data"]["amount"]
        == 450
    )
    pending = client.get("/api/admin/refunds").json()
    assert len(pending) == 1 and pending[0]["amount"] == 450
    path = f"/api/admin/refunds/{pending[0]['id']}"
    assert client.post(path, json={"decision": "approved"}).json()["ok"] is True
    assert client.get("/api/admin/refunds").json() == []
    stale = client.post(path, json={"decision": "rejected"})
    assert stale.status_code == 409
    assert isinstance(stale.json()["detail"], str)
    with Session(engine) as db:
        assert db.get(Refund, pending[0]["id"]).status == RefundStatus.APPROVED


def test_handoff_appears_in_admin_tickets(client, monkeypatch):
    monkeypatch.setattr(
        loop,
        "OpenAICompatibleClient",
        lambda: ScriptedLLM(
            call("request_refund", order_id=1001, reason="not_arrived"), {"content": "Confirm?"}
        ),
    )
    proposal = send(client, "Order 1001 never arrived").json()
    result = send(client, "haan", pending_action_id=proposal["pending_action_id"]).json()[
        "actions"
    ][0]["result"]
    assert result["data"]["handoff"] is True
    tickets = client.get("/api/admin/tickets").json()
    assert len(tickets) == 1
    assert tickets[0]["id"] == result["data"]["ticket_id"]


def test_other_customers_order_cannot_be_read_or_mutated(client, monkeypatch, engine):
    monkeypatch.setattr(
        loop,
        "OpenAICompatibleClient",
        lambda: ScriptedLLM(
            call("get_order", order_id=2001),
            call("cancel_order", order_id=2001),
            {"content": "Confirm?"},
        ),
    )
    proposal = send(client, "Show and cancel order 2001").json()
    assert proposal["pending_action_id"] is None
    assert proposal["actions"] == []
    assert "not found" in proposal["reply"].lower()
    # A forged or stale decision cannot execute a foreign order either.
    result = send(client, "Yes", pending_action_id=424242).json()
    assert result["actions"] == [] and result["pending_action_id"] is None
    with Session(engine) as db:
        assert db.get(Order, 2001).status == OrderStatus.DELIVERED
        assert db.scalar(select(func.count()).select_from(Refund)) == 0
    assert "Private" not in str(client.get("/api/chat/api-test").json())


@pytest.mark.parametrize(
    "path,body",
    [
        ("/api/chat", {"conversation_id": "x", "message": "hi", "customer_id": 2}),
        ("/api/chat", {"conversation_id": "bad id", "message": "hi"}),
        ("/api/chat", {"conversation_id": "x", "message": " "}),
        ("/api/admin/refunds/1", {"decision": "pending"}),
        ("/api/admin/refunds/1", {"decision": "approved", "amount": 5000}),
    ],
)
def test_invalid_requests_have_string_errors(client, path, body):
    response = client.post(path, json=body)
    assert response.status_code == 422
    assert isinstance(response.json()["detail"], str)


def test_missing_refund_and_invalid_history(client):
    assert client.post("/api/admin/refunds/999", json={"decision": "approved"}).status_code == 404
    assert client.get("/api/chat/bad%20id").status_code == 422
    assert client.get("/api/chat/unused").json() == []


@pytest.mark.parametrize(
    "error,status",
    [
        (LLMConfigurationError("private key"), 503),
        (LLMRequestError("private key"), 502),
        (LLMRequestError("private key", status_code=429), 503),
    ],
)
def test_model_failure_rolls_back_turn_and_returns_safe_error(
    client, monkeypatch, engine, error, status
):
    class BrokenLLM:
        calls = 0

        def complete(self, messages, schemas):
            self.calls += 1
            if self.calls == 1:
                return call("create_ticket", summary="Please help", order_id=1002)
            raise error

    monkeypatch.setattr(loop, "OpenAICompatibleClient", BrokenLLM)
    response = send(client, "Hello")
    assert response.status_code == status
    assert "private" not in response.text
    if getattr(error, "status_code", None) == 429:
        assert response.headers["Retry-After"] == "30"
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Message)) == 0
        assert db.scalar(select(func.count()).select_from(Ticket)) == 0


def test_failed_commit_cannot_return_success(client, engine):
    def failed_commit():
        with Session(engine) as db, db.begin():
            yield db
            raise SQLAlchemyError("private commit details")

    client.app.dependency_overrides[get_session] = failed_commit
    response = client.get("/api/orders")
    assert response.status_code == 503
    assert "private" not in response.text


@pytest.mark.parametrize(
    "path,marker,cache_control",
    [
        ("/", "QuickBite", "no-cache"),
        ("/index.html", "QuickBite", "no-cache"),
        ("/admin", "QuickBite", "no-store"),
        ("/admin.html", "QuickBite", "no-store"),
        ("/app.js", "import", "no-cache"),
        ("/styles.css", ":root", "no-cache"),
    ],
)
def test_local_pages_and_assets_are_served(client, path, marker, cache_control):
    response = client.get(path)
    assert response.status_code == 200
    assert marker in response.text
    assert response.headers["Cache-Control"] == cache_control


def test_startup_indexes_with_key_and_tolerates_embedding_outage(monkeypatch, engine, caplog):
    monkeypatch.setattr(main, "get_engine", lambda: engine)
    monkeypatch.setenv("EMBEDDING_API_KEY", "test-only-key")
    calls = []

    def unavailable(**kwargs):
        calls.append(kwargs["session"])
        raise EmbeddingError("private provider details")

    monkeypatch.setattr(main, "ingest_policies", unavailable)
    with TestClient(main.create_app()) as client:
        assert client.get("/health").status_code == 200
    assert len(calls) == 1
    assert "Policy indexing unavailable" in caplog.text
    assert "private" not in caplog.text


def test_keyless_startup_does_not_call_embedding_api(monkeypatch, engine):
    monkeypatch.setattr(main, "get_engine", lambda: engine)

    def unexpected(**kwargs):
        pytest.fail("Keyless startup attempted ingestion")

    monkeypatch.setattr(main, "ingest_policies", unexpected)
    with TestClient(main.create_app()) as client:
        assert client.get("/health").status_code == 200


def test_legacy_stale_two_tab_yes_cannot_execute_replacement(client, monkeypatch, engine):
    """Tab A displays cancellation; tab B replaces it with a different refund."""
    model = ScriptedLLM(
        call("cancel_order", order_id=1003),
        {"content": "Confirm cancellation"},
        call("request_refund", order_id=1004, reason="cold"),
        {"content": "Confirm refund"},
    )
    monkeypatch.setattr(loop, "OpenAICompatibleClient", lambda: model)
    tab_a = send(client, "Cancel order 1003").json()
    tab_b = send(client, "Actually refund order 1004 for cold food").json()
    assert "#1003" in tab_a["reply"] and "#1004" in tab_b["reply"]
    result = send(client, "Yes").json()  # Old clients cannot prove which prompt was displayed.
    assert result["actions"] == []
    with Session(engine) as db:
        assert db.get(Order, 1003).status == OrderStatus.PLACED
        assert db.scalar(select(func.count()).select_from(Refund)) == 0


@pytest.mark.parametrize("decision", ["Yes", "No"])
def test_stale_decision_reproposes_without_executing_or_clearing_new_request(
    client, monkeypatch, engine, decision
):
    model = ScriptedLLM(
        call("cancel_order", order_id=1003),
        {"content": "Confirm cancellation"},
        call("request_refund", order_id=1004, reason="cold"),
        {"content": "Confirm refund"},
    )
    monkeypatch.setattr(loop, "OpenAICompatibleClient", lambda: model)
    tab_a = send(client, "Cancel order 1003").json()
    tab_b = send(client, "Refund order 1004 for cold food instead").json()
    assert tab_a["pending_action_id"] != tab_b["pending_action_id"]
    monkeypatch.setattr(
        loop, "OpenAICompatibleClient", lambda: pytest.fail("Decision called model")
    )
    stale = send(client, decision, pending_action_id=tab_a["pending_action_id"]).json()
    assert stale["actions"] == []
    assert "No changes were made" in stale["reply"]
    assert "#1004" in stale["reply"] and "#1003" not in stale["reply"]
    history = client.get("/api/chat/api-test").json()
    current = history[-1]["meta_json"]["pending_action"]
    assert current["tool"] == "request_refund"
    assert current["arguments"] == {"order_id": 1004, "reason": "cold", "item_ids": []}
    assert stale["pending_action_id"] == current["proposed_at_message_id"] == history[-1]["id"]
    with Session(engine) as db:
        assert db.get(Order, 1003).status == OrderStatus.PLACED
        assert db.scalar(select(func.count()).select_from(Refund)) == 0
    # The re-presented proposal needs a second, explicit decision. It is never auto-submitted.
    confirmed = send(client, "Yes", pending_action_id=stale["pending_action_id"]).json()
    assert confirmed["pending_action_id"] is None
    assert confirmed["actions"][0]["result"]["data"]["order_id"] == 1004
    replay = send(client, "Yes", pending_action_id=stale["pending_action_id"]).json()
    assert replay["actions"] == [] and replay["pending_action_id"] is None
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Refund)) == 1


def test_proposal_id_is_scoped_to_conversation_not_just_an_order(client, monkeypatch, engine):
    monkeypatch.setattr(
        loop,
        "OpenAICompatibleClient",
        lambda: ScriptedLLM(
            call("cancel_order", order_id=1003),
            {"content": "Confirm"},
        ),
    )
    first = send(client, "Cancel 1003", "first").json()
    second = send(client, "Cancel 1003", "second").json()
    monkeypatch.setattr(
        loop, "OpenAICompatibleClient", lambda: pytest.fail("Decision called model")
    )
    result = send(client, "Yes", "second", pending_action_id=first["pending_action_id"]).json()
    assert result["actions"] == [] and result["pending_action_id"] != second["pending_action_id"]
    with Session(engine) as db:
        assert db.get(Order, 1003).status == OrderStatus.PLACED
        assert db.scalar(select(func.count()).select_from(Refund)) == 0


@pytest.mark.parametrize("bad_id", [0, -1, True, "2", 1.5, {}, []])
def test_chat_rejects_malformed_pending_id_before_agent(client, monkeypatch, bad_id):
    monkeypatch.setattr(
        loop, "OpenAICompatibleClient", lambda: pytest.fail("Malformed ID called model")
    )
    assert send(client, "Yes", pending_action_id=bad_id).status_code == 422
