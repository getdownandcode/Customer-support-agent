"""Conservative authorization for direct ticket creation; ambiguity requires confirmation."""

import re
from typing import Literal

TicketIntent = Literal["requested", "declined", "ambiguous"]

# Direct requests can be polite questions or imperative statements. Mere references
# to a ticket/human, hypothetical examples and status questions do not grant consent.
_PREFIX = r"(?:(?:can|could|would) you |i (?:want|need|would like) (?:you )?to )?(?:please )?"
_TICKET = r"(?:a (?:new )?|new )?(?:support )?ticket\b"
_HUMAN = (
    r"(?:a |the )?(?:human(?: agent)?|real person|support agent|customer support|representative)\b"
)
_DIRECT = re.compile(
    rf"^(?:please )?{_PREFIX}(?:(?:create|open|raise|file|submit) {_TICKET}|"
    rf"(?:talk|speak|chat) (?:to|with) {_HUMAN}|"
    rf"(?:connect|transfer|put) me (?:through )?(?:to|with) {_HUMAN}|"
    rf"escalate (?:this|my issue) to {_HUMAN})"
    r"|^i (?:need|want|would like) (?:a (?:new )?)?"
    r"(?:ticket|support ticket|human(?: agent)?|help from a human)\b"
)
_DECLINED = re.compile(
    r"\b(?:do not|don['’]t|never|without) (?:please )?(?:create|open|raise|file|submit)\b"
    r"|\b(?:no|without) (?:new |support )?tickets?\b"
    r"|\b(?:do not|don['’]t) (?:want|need) (?:a )?(?:support )?ticket\b"
)


def ticket_intent(message: str) -> TicketIntent:
    text = " ".join(message.casefold().split())
    if _DECLINED.search(text):
        return "declined"
    text = re.sub(r"^yes[, ]+\s*", "", text)
    if text.rstrip(".!?") in {"human", "human agent", "human please", "support agent"}:
        return "requested"
    clauses = [text, *re.split(r"[.;!?]\s+|,\s+please ", text)[1:]]
    if any(_DIRECT.match(clause.strip()) for clause in clauses):
        return "requested"
    return "ambiguous"
