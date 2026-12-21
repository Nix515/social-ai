from datetime import datetime
from typing import Protocol

from pydantic import BaseModel

from app.schemas import MetricsIn, Platform


class PublishResult(BaseModel):
    external_post_id: str
    published_at: datetime


class PlatformAdapter(Protocol):
    platform: Platform

    async def connect(self, authorization_code: str, redirect_uri: str) -> dict: ...
    async def refresh_token(self, refresh_token: str) -> dict: ...
    async def publish(self, account: dict, draft: dict, idempotency_key: str) -> PublishResult: ...
    async def fetch_metrics(self, account: dict, external_post_id: str) -> MetricsIn: ...
    async def validate_media(self, media: dict) -> list[str]: ...


class ProviderError(Exception):
    def __init__(self, message: str, *, retryable: bool = True, reauth_required: bool = False):
        super().__init__(message)
        self.retryable = retryable
        self.reauth_required = reauth_required
