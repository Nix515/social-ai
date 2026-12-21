import asyncio
import logging

from app.core.config import get_settings
from app.core.observability import configure_logging
from app.core.security import TokenCipher
from app.platforms.live import LivePlatformAdapter
from app.platforms.oauth import OAuthAdapter
from app.repository import RepositoryError, SupabaseRepository
from app.workers.metrics import MetricsIngestionWorker
from app.workers.posting import PostingQueueWorker


def build_oauth_adapters(settings) -> dict[str, OAuthAdapter]:
    return {
        "instagram": OAuthAdapter(
            "instagram",
            settings.meta_app_id,
            settings.meta_app_secret.get_secret_value(),
            settings.instagram_redirect_uri,
        ),
        "tiktok": OAuthAdapter(
            "tiktok",
            settings.tiktok_client_key,
            settings.tiktok_client_secret.get_secret_value(),
            settings.tiktok_redirect_uri,
        ),
    }


async def run() -> None:
    settings = get_settings()
    if settings.app_mode != "supabase":
        raise RuntimeError("The production worker requires APP_MODE=supabase")
    configure_logging(settings.log_level)
    logger = logging.getLogger("app.workers")
    repository = SupabaseRepository(
        settings.supabase_url,
        settings.supabase_anon_key.get_secret_value(),
        settings.supabase_service_role_key.get_secret_value(),
        settings.asset_bucket,
    )
    oauth_adapters = build_oauth_adapters(settings)
    token_cipher = TokenCipher(settings.token_encryption_key.get_secret_value())
    adapters = {
        platform: LivePlatformAdapter(
            platform,
            instagram_api_version=settings.instagram_api_version,
            tiktok_client_key=settings.tiktok_client_key,
            tiktok_client_secret=settings.tiktok_client_secret.get_secret_value(),
        )
        for platform in ("instagram", "tiktok")
    }
    posting = PostingQueueWorker(
        repository,
        adapters,
        lease_seconds=settings.queue_lease_seconds,
        max_attempts=settings.queue_max_attempts,
        token_cipher=token_cipher,
        oauth_adapters=oauth_adapters,
    )
    metrics = MetricsIngestionWorker(
        repository,
        adapters,
        token_cipher=token_cipher,
        oauth_adapters=oauth_adapters,
    )
    logger.info("Production posting and metrics workers started")
    while True:
        try:
            posted = await posting.run_once(limit=10)
            ingested = await metrics.run_once(limit=100)
            if posted.claimed or ingested:
                logger.info(
                    "Worker cycle completed",
                    extra={
                        "claimed": posted.claimed,
                        "published": posted.published,
                        "failed": posted.failed,
                        "metrics_ingested": ingested,
                    },
                )
                await asyncio.sleep(2)
            else:
                await asyncio.sleep(10)
        except asyncio.CancelledError:
            raise
        except RepositoryError:
            logger.exception("Worker cycle failed due to a data service error")
            await asyncio.sleep(15)


if __name__ == "__main__":
    asyncio.run(run())
