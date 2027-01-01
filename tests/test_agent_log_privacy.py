"""Recoverable tool failures must not log bound user text or DB exception details."""

import logging

from sqlalchemy.exc import StatementError

from app.agent.tools import CreateTicketArgs, execute_tool
from app.services import tickets

SECRET = "SYNTHETIC_PRIVATE_TEXT_NEVER_LOG"


def _fail_write(*args, **kwargs):
    raise StatementError(
        "Write rejected",
        "INSERT INTO tickets (summary) VALUES (:summary)",
        {"summary": SECRET},
        ValueError(f"Invalid text: {SECRET}"),
    )


def test_tool_failure_logs_only_safe_error_class(session, monkeypatch, caplog):
    monkeypatch.setattr(tickets, "create_ticket", _fail_write)
    with caplog.at_level(logging.WARNING, logger="app.agent.tools"):
        result, sources = execute_tool(
            "create_ticket", CreateTicketArgs(summary=SECRET), customer_id=1, session=session
        )
    assert not result.ok and sources == []
    assert result.data == {"error": "service_error"}
    assert "StatementError" in caplog.text
    assert SECRET not in caplog.text and "INSERT INTO" not in caplog.text
    assert SECRET not in result.model_dump_json()
