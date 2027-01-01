"""Ground refund status in customer-owned records; the demo never moves money."""

import re

from app.schemas import Result

# On mixed ticket/refund questions keep the model's explanation unless it introduces
# foreign currency or implies an actual payout; never just relabel an invented figure.
_UNSUPPORTED_PAYOUT = re.compile(
    r"\$|\b(?:USD|dollars?|paid|credited|disbursed)\b|original payment method|"
    r"\b(?:will be|was|has been) (?:processed|sent|transferred|deposited)\b",
    re.IGNORECASE,
)


def refund_status_reply(reads: list[Result], draft: str | None) -> str | None:
    if not reads:
        return None
    last = reads[-1]
    if not last.ok:
        return last.message if last.data.get("simulated_refunds") else None
    if not any(read.data.get("simulated_refunds") for read in reads):
        return None

    # A detail lookup narrows earlier search pages; separate requested details are retained.
    details = [read.data for read in reads if read.ok and "kind" in read.data]
    pages = [row for read in reads if read.ok for row in read.data.get("items", [])]
    mixed = any(row["kind"] == "ticket" for row in pages + details)
    if mixed and not _UNSUPPORTED_PAYOUT.search(draft or ""):
        return None

    rows = details if "kind" in last.data else pages
    if not rows:
        return "No matching refund records."
    unique = {(row["kind"], row["id"]): row for row in rows}
    refund_rows = [row for row in unique.values() if row["kind"] == "refund"]
    reply = []
    if len(refund_rows) > 1:
        table = ["| Refund | Order | Amount | Status |", "| --- | --- | ---: | --- |"]
        for row in refund_rows:
            label = _status_label(row["status"])
            table.append(f"| #{row['id']} | #{row['order_id']} | ₹{row['amount']:,} | {label} |")
        reply.append("\n".join(table))
    elif refund_rows:
        row = refund_rows[0]
        reply.append(
            f"Refund #{row['id']} for order #{row['order_id']}: **₹{row['amount']:,}**, "
            f"{_status_label(row['status'])}."
        )
    for row in unique.values():
        if row["kind"] == "ticket":
            line = f"Ticket #{row['id']}: {row['status']}."
            if row.get("replies"):
                line += f" Latest public reply: {row['replies'][-1]['body']}"
            reply.append(line)
    if last.data.get("kind") == "refund" and len(unique) == 1:
        reply.append(f"Reason: {last.data['reason'].replace('_', ' ')}.")
        for event in last.data["events"]:
            reply.append(f"{event['created_at'][:10]}: {event['kind']} ({event['status']}).")
        if last.data["legacy_history"] or last.data["earlier_events_omitted"]:
            reply.append("This is a partial history.")
    if last.data.get("next_cursor"):
        reply.append("There are more requests on the next page.")
    reply.append("These are simulated refunds. No money is transferred.")
    return "\n\n".join(reply)


def _status_label(status: str) -> str:
    return "pending team review" if status == "pending" else status
