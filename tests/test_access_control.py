"""Access control: admin-only rulebook routes and the Google sign-in policy.

* Changing the rule corpus, the index or amendments needs an administrator
  (an ``ADMIN_EMAILS`` account, or the ``X-Admin-Key`` header for scripts).
* Google sign-in follows the registration policy and never accepts the
  ``mock-google-*`` test doubles unless ``GOOGLE_OAUTH_MOCK`` is set.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import httpx
import pytest
import respx

from app.services.database import SessionLocal
from app.services.dbmodel import User, create_oauth_state_token

ADMIN_KEY = "test-admin-key-0123456789"
PASSWORD = "Sup3rSecret99"


def _email(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}@example.com"


def _user_exists(email: str) -> bool:
    db = SessionLocal()
    try:
        return db.query(User).filter(User.email == email.lower()).first() is not None
    finally:
        db.close()


@pytest.fixture
def secured(monkeypatch):
    """Production-like auth: tokens required, registration admin-gated."""
    monkeypatch.setenv("AUTH_REQUIRED", "1")
    monkeypatch.setenv("ADMIN_KEY", ADMIN_KEY)
    monkeypatch.delenv("ALLOW_SELF_REGISTRATION", raising=False)
    monkeypatch.delenv("GOOGLE_OAUTH_MOCK", raising=False)
    admin = _email("admin")
    # Matching is case-insensitive and tolerates spaces.
    monkeypatch.setenv("ADMIN_EMAILS", f"someone@example.com, {admin.upper()}")
    return admin


def _signed_in(client, email: str) -> dict:
    r = client.post(
        "/auth/register",
        json={"email": email, "password": PASSWORD},
        headers={"X-Admin-Key": ADMIN_KEY},
    )
    assert r.status_code == 201, r.text
    r = client.post("/auth/login/json", json={"email": email, "password": PASSWORD})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


# -- admin-only routes -------------------------------------------------------------
def test_a_regular_user_cannot_change_the_rulebook(app_client, secured):
    user = _signed_in(app_client, _email("architect"))
    attempts = [
        ("post", "/api/ingest", {"json": {"rebuild": True}}),
        (
            "post",
            "/api/kbr/upload",
            {"files": {"file": ("rules.pdf", b"%PDF-1.4 fake", "application/pdf")}},
        ),
        ("post", "/api/setmodel", {"json": {"model_provider": "gemini"}}),
        ("post", "/api/amendments/check", {}),
        ("post", "/api/amendments/1/approve", {}),
        ("post", "/api/amendments/1/reject", {}),
    ]
    for method, path, kwargs in attempts:
        r = getattr(app_client, method)(path, headers=user, **kwargs)
        assert r.status_code == 403, (path, r.status_code, r.text)
    # Reading stays open to any signed-in user.
    assert app_client.get("/api/amendments", headers=user).status_code == 200
    assert app_client.get("/api/kbr/documents", headers=user).status_code == 200


def test_admins_and_the_admin_key_pass_the_guard(app_client, secured):
    admin = _signed_in(app_client, secured)
    ok = app_client.post(
        "/api/setmodel", json={"model_provider": "gemini"}, headers=admin
    )
    assert ok.status_code == 200, ok.text
    # Past the guard: the document simply does not exist.
    missing = app_client.post("/api/amendments/999999/reject", headers=admin)
    assert missing.status_code == 404, missing.text
    key = app_client.post(
        "/api/setmodel",
        json={"model_provider": "gemini"},
        headers={"X-Admin-Key": ADMIN_KEY},
    )
    assert key.status_code == 200, key.text
    wrong_key = app_client.post(
        "/api/setmodel",
        json={"model_provider": "gemini"},
        headers={"X-Admin-Key": "nope"},
    )
    assert wrong_key.status_code == 401
    assert (
        app_client.post("/api/setmodel", json={"model_provider": "x"}).status_code
        == 401
    )


def test_me_says_who_may_administer(app_client, secured):
    admin = _signed_in(app_client, secured)
    user = _signed_in(app_client, _email("architect"))
    assert app_client.get("/auth/me", headers=admin).json()["is_admin"] is True
    assert app_client.get("/auth/me", headers=user).json()["is_admin"] is False


def test_admin_routes_stay_open_when_auth_is_off(app_client, monkeypatch):
    monkeypatch.delenv("AUTH_REQUIRED", raising=False)
    r = app_client.post("/api/setmodel", json={"model_provider": "gemini"})
    assert r.status_code == 200, r.text


# -- Google sign-in ----------------------------------------------------------------
def test_mock_google_credentials_are_refused_in_production(app_client, secured):
    victim = _email("victim")
    _signed_in(app_client, victim)
    token = app_client.post(
        "/auth/google/token", json={"credential": f"mock-google-token-{victim}"}
    )
    assert token.status_code == 400, token.text
    state = create_oauth_state_token("http://localhost:5173/login")
    callback = app_client.post(
        "/auth/google/callback",
        json={
            "code": f"mock-google-code-{victim}",
            "state": state,
            "redirect_uri": "http://localhost:5173/login",
        },
    )
    assert callback.status_code == 400, callback.text
    assert "access_token" not in token.text + callback.text


def _google_configured(monkeypatch):
    settings = SimpleNamespace(
        google_client_id="ours.apps.googleusercontent.com",
        google_client_secret="secret",
        google_redirect_uri="http://localhost:5173/login",
    )
    monkeypatch.setattr("app.services.google_oauth.get_settings", lambda: settings)


@respx.mock
def test_a_mock_credential_is_verified_with_google_like_any_other(
    app_client, secured, monkeypatch
):
    _google_configured(monkeypatch)
    route = respx.get("https://oauth2.googleapis.com/tokeninfo").mock(
        return_value=httpx.Response(400, json={"error": "invalid_token"})
    )
    r = app_client.post(
        "/auth/google/token", json={"credential": "mock-google-token-a@example.com"}
    )
    assert r.status_code == 400 and route.called


@respx.mock
def test_id_token_for_another_application_is_refused(app_client, secured, monkeypatch):
    _google_configured(monkeypatch)
    respx.get("https://oauth2.googleapis.com/tokeninfo").mock(
        return_value=httpx.Response(
            200,
            json={
                "email": secured,
                "email_verified": "true",
                "sub": "123",
                "aud": "someone-elses.apps.googleusercontent.com",
            },
        )
    )
    r = app_client.post("/auth/google/token", json={"credential": "real-looking"})
    assert r.status_code == 400 and "audience" in r.text


def test_id_token_is_refused_when_google_is_not_configured(app_client, secured):
    # No GOOGLE_CLIENT_ID: the audience cannot be checked, so nothing is accepted
    # (and no request reaches Google).
    r = app_client.post("/auth/google/token", json={"credential": "real-looking"})
    assert r.status_code == 400 and "not configured" in r.text


def test_google_sign_in_follows_the_registration_policy(
    app_client, secured, monkeypatch
):
    monkeypatch.setenv("GOOGLE_OAUTH_MOCK", "1")

    def sign_in(email):
        return app_client.post(
            "/auth/google/token", json={"credential": f"mock-google-token-{email}"}
        )

    stranger = _email("stranger")
    r = sign_in(stranger)
    assert r.status_code == 403 and "administrator" in r.text
    assert not _user_exists(stranger)

    member = _email("member")
    _signed_in(app_client, member)  # created by an admin first
    assert sign_in(member).status_code == 200

    # A listed administrator may create their account through Google.
    assert sign_in(secured).status_code == 200
    assert _user_exists(secured)

    monkeypatch.setenv("ALLOW_SELF_REGISTRATION", "true")
    newcomer = _email("newcomer")
    assert sign_in(newcomer).status_code == 200
    assert _user_exists(newcomer)
