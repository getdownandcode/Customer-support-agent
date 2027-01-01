import hashlib
import json
import logging
import re
from collections.abc import Callable
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.agent.llm import LLMClient, OpenAICompatibleClient
from app.agent.prompt import build_pending_cleared_note, format_history_messages
from app.agent.refund_status import refund_status_reply
from app.agent.tools import (
    ACTION_RESULT_TOOLS,
    FATAL_DB_ERRORS,
    MUTATING_TOOLS,
    RECOVERABLE_DB_ERRORS,
    TOOL_RUNTIME_ERRORS,
    TOOL_SCHEMAS,
    execute_tool,
    parse_tool_arguments,
    validate_tool_arguments,
)
from app.config import get_settings
from app.db import session_scope
from app.models import Message
from app.schemas import Action, ChatResponse, PendingAction, Result, Source, TicketOut
from app.services import tickets as tickets_service

logger = logging.getLogger(__name__)

MAX_TOOL_CALLS_CAP = 5

EXPLICIT_CONFIRMATIONS = frozenset(
    {
        "yes",
        "yes please",
        "yeah",
        "yep",
        "yup",
        "sure",
        "ok",
        "okay",
        "confirm",
        "confirmed",
        "please confirm",
        "yes confirm",
        "yes please confirm",
        "go ahead",
        "yes go ahead",
        "yes please go ahead",
        "proceed",
        "please proceed",
        "yes proceed",
        "yes please proceed",
        "do it",
        "yes do it",
        "yes please do it",
        "haan",
        "han",
        "ha",
        "haanji",
        "hanji",
        "haan please",
        "haan kardo",
        "haan kar do",
        "kar do",
        "kardo",
        "theek hai",
        "thik hai",
        "sahi hai",
    }
)

EXPLICIT_DENIALS = frozenset(
    {
        "no",
        "nope",
        "nah",
        "no thanks",
        "no thank you",
        "no please",
        "no cancel",
        "no dont",
        "no don't",
        "no do not",
        "no don't cancel",
        "no do not cancel",
        "no don't refund",
        "no do not refund",
        "no don't proceed",
        "no do not proceed",
        "no don't do it",
        "no do not do it",
        "dont",
        "don't",
        "do not",
        "do not proceed",
        "don't proceed",
        "do not cancel",
        "don't cancel",
        "do not refund",
        "don't refund",
        "cancel that",
        "cancel request",
        "never mind",
        "nevermind",
        "stop",
        "forget it",
        "skip",
        "leave it",
        "nahi",
        "nahi rehne do",
        "nahi chahiye",
        "mat karo",
        "mat kardo",
        "rehne do",
    }
)

_WHITESPACE_RE = re.compile(r"\s+")


def _normalize_decision_text(text_value: str) -> str | None:
    stripped = text_value.strip()
    if not stripped or "?" in stripped:
        return None
    normalized = stripped.lower().replace(",", " ").rstrip(".! ")
    return _WHITESPACE_RE.sub(" ", normalized).strip()


def is_explicit_confirmation(text_value: str) -> bool:
    normalized = _normalize_decision_text(text_value)
    return normalized is not None and normalized in EXPLICIT_CONFIRMATIONS


def is_explicit_denial(text_value: str) -> bool:
    normalized = _normalize_decision_text(text_value)
    return normalized is not None and normalized in EXPLICIT_DENIALS


def _conversation_lock_key(customer_id: int, conversation_id: str) -> int:
    digest = hashlib.blake2b(f"{customer_id}:{conversation_id}".encode(), digest_size=8).digest()
    return int.from_bytes(digest, byteorder="big", signed=True)


def _acquire_conversation_lock(session: Session, customer_id: int, conversation_id: str) -> None:
    if session.get_bind().dialect.name == "postgresql":
        key = _conversation_lock_key(customer_id, conversation_id)
        session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


def _describe_pending_action(tool_name: str, arguments: dict[str, Any]) -> str:
    order_id = arguments["order_id"]
    if tool_name == "cancel_order":
        return f"cancel order #{order_id}"
    reason = str(arguments["reason"]).replace("_", " ")
    item_ids = arguments.get("item_ids") or []
    if item_ids:
        items_text = ", ".join(f"#{item_id}" for item_id in item_ids)
        return f"request a refund for items {items_text} on order #{order_id} (reason: {reason})"
    return f"request a refund for order #{order_id} (reason: {reason})"


def _format_confirmation_prompt(tool_name: str, arguments: dict[str, Any]) -> str:
    description = _describe_pending_action(tool_name, arguments)
    return (
        f"Please confirm: {description}? No action has been taken yet. "
        "Reply 'Yes' to proceed or 'No' to cancel this request."
    )


def _merge_sources(existing: list[Source], new_sources: list[Source]) -> list[Source]:
    merged: dict[tuple[str, str], Source] = {(s.source, s.section): s for s in existing}
    for source in new_sources:
        key = (source.source, source.section)
        current = merged.get(key)
        if current is None or source.score > current.score:
            merged[key] = source
    return list(merged.values())


def _extract_active_pending(history: list[Message]) -> PendingAction | None:
    if not history:
        return None
    last_message = history[-1]
    if last_message.role != "assistant":
        return None
    meta = last_message.meta_json
    if not isinstance(meta, dict):
        return None
    raw_pending = meta.get("pending_action")
    if raw_pending is None:
        return None
    try:
        pending = PendingAction.model_validate(raw_pending)
    except ValueError:
        logger.warning("Ignoring malformed pending_action on message %s", last_message.id)
        return None
    valid_ids = {msg.id for msg in history}
    if pending.proposed_at_message_id not in valid_ids:
        logger.warning(
            "Ignoring pending_action referencing unknown message %s",
            pending.proposed_at_message_id,
        )
        return None
    validated, error = validate_tool_arguments(pending.tool, pending.arguments)
    if error is not None or validated is None:
        logger.warning("Ignoring pending_action with invalid arguments on %s", last_message.id)
        return None
    return PendingAction(
        tool=pending.tool,
        arguments=validated.model_dump(),
        proposed_at_message_id=pending.proposed_at_message_id,
    )


def _normalize_tool_call_for_history(call: Any, fallback_id: str) -> dict[str, Any]:
    if not isinstance(call, dict):
        return {
            "id": fallback_id,
            "type": "function",
            "function": {"name": "", "arguments": "{}"},
        }
    call_id = call.get("id")
    if not isinstance(call_id, str) or not call_id.strip():
        call_id = fallback_id
    function = call.get("function")
    if not isinstance(function, dict):
        return {
            "id": call_id,
            "type": "function",
            "function": {"name": "", "arguments": "{}"},
        }
    name = function.get("name")
    raw_args = function.get("arguments")
    if isinstance(raw_args, dict):
        args_str = json.dumps(raw_args)
    elif isinstance(raw_args, str):
        args_str = raw_args
    else:
        args_str = ""
    return {
        # Preserve provider fields for replay; execution validates arguments separately.
        **call,
        "id": call_id,
        "type": "function",
        "function": {
            **function,
            "name": name if isinstance(name, str) else "",
            "arguments": args_str,
        },
    }


def _create_exhaustion_ticket(
    customer_id: int,
    user_message: str,
    max_calls: int,
    session: Session,
    *,
    conversation_id: str | None = None,
    origin_message_id: int | None = None,
) -> tuple[Action, str]:
    snippet = user_message.strip().replace("\n", " ")[:180]
    summary = f"Support loop reached {max_calls}-tool limit while handling: {snippet}"
    try:
        with session.begin_nested():
            ticket = tickets_service.create_ticket(
                customer_id, summary, order_id=None, session=session
            )
            if (
                conversation_id is not None
                and origin_message_id is not None
                and isinstance(ticket.id, int)
            ):
                tickets_service.link_ticket_origin(
                    ticket.id,
                    customer_id,
                    conversation_id,
                    origin_message_id,
                    session=session,
                )
            ticket_data = TicketOut.model_validate(ticket).model_dump(mode="json")
    except FATAL_DB_ERRORS:
        raise
    except RECOVERABLE_DB_ERRORS + TOOL_RUNTIME_ERRORS:
        logger.exception("Failed to create budget-exhaustion ticket for customer %s", customer_id)
        result = Result(
            ok=False,
            message="Unable to create a support ticket automatically right now.",
            data={"error": "service_error", "reason": "tool_budget_exhausted"},
        )
        reply = (
            "I could not complete your request within the allowed tool steps, "
            "and I was unable to create a ticket automatically. Please try again."
        )
        return Action(tool="create_ticket", result=result), reply

    result = Result(
        ok=True,
        message=f"Created support ticket #{ticket_data['id']}.",
        data={
            "ticket": ticket_data,
            "ticket_id": ticket_data["id"],
            "handoff": True,
            "reason": "tool_budget_exhausted",
        },
    )
    reply = (
        "I could not complete your request within the allowed tool steps, "
        f"so I created support ticket #{ticket_data['id']} for our team to follow up."
    )
    return Action(tool="create_ticket", result=result), reply


def _finalize_reply(
    content: str | None,
    actions: list[Action],
    proposed_pending: tuple[str, dict[str, Any]] | None,
) -> str:
    if proposed_pending is not None:
        tool_name, arguments = proposed_pending
        return _format_confirmation_prompt(tool_name, arguments)
    if isinstance(content, str) and content.strip():
        return content.strip()
    if actions:
        return " ".join(action.result.message for action in actions)
    return "I could not generate a response. Please rephrase your question or ask for a ticket."


def _validate_inputs(customer_id: int, conversation_id: str, message: str) -> tuple[str, str]:
    if isinstance(customer_id, bool) or not isinstance(customer_id, int) or customer_id < 1:
        raise ValueError("customer_id must be a positive integer.")
    if not isinstance(conversation_id, str) or not conversation_id.strip():
        raise ValueError("conversation_id must not be blank.")
    cleaned_conversation = conversation_id.strip()
    if len(cleaned_conversation) > 64:
        raise ValueError("conversation_id must be at most 64 characters.")
    if not isinstance(message, str) or not message.strip():
        raise ValueError("message must not be blank.")
    return cleaned_conversation, message.strip()


def _persist_assistant_message(
    session: Session,
    customer_id: int,
    conversation_id: str,
    reply: str,
    sources: list[Source],
    actions: list[Action],
    proposed_pending: tuple[str, dict[str, Any]] | None,
) -> Message:
    sources_payload = [source.model_dump(mode="json") for source in sources]
    actions_payload = [action.model_dump(mode="json") for action in actions]
    assistant_msg = Message(
        conversation_id=conversation_id,
        customer_id=customer_id,
        role="assistant",
        content=reply,
        meta_json={
            "sources": sources_payload,
            "actions": actions_payload,
            "pending_action": None,
        },
    )
    session.add(assistant_msg)
    session.flush()
    if proposed_pending is not None:
        tool_name, arguments = proposed_pending
        pending_model = PendingAction(
            tool=tool_name,  # type: ignore[arg-type]
            arguments=arguments,
            proposed_at_message_id=assistant_msg.id,
        )
        assistant_msg.meta_json = {
            "sources": sources_payload,
            "actions": actions_payload,
            "pending_action": pending_model.model_dump(mode="json"),
        }
        session.flush()
    return assistant_msg


def _process_tool_call(
    call: Any,
    *,
    customer_id: int,
    session: Session,
    proposed_pending: tuple[str, dict[str, Any]] | None,
    conversation_id: str | None = None,
    origin_message_id: int | None = None,
) -> tuple[Result, list[Source], Action | None, tuple[str, dict[str, Any]] | None]:
    if not isinstance(call, dict):
        return (
            Result(ok=False, message="Malformed tool call entry.", data={"error": "invalid_call"}),
            [],
            None,
            proposed_pending,
        )
    function = call.get("function")
    if not isinstance(function, dict):
        return (
            Result(
                ok=False,
                message="Tool call missing function payload.",
                data={"error": "invalid_call"},
            ),
            [],
            None,
            proposed_pending,
        )
    tool_name = function.get("name")
    if not isinstance(tool_name, str) or not tool_name.strip():
        return (
            Result(
                ok=False,
                message="Tool call missing function name.",
                data={"error": "invalid_call"},
            ),
            [],
            None,
            proposed_pending,
        )

    parsed_args, parse_error = parse_tool_arguments(function.get("arguments"))
    if parse_error is not None or parsed_args is None:
        return (
            Result(
                ok=False,
                message=parse_error or "Tool arguments contained invalid JSON.",
                data={"error": "invalid_arguments"},
            ),
            [],
            None,
            proposed_pending,
        )

    validated_args, validation_error = validate_tool_arguments(tool_name, parsed_args)
    if validation_error is not None or validated_args is None:
        return (
            validation_error
            or Result(ok=False, message="Invalid tool arguments.", data={"error": "invalid_args"}),
            [],
            None,
            proposed_pending,
        )

    if tool_name in MUTATING_TOOLS:
        dumped_args = validated_args.model_dump()
        return (
            Result(
                ok=False,
                message=(
                    f"Confirmation required before executing {tool_name}. "
                    "No action has been taken yet. Ask the user to explicitly confirm "
                    f"{_describe_pending_action(tool_name, dumped_args)} in their next turn."
                ),
                data={
                    "confirmation_required": True,
                    "tool": tool_name,
                    "arguments": dumped_args,
                },
            ),
            [],
            None,
            (tool_name, dumped_args),
        )

    result, new_sources = execute_tool(
        tool_name,
        validated_args,
        customer_id=customer_id,
        session=session,
        conversation_id=conversation_id,
        origin_message_id=origin_message_id,
    )
    action = Action(tool=tool_name, result=result) if tool_name in ACTION_RESULT_TOOLS else None
    return result, new_sources, action, proposed_pending


def run_agent(
    customer_id: int,
    conversation_id: str,
    message: str,
    *,
    session: Session | None = None,
    llm: LLMClient | None = None,
    progress: Callable[[str], None] | None = None,
) -> ChatResponse:
    """Persist turns and pending confirmations; execute at most 5 tools per turn."""
    cleaned_conversation, cleaned_message = _validate_inputs(customer_id, conversation_id, message)
    max_calls = min(get_settings().max_tool_calls, MAX_TOOL_CALLS_CAP)
    notify = progress or (lambda _message: None)

    with session_scope(session) as db:
        notify("Opening your conversation…")
        _acquire_conversation_lock(db, customer_id, cleaned_conversation)
        history = list(
            db.scalars(
                select(Message)
                .where(
                    Message.customer_id == customer_id,
                    Message.conversation_id == cleaned_conversation,
                )
                .order_by(Message.id.asc())
            )
        )
        active_pending = _extract_active_pending(history)

        user_msg = Message(
            conversation_id=cleaned_conversation,
            customer_id=customer_id,
            role="user",
            content=cleaned_message,
            meta_json={},
        )
        db.add(user_msg)
        db.flush()

        # Resolve explicit confirmation or denial deterministically with no extra LLM call.
        if active_pending is not None and active_pending.proposed_at_message_id < user_msg.id:
            if is_explicit_confirmation(cleaned_message):
                notify("Checking your confirmed request…")
                validated, validation_err = validate_tool_arguments(
                    active_pending.tool, active_pending.arguments
                )
                if validated is not None and validation_err is None:
                    result, _ = execute_tool(
                        active_pending.tool,
                        validated,
                        customer_id=customer_id,
                        session=db,
                        conversation_id=cleaned_conversation,
                        origin_message_id=user_msg.id,
                    )
                    action = Action(tool=active_pending.tool, result=result)
                    _persist_assistant_message(
                        db,
                        customer_id=customer_id,
                        conversation_id=cleaned_conversation,
                        reply=result.message,
                        sources=[],
                        actions=[action],
                        proposed_pending=None,
                    )
                    return ChatResponse(reply=result.message, sources=[], actions=[action])
            elif is_explicit_denial(cleaned_message):
                notify("Updating your conversation…")
                description = _describe_pending_action(
                    active_pending.tool, active_pending.arguments
                )
                reply = (
                    f"Okay, I cancelled your pending request to {description}. "
                    "No changes were made."
                )
                _persist_assistant_message(
                    db,
                    customer_id=customer_id,
                    conversation_id=cleaned_conversation,
                    reply=reply,
                    sources=[],
                    actions=[],
                    proposed_pending=None,
                )
                return ChatResponse(reply=reply, sources=[], actions=[])

        system_notes = [build_pending_cleared_note(active_pending)] if active_pending else []
        llm_messages = format_history_messages(
            [(msg.role, msg.content) for msg in [*history, user_msg]],
            system_notes=system_notes,
        )

        sources: list[Source] = []
        actions: list[Action] = []
        proposed_pending: tuple[str, dict[str, Any]] | None = None
        attempted_calls = 0
        exhausted = False
        request_lookups_only = True
        request_read_results: list[Result] = []
        reply = ""
        llm_client = llm if llm is not None else OpenAICompatibleClient()

        while True:
            notify("Preparing your reply…")
            assistant_response = llm_client.complete(llm_messages, TOOL_SCHEMAS)
            raw_tool_calls = assistant_response.get("tool_calls") or []
            if not isinstance(raw_tool_calls, list):
                raise ValueError("LLM assistant tool_calls must be a list.")

            if not raw_tool_calls:
                content = assistant_response.get("content")
                if request_lookups_only:
                    content = refund_status_reply(request_read_results, content) or content
                reply = _finalize_reply(content, actions, proposed_pending)
                break

            normalized_calls = [
                _normalize_tool_call_for_history(call, f"call_{attempted_calls + idx + 1}")
                for idx, call in enumerate(raw_tool_calls)
            ]
            request_lookups_only = request_lookups_only and all(
                call["function"]["name"] in {"list_requests", "get_request"}
                for call in normalized_calls
            )
            llm_messages.append(
                {
                    "role": "assistant",
                    "content": assistant_response.get("content") or "",
                    "tool_calls": normalized_calls,
                }
            )

            for call, normalized in zip(raw_tool_calls, normalized_calls, strict=True):
                if attempted_calls >= max_calls:
                    exhausted = True
                    break
                attempted_calls += 1
                name = normalized["function"]["name"]
                notify(
                    {
                        "search_docs": "Checking our support policies…",
                        "list_orders": "Checking your orders…",
                        "get_order": "Checking your orders…",
                        "cancel_order": "Preparing a confirmation…",
                        "request_refund": "Preparing a confirmation…",
                        "create_ticket": "Preparing a support ticket…",
                    }.get(name, "Reviewing your request…")
                )
                result, new_sources, action, proposed_pending = _process_tool_call(
                    call,
                    customer_id=customer_id,
                    session=db,
                    proposed_pending=proposed_pending,
                    conversation_id=cleaned_conversation,
                    origin_message_id=user_msg.id,
                )
                if request_lookups_only:
                    request_read_results.append(result)
                if new_sources:
                    sources = _merge_sources(sources, new_sources)
                if action is not None:
                    actions.append(action)
                llm_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": normalized["id"],
                        "content": json.dumps(result.model_dump(mode="json")),
                    }
                )

            if exhausted:
                proposed_pending = None
                if request_lookups_only:
                    reply = (
                        "I couldn’t finish checking your requests in one turn. "
                        "No refund or ticket was created or changed. Give me a specific refund "
                        "or ticket number, or open Refunds & support tickets to see the list."
                    )
                    break
                ticket_action, reply = _create_exhaustion_ticket(
                    customer_id,
                    cleaned_message,
                    max_calls,
                    db,
                    conversation_id=cleaned_conversation,
                    origin_message_id=user_msg.id,
                )
                actions.append(ticket_action)
                break

        _persist_assistant_message(
            db,
            customer_id=customer_id,
            conversation_id=cleaned_conversation,
            reply=reply,
            sources=sources,
            actions=actions,
            proposed_pending=proposed_pending,
        )
        return ChatResponse(reply=reply, sources=sources, actions=actions)
