import json
import logging
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy.exc import (
    DataError,
    DisconnectionError,
    IntegrityError,
    InterfaceError,
    OperationalError,
    PendingRollbackError,
    StatementError,
)
from sqlalchemy.orm import Session

from app.rag import search as rag_search
from app.schemas import OrderOut, RequestKind, RequestStatus, Result, Source, TicketOut
from app.services import orders as orders_service
from app.services import refunds as refunds_service
from app.services import requests as requests_service
from app.services import tickets as tickets_service

logger = logging.getLogger(__name__)

MUTATING_TOOLS = frozenset({"cancel_order", "request_refund"})
ACTION_RESULT_TOOLS = frozenset({"cancel_order", "request_refund", "create_ticket"})

ReasonLiteral = Literal["missing", "wrong", "damaged", "cold", "late", "not_arrived"]

FATAL_DB_ERRORS = (DisconnectionError, InterfaceError, OperationalError, PendingRollbackError)
RECOVERABLE_DB_ERRORS = (IntegrityError, DataError, StatementError)
TOOL_RUNTIME_ERRORS = (
    ValueError,
    LookupError,
    RuntimeError,
    OSError,
    TimeoutError,
    ValidationError,
)


class _StrictArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SearchDocsArgs(_StrictArgs):
    query: str = Field(min_length=1, max_length=500)
    k: int = Field(default=4, ge=1, le=8)

    @field_validator("query")
    @classmethod
    def require_nonblank_query(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("query must not be blank")
        return cleaned


class ListOrdersArgs(_StrictArgs):
    pass


class GetOrderArgs(_StrictArgs):
    order_id: int = Field(ge=1)


class ListRequestsArgs(_StrictArgs):
    kind: RequestKind | None = None
    filter_status: RequestStatus | None = None
    limit: int = Field(default=5, ge=1, le=10)
    cursor: str | None = Field(default=None, min_length=1, max_length=512)


class GetRequestArgs(_StrictArgs):
    kind: RequestKind
    request_id: int = Field(ge=1, le=2_147_483_647)


class CancelOrderArgs(_StrictArgs):
    order_id: int = Field(ge=1)


class RequestRefundArgs(_StrictArgs):
    order_id: int = Field(ge=1)
    reason: ReasonLiteral
    item_ids: list[int] = Field(default_factory=list)

    @field_validator("item_ids")
    @classmethod
    def validate_item_ids(cls, value: list[int]) -> list[int]:
        seen: set[int] = set()
        for item_id in value:
            if item_id < 1:
                raise ValueError("item_ids must contain positive integers")
            if item_id in seen:
                raise ValueError("item_ids must not contain duplicates")
            seen.add(item_id)
        return value


class CreateTicketArgs(_StrictArgs):
    summary: str = Field(min_length=1, max_length=500)
    order_id: int | None = Field(default=None, ge=1)

    @field_validator("summary")
    @classmethod
    def require_nonblank_summary(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("summary must not be blank")
        return cleaned


TOOL_ARG_MODELS: dict[str, type[_StrictArgs]] = {
    "search_docs": SearchDocsArgs,
    "list_orders": ListOrdersArgs,
    "get_order": GetOrderArgs,
    "list_requests": ListRequestsArgs,
    "get_request": GetRequestArgs,
    "cancel_order": CancelOrderArgs,
    "request_refund": RequestRefundArgs,
    "create_ticket": CreateTicketArgs,
}

TOOL_DESCRIPTIONS: dict[str, str] = {
    "search_docs": "Search QuickBite policy documents for relevant sections.",
    "list_orders": "List the current customer's orders, newest first.",
    "get_order": "Get details for one order belonging to the current customer.",
    "list_requests": (
        "Read this customer's existing refunds and tickets, newest first. "
        "Use next_cursor with unchanged filters for the next page."
    ),
    "get_request": (
        "Read the recorded status, latest events and public replies for one existing "
        "refund or support ticket. Use its request ID, not the order ID."
    ),
    "cancel_order": (
        "Propose cancelling an order. Requires explicit user confirmation "
        "in a subsequent turn before the backend executes it."
    ),
    "request_refund": (
        "Propose a refund request. Amounts and approval are decided in code. "
        "Requires explicit user confirmation in a subsequent turn before executing."
    ),
    "create_ticket": "Create a support ticket for a human agent.",
}


def _strip_titles(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _strip_titles(v) for k, v in node.items() if k != "title"}
    if isinstance(node, list):
        return [_strip_titles(item) for item in node]
    return node


def _build_tool_schemas() -> list[dict[str, Any]]:
    schemas: list[dict[str, Any]] = []
    for name, model in TOOL_ARG_MODELS.items():
        parameters = _strip_titles(model.model_json_schema())
        parameters.setdefault("properties", {})
        parameters["additionalProperties"] = False
        schemas.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": TOOL_DESCRIPTIONS[name],
                    "parameters": parameters,
                },
            }
        )
    return schemas


TOOL_SCHEMAS: list[dict[str, Any]] = _build_tool_schemas()


def _reject_nonstandard_json_constant(token: str) -> Any:
    raise ValueError(f"Unsupported JSON constant: {token}")


def parse_tool_arguments(raw_arguments: Any) -> tuple[dict[str, Any] | None, str | None]:
    """Parse raw OpenAI tool call arguments into a JSON object dict."""
    if isinstance(raw_arguments, dict):
        return raw_arguments, None
    if not isinstance(raw_arguments, str):
        return None, "Tool arguments must be a JSON object string."
    try:
        parsed = json.loads(raw_arguments, parse_constant=_reject_nonstandard_json_constant)
    except (json.JSONDecodeError, ValueError):
        return None, "Tool arguments contained invalid JSON."
    if not isinstance(parsed, dict):
        return None, "Tool arguments must decode to a JSON object."
    return parsed, None


def validate_tool_arguments(
    tool_name: str, arguments: dict[str, Any]
) -> tuple[_StrictArgs | None, Result | None]:
    """Strictly validate tool name and arguments against the allowed schema."""
    model = TOOL_ARG_MODELS.get(tool_name)
    if model is None:
        return None, Result(
            ok=False,
            message=f"Unknown tool '{tool_name}'.",
            data={"error": "unknown_tool"},
        )
    try:
        return model.model_validate(arguments), None
    except ValidationError as exc:
        issues = []
        for err in exc.errors():
            loc = ".".join(str(part) for part in err.get("loc", ())) or "arguments"
            issues.append(f"{loc}: {err.get('msg', 'invalid value')}")
        return None, Result(
            ok=False,
            message=f"Invalid arguments for '{tool_name}': {'; '.join(issues)}.",
            data={"error": "invalid_arguments"},
        )


def _link_ticket_origin(
    ticket_id: object,
    customer_id: int,
    conversation_id: str | None,
    origin_message_id: int | None,
    session: Session,
) -> None:
    if isinstance(ticket_id, int) and conversation_id is not None and origin_message_id is not None:
        tickets_service.link_ticket_origin(
            ticket_id,
            customer_id,
            conversation_id,
            origin_message_id,
            session=session,
        )


def _dispatch_tool(
    tool_name: str,
    validated_args: _StrictArgs,
    *,
    customer_id: int,
    session: Session,
    conversation_id: str | None = None,
    origin_message_id: int | None = None,
    preflight: bool = False,
    lock_order: bool = False,
) -> tuple[Result, list[Source]]:
    if tool_name == "search_docs":
        assert isinstance(validated_args, SearchDocsArgs)
        raw_sources = rag_search.search_docs(
            validated_args.query, validated_args.k, session=session
        )
        sources = [Source.model_validate(item) for item in raw_sources]
        return (
            Result(
                ok=True,
                message=f"Found {len(sources)} policy sections.",
                data={"sources": [source.model_dump(mode="json") for source in sources]},
            ),
            sources,
        )

    if tool_name == "list_orders":
        orders = orders_service.list_orders(customer_id, session=session)
        serialized = [OrderOut.model_validate(order).model_dump(mode="json") for order in orders]
        return (
            Result(
                ok=True,
                message=f"Found {len(serialized)} orders.",
                data={"orders": serialized, "currency": "INR"},
            ),
            [],
        )

    if tool_name == "get_order":
        assert isinstance(validated_args, GetOrderArgs)
        order = orders_service.get_order(customer_id, validated_args.order_id, session=session)
        order_data = OrderOut.model_validate(order).model_dump(mode="json")
        return (
            Result(
                ok=True,
                message=f"Loaded order {order_data['id']}.",
                data={"order": order_data, "currency": "INR"},
            ),
            [],
        )

    if tool_name == "list_requests":
        assert isinstance(validated_args, ListRequestsArgs)
        page = requests_service.list_requests(
            customer_id,
            kind=validated_args.kind,
            status=validated_args.filter_status,
            cursor=validated_args.cursor,
            limit=validated_args.limit,
            session=session,
        )
        data = page.model_dump(mode="json")
        data["lookup"] = validated_args.model_dump(mode="json")
        if validated_args.kind == "refund" or any(record.kind == "refund" for record in page.items):
            data.update(currency="INR", simulated_refunds=True)
        return Result(ok=True, message="Loaded request page.", data=data), []

    if tool_name == "get_request":
        assert isinstance(validated_args, GetRequestArgs)
        detail = requests_service.get_request(
            customer_id, validated_args.kind, validated_args.request_id, session=session
        )
        # Cap context for long threads. Tell the model exactly what the preview omits.
        data = detail.model_dump(mode="json", exclude={"events", "replies"})
        for key, records in (("events", detail.events), ("replies", detail.replies)):
            data[key] = [entry.model_dump(mode="json") for entry in records[-3:]]
            data[f"earlier_{key}_omitted"] = max(0, len(records) - 3)
        if detail.kind == "refund":
            data.update(currency="INR", simulated_refunds=True)
        return Result(ok=True, message="Loaded request.", data=data), []

    if tool_name == "cancel_order":
        assert isinstance(validated_args, CancelOrderArgs)
        if preflight:
            return orders_service.check_cancellation(
                customer_id, validated_args.order_id, session=session, for_update=lock_order
            ), []
        raw_result = orders_service.cancel_order(
            customer_id, validated_args.order_id, session=session
        )
        return Result.model_validate(raw_result), []

    if tool_name == "request_refund":
        assert isinstance(validated_args, RequestRefundArgs)
        if preflight:
            return refunds_service.check_refund_eligibility(
                customer_id,
                validated_args.order_id,
                validated_args.reason,
                validated_args.item_ids,
                session=session,
                for_update=lock_order,
            ), []
        result = Result.model_validate(
            refunds_service.request_refund(
                customer_id,
                validated_args.order_id,
                validated_args.reason,
                validated_args.item_ids,
                session=session,
            )
        )
        _link_ticket_origin(
            result.data.get("ticket_id"),
            customer_id,
            conversation_id,
            origin_message_id,
            session,
        )
        return result, []

    if tool_name == "create_ticket":
        assert isinstance(validated_args, CreateTicketArgs)
        ticket = tickets_service.create_ticket(
            customer_id,
            validated_args.summary,
            validated_args.order_id,
            session=session,
        )
        _link_ticket_origin(
            ticket.id,
            customer_id,
            conversation_id,
            origin_message_id,
            session,
        )
        ticket_data = TicketOut.model_validate(ticket).model_dump(mode="json")
        return (
            Result(
                ok=True,
                message=f"Created support ticket #{ticket_data['id']}.",
                data={"ticket": ticket_data, "ticket_id": ticket_data["id"]},
            ),
            [],
        )

    return (
        Result(
            ok=False,
            message=f"Unknown tool '{tool_name}'.",
            data={"error": "unknown_tool"},
        ),
        [],
    )


def execute_tool(
    tool_name: str,
    validated_args: _StrictArgs,
    *,
    customer_id: int,
    session: Session,
    conversation_id: str | None = None,
    origin_message_id: int | None = None,
    preflight: bool = False,
    lock_order: bool = False,
) -> tuple[Result, list[Source]]:
    """Execute a tool, or read-only preflight for a proposed cancellation/refund."""
    if preflight and tool_name not in MUTATING_TOOLS:
        raise ValueError("Preflight only supports cancellation or refund.")
    try:
        with session.begin_nested():
            return _dispatch_tool(
                tool_name,
                validated_args,
                customer_id=customer_id,
                session=session,
                conversation_id=conversation_id,
                origin_message_id=origin_message_id,
                preflight=preflight,
                lock_order=lock_order,
            )
    except requests_service.RequestNotFoundError:
        # The requested kind is known even when the record is absent or belongs to someone else.
        data = {"error": "request_not_found"}
        if isinstance(validated_args, GetRequestArgs) and validated_args.kind == "refund":
            data["simulated_refunds"] = True
        return Result(ok=False, message="Request not found.", data=data), []
    except requests_service.InvalidCursorError:
        return Result(
            ok=False, message="Invalid request cursor.", data={"error": "invalid_cursor"}
        ), []
    except orders_service.OrderNotFoundError:
        order_id = getattr(validated_args, "order_id", None)
        label = f"Order {order_id}" if order_id is not None else "Requested order"
        return (
            Result(
                ok=False,
                message=f"{label} was not found.",
                data={"error": "order_not_found", "order_id": order_id},
            ),
            [],
        )
    except FATAL_DB_ERRORS:
        raise
    except RECOVERABLE_DB_ERRORS + TOOL_RUNTIME_ERRORS as error:
        # SQLAlchemy exceptions can include bound customer text; log the class only.
        logger.warning("Tool '%s' failed (%s).", tool_name, type(error).__name__)
        return (
            Result(
                ok=False,
                message=f"The '{tool_name}' tool could not complete right now.",
                data={"error": "service_error"},
            ),
            [],
        )
