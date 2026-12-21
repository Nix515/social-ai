import hashlib
from datetime import datetime, timezone

from app.platforms.base import PlatformAdapter, ProviderError, PublishResult
from app.schemas import MetricsIn, Platform


class MockPlatformAdapter(PlatformAdapter):
    def __init__(self, platform: Platform):
        self.platform = platform

    async def connect(self, authorization_code: str, redirect_uri: str) -> dict:
        if not authorization_code:
            raise ProviderError("Authorization code is required", retryable=False)
        return {"platform": self.platform, "connected": True}

    async def refresh_token(self, refresh_token: str) -> dict:
        if not refresh_token:
            raise ProviderError("Refresh token is required", retryable=False, reauth_required=True)
        return {"access_token": "mock-refreshed-token"}

    async def publish(self, account: dict, draft: dict, idempotency_key: str) -> PublishResult:
        if account.get("platform") != self.platform:
            raise ProviderError("Account platform does not match adapter", retryable=False)
        post_id = hashlib.sha256(idempotency_key.encode()).hexdigest()[:20]
        return PublishResult(external_post_id=f"mock-{post_id}", published_at=datetime.now(timezone.utc))

    async def fetch_metrics(self, account: dict, external_post_id: str) -> MetricsIn:
        return MetricsIn(
            impressions=1200,
            reach=950,
            saves=43,
            shares=27,
            watch_time_seconds=3800,
            completion_rate=0.42,
            ctr=0.035,
        )

    async def validate_media(self, media: dict) -> list[str]:
        issues: list[str] = []
        if media.get("duration_seconds", 0) > 600:
            issues.append("Mock media validation: duration exceeds 10 minutes")
        return issues
