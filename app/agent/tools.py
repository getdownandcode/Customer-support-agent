import json
import logging
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy.orm import Session

from app.rag import search as rag_search
from app.schemas import OrderOut, Result, Source, TicketOut
from app.services import orders as orders_service
from app.services import refunds as refunds_service
from app.services import tickets as tickets_service

logger = logging.getLogger(__name__)

MUTATING_TOOLS = frozenset({"cancel_order", "request_refund"})
ACTION_RESULT_TOOLS = frozenset({"cancel_order", "request_refund", "create_ticket"})

ReasonLiteral = Literal["missing", "wrong", "damaged", "cold", "late", "not_arrived"]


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
    "cancel_order": CancelOrderArgs,
    "request_refund": RequestRefundArgs,
    "create_ticket": CreateTicketArgs,
}

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_docs",
            "description": "Search QuickBite policy documents for relevant sections.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "minLength": 1, "maxLength": 500},
                    "k": {"type": "integer", "minimum": 1, "maximum": 8, "default": 4},
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_orders",
            "description": "List the current customer's orders, newest first.",
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_order",
            "description": "Get details for one order belonging to the current customer.",
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "integer", "minimum": 1},
                },
                "required": ["order_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "cancel_order",
            "description": (
                "Propose cancelling an order. Requires explicit user confirmation "
                "in a subsequent turn before the backend executes it."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "integer", "minimum": 1},
                },
                "required": ["order_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "request_refund",
            "description": (
                "Propose a refund request. Amounts and approval are decided in code. "
                "Requires explicit user confirmation in a subsequent turn before executing."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "order_id": {"type": "integer", "minimum": 1},
                    "reason": {
                        "type": "string",
                        "enum": ["missing", "wrong", "damaged", "cold", "late", "not_arrived"],
                    },
                    "item_ids": {
                        "type": "array",
                        "items": {"type": "integer", "minimum": 1},
                        "default": [],
                    },
                },
                "required": ["order_id", "reason"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_ticket",
            "description": "Create a support ticket for a human agent.",
            "parameters": {
                "type": "object",
                "properties": {
                    "summary": {"type": "string", "minLength": 1, "maxLength": 500},
                    "order_id": {"type": ["integer", "null"], "minimum": 1},
                },
                "required": ["summary"],
                "additionalProperties": False,
            },
        },
    },
]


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
) -> tuple[
    _StrictArgs | None,
    Result | None,
]:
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


def execute_tool(
    tool_name: str,
    validated_args: _StrictArgs,
    *,
    customer_id: int,
    session: Session,
) -> tuple[Result, list[Source]]:
    """Execute one validated tool with the server-injected customer_id."""
    try:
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
            serialized = [
                OrderOut.model_validate(order).model_dump(mode="json") for order in orders
            ]
            return (
                Result(
                    ok=True,
                    message=f"Found {len(serialized)} orders.",
                    data={"orders": serialized},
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
                    data={"order": order_data},
                ),
                [],
            )

        if tool_name == "cancel_order":
            assert isinstance(validated_args, CancelOrderArgs)
            raw_result = orders_service.cancel_order(
                customer_id, validated_args.order_id, session=session
            )
            return Result.model_validate(raw_result), []

        if tool_name == "request_refund":
            assert isinstance(validated_args, RequestRefundArgs)
            raw_result = refunds_service.request_refund(
                customer_id,
                validated_args.order_id,
                validated_args.reason,
                validated_args.item_ids,
                session=session,
            )
            return Result.model_validate(raw_result), []

        if tool_name == "create_ticket":
            assert isinstance(validated_args, CreateTicketArgs)
            ticket = tickets_service.create_ticket(
                customer_id,
                validated_args.summary,
                validated_args.order_id,
                session=session,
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
    except orders_service.OrderNotFoundError:
        order_id = getattr(validated_args, "order_id", None)
        label = f"Order {order_id}" if order_id is not None else "Requested order"
        return (
            Result(
                ok=False,
                message=f"{label} was not found.",
                data={"error": "order_not_found"},
            ),
            [],
        )
    except (ValueError, LookupError, RuntimeError, OSError, TimeoutError, ValidationError):
        logger.exception("Tool '%s' failed while serving customer %s", tool_name, customer_id)
        return (
            Result(
                ok=False,
                message=f"The '{tool_name}' tool could not complete right now.",
                data={"error": "service_error"},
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
