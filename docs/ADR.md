# Architecture Decision Records

## ADR-001: Python for the API, orchestration, and media workers

- **Status:** Accepted
- **Decision:** Use Python 3.12, FastAPI, Pydantic 2, and asyncio for the API and worker-facing application services.
- **Reasoning:** Python has mature media, AI-provider, schema-validation, and asynchronous HTTP ecosystems. Keeping orchestration and media workflows together avoids unnecessary cross-language service boundaries at this product stage.
- **Trade-offs:** CPU-heavy media work must run in bounded worker processes rather than API request handlers. Python's async runtime is not a substitute for process-level isolation or database concurrency controls.

## ADR-002: Supabase Postgres is the durable system of record

- **Status:** Accepted
- **Decision:** Model tenant data in versioned PostgreSQL migrations, use Supabase Auth identities and Storage paths, enforce workspace membership with RLS, and claim work with Postgres row locks (`FOR UPDATE SKIP LOCKED`).
- **Reasoning:** Postgres transactions make queue claims, idempotency, and tenant-scoped persistence auditable and reliable. Supabase supplies managed Auth, Storage, and Postgres without introducing another durable datastore.
- **Trade-offs:** Database functions and policies are PostgreSQL-specific. A service role bypasses RLS, so server code must resolve workspace access explicitly and never expose service credentials to the browser.

## ADR-003: PostgreSQL functions implement the posting queue

- **Status:** Accepted
- **Decision:** Keep queue state and claim/retry/lease transitions in SQL functions. Workers call those functions using a restricted server connection.
- **Reasoning:** `SKIP LOCKED` supports concurrent claimers without handing lease correctness to an in-process queue. PostgreSQL also gives durable idempotency and retry scheduling.
- **Trade-offs:** Queue throughput is bounded by the database and requires operational monitoring, lease recovery, and a deliberate worker poll interval. Higher-volume deployments can move execution to a broker while retaining Postgres as the source of truth.

## ADR-004: Vanilla browser modules for the initial dashboard

- **Status:** Accepted
- **Decision:** Ship a small accessible HTML/CSS/ES-module dashboard served by FastAPI rather than adding a separate frontend build system.
- **Reasoning:** The first release needs a thin control surface for the API, not a second application runtime. Static modules keep setup, deployment, and security boundaries small.
- **Trade-offs:** Complex workflows may justify React or another component framework later. The UI is not a substitute for the API's authorization checks.

## ADR-005: FFmpeg for media inspection and rendering

- **Status:** Accepted
- **Decision:** Use FFmpeg/ffprobe subprocesses for media probing, transcoding, normalization, and subtitle burn-in. Keep transcription and segment selection behind provider interfaces; faster-whisper can be deployed as an optional worker dependency.
- **Reasoning:** FFmpeg is the interoperable, widely deployed standard for practical media transformations. Isolating transcription avoids forcing large model downloads or GPU requirements into API installations.
- **Trade-offs:** FFmpeg must be installed and patched in worker images. Media inputs require size, duration, codec, and execution-time limits; CPU/GPU capacity determines throughput.

## ADR-006: Provider interfaces and mock mode for external services

- **Status:** Accepted
- **Decision:** Define provider contracts for social platforms, AI generation, and trend sources. Use explicit mock implementations for local testing; configured live adapters currently cover Instagram Reels and TikTok video Direct Post, subject to app approval and user consent.
- **Reasoning:** Platform APIs and account-tier capabilities change, and some requested actions (notably WhatsApp Status publishing) are not generally exposed as a supported Cloud API operation. Provider boundaries prevent unsupported behavior from being represented as a successful publish.
- **Trade-offs:** Only those two video capabilities are implemented. Text-only and other Instagram formats, WhatsApp Status, TikTok photo posting, production trend sources, and model-backed generation still require provider work and approved credentials. Platform behavior must be revalidated before app review and API upgrades.

## ADR-007: Pytest and contract-focused testing

- **Status:** Accepted
- **Decision:** Use pytest for unit, API, and mock-adapter integration tests, with a runnable end-to-end mock smoke script.
- **Reasoning:** One test runtime covers Python validation, queue rules, scoring, and adapter behavior with low setup overhead.
- **Trade-offs:** Real Supabase, OAuth, and platform certification require separate opt-in staging tests and credentials; the default suite must never contact those services.

## System diagram

```mermaid
flowchart LR
  Browser[Dashboard] -->|HttpOnly session cookies| API[FastAPI Gateway]
  API --> Auth[Supabase Auth]
  API --> DB[(Supabase Postgres\nRLS + pgvector)]
  API --> Storage[Supabase Storage]
  DB --> Queue[SQL queue functions\nSKIP LOCKED + leases]
  Queue --> Workers[Python workers]
  Workers --> Media[FFmpeg / transcription provider]
  Workers --> AI[AI generation provider]
  Workers --> Trends[Trend provider adapters]
  Workers --> Social[Instagram / WhatsApp / TikTok adapters]
  Social --> Webhooks[Verified platform webhooks]
  Webhooks --> API
  Social --> Metrics[Metrics ingestion worker]
  Metrics --> DB
  DB -->|ranked learning context| Workers
```

## Planned repository layout

```text
.
├── app/
│   ├── core/             # config, token encryption, structured logging
│   ├── platforms/        # shared contract and mock/platform adapters
│   ├── services/         # generation, trends, media, scoring, feedback
│   ├── workers/          # queue, trend, and metrics worker entry points
│   ├── static/           # dependency-light dashboard
│   ├── main.py           # HTTP gateway, Supabase Auth validation, route authorization
│   └── repository.py     # mock and Supabase persistence
├── supabase/
│   ├── config.toml
│   └── migrations/       # ordered SQL migrations and RLS policies
├── tests/                # unit and mock integration tests
├── scripts/              # end-to-end mock smoke test
├── docs/ADR.md
├── .env.example
├── pyproject.toml
└── README.md
```

## Incremental delivery plan

1. Supabase schema, RLS, Auth integration boundary, and health/dashboard foundation.
2. Encrypted token handling and platform contracts with deterministic mock adapters.
3. Durable queue claim, lease, retry, dead-letter, and worker execution.
4. Strict draft schemas, generation provider boundary, and bounded media processing.
5. Trend normalization, metrics scoring, feedback retrieval, tests, and smoke workflow.
