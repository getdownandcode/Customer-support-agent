from sqlalchemy.orm import Session

from app.rag.ingest import Embedder
from app.schemas import Source


def search_docs(
    query: str,
    k: int = 4,
    *,
    session: Session | None = None,
    embedder: Embedder | None = None,
) -> list[Source]:
    """Return top-k sections by cosine similarity, larger scores first."""
    raise NotImplementedError("Phase 1 task B")
