import asyncio
import copy
import json
import logging
import re
import time
import uuid
from pathlib import Path
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.core.config import Settings, get_settings
from app.core.observability import configure_logging, correlation_middleware
from app.core.security import TokenCipher
from app.platforms.mock import MockPlatformAdapter
from app.platforms.live import LivePlatformAdapter
from app.platforms.oauth import OAuthAdapter, new_oauth_state
from app.repository import (
    AuthenticationError,
    MemoryRepository,
    RepositoryError,
    SupabaseRepository,
)
from app.schemas import (
    AssetCreate,
    AssetOut,
    AuthCredentials,
    BrandVoiceInput,
    DraftContent,
    DraftOut,
    GenerateRequest,
    MockAccountCreate,
    QueueCreate,
    QueueOut,
    TrendRecord,
    WorkerResult,
    SignUpRequest,
    WorkspaceCreate,
)
from app.services.generation import (
    GenerationError,
    MockGenerator,
    OpenAIGenerator,
    generate_validated,
)
from app.services.trends import normalize_trends
from app.workers.metrics import MetricsIngestionWorker
from app.workers.posting import PostingQueueWorker

logger = logging.getLogger(__name__)
UPLOAD_TYPES = {
    "video/mp4",
    "video/quicktime",
    "video/webm",
    "image/jpeg",
    "image/png",
    "image/webp",
}


def create_app(settings: Settings | None = None, repository=None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    if repository is None:
        if settings.app_mode == "mock":
            repository = MemoryRepository()
        else:
            repository = SupabaseRepository(
                settings.supabase_url,
                settings.supabase_anon_key.get_secret_value(),
                settings.supabase_service_role_key.get_secret_value(),
                settings.asset_bucket,
            )

    application = FastAPI(title="Social Automation API", version="0.1.0")
    application.state.settings = settings
    application.state.repository = repository
    application.state.token_cipher = (
        TokenCipher(settings.token_encryption_key.get_secret_value())
        if settings.app_mode == "supabase"
        and settings.token_encryption_key.get_secret_value()
        else None
    )
    application.state.generator = (
        MockGenerator()
        if settings.app_mode == "mock"
        else (
            OpenAIGenerator(
                settings.openai_api_key.get_secret_value(), settings.openai_model
            )
            if settings.openai_api_key.get_secret_value()
            else None
        )
    )
    application.middleware("http")(correlation_middleware)

    @application.middleware("http")
    async def same_origin_cookie_requests(request: Request, call_next):
        if (
            request.url.path.startswith("/api/")
            and request.method in {"POST", "PUT", "PATCH", "DELETE"}
            and settings.app_env.lower() in {"prod", "production"}
            and (
                request.cookies.get("social_access")
                or request.cookies.get("social_refresh")
            )
        ):
            expected = urlsplit(settings.app_public_url)
            origin = urlsplit(request.headers.get("origin", ""))
            same_origin = (
                origin.scheme == expected.scheme
                and origin.netloc.casefold() == expected.netloc.casefold()
            )
            if not same_origin or request.headers.get("x-socialstudio-request") != "1":
                return JSONResponse(status_code=403, content={"detail": "Request origin was rejected"})
        return await call_next(request)
    application.mount(
        "/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static"
    )

    async def current_user(request: Request) -> dict:
        authorization = request.headers.get("authorization", "")
        token = (
            authorization[7:].strip()
            if authorization.lower().startswith("bearer ")
            else request.cookies.get("social_access")
        )
        try:
            return await repository.get_user(token)
        except RepositoryError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc

    def require_auth_service() -> None:
        if settings.app_mode == "supabase" and not settings.supabase_configured:
            raise HTTPException(
                status_code=503,
                detail=(
                    "Supabase is not configured. Set SUPABASE_URL, SUPABASE_ANON_KEY, "
                    "SUPABASE_SERVICE_ROLE_KEY, and TOKEN_ENCRYPTION_KEY, then restart."
                ),
            )

    generation_context_cache: dict[tuple[str, str], tuple[float, dict]] = {}

    async def generation_context_for(workspace_id: str, platform: str) -> dict:
        key = (workspace_id, platform)
        now = time.monotonic()
        cached = generation_context_cache.get(key)
        if cached and cached[0] > now:
            return copy.deepcopy(cached[1])
        context = await repository.generation_context(workspace_id, platform)
        if len(generation_context_cache) >= 512:
            expired = [
                cache_key for cache_key, (expires, _) in generation_context_cache.items()
                if expires <= now
            ]
            for cache_key in expired:
                generation_context_cache.pop(cache_key, None)
            if len(generation_context_cache) >= 512:
                oldest = min(generation_context_cache, key=lambda item: generation_context_cache[item][0])
                generation_context_cache.pop(oldest, None)
        generation_context_cache[key] = (now + 60, copy.deepcopy(context))
        return context

    def invalidate_generation_context(workspace_id: str, platform: str | None = None) -> None:
        keys = [
            key for key in generation_context_cache
            if key[0] == workspace_id and (platform is None or key[1] == platform)
        ]
        for key in keys:
            generation_context_cache.pop(key, None)

    async def workspace_access(workspace_id: str, user: dict) -> None:
        try:
            await repository.assert_workspace_member(user["id"], workspace_id)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail="Workspace access denied") from exc

    def set_session_cookies(response: Response, session: dict) -> None:
        secure = settings.app_env.lower() in {"prod", "production"}
        response.set_cookie(
            "social_access",
            session["access_token"],
            httponly=True,
            secure=secure,
            samesite="lax",
            max_age=min(int(session.get("expires_in", 3600)), 86400),
            path="/",
        )
        if session.get("refresh_token"):
            response.set_cookie(
                "social_refresh",
                session["refresh_token"],
                httponly=True,
                secure=secure,
                samesite="lax",
                max_age=60 * 60 * 24 * 30,
                path="/",
            )

    def oauth_adapter(platform: str) -> OAuthAdapter:
        if platform == "instagram":
            return OAuthAdapter(
                platform,
                settings.meta_app_id,
                settings.meta_app_secret.get_secret_value(),
                settings.instagram_redirect_uri,
            )
        if platform == "tiktok":
            return OAuthAdapter(
                platform,
                settings.tiktok_client_key,
                settings.tiktok_client_secret.get_secret_value(),
                settings.tiktok_redirect_uri,
            )
        raise HTTPException(status_code=404, detail="Account connection is not supported")

    def require_https_redirect(uri: str) -> None:
        if settings.app_env.lower() in {"prod", "production"} and not uri.startswith("https://"):
            raise HTTPException(status_code=503, detail="OAuth requires an HTTPS redirect URI")

    @application.get("/api/auth/config")
    async def auth_config():
        return {
            "mode": settings.app_mode,
            "account_persistence": (
                "process-memory" if settings.app_mode == "mock" else "supabase-auth"
            ),
            "configured": (
                settings.app_mode == "mock" or settings.supabase_configured
            ),
            "ai_generation": bool(settings.openai_api_key.get_secret_value()),
            "platforms": {
                "instagram": bool(
                    settings.meta_app_id and settings.meta_app_secret.get_secret_value()
                ),
                "tiktok": bool(
                    settings.tiktok_client_key
                    and settings.tiktok_client_secret.get_secret_value()
                ),
                "whatsapp_status": False,
            },
        }

    @application.post("/api/auth/login")
    async def login(body: AuthCredentials, response: Response):
        require_auth_service()
        try:
            session = await repository.sign_in(body.email, body.password, settings)
        except AuthenticationError as exc:
            detail = str(exc)
            if settings.app_mode == "mock":
                detail += (
                    ". Local mock accounts are temporary and may be lost after a server "
                    "restart; configure Supabase for persistent sign-in."
                )
            raise HTTPException(status_code=401, detail=detail) from exc
        if session.get("access_token"):
            set_session_cookies(response, session)
        return {
            "authenticated": bool(session.get("access_token")),
            "email_confirmation_required": not bool(session.get("access_token")),
            "user": session.get("user"),
        }

    @application.post("/api/auth/signup")
    async def signup(body: SignUpRequest, response: Response):
        require_auth_service()
        try:
            session = await repository.sign_up(
                body.email, body.password, body.display_name, settings
            )
        except AuthenticationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if session.get("access_token"):
            set_session_cookies(response, session)
        return {
            "authenticated": bool(session.get("access_token")),
            "email_confirmation_required": not bool(session.get("access_token")),
            "account_persistence": (
                "process-memory" if settings.app_mode == "mock" else "supabase-auth"
            ),
            "message": (
                (
                    "Account created. Check your email to confirm, then sign in."
                    if not session.get("access_token")
                    else "Account created."
                )
                if settings.app_mode == "supabase"
                else (
                    "Temporary development account created in server memory only. "
                    "It is not saved to Supabase and will be lost when the server restarts."
                )
            ),
        }

    @application.get("/api/auth/me")
    async def auth_me(user: dict = Depends(current_user)):
        return {"authenticated": True, "user": user}

    @application.post("/api/auth/refresh")
    async def refresh_session(request: Request, response: Response):
        refresh_token = request.cookies.get("social_refresh")
        if not refresh_token:
            raise HTTPException(status_code=401, detail="Sign in again")
        try:
            session = await repository.refresh_session(refresh_token)
        except AuthenticationError as exc:
            raise HTTPException(status_code=401, detail="Sign in again") from exc
        set_session_cookies(response, session)
        return {"authenticated": True}

    @application.post("/api/auth/logout")
    async def logout(request: Request, response: Response):
        authorization = request.headers.get("authorization", "")
        access_token = (
            authorization[7:].strip()
            if authorization.lower().startswith("bearer ")
            else request.cookies.get("social_access")
        )
        try:
            await repository.sign_out(access_token)
        except AuthenticationError as exc:
            logger.warning("Supabase sign-out failed")
            raise HTTPException(status_code=503, detail="Could not end the session") from exc
        response.delete_cookie("social_access", path="/", httponly=True, samesite="lax")
        response.delete_cookie(
            "social_refresh", path="/", httponly=True, samesite="lax"
        )
        return {"authenticated": False}

    @application.get("/api/social/{platform}/connect")
    async def begin_social_connect(
        platform: str,
        workspace_id: str,
        user: dict = Depends(current_user),
    ):
        if settings.app_mode != "supabase":
            raise HTTPException(
                status_code=503,
                detail="Real social account connections require APP_MODE=supabase; mock mode only simulates accounts",
            )
        await workspace_access(workspace_id, user)
        adapter = oauth_adapter(platform)
        if not adapter.configured:
            raise HTTPException(status_code=503, detail=f"{platform.title()} OAuth is not configured")
        require_https_redirect(adapter.redirect_uri)
        state, verifier = new_oauth_state()
        await repository.store_oauth_state(
            state, verifier, workspace_id, user["id"], platform
        )
        secure = settings.app_env.lower() in {"prod", "production"}
        redirect = RedirectResponse(adapter.authorization_url(state, verifier), status_code=302)
        redirect.set_cookie(
            "social_oauth_state", state, httponly=True, secure=secure,
            samesite="lax", max_age=600, path="/api/oauth",
        )
        redirect.set_cookie(
            "social_oauth_verifier", verifier, httponly=True, secure=secure,
            samesite="lax", max_age=600, path="/api/oauth",
        )
        return redirect

    @application.get("/api/oauth/callback/{platform}")
    async def social_oauth_callback(
        platform: str,
        request: Request,
        code: str | None = None,
        state: str | None = None,
        error: str | None = None,
        user: dict = Depends(current_user),
    ):
        if error or not code or not state or state != request.cookies.get("social_oauth_state"):
            raise HTTPException(status_code=400, detail="Social account authorization was cancelled or invalid")
        stored = await repository.consume_oauth_state(state, user["id"])
        if (
            not stored
            or stored["platform"] != platform
            or stored["user_id"] != user["id"]
            or request.cookies.get("social_oauth_verifier") != stored["verifier"]
        ):
            raise HTTPException(status_code=400, detail="Social account authorization expired; try again")
        await workspace_access(stored["workspace_id"], user)
        adapter = oauth_adapter(platform)
        try:
            identity = await adapter.exchange(code, stored["verifier"])
            cipher = application.state.token_cipher
            if cipher is None:
                raise HTTPException(status_code=503, detail="OAuth token encryption is not configured")
            await repository.save_social_account(
                stored["workspace_id"],
                platform,
                identity.external_account_id,
                identity.display_name,
                cipher.encrypt(identity.access_token),
                cipher.encrypt(identity.refresh_token) if identity.refresh_token else None,
                (datetime.now(timezone.utc) + timedelta(seconds=identity.expires_in)).isoformat(),
                identity.scopes,
            )
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("Social OAuth callback failed for %s", platform)
            raise HTTPException(status_code=502, detail="Could not connect the social account") from exc
        response = RedirectResponse(f"/?social_connected={platform}", status_code=303)
        response.delete_cookie("social_oauth_state", path="/api/oauth")
        response.delete_cookie("social_oauth_verifier", path="/api/oauth")
        return response

    @application.exception_handler(RepositoryError)
    async def repository_error_handler(request: Request, exc: RepositoryError):
        logger.error("Repository operation failed: %s", exc)
        return JSONResponse(
            status_code=503, content={"detail": "A data service operation failed"}
        )

    @application.get("/", include_in_schema=False)
    async def dashboard():
        return FileResponse(Path(__file__).parent / "static" / "index.html")

    @application.get("/style.css", include_in_schema=False)
    async def dashboard_stylesheet():
        return FileResponse(Path(__file__).parent / "static" / "style.css")

    @application.get("/app.js", include_in_schema=False)
    async def dashboard_script():
        return FileResponse(Path(__file__).parent / "static" / "app.js")

    @application.get("/terms", include_in_schema=False)
    async def terms_page():
        return FileResponse(Path(__file__).parent / "static" / "terms.html")

    @application.get("/privacy", include_in_schema=False)
    async def privacy_page():
        return FileResponse(Path(__file__).parent / "static" / "privacy.html")

    @application.get("/healthz")
    async def health():
        return {"status": "ok"}

    @application.get("/readyz")
    async def readiness():
        if settings.app_mode == "supabase" and not settings.supabase_configured:
            raise HTTPException(status_code=503, detail="Supabase configuration is incomplete")
        try:
            await repository.ready()
        except (RepositoryError, AttributeError) as exc:
            logger.warning("Readiness check failed: %s", type(exc).__name__)
            raise HTTPException(status_code=503, detail="Data service is not ready") from exc
        return {
            "status": "ready",
            "mode": settings.app_mode,
            "providers": {
                "ai_generation": bool(settings.openai_api_key.get_secret_value()),
                "instagram_oauth": bool(
                    settings.meta_app_id and settings.meta_app_secret.get_secret_value()
                ),
                "tiktok_oauth": bool(
                    settings.tiktok_client_key
                    and settings.tiktok_client_secret.get_secret_value()
                ),
                "queue_worker": (
                    "dedicated-process-required"
                    if settings.app_mode == "supabase"
                    else "mock-test-only"
                ),
            },
        }

    @application.post("/api/assets", response_model=AssetOut, status_code=201)
    async def create_asset(body: AssetCreate, user: dict = Depends(current_user)):
        await workspace_access(str(body.workspace_id), user)
        asset = await repository.create_asset(str(body.workspace_id), body.title, body.text)
        return _asset_response(asset)

    @application.post("/api/assets/upload", response_model=AssetOut, status_code=201)
    async def upload_asset(
        workspace_id: str = Form(...),
        title: str = Form(..., min_length=1, max_length=180),
        source_text: str = Form(default="", max_length=50_000),
        file: UploadFile = File(...),
        user: dict = Depends(current_user),
    ):
        try:
            workspace_uuid = uuid.UUID(workspace_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="workspace_id must be a UUID") from exc
        await workspace_access(str(workspace_uuid), user)
        media_type = (file.content_type or "").lower()
        if media_type not in UPLOAD_TYPES:
            raise HTTPException(status_code=415, detail="Unsupported media type")
        filename = Path(file.filename or "upload").name
        filename = re.sub(r"[^A-Za-z0-9._-]", "_", filename)[:120]
        if not filename or filename in {".", ".."}:
            filename = "upload"
        content = bytearray()
        while chunk := await file.read(1024 * 1024):
            content.extend(chunk)
            if len(content) > settings.max_upload_bytes:
                raise HTTPException(status_code=413, detail="Upload exceeds configured size limit")
        if not content:
            raise HTTPException(status_code=422, detail="Uploaded media is empty")
        asset = await repository.add_uploaded_asset(
            str(workspace_uuid),
            title.strip(),
            filename,
            media_type,
            bytes(content),
            source_text.strip(),
        )
        return _asset_response(asset)

    @application.post("/api/drafts/generate", response_model=list[DraftOut], status_code=201)
    async def generate_drafts(body: GenerateRequest, user: dict = Depends(current_user)):
        await workspace_access(str(body.workspace_id), user)
        if application.state.generator is None:
            raise HTTPException(
                status_code=503,
                detail="Content generation is not configured. Set OPENAI_API_KEY and restart.",
            )
        asset = await repository.get_asset(str(body.workspace_id), str(body.source_asset_id))
        if not asset:
            raise HTTPException(status_code=404, detail="Source asset not found")
        source_text = asset.get("source_text") or asset.get("transcript") or ""
        if not source_text.strip():
            raise HTTPException(
                status_code=422,
                detail="This starter generates from text; transcribe the uploaded video before generation",
            )
        platforms = list(dict.fromkeys(body.platforms))

        async def generate_for_platform(platform: str):
            context = await generation_context_for(str(body.workspace_id), platform)
            try:
                content = await generate_validated(
                    application.state.generator,
                    source_text,
                    platform,
                    body.goal,
                    context=context,
                )
            except GenerationError as exc:
                logger.warning("Draft generation failed (%s)", type(exc).__name__)
                raise HTTPException(
                    status_code=502, detail=str(exc)
                ) from exc
            return platform, content

        generated = await asyncio.gather(
            *(generate_for_platform(platform) for platform in platforms)
        )
        output = []
        for platform, content in generated:
            draft = await repository.save_draft(
                str(body.workspace_id), str(body.source_asset_id), content
            )
            output.append(_draft_response(draft, content))
        return output

    @application.get(
        "/api/workspaces/{workspace_id}/drafts", response_model=list[DraftOut]
    )
    async def list_drafts(
        workspace_id: str,
        limit: int = 50,
        user: dict = Depends(current_user),
    ):
        if limit < 1 or limit > 100:
            raise HTTPException(status_code=422, detail="limit must be between 1 and 100")
        await workspace_access(workspace_id, user)
        drafts = await repository.list_drafts(workspace_id, limit)
        return [
            _draft_response(draft, DraftContent.model_validate(draft["content"]))
            for draft in drafts
        ]

    @application.get("/api/workspaces/{workspace_id}/brand-voice")
    async def get_brand_voice(workspace_id: str, user: dict = Depends(current_user)):
        await workspace_access(workspace_id, user)
        return await repository.get_brand_voice(workspace_id)

    @application.get("/api/workspaces")
    async def list_workspaces(user: dict = Depends(current_user)):
        return {"items": await repository.list_workspaces(user["id"])}

    @application.get("/api/config")
    async def public_config(user: dict = Depends(current_user)):
        return {
            "mode": settings.app_mode,
            "platform_connections": {
                "instagram": bool(settings.meta_app_id and settings.meta_app_secret.get_secret_value()),
                "tiktok": bool(settings.tiktok_client_key and settings.tiktok_client_secret.get_secret_value()),
            },
            "ai_generation": (
                settings.app_mode == "mock"
                or bool(settings.openai_api_key.get_secret_value())
            ),
        }

    @application.get("/api/workspaces/{workspace_id}/accounts")
    async def list_social_accounts(
        workspace_id: str, user: dict = Depends(current_user)
    ):
        await workspace_access(workspace_id, user)
        return {"items": await repository.list_accounts(workspace_id)}

    @application.get("/api/social/accounts/{account_id}/creator-info")
    async def social_creator_info(
        account_id: str,
        workspace_id: str,
        user: dict = Depends(current_user),
    ):
        await workspace_access(workspace_id, user)
        account = await repository.get_account(workspace_id, account_id)
        if not account or account.get("platform") != "tiktok":
            raise HTTPException(status_code=404, detail="TikTok account not found")
        if settings.app_mode == "mock":
            return {
                "creator_username": account["external_account_id"],
                "privacy_level_options": [
                    "PUBLIC_TO_EVERYONE",
                    "MUTUAL_FOLLOW_FRIENDS",
                    "SELF_ONLY",
                ],
                "comment_disabled": False,
                "duet_disabled": False,
                "stitch_disabled": False,
                "max_video_post_duration_sec": 300,
            }
        try:
            ciphertext = account.get("access_token_ciphertext")
            if isinstance(ciphertext, str) and ciphertext.startswith("\\x"):
                ciphertext = bytes.fromhex(ciphertext[2:])
            account["access_token"] = application.state.token_cipher.decrypt(ciphertext)
            return await LivePlatformAdapter(
                "tiktok",
                tiktok_client_key=settings.tiktok_client_key,
                tiktok_client_secret=settings.tiktok_client_secret.get_secret_value(),
            ).fetch_creator_info(account)
        except Exception as exc:
            logger.warning("TikTok creator info could not be loaded (%s)", type(exc).__name__)
            raise HTTPException(
                status_code=502, detail="Could not load current TikTok publishing settings"
            ) from exc

    @application.post("/api/workspaces", status_code=201)
    async def create_workspace(
        body: WorkspaceCreate,
        request: Request,
        user: dict = Depends(current_user),
    ):
        authorization = request.headers.get("authorization", "")
        access_token = (
            authorization[7:].strip()
            if authorization.lower().startswith("bearer ")
            else request.cookies.get("social_access")
        )
        return await repository.create_workspace(body.name, user["id"], access_token)

    @application.put("/api/workspaces/{workspace_id}/brand-voice")
    async def save_brand_voice(
        workspace_id: str,
        body: BrandVoiceInput,
        user: dict = Depends(current_user),
    ):
        await workspace_access(workspace_id, user)
        saved = await repository.save_brand_voice(
            workspace_id, body.model_dump()
        )
        invalidate_generation_context(workspace_id)
        return saved

    @application.get("/api/workspaces/{workspace_id}/notifications")
    async def notifications(workspace_id: str, user: dict = Depends(current_user)):
        await workspace_access(workspace_id, user)
        return {
            "items": await repository.list_notifications(workspace_id, user["id"])
        }

    @application.post("/api/accounts/mock", status_code=201)
    async def create_mock_account(body: MockAccountCreate, user: dict = Depends(current_user)):
        if settings.app_mode != "mock":
            raise HTTPException(status_code=404, detail="Not found")
        await workspace_access(str(body.workspace_id), user)
        return await repository.create_mock_account(
            str(body.workspace_id), body.platform, body.external_account_id
        )

    @application.post("/api/queue", response_model=QueueOut, status_code=201)
    async def enqueue(body: QueueCreate, user: dict = Depends(current_user)):
        await workspace_access(str(body.workspace_id), user)
        draft = await repository.get_draft(str(body.workspace_id), str(body.draft_id))
        account = await repository.get_account(
            str(body.workspace_id), str(body.social_account_id)
        )
        if not draft or not account:
            raise HTTPException(status_code=404, detail="Draft or social account not found")
        content = draft.get("content") or {}
        if content.get("platform", draft.get("platform")) != account["platform"]:
            raise HTTPException(status_code=422, detail="Draft and account platforms do not match")
        if account.get("connection_status") != "connected":
            raise HTTPException(
                status_code=422,
                detail="Reconnect this social account before scheduling posts to it",
            )
        if settings.app_mode == "supabase":
            if account["platform"] == "whatsapp":
                raise HTTPException(
                    status_code=422,
                    detail="WhatsApp Status publishing is not supported by this integration",
                )
            source_asset = (
                await repository.get_asset(
                    str(body.workspace_id), draft.get("source_asset_id")
                )
                if draft.get("source_asset_id")
                else None
            )
            media_type = (
                (source_asset or {}).get("media_type")
                or (source_asset or {}).get("mime_type")
                or ""
            )
            if not source_asset or not source_asset.get("storage_path") or not media_type.startswith("video/"):
                raise HTTPException(
                    status_code=422,
                    detail=f"{account['platform'].title()} video publishing requires an uploaded video asset",
                )
        platform_options = body.platform_options
        if account["platform"] == "tiktok" and not platform_options.get("consent"):
            raise HTTPException(
                status_code=422,
                detail="Review the current TikTok privacy settings and consent before scheduling",
            )
        payload = body.model_dump()
        payload["workspace_id"] = str(body.workspace_id)
        payload["draft_id"] = str(body.draft_id)
        payload["social_account_id"] = str(body.social_account_id)
        payload["platform_options"] = platform_options
        job = await repository.enqueue(payload)
        return _queue_response(job)

    @application.get("/api/workspaces/{workspace_id}/queue")
    async def list_queue(
        workspace_id: str,
        limit: int = 100,
        user: dict = Depends(current_user),
    ):
        if limit < 1 or limit > 200:
            raise HTTPException(status_code=422, detail="limit must be between 1 and 200")
        await workspace_access(workspace_id, user)
        jobs = await repository.list_queue(workspace_id, limit)
        items = []
        for job in jobs:
            draft = job.get("content_drafts") or {}
            account = job.get("social_accounts") or {}
            content = draft.get("content") or {}
            items.append(
                {
                    **_queue_response(job),
                    "platform": content.get("platform", account.get("platform")),
                    "caption": content.get("caption", ""),
                    "account_name": (
                        account.get("display_name")
                        or account.get("external_account_id")
                        or "Connected account"
                    ),
                }
            )
        return {"items": items}

    @application.post(
        "/api/workspaces/{workspace_id}/queue/{job_id}/retry",
        response_model=QueueOut,
    )
    async def retry_queue_job(
        workspace_id: str,
        job_id: str,
        user: dict = Depends(current_user),
    ):
        await workspace_access(workspace_id, user)
        try:
            job = await repository.retry_queue_job(workspace_id, job_id)
        except RepositoryError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return _queue_response(job)

    @application.post("/api/worker/run-once", response_model=WorkerResult)
    async def run_worker(user: dict = Depends(current_user)):
        if not settings.enable_worker_http or settings.app_mode != "mock":
            raise HTTPException(status_code=404, detail="Not found")
        adapters = {
            platform: MockPlatformAdapter(platform)
            for platform in ("instagram", "whatsapp", "tiktok")
        }
        worker = PostingQueueWorker(
            repository,
            adapters,
            lease_seconds=settings.queue_lease_seconds,
            max_attempts=settings.queue_max_attempts,
        )
        return await worker.run_once(limit=10)

    @application.post("/api/queue/{job_id}/metrics/ingest")
    async def ingest_metrics(job_id: str, user: dict = Depends(current_user)):
        if settings.app_mode != "mock":
            raise HTTPException(status_code=404, detail="Not found")
        job = repository.queue.get(job_id) if isinstance(repository, MemoryRepository) else None
        if job is None:
            raise HTTPException(status_code=404, detail="Queue item not found")
        await workspace_access(job["workspace_id"], user)
        draft = await repository.get_draft(job["workspace_id"], job["draft_id"])
        platform = (draft.get("content") or {}).get("platform", draft.get("platform"))
        worker = MetricsIngestionWorker(
            repository, {platform: MockPlatformAdapter(platform)}
        )
        result = await worker.ingest_published_job(
            job["workspace_id"], job, collection_window="1h"
        )
        invalidate_generation_context(job["workspace_id"], platform)
        return result

    @application.post("/api/worker/metrics/run-once")
    async def run_metrics_worker(user: dict = Depends(current_user)):
        if not settings.enable_worker_http or settings.app_mode != "mock":
            raise HTTPException(status_code=404, detail="Not found")
        adapters = {
            platform: MockPlatformAdapter(platform)
            for platform in ("instagram", "whatsapp", "tiktok")
        }
        worker = MetricsIngestionWorker(repository, adapters)
        return {"ingested": await worker.run_once()}

    @application.get("/api/workspaces/{workspace_id}/feedback/top")
    async def top_feedback(
        workspace_id: str,
        platform: str | None = None,
        limit: int = 20,
        user: dict = Depends(current_user),
    ):
        if limit < 1 or limit > 100:
            raise HTTPException(status_code=422, detail="limit must be between 1 and 100")
        await workspace_access(workspace_id, user)
        rows = await repository.feedback(workspace_id, platform, limit)
        return {"items": rows}

    @application.get("/api/workspaces/{workspace_id}/feedback/export")
    async def export_feedback(
        workspace_id: str,
        platform: str | None = None,
        limit: int = 1000,
        user: dict = Depends(current_user),
    ):
        if limit < 1 or limit > 10000:
            raise HTTPException(status_code=422, detail="limit must be between 1 and 10000")
        await workspace_access(workspace_id, user)
        rows = await repository.feedback(workspace_id, platform, limit)
        content = "\n".join(json.dumps(row, ensure_ascii=True) for row in rows)
        return Response(
            content=(content + "\n") if content else "",
            media_type="application/x-ndjson",
            headers={"Content-Disposition": 'attachment; filename="learning-data.ndjson"'},
        )

    @application.get("/api/workspaces/{workspace_id}/queue/depth")
    async def queue_depth(workspace_id: str, user: dict = Depends(current_user)):
        await workspace_access(workspace_id, user)
        return {"active_jobs": await repository.queue_depth(workspace_id)}

    @application.post("/api/workspaces/{workspace_id}/trends")
    async def ingest_trend(
        workspace_id: str, records: list[TrendRecord], user: dict = Depends(current_user)
    ):
        await workspace_access(workspace_id, user)
        normalized = normalize_trends(records)
        stored = []
        for record in normalized:
            stored.append(
                await repository.add_trend(workspace_id, record.model_dump(mode="json"))
            )
            invalidate_generation_context(workspace_id, record.platform)
        return {"stored": len(stored), "items": stored}

    return application


def _asset_response(asset: dict) -> dict:
    return {
        "id": asset["id"],
        "workspace_id": asset["workspace_id"],
        "title": asset["title"],
        "source_text": asset.get("source_text", ""),
        "storage_path": asset.get("storage_path"),
        "media_type": asset.get("media_type") or asset.get("mime_type"),
        "size_bytes": asset.get("size_bytes"),
        "created_at": asset["created_at"],
    }


def _draft_response(draft: dict, content) -> dict:
    return {
        "id": draft["id"],
        "workspace_id": draft["workspace_id"],
        "source_asset_id": draft["source_asset_id"],
        "content": draft.get("content") or content.model_dump(mode="json"),
        "status": draft.get("status", "draft"),
        "created_at": draft["created_at"],
    }


def _queue_response(job: dict) -> dict:
    return {
        key: job[key]
        for key in (
            "id",
            "workspace_id",
            "draft_id",
            "social_account_id",
            "scheduled_at",
            "status",
            "attempt_count",
            "idempotency_key",
            "external_post_id",
            "last_error",
        )
        if key in job
    }


app = create_app()
