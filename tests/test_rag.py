import hashlib
import json
import math
import re
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Literal
from unittest.mock import Mock

import httpx
import pytest
from sqlalchemy import event, func, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import DocChunk
from app.rag import ingest as ingest_module
from app.rag.ingest import (
    EmbeddingError,
    EmbeddingValidationError,
    GeminiEmbedder,
    ingest_policies,
    normalize_embeddings,
)
from app.rag.search import _search_postgres, search_docs

POLICIES_DIR = Path(__file__).resolve().parent.parent / "docs" / "policies"
DIMENSIONS = 384
STOPWORDS = {
    "a",
    "after",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "being",
    "by",
    "can",
    "do",
    "does",
    "for",
    "from",
    "get",
    "give",
    "has",
    "have",
    "how",
    "i",
    "in",
    "is",
    "it",
    "me",
    "my",
    "not",
    "of",
    "on",
    "or",
    "that",
    "the",
    "this",
    "to",
    "was",
    "what",
    "when",
    "where",
    "why",
    "with",
    "you",
    "your",
}
TOKEN_PATTERN = re.compile(r"[a-z0-9]+")


def _stem(token: str) -> str:
    for suffix in ("ations", "ation", "ings", "ing", "ed", "es", "s"):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            token = token[: -len(suffix)]
            break
    if token.endswith("ll"):
        token = token[:-1]
    if token.endswith("e") and len(token) > 3:
        token = token[:-1]
    return token


def _feature_hash(feature: str) -> tuple[int, float]:
    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
    index = int.from_bytes(digest[:4], "big") % DIMENSIONS
    sign = 1.0 if digest[4] & 1 else -1.0
    return index, sign


def fake_embedding(text: str) -> list[float]:
    """Deterministic hashed bag-of-words fake, independent of production search."""
    tokens = [_stem(match.group(0)) for match in TOKEN_PATTERN.finditer(text.lower())]
    tokens = [token for token in tokens if token and token not in STOPWORDS]
    vector = [0.0] * DIMENSIONS
    features: list[tuple[str, float]] = [(token, 1.0) for token in tokens]
    features.extend(
        (f"{first}_{second}", 0.5) for first, second in zip(tokens, tokens[1:], strict=False)
    )
    for feature, weight in features:
        index, sign = _feature_hash(feature)
        vector[index] += sign * weight
    norm = math.sqrt(math.fsum(value * value for value in vector))
    if norm == 0.0:
        raise ValueError(f"Fake embedder received text without keywords: {text!r}")
    return [value / norm for value in vector]


class FakeEmbedder:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], str]] = []

    def encode(
        self,
        sentences: list[str],
        *,
        task_type: Literal["RETRIEVAL_DOCUMENT", "RETRIEVAL_QUERY"] = "RETRIEVAL_DOCUMENT",
    ) -> Sequence[Sequence[float]]:
        self.calls.append((list(sentences), task_type))
        return [fake_embedding(sentence) for sentence in sentences]


class FixedEmbedder:
    def __init__(self, vectors: Sequence[Sequence[float]]) -> None:
        self.vectors = vectors
        self.calls: list[tuple[list[str], str]] = []

    def encode(
        self,
        sentences: list[str],
        *,
        task_type: Literal["RETRIEVAL_DOCUMENT", "RETRIEVAL_QUERY"] = "RETRIEVAL_DOCUMENT",
    ) -> Sequence[Sequence[float]]:
        self.calls.append((list(sentences), task_type))
        if task_type == "RETRIEVAL_QUERY":
            return [self.vectors[-1]]
        return self.vectors[: len(sentences)]


class FailingEmbedder:
    def __init__(self, result: Sequence[Sequence[float]] | None = None) -> None:
        self.result = result

    def encode(
        self,
        sentences: list[str],
        *,
        task_type: Literal["RETRIEVAL_DOCUMENT", "RETRIEVAL_QUERY"] = "RETRIEVAL_DOCUMENT",
    ) -> Sequence[Sequence[float]]:
        if self.result is None:
            raise EmbeddingError("upstream embedding failure")
        return self.result


@pytest.fixture(autouse=True)
def reset_settings(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EMBEDDING_MODEL", "gemini-embedding-001")
    monkeypatch.setenv("EMBEDDING_API_KEY", "")
    get_settings.cache_clear()
    try:
        yield
    finally:
        get_settings.cache_clear()


def _copy_policies(tmp_path: Path) -> Path:
    target = tmp_path / "policies"
    shutil.copytree(POLICIES_DIR, target)
    return target


def _chunk_rows(session: Session) -> list[DocChunk]:
    return list(session.scalars(select(DocChunk).order_by(DocChunk.source, DocChunk.section)))


def _vector(dimensions: int = DIMENSIONS, **values: float) -> list[float]:
    vector = [0.0] * dimensions
    for key, value in values.items():
        index = int(key.removeprefix("d"))
        vector[index] = value
    return vector


def _mock_settings(**overrides: str) -> Settings:
    values = {
        "embedding_base_url": "https://embed.example/v1beta",
        "embedding_api_key": "test-embedding-secret",
        "embedding_model": "gemini-embedding-001",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def _mock_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _ok_payload(vectors: Sequence[Sequence[float]]) -> dict:
    return {"embeddings": [{"values": list(vector)} for vector in vectors]}


TOPIC_CASES = [
    (
        "Can I cancel an order while it is placed and the restaurant has not started?",
        "cancellation.md",
        "When you can cancel",
    ),
    (
        "Can I cancel an order that is being prepared or on the way?",
        "cancellation.md",
        "When you cannot cancel",
    ),
    (
        "When is the money back given for a cancelled order?",
        "cancellation.md",
        "Money back",
    ),
    ("What does the WELCOME50 coupon give me?", "coupons.md", "WELCOME50"),
    ("How much off is FEAST20?", "coupons.md", "FEAST20"),
    ("Why is my coupon not working?", "coupons.md", "Coupon not working"),
    ("I was charged twice for a failed payment", "coupons.md", "Charged twice"),
    ("Why was I charged a delivery fee?", "delivery.md", "Delivery fee"),
    (
        "My order is late, more than 30 minutes past the estimated time",
        "delivery.md",
        "Late orders",
    ),
    ("My order never arrived", "delivery.md", "Order not received"),
    (
        "Can I change my delivery address after ordering?",
        "delivery.md",
        "Changing the address",
    ),
    (
        "I got the wrong item or a damaged item",
        "refunds.md",
        "Missing, wrong or damaged items",
    ),
    ("My food arrived cold", "refunds.md", "Cold food"),
    (
        "How long do I have to report a problem after delivery?",
        "refunds.md",
        "Time limit",
    ),
    ("What is the review for refunds above Rs 300?", "refunds.md", "Review"),
    (
        "How long do approved refunds take to reach my payment method?",
        "refunds.md",
        "Refund timing",
    ),
]


def test_ingest_splits_every_policy_heading_and_stores_normalized_vectors(session: Session):
    embedder = FakeEmbedder()
    count = ingest_policies(POLICIES_DIR, session=session, embedder=embedder)

    rows = _chunk_rows(session)
    assert count == 16 == len(rows)
    assert {(row.source, row.section) for row in rows} == {
        (source, section) for _, source, section in TOPIC_CASES
    }
    assert len(embedder.calls) == 1
    sentences, task_type = embedder.calls[0]
    assert task_type == "RETRIEVAL_DOCUMENT"
    assert len(sentences) == 16
    assert any(sentence.startswith("Cold food\n") for sentence in sentences)
    for row in rows:
        assert row.embedding_model == "gemini-embedding-001"
        assert len(row.embedding) == DIMENSIONS
        assert all(math.isfinite(value) for value in row.embedding)
        assert math.isclose(
            math.sqrt(math.fsum(value * value for value in row.embedding)), 1.0, rel_tol=1e-5
        )
        assert not row.content.startswith("##")
    cold = next(row for row in rows if row.section == "Cold food")
    assert (
        cold.content
        == "You get a flat Rs 50 for cold food on delivered orders reported within 24 hours."
    )


def test_repeating_ingestion_uses_cache_and_does_not_duplicate(session: Session):
    embedder = FakeEmbedder()
    first = ingest_policies(POLICIES_DIR, session=session, embedder=embedder)
    first_ids = {(row.source, row.section): row.id for row in _chunk_rows(session)}
    session.commit()

    second = ingest_policies(POLICIES_DIR, session=session, embedder=embedder)
    session.commit()

    assert first == second == 16
    assert len(embedder.calls) == 1
    assert session.scalar(select(func.count()).select_from(DocChunk)) == 16
    assert {(row.source, row.section): row.id for row in _chunk_rows(session)} == first_ids


def test_changed_section_reembeds_only_that_section(session: Session, tmp_path: Path):
    policies = _copy_policies(tmp_path)
    embedder = FakeEmbedder()
    ingest_policies(policies, session=session, embedder=embedder)
    before = {
        (row.source, row.section): (row.id, row.content, row.embedding)
        for row in _chunk_rows(session)
    }
    session.commit()
    embedder.calls.clear()

    refunds_path = policies / "refunds.md"
    refunds_path.write_text(
        refunds_path.read_text(encoding="utf-8").replace("Rs 50", "Rs 75"),
        encoding="utf-8",
    )
    count = ingest_policies(policies, session=session, embedder=embedder)
    session.commit()

    assert count == 16
    assert len(embedder.calls) == 1
    sentences, _ = embedder.calls[0]
    assert len(sentences) == 1
    assert "Rs 75" in sentences[0]
    after = {(row.source, row.section): row for row in _chunk_rows(session)}
    cold = after[("refunds.md", "Cold food")]
    assert (
        cold.content
        == "You get a flat Rs 75 for cold food on delivered orders reported within 24 hours."
    )
    assert cold.embedding != before[("refunds.md", "Cold food")][2]
    for key, (row_id, content, embedding) in before.items():
        if key == ("refunds.md", "Cold food"):
            continue
        assert after[key].id == row_id
        assert after[key].content == content
        assert after[key].embedding == embedding


def test_removed_section_is_deleted_without_reembedding_unchanged_sections(
    session: Session, tmp_path: Path
):
    policies = _copy_policies(tmp_path)
    embedder = FakeEmbedder()
    ingest_policies(policies, session=session, embedder=embedder)
    session.commit()
    embedder.calls.clear()

    delivery_path = policies / "delivery.md"
    delivery_path.write_text(
        delivery_path.read_text(encoding="utf-8").split("## Changing the address")[0],
        encoding="utf-8",
    )
    count = ingest_policies(policies, session=session, embedder=embedder)
    session.commit()

    assert count == 15
    assert embedder.calls == []
    rows = _chunk_rows(session)
    assert len(rows) == 15
    assert ("delivery.md", "Changing the address") not in {
        (row.source, row.section) for row in rows
    }


def test_empty_policy_directory_clears_chunks(session: Session, tmp_path: Path):
    ingest_policies(POLICIES_DIR, session=session, embedder=FakeEmbedder())
    empty = tmp_path / "empty"
    empty.mkdir()
    assert ingest_policies(empty, session=session, embedder=FakeEmbedder()) == 0
    session.commit()
    assert session.scalar(select(func.count()).select_from(DocChunk)) == 0


def test_model_change_reingests_and_never_searches_mixed_model_spaces(
    session: Session, monkeypatch: pytest.MonkeyPatch
):
    embedder = FakeEmbedder()
    ingest_policies(POLICIES_DIR, session=session, embedder=embedder)
    session.commit()
    embedder.calls.clear()

    monkeypatch.setenv("EMBEDDING_MODEL", "gemini-embedding-002")
    get_settings.cache_clear()
    assert search_docs("My food arrived cold", session=session, embedder=embedder) == []
    assert embedder.calls == []

    count = ingest_policies(POLICIES_DIR, session=session, embedder=embedder)
    session.commit()
    assert count == 16
    assert len(embedder.calls) == 1
    assert len(embedder.calls[0][0]) == 16
    assert {row.embedding_model for row in _chunk_rows(session)} == {"gemini-embedding-002"}
    results = search_docs("My food arrived cold", k=1, session=session, embedder=embedder)
    assert results[0].source == "refunds.md"
    assert results[0].section == "Cold food"


@pytest.mark.parametrize(
    ("bad_result", "error_type"),
    [
        ([_vector() for _ in range(2)], EmbeddingValidationError),
        ([_vector(dimensions=383)], EmbeddingValidationError),
        ([_vector(d0=float("nan"))], EmbeddingValidationError),
        ([_vector(d0=float("inf"))], EmbeddingValidationError),
        ([_vector()], EmbeddingValidationError),
        ([_vector(d0="not-a-number")], EmbeddingValidationError),
        (None, EmbeddingError),
    ],
)
def test_bad_embedding_response_rolls_back_replacement(
    session: Session,
    tmp_path: Path,
    bad_result: Sequence[Sequence[float]] | None,
    error_type: type[Exception],
):
    policies = _copy_policies(tmp_path)
    ingest_policies(policies, session=session, embedder=FakeEmbedder())
    session.commit()
    before = [
        (row.source, row.section, row.content, row.embedding_model, list(row.embedding))
        for row in _chunk_rows(session)
    ]

    refunds_path = policies / "refunds.md"
    refunds_path.write_text(
        refunds_path.read_text(encoding="utf-8").replace("Rs 50", "Rs 75"),
        encoding="utf-8",
    )
    with pytest.raises(error_type):
        ingest_policies(policies, session=session, embedder=FailingEmbedder(bad_result))

    after = [
        (row.source, row.section, row.content, row.embedding_model, list(row.embedding))
        for row in _chunk_rows(session)
    ]
    assert after == before
    assert len(before) == 16


def test_ingest_rejects_duplicate_headings(session: Session, tmp_path: Path):
    policies = tmp_path / "policies"
    policies.mkdir()
    (policies / "bad.md").write_text(
        "# Bad\n\n## Same\nFirst.\n\n## Same\nSecond.\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="Duplicate heading"):
        ingest_policies(policies, session=session, embedder=FakeEmbedder())


def test_normalize_embeddings_rejects_wrong_count_and_non_numeric_vectors():
    with pytest.raises(EmbeddingValidationError, match="Expected 2 embeddings"):
        normalize_embeddings([_vector()], expected_count=2)
    with pytest.raises(EmbeddingValidationError):
        normalize_embeddings([["x"] * DIMENSIONS], expected_count=1)
    with pytest.raises(EmbeddingValidationError):
        normalize_embeddings([[True] + [0.0] * (DIMENSIONS - 1)], expected_count=1)


@pytest.mark.parametrize(("query", "source", "section"), TOPIC_CASES)
def test_every_policy_topic_retrieves_the_right_section(
    session: Session,
    query: str,
    source: str,
    section: str,
):
    embedder = FakeEmbedder()
    ingest_policies(POLICIES_DIR, session=session, embedder=embedder)

    results = search_docs(query, k=4, session=session, embedder=embedder)

    assert results
    assert (results[0].source, results[0].section) == (source, section)
    assert results[0].content
    assert -1.0 <= results[0].score <= 1.0
    assert [item.score for item in results] == sorted(
        (item.score for item in results), reverse=True
    )
    assert embedder.calls[-1][1] == "RETRIEVAL_QUERY"
    assert embedder.calls[-1][0] == [query]


def test_search_returns_at_most_k_sorted_results(session: Session):
    embedder = FakeEmbedder()
    ingest_policies(POLICIES_DIR, session=session, embedder=embedder)

    results = search_docs("order delivery refund coupon", k=3, session=session, embedder=embedder)
    assert len(results) == 3
    assert [item.score for item in results] == sorted(
        (item.score for item in results), reverse=True
    )

    all_results = search_docs(
        "order delivery refund coupon", k=100, session=session, embedder=embedder
    )
    assert len(all_results) == 16


@pytest.mark.parametrize("query", ["", "   ", "\n\t"])
@pytest.mark.parametrize("k", [4, 0, -1])
def test_empty_query_or_nonpositive_k_returns_empty_without_embedding(
    session: Session,
    query: str,
    k: int,
):
    embedder = FakeEmbedder()
    ingest_policies(POLICIES_DIR, session=session, embedder=embedder)
    calls_before = len(embedder.calls)

    assert search_docs(query, k=k, session=session, embedder=embedder) == []
    assert len(embedder.calls) == calls_before


def test_search_uses_cosine_similarity_and_deterministic_ties(session: Session):
    model = get_settings().embedding_model
    session.add_all(
        [
            DocChunk(
                source="b.md",
                section="First",
                content="b",
                embedding_model=model,
                embedding=_vector(d0=1.0),
            ),
            DocChunk(
                source="a.md",
                section="Second",
                content="a",
                embedding_model=model,
                embedding=_vector(d0=1.0),
            ),
            DocChunk(
                source="c.md",
                section="Orthogonal",
                content="c",
                embedding_model=model,
                embedding=_vector(d1=1.0),
            ),
            DocChunk(
                source="d.md",
                section="Opposite",
                content="d",
                embedding_model=model,
                embedding=_vector(d0=-1.0),
            ),
            DocChunk(
                source="e.md",
                section="Other model",
                content="e",
                embedding_model="another-model",
                embedding=_vector(d0=1.0),
            ),
        ]
    )
    session.commit()
    embedder = FixedEmbedder([_vector(d0=5.0)])

    results = search_docs("query", k=4, session=session, embedder=embedder)

    assert [(item.source, item.section) for item in results] == [
        ("a.md", "Second"),
        ("b.md", "First"),
        ("c.md", "Orthogonal"),
        ("d.md", "Opposite"),
    ]
    assert [item.score for item in results] == pytest.approx([1.0, 1.0, 0.0, -1.0])


def test_search_rejects_invalid_query_vector(session: Session):
    ingest_policies(POLICIES_DIR, session=session, embedder=FakeEmbedder())
    bad_embedders = [
        FailingEmbedder([_vector(dimensions=383)]),
        FailingEmbedder([_vector(d0=float("nan"))]),
        FailingEmbedder([_vector()]),
        FailingEmbedder([_vector(), _vector()]),
    ]
    for embedder in bad_embedders:
        with pytest.raises(EmbeddingValidationError):
            search_docs("cold food", session=session, embedder=embedder)


def test_postgres_ranks_vectors_without_returning_them():
    db = Mock(spec=Session)
    db.execute.return_value.all.return_value = []
    assert _search_postgres(db, _vector(d0=1.0), 4, "fixture-model") == []
    query = db.execute.call_args.args[0]
    assert list(query.selected_columns.keys()) == ["source", "section", "content", "distance"]
    assert "<=>" in str(query.compile(dialect=postgresql.dialect()))


def test_postgres_search_uses_pgvector_operator(session: Session, engine):
    if engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL-only pgvector search check")
    embedder = FakeEmbedder()
    ingest_policies(POLICIES_DIR, session=session, embedder=embedder)
    session.commit()

    projections = []

    def capture(_conn, cursor, statement, _parameters, _context, _executemany):
        if "<=>" in statement:
            projections.append(tuple(column.name for column in cursor.description))

    event.listen(engine, "after_cursor_execute", capture)
    try:
        results = search_docs("My food arrived cold", k=2, session=session, embedder=embedder)
    finally:
        event.remove(engine, "after_cursor_execute", capture)

    assert results[0].source == "refunds.md"
    assert results[0].section == "Cold food"
    assert projections == [("source", "section", "content", "distance")]


def test_gemini_embedder_sends_batch_request_with_dimensions_and_headers():
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json=_ok_payload([_vector(d0=3.0, d1=4.0), _vector(d1=2.0)]),
        )

    with _mock_client(handler) as client:
        embedder = GeminiEmbedder(_mock_settings(), client=client)
        vectors = embedder.encode(["first", "second"], task_type="RETRIEVAL_QUERY")

    assert len(vectors) == 2
    assert vectors[0][:2] == pytest.approx([0.6, 0.8])
    assert vectors[1][:2] == pytest.approx([0.0, 1.0])
    assert len(captured) == 1
    request = captured[0]
    assert request.method == "POST"
    assert str(request.url) == (
        "https://embed.example/v1beta/models/gemini-embedding-001:batchEmbedContents"
    )
    assert request.headers["x-goog-api-key"] == "test-embedding-secret"
    assert request.headers["content-type"] == "application/json"
    payload = json.loads(request.read())
    assert len(payload["requests"]) == 2
    first_request = payload["requests"][0]
    assert first_request["outputDimensionality"] == 384
    assert first_request["taskType"] == "RETRIEVAL_QUERY"
    assert first_request["model"] == "models/gemini-embedding-001"
    assert first_request["content"] == {"parts": [{"text": "first"}]}


def test_gemini_embedder_empty_input_makes_no_http_request():
    def handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request expected")

    with _mock_client(handler) as client:
        assert GeminiEmbedder(_mock_settings(), client=client).encode([]) == []


@pytest.mark.parametrize("status", [429, 500, 503])
def test_gemini_embedder_retries_transient_failures_then_succeeds(
    monkeypatch: pytest.MonkeyPatch,
    status: int,
):
    sleeps: list[float] = []
    monkeypatch.setattr(ingest_module.time, "sleep", sleeps.append)
    attempts = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            return httpx.Response(status)
        return httpx.Response(200, json=_ok_payload([_vector(d0=1.0)]))

    with _mock_client(handler) as client:
        result = GeminiEmbedder(_mock_settings(), client=client).encode(["hello"])

    assert len(result) == 1
    assert attempts == 3
    assert sleeps == [0.5, 1.0]


def test_gemini_embedder_retry_is_bounded_and_errors_do_not_leak_key(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(ingest_module.time, "sleep", lambda _delay: None)
    attempts = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(503, json={"error": "test-embedding-secret overloaded"})

    with _mock_client(handler) as client:
        embedder = GeminiEmbedder(_mock_settings(), client=client)
        with pytest.raises(EmbeddingError) as excinfo:
            embedder.encode(["hello"])

    assert attempts == 3
    assert "test-embedding-secret" not in str(excinfo.value)
    assert "overloaded" not in str(excinfo.value)


def test_gemini_embedder_does_not_retry_client_error():
    attempts = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(400, json={"error": "bad request"})

    with _mock_client(handler) as client:
        with pytest.raises(EmbeddingError, match="status 400"):
            GeminiEmbedder(_mock_settings(), client=client).encode(["hello"])
    assert attempts == 1


def test_gemini_embedder_retries_transport_errors(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(ingest_module.time, "sleep", lambda _delay: None)
    attempts = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("connection dropped")
        return httpx.Response(200, json=_ok_payload([_vector(d0=1.0)]))

    with _mock_client(handler) as client:
        result = GeminiEmbedder(_mock_settings(), client=client).encode(["hello"])
    assert len(result) == 1
    assert attempts == 2


def test_gemini_embedder_missing_key_fails_before_network():
    def handler(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request without key")

    with _mock_client(handler) as client:
        embedder = GeminiEmbedder(_mock_settings(embedding_api_key=""), client=client)
        with pytest.raises(EmbeddingError, match="EMBEDDING_API_KEY"):
            embedder.encode(["hello"])


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, content=b"not json"),
        httpx.Response(200, json={"unexpected": []}),
        httpx.Response(200, json={"embeddings": []}),
        httpx.Response(200, json={"embeddings": [{"values": _vector(dimensions=383)}]}),
        httpx.Response(200, json={"embeddings": [{"values": _vector()}]}),
        httpx.Response(200, json={"embeddings": [{"missing": "values"}]}),
        httpx.Response(200, json={"embeddings": [{"values": ["x"] * DIMENSIONS}]}),
    ],
)
def test_gemini_embedder_rejects_malformed_or_invalid_responses(response: httpx.Response):
    def handler(_request: httpx.Request) -> httpx.Response:
        return response

    with _mock_client(handler) as client:
        embedder = GeminiEmbedder(_mock_settings(), client=client)
        with pytest.raises(EmbeddingError) as excinfo:
            embedder.encode(["hello"])
    assert "test-embedding-secret" not in str(excinfo.value)


def test_gemini_embedder_validates_response_count():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_ok_payload([_vector(d0=1.0)]))

    with _mock_client(handler) as client:
        embedder = GeminiEmbedder(_mock_settings(), client=client)
        with pytest.raises(EmbeddingValidationError, match="Expected 2 embeddings"):
            embedder.encode(["first", "second"])


def test_gemini_embedder_batches_large_inputs():
    request_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        payload = json.loads(request.read())
        return httpx.Response(200, json=_ok_payload([_vector(d0=1.0) for _ in payload["requests"]]))

    sentences = [f"policy sentence {index}" for index in range(101)]
    with _mock_client(handler) as client:
        result = GeminiEmbedder(_mock_settings(), client=client).encode(sentences)
    assert len(result) == 101
    assert request_count == 2
