"""Render direct order-status answers from owned records, not model prose."""

import re
from datetime import UTC, datetime

from app.models import OrderStatus, utc_now
from app.schemas import OrderOut, Result

# Order tools also support refunds, cancellation and general customer questions.
# Only replace plain tracking/history replies, not mixed questions or clarifications.
_STATUS_QUERY = re.compile(
    r"\b(?:show|list|track|where|status|delivered|arrive|arrival|eta|latest|last|my orders)\b",
    re.IGNORECASE,
)
_MIXED_QUERY = re.compile(
    r"\b(?:refunds?|cancel|cancellation|tickets?|support|coupons?|policy|wrong|missing|"
    r"damaged|cold|explain|why|change|help|paid|prices?|total|fees?|items?|address|today|yesterday|between|before|after|since|week|month|year|compare|except|excluding|not|restaurant|from)\b",
    re.IGNORECASE,
)
_ORDER_IDS = re.compile(
    r"\borders?(?: number| id)?\s*(#?\d+(?:\s*(?:,|and|&)\s*#?\d+)*)",
    re.IGNORECASE,
)
_STATUS_FILTERS = {
    OrderStatus.PLACED: r"\bplaced\b",
    OrderStatus.PREPARING: r"\b(?:preparing|being prepared)\b",
    OrderStatus.ON_THE_WAY: r"\b(?:on the way|out for delivery)\b",
    OrderStatus.DELIVERED: r"\bdelivered\b",
    OrderStatus.CANCELLED: r"\b(?:cancelled|canceled)\b",
}
_LATEST = re.compile(r"\b(?:last|latest|newest|most recent) order\b", re.IGNORECASE)


def _format_time(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%d %b %Y, %H:%M")


def _delivery_time(order: OrderOut, now: datetime) -> str:
    if order.status == OrderStatus.DELIVERED:
        return (
            f"Delivered {_format_time(order.delivered_at)}"
            if order.delivered_at
            else "Delivery time unavailable"
        )
    if order.status == OrderStatus.CANCELLED:
        return "—"
    label = "ETA passed:" if order.eta < now else "Estimated:"
    return f"{label} {_format_time(order.eta)}"


def _cell(value: str) -> str:
    return " ".join(value.split()).replace("\\", "\\\\").replace("|", "\\|")


def _is_status_question(question: str) -> bool:
    return bool(
        re.search(r"\borders?\b", question, re.IGNORECASE)
        and _STATUS_QUERY.search(question)
        and not _MIXED_QUERY.search(question)
        and not re.search(
            r"\b(?:last|latest|recent) (?:\d+|two|three|four|five) orders\b",
            question,
            re.IGNORECASE,
        )
    )


def _requested_ids(question: str) -> set[int]:
    return {
        int(number)
        for group in _ORDER_IDS.findall(question)
        for number in re.findall(r"\d+", group)
    }


def needs_latest_order_list(reads: list[Result], question: str) -> bool:
    return bool(
        reads
        and _is_status_question(question)
        and _LATEST.search(question)
        and not _requested_ids(question)
        and not any(read.ok and "orders" in read.data for read in reads)
    )


def order_status_reply(reads: list[Result], question: str) -> str | None:
    if not reads or not _is_status_question(question):
        return None

    # An older individual lookup cannot establish which order is actually newest.
    if needs_latest_order_list(reads, question):
        return "I could not verify which order is latest. Please open Orders or try again."

    listed: dict[int, OrderOut] = {}
    selected: dict[int, OrderOut] = {}
    for read in reads:
        if not read.ok:
            continue
        if "orders" in read.data:
            listed.update(
                (order["id"], OrderOut.model_validate(order)) for order in read.data["orders"]
            )
        elif "order" in read.data:
            order = OrderOut.model_validate(read.data["order"])
            selected[order.id] = order

    # An explicit order ID or latest-order question may not return unrelated orders.
    all_orders = {**listed, **selected}
    requested_ids = _requested_ids(question)
    has_list = any(read.ok and "orders" in read.data for read in reads)
    missing_note = ""
    if requested_ids:
        missing_ids = requested_ids - all_orders.keys()
        if missing_ids:
            nums = ", ".join(f"#{key}" for key in sorted(missing_ids))
            confirmed_missing = {
                read.data.get("order_id")
                for read in reads
                if not read.ok and read.data.get("error") == "order_not_found"
            }
            if has_list or missing_ids <= confirmed_missing:
                missing_note = f"Order {nums} was not found."
            else:
                missing_note = f"I could not verify order {nums}. Please open Orders or try again."
        rows = [order for order in all_orders.values() if order.id in requested_ids]
    elif _LATEST.search(question) and all_orders:
        rows = [max(all_orders.values(), key=lambda order: (order.placed_at, order.id))]
    elif has_list and re.search(r"\b(?:orders|list|all)\b", question, re.IGNORECASE):
        rows = list(all_orders.values())
        if re.search(r"\borders\b", question, re.IGNORECASE):
            statuses = {
                status
                for status, pattern in _STATUS_FILTERS.items()
                if re.search(pattern, question, re.IGNORECASE)
            }
            if statuses:
                rows = [order for order in rows if order.status in statuses]
    else:
        rows = list((selected or listed).values())

    if not rows:
        return missing_note or (
            reads[-1].message
            if not has_list and not reads[-1].ok
            else "You have no matching orders."
        )
    now = utc_now()
    note = f"\n\n{missing_note}" if missing_note else ""
    if len(rows) == 1:
        order = rows[0]
        status = order.status.value.replace("_", " ")
        reply = f"Order **#{order.id}** from {_cell(order.restaurant)} is **{status}**."
        if order.status != OrderStatus.CANCELLED:
            timing = _delivery_time(order, now)
            has_time = order.status != OrderStatus.DELIVERED or order.delivered_at is not None
            zone = " UTC" if has_time else ""
            reply += f" {timing}{zone}."
        return (
            f"{reply} Total: **₹{order.total:,}**.\n\nLive courier location is unavailable.{note}"
        )

    table = [
        "| Order | Restaurant | Status | Total | Delivery time (UTC) |",
        "| --- | --- | --- | ---: | --- |",
    ]
    for order in rows:
        status = order.status.value.replace("_", " ")
        table.append(
            f"| #{order.id} | {_cell(order.restaurant)} | {status} | "
            f"₹{order.total:,} | {_delivery_time(order, now)} |"
        )
    return "\n".join(table) + f"\n\nLive courier location is unavailable.{note}"
