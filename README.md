# CheckR

**AI-assisted, human-in-the-loop evaluation of handwritten examination answer sheets.**

CheckR reads scanned answer-sheet booklets, splits them into per-question answers,
proposes a **criteria-level mark** for each answer against the examiner's marking
scheme, and then gets out of the way: nothing is ever finalised without a teacher
decision on the record.

The AI proposes. The examiner decides. Every decision is auditable.

> **2026-12 status — university-hosted build.** The prototype has been extended
> with institution/exam scoping, the target staff roles, locked rubric versions,
> upload batches with per-script exceptions, assignment-scoped teacher review,
> separate audited publication, student-only published results, provider usage
> ledgers, budgets and kill switches. Production is designed for frontier model
> APIs paid for by the university; Ollama remains the development/offline
> provider. See:
>
> - `docs/target-architecture.md` — ADR and state machine
> - `docs/api-contracts.md` — API surface
> - `docs/implementation-report.md` — what was built, verified and deferred
> - `docs/deployment-runbook.md`, `docs/cost-control-runbook.md`,
>   `docs/security-privacy.md` — operations
>
> The screenshots below predate the batch/publication screens but the
> marking-desk visual language is unchanged.


---

## Table of contents

- [What it does](#what-it-does)
- [Design principles](#design-principles)
- [Screens](#screens)
- [Architecture](#architecture)
- [Processing pipeline](#processing-pipeline)
- [Human-in-the-loop guarantees](#human-in-the-loop-guarantees)
- [Data model](#data-model)
- [Repository layout](#repository-layout)
- [Quick start (Docker)](#quick-start-docker)
- [Local development (no Docker)](#local-development-no-docker)
- [Accounts](#accounts)
- [Configuration](#configuration)
- [Authentication & access](#authentication--access)
- [AI providers](#ai-providers)
- [API reference](#api-reference)
- [Frontend](#frontend)
- [Tests & linting](#tests--linting)
- [Production notes](#production-notes)

---

## What it does

| Area | Capability |
| --- | --- |
| **Authentication** | Email/password, bcrypt hashing, JWT access + refresh tokens, institution memberships, role-based access (`platform_operator`, `institution_admin`, `exam_cell`, `uploader`, `teacher`, `chief_examiner`, `auditor`, `student`, plus legacy roles), exam/assignment scoping |
| **Examinations** | Create exams, define questions with type, max marks, expected answer, keywords, and an ordered **marking scheme** of criteria; extract a reviewable draft rubric from uploaded official papers |
| **Uploads** | Multi-page PDF, JPG and PNG; page-count and size limits enforced at the API boundary |
| **Imaging** | Non-destructive preprocessing: deskew, contrast/normalisation, thumbnails. Originals are never overwritten |
| **OCR / transcription** | Handwriting transcription through a provider abstraction, with confidence and per-region bounding boxes |
| **Segmentation** | Splits page transcripts into answers keyed by question number, with low-confidence / unassigned text surfaced rather than silently dropped |
| **Evaluation** | Partial-mark scoring **per marking criterion**, plus reasoning, strengths, gaps, contradictions and flags |
| **Confidence** | Every AI result carries a confidence score banded into `high` / `medium` / `low`; low confidence is flagged for a human |
| **Review** | Accept, override with a teacher mark, or flag — with an optional examiner note |
| **Results** | Per-submission result, finalise / reopen, per-exam aggregates (average, high, low, completion) and CSV export |
| **Audit** | Immutable `audit_logs` record of every evaluation and review action, with actor, entity and description |
| **Jobs** | A durable PostgreSQL-backed queue with retries, plus an optional Redis wake-up signal |

---

## Design principles

1. **The AI never has the final word.** AI scores are stored separately from teacher
   scores and are never overwritten. A teacher decision supersedes, it does not erase.
2. **Never trust OCR blindly.** Every evaluation is given the raw answer *image* as
   well as the transcription, so the model can cross-check what the transcription
   claims. Low-confidence transcriptions are flagged for manual verification.
3. **Validate everything the model returns.** All model output is parsed, clamped and
   repaired before it can touch the database — never minted or invented. See
   `backend/app/ai/validation.py`.
4. **No secrets in code.** Configuration comes from the environment; the app warns at
   startup when a secret is weak or a provider is misconfigured.
5. **No fake features.** Every button, chip and panel in the UI is wired to a real
   endpoint and real state. Mock AI is a test-only provider, never a user-facing
   mode.

---

## Screens

Screenshots are intentionally omitted from this clean build: the old images
showed the retired demo account and mock evaluation data. Run the app and sign in
with a provisioned role account to inspect the current screens.

The interface follows the **Academic Precision** design system shipped in
`design files/`: a restrained navy/gold academic palette, tabular-figure marks
(`font-mono tnum`), and a three-panel evaluation workspace. Selecting a question
moves the manuscript viewer to the page it was detected on and highlights the
detected lines; the toolbar chip names those pages (`Q2 · Pages 1–2`).

---

## Architecture

```
                    ┌────────────────────────┐
   Browser  ──────► │  React + TS + Vite SPA │   (frontend/)
                    └───────────┬────────────┘
                                │  /api  (dev-server proxy in Docker)
                                ▼
                    ┌────────────────────────┐
                    │  FastAPI (app.main)    │  REST, JWT auth, rate limits
                    └───────┬────────┬───────┘
                            │        │ enqueue
              ┌─────────────┘        └──────────────┐
              ▼                                     ▼
   ┌────────────────────┐               ┌──────────────────────┐
   │ PostgreSQL         │  FOR UPDATE   │  Worker process      │
   │ (data + job queue) │◄──SKIP LOCKED─│  app.workers.worker  │
   └────────────────────┘               └──────────┬───────────┘
                                                   │
              ┌────────────────────────────────────┼────────────────────┐
              ▼                    ▼               ▼                    ▼
     ┌────────────────┐   ┌──────────────┐  ┌─────────────┐   ┌──────────────────┐
     │ Imaging        │   │ AI provider  │  │ Segmentation│   │ Storage          │
     │ PyMuPDF/Pillow │   │ mock|gemini| │  │ question↔   │   │ local | S3       │
     │ deskew, thumbs │   │ openai|...   │  │ answer      │   │ originals/pages  │
     └────────────────┘   └──────────────┘  └─────────────┘   └──────────────────┘
```

**Why PostgreSQL holds the queue:** correctness never depends on Redis. Jobs are
claimed with `SELECT … FOR UPDATE SKIP LOCKED`, so several workers can run safely
and a crash simply leaves the job to be retried. Redis is used only to shorten the
poll interval so the UI feels immediate — if it is down, everything still works.

---

## Processing pipeline

A submission moves through these statuses:

```
uploaded → processing → ocr_processing → answers_detected → ai_evaluating
        → ready_for_review → reviewed → completed
                                                   ↘ failed
```

Each stage is a job type (`process_submission`, `preprocess_page`, `ocr_page`,
`segment_answers`, `evaluate_answer`, `evaluate_submission`, `generate_result`):

1. **Extract** — PDF pages are rendered to images (or a JPG/PNG is taken as-is).
   The original artefact is stored untouched.
2. **Preprocess** — deskew, normalise, build a thumbnail. All derivatives are stored
   under separate keys.
3. **OCR** — the provider transcribes each page with a confidence and region boxes.
4. **Segment** — transcripts are split into answers keyed by question number. Text
   that cannot be attributed is reported, not discarded; uncertain boundaries are
   flagged. Each answer keeps the OCR region boxes it was read from, together with
   the page each box belongs to, so the workspace can open the manuscript on the
   right page instead of inferring it from roster position.
5. **Evaluate** — each answer is scored criterion-by-criterion against the marking
   scheme, with the answer image supplied alongside the transcription.
6. **Await review** — the submission lands in `ready_for_review` and appears in the
   evaluation queue.
7. **Finalise** — once every answer carries a teacher decision, the sheet can be
   finalised and its result becomes final.

---

## Human-in-the-loop guarantees

- **AI and teacher marks are stored in different columns.** `answers.ai_score` is
  never mutated by a review; `answers.teacher_score` records the human value. The
  `final_score` is the effective one.
- **Superseded evaluations are retained.** Re-running the AI creates a new
  `evaluations` row; the previous one remains queryable via
  `GET /api/answers/{id}/evaluations`.
- **Every decision is an immutable audit record** (`answer.review.accepted`,
  `answer.review.overridden`, `answer.review.flagged`, `submission.finalised`, …).
- **Finalisation requires completeness.** Finalising a sheet with unreviewed answers
  is rejected with a `400` explaining what remains.
- **Reopening is explicit and audited** (`POST /submissions/{id}/reopen`).

---

## Data model

15 tables, created by the initial Alembic revision:

| Table | Purpose |
| --- | --- |
| `users` | Accounts, bcrypt password hashes, roles |
| `refresh_tokens` | Rotating refresh tokens |
| `exams` | Examinations owned by a teacher |
| `questions` | Questions with type, marks, expected answer, keywords |
| `marking_criteria` | Ordered per-question criteria and their marks |
| `submissions` | One student's booklet, status, aggregates |
| `submission_pages` | Page artefacts (original / processed / thumbnail keys) |
| `answers` | Per-question detected answers, transcription, AI + teacher marks |
| `answer_regions` | Bounding boxes mapping an answer to page regions |
| `ocr_results` | Raw OCR output, confidence, provider/model provenance |
| `evaluations` | One row per AI evaluation run (provider, model, prompt, engine) |
| `evaluation_criteria` | Per-criterion outcome for an evaluation |
| `teacher_reviews` | Human decisions, with reason and actor |
| `processing_jobs` | Durable job queue |
| `audit_logs` | Immutable action log |

`JSON` columns use native `JSONB` on PostgreSQL with a portable fallback elsewhere,
so the same models run on SQLite in tests.

**Question → answer → page mapping.** The relationship the workspace navigates by
lives in `answer_regions`: each row points at a `submission_pages` row and carries
normalised `(x0, y0, x1, y1)` coordinates. `app/services/page_mapping.py` builds the
per-answer view of that data for `GET /api/answers/{id}` (`pages`, ordered by page
number, each with its regions) and `GET /api/submissions/{id}/answers`
(`page_numbers` for the roster). Nothing is hard-coded in the frontend and no
mapping is ever invented:

| Source | `page_mapping_source` | `page_mapping_uncertain` |
| --- | --- | --- |
| Region boxes recorded during segmentation | `regions` | `false` |
| Detection metadata (`source_pages`) only, e.g. a boundary that spanned pages | `detection_meta` | `true` |
| No evidence at all | `unknown` | `true` (`pages: []`) |

When the mapping is unknown the viewer stays where it is and says so — it never
falls back to page 1.

---

## Repository layout

```
checkR/
├── backend/
│   ├── app/
│   │   ├── ai/            provider abstraction, mock/gemini/openai/anthropic/local, validation
│   │   ├── api/           routers, dependencies, rate limits
│   │   ├── core/          config, logging, security
│   │   ├── db/            base, session, enums
│   │   ├── imaging/       PDF rasterisation and page preprocessing
│   │   ├── models/        SQLAlchemy models
│   │   ├── prompts/       versioned prompt modules (OCR + per-answer-type evaluation)
│   │   ├── schemas/       Pydantic request/response models
│   │   ├── segmentation/  question ↔ answer segmentation
│   │   ├── services/      business logic (incl. page_mapping.py — answer → page)
│   │   ├── storage/       local + S3 backends
│   │   ├── workers/       background worker
│   │   └── main.py        FastAPI app factory
│   ├── alembic/           migrations
│   ├── tests/             pytest suite
│   ├── Dockerfile
│   └── pyproject.toml
├── frontend/
│   ├── src/
│   │   ├── components/    UI primitives, layout, domain components
│   │   ├── lib/           API client, types, formatting, authOptions.ts, answerNavigation.ts
│   │   └── pages/         one module per screen
│   └── Dockerfile
├── design files/          visual source of truth
├── docker-compose.yml
└── .env.example
```

---

## Quick start (Docker)

Requires Docker with Compose v2.

```bash
cp .env.example .env          # then edit the ports/secret if needed
docker compose up --build
```

Then open **http://localhost:5173** and sign in with an account provisioned by your administrator (see [Accounts](#accounts)).

The stack runs these services:

| Service | Host port (default) | Notes |
| --- | --- | --- |
| `frontend` | `5173` (`FRONTEND_HOST_PORT`) | Vite dev server; proxies `/api` to the backend |
| `backend` | `8000` (`BACKEND_HOST_PORT`) | Serves the API after schema migration |
| `worker` | — | Background processing |
| `migrate` | — | One-shot `alembic upgrade head` |
| `postgres` | `5432` (`POSTGRES_HOST_PORT`) | Primary datastore **and** job queue |
| `redis` | `6379` (`REDIS_HOST_PORT`) | Optional wake-up signal only |

If any of those ports are already taken on your machine, change the matching
variable in `.env` — the published ports are configurable for exactly this reason.

Useful commands:

```bash
docker compose logs -f backend          # follow API logs
docker compose exec backend pytest -q   # run the test suite in the container
docker compose exec postgres psql -U checkr -d checkr
docker compose down                     # stop (keeps volumes)
docker compose down -v                  # stop and wipe data
```

---

## Local development (no Docker)

**Backend** (Python 3.11+; 3.12/3.13 are both fine):

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"

# Point the app at a PostgreSQL instance. These defaults match .env.example;
# if you changed POSTGRES_HOST_PORT in .env, use that value here too:
export DATABASE_URL="postgresql+asyncpg://checkr:checkr@localhost:5432/checkr"
export DATABASE_URL_SYNC="postgresql+psycopg://checkr:checkr@localhost:5432/checkr"

alembic upgrade head
python scripts/bootstrap_accounts.py       # provision the five local role accounts

# BACKEND_HOST_PORT is the single source of truth for the backend port. The
# frontend dev server reads the same value from .env, so the two stay in step.
# If 8000 is already taken, change it in .env (don't just change it here).
export BACKEND_HOST_PORT="${BACKEND_HOST_PORT:-8000}"
uvicorn app.main:app --reload --port "$BACKEND_HOST_PORT"
```

A worker is only needed for background jobs:

```bash
cd backend && python -m app.workers.worker
```

**Frontend**:

```bash
cd frontend
npm install
npm run dev            # http://localhost:5173 (5174 if the compose stack holds 5173)
```

The dev server serves the SPA and proxies `/api` to the backend, so the app is
always same-origin (no CORS in the login path). The target is resolved in this
order — `VITE_PROXY_TARGET` from the environment (docker compose sets this to
`http://backend:8000`, since container ports are not host ports), then
`VITE_PROXY_TARGET` in an env file, then
`http://127.0.0.1:$BACKEND_HOST_PORT` from the repository `.env`, then
`http://127.0.0.1:8000`. Vite prints the resolved target on startup and probes it:

```
➜  /api        proxied to http://127.0.0.1:8000
```

`127.0.0.1` is used deliberately rather than `localhost`, which can resolve to
IPv6 and reach an unrelated service.

When a build is served **without** a reverse proxy (for example `vite preview` or
a static host), set `VITE_API_BASE_URL` to the API origin, such as
`http://127.0.0.1:8000` (an existing `/api` suffix is accepted). The client keeps
that origin instead of sending `/api/...` to the page's host; also set
`FRONTEND_ORIGIN` to the site's origin so the backend's CORS policy allows it.
If it is unset, requests stay same-origin and `/api` must be proxied — a static
host answers `/api/auth/login` with 404 because it has no API routes.

### If sign-in returns 404 or 500

The login request goes to `/api/auth/login` on the dev server's own origin and is
forwarded to the backend, so a failure there is a **proxy target** problem, not a
missing route:

| What you see | What it means |
| --- | --- |
| `{"error":{"code":"not_found"}}` (no `detail` field) | Something that is not CheckR owns the target port |
| `500` / `ECONNREFUSED` in the Vite log | Nothing is listening on the target port |

Check the `➜  /api  proxied to …` line, and the startup probe warning if there is
one. To point the dev server somewhere else for one run:

```bash
VITE_PROXY_TARGET=http://127.0.0.1:8000 npm run dev
```

To confirm the backend itself is healthy:

```bash
curl -s http://127.0.0.1:8000/api/health
curl -s -X POST http://127.0.0.1:8000/api/auth/login \
  -H 'content-type: application/json' \
  -d '{"email":"you@institution.edu","password":"<your-password>"}'
```

---

## Accounts

There is **no demo account and no startup seed**. Accounts are provisioned by an
administrator or by the local bootstrap command:

```bash
cd backend
python scripts/bootstrap_accounts.py
```

The bootstrap creates one active account per role (institution admin, exam cell,
uploader, teacher, student). Its passwords are read from the gitignored
`backend/.env.test-accounts` file (keys such as
`CHECKR_ADMIN_PASSWORD`), never from source code or the README. The command is
idempotent and updates existing accounts by email.

To remove old demo/mock examination data explicitly:

```bash
python scripts/reset_demo_data.py --yes
```

The reset refuses to run in production, requires `--yes`, prints before/after
table counts, preserves migrations, and is safe to run twice.

---

## Configuration

All configuration is environment-driven. See `.env.example` for the annotated
list. Highlights:

| Variable | Default | Purpose |
| --- | --- | --- |
| `ENVIRONMENT` | `development` | `development` \| `production` |
| `DATABASE_URL` / `DATABASE_URL_SYNC` | localhost Postgres | Async driver / sync (Alembic) driver |
| `REDIS_URL` | `redis://localhost:6379/0` | Optional job wake-up signal |
| `JWT_SECRET` | insecure default | **Must** be replaced in production (surfaced at startup) |
| `ACCESS_TOKEN_EXPIRE_MINUTES` / `REFRESH_TOKEN_EXPIRE_DAYS` | `30` / `14` | Token lifetimes |
| `AI_PROVIDER` | `ollama` | `ollama` \| `local` \| `gemini` \| `openai` \| `anthropic` \| `openclaw` (demo-only; `mock` is for the test suite only) |
| `AI_API_KEY` | *(empty)* | Provider credential — never hard-coded |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Ollama endpoint; compose overrides it to `http://host.docker.internal:11434` for containers |
| `OLLAMA_OCR_MODEL` | `qwen3-vl:2b-instruct-q4_K_M` | Vision model used for handwriting OCR / answer-sheet reading |
| `OLLAMA_EVALUATION_MODEL` | `qwen2.5:1.5b` | Text model used for rubric evaluation & criterion grading |
| `RUBRIC_EXTRACTION_PROVIDER` | *(empty → `AI_PROVIDER`)* | Dedicated extraction provider; never reuses the evaluation stage |
| `RUBRIC_EXTRACTION_MODEL` | `qwen3:8b` | Dedicated extraction model; empty falls back to the evaluation model with a startup warning |
| `RUBRIC_EXTRACTION_TIMEOUT` / `RUBRIC_EXTRACTION_NUM_CTX` | `900` / `16384` | Extraction request timeout / context window |
| `RUBRIC_EXTRACTION_NUM_PREDICT` / `RUBRIC_EXTRACTION_TEMPERATURE` | `8192` / `0.0` | Extraction output budget / sampling temperature |
| `RUBRIC_EXTRACTION_THINK` / `RUBRIC_EXTRACTION_KEEP_ALIVE` | `false` / `0` | Disable Qwen3 reasoning for strict JSON / unload after the job |
| `RUBRIC_EXTRACTION_PROMPT_VERSION` | `rubric_extraction_v2` | Versioned extraction prompt (`v1` kept for history) |
| `OLLAMA_UNLOAD_AFTER_STAGE` | `true` | Unload model at stage boundaries (8 GB memory optimization) |
| `OLLAMA_NUM_CTX` | `16384` | Context window size |
| `OLLAMA_PROBE_TIMEOUT` / `OLLAMA_INFERENCE_TTL` | `90` / `60` | Settings model-check timeout / health-check result reuse (seconds) |
| `AI_CONFIDENCE_HIGH` / `AI_CONFIDENCE_MEDIUM` | `0.85` / `0.60` | Confidence banding |
| `STORAGE_PROVIDER` | `local` | `local` \| `s3` |
| `MAX_UPLOAD_MB` / `MAX_SUBMISSION_PAGES` | `40` / `80` | Upload guardrails |
| `WORKER_POLL_INTERVAL_SECONDS` / `WORKER_MAX_ATTEMPTS` | `2` / `3` | Queue behaviour |
| `SELF_REGISTRATION_ENABLED` | `false` | Allow sign-up from the sign-in screen (see below) |

`.env` is gitignored; only `.env.example` is committed.

---

## Authentication & access

CheckR is deployed as **institution-controlled infrastructure**, so the default is
that nobody can create an account from the sign-in screen:

- **Account provisioning is administrative.** `SELF_REGISTRATION_ENABLED` defaults
  to `false`; the bootstrap script (or an operator) creates accounts out of band.
  `POST /api/auth/register` returns **403** while it is closed — the link is hidden
  in the UI *and* refused by the server. Set the flag to `true` only if open sign-up
  is a deliberate decision for a deployment.
- **The server decides what the screen may show.** `GET /api/auth/environment`
  (public, no token) returns `{ environment, self_registration_enabled }`. The SPA
  renders the registration link from that payload, and fails closed while it loads
  or if it errors.
- **Sign-in failures never enumerate accounts.** An unknown address and a wrong
  password both return `401 Invalid email or password.`, surfaced as an inline
  alert next to the form rather than a transient toast.
- **Credentials are never logged.** The logging configuration redacts any line
  containing sensitive keywords; request bodies are not logged.
- **Protected routes** are wrapped in `RequireAuth`, which redirects anonymous
  visitors to `/login` and returns them to the page they asked for after sign-in.
  Access tokens live in memory-backed `localStorage` and expire in 30 minutes;
  a failed refresh signs the session out everywhere at once.
- **Responsive sign-in.** Two panels on desktop (institutional message + form); a
  single centred column below `lg`, with the brand collapsed to the wordmark and
  the "audit, line by line" promise.

---

## AI providers

The provider abstraction lives in `backend/app/ai/`. Every provider implements the
same two operations — transcribe a page, and evaluate an answer — and returns the
same typed result, so the rest of the system is provider-agnostic.

| Provider | Notes |
| --- | --- |
| `mock` | **Test suite only.** No network, no cost, deterministic; refused outside `ENVIRONMENT=test`. |
| `gemini` | Google Gemini vision models |
| `openai` | OpenAI chat/vision models |
| `anthropic` | Claude models |
| `local` | Any OpenAI-compatible endpoint via `AI_BASE_URL` (e.g. Ollama, vLLM) |
| `openclaw` | **Demo-only** OpenClaw Gateway on loopback/tailnet; routes to an OpenCode Go model |

Prompts are versioned modules under `backend/app/prompts/` — `handwriting_v3` for
OCR plus one per answer type (`theory_v2`, `numerical_v2`, `programming_v2`,
`diagram_v2`), with a shared engine version. Every evaluation row records the
**provider, OCR model, evaluation model, prompt version and engine version** that
produced it, and the UI shows that provenance, so a mark can always be traced
back to exactly how it was produced.

Switching provider is configuration only:

```bash
AI_PROVIDER=local           # any OpenAI-compatible local server
AI_BASE_URL=http://localhost:11434/v1
AI_MODEL=<served-model-name>
```

---

## Local/offline inference with Ollama (development, tests, demos)

For development, tests and offline demos, CheckR can run on **local Ollama inference** (`AI_PROVIDER=ollama`) using a dual-model architecture designed to fit in the 8 GB unified memory of an Apple Silicon M1. Production pilots use the university's frontier APIs; see the deployment runbook:

1. **OCR / Vision Model (`qwen3-vl:2b-instruct-q4_K_M`)**: Reads scanned handwritten student answer sheets, detects question numbers and bounding regions, transcribes handwriting faithfully without guessing or completing text, and flags illegible segments.
2. **Answer Evaluation Model (`qwen2.5:1.5b`)**: Compares extracted answers against the exam's marking scheme and individual criteria, produces suggested partial marks, quotes verbatim evidence from the student's text, lists missing elements, explains reasoning, and flags ambiguous answers for human review.

### Prerequisites & Model Download

If Ollama is not installed:
```bash
# macOS
brew install ollama
# Or download directly from https://ollama.com
```

Start the Ollama daemon:
```bash
ollama serve &
```

Check existing models:
```bash
ollama list
```

If the required models are not yet installed on your machine, download them:
```bash
ollama pull qwen3-vl:2b-instruct-q4_K_M
ollama pull qwen2.5:1.5b
```
*(If already installed, Ollama uses the local copy without re-downloading).*

### Hardware Discipline & 8 GB M1 Optimization

To prevent out-of-memory errors on 8 GB unified memory:
- **Sequential Execution**: Models are never loaded simultaneously. `qwen3-vl` runs first for page transcription; once OCR for the submission completes, it is unloaded (`keep_alive: 0`). `qwen2.5` then loads to grade the answers against the rubric, and is unloaded once evaluation completes (`OLLAMA_UNLOAD_AFTER_STAGE=true`).
- **Cross-Process Advisory Locking**: A PostgreSQL session-level advisory lock coordinates inference jobs so that worker processes and API health probes never run concurrent inference or trigger simultaneous model loads.
- **Bounded Context**: Context length is set to `OLLAMA_NUM_CTX=16384`, enough for multi-page OCR/evaluation requests while keeping the KV cache bounded.

### Starting CheckR

With Ollama running locally:
```bash
# Docker Compose (backend and worker reach host Ollama via host.docker.internal):
docker compose up -d

# Or native development:
# Backend:
cd backend && source .venv/bin/activate
uvicorn app.main:app --port 8000 --reload

# Worker:
python -m app.workers.worker

# Frontend:
cd frontend && npm run dev
```

### Verifying Model Availability

- **Via CLI / API**:
  ```bash
  curl -s http://localhost:11434/api/tags
  curl -s http://localhost:8000/api/settings | jq .ai
  ```
- **Via CheckR UI**:
  Navigate to **Settings** (`/settings`). The "Evaluation engine" panel displays:
  - Runtime provider: `Ollama Local AI`
  - Current status: `Connected`, `Ready`, `Model loading`, `Processing`, etc.
  - OCR Model: `Qwen3-VL 2B` (`qwen3-vl:2b-instruct-q4_K_M`)
  - Evaluation Model: `Qwen2.5 1.5B` (`qwen2.5:1.5b`)
  - Click **Check models** to trigger a real live inference probe across both models.

### Troubleshooting

- **Ollama unreachable (`unavailable`)**: Ensure `ollama serve` is running and accessible at `http://localhost:11434` (or `http://host.docker.internal:11434` inside Docker containers).
- **Model not installed (`model_not_installed`)**: Run `ollama list` to verify exact model tags. If missing, pull via `ollama pull <model_name>`.
- **Model loading timeout**: On cold boot, small models take 5–15 seconds to load weights into unified memory. The Settings probe uses a 90-second timeout to accommodate initial cold-load.
- **Inference busy (`processing`)**: CheckR serializes inference jobs so only one job runs at a time. The status will return to `Ready` automatically when the active evaluation job finishes.

---

## Google Gemini / Gemma 4 26B A4B (test pages only)

`AI_PROVIDER=gemini` uses the Google Gemini API with `GEMINI_API_KEY`. The
verified model ID is exactly **`gemma-4-26b-a4b-it`** (Gemma 4 26B A4B IT: 26B
total parameters, ~4B active per token). Do not shorten it to `gemma-4-26b`.

> **Data-policy warning.** This integration is for synthetic or fully
> anonymised test pages only. The Gemini API free tier may use submitted
> content to improve Google products. Never send real student scripts,
> handwriting, names, roll numbers or identifiable exam data.

Configuration:

```bash
AI_PROVIDER=gemini
GEMINI_API_KEY=<key from Google AI Studio>
GEMINI_MODEL=gemma-4-26b-a4b-it
GEMINI_BASE_URL=https://generativelanguage.googleapis.com
GEMINI_TIMEOUT_SECONDS=120
GEMINI_MAX_RETRIES=4
GEMINI_MAX_CONCURRENCY=1
GEMINI_THINKING_LEVEL=minimal
# Optional independent stage models (empty -> GEMINI_MODEL)
GEMINI_OCR_MODEL=
GEMINI_EVALUATION_MODEL=
# Empty -> GEMINI_THINKING_LEVEL; "high" is selectable for evaluation
GEMINI_EVALUATION_THINKING_LEVEL=
```

The key is sent only in the server-side `x-goog-api-key` header (never a URL
query parameter, never to the frontend). Pages are sent as one JPEG per
request, downscaled to a 1600 px long edge and quality 85; stored originals are
never modified.

Live smoke test (synthetic image only):

```bash
cd backend
RUN_LIVE_GEMINI=1 PYTHONPATH=. pytest tests/test_gemini_integration.py -q -s
```

Unit tests use mocked HTTP and run in the normal suite:

```bash
PYTHONPATH=. pytest tests/test_gemini_provider.py -q
```

---

## Demo-only OpenClaw provider

`AI_PROVIDER=openclaw` routes OCR, answer evaluation and rubric extraction
through an [OpenClaw](https://openclaw.ai) Gateway's OpenAI-compatible
`/v1/chat/completions` endpoint. This is a **demo integration only**.

> **Security caveat.** The Gateway bearer token is an *operator-level*
> credential, not a narrow per-user scope, and each request runs as a full
> OpenClaw agent run. Keep the Gateway on loopback/tailnet (never public),
> keep the token server-side, rotate it after the demo, and remove the
> provider before real exam use.

Configuration (`OPENCLAW_API_KEY` is never sent to the frontend and is not
committed):

```bash
AI_PROVIDER=openclaw
OPENCLAW_BASE_URL=http://127.0.0.1:18789/v1   # or the tailnet address
OPENCLAW_API_KEY=<Gateway bearer token>
OPENCLAW_AGENT=checkr-worker
OPENCLAW_OCR_MODEL=opencode-go/gpt-6-luna
OPENCLAW_EVALUATION_MODEL=opencode-go/gpt-6-luna
OPENCLAW_EXTRACTION_MODEL=opencode-go/gpt-6-luna
OPENCLAW_TIMEOUT_SECONDS=300
OPENCLAW_DEMO_ONLY=true
```

The OpenAI `model` field is the agent target (`openclaw/checkr-worker`); the
backend model is selected per stage with the `x-openclaw-model` header. The
dedicated agent should have a minimal tool profile and an `AGENTS.md` that
forbids tools for untrusted document text. `ENVIRONMENT=production` refuses
`AI_PROVIDER=openclaw` unless `OPENCLAW_DEMO_ONLY=true` is explicitly set.

Smoke test (synthetic data only):

```bash
python scripts/checkr_openclaw_smoke.py
```

Rollback: set `AI_PROVIDER=ollama` (or another provider), recreate the backend
and worker, and revoke/rotate the Gateway token.

---

## Test-only mock provider

`AI_PROVIDER=mock` is available to the unit-test suite only (`ENVIRONMENT=test`);
selecting it in any other environment raises a configuration error and no
submission ever falls back to fabricated results. It is not a user-facing mode and
has no UI badge.

---

## API reference

All routes are under `/api`. Authentication is a bearer JWT.

**System**

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/health` | Liveness plus database, storage and AI status and config warnings |
| `GET` | `/settings` | Effective runtime configuration (secrets redacted) |
| `GET` | `/audit-logs` | Immutable audit trail |

**Rubric extraction**

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/exams/{id}/extractions` | Start extraction from the official question paper/answer key |
| `GET` | `/exams/{id}/extractions` | Extraction history |
| `GET` | `/exams/{id}/extractions/{extraction_id}` | Status, draft, warnings and validation |
| `PATCH` | `/exams/{id}/extractions/{extraction_id}` | Edit the staged draft |
| `POST` | `/exams/{id}/extractions/{extraction_id}/apply` | Apply the draft and leave the rubric unlocked |
| `POST` | `/exams/{id}/extractions/{extraction_id}/discard` | Discard the draft |
| `GET` | `/exams/{id}/rubric-replacement-preflight` | Explain attached-script blockers before apply |
| `POST` | `/exams/{id}/extractions/{extraction_id}/apply-to-new-exam` | Clone the draft into a clean draft exam with linked papers |
| `DELETE` | `/batches/{batch_id}` | Audited deletion of a disposable test batch (typed confirmation) |

**Auth**

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/auth/environment` | Public sign-in policy: registration availability only |
| `POST` | `/auth/register` | Create an account — **403** unless `SELF_REGISTRATION_ENABLED` |
| `POST` | `/auth/login` | Obtain access + refresh tokens |
| `POST` | `/auth/refresh` | Exchange a refresh token |
| `POST` | `/auth/logout` | Revoke a refresh token |
| `GET` | `/auth/me` | Current user |
| `PATCH` | `/auth/me` | Update profile |
| `POST` | `/auth/password` | Change password |

**Exams & questions**

| Method | Path | Description |
| --- | --- | --- |
| `GET`/`POST` | `/exams` | List / create |
| `GET`/`PATCH`/`DELETE` | `/exams/{exam_id}` | Read / update / delete |
| `GET` | `/exams/{exam_id}/stats` | Queue and review statistics |
| `GET`/`POST` | `/exams/{exam_id}/questions` | List / add questions |
| `PATCH`/`DELETE` | `/questions/{question_id}` | Update / delete a question |
| `GET` | `/exam-limits` | Upload/page limits for the client |

**Submissions & pages**

| Method | Path | Description |
| --- | --- | --- |
| `POST` | `/exams/{exam_id}/submissions` | Upload one or more booklets (multipart) |
| `GET` | `/submissions` | List, filterable by `exam_id`, `status`, `search` |
| `GET` | `/submissions/{id}` | Detail including pages |
| `GET` | `/submissions/{id}/status` | Lightweight polling target |
| `PATCH`/`DELETE` | `/submissions/{id}` | Update metadata / delete |
| `GET` | `/submissions/{id}/pages` | Page list |
| `GET` | `/pages/{page_id}/image?variant=` | Authenticated page image (`original`\|`processed`\|`thumbnail`) |
| `POST` | `/pages/{page_id}/retry` | Retry a failed page |
| `POST` | `/submissions/{id}/process` | (Re)run the pipeline |
| `GET` | `/submissions/{id}/jobs` | Job history for the submission |

**Answers, review & results**

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/submissions/{id}/answers` | Detected answers, each with `page_numbers` for the roster |
| `GET` | `/answers/{id}` | Full detail: page mapping (`pages`), regions, question, marking scheme, evaluation, reviews |
| `GET` | `/answers/{id}/evaluation` | Current evaluation |
| `GET` | `/answers/{id}/evaluations` | Evaluation history (superseded runs retained) |
| `POST` | `/answers/{id}/evaluate` | Queue a re-evaluation |
| `PUT` | `/answers/{id}/review` | `accepted` \| `overridden` \| `flagged` |
| `GET` | `/answers/{id}/reviews` | Review history |
| `GET` | `/submissions/{id}/result` | Result for a submission |
| `POST` | `/submissions/{id}/finalize` | Finalise (requires all answers reviewed) |
| `POST` | `/submissions/{id}/reopen` | Reopen a finalised sheet |
| `GET` | `/submissions/{id}/progress` | Answer counts by status |
| `GET` | `/exams/{exam_id}/results` | Exam overview rows for CSV export |

Interactive docs are available at **http://localhost:8000/docs** while the backend
is running.

---

## Frontend

React 18 + TypeScript + Vite + Tailwind, with `@tanstack/react-query` for server
state and `react-router-dom` for routing.

| Route | Screen |
| --- | --- |
| `/` | Dashboard — queue counters, recent activity |
| `/exams`, `/exams/:id` | Examinations and question/marking-scheme authoring |
| `/answer-sheets` | All candidate scripts with processing state |
| `/evaluation`, `/submissions/:id/evaluate` | Evaluation queue and the three-panel workspace |
| `/submissions/:id` | Submission status and pages |
| `/results`, `/results/:examId` | Results and per-exam aggregates with CSV export |
| `/settings` | Runtime config, account, audit trail |

**Keyboard shortcuts in the workspace:** `N` next answer, `P` previous, `A` accept,
`E` override (focuses the mark field), `F` flag, `+`/`-` zoom. `N`/`P` re-select the
answer *and* re-synchronise the manuscript viewer with it.

**Question-bound manuscript viewer.** Selecting a question drives the viewer to the
page that answer was actually detected on, highlights the detected regions, and
updates the answer-scoped page counter (e.g. `Q3 · Pages 5–6`, `Current answer page:
1 / 2`). Multi-page answers page only through their own pages; single-page and
unmapped answers fall back to whole-document navigation. Page navigation never
changes the selected question, the last page viewed per answer is restored when you
return to it, and an unconfirmed mapping is labelled "uncertain" rather than
guessed. The rules live in `src/lib/answerNavigation.ts` (unit-tested) — the
component only wires them up.

Page scans sit behind an authorised endpoint, so `<img src>` cannot be used
directly. The `AuthImage` component fetches the bytes with the bearer token and
serves them from a short-lived object URL. `npm run build` is TypeScript-strict
(`tsc -b && vite build`) and passes cleanly.

**Sign-in.** Two panels on desktop, one centred column below `lg`. The screen asks
`GET /api/auth/environment` what to render, so the registration link is policy
from the server, not a constant in the bundle — there is no password anywhere in
`frontend/src`. The decision logic lives in `src/lib/authOptions.ts` (unit-tested)
and fails closed until the server has answered.

---

## Tests & linting

```bash
cd backend
.venv/bin/python -m pytest -q          # 282 passed, 4 skipped (real-model tests are opt-in)
.venv/bin/ruff check app tests         # lint (also run in CI)

cd ../frontend
npm test                               # 78 tests — vitest
```

`backend/tests/test_ollama_integration.py` runs the *real* dual-model pipeline
(Qwen3-VL OCR → Qwen2.5 evaluation) against the local Ollama server and is
skipped automatically when Ollama or either model is unavailable. Force-skip it
with `CHECKR_SKIP_OLLAMA_TESTS=1`.

The suite covers auth and ownership, the upload/processing pipeline, OCR and
evaluation validation, segmentation, the answer → manuscript-page mapping (at the
API boundary and in the pure mapping module), review semantics (AI score preserved
on override), finalisation rules and result aggregation. Tests run against SQLite via
`aiosqlite`, so no database service is required. The frontend tests model the
workspace's viewer (question selection, multi-page answers, `N`/`P`, manual page
navigation, uncertain mappings, returning to a question) and the sign-in policy
(registration hidden when closed, registration policy, fail-closed while the environment loads).

Registration policy is pinned by tests rather than convention:
`backend/tests/test_auth_environment.py` asserts that registration is refused while
disabled and that the public environment payload contains no demo credentials.

---

## Production notes

- **Set `JWT_SECRET`** to a long random value; the app warns when it is weak or
  default. Generate one with
  `python -c "import secrets; print(secrets.token_urlsafe(48))"`.
- **Set `ENVIRONMENT=production`** — this disables the interactive API docs
  (`/docs`) and enables the production configuration checks that run at startup.
- **Use S3-compatible storage** for answer-sheet artefacts:
  `STORAGE_PROVIDER=s3` plus `S3_BUCKET`, `S3_REGION` and credentials. The storage
  interface is already provider-independent, so no application code changes.
- **Run the worker as a separate process/container** and scale it horizontally —
  job claiming is safe under concurrency.
- **Frontend**: `npm run build` emits a static bundle in `frontend/dist/` to serve
  from any static host or CDN. The frontend `Dockerfile` intentionally runs the dev
  server, because `docker-compose.yml` is a development stack.
- **Rate limits** are applied to authentication, upload and evaluation endpoints.
- **Accounts are provisioned, not self-served.** Keep `SELF_REGISTRATION_ENABLED`
  at its default (`false`) and create operator accounts from the host (the
  bootstrap script, a management command, or your institution's directory sync).
- **Secrets**: nothing secret is committed; `.env` is gitignored and only
  `.env.example` ships.
