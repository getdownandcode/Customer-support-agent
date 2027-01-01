import json

import httpx
import pytest
from sqlalchemy import func, select

from app.agent import llm as llm_module
from app.agent.llm import LLMRequestError, OpenAICompatibleClient, reuse_connections
from app.agent.loop import run_agent
from app.agent.prompt import MAX_HISTORY_BYTES, MAX_HISTORY_MESSAGES, OLDER_HISTORY_NOTE
from app.models import Message, Order, OrderStatus


def _seed_history(session, conversation_id, count, length):
    contents = [f"message-{i:04d}".ljust(length, "x") for i in range(count)]
    session.add_all(
        Message(
            customer_id=1,
            conversation_id=conversation_id,
            role="user" if i % 2 == 0 else "assistant",
            content=content,
            meta_json={},
        )
        for i, content in enumerate(contents)
    )
    session.flush()
    return contents


class ScriptedModel:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def complete(self, messages, tools):
        self.requests.append([dict(message) for message in messages])
        return next(self.responses)


def _tool(name, args):
    return {
        "content": None,
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        ],
    }


@pytest.mark.parametrize("count,length", [(40, 20), (1000, 3999)])
def test_long_history_model_payload_is_bounded_not_deleted(session, count, length):
    prior_contents = _seed_history(session, "long-history", count, length)
    # A newer message with the same conversation identifier belongs to another customer.
    session.add(
        Message(
            customer_id=2,
            conversation_id="long-history",
            role="user",
            content="other-customer-secret",
            meta_json={},
        )
    )
    model = ScriptedModel({"content": "Ready"})
    run_agent(1, "long-history", "What about the latest one?", session=session, llm=model)
    prompt = model.requests[0]
    content = [item["content"] for item in prompt if item["role"] in {"user", "assistant"}]
    assert prompt[1] == {"role": "system", "content": OLDER_HISTORY_NOTE}
    assert content[-3:] == [*prior_contents[-2:], "What about the latest one?"]
    assert len(content) <= MAX_HISTORY_MESSAGES + 1
    assert sum(len(item.encode()) for item in content) <= MAX_HISTORY_BYTES
    assert content[:-1] == prior_contents[-(len(content) - 1) :]
    assert len(content) % 2 == 1  # retained complete exchanges + current user message
    assert prior_contents[0] not in content
    assert "other-customer-secret" not in str(prompt)
    stored = session.scalar(
        select(func.count(Message.id)).where(
            Message.customer_id == 1,
            Message.conversation_id == "long-history",
        )
    )
    assert stored == count + 2


@pytest.mark.parametrize(
    "decision,expected_status",
    [
        ("Yes", OrderStatus.CANCELLED),
        ("No", OrderStatus.PLACED),
    ],
)
def test_bounded_history_preserves_exact_latest_pending_confirmation(
    session,
    decision,
    expected_status,
):
    _seed_history(session, "confirm-history", 40, 3999)
    proposed = run_agent(
        1,
        "confirm-history",
        "Cancel order 1003",
        session=session,
        llm=ScriptedModel(_tool("cancel_order", {"order_id": 1003}), {"content": "Confirm?"}),
    )
    assert proposed.pending_action_id is not None
    no_provider = ScriptedModel()
    run_agent(
        1,
        "confirm-history",
        decision,
        session=session,
        llm=no_provider,
        pending_action_id=proposed.pending_action_id,
    )
    assert no_provider.requests == []
    assert session.get(Order, 1003).status == expected_status


def _mock_pool(monkeypatch, responses):
    original_client = httpx.Client
    created, requests = [], []
    scripted = iter(responses)

    def handler(request):
        requests.append(request)
        message = next(scripted)
        if message is None:
            return httpx.Response(503, json={"error": "unavailable"})
        return httpx.Response(200, json={"choices": [{"message": message}]})

    def new_client(**kwargs):
        client = original_client(transport=httpx.MockTransport(handler), **kwargs)
        created.append(client)
        return client

    monkeypatch.setattr(llm_module.httpx, "Client", new_client)
    return created, requests


@pytest.mark.parametrize("fail", [False, True])
def test_six_completions_share_single_owned_pool_and_close(monkeypatch, fail):
    created, requests = _mock_pool(
        monkeypatch,
        [{"content": "OK"}] * 5 + [None if fail else {"content": "OK"}],
    )
    model = OpenAICompatibleClient(
        base_url="https://example.invalid/v1",
        api_key="fake",
        model="fake",
        max_retries=0,
    )

    def complete_six():
        with reuse_connections(model) as client:
            for _ in range(6):
                client.complete([{"role": "user", "content": "Hi"}], [])
            assert not created[0].is_closed

    if fail:
        with pytest.raises(LLMRequestError):
            complete_six()
    else:
        complete_six()
    assert len(requests) == 6
    assert len(created) == 1
    assert created[0].is_closed


def test_agent_uses_owned_pool_across_tool_rounds(monkeypatch, session):
    monkeypatch.setenv("LLM_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("LLM_API_KEY", "fake")
    created, requests = _mock_pool(
        monkeypatch,
        [_tool("get_order", {"order_id": 1003}), {"content": "Order verified."}],
    )
    run_agent(1, "pool", "Check order 1003", session=session)
    assert len(requests) == 2
    assert len(created) == 1
    assert created[0].is_closed


def test_injected_http_client_keeps_caller_ownership():
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}]}),
    )
    with httpx.Client(transport=transport) as http:
        model = OpenAICompatibleClient(
            base_url="https://example.invalid/v1",
            api_key="fake",
            model="fake",
            http_client=http,
        )
        with reuse_connections(model) as client:
            client.complete([{"role": "user", "content": "Hi"}], [])
        assert not http.is_closed
