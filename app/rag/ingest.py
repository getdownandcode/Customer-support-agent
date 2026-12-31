from collections.abc import Sequence
from pathlib import Path
from typing import Literal, Protocol

from sqlalchemy.orm import Session


class Embedder(Protocol):
    def encode(
        self,
        sentences: list[str],
        *,
        task_type: Literal["RETRIEVAL_DOCUMENT", "RETRIEVAL_QUERY"] = "RETRIEVAL_DOCUMENT",
    ) -> Sequence[Sequence[float]]: ...


def ingest_policies(
    policies_dir: Path | None = None,
    *,
    session: Session | None = None,
    embedder: Embedder | None = None,
) -> int:
    """Replace ## chunks using hosted embedding APIs; vectors have 384 dimensions."""
    raise NotImplementedError("Phase 1 task B")
