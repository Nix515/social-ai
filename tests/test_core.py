import base64
import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.observability import redact_secrets
from app.core.security import TokenCipher
from app.platforms.base import ProviderError
from app.platforms.live import LivePlatformAdapter
from app.platforms.mock import MockPlatformAdapter
from app.repository import MemoryRepository, RepositoryError, SupabaseRepository
from app.schemas import DraftContent, MetricsIn
from app.services.generation import GenerationError, OpenAIGenerator, generate_validated
from app.services.scoring import performance_score
from app.services.trends import normalize_trends
from app.workers.metrics import MetricsIngestionWorker
from app.workers.posting import PostingQueueWorker


def test_token_cipher_authenticates_ciphertext():
    cipher = TokenCipher(base64.urlsafe_b64encode(b"k" * 32).decode())
    encrypted = cipher.encrypt("sensitive-token-value")
    assert b"sensitive-token-value" not in encrypted
    assert cipher.decrypt(encrypted) == "sensitive-token-value"
    tampered = encrypted[:-1] + bytes([encrypted[-1] ^ 1])
    with pytest.raises(Exception):
        cipher.decrypt(tampered)


def test_secret_redaction_and_production_mode_guard():
    message = redact_secrets(
        'access_token="do-not-log" Authorization: Bearer abc.def client_secret=hidden'
    )
    assert "do-not-log" not in message
    assert "abc.def" not in message
    with pytest.raises(ValueError):
        Settings(app_env="production", app_mode="mock")
    key = base64.urlsafe_b64encode(b"k" * 32).decode()
    production = {
        "app_env": "production",
        "app_mode": "supabase",
        "supabase_url": "https://example.supabase.co",
        "supabase_anon_key": "anon",
        "supabase_service_role_key": "service",
        "token_encryption_key": key,
    }
    with pytest.raises(ValueError):
        Settings(**production, app_public_url="http://example.com")
    with pytest.raises(ValueError):
        Settings(**production, app_public_url="https://example.com/app")


def test_default_settings_select_persistent_supabase_mode():
    settings = Settings()
    assert settings.app_mode == "supabase"
    assert settings.supabase_configured is False
    with pytest.raises(ValueError, match="Required application settings"):
        Settings(app_env="production", app_mode="supabase")


def test_draft_schema_rejects_unknown_fields_and_invalid_ranges():
    data = {
        "platform": "tiktok",
        "format": "short_video",
        "caption": "A useful caption",
        "hook": {"category": "claim", "text": "Start with a useful idea"},
        "not_a_field": True,
    }
    with pytest.raises(ValidationError):
        DraftContent.model_validate(data)
    data.pop("not_a_field")
    data["cuts"] = [{"start_seconds": 4, "end_seconds": 3}]
    with pytest.raises(ValidationError):
        DraftContent.model_validate(data)


def test_performance_score_is_bounded_and_relative_not_raw_scale():
    baseline = [
        MetricsIn(reach=100, saves=4, shares=2, completion_rate=0.2, ctr=0.01),
        MetricsIn(reach=120, saves=5, shares=3, completion_rate=0.3, ctr=0.02),
        MetricsIn(reach=80, saves=2, shares=1, completion_rate=0.1, ctr=0.005),
    ]
    ordinary = performance_score(baseline[1], baseline)
    viral = performance_score(
        MetricsIn(reach=1_000_000, saves=200_000, shares=150_000, completion_rate=1, ctr=1),
        baseline,
    )
    assert 0 <= ordinary <= 100
    assert viral == 100


@pytest.mark.asyncio
async def test_queue_idempotency_lease_and_retry_dead_letter():
    repository = MemoryRepository()
    workspace_id = str(uuid4())
    asset = await repository.create_asset(workspace_id, "Idea", "Explain the idea")
    content = DraftContent(
        platform="tiktok",
        format="short_video",
        caption="A useful caption",
        hook={"category": "claim", "text": "A useful opening"},
    )
    draft = await repository.save_draft(workspace_id, asset["id"], content)
    account = await repository.create_mock_account(workspace_id, "tiktok", "account-1")
    now = datetime.now(timezone.utc)
    payload = {
        "workspace_id": workspace_id,
        "draft_id": draft["id"],
        "social_account_id": account["id"],
        "scheduled_at": now,
        "idempotency_key": "one-request",
    }
    job = await repository.enqueue(payload)
    duplicate = await repository.enqueue(payload)
    assert duplicate["id"] == job["id"]

    claimed = await repository.claim_jobs("worker-1", 1, 60, 2)
    assert [row["id"] for row in claimed] == [job["id"]]
    with pytest.raises(RepositoryError):
        await repository.complete_job(job["id"], "worker-2", "wrong-worker")

    await repository.fail_job(job["id"], "worker-1", "temporary", 2)
    assert repository.queue[job["id"]]["status"] == "retry"
    repository.queue[job["id"]]["scheduled_at"] = (now - timedelta(seconds=1)).isoformat()
    claimed_again = await repository.claim_jobs("worker-2", 1, 60, 2)
    assert claimed_again[0]["attempt_count"] == 2
    await repository.fail_job(job["id"], "worker-2", "temporary", 2)
    assert repository.queue[job["id"]]["status"] == "dead_letter"


@pytest.mark.asyncio
async def test_supabase_oauth_state_maps_rpc_verifier_for_callback():
    repository = SupabaseRepository("https://example.supabase.co", "anon", "service", "assets")
    rpc_row = {
        "workspace_id": str(uuid4()),
        "user_id": str(uuid4()),
        "platform": "tiktok",
        "code_verifier": "server-stored-pkce-verifier",
    }

    async def request(method, path, **kwargs):
        assert method == "POST"
        assert path == "/rest/v1/rpc/consume_social_oauth_state"
        return [rpc_row]

    repository._request = request
    result = await repository.consume_oauth_state("state-value", rpc_row["user_id"])
    assert result["verifier"] == "server-stored-pkce-verifier"
    assert result["platform"] == "tiktok"


def test_trend_normalization_discards_expired_and_deduplicates():
    from app.schemas import TrendRecord

    now = datetime.now(timezone.utc)
    items = [
        TrendRecord(
            platform="instagram",
            kind="hashtag",
            identifier="#Ideas",
            velocity=2,
            fetched_at=now - timedelta(minutes=5),
            expires_at=now + timedelta(hours=1),
        ),
        TrendRecord(
            platform="instagram",
            kind="hashtag",
            identifier="#ideas",
            velocity=5,
            fetched_at=now,
            expires_at=now + timedelta(hours=1),
        ),
        TrendRecord(
            platform="instagram",
            kind="audio",
            identifier="old-audio",
            fetched_at=now - timedelta(days=2),
            expires_at=now - timedelta(hours=1),
        ),
    ]
    normalized = normalize_trends(items)
    assert len(normalized) == 1
    assert normalized[0].velocity == 5


@pytest.mark.asyncio
async def test_generation_provider_gets_one_schema_repair_attempt():
    class BrokenThenValid:
        def __init__(self):
            self.repairs = []

        async def generate(self, source_text, platform, goal, repair=None, context=None):
            self.repairs.append(repair)
            if repair is None:
                return {"platform": platform, "unknown": True}
            return {
                "platform": platform,
                "format": "short_video",
                "caption": "A valid caption",
                "hook": {"category": "claim", "text": "An opening"},
            }

    provider = BrokenThenValid()
    result = await generate_validated(provider, "idea", "tiktok", "engagement")
    assert result.caption == "A valid caption"
    assert provider.repairs[0] is None
    assert provider.repairs[1]

    class AlwaysBroken:
        async def generate(self, source_text, platform, goal, repair=None, context=None):
            return {"invalid": True}

    with pytest.raises(GenerationError):
        await generate_validated(AlwaysBroken(), "idea", "tiktok", "engagement")


@pytest.mark.asyncio
async def test_openai_generation_uses_server_key_and_validates_structured_result():
    def handler(request):
        assert request.headers["authorization"] == "Bearer server-only-key"
        body = json.loads(request.content)
        assert body["model"] == "test-model"
        assert body["response_format"] == {"type": "json_object"}
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "platform": "instagram",
                                    "format": "reel",
                                    "caption": "A helpful post",
                                    "hook": {
                                        "category": "claim",
                                        "text": "Make this your first step",
                                    },
                                }
                            )
                        }
                    }
                ]
            },
        )

    provider = OpenAIGenerator(
        "server-only-key",
        "test-model",
        transport=httpx.MockTransport(handler),
    )
    result = await generate_validated(
        provider,
        "An idea",
        "instagram",
        "education",
        context={"brand_voice": {"tone": "warm"}},
    )
    assert result.caption == "A helpful post"


@pytest.mark.asyncio
async def test_instagram_ambiguous_publish_result_is_not_automatically_retried():
    adapter = LivePlatformAdapter("instagram")
    calls = []

    async def request(method, url, *, token, params=None, **kwargs):
        calls.append(url)
        if url.endswith("/media"):
            return {"id": "container-id"}
        if url.endswith("/container-id"):
            return {"status_code": "FINISHED"}
        raise ProviderError("Instagram API timed out")

    adapter._request = request
    with pytest.raises(ProviderError) as error:
        await adapter.publish(
            {"external_account_id": "account", "access_token": "secret"},
            {
                "media_url": "https://media.example/video.mp4",
                "content": {"format": "reel", "caption": "A caption"},
            },
            "idempotency-key",
        )

    assert error.value.retryable is False
    assert "secret" not in str(error.value)
    assert len(calls) == 3


@pytest.mark.asyncio
async def test_metrics_worker_collects_due_windows_once():
    repository = MemoryRepository()
    workspace_id = str(uuid4())
    asset = await repository.create_asset(workspace_id, "Video", "A useful brief")
    draft = await repository.save_draft(
        workspace_id,
        asset["id"],
        DraftContent(
            platform="tiktok",
            format="short_video",
            caption="A clear caption",
            hook={"category": "claim", "text": "A useful hook"},
        ),
    )
    account = await repository.create_mock_account(workspace_id, "tiktok", "account")
    job = await repository.enqueue(
        {
            "workspace_id": workspace_id,
            "draft_id": draft["id"],
            "social_account_id": account["id"],
            "scheduled_at": datetime.now(timezone.utc),
            "idempotency_key": "metric-windows",
        }
    )
    claimed = await repository.claim_jobs("poster", 1, 60, 3)
    adapter = MockPlatformAdapter("tiktok")
    result = await adapter.publish(account, draft, job["idempotency_key"])
    await repository.complete_job(job["id"], "poster", result.external_post_id)
    repository.queue[job["id"]]["published_at"] = (
        datetime.now(timezone.utc) - timedelta(days=8)
    ).isoformat()

    metrics_worker = MetricsIngestionWorker(repository, {"tiktok": adapter})
    assert await metrics_worker.run_once() == 3
    assert await metrics_worker.run_once() == 0
    assert {row["collection_window"] for row in repository.metrics} == {"1h", "24h", "7d"}


@pytest.mark.asyncio
async def test_metrics_worker_continues_after_one_job_fails(caplog):
    class DueJobs:
        async def due_metrics_jobs(self, limit):
            return [
                {"id": "bad-job", "workspace_id": "workspace", "collection_window": "1h"},
                {"id": "good-job", "workspace_id": "workspace", "collection_window": "1h"},
            ]

    worker = MetricsIngestionWorker(DueJobs(), {})

    async def ingest(workspace_id, job, collection_window):
        if job["id"] == "bad-job":
            raise RuntimeError("provider temporarily unavailable")
        return {"id": job["id"]}

    worker.ingest_published_job = ingest
    assert await worker.run_once() == 1
    assert "bad-job" in caplog.text


@pytest.mark.asyncio
async def test_reauthorization_failure_marks_account_and_notifies_workspace():
    repository = MemoryRepository()
    workspace_id = str(uuid4())
    asset = await repository.create_asset(workspace_id, "Idea", "Short brief")
    draft = await repository.save_draft(
        workspace_id,
        asset["id"],
        DraftContent(
            platform="instagram",
            format="reel",
            caption="A caption",
            hook={"category": "claim", "text": "An opening"},
        ),
    )
    account = await repository.create_mock_account(
        workspace_id, "instagram", "expired-account"
    )
    job = await repository.enqueue(
        {
            "workspace_id": workspace_id,
            "draft_id": draft["id"],
            "social_account_id": account["id"],
            "scheduled_at": datetime.now(timezone.utc),
            "idempotency_key": "reauth-case",
        }
    )

    class ExpiredAdapter:
        async def publish(self, account, draft, idempotency_key):
            raise ProviderError(
                "access_token=secret-value",
                retryable=False,
                reauth_required=True,
            )

    worker = PostingQueueWorker(
        repository, {"instagram": ExpiredAdapter()}, max_attempts=3
    )
    result = await worker.run_once()
    assert result.failed == 1
    assert repository.accounts[account["id"]]["connection_status"] == "needs_reauth"
    assert len(repository.notifications) == 1
    assert repository.queue[job["id"]]["status"] == "dead_letter"
    assert "secret-value" not in repository.queue[job["id"]]["last_error"]
