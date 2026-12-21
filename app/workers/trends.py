from typing import Protocol

from app.schemas import Platform, TrendRecord
from app.services.trends import normalize_trends


class TrendProvider(Protocol):
    async def fetch(self, platform: Platform, niche: str) -> list[TrendRecord]: ...


class TrendRefreshWorker:
    def __init__(self, repository, providers: list[TrendProvider]):
        self.repository = repository
        self.providers = providers

    async def refresh(
        self, workspace_id: str, platforms: list[Platform], niche: str
    ) -> int:
        fetched: list[TrendRecord] = []
        for platform in dict.fromkeys(platforms):
            for provider in self.providers:
                fetched.extend(await provider.fetch(platform, niche))
        normalized = normalize_trends(fetched)
        for trend in normalized:
            await self.repository.add_trend(
                workspace_id, trend.model_dump(mode="json")
            )
        return len(normalized)
