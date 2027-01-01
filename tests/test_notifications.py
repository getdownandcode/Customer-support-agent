"""QB-005: persistent, customer-scoped notifications driven by business events."""

import base64
import struct
from datetime import UTC, datetime

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import event, inspect, select
from sqlalchemy.orm import Session

from app import main
from app.config import get_settings
from app.db import MIGRATIONS_DIR, get_session
from app.models import Notification, Refund, RefundStatus, RequestEvent, Ticket, TicketMessage
from app.services.auth import create_auth_session
from app.services.identity import provision_identity
from app.services.notifications import emit_notification, mark_notification_read
from app.services.refunds import review_refund
from app.services.tickets import (
    add_customer_reply,
    add_staff_reply,
    close_ticket,
    create_ticket,
    reopen_ticket,
)


def _rows(db):
    return list(db.scalars(select(Notification).order_by(Notification.id)))


@pytest.mark.parametrize("decision", ["approved", "rejected"])
def test_only_successful_customer_visible_actions_notify(session, decision):
    ticket = create_ticket(2, "Inbox question", session=session)
    refund = Refund(order_id=1002, amount=25, reason="cold", status=RefundStatus.PENDING)
    session.add(refund)
    session.flush()
    add_staff_reply(ticket.id, "internal-account-secret", private=True, session=session)
    add_customer_reply(2, ticket.id, "Customer follow-up", session=session)
    assert _rows(session) == []

    assert add_staff_reply(ticket.id, "Our answer", session=session).ok
    assert close_ticket(ticket.id, session=session).ok
    assert not close_ticket(ticket.id, session=session).ok
    assert reopen_ticket(ticket.id, session=session).ok
    assert close_ticket(ticket.id, session=session).ok
    assert review_refund(refund.id, decision, session=session).ok
    assert not review_refund(refund.id, decision, session=session).ok
    expected = [
        (2, "ticket_reply", "ticket", ticket.id),
        (2, "ticket_resolved", "ticket", ticket.id),
        (2, "ticket_resolved", "ticket", ticket.id),
        (1, "refund_reviewed", "refund", refund.id),
    ]
    session.commit()
    with Session(session.get_bind()) as check:
        rows = _rows(check)
        assert [(r.customer_id, r.kind, r.request_kind, r.request_id) for r in rows] == expected
        assert len({r.event_key for r in rows}) == 4
        assert all(r.read_at is None and "internal-account-secret" not in r.message for r in rows)


@pytest.mark.parametrize(
    ("action", "kind"),
    [
        ("close", "ticket_resolved"),
        ("reply", "ticket_reply"),
        ("refund", "refund_reviewed"),
    ],
)
def test_rollback_discards_business_action_and_notification(session, action, kind):
    ticket_id = create_ticket(1, "Rollback", session=session).id
    refund = Refund(order_id=1002, amount=25, reason="cold", status=RefundStatus.PENDING)
    session.add(refund)
    session.flush()
    refund_id = refund.id
    session.commit()
    if action == "close":
        assert close_ticket(ticket_id, session=session).ok
    elif action == "reply":
        assert add_staff_reply(ticket_id, "Uncommitted answer", session=session).ok
    else:
        assert review_refund(refund_id, "approved", session=session).ok
    (notification,) = _rows(session)
    assert notification.kind == kind
    session.rollback()
    with Session(session.get_bind()) as check:
        assert check.get(Ticket, ticket_id).status == "open"
        assert check.get(Refund, refund_id).status == RefundStatus.PENDING
        assert list(
            check.scalars(select(RequestEvent.kind).where(RequestEvent.ticket_id == ticket_id))
        ) == ["created"]
        assert (
            check.scalar(select(RequestEvent.id).where(RequestEvent.refund_id == refund_id)) is None
        )
        assert (
            check.scalar(select(TicketMessage.id).where(TicketMessage.ticket_id == ticket_id))
            is None
        )
        assert _rows(check) == []


def test_replaying_committed_source_event_does_not_duplicate_or_reset_read(session):
    ticket = create_ticket(1, "Delivery issue", session=session)
    assert add_staff_reply(ticket.id, "Delivery update", session=session).ok
    (original,) = _rows(session)
    read_at = datetime.now(UTC)
    original.read_at = read_at
    event = {
        key: getattr(original, key)
        for key in (
            "customer_id",
            "event_key",
            "kind",
            "request_kind",
            "request_id",
            "message",
            "created_at",
        )
    }
    original_id = original.id
    session.commit()

    with Session(session.get_bind()) as retry, retry.begin():
        emit_notification(retry, **event)
    with Session(session.get_bind()) as check:
        (row,) = _rows(check)
        assert (row.id, row.read_at) == (original_id, read_at)


@pytest.fixture
def hosted(monkeypatch, engine, session):
    for name, value in {
        "VERCEL": "1",
        "PUBLIC_BASE_URL": "https://app.example",
        "OIDC_ISSUER": "https://idp.example",
        "OIDC_CLIENT_ID": "test",
        "OIDC_CLIENT_SECRET": "test",
    }.items():
        monkeypatch.setenv(name, value)
    get_settings.cache_clear()
    monkeypatch.setattr(main, "get_engine", lambda: engine)

    def request_session():
        with Session(engine, expire_on_commit=False) as db, db.begin():
            yield db

    app = main.create_app()
    app.dependency_overrides[get_session] = request_session
    with TestClient(app, base_url="https://app.example") as client:
        yield client


def _sign_in(client, engine, customer_id):
    with Session(engine) as db, db.begin():
        identity = provision_identity(
            "https://idp.example",
            f"subscriber-{customer_id}",
            customer_id=customer_id,
            session=db,
        )
        raw, auth = create_auth_session(identity.id, session=db, ttl_seconds=3600)
        client.cookies.clear()
        client.cookies.set("__Host-qb_session", raw)
        return {"X-CSRF-Token": auth.csrf_token}


def test_feed_is_customer_scoped_stable_and_read_is_persistent(hosted, engine):
    path = "/api/notifications"
    assert hosted.get(path).status_code == 401
    headers = _sign_in(hosted, engine, 1)
    assert hosted.get(path).status_code == 401
    empty = hosted.get(path, headers=headers)
    assert empty.status_code == 200, empty.text
    assert empty.json() == {"items": [], "next_cursor": None, "unread_count": 0}

    with Session(engine) as db, db.begin():
        ticket_id = create_ticket(1, "My order", session=db).id
        other_ticket = create_ticket(2, "Another order", session=db)
        assert add_staff_reply(other_ticket.id, "Not ours", session=db).ok
        for i in range(5):
            assert add_staff_reply(ticket_id, f"Update {i}", session=db).ok
        # Force a timestamp tie. Stable pagination needs a unique tiebreaker.
        stamp = datetime(2026, 1, 1, tzinfo=UTC)
        rows = _rows(db)
        for row in rows:
            row.created_at = stamp
        other_id, *own_ids = [row.id for row in rows]

    resp = hosted.get(path, params={"limit": 2}, headers=headers)
    assert "no-store" in resp.headers["cache-control"]
    assert resp.status_code == 200, resp.text
    first = resp.json()
    assert first["unread_count"] == 5 and len(first["items"]) == 2
    assert first["next_cursor"]
    for row in first["items"]:
        assert row["kind"] == "ticket_reply" and row["request_kind"] == "ticket"
        assert row["request_id"] == ticket_id and row["message"] and row["created_at"]
        assert row["read_at"] is None and "event_key" not in row and "customer_id" not in row

    with Session(engine) as db, db.begin():
        assert add_staff_reply(ticket_id, "Arrived between pages", session=db).ok
    page = first
    seen = [row["id"] for row in page["items"]]
    for expected_len in (2, 1):
        assert page["next_cursor"]
        resp = hosted.get(path, params={"limit": 2, "cursor": page["next_cursor"]}, headers=headers)
        assert resp.status_code == 200, resp.text
        page = resp.json()
        assert page["unread_count"] == 6 and len(page["items"]) == expected_len
        seen.extend(row["id"] for row in page["items"])
    assert page["next_cursor"] is None and sorted(seen) == sorted(own_ids)

    # An exhausted cursor still reports unread updates from newer pages.
    end_cursor = base64.urlsafe_b64encode(struct.pack(">Bii", 1, 1, own_ids[0])).decode("ascii")
    exhausted = hosted.get(path, params={"cursor": end_cursor}, headers=headers)
    assert exhausted.status_code == 200, exhausted.text
    assert exhausted.json() == {"items": [], "next_cursor": None, "unread_count": 6}

    mark = f"{path}/{own_ids[0]}/read"
    assert hosted.post(mark).status_code == 403
    assert hosted.post(f"{path}/{other_id}/read", headers=headers).status_code == 404
    result = hosted.post(mark, headers=headers)
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["id"] == own_ids[0] and body["read_at"] and body["unread_count"] == 5
    assert hosted.post(mark, headers=headers).json() == body
    feed = hosted.get(path, headers=headers).json()
    (marked,) = [row for row in feed["items"] if row["id"] == own_ids[0]]
    assert marked["read_at"] == body["read_at"] and feed["unread_count"] == 5

    other_headers = _sign_in(hosted, engine, 2)
    assert hosted.get(path, headers=headers).status_code == 401
    assert (
        hosted.get(path, params={"cursor": first["next_cursor"]}, headers=other_headers).status_code
        == 422
    )
    other = hosted.get(path, headers=other_headers).json()
    assert [row["id"] for row in other["items"]] == [other_id] and other["unread_count"] == 1
    assert hosted.get(
        path, params={"cursor": "not-a-cursor"}, headers=other_headers
    ).status_code in (400, 422)


def test_postgres_feed_uses_one_snapshot_when_another_tab_marks_read(hosted, engine):
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires independent PostgreSQL transactions")

    with Session(engine) as db, db.begin():
        ticket = create_ticket(1, "Inbox question", session=db)
        assert add_staff_reply(ticket.id, "Our answer", session=db).ok
        (notification,) = _rows(db)
        notification_id = notification.id

    headers = _sign_in(hosted, engine, 1)
    marked = False

    def mark_after_feed_select(_conn, _cursor, statement, _params, _context, _executemany):
        nonlocal marked
        if marked or not statement.startswith("SELECT") or "notifications" not in statement:
            return
        marked = True
        with Session(engine) as other, other.begin():
            mark_notification_read(1, notification_id, session=other)

    # Commit the other tab's read after the feed starts executing its first inbox SELECT.
    event.listen(engine, "after_cursor_execute", mark_after_feed_select)
    try:
        response = hosted.get("/api/notifications", headers=headers)
    finally:
        event.remove(engine, "after_cursor_execute", mark_after_feed_select)

    assert marked
    assert response.status_code == 200, response.text
    feed = response.json()
    (item,) = feed["items"]
    assert item["id"] == notification_id and item["read_at"] is None
    assert feed["unread_count"] == 1

    refreshed = hosted.get("/api/notifications", headers=headers).json()
    assert refreshed["items"][0]["read_at"] is not None
    assert refreshed["unread_count"] == 0


def test_0007_upgrade_downgrade_keeps_legacy_tickets_without_backfill(session, engine):
    ticket_id = create_ticket(1, "Legacy ticket", session=session).id
    session.commit()
    session.close()
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        schema = (conn.get_execution_options().get("schema_translate_map") or {}).get(None)
        for revision in (
            "0006_support_inbox",
            "0007_notifications",
            "0006_support_inbox",
            "0007_notifications",
        ):
            if revision == "0006_support_inbox":
                command.downgrade(cfg, revision)
            else:
                command.upgrade(cfg, revision)
            assert inspect(conn).has_table("notifications", schema=schema) == (
                revision == "0007_notifications"
            )
            assert (
                conn.scalar(select(Ticket.summary).where(Ticket.id == ticket_id)) == "Legacy ticket"
            )
    with Session(engine) as check:
        assert _rows(check) == []
