"""Key-free proposal rules, isolation, transaction and concurrent retry checks."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app import main
from app.config import get_settings
from app.db import get_session
from app.models import Order, OrderStatus, Refund, RefundProposal, RefundStatus, Ticket
from app.services import refund_proposals as proposals
from app.services.auth import create_auth_session
from app.services.identity import provision_identity
from app.services.orders import OrderNotFoundError
from app.services.refunds import request_refund


def preview(session, reference_time, order=1004, reason="wrong", items=None):
    return proposals.create_refund_preview(
        1,
        order,
        reason,
        [10041] if items is None else items,
        session=session,
        now=reference_time,
    )


def counts(session):
    return tuple(
        session.scalar(select(func.count()).select_from(model)) for model in (Refund, Ticket)
    )


@pytest.mark.parametrize(
    "reason,items,amount,status",
    [
        ("wrong", [10041], 180, "approved"),
        ("wrong", [10042], 450, "pending"),
        ("cold", [], 50, "approved"),
        ("missing", [10041, 10042], 630, "pending"),
        ("damaged", [10041], 180, "approved"),
    ],
)
def test_preview_has_no_writes_and_confirmation_replays(
    session,
    reference_time,
    reason,
    items,
    amount,
    status,
):
    result = preview(session, reference_time, reason=reason, items=items)
    assert (result["amount"], result["refund_status"]) == (amount, status)
    assert counts(session) == (0, 0)
    token = result["proposal"]["token"]
    stored = session.scalar(select(RefundProposal))
    assert token not in str(stored.__dict__)
    first = proposals.confirm_refund_proposal(1, token, session=session, now=reference_time)
    assert first[0] == 200 and first[1]["replayed"] is False
    assert first[1]["result"]["data"]["amount"] == amount
    retry = proposals.confirm_refund_proposal(
        1,
        token,
        session=session,
        now=reference_time + timedelta(days=1),
    )
    assert retry[0] == 200 and retry[1]["replayed"] is True
    assert retry[1]["result"] == first[1]["result"]
    assert counts(session) == (1, 0)


@pytest.mark.parametrize(
    "order,reason,items,outcome,amount",
    [
        (1001, "late", [], "eligible", 40),
        (1001, "not_arrived", [], "handoff", None),
        (1005, "wrong", [10051], "ineligible", None),
        (1004, "late", [], "ineligible", None),
        (1002, "cold", [], "ineligible", None),
        (1004, "wrong", [], "ineligible", None),
        (1004, "not_arrived", [20011], "ineligible", None),
    ],
)
def test_preview_outcomes(session, reference_time, order, reason, items, outcome, amount):
    result = preview(session, reference_time, order, reason, items)
    assert result["outcome"] == outcome and result["amount"] == amount
    assert bool(result["proposal"]) == (outcome != "ineligible")
    assert counts(session) == (0, 0)


def test_foreign_item_is_rejected_before_a_guided_handoff(session, reference_time):
    # Chat can hand duplicate requests to staff; a guided preview must first own every item.
    existing = request_refund(1, 1004, "cold", session=session)
    assert existing.ok

    guided = preview(session, reference_time, reason="wrong", items=[20011])
    assert guided["outcome"] == "ineligible" and guided["proposal"] is None
    assert guided["item_ids"] == [] and "do not belong" in guided["message"]
    assert counts(session) == (1, 0)

    chat = request_refund(1, 1004, "wrong", [20011], session=session)
    assert chat.data["existing_refund_id"] == existing.data["refund_id"]
    assert chat.data["handoff"] and counts(session) == (1, 1)


def test_quantities_normalization_and_zero_value(session, reference_time):
    order = session.get(Order, 1004)
    order.items[0].qty = 2
    result = preview(session, reference_time, items=[10041, 10041])
    assert result["amount"] == 360 and result["item_ids"] == [10041]
    order.items[0].price = 0
    result = preview(session, reference_time)
    assert result["outcome"] == "ineligible" and counts(session) == (0, 0)


@pytest.mark.parametrize("minutes,eligible", [(30, False), (31, True)])
@pytest.mark.parametrize("delivered", [False, True])
def test_delay_boundary(session, reference_time, minutes, eligible, delivered):
    order = session.get(Order, 1001)
    order.eta = reference_time - timedelta(minutes=minutes)
    if delivered:
        order.status = OrderStatus.DELIVERED
        order.delivered_at = reference_time
    result = preview(session, reference_time, 1001, "late", [])
    assert (result["outcome"] == "eligible") == eligible
    order.delivery_fee = 0
    assert preview(session, reference_time, 1001, "late", [])["outcome"] == "ineligible"


@pytest.mark.parametrize(
    "age,eligible", [(timedelta(hours=24), True), (timedelta(hours=24, microseconds=1), False)]
)
def test_report_boundary(session, reference_time, age, eligible):
    session.get(Order, 1004).delivered_at = reference_time - age
    assert (preview(session, reference_time)["outcome"] == "eligible") == eligible


@pytest.mark.parametrize("state", list(RefundStatus))
def test_duplicate_handoff_is_idempotent(session, reference_time, state):
    refund = Refund(order_id=1004, amount=50, reason="cold", status=state)
    session.add(refund)
    session.flush()
    result = preview(session, reference_time)
    assert result["outcome"] == "handoff" and counts(session) == (1, 0)
    token = result["proposal"]["token"]
    first = proposals.confirm_refund_proposal(1, token, session=session, now=reference_time)
    second = proposals.confirm_refund_proposal(1, token, session=session, now=reference_time)
    assert first[1]["result"] == second[1]["result"]
    assert first[1]["result"]["data"]["handoff"] and counts(session) == (1, 1)


def test_never_arrived_confirm_once(session, reference_time):
    result = preview(session, reference_time, 1001, "not_arrived", [])
    token = result["proposal"]["token"]
    assert proposals.confirm_refund_proposal(1, token, session=session)[0] == 200
    assert proposals.confirm_refund_proposal(1, token, session=session)[1]["replayed"]
    assert counts(session) == (0, 1)


@pytest.mark.parametrize("change", ["status", "fee", "item", "window", "chat"])
def test_changed_proposal_never_executes(session, reference_time, change):
    result = preview(session, reference_time)
    order = session.get(Order, 1004)
    if change == "status":
        order.status = OrderStatus.CANCELLED
    elif change == "fee":
        order.delivery_fee += 1
    elif change == "item":
        order.items[0].name = "Changed item"
    elif change == "window":
        order.delivered_at = reference_time - timedelta(days=2)
    else:
        request_refund(1, 1004, "cold", session=session)
    session.flush()
    before = counts(session)
    response = proposals.confirm_refund_proposal(
        1,
        result["proposal"]["token"],
        session=session,
        now=reference_time,
    )
    assert response[0] == 409 and counts(session) == before
    assert session.scalar(select(RefundProposal)).status == "stale"


def test_distinct_proposals_and_private_tokens(session, reference_time):
    first = preview(session, reference_time)["proposal"]["token"]
    second = preview(session, reference_time)["proposal"]["token"]
    for token in (first, "a" * 43, "bad"):
        assert proposals.confirm_refund_proposal(2, token, session=session)[0] == 404
    with pytest.raises(OrderNotFoundError):
        proposals.create_refund_preview(1, 2001, "cold", session=session)
    assert proposals.confirm_refund_proposal(1, first, session=session)[0] == 200
    assert proposals.confirm_refund_proposal(1, second, session=session)[0] == 409
    assert proposals.confirm_refund_proposal(2, first, session=session)[0] == 404
    assert counts(session) == (1, 0)


@pytest.fixture
def client(monkeypatch, engine, session):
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


def api_preview(client):
    response = client.post(
        "/api/refunds/preview",
        json={
            "order_id": 1004,
            "reason": "wrong",
            "item_ids": [10041],
        },
    )
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    return response.json()["proposal"]["token"]


@pytest.mark.parametrize(
    "field,value",
    [("amount", 999), ("customer_id", 2), ("status", "approved"), ("item_ids", [True])],
)
def test_strict_api(client, field, value):
    response = client.post(
        "/api/refunds/preview",
        json={
            "order_id": 1004,
            "reason": "wrong",
            "item_ids": [10041],
            field: value,
        },
    )
    assert response.status_code == 422
    assert (
        client.post("/api/refunds/confirm", json={"proposal_token": "bad", "amount": 1}).status_code
        == 422
    )


@pytest.mark.parametrize("expired", [False, True])
def test_failed_proposal_state_commits(client, engine, expired):
    token = api_preview(client)
    with Session(engine) as db, db.begin():
        row = db.scalar(select(RefundProposal))
        if expired:
            row.expires_at = row.created_at
        else:
            db.get(Order, 1004).delivery_fee += 10
    response = client.post("/api/refunds/confirm", json={"proposal_token": token})
    assert response.status_code == (410 if expired else 409)
    assert response.headers["cache-control"] == "no-store"
    with Session(engine) as db:
        assert db.scalar(select(RefundProposal)).status == ("expired" if expired else "stale")
        assert counts(db) == (0, 0)


def test_api_replay_and_commit_failure(client, engine):
    token = api_preview(client)

    def failed_commit():
        with Session(engine) as db, db.begin():
            yield db
            row = db.scalar(select(RefundProposal))
            if row is not None and row.status == "consumed":
                raise SQLAlchemyError("private commit failed")

    original = client.app.dependency_overrides[get_session]
    client.app.dependency_overrides[get_session] = failed_commit
    response = client.post("/api/refunds/confirm", json={"proposal_token": token})
    assert response.status_code == 503
    client.app.dependency_overrides[get_session] = original
    with Session(engine) as db:
        assert counts(db) == (0, 0) and db.scalar(select(RefundProposal)).status == "open"
    first = client.post("/api/refunds/confirm", json={"proposal_token": token})
    retry = client.post("/api/refunds/confirm", json={"proposal_token": token})
    assert first.status_code == retry.status_code == 200
    assert first.json()["result"] == retry.json()["result"] and retry.json()["replayed"]


def test_injected_session_rollback_is_atomic(session, engine, reference_time):
    token = preview(session, reference_time)["proposal"]["token"]
    session.commit()
    assert proposals.confirm_refund_proposal(1, token, session=session)[0] == 200
    session.rollback()
    with Session(engine) as db:
        assert counts(db) == (0, 0) and db.scalar(select(RefundProposal)).status == "open"


def test_session_auth_csrf_and_cross_customer(client, monkeypatch, engine):
    for name, value in {
        "LOCAL_DEMO_MODE": "0",
        "PUBLIC_BASE_URL": "http://testserver",
        "OIDC_ISSUER": "https://id.example",
        "OIDC_CLIENT_ID": "test",
        "OIDC_CLIENT_SECRET": "test",
    }.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    body = {"order_id": 1004, "reason": "cold"}
    assert client.post("/api/refunds/preview", json=body).status_code == 401
    assert client.post("/api/refunds/confirm", json={"proposal_token": "bad"}).status_code == 401
    with Session(engine) as db, db.begin():
        identity = provision_identity("https://id.example", "user", customer_id=1, session=db)
        raw, auth = create_auth_session(identity.id, session=db, ttl_seconds=3600)
        csrf = auth.csrf_token
    client.cookies.set("qb_session", raw)
    for header in ({}, {"X-CSRF-Token": "bad"}):
        assert client.post("/api/refunds/preview", json=body, headers=header).status_code == 403
        assert (
            client.post(
                "/api/refunds/confirm", json={"proposal_token": "bad"}, headers=header
            ).status_code
            == 403
        )
    headers = {"X-CSRF-Token": csrf}
    result = client.post("/api/refunds/preview", json=body, headers=headers)
    token = result.json()["proposal"]["token"]
    assert (
        client.post(
            "/api/refunds/preview", json={**body, "order_id": 2001}, headers=headers
        ).status_code
        == 404
    )
    with Session(engine) as db, db.begin():
        identity = provision_identity("https://id.example", "other", customer_id=2, session=db)
        raw, auth = create_auth_session(identity.id, session=db, ttl_seconds=3600)
        csrf = auth.csrf_token
    client.cookies.set("qb_session", raw)
    assert (
        client.post(
            "/api/refunds/confirm", json={"proposal_token": token}, headers={"X-CSRF-Token": csrf}
        ).status_code
        == 404
    )


@pytest.mark.parametrize(
    "distinct,handoff", [(False, False), (True, False), (False, True), (True, True)]
)
def test_postgres_concurrent_confirmation(engine, session, reference_time, distinct, handoff):
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires QUICKBITE_TEST_DATABASE_URL")
    first = preview(session, reference_time, reason="not_arrived" if handoff else "wrong")
    second = (
        preview(session, reference_time, reason="not_arrived" if handoff else "wrong")
        if distinct
        else first
    )
    session.commit()
    barrier = Barrier(2)

    def confirm(token):
        with Session(engine) as db, db.begin():
            barrier.wait(timeout=10)
            return proposals.confirm_refund_proposal(1, token, session=db)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(confirm, row["proposal"]["token"]) for row in (first, second)]
        responses = [future.result(timeout=20) for future in futures]
    assert sorted(code for code, _ in responses) == ([200, 409] if distinct else [200, 200])
    if not distinct:
        assert responses[0][1]["result"] == responses[1][1]["result"]
    assert counts(session) == ((0, 1) if handoff else (1, 0))


def test_migration_0004_preserves_rows_and_downgrades(engine):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect, text

    from app.config import PROJECT_ROOT
    from app.models import Customer

    cfg = Config()
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0003_auth_sessions")
        conn.execute(Customer.__table__.insert().values(id=1, name="Preserved"))
        command.upgrade(cfg, "head")
        schema = (conn.get_execution_options().get("schema_translate_map") or {}).get(None)
        table = f'"{schema}".alembic_version' if schema else "alembic_version"
        assert conn.execute(text(f"SELECT version_num FROM {table}")).scalar_one() == (
            "0007_notifications"
        )
    with Session(engine) as db:
        assert db.get(Customer, 1).name == "Preserved"
        assert db.scalar(select(func.count()).select_from(RefundProposal)) == 0
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0003_auth_sessions")
        schema = (conn.get_execution_options().get("schema_translate_map") or {}).get(None)
        assert "refund_proposals" not in inspect(conn).get_table_names(schema=schema)
        command.upgrade(cfg, "head")
