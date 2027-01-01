"""Use the real app engine, not the stricter in-memory unit-test adapter."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app import db, main
from app.config import get_settings
from app.models import Refund, RefundProposal, RequestEvent, Ticket
from scripts.seed import seed_data


@pytest.fixture(params=[False, True], ids=["runtime-pool", "migration-null-pool"])
def runtime_engine(monkeypatch, tmp_path, request):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'runtime.db'}")
    monkeypatch.setenv("LOCAL_DEMO_MODE", "1")
    get_settings.cache_clear()
    engine = db.create_app_engine(force_null_pool=request.param)
    db.init_db(engine)
    # A second migration pass must preserve the schema and populated records.
    with Session(engine) as session, session.begin():
        seed_data(session)
    db.init_db(engine)
    yield engine
    engine.dispose()


def test_runtime_sqlite_enforces_foreign_keys_on_each_connection(runtime_engine):
    # Disposing also tests a new physical connection with a pooled engine.
    for _ in range(2):
        with runtime_engine.connect() as connection:
            assert connection.scalar(text("PRAGMA foreign_keys")) == 1
        with pytest.raises(IntegrityError):
            with Session(runtime_engine) as session, session.begin():
                session.add(Ticket(customer_id=999, summary="Missing owner"))
                session.flush()
        runtime_engine.dispose()


def test_confirm_failure_after_savepoints_rolls_back_then_retries(runtime_engine, monkeypatch):
    monkeypatch.setattr(main, "get_engine", lambda: runtime_engine)

    def request_session():
        with Session(runtime_engine) as session, session.begin():
            yield session

    def fail_after_confirmation():
        with Session(runtime_engine) as session, session.begin():
            yield session
            if session.scalar(select(RefundProposal.status)) == "consumed":
                raise SQLAlchemyError("Simulated commit failure after refund savepoints")

    app = main.create_app()
    app.dependency_overrides[db.get_session] = request_session
    with TestClient(app) as client:
        preview = client.post(
            "/api/refunds/preview",
            json={"order_id": 1004, "reason": "wrong", "item_ids": [10041]},
        )
        assert preview.status_code == 200
        body = {"proposal_token": preview.json()["proposal"]["token"]}
        app.dependency_overrides[db.get_session] = fail_after_confirmation
        failed = client.post("/api/refunds/confirm", json=body)
        assert failed.status_code == 503
        with Session(runtime_engine) as session:
            for model in (Refund, Ticket, RequestEvent):
                assert session.scalar(select(func.count()).select_from(model)) == 0
            assert session.scalar(select(RefundProposal.status)) == "open"

        app.dependency_overrides[db.get_session] = request_session
        confirmed = client.post("/api/refunds/confirm", json=body)
        replayed = client.post("/api/refunds/confirm", json=body)
        assert confirmed.status_code == replayed.status_code == 200
        assert confirmed.json()["result"] == replayed.json()["result"]
        assert replayed.json()["replayed"] is True
        with Session(runtime_engine) as session:
            assert session.scalar(select(func.count()).select_from(Refund)) == 1
            assert session.scalar(select(func.count()).select_from(RequestEvent)) == 1
