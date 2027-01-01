import asyncio
import json
from contextlib import contextmanager
from threading import BoundedSemaphore, Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker
from starlette.requests import ClientDisconnect

from app import main
from app.agent import loop
from app.agent.llm import LLMRequestError
from app.api import stream
from app.config import get_settings
from app.db import get_session
from app.models import Message, Order, OrderStatus, Refund, Ticket
from app.schemas import ChatRequest


class ScriptedLLM:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.seen = []

    def complete(self, messages, tools):
        self.seen.append(json.dumps(messages))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response


def tool(name, **arguments):
    return {
        "tool_calls": [
            {
                "id": "sse-call",
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": json.dumps(arguments),
                },
            }
        ]
    }


def parse(frame):
    lines = frame.splitlines()
    return lines[0].removeprefix("event: "), json.loads(lines[1].removeprefix("data: "))


async def collect(response, on_event=None):
    events = []
    async for frame in response.body_iterator:
        if frame.startswith(":"):
            continue
        event = parse(frame)
        events.append(event)
        if on_event:
            on_event(*event)
    return events


def response(message="Hello", conversation="sse-test", *, pending_action_id=None):
    return stream.chat_stream(
        ChatRequest(
            conversation_id=conversation, message=message, pending_action_id=pending_action_id
        ),
        1,
    )


@pytest.fixture
def streaming(monkeypatch, engine, session):
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    done = Event()

    @contextmanager
    def begin():
        try:
            with factory.begin() as db:
                yield db
        finally:
            done.set()

    monkeypatch.setattr(stream, "get_session_factory", lambda: SimpleNamespace(begin=begin))
    monkeypatch.setattr(stream, "STREAM_SLOTS", BoundedSemaphore(4))
    return factory, done


def test_progress_arrives_while_model_is_blocked_and_heartbeats_continue(streaming, monkeypatch):
    entered, release = Event(), Event()

    class BlockingLLM:
        def complete(self, messages, tools):
            entered.set()
            assert release.wait(2), "Test did not release the fake model"
            return {"content": "Ready"}

    monkeypatch.setattr(loop, "OpenAICompatibleClient", BlockingLLM)
    monkeypatch.setattr(stream, "HEARTBEAT_SECONDS", 0.01)

    async def scenario():
        result = response()
        assert result.media_type == "text/event-stream"
        assert result.headers["X-Accel-Buffering"] == "no"
        assert "no-cache" in result.headers["Cache-Control"]
        iterator = result.body_iterator
        try:
            first = await asyncio.wait_for(anext(iterator), 1)
            assert parse(first)[0] == "status"
            assert await asyncio.to_thread(entered.wait, 1)
            while True:
                frame = await asyncio.wait_for(anext(iterator), 1)
                if frame.startswith(":"):
                    assert frame == ": keep-alive\n\n"
                    break
            assert not release.is_set()
            release.set()
            rest = [parse(frame) async for frame in iterator if not frame.startswith(":")]
            assert rest[-1] == (
                "result",
                {"reply": "Ready", "sources": [], "actions": [], "pending_action_id": None},
            )
        finally:
            release.set()
            await iterator.aclose()

    asyncio.run(scenario())


def test_confirmation_result_is_published_after_commit(streaming, monkeypatch, engine):
    model = ScriptedLLM(tool("cancel_order", order_id=1003), {"content": "Confirm?"})
    monkeypatch.setattr(loop, "OpenAICompatibleClient", lambda: model)
    proposal = asyncio.run(collect(response("Cancel 1003")))
    assert proposal[-1][0] == "result" and proposal[-1][1]["actions"] == []
    with Session(engine) as db:
        assert db.get(Order, 1003).status == OrderStatus.PLACED
        assert db.scalar(select(func.count()).select_from(Refund)) == 0

    monkeypatch.setattr(
        loop, "OpenAICompatibleClient", lambda: pytest.fail("Confirmation used LLM")
    )

    def check_commit(event, payload):
        if event == "result":
            with Session(engine) as db:
                assert db.get(Order, 1003).status == OrderStatus.CANCELLED
                assert db.scalar(select(Refund.amount).where(Refund.order_id == 1003)) == 250

    confirmed = asyncio.run(
        collect(
            response("Yes", pending_action_id=proposal[-1][1]["pending_action_id"]), check_commit
        )
    )
    assert [kind for kind, _ in confirmed].count("result") == 1
    assert confirmed[-1][1]["actions"][0]["result"]["ok"] is True


@pytest.mark.parametrize(
    "error,status,retry_after",
    [
        (LLMRequestError("private provider details"), 502, None),
        (LLMRequestError("private quota details", status_code=429, retry_after=120), 503, 120),
        (SQLAlchemyError("private database details"), 503, None),
    ],
)
def test_error_after_tool_write_rolls_back_before_terminal_error(
    streaming, monkeypatch, engine, error, status, retry_after
):
    model = ScriptedLLM(tool("create_ticket", summary="Help", order_id=1002), error)
    monkeypatch.setattr(loop, "OpenAICompatibleClient", lambda: model)
    events = asyncio.run(collect(response()))
    assert not any(kind == "result" for kind, _ in events)
    kind, payload = events[-1]
    assert kind == "error" and payload["status"] == status
    assert payload.get("retry_after") == retry_after
    assert "private" not in json.dumps(events)
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Message)) == 0
        assert db.scalar(select(func.count()).select_from(Ticket)) == 0


def test_commit_failure_never_publishes_result(streaming, monkeypatch, engine):
    factory, _ = streaming

    @contextmanager
    def failed_commit():
        with factory.begin() as db:
            yield db
            raise SQLAlchemyError("private commit details")

    monkeypatch.setattr(stream, "get_session_factory", lambda: SimpleNamespace(begin=failed_commit))
    monkeypatch.setattr(loop, "OpenAICompatibleClient", lambda: ScriptedLLM({"content": "Ready"}))
    events = asyncio.run(collect(response()))
    assert events[-1][0] == "error" and events[-1][1]["status"] == 503
    assert all(kind != "result" for kind, _ in events)
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Message)) == 0


def test_disconnect_before_model_finishes_rolls_back_and_releases_capacity(
    streaming, monkeypatch, engine
):
    _, done = streaming
    entered, release = Event(), Event()

    class BlockingLLM:
        def complete(self, messages, tools):
            entered.set()
            assert release.wait(2)
            return {"content": "Ready"}

    monkeypatch.setattr(loop, "OpenAICompatibleClient", BlockingLLM)

    async def scenario():
        iterator = response().body_iterator
        try:
            assert parse(await asyncio.wait_for(anext(iterator), 1))[0] == "status"
            assert await asyncio.to_thread(entered.wait, 1)
            await iterator.aclose()
        finally:
            release.set()
        assert await asyncio.to_thread(done.wait, 2)

    asyncio.run(scenario())
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Message)) == 0
    for _ in range(4):
        assert stream.STREAM_SLOTS.acquire(timeout=1)
    for _ in range(4):
        stream.STREAM_SLOTS.release()


def test_capacity_error_does_not_open_a_database_session(streaming, monkeypatch):
    monkeypatch.setattr(stream, "STREAM_SLOTS", BoundedSemaphore(0))
    monkeypatch.setattr(stream, "get_session_factory", lambda: pytest.fail("Busy stream opened DB"))
    events = asyncio.run(collect(response()))
    assert events == [
        (
            "error",
            {
                "status": 503,
                "detail": "Support chat is busy. Please retry shortly.",
                "retry_after": 5,
            },
        )
    ]


def test_transport_send_failure_rolls_back_and_releases_capacity(streaming, monkeypatch, engine):
    _, done = streaming
    entered, release = Event(), Event()

    class BlockingLLM:
        calls = 0

        def complete(self, messages, tools):
            self.calls += 1
            if self.calls == 1:
                return tool("create_ticket", summary="Help", order_id=1002)
            entered.set()
            assert release.wait(2)
            return {"content": "Ready"}

    monkeypatch.setattr(loop, "OpenAICompatibleClient", BlockingLLM)

    async def scenario():
        result = response()

        async def receive():
            await asyncio.Future()

        async def send(message):
            if message["type"] == "http.response.body":
                assert await asyncio.to_thread(entered.wait, 1)
                raise OSError("closed socket")

        try:
            with pytest.raises(ClientDisconnect):
                await result({"type": "http", "asgi": {"spec_version": "2.4"}}, receive, send)
            release.set()
            assert await asyncio.to_thread(done.wait, 2)
        finally:
            release.set()
            await result.body_iterator.aclose()

    asyncio.run(scenario())
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Message)) == 0
        assert db.scalar(select(func.count()).select_from(Ticket)) == 0
    for _ in range(4):
        assert stream.STREAM_SLOTS.acquire(timeout=1)
    for _ in range(4):
        stream.STREAM_SLOTS.release()


def test_stream_route_rejects_customer_override_and_scopes_order_access(
    streaming, monkeypatch, engine
):
    monkeypatch.setenv("LOCAL_DEMO_MODE", "1")
    get_settings.cache_clear()
    model = ScriptedLLM(tool("get_order", order_id=2001), {"content": "Order not found."})
    monkeypatch.setattr(loop, "OpenAICompatibleClient", lambda: model)
    app = main.create_app()

    def request_session():
        with Session(engine, expire_on_commit=False) as db, db.begin():
            yield db

    app.dependency_overrides[get_session] = request_session
    client = TestClient(app)
    forged = client.post(
        "/api/chat/stream",
        json={
            "conversation_id": "forged",
            "message": "Hello",
            "customer_id": 2,
        },
    )
    assert forged.status_code == 422
    result = client.post(
        "/api/chat/stream?customer_id=2",
        headers={"X-Customer-Id": "2"},
        json={
            "conversation_id": "ownership",
            "message": "Check order 2001",
        },
    )
    assert result.status_code == 200
    assert result.headers["content-type"].startswith("text/event-stream")
    with Session(engine) as db:
        private_restaurant = db.get(Order, 2001).restaurant
        assert set(db.scalars(select(Message.customer_id))) == {1}
    assert private_restaurant not in "\n".join(model.seen)
    assert private_restaurant not in result.text


def test_stream_rejects_stale_tab_id_then_accepts_displayed_reproposal(
    streaming, monkeypatch, engine
):
    model = ScriptedLLM(
        tool("cancel_order", order_id=1003),
        {"content": "Confirm"},
        tool("request_refund", order_id=1004, reason="cold"),
        {"content": "Confirm"},
    )
    monkeypatch.setattr(loop, "OpenAICompatibleClient", lambda: model)
    first = asyncio.run(collect(response("Cancel 1003")))[-1][1]
    asyncio.run(collect(response("Refund 1004 for cold food instead")))
    monkeypatch.setattr(
        loop, "OpenAICompatibleClient", lambda: pytest.fail("Decision called model")
    )
    stale = asyncio.run(collect(response("Yes", pending_action_id=first["pending_action_id"])))[-1][
        1
    ]
    assert stale["actions"] == [] and "#1004" in stale["reply"]
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Refund)) == 0
        assert db.get(Order, 1003).status == OrderStatus.PLACED
    result = asyncio.run(collect(response("Yes", pending_action_id=stale["pending_action_id"])))[
        -1
    ][1]
    assert result["actions"][0]["result"]["data"]["order_id"] == 1004
    assert result["pending_action_id"] is None
