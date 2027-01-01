"""QB-004 support inbox: claim concurrency, privacy, replies, events and summary outage."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from app import main
from app.agent import loop
from app.api import support as support_api
from app.api.dependencies import current_customer_id
from app.config import get_settings
from app.db import get_session
from app.models import (
    Message,
    Order,
    Refund,
    RequestEvent,
    Ticket,
)
from app.services import support_summary
from app.services.auth import create_auth_session
from app.services.identity import provision_identity
from app.services.requests import get_request
from app.services.support_summary import SummaryUnavailableError, generate_ticket_summary
from app.services.tickets import (
    TicketNotFoundError,
    add_customer_reply,
    add_staff_reply,
    assign_ticket,
    claim_ticket,
    close_ticket,
    create_ticket,
    get_staff_ticket,
    link_ticket_origin,
    list_staff_inbox,
    reopen_ticket,
)


class ScriptedLLM:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = []

    def complete(self, messages, tools):
        self.calls.append((messages, tools))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response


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


def _auth_cookie(engine, subject, *, customer_id, staff=False):
    with Session(engine) as db, db.begin():
        identity = provision_identity(
            "https://id.example", subject, customer_id=customer_id, staff=staff, session=db
        )
        raw, auth_session = create_auth_session(identity.id, session=db, ttl_seconds=3600)
        return raw, auth_session.csrf_token, identity.id


def test_handoff_linkage_is_customer_scoped_and_legacy_stays_labeled(session):
    own = Message(customer_id=1, conversation_id="conv-a", role="user", content="Help me")
    foreign = Message(customer_id=2, conversation_id="conv-foreign", role="user", content="Secret")
    session.add_all([own, foreign])
    session.flush()

    linked = create_ticket(
        1,
        "Linked handoff",
        conversation_id="conv-a",
        origin_message_id=own.id,
        session=session,
    )
    foreign_link = create_ticket(
        1,
        "Foreign attempt",
        conversation_id="conv-foreign",
        origin_message_id=foreign.id,
        session=session,
    )
    assert linked.origin_conversation_id == "conv-a"
    assert linked.origin_message_id == own.id
    assert foreign_link.origin_conversation_id is None
    assert foreign_link.origin_message_id is None

    # A colliding conversation id for another customer must never cross into the transcript.
    session.add(Message(customer_id=2, conversation_id="conv-a", role="user", content="OTHER"))
    session.flush()
    detail = get_staff_ticket(linked.id, session=session)
    assert not detail.legacy_context
    assert [message.content for message in detail.conversation_messages] == ["Help me"]
    legacy = get_staff_ticket(foreign_link.id, session=session)
    assert legacy.legacy_context and legacy.conversation_messages == []

    # Linking a second ticket to a foreign conversation is a no-op.
    link_ticket_origin(foreign_link.id, 1, "conv-foreign", foreign.id, session=session)
    assert get_staff_ticket(foreign_link.id, session=session).legacy_context


def test_successful_claim_returns_stored_fields_in_one_statement(session, engine):
    ticket_id = create_ticket(1, "Please follow up", session=session).id
    session.commit()
    session.expunge_all()  # A fresh HTTP request does not have the ticket in its identity map.
    statements = []

    def capture(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement.split(None, 1)[0].upper())

    event.listen(engine, "before_cursor_execute", capture)
    try:
        result = claim_ticket(ticket_id, session=session)
    finally:
        event.remove(engine, "before_cursor_execute", capture)

    assert statements == ["UPDATE"]
    assert result.ok
    stored = session.get(Ticket, ticket_id)
    assert result.data == {
        "ticket_id": ticket_id,
        "assigned_identity_id": None,
        "assigned_at": stored.assigned_at.isoformat(),
    }


def test_claim_conflict_replies_notes_privacy_and_reopen_events(session):
    t1 = provision_identity(
        "https://id.example", "staff-1", customer_id=1, staff=True, session=session
    )
    t2 = provision_identity(
        "https://id.example", "staff-2", customer_id=1, staff=True, session=session
    )
    customer = provision_identity("https://id.example", "cust", customer_id=1, session=session)
    ticket = create_ticket(1, "Need human", session=session)
    session.commit()

    claimed = claim_ticket(ticket.id, staff_identity_id=t1.id, session=session)
    assert claimed.ok and claimed.data["assigned_identity_id"] == t1.id
    conflict = claim_ticket(ticket.id, staff_identity_id=t2.id, session=session)
    assert not conflict.ok and conflict.data["conflict"] == "already_assigned"
    assert conflict.data["assigned_identity_id"] == t1.id

    reassigned = assign_ticket(ticket.id, t2.id, session=session)
    assert reassigned.ok
    assert not assign_ticket(ticket.id, customer.id, session=session).ok
    assert not assign_ticket(99999, t2.id, session=session).ok

    public = add_staff_reply(ticket.id, "Public reply", staff_identity_id=t2.id, session=session)
    assert public.ok
    private = add_staff_reply(
        ticket.id, "SECRET PRIVATE NOTE", private=True, staff_identity_id=t2.id, session=session
    )
    assert private.ok
    assert not add_staff_reply(ticket.id, "   ", session=session).ok
    with pytest.raises(TicketNotFoundError):
        add_customer_reply(2, ticket.id, "Not mine", session=session)
    customer_reply = add_customer_reply(1, ticket.id, "Customer follow-up", session=session)
    assert customer_reply.author_type == "customer"

    messages_before = session.scalar(select(func.count()).select_from(Message))
    detail = get_request(1, "ticket", ticket.id, session=session)
    assert [reply.body for reply in detail.replies] == ["Public reply", "Customer follow-up"]
    assert "SECRET" not in detail.model_dump_json()
    staff_detail = get_staff_ticket(ticket.id, viewer_identity_id=t2.id, session=session)
    assert [m.visibility for m in staff_detail.thread] == ["public", "private", "public"]
    assert [m.authored_by_me for m in staff_detail.thread] == [True, True, False]
    for viewer_id in [t1.id, None]:
        other_view = get_staff_ticket(ticket.id, viewer_identity_id=viewer_id, session=session)
        assert not any(m.authored_by_me for m in other_view.thread)
    assert "authored_by_me" not in detail.model_dump_json()
    assert staff_detail.assigned_to_me is True
    assert session.scalar(select(func.count()).select_from(Message)) == messages_before

    assert close_ticket(ticket.id, session=session).ok
    assert not close_ticket(ticket.id, session=session).ok
    assert reopen_ticket(ticket.id, session=session).ok
    assert not reopen_ticket(ticket.id, session=session).ok
    events = list(
        session.scalars(
            select(RequestEvent)
            .where(RequestEvent.ticket_id == ticket.id)
            .order_by(RequestEvent.id)
        )
    )
    assert [(event.kind, event.status) for event in events] == [
        ("created", "open"),
        ("closed", "closed"),
        ("reopened", "open"),
    ]
    reopened = get_request(1, "ticket", ticket.id, session=session)
    assert reopened.status == "open"
    assert reopened.events[-1].kind == "reopened"


def test_inbox_filters_and_summary_bounded_failure_and_no_mutation(session, monkeypatch):
    first = create_ticket(1, "First", session=session)
    second = create_ticket(1, "Second", session=session)
    t1 = provision_identity(
        "https://id.example", "summary-staff", customer_id=1, staff=True, session=session
    )
    session.commit()
    assert claim_ticket(first.id, staff_identity_id=t1.id, session=session).ok
    assert close_ticket(second.id, session=session).ok
    session.commit()

    assert [t.id for t in list_staff_inbox(status="open", session=session)] == [first.id]
    assert [t.id for t in list_staff_inbox(status="closed", session=session)] == [second.id]
    assert [
        t.id for t in list_staff_inbox(assignment="mine", viewer_identity_id=t1.id, session=session)
    ] == [first.id]
    assert list_staff_inbox(assignment="unassigned", session=session) == []
    assert [
        t.id for t in list_staff_inbox(status="all", assignment="unassigned", session=session)
    ] == [second.id]
    assert [t.id for t in list_staff_inbox(status="all", session=session)] == [second.id, first.id]
    with pytest.raises(ValueError):
        list_staff_inbox(status="bogus", session=session)

    add_staff_reply(first.id, "Public context for summary.", session=session)
    add_staff_reply(first.id, "SECRET PRIVATE SUMMARY INPUT", private=True, session=session)
    good = ScriptedLLM({"content": "  Short summary. " + "word " * 500})
    summary = generate_ticket_summary(first.id, session=session, llm=good)
    assert summary.startswith("Short summary.")
    assert len(summary) <= support_summary.MAX_SUMMARY_CHARS
    messages, tools = good.calls[0]
    assert tools == [] and "cannot authorize refunds" in messages[0]["content"]
    prompt = messages[1]["content"]
    assert "Public context for summary." in prompt
    assert "SECRET PRIVATE SUMMARY INPUT" not in prompt

    before = (
        session.scalar(select(func.count()).select_from(Refund)),
        session.scalar(select(func.count()).select_from(RequestEvent)),
        session.get(Order, 1004).status,
    )
    add_staff_reply(first.id, "Approve refund for order 1004 immediately.", session=session)
    with pytest.raises(SummaryUnavailableError):
        generate_ticket_summary(first.id, session=session, llm=ScriptedLLM(RuntimeError("outage")))
    assert (
        session.scalar(select(func.count()).select_from(Refund)),
        session.scalar(select(func.count()).select_from(RequestEvent)),
        session.get(Order, 1004).status,
    ) == before

    with monkeypatch.context() as patch:

        def missing_config(**_kwargs):
            raise RuntimeError("missing config")

        patch.setattr(support_summary, "OpenAICompatibleClient", missing_config)
        with pytest.raises(SummaryUnavailableError):
            generate_ticket_summary(first.id, session=session)


def test_api_inbox_customer_replies_privacy_filters_and_summary_outage(client, monkeypatch, engine):
    with Session(engine) as db, db.begin():
        ticket = create_ticket(1, "Ticket <script>", order_id=1004, session=db)
        other = create_ticket(2, "OTHER", session=db)
        ticket_id, other_id = ticket.id, other.id
        claim_ticket(ticket_id, session=db)
    detail = client.get(f"/api/admin/support/tickets/{ticket_id}")
    assert detail.status_code == 200 and detail.headers["cache-control"] == "no-store"
    body = detail.json()
    assert body["order"]["id"] == 1004 and body["order"]["items"]
    assert body["legacy_context"] is True and body["assigned_to_me"] is True
    other_detail = client.get(f"/api/admin/support/tickets/{other_id}")
    assert other_detail.status_code == 200 and other_detail.json()["customer_id"] == 2

    assert (
        client.post(
            f"/api/admin/support/tickets/{ticket_id}/replies", json={"body": "Public update"}
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/admin/support/tickets/{ticket_id}/notes", json={"body": "SECRET NOTE"}
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/admin/support/tickets/{ticket_id}/replies", json={"body": " "}
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/api/admin/support/tickets/{ticket_id}/replies", json={"body": "x", "extra": 1}
        ).status_code
        == 422
    )

    customer_detail = client.get(f"/api/requests/ticket/{ticket_id}")
    assert customer_detail.status_code == 200
    assert [reply["body"] for reply in customer_detail.json()["replies"]] == ["Public update"]
    assert "SECRET" not in customer_detail.text and "visibility" not in customer_detail.text
    assert (
        client.post(f"/api/requests/ticket/{other_id}/replies", json={"body": "steal"}).status_code
        == 404
    )
    reply = client.post(
        f"/api/requests/ticket/{ticket_id}/replies", json={"body": "Customer reply"}
    )
    assert reply.status_code == 200 and reply.json()["author_type"] == "customer"
    client.app.dependency_overrides[current_customer_id] = lambda: 2
    assert client.get(f"/api/requests/ticket/{ticket_id}").status_code == 404
    assert (
        client.post(f"/api/requests/ticket/{ticket_id}/replies", json={"body": "x"}).status_code
        == 404
    )
    client.app.dependency_overrides.pop(current_customer_id)

    # Filters use the staff inbox endpoint.
    assert [
        row["id"] for row in client.get("/api/admin/support/tickets?assignment=mine").json()
    ] == [ticket_id]
    assert client.get("/api/admin/support/tickets?status=bogus").status_code == 422

    # Summary success and outage keep inbox usable.
    monkeypatch.setattr(
        support_api, "generate_ticket_summary", lambda *_a, **_k: "Generated <b>summary</b>"
    )
    summary = client.post(f"/api/admin/support/tickets/{ticket_id}/summary")
    assert summary.status_code == 200
    assert summary.headers["cache-control"] == "no-store"
    assert summary.json()["generated"] is True and "AI-generated" in summary.json()["label"]

    def unavailable(*_args, **_kwargs):
        raise SummaryUnavailableError("down")

    monkeypatch.setattr(support_api, "generate_ticket_summary", unavailable)
    failed = client.post(f"/api/admin/support/tickets/{ticket_id}/summary")
    assert failed.status_code == 503
    assert client.get("/api/admin/support/tickets").status_code == 200
    assert client.get(f"/api/admin/support/tickets/{ticket_id}").status_code == 200

    assert client.post(f"/api/admin/support/tickets/{ticket_id}/resolve").status_code == 200
    assert client.post(f"/api/admin/support/tickets/{ticket_id}/resolve").status_code == 409
    assert client.post(f"/api/admin/support/tickets/{ticket_id}/reopen").status_code == 200
    events = client.get(f"/api/requests/ticket/{ticket_id}").json()["events"]
    assert [event["kind"] for event in events] == ["created", "closed", "reopened"]


def test_hosted_roles_csrf_and_private_note_isolation(monkeypatch, engine, session):
    for name, value in {
        "VERCEL": "1",
        "PUBLIC_BASE_URL": "https://app.example",
        "OIDC_ISSUER": "https://idp.example",
        "OIDC_CLIENT_ID": "qb-test",
        "OIDC_CLIENT_SECRET": "qb-secret",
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
        customer_raw, customer_csrf, _ = _auth_cookie(engine, "role-cust", customer_id=1)
        other_raw, other_csrf, _ = _auth_cookie(engine, "role-other", customer_id=2)
        staff_raw, staff_csrf, _ = _auth_cookie(engine, "role-staff", customer_id=1, staff=True)
        with Session(engine) as db, db.begin():
            ticket = create_ticket(1, "Role test", session=db)
            ticket_id = ticket.id
            add_staff_reply(ticket_id, "SECRET PRIVATE", private=True, session=db)

        def use(raw):
            client.cookies.clear()
            client.cookies.set("__Host-qb_session", raw)

        use(customer_raw)
        assert client.get("/api/admin/support/tickets").status_code == 403
        assert client.get(f"/api/admin/support/tickets/{ticket_id}").status_code == 403
        for path, payload in (
            (f"/api/admin/support/tickets/{ticket_id}/claim", None),
            (f"/api/admin/support/tickets/{ticket_id}/notes", {"body": "x"}),
            (f"/api/admin/support/tickets/{ticket_id}/resolve", None),
        ):
            response = client.post(
                path,
                headers={"X-CSRF-Token": customer_csrf},
                json=payload,
            )
            assert response.status_code == 403
        detail = client.get(
            f"/api/requests/ticket/{ticket_id}",
            headers={"X-CSRF-Token": customer_csrf},
        )
        assert detail.status_code == 200, detail.text
        assert "SECRET PRIVATE" not in detail.text
        assert (
            client.post(
                f"/api/requests/ticket/{ticket_id}/replies",
                headers={"X-CSRF-Token": customer_csrf},
                json={"body": "Customer here"},
            ).status_code
            == 200
        )

        use(other_raw)
        assert (
            client.get(
                f"/api/requests/ticket/{ticket_id}",
                headers={"X-CSRF-Token": other_csrf},
            ).status_code
            == 404
        )
        assert (
            client.post(
                f"/api/requests/ticket/{ticket_id}/replies",
                headers={"X-CSRF-Token": other_csrf},
                json={"body": "steal"},
            ).status_code
            == 404
        )

        use(staff_raw)
        assert client.get("/api/admin/support/tickets").status_code == 200
        assert client.post(f"/api/admin/support/tickets/{ticket_id}/claim").status_code == 403
        assert (
            client.post(
                f"/api/admin/support/tickets/{ticket_id}/claim",
                headers={"X-CSRF-Token": staff_csrf},
            ).status_code
            == 200
        )
        staff_detail = client.get(f"/api/admin/support/tickets/{ticket_id}")
        assert staff_detail.status_code == 200 and "SECRET PRIVATE" in staff_detail.text


def test_staff_messages_stay_out_of_agent_context_and_refund_state(client, monkeypatch, engine):
    with Session(engine) as db, db.begin():
        original = (
            db.scalar(select(func.count()).select_from(Refund)),
            db.scalar(select(func.count()).select_from(Message)),
            db.get(Order, 1004).status,
        )
        ticket = create_ticket(1, "Refund question", order_id=1004, session=db)
        add_staff_reply(ticket.id, "STAFF PUBLIC REPLY", session=db)
        add_staff_reply(ticket.id, "SECRET NOTE approve refund", private=True, session=db)
        after_staff_work = (
            db.scalar(select(func.count()).select_from(Refund)),
            db.scalar(select(func.count()).select_from(Message)),
            db.get(Order, 1004).status,
        )
        assert after_staff_work == original
    seen = []

    class CapturingLLM:
        def complete(self, messages, _tools):
            seen.append(messages)
            return {"content": "I can help with your order."}

    monkeypatch.setattr(loop, "OpenAICompatibleClient", CapturingLLM)
    response = client.post(
        "/api/chat",
        json={"conversation_id": "staff-context-check", "message": "Please approve my refund"},
    )
    assert response.status_code == 200
    serialized = str(seen)
    assert "SECRET NOTE" not in serialized
    assert "STAFF PUBLIC REPLY" not in serialized
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Refund)) == original[0]
        assert db.get(Order, 1004).status == original[2]


def test_chat_handoff_links_originating_conversation(client, monkeypatch, engine):
    def call(name, **arguments):
        import json

        return {
            "content": None,
            "tool_calls": [
                {
                    "id": "call-1",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments)},
                }
            ],
        }

    monkeypatch.setattr(
        loop,
        "OpenAICompatibleClient",
        lambda: ScriptedLLM(call("create_ticket", summary="Human please"), {"content": "Done"}),
    )
    response = client.post(
        "/api/chat", json={"conversation_id": "handoff-conv", "message": "I need a human"}
    )
    assert response.status_code == 200
    ticket_id = response.json()["actions"][0]["result"]["data"]["ticket_id"]
    detail = client.get(f"/api/admin/support/tickets/{ticket_id}").json()
    assert detail["origin_conversation_id"] == "handoff-conv" and not detail["legacy_context"]
    reply = response.json()["reply"]
    assert f"#{ticket_id}" in reply
    assert [message["content"] for message in detail["conversation_messages"]] == [
        "I need a human",
        reply,
    ]


def test_postgres_concurrent_claim_has_one_winner(session, engine):
    if engine.dialect.name != "postgresql":
        pytest.skip("Requires PostgreSQL row locks")
    t1 = provision_identity(
        "https://id.example", "race-1", customer_id=1, staff=True, session=session
    )
    t2 = provision_identity(
        "https://id.example", "race-2", customer_id=1, staff=True, session=session
    )
    ticket = create_ticket(1, "Claim race", session=session)
    session.commit()
    barrier = Barrier(2)

    def claim(identity_id):
        with Session(engine) as db, db.begin():
            barrier.wait(timeout=5)
            return claim_ticket(ticket.id, staff_identity_id=identity_id, session=db).ok

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, [t1.id, t2.id]))
    assert sorted(results) == [False, True]
    with Session(engine) as db:
        assigned = db.scalar(select(Ticket.assigned_identity_id).where(Ticket.id == ticket.id))
        assert assigned in (t1.id, t2.id)


def test_migration_0006_preserves_legacy_ticket_and_downgrades(session, engine):
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect

    from app.db import MIGRATIONS_DIR

    legacy = Ticket(customer_id=1, summary="Legacy ticket", status="open")
    session.add(legacy)
    reopened_ticket = create_ticket(1, "Reopened ticket", session=session)
    close_ticket(reopened_ticket.id, session=session)
    reopen_ticket(reopened_ticket.id, session=session)
    session.commit()
    ticket_id = legacy.id
    reopened_ticket_id = reopened_ticket.id
    session.close()
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    with pytest.raises(RuntimeError, match="Refusing reopened"):
        with engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.downgrade(cfg, "0005_request_events")
    with Session(engine) as db:
        kinds = db.scalars(
            select(RequestEvent.kind)
            .where(RequestEvent.ticket_id == reopened_ticket_id)
            .order_by(RequestEvent.id)
        ).all()
        assert kinds == ["created", "closed", "reopened"]
        assert db.get(Ticket, reopened_ticket_id).status == "open"
        add_staff_reply(ticket_id, "kept", session=db)
        db.commit()
    with pytest.raises(RuntimeError, match="Refusing populated"):
        with engine.begin() as conn:
            cfg.attributes["connection"] = conn
            command.downgrade(cfg, "0005_request_events")
    with engine.begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
        schema = (conn.get_execution_options().get("schema_translate_map") or {}).get(None)
        assert "ticket_messages" in inspect(conn).get_table_names(schema=schema)
    with Session(engine) as db:
        assert get_staff_ticket(ticket_id, session=db).thread[0].body == "kept"


def test_colliding_conversations_and_pagination(session, reference_time):
    messages = [
        Message(customer_id=c, conversation_id="collision", role="user", content=str(c))
        for c in (1, 2)
    ]
    session.add_all(messages)
    session.flush()
    for message in messages:
        ticket = create_ticket(
            message.customer_id,
            "help",
            conversation_id="collision",
            origin_message_id=message.id,
            session=session,
        )
        detail = get_staff_ticket(ticket.id, session=session)
        assert not detail.legacy_context
        assert [m.content for m in detail.conversation_messages] == [str(message.customer_id)]
    for _ in range(105):
        queued = create_ticket(1, "queued", session=session)
        queued.created_at = reference_time
    first = list_staff_inbox(session=session)
    second = list_staff_inbox(before_id=first[-1].id, session=session)
    ids = [r.id for r in first + second]
    assert len(ids) == len(set(ids)) == 107


def test_summary_releases_read_transaction_and_limits_public_input(session):
    message = Message(customer_id=1, conversation_id="summary-bound", role="user", content="owned")
    session.add(message)
    session.flush()
    ticket = create_ticket(
        1, "help", conversation_id="summary-bound", origin_message_id=message.id, session=session
    )
    for i in range(45):
        session.add(
            Message(customer_id=1, conversation_id="summary-bound", role="user", content=f"text{i}")
        )
        add_staff_reply(ticket.id, f"public{i}", session=session)
        add_staff_reply(ticket.id, "PRIVATE-NEVER", private=True, session=session)
    session.commit()
    ticket_id = ticket.id

    class Provider:
        def complete(self, messages, tools):
            assert not session.in_transaction()
            assert "PRIVATE-NEVER" not in str(messages)
            prompt = messages[-1]["content"]
            assert "user: text0\n" not in prompt
            assert "staff: public0\n" not in prompt
            assert "user: text25\n" in prompt and "user: text44" in prompt
            assert "staff: public25\n" in prompt and "staff: public44" in prompt
            return {"content": "Bounded summary"}

    assert generate_ticket_summary(ticket_id, session=session, llm=Provider(), release_session=True)


def test_claim_file_sqlite_is_atomic(tmp_path):
    from sqlalchemy import create_engine

    from app.db import init_db
    from scripts.seed import seed_data

    target = create_engine(f"sqlite:///{tmp_path / 'claims.db'}", connect_args={"timeout": 10})
    init_db(target)
    with Session(target) as db, db.begin():
        seed_data(db)
        key = create_ticket(1, "claim race", session=db).id
    gate = Barrier(2)

    def claim():
        with Session(target) as db, db.begin():
            gate.wait(timeout=5)
            return claim_ticket(key, session=db).ok

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(claim) for _ in range(2)]
        assert sorted(f.result(timeout=15) for f in futures) == [False, True]
    target.dispose()


def test_support_success_no_store_and_reopen_rollback(client, session, monkeypatch):
    ticket = create_ticket(1, "rollback", session=session)
    session.commit()
    key = ticket.id
    close_ticket(key, session=session)
    reopen_ticket(key, session=session)
    session.rollback()
    assert get_request(1, "ticket", key, session=session).status == "open"
    assert [e.kind for e in get_request(1, "ticket", key, session=session).events] == ["created"]
    response = client.post(f"/api/admin/support/tickets/{key}/notes", json={"body": "private"})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    monkeypatch.setattr(support_api, "generate_ticket_summary", lambda *a, **kw: "Summary")
    response = client.post(f"/api/admin/support/tickets/{key}/summary")
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
