from sqlalchemy.orm import Session

from app.agent.llm import LLMClient
from app.schemas import ChatResponse


def run_agent(
    customer_id: int,
    conversation_id: str,
    message: str,
    *,
    session: Session | None = None,
    llm: LLMClient | None = None,
) -> ChatResponse:
    """Persist turns and pending confirmations; execute at most 5 tools per turn."""
    raise NotImplementedError("Phase 1 task C")
