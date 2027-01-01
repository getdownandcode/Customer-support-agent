"""Tracking uses real transactions and fake-provider/no-provider paths."""

import base64
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import main
from app.api.dependencies import current_customer_id
from app.config import get_settings
from app.db import get_session
from app.models import Refund, RefundStatus, RequestEvent, Ticket, TicketStatus
from app.services.orders import cancel_order
from app.services.refund_proposals import confirm_refund_proposal, create_refund_preview
from app.services.refunds import request_refund, review_refund
from app.services.requests import (
    InvalidCursorError,
    RequestNotFoundError,
    get_request,
    list_requests,
)
from app.services.tickets import close_ticket, create_ticket


@pytest.mark.parametrize("decision", ["approved", "rejected"])
def test_refund_creation_review_reload_and_private_fields(session, engine, decision):
    result = request_refund(1, 1004, "wrong", [10042], session=session)
    request_id = result.data["refund_id"]
    event = session.scalar(select(RequestEvent))
    event.private_note = "INTERNAL staff-only investigation"
    review_refund(request_id, decision, session=session)
    session.commit()
    with Session(engine) as db:
        detail = get_request(1, "refund", request_id, session=db)
        assert detail.status == decision and detail.amount == 450 and detail.reason == "wrong"
        assert not detail.legacy_history
        assert [(event.kind, event.status) for event in detail.events] == [
            ("created", "pending"),
            ("reviewed", decision),
        ]
        assert detail.events[0].created_at == detail.created_at
        assert detail.events[1].created_at >= detail.created_at
        assert "INTERNAL" not in detail.model_dump_json()
        assert "private_note" not in detail.model_dump_json()
        assert not review_refund(request_id, decision, session=db).ok
        assert len(get_request(1, "refund", request_id, session=db).events) == 2


def test_rollback_of_review_and_ticket_close_preserves_state_and_events(session, engine):
    refund_id = request_refund(1, 1004, "wrong", [10042], session=session).data["refund_id"]
    ticket_id = create_ticket(1, "Please help", session=session).id
    session.commit()
    with Session(engine) as db:
        assert review_refund(refund_id, "rejected", session=db).ok
        assert close_ticket(ticket_id, session=db).ok
        db.rollback()
    with Session(engine) as db:
        for kind, request_id, status in (
            ("refund", refund_id, "pending"),
            ("ticket", ticket_id, "open"),
        ):
            detail = get_request(1, kind, request_id, session=db)
            assert detail.status == status and len(detail.events) == 1
        assert close_ticket(ticket_id, session=db).ok
        assert not close_ticket(ticket_id, session=db).ok
        db.commit()
    with Session(engine) as db:
        detail = get_request(1, "ticket", ticket_id, session=db)
        assert detail.status == "closed" and [e.kind for e in detail.events] == [
            "created",
            "closed",
        ]


def test_rollback_of_creation_removes_requests_and_events(session, engine):
    cancel_order(1, 1003, session=session)
    create_ticket(1, "Help", session=session)
    session.rollback()
    with Session(engine) as db:
        assert list_requests(1, session=db).items == []
        assert db.scalar(select(func.count()).select_from(RequestEvent)) == 0


@pytest.mark.parametrize("reason", ["wrong", "not_arrived"])
def test_guided_confirm_retry_and_cancellation_record_exactly_one_creation(session, reason):
    preview = create_refund_preview(1, 1004, reason, [10042], session=session)
    assert session.scalar(select(func.count()).select_from(RequestEvent)) == 0
    token = preview["proposal"]["token"]
    confirm_refund_proposal(1, token, session=session)
    confirm_refund_proposal(1, token, session=session)
    cancel_order(1, 1003, session=session)
    assert session.scalar(select(func.count()).select_from(RequestEvent)) == 2
    assert {r.kind for r in list_requests(1, session=session).items} == (
        {"refund"} if reason == "wrong" else {"refund", "ticket"}
    )


def test_legacy_history_never_invents_events(session, reference_time):
    refund = Refund(
        order_id=1004,
        amount=450,
        reason="wrong",
        status=RefundStatus.PENDING,
        created_at=reference_time - timedelta(days=2),
    )
    ticket = Ticket(
        customer_id=1,
        summary="Old ticket",
        status=TicketStatus.CLOSED,
        created_at=reference_time - timedelta(days=3),
    )
    session.add_all([refund, ticket])
    session.flush()
    detail = get_request(1, "ticket", ticket.id, session=session)
    assert detail.legacy_history and not detail.events and detail.status == "closed"
    review_refund(refund.id, "approved", session=session)
    detail = get_request(1, "refund", refund.id, session=session)
    assert detail.legacy_history and [e.kind for e in detail.events] == ["reviewed"]
    assert detail.created_at == reference_time - timedelta(days=2)


def test_ownership_and_tied_timestamp_keyset_pages(session, reference_time):
    for customer in (1, 2):
        for index in range(6):
            ticket = create_ticket(customer, f"Customer {customer} issue {index}", session=session)
            ticket.created_at = reference_time
    result = request_refund(1, 1004, "cold", session=session)
    session.get(Refund, result.data["refund_id"]).created_at = reference_time
    session.flush()
    expected = [(r.kind, r.id) for r in list_requests(1, limit=50, session=session).items]
    actual, cursor = [], None
    while True:
        page = list_requests(1, limit=2, cursor=cursor, session=session)
        actual.extend((r.kind, r.id) for r in page.items)
        cursor = page.next_cursor
        if not cursor:
            break
    assert actual == expected and len(set(actual)) == 7
    assert len(list_requests(1, kind="ticket", status="open", session=session).items) == 6
    assert list_requests(1, kind="refund", status="closed", session=session).items == []
    assert "Customer 2" not in list_requests(1, session=session).model_dump_json()
    for kind, request_id in actual:
        with pytest.raises(RequestNotFoundError):
            get_request(2, kind, request_id, session=session)
    with pytest.raises(RequestNotFoundError):
        get_request(1, "ticket", 999999, session=session)


@pytest.mark.parametrize("cursor", ["bad!", "e30=", "bnVsbA==", "W10=", "A" * 513])
def test_bad_cursors_are_safe_errors(session, cursor):
    with pytest.raises(InvalidCursorError):
        list_requests(1, cursor=cursor, session=session)


def test_cursor_is_bound_to_filters_and_requires_timezone(session, reference_time):
    for _ in range(2):
        create_ticket(1, "Help", session=session)
    cursor = list_requests(1, limit=1, session=session).next_cursor
    with pytest.raises(InvalidCursorError):
        list_requests(1, cursor=cursor, kind="ticket", session=session)
    payload = [1, reference_time.replace(tzinfo=None).isoformat(), "ticket", 1, None, None]
    bad = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
    with pytest.raises(InvalidCursorError):
        list_requests(1, cursor=bad, session=session)


@pytest.fixture
def client(monkeypatch, engine, session):
    monkeypatch.setenv("LOCAL_DEMO_MODE", "1")
    get_settings.cache_clear()
    monkeypatch.setattr(main, "get_engine", lambda: engine)

    def dependency():
        with Session(engine, expire_on_commit=False) as db, db.begin():
            yield db

    app = main.create_app()
    app.dependency_overrides[get_session] = dependency
    with TestClient(app) as client:
        yield client


def test_api_scope_privacy_no_models_filters_validation_and_no_store(client, engine):
    with Session(engine) as db, db.begin():
        owned = create_ticket(1, "Public summary <script>", session=db).id
        other = create_ticket(2, "OTHER PRIVATE", session=db).id
        db.scalar(
            select(RequestEvent).where(RequestEvent.ticket_id == owned)
        ).private_note = "SECRET"
    page = client.get("/api/requests?customer_id=2")
    assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
    assert [r["id"] for r in page.json()["items"]] == [owned]
    detail = client.get(f"/api/requests/ticket/{owned}")
    assert detail.status_code == 200 and detail.headers["cache-control"] == "no-store"
    assert "SECRET" not in detail.text and "private_note" not in detail.text
    assert detail.json()["created_at"].endswith("Z")
    for request_id in (other, 999999):
        missing = client.get(f"/api/requests/ticket/{request_id}")
        assert missing.status_code == 404 and missing.json() == {"detail": "Request not found."}
    for query in ("limit=0", "limit=51", "kind=bogus", "status=bogus", "cursor=bad!"):
        assert client.get(f"/api/requests?{query}").status_code == 422
    assert client.get("/api/requests/ticket/2147483648").status_code == 422
    client.app.dependency_overrides[current_customer_id] = lambda: 2
    page = client.get("/api/requests").json()
    assert [r["id"] for r in page["items"]] == [other]
    assert client.get(f"/api/requests/ticket/{owned}").status_code == 404


def test_tracking_requires_authentication(client, monkeypatch):
    monkeypatch.setenv("LOCAL_DEMO_MODE", "0")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://quickbite.example.test")
    monkeypatch.setenv("OIDC_ISSUER", "https://identity.example.test")
    monkeypatch.setenv("OIDC_CLIENT_ID", "test")
    monkeypatch.setenv("OIDC_CLIENT_SECRET", "test")
    get_settings.cache_clear()
    for path in ("/api/requests", "/api/requests/ticket/1"):
        assert client.get(path).status_code == 401


def test_postgres_concurrent_reviews_record_only_winning_event(session, engine):
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires PostgreSQL row locks")
    refund_id = request_refund(1, 1004, "wrong", [10042], session=session).data["refund_id"]
    session.commit()
    barrier = Barrier(2)

    def decide(decision):
        with Session(engine) as db, db.begin():
            barrier.wait(timeout=5)
            return review_refund(refund_id, decision, session=db).ok

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(decide, ["approved", "rejected"]))
    assert sorted(results) == [False, True]
    with Session(engine) as db:
        detail = get_request(1, "refund", refund_id, session=db)
        assert len(detail.events) == 2 and detail.events[-1].status == detail.status


def test_migration_0005_preserves_legacy_data_and_can_rollback(session, engine):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect

    from app.db import MIGRATIONS_DIR

    legacy_refund = Refund(order_id=1004, amount=450, reason="wrong", status=RefundStatus.PENDING)
    legacy_ticket = Ticket(
        customer_id=1, summary="Preserve legacy ticket", status=TicketStatus.CLOSED
    )
    session.add_all([legacy_refund, legacy_ticket])
    session.commit()
    refund_id, ticket_id = legacy_refund.id, legacy_ticket.id
    session.close()
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0004_refund_proposals")
        command.upgrade(cfg, "head")
    with Session(engine) as db:
        for kind, request_id in (("refund", refund_id), ("ticket", ticket_id)):
            detail = get_request(1, kind, request_id, session=db)
            assert detail.legacy_history and not detail.events
        review_refund(refund_id, "approved", session=db)
        db.commit()
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.downgrade(cfg, "0004_refund_proposals")
        schema = (conn.get_execution_options().get("schema_translate_map") or {}).get(None)
        assert "request_events" not in inspect(conn).get_table_names(schema=schema)
        assert conn.scalar(select(Refund.status).where(Refund.id == refund_id)) == "approved"
        assert (
            conn.scalar(select(Ticket.summary).where(Ticket.id == ticket_id))
            == "Preserve legacy ticket"
        )
        command.upgrade(cfg, "head")


@pytest.mark.parametrize("timestamp", ["0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00"])
def test_cursor_timestamp_overflow_returns_validation_error(client, timestamp):
    payload = [1, timestamp, "ticket", 1, None, None]
    cursor = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode()
    response = client.get("/api/requests", params={"cursor": cursor})
    assert response.status_code == 422
    assert response.json() == {"detail": "Invalid request cursor. Refresh the list."}


def test_postgres_detail_refreshes_cached_request_status(session, engine):
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires independent PostgreSQL transactions")
    refund_id = request_refund(1, 1004, "wrong", [10042], session=session).data["refund_id"]
    session.commit()
    cached = session.get(Refund, refund_id)
    assert cached.status == RefundStatus.PENDING
    with Session(engine) as other, other.begin():
        review_refund(refund_id, "approved", session=other)
    detail = get_request(1, "refund", refund_id, session=session)
    assert detail.status == "approved"
    assert detail.events[-1].status == detail.status
    assert cached.status == RefundStatus.PENDING


def test_detail_snapshot_does_not_overwrite_unflushed_caller_edits(session):
    ticket = create_ticket(1, "Stored summary", session=session)
    session.commit()
    event = session.scalar(select(RequestEvent).where(RequestEvent.ticket_id == ticket.id))
    ticket.summary = "Unflushed summary"
    event.customer_message = "Unflushed message"
    with session.no_autoflush:
        detail = get_request(1, "ticket", ticket.id, session=session)
    assert detail.reason == "Stored summary"
    assert detail.events[0].customer_message == "Support request opened."
    assert ticket.summary == "Unflushed summary"
    assert event.customer_message == "Unflushed message"


def test_tracking_read_is_bound_to_bootstrapped_session(client, monkeypatch, engine):
    from app.services.auth import create_auth_session
    from app.services.identity import provision_identity

    for name, value in {
        "LOCAL_DEMO_MODE": "0",
        "PUBLIC_BASE_URL": "http://testserver",
        "OIDC_ISSUER": "https://id.example",
        "OIDC_CLIENT_ID": "test",
        "OIDC_CLIENT_SECRET": "test",
    }.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    with Session(engine) as db, db.begin():
        a = provision_identity("https://id.example", "A", customer_id=1, session=db)
        b = provision_identity("https://id.example", "B", customer_id=2, session=db)
        raw_a, auth_a = create_auth_session(a.id, session=db, ttl_seconds=3600)
        raw_b, auth_b = create_auth_session(b.id, session=db, ttl_seconds=3600)
        csrf_a, csrf_b = auth_a.csrf_token, auth_b.csrf_token
        create_ticket(1, "A only", session=db)
        other = create_ticket(2, "B only", session=db).id
    client.cookies.set("qb_session", raw_a)
    headers = {"X-CSRF-Token": csrf_a}
    assert client.get("/api/requests", headers=headers).json()["items"][0]["reason"] == "A only"
    client.cookies.set("qb_session", raw_b)
    for path in ("/api/requests", f"/api/requests/ticket/{other}"):
        assert client.get(path, headers=headers).status_code == 401
    fresh = client.get("/api/requests", headers={"X-CSRF-Token": csrf_b})
    assert fresh.status_code == 200 and fresh.json()["items"][0]["reason"] == "B only"


def test_ticket_close_preserves_unflushed_summary(session):
    ticket = create_ticket(1, "Original", session=session)
    session.commit()
    ticket.summary = "Updated by caller"
    with session.no_autoflush:
        assert close_ticket(ticket.id, session=session).ok
    assert ticket.summary == "Updated by caller"
    assert get_request(1, "ticket", ticket.id, session=session).reason == "Updated by caller"
