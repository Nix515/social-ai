import logging
from datetime import datetime, timedelta, timezone

from app.core.security import TokenCipher
from app.platforms.base import PlatformAdapter
from app.platforms.oauth import OAuthAdapter
from app.repository import RepositoryError
from app.schemas import MetricsIn

logger = logging.getLogger(__name__)


class MetricsIngestionWorker:
    def __init__(
        self,
        repository,
        adapters: dict[str, PlatformAdapter],
        token_cipher: TokenCipher | None = None,
        oauth_adapters: dict[str, OAuthAdapter] | None = None,
    ):
        self.repository = repository
        self.adapters = adapters
        self.token_cipher = token_cipher
        self.oauth_adapters = oauth_adapters or {}

    async def run_once(self, limit: int = 100) -> int:
        jobs = await self.repository.due_metrics_jobs(limit)
        ingested = 0
        for job in jobs:
            try:
                await self.ingest_published_job(
                    job["workspace_id"], job, job["collection_window"]
                )
                ingested += 1
            except Exception:
                logger.exception(
                    "Metrics ingestion failed for queue item %s (%s window)",
                    job.get("id", "unknown"),
                    job.get("collection_window", "unknown"),
                )
        return ingested

    async def ingest_published_job(
        self, workspace_id: str, job: dict, collection_window: str
    ) -> dict:
        if job.get("status") != "published" or not job.get("external_post_id"):
            raise RepositoryError("Metrics can only be collected for published posts")
        draft = await self.repository.get_draft(workspace_id, job["draft_id"])
        account = await self.repository.get_account(workspace_id, job["social_account_id"])
        if not draft or not account:
            raise RepositoryError("Published post account or draft was not found")
        if account.get("access_token_ciphertext"):
            account = await self._prepare_account(workspace_id, account)
        content = draft.get("content") or {}
        platform = content.get("platform", draft.get("platform"))
        adapter = self.adapters.get(platform)
        if adapter is None:
            raise RepositoryError(f"No metrics adapter configured for {platform}")
        metrics: MetricsIn = await adapter.fetch_metrics(account, job["external_post_id"])
        return await self.repository.record_metrics(
            workspace_id, job["id"], metrics, collection_window=collection_window
        )

    @staticmethod
    def _ciphertext(value):
        if isinstance(value, bytes):
            return value
        if isinstance(value, str) and value.startswith("\\x"):
            return bytes.fromhex(value[2:])
        raise RepositoryError("Encrypted account token has an invalid format")

    async def _prepare_account(self, workspace_id: str, account: dict) -> dict:
        if not self.token_cipher:
            raise RepositoryError("OAuth token encryption is not configured")
        try:
            access = self.token_cipher.decrypt(
                self._ciphertext(account["access_token_ciphertext"])
            )
            encrypted_refresh = account.get("refresh_token_ciphertext")
            refresh = (
                self.token_cipher.decrypt(self._ciphertext(encrypted_refresh))
                if encrypted_refresh
                else None
            )
        except Exception as exc:
            await self.repository.mark_account_needs_reauth(workspace_id, account["id"])
            raise RepositoryError("Could not decrypt connected account credentials") from exc

        expires = account.get("token_expires_at")
        if expires and datetime.fromisoformat(expires.replace("Z", "+00:00")) <= (
            datetime.now(timezone.utc) + timedelta(minutes=5)
        ):
            oauth = self.oauth_adapters.get(account["platform"])
            refresh_value = refresh or (access if account["platform"] == "instagram" else None)
            if not oauth or not refresh_value:
                await self.repository.mark_account_needs_reauth(workspace_id, account["id"])
                raise RepositoryError("Connected account token expired")
            try:
                updated = await oauth.refresh(refresh_value)
                access = updated.access_token
                refresh = updated.refresh_token or refresh
                await self.repository.update_account_tokens(
                    workspace_id,
                    account["id"],
                    self.token_cipher.encrypt(access),
                    self.token_cipher.encrypt(refresh) if refresh else None,
                    (
                        datetime.now(timezone.utc)
                        + timedelta(seconds=updated.expires_in)
                    ).isoformat(),
                )
            except Exception as exc:
                await self.repository.mark_account_needs_reauth(workspace_id, account["id"])
                await self.repository.notify_workspace(
                    workspace_id,
                    "social_account_needs_reauth",
                    f"Reconnect the {account['platform']} account to resume metrics collection.",
                )
                raise RepositoryError("Could not refresh connected account credentials") from exc
        return {**account, "access_token": access, "refresh_token": refresh}
