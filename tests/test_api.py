from datetime import datetime, timezone
from uuid import uuid4

from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import Settings
from app.main import create_app
from app.repository import MemoryRepository


def test_mock_api_rejects_platform_mismatch_and_runs_publish_flow():
    workspace_id = str(uuid4())
    app = create_app(Settings(app_mode="mock"), repository=MemoryRepository())
    with TestClient(app) as client:
        assert client.get("/").status_code == 200
        assert client.get("/style.css").headers["content-type"].startswith("text/css")
        assert "app.js" in client.get("/").text
        assert client.get("/app.js").headers["content-type"].startswith("text/javascript")
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/api/auth/me").status_code == 401
        login = client.post(
            "/api/auth/login",
            json={"email": "demo@example.com", "password": "dev-password-only"},
        )
        assert login.status_code == 200
        assert client.get("/api/auth/me").json()["authenticated"]
        workspace = client.post("/api/workspaces", json={"name": "Test space"})
        assert workspace.status_code == 201
        workspace_id = workspace.json()["id"]
        asset = client.post(
            "/api/assets",
            json={"workspace_id": workspace_id, "title": "Brief", "text": "A clear idea"},
        ).json()
        voice = client.put(
            f"/api/workspaces/{workspace_id}/brand-voice",
            json={"voice_name": "Plainspoken", "tone": "warm and concise"},
        )
        assert voice.status_code == 200
        draft = client.post(
            "/api/drafts/generate",
            json={
                "workspace_id": workspace_id,
                "source_asset_id": asset["id"],
                "platforms": ["tiktok"],
            },
        ).json()[0]
        assert draft["content"]["business_ads"]
        account = client.post(
            "/api/accounts/mock",
            json={
                "workspace_id": workspace_id,
                "platform": "instagram",
                "external_account_id": "test-account",
            },
        ).json()
        bad_queue = client.post(
            "/api/queue",
            json={
                "workspace_id": workspace_id,
                "draft_id": draft["id"],
                "social_account_id": account["id"],
                "scheduled_at": datetime.now(timezone.utc).isoformat(),
                "idempotency_key": "mismatch",
            },
        )
        assert bad_queue.status_code == 422

        account = client.post(
            "/api/accounts/mock",
            json={
                "workspace_id": workspace_id,
                "platform": "tiktok",
                "external_account_id": "tiktok-test",
            },
        ).json()
        queue = client.post(
            "/api/queue",
            json={
                "workspace_id": workspace_id,
                "draft_id": draft["id"],
                "social_account_id": account["id"],
                "scheduled_at": datetime.now(timezone.utc).isoformat(),
                "idempotency_key": "correct",
                "platform_options": {
                    "consent": True,
                    "privacy_level": "SELF_ONLY",
                },
            },
        )
        assert queue.status_code == 201
        assert client.get(
            f"/api/workspaces/{workspace_id}/queue/depth"
        ).json()["active_jobs"] == 1
        assert client.post("/api/worker/run-once", json={}).json()["published"] == 1
        assert client.post(f"/api/queue/{queue.json()['id']}/metrics/ingest").status_code == 200
        assert len(
            client.get(
                f"/api/workspaces/{workspace_id}/feedback/top?platform=tiktok"
            ).json()["items"]
        ) == 1


def test_social_oauth_redirect_sets_state_and_pkce_cookies():
    settings = Settings(
            app_mode="mock",
            meta_app_id="meta-client",
            meta_app_secret=SecretStr("meta-secret"),
    )
    app = create_app(settings, repository=MemoryRepository())
    with TestClient(app) as client:
            client.post(
                "/api/auth/login",
                json={"email": "demo@example.com", "password": "dev-password-only"},
            )
            workspace = client.post("/api/workspaces", json={"name": "OAuth space"}).json()
            response = client.get(
                "/api/social/instagram/connect",
                params={"workspace_id": workspace["id"]},
                follow_redirects=False,
            )

    assert response.status_code == 302
    assert response.headers["location"].startswith("https://www.instagram.com/oauth/authorize?")
    assert "social_oauth_state=" in response.headers["set-cookie"]
    assert "social_oauth_verifier=" in response.headers["set-cookie"]
    client.cookies.set("social_oauth_verifier", "wrong-verifier", path="/api/oauth")
    callback = client.get(
        "/api/oauth/callback/instagram",
        params={
            "code": "authorization-code",
            "state": client.cookies.get("social_oauth_state"),
        },
        follow_redirects=False,
    )

    assert callback.status_code == 400

def test_production_cookie_mutations_require_same_origin_and_custom_header():
    key = "MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA="
    settings = Settings(
            app_mode="supabase",
            app_env="production",
            app_public_url="https://testserver",
            supabase_url="https://example.supabase.co",
            supabase_anon_key=SecretStr("anon"),
            supabase_service_role_key=SecretStr("service"),
            token_encryption_key=SecretStr(key),
    )
    app = create_app(settings, repository=MemoryRepository())
    with TestClient(app, base_url="https://testserver") as client:
            rejected = client.post(
                "/api/workspaces",
                json={"name": "Rejected"},
                headers={
                    "cookie": "social_access=dev",
                    "origin": "https://attacker.example",
                    "x-socialstudio-request": "1",
                },
            )
            accepted = client.post(
                "/api/workspaces",
                json={"name": "Accepted"},
                headers={
                    "cookie": "social_access=dev",
                    "origin": "https://testserver",
                    "x-socialstudio-request": "1",
                },
            )

    assert rejected.status_code == 403
    assert accepted.status_code == 201


def test_workspace_and_configuration_requests_require_authentication():
    app = create_app(Settings(app_mode="mock"), repository=MemoryRepository())
    with TestClient(app) as client:
        assert client.get("/api/workspaces").status_code == 401
        assert client.get("/api/config").status_code == 401
        assert client.post("/api/workspaces", json={"name": "Guest"}).status_code == 401
        assert client.post(
            "/api/assets",
            json={
                "workspace_id": str(uuid4()),
                "title": "Unauthenticated request",
                "text": "Must not be accepted",
            },
        ).status_code == 401


def test_mock_signup_creates_account_then_supports_signin_and_signout():
    app = create_app(Settings(app_mode="mock"), repository=MemoryRepository())
    with TestClient(app) as client:
        signup = client.post(
            "/api/auth/signup",
            json={
                "display_name": "New creator",
                "email": "creator@example.com",
                "password": "secure-example-password",
            },
        )
        assert signup.status_code == 200
        assert signup.json()["authenticated"] is True
        assert client.get("/api/auth/me").json()["user"]["email"] == "creator@example.com"
        assert client.post("/api/workspaces", json={"name": "Creator space"}).status_code == 201
        assert client.post(
            "/api/auth/signup",
            json={
                "display_name": "Duplicate",
                "email": "CREATOR@example.com",
                "password": "secure-example-password",
            },
        ).status_code == 400

        assert client.post("/api/auth/logout").status_code == 200
        assert client.get("/api/auth/me").status_code == 401
        signin = client.post(
            "/api/auth/login",
            json={"email": "creator@example.com", "password": "secure-example-password"},
        )
        assert signin.status_code == 200
        assert signin.json()["authenticated"] is True
        assert client.get("/api/auth/me").json()["authenticated"] is True


def test_legal_pages_are_public_and_linked():
    app = create_app(Settings(app_mode="mock"), repository=MemoryRepository())
    with TestClient(app) as client:
        terms = client.get("/terms")
        privacy = client.get("/privacy")

    assert terms.status_code == 200
    assert "Terms of Service" in terms.text
    assert "/privacy" in terms.text
    assert "[LEGAL ENTITY NAME]" in terms.text
    assert privacy.status_code == 200
    assert "Privacy Notice" in privacy.text
    assert "[PRIVACY CONTACT EMAIL]" in privacy.text
