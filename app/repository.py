import asyncio
import hashlib
import hmac
import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

import httpx

from app.schemas import DraftContent, MetricsIn
from app.services.scoring import performance_score

logger = logging.getLogger(__name__)


class RepositoryError(Exception):
    pass


class AuthenticationError(Exception):
    pass


class MemoryRepository:
    """Deterministic, process-local repository used only by APP_MODE=mock."""

    def __init__(self):
        self.assets: dict[str, dict] = {}
        self.drafts: dict[str, dict] = {}
        self.accounts: dict[str, dict] = {}
        self.queue: dict[str, dict] = {}
        self.metrics: list[dict] = []
        self.trends: dict[tuple[str, str, str], dict] = {}
        self.brand_voices: dict[str, dict] = {}
        self.notifications: list[dict] = []
        self.workspaces: dict[str, dict] = {}
        self.oauth_states: dict[str, dict] = {}
        self.mock_users: dict[str, dict] = {}
        self.mock_access_tokens: dict[str, dict] = {}
        self.mock_refresh_tokens: dict[str, str] = {}
        self._lock = asyncio.Lock()

    async def get_user(self, token: str | None) -> dict:
        if token == "dev":
            return {"id": "00000000-0000-4000-8000-000000000001"}
        user = self.mock_access_tokens.get(token or "")
        if not user:
            raise RepositoryError("Mock session is invalid or expired")
        return dict(user)

    async def sign_in(self, email: str, password: str, settings) -> dict:
        normalized_email = email.casefold()
        if normalized_email == settings.mock_login_email.casefold():
            if password != settings.mock_login_password.get_secret_value():
                raise AuthenticationError("Email or password is incorrect")
            return {
                "access_token": "dev",
                "refresh_token": "dev",
                "expires_in": 86400,
                "user": await self.get_user("dev"),
            }
        account = self.mock_users.get(normalized_email)
        if not account or not hmac.compare_digest(
            account["password_hash"],
            self._mock_password_hash(password, account["salt"]),
        ):
            raise AuthenticationError("Email or password is incorrect")
        return self._issue_mock_session(account["user"])

    async def sign_up(
        self, email: str, password: str, display_name: str, settings=None
    ) -> dict:
        normalized_email = email.casefold()
        if settings and normalized_email == settings.mock_login_email.casefold():
            raise AuthenticationError("An account with this email already exists")
        async with self._lock:
            if normalized_email in self.mock_users:
                raise AuthenticationError("An account with this email already exists")
            user = {
                "id": str(uuid.uuid4()),
                "email": email,
                "display_name": display_name,
            }
            salt = secrets.token_bytes(16)
            self.mock_users[normalized_email] = {
                "user": user,
                "salt": salt,
                "password_hash": self._mock_password_hash(password, salt),
            }
        return self._issue_mock_session(user)

    async def refresh_session(self, refresh_token: str) -> dict:
        if refresh_token == "dev":
            return {
                "access_token": "dev",
                "refresh_token": "dev",
                "expires_in": 86400,
                "user": await self.get_user("dev"),
            }
        old_access = self.mock_refresh_tokens.pop(refresh_token, None)
        user = self.mock_access_tokens.pop(old_access or "", None)
        if not user:
            raise AuthenticationError("Session expired")
        return self._issue_mock_session(user)

    async def sign_out(self, access_token: str | None) -> None:
        if not access_token or access_token == "dev":
            return
        self.mock_access_tokens.pop(access_token, None)
        for refresh_token, session_access in list(self.mock_refresh_tokens.items()):
            if session_access == access_token:
                self.mock_refresh_tokens.pop(refresh_token, None)

    @staticmethod
    def _mock_password_hash(password: str, salt: bytes) -> bytes:
        return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)

    def _issue_mock_session(self, user: dict) -> dict:
        access_token = secrets.token_urlsafe(32)
        refresh_token = secrets.token_urlsafe(40)
        self.mock_access_tokens[access_token] = dict(user)
        self.mock_refresh_tokens[refresh_token] = access_token
        return {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_in": 3600,
            "user": dict(user),
        }

    async def ready(self) -> None:
        return None

    async def assert_workspace_member(self, user_id: str, workspace_id: str) -> None:
        workspace = self.workspaces.get(workspace_id)
        if not workspace or workspace["user_id"] != user_id:
            raise PermissionError("User is not a member of this workspace")

    async def create_workspace(self, name: str, user_id: str, access_token: str | None = None) -> dict:
        workspace = {
            "id": str(uuid.uuid4()),
            "name": name,
            "user_id": user_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        self.workspaces[workspace["id"]] = workspace
        return workspace

    async def list_workspaces(self, user_id: str) -> list[dict]:
        return [
            {"id": item["id"], "name": item["name"]}
            for item in self.workspaces.values()
            if item["user_id"] == user_id
        ]

    async def store_oauth_state(
        self, state: str, verifier: str, workspace_id: str, user_id: str, platform: str
    ) -> None:
        self.oauth_states[state] = {
            "verifier": verifier,
            "workspace_id": workspace_id,
            "user_id": user_id,
            "platform": platform,
            "expires_at": datetime.now(timezone.utc) + timedelta(minutes=10),
        }

    async def consume_oauth_state(self, state: str, user_id: str) -> dict | None:
        item = self.oauth_states.pop(state, None)
        if (
            not item
            or item["user_id"] != user_id
            or item["expires_at"] <= datetime.now(timezone.utc)
        ):
            return None
        return item

    async def save_social_account(
        self,
        workspace_id: str,
        platform: str,
        external_account_id: str,
        display_name: str,
        access_token_ciphertext: bytes,
        refresh_token_ciphertext: bytes | None,
        token_expires_at: str,
        scopes: list[str],
    ) -> dict:
        async with self._lock:
            for account in self.accounts.values():
                if (
                    account["workspace_id"] == workspace_id
                    and account["platform"] == platform
                    and account["external_account_id"] == external_account_id
                ):
                    account["access_token_ciphertext"] = access_token_ciphertext
                    account["refresh_token_ciphertext"] = refresh_token_ciphertext
                    account["token_expires_at"] = token_expires_at
                    account["connection_status"] = "connected"
                    account["display_name"] = display_name
                    return account
            account = {
                "id": str(uuid.uuid4()),
                "workspace_id": workspace_id,
                "platform": platform,
                "external_account_id": external_account_id,
                "display_name": display_name,
                "access_token_ciphertext": access_token_ciphertext,
                "refresh_token_ciphertext": refresh_token_ciphertext,
                "token_expires_at": token_expires_at,
                "scopes": scopes,
                "connection_status": "connected",
            }
            self.accounts[account["id"]] = account
            return account

    async def create_asset(self, workspace_id: str, title: str, text: str) -> dict:
        async with self._lock:
            asset = {
                "id": str(uuid.uuid4()),
                "workspace_id": workspace_id,
                "title": title,
                "source_text": text,
                "storage_path": None,
                "media_type": None,
                "size_bytes": None,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            self.assets[asset["id"]] = asset
            return asset

    async def add_uploaded_asset(
        self,
        workspace_id: str,
        title: str,
        filename: str,
        media_type: str,
        content: bytes,
        source_text: str = "",
    ) -> dict:
        async with self._lock:
            asset_id = str(uuid.uuid4())
            asset = {
                "id": asset_id,
                "workspace_id": workspace_id,
                "title": title,
                "source_text": source_text,
                "storage_path": f"{workspace_id}/{asset_id}/{filename}",
                "media_type": media_type,
                "size_bytes": len(content),
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            self.assets[asset_id] = asset
            return asset

    async def get_asset(self, workspace_id: str, asset_id: str) -> dict | None:
        asset = self.assets.get(asset_id)
        return asset if asset and asset["workspace_id"] == workspace_id else None

    async def save_draft(
        self, workspace_id: str, asset_id: str, content: DraftContent
    ) -> dict:
        async with self._lock:
            asset = await self.get_asset(workspace_id, asset_id)
            if not asset:
                raise RepositoryError("Source asset was not found in this workspace")
            draft = {
                "id": str(uuid.uuid4()),
                "workspace_id": workspace_id,
                "source_asset_id": asset_id,
                "content": content.model_dump(mode="json"),
                "status": "draft",
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            self.drafts[draft["id"]] = draft
            return draft

    async def get_draft(self, workspace_id: str, draft_id: str) -> dict | None:
        draft = self.drafts.get(draft_id)
        return draft if draft and draft["workspace_id"] == workspace_id else None

    async def list_drafts(self, workspace_id: str, limit: int = 50) -> list[dict]:
        items = [
            dict(draft)
            for draft in self.drafts.values()
            if draft["workspace_id"] == workspace_id
        ]
        return sorted(items, key=lambda item: item["created_at"], reverse=True)[:limit]

    async def create_mock_account(
        self, workspace_id: str, platform: str, external_account_id: str
    ) -> dict:
        async with self._lock:
            account = {
                "id": str(uuid.uuid4()),
                "workspace_id": workspace_id,
                "platform": platform,
                "external_account_id": external_account_id,
                "display_name": external_account_id,
                "connection_status": "connected",
            }
            self.accounts[account["id"]] = account
            return account

    async def get_account(self, workspace_id: str, account_id: str) -> dict | None:
        account = self.accounts.get(account_id)
        return account if account and account["workspace_id"] == workspace_id else None

    async def list_accounts(self, workspace_id: str) -> list[dict]:
        return [
            {
                "id": item["id"],
                "platform": item["platform"],
                "external_account_id": item["external_account_id"],
                "display_name": item.get("display_name") or item["external_account_id"],
                "connection_status": item["connection_status"],
            }
            for item in self.accounts.values()
            if item["workspace_id"] == workspace_id
        ]

    async def extend_lease(self, job_id: str, worker_id: str, lease_seconds: int) -> bool:
        async with self._lock:
            job = self.queue.get(job_id)
            if (
                not job
                or job["status"] != "processing"
                or job["locked_by"] != worker_id
                or job["lease_until"] <= datetime.now(timezone.utc)
            ):
                return False
            job["lease_until"] = datetime.now(timezone.utc) + timedelta(seconds=lease_seconds)
            return True

    async def mark_account_needs_reauth(self, workspace_id: str, account_id: str) -> bool:
        account = await self.get_account(workspace_id, account_id)
        if not account or account["connection_status"] == "needs_reauth":
            return False
        account["connection_status"] = "needs_reauth"
        return True

    async def update_account_tokens(
        self,
        workspace_id: str,
        account_id: str,
        access_token_ciphertext: bytes,
        refresh_token_ciphertext: bytes | None,
        token_expires_at: str,
    ) -> None:
        account = await self.get_account(workspace_id, account_id)
        if not account:
            raise RepositoryError("Social account not found")
        account.update(
            access_token_ciphertext=access_token_ciphertext,
            refresh_token_ciphertext=refresh_token_ciphertext,
            token_expires_at=token_expires_at,
            connection_status="connected",
        )

    async def get_publish_media(self, workspace_id: str, asset_id: str | None) -> dict:
        return {}

    async def notify_workspace(self, workspace_id: str, event_type: str, message: str) -> None:
        self.notifications.append(
            {
                "id": str(uuid.uuid4()),
                "workspace_id": workspace_id,
                "event_type": event_type,
                "message": message,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        )

    async def list_notifications(self, workspace_id: str, user_id: str | None = None) -> list[dict]:
        return [
            item for item in self.notifications if item["workspace_id"] == workspace_id
        ]

    async def enqueue(self, payload: dict) -> dict:
        async with self._lock:
            for existing in self.queue.values():
                if (
                    existing["workspace_id"] == payload["workspace_id"]
                    and existing["idempotency_key"] == payload["idempotency_key"]
                ):
                    return existing
            draft = await self.get_draft(payload["workspace_id"], payload["draft_id"])
            account = await self.get_account(
                payload["workspace_id"], payload["social_account_id"]
            )
            if not draft or not account:
                raise RepositoryError("Draft or connected social account was not found")
            if draft["content"]["platform"] != account["platform"]:
                raise RepositoryError("Draft platform does not match the target account")
            job = {
                "id": str(uuid.uuid4()),
                **payload,
                "scheduled_at": payload["scheduled_at"].isoformat(),
                "status": "queued",
                "attempt_count": 0,
                "external_post_id": None,
                "published_at": None,
                "last_error": None,
                "locked_by": None,
                "lease_until": None,
            }
            self.queue[job["id"]] = job
            return job

    async def queue_depth(self, workspace_id: str) -> int:
        return sum(
            job["workspace_id"] == workspace_id
            and job["status"] in {"queued", "retry", "processing"}
            for job in self.queue.values()
        )

    async def list_queue(self, workspace_id: str, limit: int = 100) -> list[dict]:
        jobs = sorted(
            (
                job for job in self.queue.values()
                if job["workspace_id"] == workspace_id
            ),
            key=lambda job: job["scheduled_at"],
        )[:limit]
        result = []
        for job in jobs:
            draft = await self.get_draft(workspace_id, job["draft_id"])
            account = await self.get_account(workspace_id, job["social_account_id"])
            result.append(
                {
                    **job,
                    "content_drafts": {"content": draft.get("content")} if draft else {},
                    "social_accounts": (
                        {
                            "display_name": account.get("display_name"),
                            "external_account_id": account.get("external_account_id"),
                            "platform": account.get("platform"),
                        }
                        if account
                        else {}
                    ),
                }
            )
        return result

    async def claim_jobs(
        self, worker_id: str, limit: int, lease_seconds: int, max_attempts: int
    ) -> list[dict]:
        now = datetime.now(timezone.utc)
        async with self._lock:
            ready = []
            for job in self.queue.values():
                scheduled = datetime.fromisoformat(job["scheduled_at"])
                expired = job["status"] == "processing" and job["lease_until"] <= now
                due = job["status"] in {"queued", "retry"} and scheduled <= now
                if expired or due:
                    if job["attempt_count"] >= max_attempts:
                        job["status"] = "dead_letter"
                        job["last_error"] = "Maximum delivery attempts exceeded"
                        job["lease_until"] = None
                        continue
                    ready.append(job)
            ready.sort(key=lambda job: job["scheduled_at"])
            claimed = []
            for job in ready[:limit]:
                job["status"] = "processing"
                job["attempt_count"] += 1
                job["locked_by"] = worker_id
                job["lease_until"] = now + timedelta(seconds=lease_seconds)
                claimed.append(dict(job))
            return claimed

    async def complete_job(self, job_id: str, worker_id: str, external_post_id: str) -> None:
        async with self._lock:
            job = self.queue.get(job_id)
            if (
                not job
                or job["status"] != "processing"
                or job["locked_by"] != worker_id
                or job["lease_until"] <= datetime.now(timezone.utc)
            ):
                raise RepositoryError("Queue lease is no longer owned by this worker")
            job.update(
                status="published",
                external_post_id=external_post_id,
                published_at=datetime.now(timezone.utc).isoformat(),
                locked_by=None,
                lease_until=None,
                last_error=None,
            )

    async def fail_job(
        self, job_id: str, worker_id: str, error: str, max_attempts: int, retryable: bool = True
    ) -> None:
        async with self._lock:
            job = self.queue.get(job_id)
            if (
                not job
                or job["status"] != "processing"
                or job["locked_by"] != worker_id
                or job["lease_until"] <= datetime.now(timezone.utc)
            ):
                raise RepositoryError("Queue lease is no longer owned by this worker")
            job.update(
                status=(
                    "dead_letter"
                    if not retryable or job["attempt_count"] >= max_attempts
                    else "retry"
                ),
                scheduled_at=(
                    datetime.now(timezone.utc)
                    + timedelta(seconds=min(3600, 2 ** min(job["attempt_count"], 12)))
                ).isoformat(),
                last_error=error[:500],
                locked_by=None,
                lease_until=None,
            )

    async def retry_queue_job(self, workspace_id: str, job_id: str) -> dict:
        async with self._lock:
            job = self.queue.get(job_id)
            if (
                not job
                or job["workspace_id"] != workspace_id
                or job["status"] not in {"failed", "dead_letter"}
            ):
                raise RepositoryError("Only failed posts can be retried")
            job.update(
                status="queued",
                scheduled_at=datetime.now(timezone.utc).isoformat(),
                attempt_count=0,
                last_error=None,
                locked_by=None,
                lease_until=None,
            )
            return dict(job)

    async def record_metrics(
        self,
        workspace_id: str,
        job_id: str,
        metrics: MetricsIn,
        collection_window: str = "1h",
    ) -> dict:
        async with self._lock:
            job = self.queue.get(job_id)
            if not job or job["workspace_id"] != workspace_id or job["status"] != "published":
                raise RepositoryError("Published queue item was not found")
            existing = next(
                (
                    row for row in self.metrics
                    if row["queue_id"] == job_id
                    and row["collection_window"] == collection_window
                ),
                None,
            )
            if existing:
                return existing
            draft = self.drafts[job["draft_id"]]
            platform = draft["content"]["platform"]
            format_name = draft["content"]["format"]
            baseline = [
                MetricsIn(**row["metrics"])
                for row in self.metrics
                if row["workspace_id"] == workspace_id
                and row["platform"] == platform
                and row["social_account_id"] == job["social_account_id"]
                and row["format"] == format_name
            ]
            score = performance_score(metrics, baseline)
            duration = self.assets.get(draft["source_asset_id"], {}).get("duration_seconds")
            row = {
                "id": str(uuid.uuid4()),
                "workspace_id": workspace_id,
                "queue_id": job_id,
                "collection_window": collection_window,
                "draft_id": job["draft_id"],
                "platform": platform,
                "format": format_name,
                "social_account_id": job["social_account_id"],
                "metrics": metrics.model_dump(mode="json"),
                "performance_score": score,
                "features": {
                    "hashtags": draft["content"]["hashtags"],
                    "hook_category": draft["content"]["hook"]["category"],
                    "audio_id": draft["content"]["audio_ref"],
                    "caption_length": len(draft["content"]["caption"]),
                    "video_duration_seconds": duration,
                    "cut_pacing": len(draft["content"]["cuts"]) / max((duration or 60) / 60, 1),
                    "posting_time": job["published_at"],
                },
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            self.metrics.append(row)
            return row

    async def feedback(self, workspace_id: str, platform: str | None, limit: int) -> list[dict]:
        items = [
            row
            for row in self.metrics
            if row["workspace_id"] == workspace_id
            and (platform is None or row["platform"] == platform)
        ]
        return sorted(items, key=lambda row: row["performance_score"], reverse=True)[:limit]

    async def generation_context(self, workspace_id: str, platform: str) -> dict:
        now = datetime.now(timezone.utc)
        trends = [
            trend
            for trend in self.trends.values()
            if trend["workspace_id"] == workspace_id
            and trend["platform"] == platform
            and datetime.fromisoformat(trend["expires_at"]) > now
        ]
        trends.sort(key=lambda trend: trend["velocity"] + trend["engagement_score"], reverse=True)
        patterns = await self.feedback(workspace_id, platform, 5)
        return {
            "brand_voice": self.brand_voices.get(workspace_id, {}),
            "trends": trends[:10],
            "top_patterns": [
                {**row, **row.get("features", {})}
                for row in patterns
            ],
        }

    async def get_brand_voice(self, workspace_id: str) -> dict:
        return self.brand_voices.get(workspace_id, {})

    async def save_brand_voice(self, workspace_id: str, values: dict) -> dict:
        async with self._lock:
            self.brand_voices[workspace_id] = {"workspace_id": workspace_id, **values}
            return self.brand_voices[workspace_id]

    async def due_metrics_jobs(self, limit: int = 100) -> list[dict]:
        now = datetime.now(timezone.utc)
        windows = {"1h": timedelta(hours=1), "24h": timedelta(hours=24), "7d": timedelta(days=7)}
        due = []
        for job in self.queue.values():
            if job["status"] != "published" or not job.get("published_at"):
                continue
            published_at = datetime.fromisoformat(job["published_at"])
            for window, delay in windows.items():
                exists = any(
                    row["queue_id"] == job["id"] and row["collection_window"] == window
                    for row in self.metrics
                )
                if published_at + delay <= now and not exists:
                    due.append({**job, "collection_window": window})
        due.sort(key=lambda job: job["published_at"])
        return due[:limit]

    async def add_trend(self, workspace_id: str, trend: dict) -> dict:
        key = (workspace_id, trend["platform"], trend["kind"], trend["identifier"].casefold())
        self.trends[key] = {"workspace_id": workspace_id, **trend}
        return self.trends[key]


class SupabaseRepository:
    """Small service-role PostgREST client; tenant membership is checked before every operation."""

    def __init__(self, url: str, anon_key: str, service_key: str, bucket: str):
        self.url = url.rstrip("/")
        self.anon_key = anon_key
        self.service_key = service_key
        self.bucket = bucket

    async def _request(
        self,
        method: str,
        path: str,
        *,
        token: str | None = None,
        body: Any = None,
        raw: bytes | None = None,
        content_type: str | None = None,
        prefer: str | None = None,
    ) -> Any:
        headers = {
            "apikey": self.service_key,
            "Authorization": f"Bearer {self.service_key}",
        }
        if prefer:
            headers["Prefer"] = prefer
        if content_type:
            headers["Content-Type"] = content_type
        if token:
            headers["Authorization"] = f"Bearer {token}"
            headers["apikey"] = self.anon_key
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.request(
                    method, f"{self.url}{path}", headers=headers, json=body, content=raw
                )
        except httpx.HTTPError as exc:
            logger.exception("Supabase request failed")
            raise RepositoryError("Supabase service is unavailable") from exc
        if response.is_error:
            logger.error("Supabase request failed with status %s", response.status_code)
            raise RepositoryError(f"Supabase request failed ({response.status_code})")
        if response.status_code == 204 or not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise RepositoryError("Supabase returned an invalid response") from exc

    async def _auth_request(self, path: str, body: dict) -> dict:
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.post(
                    f"{self.url}/auth/v1{path}",
                    headers={"apikey": self.anon_key, "Content-Type": "application/json"},
                    json=body,
                )
        except httpx.HTTPError as exc:
            raise AuthenticationError("Authentication service is unavailable") from exc
        if response.is_error:
            logger.warning("Supabase Auth request rejected (%s)", response.status_code)
            raise AuthenticationError("Email or password could not be accepted")
        try:
            return response.json()
        except ValueError as exc:
            raise AuthenticationError("Authentication service returned invalid data") from exc

    async def sign_in(self, email: str, password: str, settings=None) -> dict:
        return await self._auth_request(
            "/token?grant_type=password", {"email": email, "password": password}
        )

    async def sign_up(
        self, email: str, password: str, display_name: str, settings=None
    ) -> dict:
        return await self._auth_request(
            "/signup",
            {
                "email": email,
                "password": password,
                "data": {"name": display_name},
            },
        )

    async def refresh_session(self, refresh_token: str) -> dict:
        return await self._auth_request(
            "/token?grant_type=refresh_token", {"refresh_token": refresh_token}
        )

    async def sign_out(self, access_token: str | None) -> None:
        if not access_token:
            return
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.post(
                    f"{self.url}/auth/v1/logout",
                    headers={
                        "apikey": self.anon_key,
                        "Authorization": f"Bearer {access_token}",
                    },
                )
        except httpx.HTTPError as exc:
            raise AuthenticationError("Could not end the Supabase session") from exc
        if response.is_error:
            raise AuthenticationError("Could not end the Supabase session")

    async def get_user(self, token: str | None) -> dict:
        if not token:
            raise RepositoryError("Authentication is required")
        return await self._request(
            "GET", "/auth/v1/user", token=token
        )

    async def ready(self) -> None:
        await self._request("GET", "/rest/v1/workspaces?select=id&limit=0")

    async def assert_workspace_member(self, user_id: str, workspace_id: str) -> None:
        encoded_workspace = quote(workspace_id, safe="")
        encoded_user = quote(user_id, safe="")
        rows = await self._request(
            "GET",
            "/rest/v1/workspace_members"
            f"?workspace_id=eq.{encoded_workspace}&user_id=eq.{encoded_user}&select=id&limit=1",
        )
        if not rows:
            raise PermissionError("User is not a member of this workspace")

    async def create_workspace(
        self, name: str, user_id: str, access_token: str | None = None
    ) -> dict:
        if not access_token:
            raise AuthenticationError("Authentication is required")
        result = await self._request(
            "POST",
            "/rest/v1/rpc/create_workspace",
            token=access_token,
            body={"workspace_name": name},
        )
        workspace_id = result if isinstance(result, str) else result.get("create_workspace")
        if not workspace_id:
            raise RepositoryError("Supabase did not return the new workspace")
        return {"id": workspace_id, "name": name}

    async def list_workspaces(self, user_id: str) -> list[dict]:
        rows = await self._request(
            "GET",
            f"/rest/v1/workspace_members?user_id=eq.{quote(user_id, safe='')}"
            "&select=workspace:workspaces(id,name)",
        )
        return [row["workspace"] for row in rows if row.get("workspace")]

    async def _insert(self, table: str, values: dict) -> dict:
        rows = await self._request(
            "POST",
            f"/rest/v1/{table}",
            body=values,
            prefer="return=representation",
        )
        if not rows:
            raise RepositoryError(f"Supabase did not return the inserted {table} row")
        return rows[0]

    async def create_asset(self, workspace_id: str, title: str, text: str) -> dict:
        return await self._insert(
            "raw_assets",
            {
                "workspace_id": workspace_id,
                "title": title,
                "source_text": text,
                "asset_type": "text",
            },
        )

    async def add_uploaded_asset(
        self,
        workspace_id: str,
        title: str,
        filename: str,
        media_type: str,
        content: bytes,
        source_text: str = "",
    ) -> dict:
        asset_id = str(uuid.uuid4())
        path = f"{workspace_id}/{asset_id}/{filename}"
        storage_path = f"/storage/v1/object/{self.bucket}/{quote(path, safe='/')}"
        await self._request(
            "POST",
            storage_path,
            raw=content,
            content_type=media_type,
        )
        try:
            return await self._insert(
                "raw_assets",
                {
                    "id": asset_id,
                    "workspace_id": workspace_id,
                    "title": title,
                    "source_text": source_text,
                    "asset_type": "video" if media_type.startswith("video/") else "image",
                    "storage_path": path,
                    "mime_type": media_type,
                    "size_bytes": len(content),
                },
            )
        except Exception:
            try:
                await self._request("DELETE", storage_path)
            except RepositoryError:
                logger.exception("Failed to clean up uploaded object after asset insert failure")
            raise

    async def get_asset(self, workspace_id: str, asset_id: str) -> dict | None:
        rows = await self._request(
            "GET",
            f"/rest/v1/raw_assets?id=eq.{quote(asset_id, safe='')}"
            f"&workspace_id=eq.{quote(workspace_id, safe='')}&select=*&limit=1",
        )
        if not rows:
            return None
        return rows[0]

    async def save_draft(self, workspace_id: str, asset_id: str, content: DraftContent) -> dict:
        return await self._insert(
            "content_drafts",
            {
                "workspace_id": workspace_id,
                "source_asset_id": asset_id,
                "platform": content.platform,
                "format": content.format,
                "content": content.model_dump(mode="json"),
                "hook_structure": content.hook.model_dump(mode="json"),
                "hashtags": content.hashtags,
                "audio_ref": content.audio_ref,
                "cut_timestamps": [cut.model_dump(mode="json") for cut in content.cuts],
            },
        )

    async def get_draft(self, workspace_id: str, draft_id: str) -> dict | None:
        rows = await self._request(
            "GET",
            f"/rest/v1/content_drafts?id=eq.{quote(draft_id, safe='')}"
            f"&workspace_id=eq.{quote(workspace_id, safe='')}&select=*&limit=1",
        )
        if not rows:
            return None
        row = rows[0]
        row["content"] = row.get("content") or {
            "platform": row["platform"],
            "format": row["format"],
        }
        return row

    async def list_drafts(self, workspace_id: str, limit: int = 50) -> list[dict]:
        rows = await self._request(
            "GET",
            f"/rest/v1/content_drafts?workspace_id=eq.{quote(workspace_id, safe='')}"
            f"&select=*&order=created_at.desc&limit={limit}",
        )
        for row in rows:
            row["content"] = row.get("content") or {
                "platform": row["platform"],
                "format": row["format"],
            }
        return rows

    async def create_mock_account(self, workspace_id: str, platform: str, external_account_id: str):
        raise RepositoryError("Mock account creation is disabled outside mock mode")

    async def get_account(self, workspace_id: str, account_id: str) -> dict | None:
        rows = await self._request(
            "GET",
            f"/rest/v1/social_accounts?id=eq.{quote(account_id, safe='')}"
            f"&workspace_id=eq.{quote(workspace_id, safe='')}&select=*&limit=1",
        )
        return rows[0] if rows else None

    async def list_accounts(self, workspace_id: str) -> list[dict]:
        return await self._request(
            "GET",
            f"/rest/v1/social_accounts?workspace_id=eq.{quote(workspace_id, safe='')}"
            "&select=id,platform,external_account_id,display_name,connection_status&order=created_at",
        )

    async def store_oauth_state(
        self, state: str, verifier: str, workspace_id: str, user_id: str, platform: str
    ) -> None:
        await self._insert(
            "oauth_states",
            {
                "state_hash": hashlib.sha256(state.encode()).hexdigest(),
                "code_verifier": verifier,
                "workspace_id": workspace_id,
                "user_id": user_id,
                "platform": platform,
                "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=10)).isoformat(),
            },
        )

    async def consume_oauth_state(self, state: str, user_id: str) -> dict | None:
        rows = await self._request(
            "POST",
            "/rest/v1/rpc/consume_social_oauth_state",
            body={"p_state": state, "p_user_id": user_id},
        )
        if not rows:
            return None
        row = rows[0]
        return {
            "workspace_id": row["workspace_id"],
            "user_id": row["user_id"],
            "platform": row["platform"],
            "verifier": row["code_verifier"],
        }

    async def save_social_account(
        self,
        workspace_id: str,
        platform: str,
        external_account_id: str,
        display_name: str,
        access_token_ciphertext: bytes,
        refresh_token_ciphertext: bytes | None,
        token_expires_at: str,
        scopes: list[str],
    ) -> dict:
        values = {
            "workspace_id": workspace_id,
            "platform": platform,
            "external_account_id": external_account_id,
            "display_name": display_name,
            "access_token_ciphertext": "\\x" + access_token_ciphertext.hex(),
            "refresh_token_ciphertext": (
                "\\x" + refresh_token_ciphertext.hex() if refresh_token_ciphertext else None
            ),
            "token_expires_at": token_expires_at,
            "scopes": scopes,
            "connection_status": "connected",
        }
        rows = await self._request(
            "POST",
            "/rest/v1/social_accounts?on_conflict=workspace_id,platform,external_account_id",
            body=values,
            prefer="resolution=merge-duplicates,return=representation",
        )
        if not rows:
            raise RepositoryError("Supabase did not return the connected account")
        return rows[0]

    async def extend_lease(self, job_id: str, worker_id: str, lease_seconds: int) -> bool:
        result = await self._request(
            "POST",
            "/rest/v1/rpc/extend_posting_lease",
            body={
                "p_job_id": job_id,
                "p_worker_id": worker_id,
                "p_lease_seconds": lease_seconds,
            },
        )
        return bool(result)

    async def update_account_tokens(
        self,
        workspace_id: str,
        account_id: str,
        access_token_ciphertext: bytes,
        refresh_token_ciphertext: bytes | None,
        token_expires_at: str,
    ) -> None:
        await self._request(
            "PATCH",
            f"/rest/v1/social_accounts?id=eq.{quote(account_id, safe='')}"
            f"&workspace_id=eq.{quote(workspace_id, safe='')}",
            body={
                "access_token_ciphertext": "\\x" + access_token_ciphertext.hex(),
                "refresh_token_ciphertext": (
                    "\\x" + refresh_token_ciphertext.hex()
                    if refresh_token_ciphertext
                    else None
                ),
                "token_expires_at": token_expires_at,
                "connection_status": "connected",
            },
        )

    async def get_publish_media(
        self, workspace_id: str, asset_id: str | None, *, include_bytes: bool
    ) -> dict:
        if not asset_id:
            return {}
        asset = await self.get_asset(workspace_id, asset_id)
        if not asset or not asset.get("storage_path"):
            return {}
        path = asset["storage_path"]
        signed = await self._request(
            "POST",
            f"/storage/v1/object/sign/{self.bucket}/{quote(path, safe='/')}",
            body={"expiresIn": 7200},
        )
        signed_path = signed.get("signedURL") or signed.get("signedUrl")
        if not signed_path:
            raise RepositoryError("Storage did not return a signed media URL")
        media_url = signed_path if signed_path.startswith("http") else f"{self.url}/storage/v1{signed_path}"
        media_bytes = await self._download_storage_object(path) if include_bytes else None
        return {
            "media_url": media_url,
            "media_type": asset.get("mime_type"),
            "duration_seconds": asset.get("duration_seconds"),
            **({"media_bytes": media_bytes} if include_bytes else {}),
        }

    async def _download_storage_object(self, path: str) -> bytes:
        try:
            async with httpx.AsyncClient(timeout=180) as client:
                response = await client.get(
                    f"{self.url}/storage/v1/object/{self.bucket}/{quote(path, safe='/')}",
                    headers={
                        "apikey": self.service_key,
                        "Authorization": f"Bearer {self.service_key}",
                    },
                )
        except httpx.HTTPError as exc:
            raise RepositoryError("Could not retrieve media from storage") from exc
        if response.is_error:
            raise RepositoryError("Could not retrieve media from storage")
        return response.content

    async def mark_account_needs_reauth(self, workspace_id: str, account_id: str) -> bool:
        rows = await self._request(
            "PATCH",
            f"/rest/v1/social_accounts?id=eq.{quote(account_id, safe='')}"
            f"&workspace_id=eq.{quote(workspace_id, safe='')}"
            "&connection_status=neq.needs_reauth",
            body={"connection_status": "needs_reauth"},
            prefer="return=representation",
        )
        return bool(rows)

    async def notify_workspace(self, workspace_id: str, event_type: str, message: str) -> None:
        members = await self._request(
            "GET",
            f"/rest/v1/workspace_members?workspace_id=eq.{quote(workspace_id, safe='')}"
            "&select=user_id",
        )
        for member in members:
            await self._insert(
                "notifications",
                {
                    "workspace_id": workspace_id,
                    "user_id": member["user_id"],
                    "event_type": event_type,
                    "message": message,
                },
            )

    async def list_notifications(self, workspace_id: str, user_id: str) -> list[dict]:
        return await self._request(
            "GET",
            f"/rest/v1/notifications?workspace_id=eq.{quote(workspace_id, safe='')}"
            f"&user_id=eq.{quote(user_id, safe='')}"
            "&select=id,event_type,message,created_at,read_at&order=created_at.desc&limit=100",
        )

    async def enqueue(self, payload: dict) -> dict:
        existing = await self._request(
            "GET",
            "/rest/v1/posting_queue"
            f"?workspace_id=eq.{quote(payload['workspace_id'], safe='')}"
            f"&idempotency_key=eq.{quote(payload['idempotency_key'], safe='')}&select=*&limit=1",
        )
        if existing:
            return existing[0]
        values = {**payload, "scheduled_at": payload["scheduled_at"].isoformat()}
        inserted = await self._request(
            "POST",
            "/rest/v1/posting_queue?on_conflict=workspace_id,idempotency_key",
            body=values,
            prefer="resolution=ignore-duplicates,return=representation",
        )
        if inserted:
            return inserted[0]
        existing = await self._request(
            "GET",
            "/rest/v1/posting_queue"
            f"?workspace_id=eq.{quote(payload['workspace_id'], safe='')}"
            f"&idempotency_key=eq.{quote(payload['idempotency_key'], safe='')}&select=*&limit=1",
        )
        if not existing:
            raise RepositoryError("Idempotent queue insert did not return the existing row")
        return existing[0]

    async def queue_depth(self, workspace_id: str) -> int:
        return await self._request(
            "POST",
            "/rest/v1/rpc/queue_depth",
            body={"target_workspace_id": workspace_id},
        )

    async def list_queue(self, workspace_id: str, limit: int = 100) -> list[dict]:
        return await self._request(
            "GET",
            "/rest/v1/posting_queue"
            f"?workspace_id=eq.{quote(workspace_id, safe='')}"
            "&select=*,content_drafts!posting_queue_workspace_id_draft_id_fkey(content),"
            "social_accounts!posting_queue_workspace_id_social_account_id_fkey("
            "display_name,external_account_id,platform)"
            f"&order=scheduled_at.asc&limit={limit}",
        )

    async def claim_jobs(
        self, worker_id: str, limit: int, lease_seconds: int, max_attempts: int
    ) -> list[dict]:
        return await self._request(
            "POST",
            "/rest/v1/rpc/claim_posting_jobs",
            body={
                "p_worker_id": worker_id,
                "p_limit": limit,
                "p_lease_seconds": lease_seconds,
                "p_max_attempts": max_attempts,
            },
        )

    async def complete_job(self, job_id: str, worker_id: str, external_post_id: str) -> None:
        await self._request(
            "POST",
            "/rest/v1/rpc/complete_posting_job",
            body={
                "p_job_id": job_id,
                "p_worker_id": worker_id,
                "p_external_post_id": external_post_id,
            },
        )

    async def fail_job(
        self,
        job_id: str,
        worker_id: str,
        error: str,
        max_attempts: int,
        retryable: bool = True,
    ) -> None:
        await self._request(
            "POST",
            "/rest/v1/rpc/fail_posting_job",
            body={
                "p_job_id": job_id,
                "p_worker_id": worker_id,
                "p_error": error[:500],
                "p_max_attempts": max_attempts,
                "p_retryable": retryable,
            },
        )

    async def retry_queue_job(self, workspace_id: str, job_id: str) -> dict:
        rows = await self._request(
            "POST",
            "/rest/v1/rpc/retry_posting_job",
            body={"p_job_id": job_id, "p_workspace_id": workspace_id},
        )
        if not rows:
            raise RepositoryError("Only failed posts can be retried")
        return rows[0]

    async def record_metrics(
        self,
        workspace_id: str,
        job_id: str,
        metrics: MetricsIn,
        collection_window: str = "1h",
    ) -> dict:
        rows = await self._request(
            "GET",
            f"/rest/v1/posting_queue?id=eq.{quote(job_id, safe='')}"
            f"&workspace_id=eq.{quote(workspace_id, safe='')}&status=eq.published"
            "&select=id,draft_id,social_account_id,published_at&limit=1",
        )
        if not rows:
            raise RepositoryError("Published queue item was not found")
        job = rows[0]
        draft = await self.get_draft(workspace_id, job["draft_id"])
        asset = (
            await self.get_asset(workspace_id, draft["source_asset_id"])
            if draft.get("source_asset_id")
            else None
        )
        baseline_rows = await self._request(
            "GET",
            f"/rest/v1/post_metrics?workspace_id=eq.{quote(workspace_id, safe='')}"
            f"&platform=eq.{draft['platform']}"
            f"&social_account_id=eq.{quote(job['social_account_id'], safe='')}"
            f"&format=eq.{quote(draft['format'], safe='')}"
            "&select=impressions,reach,saves,shares,"
            "watch_time_seconds,completion_rate,ctr&limit=500",
        )
        baseline = [MetricsIn(**row) for row in baseline_rows]
        score = performance_score(metrics, baseline)
        metric_rows = await self._request(
            "POST",
            "/rest/v1/post_metrics?on_conflict=queue_id,collection_window",
            body={
                "workspace_id": workspace_id,
                "queue_id": job_id,
                "collection_window": collection_window,
                "platform": draft["platform"],
                "social_account_id": job["social_account_id"],
                "format": draft["format"],
                **metrics.model_dump(),
                "performance_score": score,
            },
            prefer="resolution=merge-duplicates,return=representation",
        )
        if not metric_rows:
            raise RepositoryError("Supabase did not return the stored metrics")
        metric_row = metric_rows[0]
        content = draft.get("content", {})
        await self._request(
            "POST",
            "/rest/v1/learning_metadata?on_conflict=queue_id,post_metrics_id",
            body={
                "workspace_id": workspace_id,
                "queue_id": job_id,
                "draft_id": job["draft_id"],
                "post_metrics_id": metric_row["id"],
                "platform": draft["platform"],
                "format": draft.get("format"),
                "hashtags": content.get("hashtags", []),
                "hook_category": (content.get("hook") or {}).get("category"),
                "audio_id": content.get("audio_ref"),
                "caption_length": len(content.get("caption", "")),
                "video_duration_seconds": asset.get("duration_seconds") if asset else None,
                "cut_pacing": len(content.get("cuts", []))
                / max(((asset or {}).get("duration_seconds") or 60) / 60, 1),
                "posting_time": job.get("published_at"),
                "performance_score": score,
            },
            prefer="resolution=merge-duplicates,return=representation",
        )
        return {**metric_row, "performance_score": score}

    async def feedback(self, workspace_id: str, platform: str | None, limit: int) -> list[dict]:
        filters = f"workspace_id=eq.{quote(workspace_id, safe='')}"
        if platform:
            filters += f"&platform=eq.{quote(platform, safe='')}"
        return await self._request(
            "GET",
            f"/rest/v1/learning_metadata?{filters}"
            "&select=*,post_metrics!learning_metadata_workspace_id_post_metrics_id_fkey("
            "reach,saves,shares,completion_rate,ctr,collection_window)"
            "&order=performance_score.desc"
            f"&limit={limit}",
        )

    async def generation_context(self, workspace_id: str, platform: str) -> dict:
        encoded_workspace = quote(workspace_id, safe="")
        encoded_platform = quote(platform, safe="")
        trends = await self._request(
            "GET",
            f"/rest/v1/trends?workspace_id=eq.{encoded_workspace}"
            f"&platform=eq.{encoded_platform}&expires_at=gt.{quote(datetime.now(timezone.utc).isoformat(), safe='')}"
            "&select=kind,identifier,velocity,engagement_score,niche_relevance"
            "&order=velocity.desc&limit=10",
        )
        patterns = await self._request(
            "GET",
            f"/rest/v1/learning_metadata?workspace_id=eq.{encoded_workspace}"
            f"&platform=eq.{encoded_platform}&select=hook_category,hashtags,audio_id,performance_score"
            "&order=performance_score.desc&limit=5",
        )
        voice = await self.get_brand_voice(workspace_id)
        return {"brand_voice": voice, "trends": trends, "top_patterns": patterns}

    async def get_brand_voice(self, workspace_id: str) -> dict:
        rows = await self._request(
            "GET",
            f"/rest/v1/brand_voice_settings?workspace_id=eq.{quote(workspace_id, safe='')}"
            "&select=*&limit=1",
        )
        return rows[0] if rows else {}

    async def save_brand_voice(self, workspace_id: str, values: dict) -> dict:
        rows = await self._request(
            "POST",
            "/rest/v1/brand_voice_settings?on_conflict=workspace_id",
            body={"workspace_id": workspace_id, **values},
            prefer="resolution=merge-duplicates,return=representation",
        )
        if not rows:
            raise RepositoryError("Supabase did not return the saved brand voice")
        return rows[0]

    async def due_metrics_jobs(self, limit: int = 100) -> list[dict]:
        return await self._request(
            "POST",
            "/rest/v1/rpc/list_due_metrics_jobs",
            body={"p_limit": limit},
        )

    async def add_trend(self, workspace_id: str, trend: dict) -> dict:
        values = {**trend, "workspace_id": workspace_id}
        rows = await self._request(
            "POST",
            "/rest/v1/trends?on_conflict=workspace_id,platform,kind,identifier_key",
            body=values,
            prefer="resolution=merge-duplicates,return=representation",
        )
        if not rows:
            raise RepositoryError("Supabase did not return the stored trend")
        return rows[0]
