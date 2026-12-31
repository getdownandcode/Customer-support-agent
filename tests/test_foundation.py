import importlib
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.orm import Session

from app.config import Settings
from app.db import init_db, session_scope
from app.models import (
    Customer,
    DocChunk,
    Message,
    Order,
    OrderStatus,
    Refund,
    RefundStatus,
    Ticket,
)
from app.schemas import ChatRequest, OrderOut
from scripts.seed import seed_data


def test_seed_matches_demo_scenarios(session: Session, reference_time: datetime):
    orders = {order.id: order for order in session.scalars(select(Order))}
    assert set(orders) == {1001, 1002, 1003, 1004, 1005, 2001}
    assert {order.id for order in orders.values() if order.customer_id == 1} == {
        1001,
        1002,
        1003,
        1004,
        1005,
    }
    assert orders[1001].status == OrderStatus.ON_THE_WAY
    assert reference_time - orders[1001].eta == timedelta(minutes=40)
    assert orders[1002].status == OrderStatus.PREPARING
    assert orders[1003].status == OrderStatus.PLACED
    assert max(orders.values(), key=lambda order: order.placed_at).id == 1003
    assert reference_time - orders[1004].delivered_at == timedelta(hours=1)
    assert [item.price for item in orders[1004].items] == [180, 450]
    assert reference_time - orders[1005].delivered_at == timedelta(days=3)
    assert orders[2001].customer_id == 2
    for order in orders.values():
        subtotal = sum(item.price * item.qty for item in order.items)
        assert type(order.total) is int
        assert order.delivery_fee == (0 if subtotal > 499 else 40)
        assert order.total == subtotal + order.delivery_fee
        assert order.placed_at.utcoffset() == timedelta(0)


def test_seed_resets_operational_data_and_moves_times(session: Session, reference_time: datetime):
    session.add_all(
        [
            Refund(order_id=1004, amount=50, reason="cold", status=RefundStatus.APPROVED),
            Ticket(customer_id=1, order_id=1004, summary="Help"),
            Message(conversation_id="demo", customer_id=1, role="user", content="Hi"),
            DocChunk(
                source="refunds.md", section="Cold food", content="Rs 50", embedding=[0.0] * 384
            ),
        ]
    )
    session.commit()
    later = reference_time + timedelta(days=14)
    seed_data(session, now=later)
    session.commit()
    session.expire_all()
    for model in (Refund, Ticket, Message):
        assert session.scalar(select(func.count()).select_from(model)) == 0
    assert session.scalar(select(func.count()).select_from(Customer)) == 2
    assert session.scalar(select(func.count()).select_from(DocChunk)) == 1
    assert later - session.get(Order, 1001).eta == timedelta(minutes=40)


def test_database_prevents_duplicate_refunds(session: Session):
    session.add_all(
        [
            Refund(order_id=1004, amount=50, reason="cold", status=RefundStatus.APPROVED),
            Refund(order_id=1004, amount=180, reason="wrong", status=RefundStatus.PENDING),
        ]
    )
    with pytest.raises(IntegrityError):
        session.flush()


@pytest.mark.parametrize("amount", [-1])
def test_database_rejects_negative_money(session: Session, amount: int):
    session.add(Refund(order_id=1004, amount=amount, reason="cold", status=RefundStatus.APPROVED))
    with pytest.raises(IntegrityError):
        session.flush()


def test_database_rejects_unowned_foreign_key(session: Session):
    session.add(Ticket(customer_id=999, summary="Unknown customer"))
    with pytest.raises(IntegrityError):
        session.flush()


def test_database_rejects_naive_datetimes(session: Session):
    session.get(Order, 1003).placed_at = datetime(2026, 1, 1)
    with pytest.raises(StatementError, match="must include a timezone"):
        session.flush()


def test_seed_rejects_naive_reference_before_resetting(session: Session):
    with pytest.raises(ValueError, match="must include a timezone"):
        seed_data(session, now=datetime(2026, 1, 1))
    assert session.scalar(select(func.count()).select_from(Order)) == 6


def test_order_schema_serializes_integer_rupees_and_utc(session: Session):
    payload = OrderOut.model_validate(session.get(Order, 1004)).model_dump(mode="json")
    assert payload["total"] == 630
    assert payload["delivered_at"].endswith("Z")
    assert payload["items"][0]["id"] == 10041


def test_settings_read_provider_configuration_without_exposing_key(monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://provider.example/v1")
    monkeypatch.setenv("LLM_API_KEY", "test-only-secret")
    monkeypatch.setenv("LLM_MODEL", "tool-calling-model")
    monkeypatch.setenv("EMBEDDING_API_KEY", "embedding-test-secret")
    settings = Settings(_env_file=None)
    assert settings.llm_base_url == "https://provider.example/v1"
    assert settings.llm_model == "tool-calling-model"
    assert settings.llm_api_key.get_secret_value() == "test-only-secret"
    assert settings.embedding_api_key.get_secret_value() == "embedding-test-secret"
    assert "test-only-secret" not in repr(settings)
    assert "embedding-test-secret" not in repr(settings)


@pytest.mark.parametrize("limit", [0, 6])
def test_settings_cannot_expand_the_tool_budget(limit: int):
    with pytest.raises(ValueError):
        Settings(_env_file=None, max_tool_calls=limit)


@pytest.mark.parametrize("message", ["", " ", "\n\t"])
def test_chat_rejects_blank_input(message: str):
    with pytest.raises(ValueError):
        ChatRequest(conversation_id="demo", message=message)


def test_chat_cannot_override_server_customer():
    with pytest.raises(ValueError):
        ChatRequest(conversation_id="demo", message="Hello", customer_id=2)


def test_shared_modules_import_without_llm_key(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    for module in (
        "app.services.orders",
        "app.services.refunds",
        "app.services.tickets",
        "app.rag.ingest",
        "app.rag.search",
        "app.agent.llm",
        "app.agent.loop",
    ):
        assert importlib.import_module(module)


def test_health_checks_database(monkeypatch, engine):
    from app import main

    monkeypatch.setattr(main, "get_engine", lambda: engine)
    response = TestClient(main.app).get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_health_reports_database_failure_without_leaking_details(monkeypatch):
    from app import main

    def broken_engine():
        raise RuntimeError("private connection details")

    monkeypatch.setattr(main, "get_engine", broken_engine)
    response = TestClient(main.app).get("/health")
    assert response.status_code == 503
    assert "private" not in response.text


def test_injected_session_is_not_committed_by_session_scope(session: Session):
    with session_scope(session) as borrowed:
        borrowed.add(Customer(id=3, name="Transient"))
        borrowed.flush()
    session.rollback()
    assert session.get(Customer, 3) is None


def test_released_savepoint_is_rolled_back_with_the_callers_transaction(session: Session):
    with session.begin_nested():
        session.add(Customer(id=3, name="Transient savepoint"))
        session.flush()
    session.rollback()
    assert session.get(Customer, 3) is None


def test_schema_initialization_is_idempotent(engine):
    init_db(engine)
    init_db(engine)
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(Customer)) == 0
