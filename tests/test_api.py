from datetime import datetime, timezone
from uuid import uuid4
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.core.config import Settings
from app.main import create_app
from app.platforms.oauth import OAuthAdapter, OAuthIdentity
from app.repository import MemoryRepository
from app.services.generation import MockGenerator


def test_mock_api_rejects_platform_mismatch_and_runs_publish_flow():
    workspace_id = str(uuid4())
    repository = MemoryRepository()
    app = create_app(Settings(app_mode="mock"), repository=repository)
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
        saved_drafts = client.get(
            f"/api/workspaces/{workspace_id}/drafts"
        ).json()
        assert saved_drafts[0]["id"] == draft["id"]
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
        feed = client.get(f"/api/workspaces/{workspace_id}/queue").json()["items"]
        assert feed[0]["caption"] == draft["content"]["caption"]
        assert feed[0]["account_name"] == "tiktok-test"
        repository.queue[queue.json()["id"]].update(
            status="dead_letter", last_error="provider rejected the test post"
        )
        retry = client.post(
            f"/api/workspaces/{workspace_id}/queue/{queue.json()['id']}/retry",
            json={},
        )
        assert retry.status_code == 200
        assert retry.json()["status"] == "queued"


def test_social_oauth_redirect_sets_state_and_pkce_cookies():
    settings = Settings(
        app_mode="supabase",
        supabase_url="https://example.supabase.co",
        supabase_anon_key=SecretStr("anon"),
        supabase_service_role_key=SecretStr("service"),
        token_encryption_key=SecretStr("MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA="),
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
    authorization_url = urlsplit(response.headers["location"])
    assert authorization_url.scheme == "https"
    assert authorization_url.netloc == "www.instagram.com"
    assert parse_qs(authorization_url.query)["redirect_uri"] == [
        settings.instagram_redirect_uri
    ]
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


def test_social_oauth_callback_persists_account_and_redirects_to_dashboard(monkeypatch):
    settings = Settings(
        app_mode="supabase",
        supabase_url="https://example.supabase.co",
        supabase_anon_key=SecretStr("anon"),
        supabase_service_role_key=SecretStr("service"),
        token_encryption_key=SecretStr("MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA="),
        meta_app_id="meta-client",
        meta_app_secret=SecretStr("meta-secret"),
    )
    repository = MemoryRepository()

    async def exchange(self, code, verifier):
        assert code == "authorization-code"
        assert verifier
        return OAuthIdentity(
            platform="instagram",
            external_account_id="instagram-account-id",
            display_name="creator_handle",
            access_token="access-token-value",
            refresh_token=None,
            expires_in=3600,
            scopes=["instagram_business_basic", "instagram_business_content_publish"],
        )

    monkeypatch.setattr(OAuthAdapter, "exchange", exchange)
    app = create_app(settings, repository=repository)
    with TestClient(app) as client:
        client.post(
            "/api/auth/login",
            json={"email": "demo@example.com", "password": "dev-password-only"},
        )
        workspace = client.post("/api/workspaces", json={"name": "Connected workspace"}).json()
        client.get(
            "/api/social/instagram/connect",
            params={"workspace_id": workspace["id"]},
            follow_redirects=False,
        )
        state = client.cookies.get("social_oauth_state")
        callback = client.get(
            "/api/oauth/callback/instagram",
            params={"code": "authorization-code", "state": state},
            follow_redirects=False,
        )
        accounts = client.get(
            f"/api/workspaces/{workspace['id']}/accounts"
        ).json()["items"]

    assert callback.status_code == 303
    assert callback.headers["location"] == "/?social_connected=instagram"
    assert len(accounts) == 1
    assert accounts[0]["external_account_id"] == "instagram-account-id"
    assert accounts[0]["display_name"] == "creator_handle"
    ciphertext = repository.accounts[accounts[0]["id"]]["access_token_ciphertext"]
    assert b"access-token-value" not in ciphertext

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
            openai_api_key=SecretStr("openai-test"),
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
        auth_config = client.get("/api/auth/config")
        assert auth_config.status_code == 200
        assert auth_config.json() == {
            "mode": "mock",
            "account_persistence": "process-memory",
            "configured": True,
            "ai_generation": False,
            "platforms": {
                "instagram": False,
                "tiktok": False,
                "whatsapp_status": False,
            },
        }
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
        assert signup.json()["account_persistence"] == "process-memory"
        assert "not saved to Supabase" in signup.json()["message"]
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

    restarted_app = create_app(Settings(app_mode="mock"), repository=MemoryRepository())
    with TestClient(restarted_app) as restarted_client:
        lost_account_login = restarted_client.post(
            "/api/auth/login",
            json={"email": "creator@example.com", "password": "secure-example-password"},
        )
    assert lost_account_login.status_code == 401
    assert "lost after a server restart" in lost_account_login.json()["detail"]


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


def test_default_auth_requires_supabase_instead_of_mock_accounts():
    settings = Settings()
    assert settings.app_mode == "supabase"
    assert not settings.supabase_configured
    app = create_app(settings, repository=MemoryRepository())
    with TestClient(app) as client:
        config = client.get("/api/auth/config")
        signup = client.post(
            "/api/auth/signup",
            json={
                "display_name": "Real account",
                "email": "real@example.com",
                "password": "secure-example-password",
            },
        )
        ready = client.get("/readyz")

    assert config.json()["configured"] is False
    assert signup.status_code == 503
    assert "Supabase is not configured" in signup.json()["detail"]
    assert ready.status_code == 503


def test_real_mode_rejects_video_scheduling_without_uploaded_video():
    settings = Settings(
        app_mode="supabase",
        supabase_url="https://example.supabase.co",
        supabase_anon_key=SecretStr("anon"),
        supabase_service_role_key=SecretStr("service"),
        token_encryption_key=SecretStr("MDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDA="),
    )
    repository = MemoryRepository()
    app = create_app(settings, repository=repository)
    app.state.generator = MockGenerator()
    with TestClient(app) as client:
        client.post(
            "/api/auth/login",
            json={"email": "demo@example.com", "password": "dev-password-only"},
        )
        workspace = client.post("/api/workspaces", json={"name": "Video preflight"}).json()
        account_id = str(uuid4())
        repository.accounts[account_id] = {
            "id": account_id,
            "workspace_id": workspace["id"],
            "platform": "instagram",
            "external_account_id": "instagram-test",
            "display_name": "instagram-test",
            "connection_status": "connected",
        }
        text_asset = client.post(
            "/api/assets",
            json={
                "workspace_id": workspace["id"],
                "title": "Text-only idea",
                "text": "A helpful post",
            },
        ).json()
        text_draft = client.post(
            "/api/drafts/generate",
            json={
                "workspace_id": workspace["id"],
                "source_asset_id": text_asset["id"],
                "platforms": ["instagram"],
            },
        ).json()[0]
        queued = client.post(
            "/api/queue",
            json={
                "workspace_id": workspace["id"],
                "draft_id": text_draft["id"],
                "social_account_id": account_id,
                "scheduled_at": datetime.now(timezone.utc).isoformat(),
                "idempotency_key": "text-only-real-publish",
            },
        )

    assert queued.status_code == 422
    assert "uploaded video asset" in queued.json()["detail"]


def test_scheduled_post_must_target_a_selected_connected_account():
    repository = MemoryRepository()
    app = create_app(Settings(app_mode="mock"), repository=repository)
    with TestClient(app) as client:
        client.post(
            "/api/auth/login",
            json={"email": "demo@example.com", "password": "dev-password-only"},
        )
        workspace = client.post("/api/workspaces", json={"name": "Destination test"}).json()
        asset = client.post(
            "/api/assets",
            json={
                "workspace_id": workspace["id"],
                "title": "Destination",
                "text": "A test destination",
            },
        ).json()
        draft = client.post(
            "/api/drafts/generate",
            json={
                "workspace_id": workspace["id"],
                "source_asset_id": asset["id"],
                "platforms": ["instagram"],
            },
        ).json()[0]
        first = client.post(
            "/api/accounts/mock",
            json={
                "workspace_id": workspace["id"],
                "platform": "instagram",
                "external_account_id": "first-account",
            },
        ).json()
        selected = client.post(
            "/api/accounts/mock",
            json={
                "workspace_id": workspace["id"],
                "platform": "instagram",
                "external_account_id": "selected-account",
            },
        ).json()
        repository.accounts[first["id"]]["connection_status"] = "needs_reauth"
        listed = client.get(
            f"/api/workspaces/{workspace['id']}/accounts"
        ).json()["items"]
        assert next(item for item in listed if item["id"] == selected["id"])[
            "display_name"
        ] == "selected-account"

        payload = {
            "workspace_id": workspace["id"],
            "draft_id": draft["id"],
            "scheduled_at": datetime.now(timezone.utc).isoformat(),
            "idempotency_key": "selected-account-post",
        }
        rejected = client.post(
            "/api/queue",
            json={**payload, "social_account_id": first["id"]},
        )
        queued = client.post(
            "/api/queue",
            json={**payload, "social_account_id": selected["id"]},
        )

    assert rejected.status_code == 422
    assert queued.status_code == 201
    assert queued.json()["social_account_id"] == selected["id"]
