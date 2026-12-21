# Social Automation

An adapter-driven foundation for creating, scheduling, and measuring social content with Supabase as the durable system of record. Read [docs/ADR.md](docs/ADR.md) for stack rationale, trade-offs, the system diagram, and repository layout.

> **Integration status:** Mock mode is local-only. Instagram/TikTok OAuth and a limited real publishing adapter are implemented, but real production operation still requires your own registered/approved apps, credentials, production HTTPS callback registration, and end-to-end account testing. The live publisher supports Instagram Reels and TikTok video Direct Post only. TikTok requires an explicit per-post consent and privacy choice and may be private-only before app audit. WhatsApp Status publishing is not supported. See [platform constraints](docs/PLATFORM_INTEGRATIONS.md).

> **Generation/media status:** Real draft generation uses the OpenAI API when `OPENAI_API_KEY` is configured; explicit mock test mode uses a deterministic generator. Uploaded media is stored, but automatic transcription, clipping, subtitle rendering, and platform-specific media transformation are not wired into draft generation. No trend source is enabled by default. Configure and validate these providers before advertising them as available features.

## Architecture

```text
Dashboard -> FastAPI -> Supabase Auth / Postgres (RLS) / Storage
                                |
                    SQL queue functions (SKIP LOCKED)
                                |
                     Python worker processes
                  /           |             \
         FFmpeg/transcriber  AI provider  social/trend adapters
                                |
                  metrics -> normalized learning feedback
```

## Repository layout

```text
app/main.py       HTTP gateway, authentication, and API routes
app/core/         configuration, encryption, structured logging
app/platforms/    platform contracts and mock implementation
app/services/     generation, media, trend, and scoring services
app/workers/      queue, metrics, and trend worker entry points
app/static/       dashboard assets
supabase/         Supabase CLI configuration and versioned migrations
tests/            focused unit and integration tests
scripts/          end-to-end mock smoke test
docs/ADR.md       architecture decisions and delivery plan
```

## Development

Requirements: Python 3.12+, pip, and (for media jobs) FFmpeg/ffprobe. Supabase CLI is only needed to run the database locally.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
Copy-Item .env.example .env
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Open the address exposed by the app host on port `8000`. Health is available at `/healthz`; readiness is `/readyz`. The default is Supabase mode; without credentials the dashboard explains what must be configured, sign-up/login return a clear service-unavailable error, and `/readyz` stays unavailable. To use real accounts, configure Supabase/Auth/Storage as below before inviting users. `APP_MODE=mock` is for tests only: accounts are process-local, erased on restart, and cannot connect or publish to real accounts.

Copy `.env.example` to `.env`, keep `APP_MODE=supabase` and `APP_ENV=development`, and fill in real Supabase values for local development. Blank provider credentials deliberately keep those integrations unavailable rather than simulating production behavior. Never commit `.env` or put server credentials in browser code.

For optional faster-whisper transcription support, install `python -m pip install -e ".[media]"`.

Run tests and the mock workflow:

```powershell
pytest
python scripts/smoke.py
```

## Supabase setup

The public [Terms of Service](app/static/terms.html) and [Privacy Notice](app/static/privacy.html) are drafts with required operator placeholders. Replace the legal entity, contact, jurisdiction, and deployment-specific data-retention/provider details and obtain qualified legal review before production use.

1. Create a Supabase project and configure email/password and any desired OAuth providers under **Authentication → Providers**.
2. For local Supabase, run `supabase start` then `supabase db reset`; update `site_url` and `additional_redirect_urls` in `supabase/config.toml` to the host you use to access the dashboard. For a hosted project, run `supabase link --project-ref <project-ref>` then `supabase db push`. The versioned migration is in `supabase/migrations/`.
3. Create a private Storage bucket named `social-assets`. Apply equivalent workspace-membership policies before exposing it to clients; uploads in this starter are routed through the server.
4. Configure Auth email confirmation, password rules, SMTP for production, allowed site/redirect URLs, and any desired social login providers in Supabase Auth.
5. Set `APP_MODE=supabase`, `APP_ENV=production`, `APP_PUBLIC_URL` (the public HTTPS origin), `SUPABASE_URL`, `SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY`, `TOKEN_ENCRYPTION_KEY`, and `OPENAI_API_KEY` only in the server environment. The service role bypasses RLS; never put it in dashboard code. Generate the 32-byte encryption key locally; keep it in a secrets manager and back it up securely.
6. User email/password login, signup, refresh, and logout are handled by Supabase Auth. The API stores auth tokens in HttpOnly cookies, checks workspace membership, and uses same-origin checks for production cookie-authenticated writes. Real draft generation uses the configured OpenAI model and validates/repairs content against the shared schema.

Supabase users are listed under **Authentication → Users** (`auth.users`); this project stores their companion display names in `public.profiles`, not in a `public.users` table.

## OAuth and platform setup

- **These are not users’ social passwords.** Users click **Connect** and sign in on the official Instagram or TikTok authorization page. The platform returns to the configured callback with a short-lived code; the server exchanges it for scoped tokens, encrypts those tokens, and associates the platform account ID with the user's workspace. The user can then select that exact connected account in the draft's **Publish this post to** field.
- **Meta / Instagram:** Create a Meta app, add Instagram Login/API products, configure your public host, and register the exact `INSTAGRAM_REDIRECT_URI` as `https://YOUR_DOMAIN/api/oauth/callback/instagram`. Request `instagram_business_basic` and `instagram_business_content_publish`. Set `META_APP_ID` and `META_APP_SECRET`. Review/advanced access approval is required for public users. Live publishing currently supports Reels only.
- **TikTok:** Register an app, add Login Kit and Content Posting API, enable Direct Post, configure your public host, and register the exact `TIKTOK_REDIRECT_URI` as `https://YOUR_DOMAIN/api/oauth/callback/tiktok`. Request `user.info.basic`, `video.publish`, and `video.upload`. Set `TIKTOK_CLIENT_KEY` and `TIKTOK_CLIENT_SECRET`. Complete the Content Posting API audit before expecting public visibility.
- Copy `.env.example` to `.env` and replace `YOUR_DOMAIN`, project/app identifiers, and server-only secret placeholders. The callback URL in `.env` must exactly match the callback registered in the Meta/TikTok developer consoles. OAuth will not connect real accounts until those apps and credentials are configured.
- **WhatsApp Business:** Cloud API messaging is not general Status publishing; a messaging integration is not configured in this deployment.
- The app encrypts social access/refresh tokens using the server-side key before storing them. Never log tokens, authorization headers, OAuth callback query values, or webhook secrets.

## Production deployment

1. Configure Supabase/Auth/Storage as above and register the two HTTPS OAuth callback URLs:
   - `https://YOUR-DOMAIN/api/oauth/callback/instagram`
   - `https://YOUR-DOMAIN/api/oauth/callback/tiktok`
2. Copy `.env.example` to `.env`, replace every placeholder, then set production secrets in a managed secret store or protected `.env` file on the host. Do not commit `.env`.
3. Replace the `social-studio.example` placeholders in `APP_PUBLIC_URL`, `INSTAGRAM_REDIRECT_URI`, and `TIKTOK_REDIRECT_URI` with your registered public HTTPS host, exactly matching the app registrations. Add TLS termination at a managed load balancer/reverse proxy.
4. Apply the migration before starting the application:

   ```powershell
   supabase link --project-ref <project-ref>
   supabase db push
   ```

5. Build and run the API and worker as separate, restartable containers:

   ```powershell
   docker compose build
   docker compose up -d
   docker compose ps
   docker compose logs -f web worker
   ```

6. Verify `/healthz`, `/readyz`, email confirmation, account OAuth callbacks, media upload, and scheduled publish against platform test accounts. Keep the worker running continuously; it claims due queue rows while users are offline. Use persistent process supervision, backups, queue-depth/lease alerts, error monitoring, log retention, and rotation of app secrets. Configure resource and upload limits at the reverse proxy too.

The included Compose setup is a deployable container baseline, not a managed hosting account: a production domain, TLS, Supabase project, email provider, Meta/TikTok app review, credentials, monitoring, and data-processing/legal policies must be supplied by the operator.

## Configuration

See [.env.example](.env.example). `TOKEN_ENCRYPTION_KEY` must be a URL-safe base64-encoded 32-byte key outside mock-only development. Rotate it using a managed envelope-encryption/KMS process; changing it without re-encrypting stored tokens makes them unreadable.

## Operational notes

- Queue rows have an idempotency key, lease/visibility timeout, retry schedule, and terminal dead-letter state.
- `python -m app.workers.run` (or the Compose `worker` service) runs the production Postgres-backed publisher and metrics poller independently of browser sessions.
- `MetricsIngestionWorker` supports 1h/24h/7d collection windows; schedule a single metrics worker and call the trend refresh worker with approved provider adapters. Expired trend cleanup is available through the service-only SQL function.
- `/api/workspaces/{workspace_id}/feedback/export` returns newline-delimited JSON for approved fine-tuning workflows.
- Queue workers use SQL functions and `SKIP LOCKED`; they never hold a transaction open while calling an external API.
- Database RLS policies derive tenant access from `workspace_members`. Server-side service-role operations must still perform explicit membership checks.
- Platform APIs, webhook signatures, rate limits, and available metrics are capability-specific. Mock mode is not evidence that a real account can publish.
- Configure structured logs, secret redaction, request correlation IDs, queue-depth alerts, worker lease monitoring, and retention policies before production use.
