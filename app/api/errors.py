from sqlalchemy.exc import SQLAlchemyError

from app.agent.llm import LLMConfigurationError, LLMError, LLMRequestError


def public_error(error: Exception) -> tuple[int, str, int | None]:
    """One safe error contract for JSON responses and terminal SSE events."""
    if isinstance(error, LLMRequestError) and error.status_code == 429:
        seconds = error.retry_after if error.retry_after is not None else 30
        return 503, f"Support chat is busy. Please retry in {seconds} seconds.", seconds
    if isinstance(error, LLMError):
        status = 503 if isinstance(error, LLMConfigurationError) else 502
        return status, "Support chat is temporarily unavailable. Please retry.", None
    if isinstance(error, SQLAlchemyError):
        return 503, "Support data is temporarily unavailable. Please retry.", None
    return 500, "Support could not complete your request. Please retry.", None
