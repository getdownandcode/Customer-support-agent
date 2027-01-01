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


# Ordinary request status is just a record lookup. Explain the demo limitation
# when the customer's question is about receiving money or the payout timeline.
_PAYOUT_QUESTION = re.compile(
    r"\b(?:bank|payment|payout|paid|credit(?:ed)?|transfer(?:red|s)?|deposited|disbursed|sent|"
    r"processed|processing|"
    r"money|cash|timeline|timing|timeframe|when|how long)\b"
    r"|\b(?:received?|get|got) (?:my |the )?refund\b"
    r"|\brefund (?:arrived|reached|gone through|go through)\b",
    re.IGNORECASE,
)
REFUND_DISCLOSURE = "These are simulated refunds. No money is transferred."


def _latest_request_pages(reads: list[Result], kind: str) -> list[dict]:
    """Follow only the newest compatible query's exact cursor chain."""
    pages = [
        read.data
        for read in reads
        if read.ok and "items" in read.data and read.data["lookup"]["kind"] in (None, kind)
    ]
    if not pages:
        return []
    chain = [pages[-1]]
    lookup = pages[-1]["lookup"]
    cursor = lookup["cursor"]
    for page in reversed(pages[:-1]):
        if cursor is None:
            break
        earlier = page["lookup"]
        if (
            page["next_cursor"] == cursor
            and earlier["kind"] == lookup["kind"]
            and earlier["filter_status"] == lookup["filter_status"]
            and earlier["cursor"] != cursor
        ):
            chain.append(page)
            cursor = earlier["cursor"]
    return list(reversed(chain))


def _current_records(reads: list[Result], kind: str, question: str) -> tuple[list[dict], bool]:
    pages = _latest_request_pages(reads, kind)
    ids = {
        int(value)
        for group in re.findall(
            rf"\b{kind}s?\s*(#?\d+(?:\s*(?:,|and|&)\s*#?\d+)*)",
            question,
            re.IGNORECASE,
        )
        for value in re.findall(r"\d+", group)
    }
    page_ids = {row["id"] for page in pages for row in page["items"] if row["kind"] == kind}
    page_refs = {id(page) for page in pages}
    records = {}
    # Prefer the newest snapshot; older detail can enrich matching current rows only.
    for read in reads:
        data = read.data
        if not read.ok:
            continue
        if id(data) in page_refs:
            for row in data["items"]:
                if row["kind"] != kind:
                    continue
                previous = records.get(row["id"], {})
                if previous.get("status") == row["status"]:
                    row = {**previous, **row}
                records[row["id"]] = row
        elif data.get("kind") == kind and (
            not pages or data["id"] in page_ids or data["id"] in ids
        ):
            records[data["id"]] = data
    if ids:
        return [row for key, row in records.items() if key in ids], False

    if kind == "refund" and re.search(
        r"\b(?:pending|approved|rejected) refunds\b|\brefunds (?:that are|with status|which are)\b",
        question,
        re.IGNORECASE,
    ):
        statuses = {
            status
            for status in ("pending", "approved", "rejected")
            if re.search(rf"\b{status}\b", question, re.IGNORECASE)
        }
        if statuses:
            records = {key: row for key, row in records.items() if row["status"] in statuses}
    return list(records.values()), bool(pages and pages[-1]["next_cursor"])


def refund_status_reply(reads: list[Result], draft: str | None, question: str) -> str | None:
    if not reads:
        return None
    payout_question = bool(_PAYOUT_QUESTION.search(question))
    last = reads[-1]
    if not last.ok:
        if not last.data.get("simulated_refunds"):
            return None
        return f"{last.message}\n\n{REFUND_DISCLOSURE}" if payout_question else last.message
    if not any(read.data.get("simulated_refunds") for read in reads):
        return None

    refund_requested = bool(re.search(r"\brefunds?\b", question, re.IGNORECASE))
    ticket_requested = bool(re.search(r"\b(?:tickets?|support)\b", question, re.IGNORECASE))
    if ticket_requested and not refund_requested:
        return None
    # Preserve meaningful combined answers, but never allow invented bank payouts.
    refund_rows, more_refunds = _current_records(reads, "refund", question)
    ticket_rows, more_tickets = _current_records(reads, "ticket", question)
    if not refund_requested or ticket_requested:
        if ticket_rows and not payout_question and not _UNSUPPORTED_PAYOUT.search(draft or ""):
            return None
    else:
        ticket_rows, more_tickets = [], False

    if not refund_rows and not ticket_rows:
        message = "No matching refund records."
        return f"{message}\n\n{REFUND_DISCLOSURE}" if payout_question else message
    rows = refund_rows + ticket_rows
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
    for row in ticket_rows:
        line = f"Ticket #{row['id']}: {row['status']}."
        if row.get("replies"):
            line += f" Latest public reply: {row['replies'][-1]['body']}"
        reply.append(line)
    if len(rows) == 1 and refund_rows and "events" in refund_rows[0]:
        detail = refund_rows[0]
        reply.append(f"Reason: {detail['reason'].replace('_', ' ')}.")
        for event in detail["events"]:
            reply.append(f"{event['created_at'][:10]}: {event['kind']} ({event['status']}).")
        if detail["legacy_history"] or detail["earlier_events_omitted"]:
            reply.append("This is a partial history.")
    if more_refunds or more_tickets:
        reply.append("There are more requests on the next page.")
    if payout_question:
        reply.append(REFUND_DISCLOSURE)
    return "\n\n".join(reply)


def _status_label(status: str) -> str:
    return "pending team review" if status == "pending" else status
