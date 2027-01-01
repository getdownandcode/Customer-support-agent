import hashlib
import json
import logging
import re
from collections.abc import Callable
from contextlib import ExitStack
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.agent.llm import LLMClient, OpenAICompatibleClient, reuse_connections
from app.agent.order_status import needs_latest_order_list, order_status_reply
from app.agent.prompt import (
    MAX_HISTORY_MESSAGES,
    build_pending_cleared_note,
    format_history_messages,
)
from app.agent.refund_status import refund_status_reply
from app.agent.ticket_intent import TicketIntent, ticket_intent
from app.agent.tools import (
    ACTION_RESULT_TOOLS,
    MUTATING_TOOLS,
    TOOL_SCHEMAS,
    CancelOrderArgs,
    ListOrdersArgs,
    RequestRefundArgs,
    execute_tool,
    parse_tool_arguments,
    validate_tool_arguments,
)
from app.config import get_settings
from app.db import session_scope
from app.models import Message
from app.schemas import Action, ChatResponse, PendingAction, Result, Source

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


# Cancellation already includes a full refund. A model must not invent a separate
# complaint merely because a customer asks for the money back with cancellation.
_DIRECT_CANCEL = re.compile(
    r"(?:^|\b(?:please |could you |can you |would you |i (?:want|need) (?:you )?to ))"
    r"(?:please )?cancel\s+(?:(?:my|the|this|that)\s+)?"
    r"(?:(?:(?:latest|last) )?order\b|#?\d+\b)",
    re.IGNORECASE,
)
_CANCEL_NON_ORDER = re.compile(
    r"\bcancel\s+(?:(?:my|the|this|that|a)\s+)?(?:refund|support ticket|ticket|request)\b",
    re.IGNORECASE,
)
_NOT_RECEIVED_REPORT = re.compile(
    r"\b(?:order|delivery)(?:\s*#?\d+)?\s+(?:never arrived|did(?:n't| not) arrive|"
    r"was not received)\b|\b(?:never received|never got|did(?:n't| not) receive|"
    r"have(?:n't| not) received) (?:my|the|this|that) (?:entire |whole )?(?:order|delivery)\b",
    re.IGNORECASE,
)
_CANCEL_TARGET = re.compile(r"\bcancel(?: (?:my|the))?(?: order)?\s*#?\s*(\d+)\b", re.IGNORECASE)


def _describe_pending_action(tool_name: str, arguments: dict[str, Any]) -> str:
    if tool_name == "create_ticket":
        order_id = arguments.get("order_id")
        scope = f" for order #{order_id}" if order_id is not None else ""
        summary = " ".join(arguments["summary"].split())
        return f"create a support ticket{scope} (summary: {summary})"
    order_id = arguments["order_id"]
    if tool_name == "cancel_order":
        return f"cancel order #{order_id} and record its full simulated refund"
    if arguments["reason"] == "not_arrived":
        return f"report order #{order_id} as never arrived to our support team"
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
    if pending.proposed_at_message_id != last_message.id:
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
        preflight_signature=pending.preflight_signature,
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


# A record lookup can establish an existing status, but never an executed write.
# Do not trust new-action claims, or any promised demo payout, from free model prose.
_NEW_WRITE_CLAIM = re.compile(
    r"\b(?:i|we)(?:['’]ve)? (?:have )?(?:just |already |successfully )?"
    r"(?:created|raised|opened|cancelled|canceled|refunded|approved|processed)\b"
    r"[^.!?;\n]{0,60}\b(?:ticket|refund|order)\b",
    re.IGNORECASE,
)
_UNVERIFIED_STATUS = re.compile(
    r"\b(?:your (?:refund|ticket|order)|(?:refund|ticket|order) #\d+)\b"
    r"[^.!?;\n]{0,80}\b(?:has been|was|is now|is) "
    r"(?:approved|cancelled|canceled|created|opened|raised|refunded|processed)\b"
    r"|(?:^|\n)\s*(?:support )?(?:refund|ticket|order)(?: #\d+)? "
    r"(?:approved|cancelled|canceled|created|opened|raised|refunded|processed)\b",
    re.IGNORECASE,
)
_PAYOUT_CLAIM = re.compile(
    r"\b(?:(?:your|the) refund|refund #\d+|refund of|your money)\b"
    r"(?: of)?(?: (?:₹|Rs\.?|INR|USD|\$)\s*[\d,.]+)? "
    r"(?:has been|was|will be|is being|is) "
    r"(?:paid|processed|credited|transferred|sent|deposited|disbursed)\b",
    re.IGNORECASE,
)


def _finalize_reply(
    content: str | None,
    actions: list[Action],
    proposed_pending: tuple[str, dict[str, Any]] | None,
    *,
    verified_reads: bool = False,
) -> str:
    # A persisted service result, including a failure, is authoritative over model prose.
    action_reply = "\n\n".join(action.result.message for action in actions)
    if proposed_pending is not None:
        tool_name, arguments = proposed_pending
        prompt = _format_confirmation_prompt(tool_name, arguments)
        if not action_reply:
            return prompt
        prompt = prompt.replace(
            "No action has been taken yet.", "The proposed action has not been taken yet."
        )
        return f"{action_reply}\n\n{prompt}"
    if action_reply:
        return action_reply
    if isinstance(content, str) and content.strip():
        claims = re.sub(r"[*_`]", "", content)
        if (
            _NEW_WRITE_CLAIM.search(claims)
            or _PAYOUT_CLAIM.search(claims)
            or (not verified_reads and _UNVERIFIED_STATUS.search(claims))
        ):
            return (
                "I have not confirmed any new cancellation, refund or support ticket in "
                "this turn. Please check Orders or Refunds & tickets, or try your request again."
            )
        return content.strip()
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
    preflight_signature: dict[str, Any] | None = None,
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
            preflight_signature=preflight_signature,
        )
        assistant_msg.meta_json = {
            "sources": sources_payload,
            "actions": actions_payload,
            "pending_action": pending_model.model_dump(mode="json", exclude_none=True),
        }
        session.flush()
    return assistant_msg


def _process_tool_call(
    call: Any,
    *,
    customer_id: int,
    session: Session,
    proposed_pending: tuple[str, dict[str, Any]] | None,
    ticket_permission: TicketIntent,
    ticket_already_created: bool,
    cancellation_requested: bool,
    cancellation_target: int | None,
    not_received_report: bool = False,
    non_order_cancellation: bool = False,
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

    if tool_name == "create_ticket" and (ticket_permission == "declined" or ticket_already_created):
        message = (
            "A support ticket was already created in this turn. Do not create another."
            if ticket_already_created
            else "The customer declined ticket creation. No ticket was created."
        )
        return (
            Result(ok=False, message=message, data={"error": "ticket_not_authorized"}),
            [],
            None,
            proposed_pending,
        )

    if tool_name in MUTATING_TOOLS and non_order_cancellation:
        result = Result(
            ok=False,
            message=(
                "Cancelling a refund request or support ticket is different from cancelling "
                "the order. No order changes were made. Please check Refunds & tickets or "
                "ask our team for help with that request."
            ),
            data={"proposal_refused": True},
        )
        return result, [], None, None

    if tool_name in MUTATING_TOOLS and cancellation_requested:
        order_id = validated_args.order_id
        if cancellation_target is not None and order_id != cancellation_target:
            result = Result(
                ok=False,
                message=(
                    f"Please check the requested order #{cancellation_target}, not #{order_id}."
                ),
                data={"proposal_refused": True},
            )
            return result, [], None, None
        if tool_name == "request_refund":
            # Explicit cancellation + refund is one cancellation, not a fabricated food issue.
            tool_name, validated_args = "cancel_order", CancelOrderArgs(order_id=order_id)

    if tool_name == "request_refund" and not_received_report:
        # An actual non-delivery report cannot establish the condition of unseen food.
        validated_args = RequestRefundArgs(
            order_id=validated_args.order_id, reason="not_arrived", item_ids=[]
        )

    preview = None
    if tool_name in MUTATING_TOOLS:
        preview, _ = execute_tool(
            tool_name, validated_args, customer_id=customer_id, session=session, preflight=True
        )
        if not preview.ok:
            message = preview.message
            if tool_name == "cancel_order" and preview.data.get("status"):
                # Check the real late-delivery policy without proposing another mutation.
                alternative, _ = execute_tool(
                    "request_refund",
                    RequestRefundArgs(order_id=validated_args.order_id, reason="late"),
                    customer_id=customer_id,
                    session=session,
                    preflight=True,
                )
                signature = alternative.data.get("signature") or {}
                if alternative.ok and signature.get("existing_refund_id") is not None:
                    message += (
                        f" Refund #{signature['existing_refund_id']} already exists "
                        f"({signature['existing_refund_status']}). No new refund was requested."
                    )
                elif alternative.ok and alternative.data.get("outcome") == "eligible":
                    amount = alternative.data["amount"]
                    message += (
                        f" The actual delivery is over 30 minutes past its ETA, so a ₹{amount:,} "
                        "delivery-fee refund is eligible. Ask for that refund if you want it."
                    )
                else:
                    message += (
                        " If there was a genuine delivery or item problem, tell me what happened "
                        "so I can check the applicable refund rules. Food issues require delivery."
                    )
            result = Result(
                ok=False, message=message, data={**preview.data, "proposal_refused": True}
            )
            return result, [], None, None

    if tool_name in MUTATING_TOOLS or (
        tool_name == "create_ticket" and ticket_permission != "requested"
    ):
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
                    "eligibility": preview.message if preview is not None else None,
                    "signature": preview.data.get("signature") if preview is not None else None,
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
    pending_action_id: int | None = None,
) -> ChatResponse:
    """Persist turns and pending confirmations; execute at most 5 tools per turn."""
    cleaned_conversation, cleaned_message = _validate_inputs(customer_id, conversation_id, message)
    if pending_action_id is not None and (
        isinstance(pending_action_id, bool)
        or not isinstance(pending_action_id, int)
        or pending_action_id < 1
    ):
        raise ValueError("pending_action_id must be a positive integer.")
    max_calls = min(get_settings().max_tool_calls, MAX_TOOL_CALLS_CAP)
    notify = progress or (lambda _message: None)

    with session_scope(session) as db, ExitStack() as resources:
        notify("Opening your conversation…")
        _acquire_conversation_lock(db, customer_id, cleaned_conversation)
        history = list(
            db.scalars(
                select(Message)
                .where(
                    Message.customer_id == customer_id,
                    Message.conversation_id == cleaned_conversation,
                )
                .order_by(Message.id.desc())
                .limit(MAX_HISTORY_MESSAGES + 1)
            )
        )
        older_history_omitted = len(history) > MAX_HISTORY_MESSAGES
        history = list(reversed(history[:MAX_HISTORY_MESSAGES]))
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

        # A bare "Yes" cannot identify what another browser tab displayed. Compare the
        # prompt ID under the conversation lock; never retarget an old decision to new work.
        decision = is_explicit_confirmation(cleaned_message) or is_explicit_denial(cleaned_message)
        if decision and (active_pending is not None or pending_action_id is not None):
            if active_pending is None or pending_action_id != active_pending.proposed_at_message_id:
                reply = (
                    "That reply could not be matched to the pending request. No changes were made. "
                )
                replacement = None
                replacement_signature = None
                if active_pending is not None:
                    replacement = (active_pending.tool, active_pending.arguments)
                    replacement_signature = active_pending.preflight_signature
                    if active_pending.tool in MUTATING_TOOLS:
                        validated, error = validate_tool_arguments(*replacement)
                        if validated is not None and error is None:
                            preview, _ = execute_tool(
                                active_pending.tool,
                                validated,
                                customer_id=customer_id,
                                session=db,
                                preflight=True,
                            )
                            reply += preview.message + " "
                            if preview.ok:
                                replacement_signature = preview.data.get("signature")
                            else:
                                replacement = None
                    if replacement:
                        reply += (
                            "Review this request before replying again. "
                            + _format_confirmation_prompt(*replacement)
                        )
                else:
                    reply += (
                        "There is no pending request. Please tell me what you would like to do."
                    )
                proposal = _persist_assistant_message(
                    db,
                    customer_id=customer_id,
                    conversation_id=cleaned_conversation,
                    reply=reply,
                    sources=[],
                    actions=[],
                    proposed_pending=replacement,
                    preflight_signature=replacement_signature,
                )
                return ChatResponse(
                    reply=reply,
                    pending_action_id=proposal.id if replacement else None,
                )

        # Resolve explicit confirmation or denial deterministically with no extra LLM call.
        if active_pending is not None and active_pending.proposed_at_message_id < user_msg.id:
            if is_explicit_confirmation(cleaned_message):
                notify("Checking your confirmed request…")
                validated, validation_err = validate_tool_arguments(
                    active_pending.tool, active_pending.arguments
                )
                if validated is not None and validation_err is None:
                    preview_result = None
                    if active_pending.tool in MUTATING_TOOLS:
                        # Keep the order locked until the confirmed operation finishes.
                        # A formerly eligible refund must not become an unconfirmed ticket.
                        preview_result, _ = execute_tool(
                            active_pending.tool,
                            validated,
                            customer_id=customer_id,
                            session=db,
                            preflight=True,
                            lock_order=True,
                        )
                    if preview_result is not None and not preview_result.ok:
                        result = preview_result
                    elif preview_result is not None and (
                        active_pending.preflight_signature is None
                        or active_pending.preflight_signature
                        != preview_result.data.get("signature")
                    ):
                        result = Result(
                            ok=False,
                            message=(
                                f"The request has changed. {preview_result.message} "
                                "Please review and request a new confirmation. "
                                "No changes were made."
                            ),
                            data={"error": "proposal_changed"},
                        )
                    else:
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
            older_history_omitted=older_history_omitted,
        )

        sources: list[Source] = []
        actions: list[Action] = []
        proposed_pending: tuple[str, dict[str, Any]] | None = None
        attempted_calls = 0
        exhausted = False
        lookup_tools: set[str] = set()
        lookup_results: list[Result] = []
        proposal_refusals: list[str] = []
        proposal_eligibility: str | None = None
        proposal_signature: dict[str, Any] | None = None
        non_order_cancellation = bool(_CANCEL_NON_ORDER.search(cleaned_message))
        cancellation_requested = (
            bool(_DIRECT_CANCEL.search(cleaned_message)) and not non_order_cancellation
        )
        target = _CANCEL_TARGET.search(cleaned_message) if cancellation_requested else None
        cancellation_target = int(target.group(1)) if target else None
        reply = ""
        llm_client = (
            llm
            if llm is not None
            else resources.enter_context(reuse_connections(OpenAICompatibleClient()))
        )
        ticket_permission = (
            "declined" if is_explicit_denial(cleaned_message) else ticket_intent(cleaned_message)
        )

        while True:
            notify("Preparing your reply…")
            assistant_response = llm_client.complete(llm_messages, TOOL_SCHEMAS)
            raw_tool_calls = assistant_response.get("tool_calls") or []
            if not isinstance(raw_tool_calls, list):
                raise ValueError("LLM assistant tool_calls must be a list.")

            if not raw_tool_calls:
                content = assistant_response.get("content")
                if (
                    cancellation_requested
                    and cancellation_target is not None
                    and attempted_calls < max_calls
                    and not proposal_refusals
                    and (not proposed_pending or proposed_pending[0] != "cancel_order")
                ):
                    # The user explicitly named the cancellation, even if the model did not.
                    notify("Checking whether your order can be cancelled…")
                    result, _, _, proposed_pending = _process_tool_call(
                        {
                            "function": {
                                "name": "cancel_order",
                                "arguments": {"order_id": cancellation_target},
                            }
                        },
                        customer_id=customer_id,
                        session=db,
                        proposed_pending=None,
                        ticket_permission=ticket_permission,
                        ticket_already_created=False,
                        cancellation_requested=True,
                        cancellation_target=cancellation_target,
                    )
                    attempted_calls += 1
                    if result.data.get("proposal_refused"):
                        proposal_refusals.append(result.message)
                    if result.data.get("confirmation_required"):
                        proposal_eligibility = result.data.get("eligibility")
                        proposal_signature = result.data.get("signature")
                if lookup_tools <= {"list_requests", "get_request"}:
                    content = (
                        refund_status_reply(lookup_results, content, cleaned_message) or content
                    )
                elif lookup_tools <= {"list_orders", "get_order"}:
                    if attempted_calls < max_calls and needs_latest_order_list(
                        lookup_results, cleaned_message
                    ):
                        # Only an ordered customer-scoped list can establish the newest order.
                        notify("Checking your latest order…")
                        result, _ = execute_tool(
                            "list_orders", ListOrdersArgs(), customer_id=customer_id, session=db
                        )
                        attempted_calls += 1
                        lookup_results.append(result)
                    content = order_status_reply(lookup_results, cleaned_message) or content
                if proposal_refusals and proposed_pending is None and not actions:
                    content = " ".join(dict.fromkeys(proposal_refusals))
                reply = _finalize_reply(
                    content,
                    actions,
                    proposed_pending,
                    verified_reads=bool(proposal_refusals)
                    or any(result.ok for result in lookup_results),
                )
                if proposed_pending and proposal_eligibility:
                    reply = f"{proposal_eligibility}\n\n{reply}"
                break

            normalized_calls = [
                _normalize_tool_call_for_history(call, f"call_{attempted_calls + idx + 1}")
                for idx, call in enumerate(raw_tool_calls)
            ]
            lookup_tools.update(call["function"]["name"] for call in normalized_calls)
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
                    ticket_permission=ticket_permission,
                    ticket_already_created=any(
                        item.tool == "create_ticket" and item.result.ok for item in actions
                    ),
                    cancellation_requested=cancellation_requested,
                    cancellation_target=cancellation_target,
                    not_received_report=bool(_NOT_RECEIVED_REPORT.search(cleaned_message)),
                    non_order_cancellation=non_order_cancellation,
                    conversation_id=cleaned_conversation,
                    origin_message_id=user_msg.id,
                )
                if result.data.get("proposal_refused"):
                    proposal_refusals.append(result.message)
                if result.data.get("confirmation_required"):
                    proposal_eligibility = result.data.get("eligibility")
                    proposal_signature = result.data.get("signature")
                if name in {"list_requests", "get_request", "list_orders", "get_order"}:
                    lookup_results.append(result)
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
                if proposal_refusals and not actions:
                    reply = " ".join(dict.fromkeys(proposal_refusals))
                    break
                if lookup_tools <= {"list_requests", "get_request"}:
                    reply = (
                        "I couldn’t finish checking your requests in one turn. "
                        "No refund or ticket was created or changed. Give me a specific refund "
                        "or ticket number, or open Refunds & support tickets to see the list."
                    )
                    break
                # Exhaustion is not customer consent. Never turn arbitrary read
                # requests, malformed calls or model loops into new support tickets.
                if actions:
                    reply = " ".join(action.result.message for action in actions)
                    reply += " No further action was taken. Please retry if needed."
                else:
                    reply = (
                        "I could not complete your request within the allowed tool steps. "
                        "No refund or ticket was created or changed. Please try again or "
                        "explicitly ask for a support ticket if you’d like help from our team."
                    )
                break

        assistant_message = _persist_assistant_message(
            db,
            customer_id=customer_id,
            conversation_id=cleaned_conversation,
            reply=reply,
            sources=sources,
            actions=actions,
            proposed_pending=proposed_pending,
            preflight_signature=proposal_signature if proposed_pending else None,
        )
        return ChatResponse(
            reply=reply,
            sources=sources,
            actions=actions,
            pending_action_id=assistant_message.id if proposed_pending else None,
        )
