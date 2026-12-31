import argparse
import math
import re
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.db import get_session_factory, init_db, session_scope
from app.models import DocChunk

EMBEDDING_DIMENSIONS = 384
DEFAULT_TIMEOUT = httpx.Timeout(connect=5.0, read=30.0, write=30.0, pool=5.0)
MAX_ATTEMPTS = 3
RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
BATCH_SIZE = 100
HEADING_PATTERN = re.compile(r"^##\s+(.*\S)\s*$")


class Embedder(Protocol):
    def encode(
        self,
        sentences: list[str],
        *,
        task_type: Literal["RETRIEVAL_DOCUMENT", "RETRIEVAL_QUERY"] = "RETRIEVAL_DOCUMENT",
    ) -> Sequence[Sequence[float]]: ...


class EmbeddingError(RuntimeError):
    """Raised when an embedding request fails or returns unusable data."""


class EmbeddingValidationError(EmbeddingError):
    """Raised when an embedder returns a malformed or unusable vector."""


@dataclass(frozen=True)
class PolicySection:
    source: str
    section: str
    content: str

    @property
    def embedding_text(self) -> str:
        return f"{self.section}\n{self.content}"


def _to_finite_float(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EmbeddingValidationError("Embedding vectors must contain finite numbers")
    number = float(value)
    if not math.isfinite(number):
        raise EmbeddingValidationError("Embedding vectors must contain finite numbers")
    return number


def normalize_vector(values: Sequence[float]) -> list[float]:
    """Validate one 384-dimensional, finite, nonzero vector and L2-normalize it."""
    if len(values) != EMBEDDING_DIMENSIONS:
        raise EmbeddingValidationError(f"Expected {EMBEDDING_DIMENSIONS}-dimensional embeddings")
    vector = [_to_finite_float(value) for value in values]
    norm = math.sqrt(math.fsum(value * value for value in vector))
    if not math.isfinite(norm) or norm <= 0.0:
        raise EmbeddingValidationError("Embedding vectors must be nonzero")
    return [value / norm for value in vector]


def normalize_embeddings(
    embeddings: Sequence[Sequence[float]], *, expected_count: int
) -> list[list[float]]:
    """Validate the embedding count and every vector before any database write."""
    try:
        raw_vectors = list(embeddings)
    except TypeError as exc:
        raise EmbeddingValidationError("Embedder returned an invalid response") from exc
    if len(raw_vectors) != expected_count:
        raise EmbeddingValidationError(
            f"Expected {expected_count} embeddings, received {len(raw_vectors)}"
        )
    normalized: list[list[float]] = []
    for raw in raw_vectors:
        try:
            values = list(raw)
        except TypeError as exc:
            raise EmbeddingValidationError("Embedder returned an invalid vector") from exc
        normalized.append(normalize_vector(values))
    return normalized


def _valid_stored_embedding(raw: object) -> bool:
    if not isinstance(raw, list) or len(raw) != EMBEDDING_DIMENSIONS:
        return False
    try:
        normalize_vector(raw)
    except EmbeddingValidationError:
        return False
    return True


def _append_section(
    sections: list[PolicySection], source: str, heading: str | None, body: list[str]
) -> None:
    if heading is None:
        return
    content = "\n".join(body).strip()
    if content:
        sections.append(PolicySection(source=source, section=heading, content=content))


def load_policy_sections(policies_dir: Path) -> list[PolicySection]:
    """Split each markdown policy file on `##` headings, ordered by filename."""
    if not policies_dir.is_dir():
        raise FileNotFoundError(f"Policies directory not found: {policies_dir}")
    sections: list[PolicySection] = []
    for path in sorted(policies_dir.glob("*.md"), key=lambda item: item.name):
        source = path.relative_to(policies_dir).as_posix()
        current_heading: str | None = None
        body: list[str] = []
        seen_headings: set[str] = set()
        for line in path.read_text(encoding="utf-8").splitlines():
            match = HEADING_PATTERN.match(line)
            if match:
                _append_section(sections, source, current_heading, body)
                current_heading = match.group(1).strip()
                if current_heading in seen_headings:
                    raise ValueError(f"Duplicate heading '{current_heading}' in {source}")
                seen_headings.add(current_heading)
                body = []
            elif current_heading is not None:
                body.append(line)
        _append_section(sections, source, current_heading, body)
    return sections


class GeminiEmbedder:
    """Hosted Gemini embeddings over HTTPX with bounded timeouts and retries."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        client: httpx.Client | None = None,
    ) -> None:
        resolved = settings if settings is not None else get_settings()
        self.base_url = resolved.embedding_base_url.rstrip("/")
        self.api_key = resolved.embedding_api_key.get_secret_value()
        self.model = resolved.embedding_model
        self._client = client

    def _model_name(self) -> str:
        return self.model.removeprefix("models/")

    def _request_payload(
        self,
        sentences: list[str],
        task_type: Literal["RETRIEVAL_DOCUMENT", "RETRIEVAL_QUERY"],
    ) -> dict[str, object]:
        model = f"models/{self._model_name()}"
        return {
            "requests": [
                {
                    "model": model,
                    "content": {"parts": [{"text": sentence}]},
                    "taskType": task_type,
                    "outputDimensionality": EMBEDDING_DIMENSIONS,
                }
                for sentence in sentences
            ]
        }

    def _post(self, url: str, headers: dict[str, str], payload: dict[str, object]) -> object:
        client = self._client
        owned = client is None
        if client is None:
            client = httpx.Client(timeout=DEFAULT_TIMEOUT)
        try:
            last_status: int | None = None
            for attempt in range(MAX_ATTEMPTS):
                retry = False
                try:
                    response = client.post(
                        url,
                        headers=headers,
                        json=payload,
                        timeout=DEFAULT_TIMEOUT,
                    )
                except httpx.HTTPError:
                    retry = True
                else:
                    last_status = response.status_code
                    if 200 <= response.status_code < 300:
                        try:
                            return response.json()
                        except ValueError as exc:
                            raise EmbeddingError(
                                "Embedding API returned an invalid response"
                            ) from exc
                    retry = response.status_code in RETRYABLE_STATUS_CODES
                    if not retry:
                        raise EmbeddingError(
                            f"Embedding API request failed with status {response.status_code}"
                        )
                if attempt + 1 < MAX_ATTEMPTS:
                    time.sleep(0.5 * (2**attempt))
            if last_status is None:
                raise EmbeddingError("Embedding API request failed")
            raise EmbeddingError(f"Embedding API request failed with status {last_status}")
        finally:
            if owned:
                client.close()

    def encode(
        self,
        sentences: list[str],
        *,
        task_type: Literal["RETRIEVAL_DOCUMENT", "RETRIEVAL_QUERY"] = "RETRIEVAL_DOCUMENT",
    ) -> list[list[float]]:
        if not sentences:
            return []
        if not self.api_key:
            raise EmbeddingError("EMBEDDING_API_KEY is not configured")
        model = self._model_name()
        if not model:
            raise EmbeddingError("EMBEDDING_MODEL is not configured")
        url = f"{self.base_url}/models/{model}:batchEmbedContents"
        headers = {
            "x-goog-api-key": self.api_key,
            "content-type": "application/json",
        }
        results: list[list[float]] = []
        for start in range(0, len(sentences), BATCH_SIZE):
            batch = sentences[start : start + BATCH_SIZE]
            payload = self._request_payload(batch, task_type)
            data = self._post(url, headers, payload)
            if not isinstance(data, dict):
                raise EmbeddingError("Embedding API returned an invalid response")
            raw_embeddings = data.get("embeddings")
            if not isinstance(raw_embeddings, list):
                raise EmbeddingError("Embedding API returned an invalid response")
            vectors: list[Sequence[float]] = []
            for item in raw_embeddings:
                if not isinstance(item, dict) or not isinstance(item.get("values"), list):
                    raise EmbeddingError("Embedding API returned an invalid response")
                vectors.append(item["values"])
            results.extend(normalize_embeddings(vectors, expected_count=len(batch)))
        return results


def build_embedder() -> Embedder:
    return GeminiEmbedder()


def _model_id() -> str:
    return get_settings().embedding_model


def ingest_policies(
    policies_dir: Path | None = None,
    *,
    session: Session | None = None,
    embedder: Embedder | None = None,
) -> int:
    """Replace ## chunks using hosted embedding APIs; vectors have 384 dimensions."""
    directory = policies_dir if policies_dir is not None else get_settings().policies_dir
    sections = load_policy_sections(directory)
    model = _model_id()
    active_embedder = embedder if embedder is not None else build_embedder()

    with session_scope(session) as db:
        existing_rows = list(db.scalars(select(DocChunk)))
        existing = {(row.source, row.section): row for row in existing_rows}
        desired_keys = {(section.source, section.section) for section in sections}

        unchanged: dict[tuple[str, str], DocChunk] = {}
        to_embed: list[PolicySection] = []
        for section in sections:
            row = existing.get((section.source, section.section))
            if (
                row is not None
                and row.content == section.content
                and row.embedding_model == model
                and _valid_stored_embedding(row.embedding)
            ):
                unchanged[(section.source, section.section)] = row
            else:
                to_embed.append(section)

        vectors: list[list[float]] = []
        if to_embed:
            raw = active_embedder.encode(
                [section.embedding_text for section in to_embed],
                task_type="RETRIEVAL_DOCUMENT",
            )
            vectors = normalize_embeddings(raw, expected_count=len(to_embed))
        embeddings_by_key = {
            (section.source, section.section): vector
            for section, vector in zip(to_embed, vectors, strict=True)
        }

        with db.begin_nested():
            for key, row in existing.items():
                if key not in desired_keys:
                    db.delete(row)
            for section in sections:
                key = (section.source, section.section)
                row = existing.get(key)
                if key in embeddings_by_key:
                    if row is not None:
                        row.content = section.content
                        row.embedding_model = model
                        row.embedding = embeddings_by_key[key]
                    else:
                        db.add(
                            DocChunk(
                                source=section.source,
                                section=section.section,
                                content=section.content,
                                embedding_model=model,
                                embedding=embeddings_by_key[key],
                            )
                        )
            db.flush()
    return len(sections)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ingest QuickBite policy sections")
    parser.add_argument(
        "--policies-dir",
        type=Path,
        default=None,
        help="Directory containing markdown policy files (default: settings policies_dir)",
    )
    args = parser.parse_args(argv)
    try:
        init_db()
        with get_session_factory().begin() as session:
            count = ingest_policies(args.policies_dir, session=session)
    except (EmbeddingError, FileNotFoundError, ValueError) as exc:
        print(f"Policy ingestion failed: {exc}", file=sys.stderr)
        return 1
    print(f"Ingested {count} policy sections")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
