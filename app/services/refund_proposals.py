"""Customer-bound refund proposals and atomic, idempotent execution."""

import re
import secrets
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import session_scope
from app.models import Order, RefundProposal, utc_now
from app.schemas import RefundReason
from app.services.auth import hash_token
from app.services.orders import OrderNotFoundError, _get_owned_order, _is_valid_id
from app.services.refunds import (
    RefundEvaluation,
    _evaluate_refund,
    _execute_refund,
    _to_utc,
    _validate_item_ids,
)


def _snapshot(order: Order, item_ids: list[int]) -> dict:
    def timestamp(value):
        return _to_utc(value).isoformat() if value is not None else None

    return {
        "status": order.status.value,
        "delivered_at": timestamp(order.delivered_at),
        "eta": timestamp(order.eta),
        "delivery_fee": order.delivery_fee,
        "items": [
            {"id": item.id, "name": item.name, "price": item.price, "qty": item.qty}
            for item in sorted(order.items, key=lambda item: item.id)
            if item.id in item_ids
        ],
    }


def _guided_evaluation(db, order, reason, item_ids, now):
    # Guided requests validate even optional item IDs before offering a handoff.
    _, error = _validate_item_ids(item_ids, order, required=False)
    if error:
        return RefundEvaluation("ineligible", error)
    return _evaluate_refund(db, order=order, reason=reason, item_ids=item_ids, now=now)


def create_refund_preview(
    customer_id: int,
    order_id: int,
    reason: RefundReason | str,
    item_ids: list[int] | None = None,
    *,
    session: Session | None = None,
    now: datetime | None = None,
    ttl_seconds: int | None = None,
) -> dict:
    reference = _to_utc(now or utc_now())
    ttl = get_settings().refund_proposal_ttl_seconds if ttl_seconds is None else ttl_seconds
    if not 60 <= ttl <= 3600:
        raise ValueError("Proposal lifetime must be between 60 and 3600 seconds")
    reason = RefundReason(reason)
    with session_scope(session) as db:
        order = _get_owned_order(db, customer_id, order_id, for_update=True)
        if order is None:
            raise OrderNotFoundError("Order not found.")
        # Validate before normalization so invalid IDs cannot be coerced to real IDs.
        raw = item_ids or []
        normalized = (
            sorted(set(raw))
            if isinstance(raw, (list, tuple)) and all(_is_valid_id(value) for value in raw)
            else raw
        )
        _, error = _validate_item_ids(normalized, order, required=False)
        ids = normalized if error is None else []
        evaluation = (
            RefundEvaluation("ineligible", error)
            if error
            else _guided_evaluation(db, order, reason, ids, reference)
        )
        preview = {
            "order_id": order.id,
            "reason": reason.value,
            "item_ids": ids,
            "outcome": evaluation.outcome,
            "message": evaluation.message,
            "amount": evaluation.amount,
            "refund_status": evaluation.refund_status,
            "proposal": None,
        }
        if evaluation.outcome == "ineligible":
            return preview
        token = secrets.token_urlsafe(32)
        expires = reference + timedelta(seconds=ttl)
        db.add(
            RefundProposal(
                token_hash=hash_token(token),
                customer_id=customer_id,
                order_id=order.id,
                reason=reason.value,
                item_ids_json=ids,
                evaluation_json=evaluation.signature(),
                order_snapshot_json=_snapshot(order, ids),
                explanation=evaluation.message,
                status="open",
                created_at=reference,
                expires_at=expires,
            )
        )
        db.flush()
        preview["proposal"] = {"token": token, "expires_at": expires.isoformat()}
        return preview


def confirm_refund_proposal(
    customer_id: int,
    proposal_token: str,
    *,
    session: Session | None = None,
    now: datetime | None = None,
) -> tuple[int, dict]:
    missing = (404, {"detail": "Refund proposal not found."})
    if not isinstance(proposal_token, str) or not re.fullmatch(
        r"[A-Za-z0-9_-]{43}", proposal_token
    ):
        return missing
    with session_scope(session) as db:
        stmt = select(RefundProposal).where(
            RefundProposal.token_hash == hash_token(proposal_token),
            RefundProposal.customer_id == customer_id,
        )
        proposal = db.scalar(stmt)
        if proposal is None:
            return missing
        # Every write takes Order then Proposal, including competing tokens.
        order = _get_owned_order(db, customer_id, proposal.order_id, for_update=True)
        if order is None:
            return missing
        locked = stmt.execution_options(populate_existing=True)
        if db.get_bind().dialect.name == "postgresql":
            locked = locked.with_for_update()
        proposal = db.scalar(locked)
        if proposal.status == "consumed":
            return 200, {
                "proposal_status": "consumed",
                "replayed": True,
                "result": proposal.result_json,
            }
        if proposal.status == "stale":
            return 409, {"detail": "Refund proposal changed. Check eligibility again."}
        # Read the clock after acquiring locks: lock waits must not extend the lifetime/window.
        reference = _to_utc(now or utc_now())
        if proposal.status == "expired" or proposal.expires_at <= reference:
            proposal.status = "expired"
            db.flush()
            return 410, {"detail": "Refund proposal expired. Check eligibility again."}
        reason = RefundReason(proposal.reason)
        evaluation = _guided_evaluation(db, order, reason, proposal.item_ids_json, reference)
        if (
            evaluation.signature() != proposal.evaluation_json
            or _snapshot(order, proposal.item_ids_json) != proposal.order_snapshot_json
        ):
            proposal.status = "stale"
            db.flush()
            return 409, {"detail": "Refund proposal changed. Check eligibility again."}
        try:
            with db.begin_nested():
                result = _execute_refund(
                    db,
                    order=order,
                    reason=reason,
                    evaluation=evaluation,
                    now=reference,
                )
        except IntegrityError:
            proposal.status = "stale"
            db.flush()
            return 409, {"detail": "Refund proposal changed. Check eligibility again."}
        # Retire competing proposals, including handoffs that do not change the order.
        db.execute(
            update(RefundProposal)
            .where(
                RefundProposal.order_id == order.id,
                RefundProposal.customer_id == customer_id,
                RefundProposal.id != proposal.id,
                RefundProposal.status == "open",
            )
            .values(status="stale")
        )
        proposal.status = "consumed"
        proposal.confirmed_at = reference
        proposal.result_refund_id = result.data.get("refund_id")
        proposal.result_ticket_id = result.data.get("ticket_id")
        proposal.result_json = result.model_dump(mode="json")
        db.flush()
        return 200, {
            "proposal_status": "consumed",
            "replayed": False,
            "result": proposal.result_json,
        }
