from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)


Platform = Literal["instagram", "whatsapp", "tiktok"]
NonEmpty = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AssetCreate(StrictModel):
    workspace_id: UUID
    title: NonEmpty = Field(max_length=180)
    text: str = Field(default="", max_length=50_000)


class AuthCredentials(StrictModel):
    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=320)]
    password: Annotated[str, StringConstraints(min_length=8, max_length=256)]


class SignUpRequest(AuthCredentials):
    display_name: str = Field(default="", max_length=160)


class WorkspaceCreate(StrictModel):
    name: NonEmpty = Field(max_length=160)


class AssetOut(StrictModel):
    id: UUID
    workspace_id: UUID
    title: str
    source_text: str
    storage_path: str | None = None
    media_type: str | None = None
    size_bytes: int | None = None
    created_at: datetime


class GenerateRequest(StrictModel):
    workspace_id: UUID
    source_asset_id: UUID
    platforms: list[Platform] = Field(min_length=1, max_length=3)
    goal: str = Field(default="engagement", max_length=120)


class BrandVoiceInput(StrictModel):
    voice_name: str = Field(default="Default", min_length=1, max_length=120)
    tone: str = Field(default="", max_length=4000)
    audience: str = Field(default="", max_length=4000)
    do_not_say: list[str] = Field(default_factory=list, max_length=100)
    example_phrases: list[str] = Field(default_factory=list, max_length=100)
    settings: dict = Field(default_factory=dict)


class HookStructure(StrictModel):
    category: Literal["question", "claim", "story", "demonstration", "problem_solution"]
    text: NonEmpty = Field(max_length=240)


class Cut(StrictModel):
    start_seconds: float = Field(ge=0)
    end_seconds: float = Field(gt=0)

    @model_validator(mode="after")
    def end_after_start(self):
        if self.end_seconds <= self.start_seconds:
            raise ValueError("end_seconds must be greater than start_seconds")
        return self


class AdVariant(StrictModel):
    headline: NonEmpty = Field(max_length=100)
    primary_text: NonEmpty = Field(max_length=1500)
    cta: NonEmpty = Field(max_length=80)
    value_proposition: NonEmpty = Field(max_length=300)


class DraftContent(StrictModel):
    platform: Platform
    format: Literal["reel", "carousel", "story", "status", "short_video", "text"]
    caption: NonEmpty = Field(max_length=2200)
    script: str = Field(default="", max_length=8000)
    hook: HookStructure
    hashtags: list[str] = Field(default_factory=list, max_length=30)
    audio_ref: str | None = Field(default=None, max_length=300)
    cuts: list[Cut] = Field(default_factory=list, max_length=100)
    cover_text: str | None = Field(default=None, max_length=80)
    variants: list[str] = Field(default_factory=list, max_length=5)
    business_ads: list[AdVariant] = Field(default_factory=list, max_length=3)


class DraftOut(StrictModel):
    id: UUID
    workspace_id: UUID
    source_asset_id: UUID
    content: DraftContent
    status: Literal["draft", "approved", "queued", "published", "failed"] = "draft"
    created_at: datetime


class QueueCreate(StrictModel):
    workspace_id: UUID
    draft_id: UUID
    social_account_id: UUID
    scheduled_at: datetime
    idempotency_key: NonEmpty = Field(max_length=200)
    platform_options: dict = Field(default_factory=dict)

    @field_validator("scheduled_at")
    @classmethod
    def scheduled_at_is_timezone_aware(cls, value: datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("scheduled_at must include a timezone")
        return value


class QueueOut(StrictModel):
    id: UUID
    workspace_id: UUID
    draft_id: UUID
    social_account_id: UUID
    scheduled_at: datetime
    status: Literal["queued", "processing", "published", "failed", "retry", "dead_letter"]
    attempt_count: int
    idempotency_key: str
    external_post_id: str | None = None
    last_error: str | None = None


class MockAccountCreate(StrictModel):
    workspace_id: UUID
    platform: Platform
    external_account_id: NonEmpty = Field(max_length=200)


class MetricsIn(StrictModel):
    impressions: int = Field(default=0, ge=0)
    reach: int = Field(default=0, ge=0)
    saves: int = Field(default=0, ge=0)
    shares: int = Field(default=0, ge=0)
    watch_time_seconds: float = Field(default=0, ge=0)
    completion_rate: float = Field(default=0, ge=0, le=1)
    ctr: float = Field(default=0, ge=0, le=1)


class WorkerResult(StrictModel):
    claimed: int
    published: int
    failed: int


class TrendRecord(StrictModel):
    platform: Platform
    kind: Literal["hashtag", "audio", "pattern"]
    identifier: NonEmpty = Field(max_length=300)
    velocity: float = 0
    engagement_score: float = Field(default=0, ge=0)
    niche_relevance: float = Field(default=0, ge=0, le=1)
    fetched_at: datetime
    expires_at: datetime

    @model_validator(mode="after")
    def trend_times_are_valid(self):
        if (
            self.fetched_at.tzinfo is None
            or self.expires_at.tzinfo is None
            or self.fetched_at.utcoffset() is None
            or self.expires_at.utcoffset() is None
        ):
            raise ValueError("Trend timestamps must include a timezone")
        if self.expires_at <= self.fetched_at:
            raise ValueError("expires_at must be later than fetched_at")
        return self


class WebhookEvent(StrictModel):
    workspace_id: UUID
    event_type: NonEmpty
    external_id: NonEmpty
    payload: dict
