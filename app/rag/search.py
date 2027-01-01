import math

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import session_scope
from app.models import DocChunk
from app.rag.ingest import (
    Embedder,
    EmbeddingValidationError,
    build_embedder,
    normalize_embeddings,
    normalize_vector,
)
from app.schemas import Source


def _clamp_score(score: float) -> float:
    return max(-1.0, min(1.0, score))


def _search_postgres(db: Session, query_vector: list[float], k: int, model: str) -> list[Source]:
    distance = DocChunk.embedding.cosine_distance(query_vector)
    rows = db.execute(
        select(DocChunk.source, DocChunk.section, DocChunk.content, distance.label("distance"))
        .where(DocChunk.embedding_model == model)
        .order_by(distance, DocChunk.source, DocChunk.section)
        .limit(k)
    ).all()
    return [
        Source(
            source=row.source,
            section=row.section,
            content=row.content,
            score=_clamp_score(1.0 - float(row.distance)),
        )
        for row in rows
    ]


def _search_sqlite(db: Session, query_vector: list[float], k: int, model: str) -> list[Source]:
    rows = db.scalars(
        select(DocChunk)
        .where(DocChunk.embedding_model == model)
        .order_by(DocChunk.source, DocChunk.section)
    ).all()
    scored: list[Source] = []
    for row in rows:
        try:
            stored_vector = normalize_vector(row.embedding)
        except (EmbeddingValidationError, TypeError):
            continue
        score = math.fsum(
            query_value * stored_value
            for query_value, stored_value in zip(query_vector, stored_vector, strict=True)
        )
        scored.append(
            Source(
                source=row.source,
                section=row.section,
                content=row.content,
                score=_clamp_score(score),
            )
        )
    scored.sort(key=lambda item: (-item.score, item.source, item.section))
    return scored[:k]


def search_docs(
    query: str,
    k: int = 4,
    *,
    session: Session | None = None,
    embedder: Embedder | None = None,
) -> list[Source]:
    """Return top-k sections by cosine similarity, larger scores first."""
    if k <= 0 or not query.strip():
        return []
    model = get_settings().embedding_model

    with session_scope(session) as db:
        dialect = db.get_bind().dialect.name
        if dialect not in {"postgresql", "sqlite"}:
            raise RuntimeError(f"Unsupported database dialect for policy search: {dialect}")
        has_chunks = db.scalar(
            select(DocChunk.id).where(DocChunk.embedding_model == model).limit(1)
        )
        if has_chunks is None:
            return []
        active_embedder = embedder if embedder is not None else build_embedder()
        raw = active_embedder.encode([query], task_type="RETRIEVAL_QUERY")
        query_vector = normalize_embeddings(raw, expected_count=1)[0]
        if dialect == "postgresql":
            return _search_postgres(db, query_vector, k, model)
        return _search_sqlite(db, query_vector, k, model)
