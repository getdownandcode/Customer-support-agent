from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import main
from app.config import get_settings
from app.db import get_session
from app.models import (
    Customer,
    Identity,
    IdentityRole,
    Message,
    Notification,
    Order,
    Refund,
    Ticket,
)
from app.schemas import Result
from app.services import showcase as service
from app.services.auth import create_auth_session
from app.services.identity import resolve_identity
from app.services.notifications import list_notifications, mark_notification_read
from app.services.requests import RequestNotFoundError, get_request, list_requests
from app.services.tickets import close_ticket, create_ticket, get_staff_ticket
from scripts import showcase


def test_scoped_fixtures_and_timelines(session):
    before = session.execute(select(Order.id, Order.status, Order.total)).all()
    demo = showcase.prepare_customer(session)
    mapping = showcase.populate(session, demo)
    assert len(mapping) == 5
    assert (
        session.execute(
            select(Order.id, Order.status, Order.total).where(Order.customer_id != demo)
        ).all()
        == before
    )
    requests = list_requests(demo, session=session).items
    assert {(r.kind, r.status, r.amount) for r in requests} == {
        ("refund", "pending", 450),
        ("refund", "approved", 180),
        ("ticket", "open", None),
        ("ticket", "closed", None),
    }
    for row in requests:
        assert row.order_id in mapping.values()
        with pytest.raises(RequestNotFoundError):
            get_request(1, row.kind, row.id, session=session)
        detail = get_request(demo, row.kind, row.id, session=session)
        assert detail.events[0].kind == "created"
        if row.kind == "ticket":
            assert len(detail.replies) == 1
            staff = get_staff_ticket(row.id, session=session)
            assert not staff.legacy_context
            assert [m.role for m in staff.conversation_messages] == ["user", "assistant"]
            assert all(m.content.startswith("Demo ") for m in staff.conversation_messages)
        if row.status == "closed":
            assert [e.kind for e in detail.events] == ["created", "closed"]
    assert list_notifications(demo, session=session).unread_count == 3
    assert list_notifications(1, session=session).unread_count == 0


def test_idempotent_after_real_demo_interactions(session):
    demo = showcase.prepare_customer(session)
    ids = showcase.populate(session, demo)
    open_ticket = list_requests(demo, kind="ticket", status="open", session=session).items[0]
    assert close_ticket(open_ticket.id, session=session).ok
    notice = list_notifications(demo, session=session).items[0]
    before = mark_notification_read(demo, notice.id, session=session)
    requests = list_requests(demo, session=session)
    assert showcase.prepare_customer(session) == demo
    assert showcase.populate(session, demo) == ids
    assert list_requests(demo, session=session) == requests
    assert list_notifications(demo, session=session).unread_count == before.unread_count
    assert len(list_notifications(demo, session=session).items) == 4


def test_name_match_does_not_authorize_a_real_customer(session):
    real_customer = session.get(Customer, 1)
    real_customer.name = showcase.NAME
    with pytest.raises(ValueError, match="not the dedicated"):
        showcase.populate(session, real_customer.id)
    demo = showcase.prepare_customer(session)
    assert demo not in (1, 2)
    assert (
        session.scalar(select(Identity.customer_id).where(Identity.issuer == showcase.ISSUER))
        == demo
    )


def test_refuses_partial_set_instead_of_overwriting(session):
    demo = showcase.prepare_customer(session)
    mapping = showcase.populate(session, demo)
    first = next(iter(mapping.values()))
    session.get(Order, first).restaurant = "Renamed in rehearsal"
    with pytest.raises(ValueError, match="Incomplete"):
        showcase.populate(session, demo)
    assert session.get(Order, first).restaurant == "Renamed in rehearsal"


def test_failure_rolls_back_every_showcase_record(session, monkeypatch):
    demo = showcase.prepare_customer(session)
    session.commit()
    monkeypatch.setattr(service, "close_ticket", lambda *a, **kw: Result(ok=False, message="test"))
    with pytest.raises(ValueError, match="Could not close"), session.begin():
        showcase.populate(session, demo)
    for model in (Refund, Ticket, Notification, Message):
        assert session.scalar(select(func.count()).select_from(model)) == 0
    assert (
        session.scalar(select(func.count()).select_from(Order).where(Order.customer_id == demo))
        == 0
    )
    assert session.scalar(select(func.count()).select_from(Order)) == 6


def _check_request_details(client, headers=None):
    headers = headers or {}
    res = client.get("/api/requests", headers=headers)
    assert res.status_code == 200 and res.headers["cache-control"] == "no-store"
    rows = res.json()["items"]
    assert {(row["kind"], row["status"]) for row in rows} == {
        ("ticket", "open"),
        ("ticket", "closed"),
        ("refund", "pending"),
        ("refund", "approved"),
    }
    for row in rows:
        detail = client.get(f"/api/requests/{row['kind']}/{row['id']}", headers=headers)
        assert detail.status_code == 200 and detail.headers["cache-control"] == "no-store"
        body = detail.json()
        assert {key: body[key] for key in row} == row
        assert body["legacy_history"] is False
        assert [event["kind"] for event in body["events"]] == (
            ["created", "closed"] if row["status"] == "closed" else ["created"]
        )
        assert all(event["created_at"].endswith("Z") for event in body["events"])
        assert len(body["replies"]) == (1 if row["kind"] == "ticket" else 0)
        for reply in body["replies"]:
            assert set(reply) == {"id", "author_type", "body", "created_at"}
            assert reply["author_type"] == "staff"
            assert reply["body"].startswith("Demo support:")
    return rows


def test_local_demo_showcase_request_detail_contract(monkeypatch, engine):
    monkeypatch.setenv("LOCAL_DEMO_MODE", "1")
    get_settings.cache_clear()
    monkeypatch.setattr(main, "get_engine", lambda: engine)

    # The actual local presentation starts with a fictional empty Customer 1.
    with Session(engine) as db, db.begin():
        db.add(Customer(id=1, name="Demo customer"))
        db.flush()
        service.create_fixtures(db, 1)

    def dependency():
        with Session(engine) as db, db.begin():
            yield db

    app = main.create_app()
    app.dependency_overrides[get_session] = dependency
    with TestClient(app) as client:
        me = client.get("/api/auth/me").json()
        assert me["authenticated"] and me["local_demo"]
        # In local demo mode the customer surface shares a staff-capable session.
        assert me["role"] == "staff" and me["csrf_token"] is None
        _check_request_details(client)


def test_signed_in_showcase_requires_opt_in_is_scoped_and_never_resets(
    monkeypatch, engine, session
):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://app.example")
    monkeypatch.setenv("OIDC_ISSUER", "https://idp.example")
    monkeypatch.setenv("OIDC_CLIENT_ID", "fixture-client")
    monkeypatch.setenv("OIDC_CLIENT_SECRET", "fixture-secret")
    get_settings.cache_clear()

    a = resolve_identity("https://idp.example", "showcase-a", session=session)
    b = resolve_identity("https://idp.example", "showcase-b", session=session)
    raw_a, auth_a = create_auth_session(a.id, session=session, ttl_seconds=3600)
    raw_b, auth_b = create_auth_session(b.id, session=session, ttl_seconds=3600)
    session.commit()
    before = session.scalar(select(func.count()).select_from(Order).where(Order.customer_id == 1))

    @contextmanager
    def db_scope():
        with Session(engine, expire_on_commit=False) as db, db.begin():
            yield db

    def override_session():
        with db_scope() as db:
            yield db

    monkeypatch.setattr(main, "get_engine", lambda: engine)
    app = main.create_app()
    app.dependency_overrides[get_session] = override_session
    endpoint = "/api/orders/showcase"
    cookie = get_settings().session_cookie_name()
    with TestClient(app, base_url="https://app.example") as client:
        assert client.get(endpoint).status_code == 401
        assert client.post(endpoint).status_code == 401
        client.cookies.set(cookie, raw_a)
        headers = {"x-csrf-token": auth_a.csrf_token}
        assert client.get(endpoint).status_code == 401
        assert client.get(endpoint, headers=headers).json() == {"eligible": False}
        assert client.post(endpoint, headers=headers).status_code == 404

        monkeypatch.setenv("SHOWCASE_ENABLED", "true")
        get_settings.cache_clear()
        eligibility = client.get(endpoint, headers=headers)
        assert eligibility.json() == {"eligible": True}
        assert eligibility.headers["cache-control"] == "no-store"
        assert client.post(endpoint).status_code == 403
        assert client.post(endpoint, headers={"x-csrf-token": "invalid"}).status_code == 403

        # Extra caller-supplied IDs cannot redirect the operation.
        loaded = client.post(endpoint + "?customer_id=1", json={"customer_id": 1}, headers=headers)
        assert loaded.json() == {"ok": True}
        assert loaded.headers["cache-control"] == "no-store"
        mine = client.get("/api/orders", headers=headers).json()
        assert len(mine) == 5
        assert all(row["restaurant"].startswith("Demo · ") for row in mine)
        demo_requests = _check_request_details(client, headers)
        with db_scope() as db:
            assert (
                db.scalar(select(func.count()).select_from(Order).where(Order.customer_id == 1))
                == before
            )
            assert (
                db.scalar(
                    select(func.count())
                    .select_from(Order)
                    .where(Order.customer_id == b.customer_id)
                )
                == 0
            )
            requests = list_requests(a.customer_id, session=db).items
            assert len(requests) == 4
            assert db.get(Identity, a.id).role == IdentityRole.CUSTOMER
            first = next(r for r in requests if r.kind == "ticket" and r.status == "open")
            assert close_ticket(first.id, session=db).ok
            notice = list_notifications(a.customer_id, session=db).items[0]
            mark_notification_read(a.customer_id, notice.id, session=db)
            saved_requests = list_requests(a.customer_id, session=db)
            saved_notifications = list_notifications(a.customer_id, session=db)

        assert client.post(endpoint, headers=headers).json() == {"ok": True}
        assert client.get("/api/orders", headers=headers).json() == mine
        with db_scope() as db:
            assert list_requests(a.customer_id, session=db) == saved_requests
            assert list_notifications(a.customer_id, session=db) == saved_notifications
            assert list_requests(b.customer_id, session=db).items == []
            create_ticket(b.customer_id, "Existing non-demo support request", session=db)

        client.cookies.set(cookie, raw_b)
        assert client.get(endpoint, headers=headers).status_code == 401
        assert client.get(endpoint, headers={"x-csrf-token": auth_b.csrf_token}).json() == {
            "eligible": False
        }
        assert client.post(endpoint, headers=headers).status_code == 403
        blocked = client.post(endpoint, headers={"x-csrf-token": auth_b.csrf_token})
        assert blocked.status_code == 409 and blocked.headers["cache-control"] == "no-store"
        assert client.get("/api/orders", headers=headers).status_code == 401
        assert client.get("/api/orders", headers={"x-csrf-token": auth_b.csrf_token}).json() == []
        for row in demo_requests:
            path = f"/api/requests/{row['kind']}/{row['id']}"
            assert client.get(path, headers=headers).status_code == 401
            assert client.get(path, headers={"x-csrf-token": auth_b.csrf_token}).status_code == 404

        # Even when explicitly enabled, local-only demo mode is not an authenticated account.
        monkeypatch.setenv("VERCEL", "0")
        monkeypatch.setenv("LOCAL_DEMO_MODE", "1")
        get_settings.cache_clear()
        client.cookies.clear()
        assert client.get(endpoint).json() == {"eligible": False}
        assert client.post(endpoint).status_code == 403


def test_account_showcase_conflict_partial_and_transaction_rollback(session, monkeypatch):
    # Seed's ordinary customer orders are never adopted as demo fixtures.
    assert not service.showcase_eligible(session, 1)
    with pytest.raises(service.ShowcaseConflict):
        service.populate_account(session, 1)

    customer_id = resolve_identity("https://idp.example", "partial", session=session).customer_id
    session.commit()
    close = service.close_ticket
    monkeypatch.setattr(service, "close_ticket", lambda *a, **kw: Result(ok=False, message="test"))
    with pytest.raises(ValueError, match="Could not close"):
        service.populate_account(session, customer_id)
    # The savepoint has already undone all writes; caller need not roll back its whole transaction.
    assert service.showcase_eligible(session, customer_id)
    assert list_requests(customer_id, session=session).items == []
    assert list_notifications(customer_id, session=session).unread_count == 0

    monkeypatch.setattr(service, "close_ticket", close)
    mapping = service.populate_account(session, customer_id)
    ticket = session.scalar(select(Ticket).where(Ticket.customer_id == customer_id).limit(1))
    original_summary = ticket.summary
    ticket.summary = "Changed fixture key"
    assert not service.showcase_eligible(session, customer_id)
    with pytest.raises(service.ShowcaseConflict):
        service.populate_account(session, customer_id)
    ticket.summary = original_summary
    assert service.showcase_eligible(session, customer_id)
    session.get(Order, next(iter(mapping.values()))).restaurant = "Renamed sample"
    assert not service.showcase_eligible(session, customer_id)
    with pytest.raises(service.ShowcaseConflict):
        service.populate_account(session, customer_id)


def test_concurrent_postgres_showcase_has_single_fixture_set(engine, session):
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires PostgreSQL customer row locking")
    customer_id = resolve_identity("https://idp.example", "concurrent", session=session).customer_id
    session.commit()
    barrier = Barrier(2)

    def load():
        with Session(engine) as db, db.begin():
            barrier.wait(timeout=10)
            return service.populate_account(db, customer_id)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = (executor.submit(load) for _ in range(2))
        assert first.result(timeout=20) == second.result(timeout=20)
    assert (
        session.scalar(
            select(func.count()).select_from(Order).where(Order.customer_id == customer_id)
        )
        == 5
    )
    assert len(list_requests(customer_id, session=session).items) == 4
