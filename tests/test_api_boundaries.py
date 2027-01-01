"""Keep auth bootstrap and path classification contracts explicit during refactors."""

import pytest
from fastapi import Request

from app.access import _route_policy
from app.api import auth
from app.config import Settings
from app.services.auth import anonymous_context


@pytest.mark.parametrize("root", ["refunds", "orders", "chat"])
@pytest.mark.parametrize("suffix", ["", "/", "/1", "/1/replies"])
def test_customer_api_policy_matches_only_whole_path_segments(root, suffix):
    path = f"/api/{root}{suffix}"
    assert _route_policy({"path": path}) == ("customer", False)
    assert _route_policy({"path": f"/api/{root}-public"}) == (None, False)


@pytest.mark.parametrize(
    "path,raw_path,expected",
    [
        ("/public", b"/api/orders/1", ("customer", False)),
        ("/API/ORDERS/1", b"", ("customer", False)),
        ("/api/%6frders/1", b"", ("customer", False)),
        ("/api/orders", b"/api/admin/tickets", ("staff", False)),
        ("/api/orders", b"/public%00", (None, True)),
    ],
)
def test_route_policy_keeps_raw_path_and_staff_precedence(path, raw_path, expected):
    assert _route_policy({"path": path, "raw_path": raw_path}) == expected


@pytest.mark.parametrize("configured", [False, True])
def test_anonymous_bootstrap_reuses_payload_without_opening_database(monkeypatch, configured):
    settings = Settings()
    monkeypatch.setattr(auth, "get_settings", lambda: settings)
    monkeypatch.setattr(Settings, "auth_configured", lambda self: configured)

    def reject_database_use(*args, **kwargs):
        raise AssertionError("Anonymous bootstrap must not open a database session")

    monkeypatch.setattr(auth, "_session_ctx", reject_database_use)
    request = Request({"type": "http", "path": "/api/auth/me", "headers": []})
    response = auth.auth_me(request)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    expected = auth.JSONResponse(anonymous_context().to_me_payload(auth_configured=configured))
    assert response.body == expected.body
