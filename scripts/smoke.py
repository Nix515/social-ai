from datetime import datetime, timezone
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.repository import MemoryRepository

def main() -> None:
    repository = MemoryRepository()
    app = create_app(Settings(app_mode="mock"), repository=repository)
    with TestClient(app) as client:
        login = client.post(
            "/api/auth/login",
            json={"email": "demo@example.com", "password": "dev-password-only"},
        )
        login.raise_for_status()
        workspace_response = client.post(
            "/api/workspaces", json={"name": "Smoke workspace"}
        )
        workspace_response.raise_for_status()
        workspace_id = workspace_response.json()["id"]
        asset_response = client.post(
            "/api/assets/upload",
            data={
                "workspace_id": workspace_id,
                "title": "Smoke-test video",
                "source_text": "Three practical ways to plan a short video that viewers finish.",
            },
            files={"file": ("sample.mp4", b"mock media fixture", "video/mp4")},
        )
        asset_response.raise_for_status()
        asset_id = asset_response.json()["id"]

        draft_response = client.post(
            "/api/drafts/generate",
            json={
                "workspace_id": workspace_id,
                "source_asset_id": asset_id,
                "platforms": ["tiktok"],
            },
        )
        draft_response.raise_for_status()
        draft = draft_response.json()[0]

        account_response = client.post(
            "/api/accounts/mock",
            json={
                "workspace_id": workspace_id,
                "platform": "tiktok",
                "external_account_id": "smoke-test-account",
            },
        )
        account_response.raise_for_status()
        job_response = client.post(
            "/api/queue",
            json={
                "workspace_id": workspace_id,
                "draft_id": draft["id"],
                "social_account_id": account_response.json()["id"],
                "scheduled_at": datetime.now(timezone.utc).isoformat(),
                "idempotency_key": str(uuid4()),
                "platform_options": {
                    "consent": True,
                    "privacy_level": "SELF_ONLY",
                },
            },
        )
        job_response.raise_for_status()
        job = job_response.json()

        publish_response = client.post("/api/worker/run-once", json={})
        publish_response.raise_for_status()
        assert publish_response.json()["published"] == 1

        metrics_response = client.post(f"/api/queue/{job['id']}/metrics/ingest")
        metrics_response.raise_for_status()
        assert metrics_response.json()["performance_score"] == 50

        feedback_response = client.get(
            f"/api/workspaces/{workspace_id}/feedback/top?platform=tiktok"
        )
        feedback_response.raise_for_status()
        assert len(feedback_response.json()["items"]) == 1
        UUID(asset_id)
        print("Smoke workflow passed: asset -> draft -> queue -> mock publish -> metrics -> feedback")


if __name__ == "__main__":
    main()
