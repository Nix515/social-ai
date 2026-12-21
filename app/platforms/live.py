import asyncio
import logging
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx

from app.platforms.base import PlatformAdapter, ProviderError, PublishResult
from app.schemas import MetricsIn

logger = logging.getLogger(__name__)


class LivePlatformAdapter(PlatformAdapter):
    def __init__(
        self,
        platform: str,
        *,
        instagram_api_version: str = "v27.0",
        tiktok_client_key: str = "",
        tiktok_client_secret: str = "",
    ):
        self.platform = platform
        self.instagram_api_version = instagram_api_version
        self.tiktok_client_key = tiktok_client_key
        self.tiktok_client_secret = tiktok_client_secret

    async def connect(self, authorization_code: str, redirect_uri: str) -> dict:
        raise ProviderError("Use the configured OAuth adapter for account connection", retryable=False)

    async def refresh_token(self, refresh_token: str) -> dict:
        raise ProviderError("Use the configured OAuth adapter for token refresh", retryable=False)

    async def _request(
        self,
        method: str,
        url: str,
        *,
        token: str,
        json_body: dict | None = None,
        params: dict | None = None,
        data: dict | None = None,
    ) -> dict:
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.request(
                    method,
                    url,
                    headers={"Authorization": f"Bearer {token}"},
                    json=json_body,
                    params=params,
                    data=data,
                )
        except httpx.TimeoutException as exc:
            raise ProviderError(f"{self.platform} API timed out") from exc
        except httpx.HTTPError as exc:
            raise ProviderError(f"{self.platform} API is unavailable") from exc
        if response.status_code == 401:
            raise ProviderError(
                f"{self.platform} authorization expired",
                retryable=False,
                reauth_required=True,
            )
        if response.status_code == 429:
            raise ProviderError(f"{self.platform} rate limit reached")
        if response.is_error:
            logger.warning("%s API returned HTTP %s", self.platform, response.status_code)
            raise ProviderError(f"{self.platform} rejected the request")
        try:
            payload = response.json()
        except ValueError as exc:
            raise ProviderError(f"{self.platform} returned invalid JSON") from exc
        if isinstance(payload, dict) and payload.get("error"):
            error = payload["error"]
            code = error.get("code") if isinstance(error, dict) else str(error)
            if code not in {"ok", "0"}:
                if code in {"access_token_invalid", "scope_not_authorized"}:
                    raise ProviderError(
                        f"{self.platform} authorization needs attention",
                        retryable=False,
                        reauth_required=True,
                    )
                if code in {"rate_limit_exceeded", "spam_risk_too_many_posts"}:
                    raise ProviderError(f"{self.platform} rate limit reached")
                raise ProviderError(f"{self.platform} rejected the request")
        return payload

    async def fetch_creator_info(self, account: dict) -> dict:
        if self.platform != "tiktok":
            raise ProviderError("Creator settings are only available for TikTok", retryable=False)
        payload = await self._request(
            "POST",
            "https://open.tiktokapis.com/v2/post/publish/creator_info/query/",
            token=account["access_token"],
            json_body={},
        )
        return payload.get("data") or {}

    async def publish(self, account: dict, draft: dict, idempotency_key: str) -> PublishResult:
        if self.platform == "instagram":
            return await self._publish_instagram(account, draft)
        if self.platform == "tiktok":
            return await self._publish_tiktok(account, draft)
        raise ProviderError("WhatsApp Status publishing is not supported by the Cloud API", retryable=False)

    async def _publish_instagram(self, account: dict, draft: dict) -> PublishResult:
        media_url = draft.get("media_url")
        if not media_url:
            raise ProviderError("Instagram Reels require a processed video asset", retryable=False)
        content = draft.get("content") or draft
        if content.get("format") != "reel":
            raise ProviderError("This Instagram adapter supports Reels only", retryable=False)
        api_base = f"https://graph.instagram.com/{self.instagram_api_version}"
        payload = await self._request(
            "POST",
            f"{api_base}/{quote(account['external_account_id'], safe='')}/media",
            token=account["access_token"],
            params={
                "media_type": "REELS",
                "video_url": media_url,
                "caption": content.get("caption", "")[:2200],
                "share_to_feed": "true",
            },
        )
        creation_id = payload.get("id")
        if not creation_id:
            raise ProviderError("Instagram did not create a media container")
        for _ in range(60):
            status = await self._request(
                "GET",
                f"{api_base}/{quote(creation_id, safe='')}",
                token=account["access_token"],
                params={"fields": "status_code"},
            )
            status_code = status.get("status_code")
            if status_code == "FINISHED":
                break
            if status_code in {"ERROR", "EXPIRED"}:
                raise ProviderError("Instagram media container processing failed", retryable=False)
            await asyncio.sleep(3)
        else:
            raise ProviderError("Instagram media container is still processing")
        try:
            published = await self._request(
                "POST",
                f"{api_base}/{quote(account['external_account_id'], safe='')}/media_publish",
                token=account["access_token"],
                params={"creation_id": creation_id},
            )
        except ProviderError as exc:
            if exc.reauth_required:
                raise
            raise ProviderError(
                "Instagram publish result is uncertain; reconcile the container before retrying",
                retryable=False,
            ) from exc
        post_id = published.get("id")
        if not post_id:
            raise ProviderError("Instagram did not confirm the published post")
        return PublishResult(external_post_id=post_id, published_at=datetime.now(timezone.utc))

    async def _publish_tiktok(self, account: dict, draft: dict) -> PublishResult:
        options = draft.get("platform_options") or {}
        if not options.get("consent"):
            raise ProviderError("TikTok Direct Post requires explicit user consent", retryable=False)
        media = draft.get("media_bytes")
        if not media:
            raise ProviderError("TikTok Direct Post requires a processed video file", retryable=False)
        creator = await self.fetch_creator_info(account)
        privacy = options.get("privacy_level")
        if privacy not in creator.get("privacy_level_options", []):
            raise ProviderError("Selected TikTok privacy setting is no longer available", retryable=False)
        duration = draft.get("duration_seconds") or 0
        if duration and duration > creator.get("max_video_post_duration_sec", 0):
            raise ProviderError("Video exceeds this creator's current duration limit", retryable=False)

        chunk_size = 10 * 1024 * 1024
        total_size = len(media)
        total_chunks = max(1, (total_size + chunk_size - 1) // chunk_size)
        content = draft.get("content") or draft
        payload = await self._request(
            "POST",
            "https://open.tiktokapis.com/v2/post/publish/video/init/",
            token=account["access_token"],
            json_body={
                "post_info": {
                    "title": content.get("caption", "")[:2200],
                    "privacy_level": privacy,
                    "disable_comment": bool(options.get("disable_comment", creator.get("comment_disabled", False))),
                    "disable_duet": bool(options.get("disable_duet", creator.get("duet_disabled", False))),
                    "disable_stitch": bool(options.get("disable_stitch", creator.get("stitch_disabled", False))),
                },
                "source_info": {
                    "source": "FILE_UPLOAD",
                    "video_size": total_size,
                    "chunk_size": min(chunk_size, total_size),
                    "total_chunk_count": total_chunks,
                },
            },
        )
        data = payload.get("data") or {}
        publish_id = data.get("publish_id")
        upload_url = data.get("upload_url")
        if not publish_id or not upload_url:
            raise ProviderError("TikTok did not return an upload session")

        try:
            async with httpx.AsyncClient(timeout=120) as client:
                for index in range(total_chunks):
                    start = index * chunk_size
                    end = min(start + chunk_size, total_size) - 1
                    part = media[start : end + 1]
                    response = await client.put(
                        upload_url,
                        headers={
                            "Content-Type": "video/mp4",
                            "Content-Length": str(len(part)),
                            "Content-Range": f"bytes {start}-{end}/{total_size}",
                        },
                        content=part,
                    )
                    if response.is_error:
                        logger.warning("TikTok upload returned HTTP %s", response.status_code)
                        raise ProviderError("TikTok media upload failed", retryable=False)
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"TikTok publish {publish_id} upload result is uncertain",
                retryable=False,
            ) from exc
        except ProviderError as exc:
            if exc.reauth_required:
                raise
            raise ProviderError(
                f"TikTok publish {publish_id} upload result is uncertain",
                retryable=False,
            ) from exc

        try:
            for _ in range(60):
                status = await self._request(
                    "POST",
                    "https://open.tiktokapis.com/v2/post/publish/status/fetch/",
                    token=account["access_token"],
                    json_body={"publish_id": publish_id},
                )
                data = status.get("data") or {}
                state = data.get("status")
                if state == "PUBLISH_COMPLETE":
                    return PublishResult(
                        external_post_id=str(
                            data.get("publicaly_available_post_id", [publish_id])[0]
                        ),
                        published_at=datetime.now(timezone.utc),
                    )
                if state in {"FAILED", "PUBLISH_FAILED"}:
                    raise ProviderError("TikTok post processing failed", retryable=False)
                await asyncio.sleep(3)
            raise ProviderError(
                f"TikTok publish {publish_id} has not completed yet",
                retryable=False,
            )
        except ProviderError as exc:
            if exc.reauth_required or not exc.retryable:
                raise
            raise ProviderError(
                f"TikTok publish {publish_id} status is uncertain; reconcile before retrying",
                retryable=False,
            ) from exc

    async def fetch_metrics(self, account: dict, external_post_id: str) -> MetricsIn:
        if self.platform == "instagram":
            payload = await self._request(
                "GET",
                f"https://graph.instagram.com/{self.instagram_api_version}/"
                f"{quote(external_post_id, safe='')}/insights",
                token=account["access_token"],
                params={"metric": "reach,saved,shares,views"},
            )
            values = {
                item["name"]: item.get("values", [{}])[0].get("value", 0)
                for item in payload.get("data", [])
            }
            return MetricsIn(
                impressions=values.get("views", 0),
                reach=values.get("reach", 0),
                saves=values.get("saved", 0),
                shares=values.get("shares", 0),
            )
        if self.platform == "tiktok":
            payload = await self._request(
                "POST",
                "https://open.tiktokapis.com/v2/video/query/",
                token=account["access_token"],
                json_body={"filters": {"video_ids": [external_post_id]}},
                params={
                    "fields": "id,view_count,share_count,comment_count,like_count"
                },
            )
            item = (payload.get("data") or {}).get("videos", [{}])[0]
            views = int(item.get("view_count", 0))
            return MetricsIn(
                impressions=views,
                reach=views,
                saves=int(item.get("collect_count", 0)),
                shares=int(item.get("share_count", 0)),
            )
        raise ProviderError("WhatsApp Status metrics are not available", retryable=False)

    async def validate_media(self, media: dict) -> list[str]:
        issues: list[str] = []
        if media.get("media_type") != "video/mp4":
            issues.append("Publishing requires a video/mp4 asset")
        if not media.get("media_url") and not media.get("media_bytes"):
            issues.append("No media file is available")
        return issues
