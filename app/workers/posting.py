import logging
import asyncio
import uuid
from datetime import datetime, timedelta, timezone

from app.core.observability import redact_secrets
from app.core.security import TokenCipher
from app.platforms.base import PlatformAdapter, ProviderError
from app.platforms.oauth import OAuthAdapter
from app.schemas import WorkerResult

logger = logging.getLogger(__name__)


class PostingQueueWorker:
    def __init__(
        self,
        repository,
        adapters: dict[str, PlatformAdapter],
        lease_seconds: int = 300,
        max_attempts: int = 8,
        token_cipher: TokenCipher | None = None,
        oauth_adapters: dict[str, OAuthAdapter] | None = None,
    ):
        self.repository = repository
        self.adapters = adapters
        self.lease_seconds = lease_seconds
        self.max_attempts = max_attempts
        self.token_cipher = token_cipher
        self.oauth_adapters = oauth_adapters or {}

    @staticmethod
    def _ciphertext(value):
        if value is None:
            return None
        if isinstance(value, bytes):
            return value
        if isinstance(value, str) and value.startswith("\\x"):
            return bytes.fromhex(value[2:])
        raise ProviderError("Encrypted account token has an invalid format", retryable=False)

    async def _prepare_account(self, job: dict, account: dict) -> dict:
        if self.token_cipher is None:
            raise ProviderError("OAuth token encryption is not configured", retryable=False)
        try:
            access = self.token_cipher.decrypt(self._ciphertext(account.get("access_token_ciphertext")))
            refresh_cipher = self._ciphertext(account.get("refresh_token_ciphertext"))
            refresh = self.token_cipher.decrypt(refresh_cipher) if refresh_cipher else None
        except Exception as exc:
            raise ProviderError(
                "Could not decrypt connected account credentials",
                retryable=False,
                reauth_required=True,
            ) from exc

        expires = account.get("token_expires_at")
        if expires and datetime.fromisoformat(expires.replace("Z", "+00:00")) <= (
            datetime.now(timezone.utc) + timedelta(minutes=5)
        ):
            oauth = self.oauth_adapters.get(account["platform"])
            refresh_value = refresh or (access if account["platform"] == "instagram" else None)
            if not oauth or not refresh_value:
                raise ProviderError(
                    "Connected account token expired",
                    retryable=False,
                    reauth_required=True,
                )
            try:
                rotated = await oauth.refresh(refresh_value)
            except Exception as exc:
                raise ProviderError(
                    "Could not refresh the connected account token",
                    retryable=False,
                    reauth_required=True,
                ) from exc
            access = rotated.access_token
            refresh = rotated.refresh_token or refresh
            expires_at = datetime.now(timezone.utc) + timedelta(seconds=rotated.expires_in)
            await self.repository.update_account_tokens(
                job["workspace_id"],
                account["id"],
                self.token_cipher.encrypt(access),
                self.token_cipher.encrypt(refresh) if refresh else None,
                expires_at.isoformat(),
            )
        return {
            **account,
            "access_token": access,
            "refresh_token": refresh,
        }

    async def _keep_lease_alive(self, job_id: str, worker_id: str, stop: asyncio.Event) -> None:
        interval = max(5, self.lease_seconds // 3)
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=interval)
                return
            except TimeoutError:
                if not await self.repository.extend_lease(
                    job_id, worker_id, self.lease_seconds
                ):
                    logger.error("Lost publishing lease for queue item %s", job_id)
                    return

    async def _publish_one(
        self, job: dict, draft: dict, account: dict, adapter: PlatformAdapter
    ):
        content = draft.get("content") or {}
        publish_draft = {
            **draft,
            "content": content,
            "platform_options": job.get("platform_options") or {},
        }
        if account.get("access_token"):
            media = await self.repository.get_publish_media(
                job["workspace_id"],
                draft.get("source_asset_id"),
                include_bytes=account["platform"] == "tiktok",
            )
            publish_draft.update(media)
        return await adapter.publish(account, publish_draft, job["idempotency_key"])

    async def run_once(self, limit: int = 10) -> WorkerResult:
        worker_id = str(uuid.uuid4())
        jobs = await self.repository.claim_jobs(
            worker_id,
            limit=limit,
            lease_seconds=self.lease_seconds,
            max_attempts=self.max_attempts,
        )
        published = failed = 0
        for job in jobs:
            draft = await self.repository.get_draft(job["workspace_id"], job["draft_id"])
            account = await self.repository.get_account(
                job["workspace_id"], job["social_account_id"]
            )
            if not draft or not account:
                await self.repository.fail_job(
                    job["id"],
                    worker_id,
                    "Draft or account is unavailable",
                    self.max_attempts,
                    retryable=False,
                )
                failed += 1
                continue
            if account.get("connection_status") != "connected":
                await self.repository.fail_job(
                    job["id"],
                    worker_id,
                    "Social account requires reauthorization",
                    self.max_attempts,
                    retryable=False,
                )
                failed += 1
                continue

            content = draft.get("content") or {}
            platform = content.get("platform", draft.get("platform"))
            adapter = self.adapters.get(platform)
            if adapter is None:
                await self.repository.fail_job(
                    job["id"],
                    worker_id,
                    f"No publishing adapter configured for {platform}",
                    self.max_attempts,
                    retryable=False,
                )
                failed += 1
                continue
            stop_heartbeat = asyncio.Event()
            heartbeat = asyncio.create_task(
                self._keep_lease_alive(job["id"], worker_id, stop_heartbeat)
            )
            try:
                if account.get("access_token_ciphertext"):
                    account = await self._prepare_account(job, account)
                result = await self._publish_one(job, draft, account, adapter)
                await self.repository.complete_job(
                    job["id"], worker_id, result.external_post_id
                )
                published += 1
            except ProviderError as exc:
                if exc.reauth_required:
                    changed = await self.repository.mark_account_needs_reauth(
                        job["workspace_id"], job["social_account_id"]
                    )
                    if changed:
                        await self.repository.notify_workspace(
                            job["workspace_id"],
                            "social_account_needs_reauth",
                            f"Reconnect the {platform} account to resume publishing.",
                        )
                await self.repository.fail_job(
                    job["id"],
                    worker_id,
                    redact_secrets(f"{type(exc).__name__}: {exc}"),
                    self.max_attempts,
                    retryable=exc.retryable and not exc.reauth_required,
                )
                failed += 1
            except Exception:
                logger.exception("Unexpected publish failure for queue item %s", job["id"])
                await self.repository.fail_job(
                    job["id"],
                    worker_id,
                    "Unexpected platform adapter failure",
                    self.max_attempts,
                    retryable=True,
                )
                failed += 1
            finally:
                stop_heartbeat.set()
                await heartbeat
        return WorkerResult(claimed=len(jobs), published=published, failed=failed)
