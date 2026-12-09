# CheckR Deployment Runbook — University-Hosted Pilot

Status: prepared for a departmental pilot. The code and migration were verified
locally; the Docker pilot stack has not been booted in this environment because
the Docker daemon is unavailable. Anything not observed is called out.

## 1. Verified baseline

- Repository: `https://github.com/Arunrxj-v/checkR`, branch `master`.
- Baseline commit: `d57d4eb` (clean clone).
- Migration head: `b7c1e9a4d2f0` (adds rubric-extraction staging and source
  references). Previous head: `f4b7c2d91e60` (tenancy, rubric versions,
  batches, assignments, publication and usage ledgers); before that
  `c9f1d2a74b08`.
- Backend tests: `224 passed, 2 skipped` with
  `PYTHONPATH=. pytest -q` (the two skips are opt-in Ollama/real-provider
  integration tests).
- Ruff: `ruff check app tests` clean. Repo-root `ruff check .` still reports
  style errors in the two pre-existing Alembic migration files; use
  `ruff check app tests` for the application gate.
- Frontend: see `docs/implementation-report.md` for the final counts.
- PostgreSQL 16.15: upgrade → downgrade → upgrade verified on a disposable
  database. SQLite upgrade/downgrade also verified (FK DDL is skipped on
  SQLite; the test suite uses `create_all`).

## 2. Pilot topology

```
Internet
  -> nginx (TLS, static SPA, /api reverse proxy)
      -> FastAPI (backend, 2 workers)
      -> worker (1..N processes)
      -> PostgreSQL 16 (private network only)
      -> MinIO / S3-compatible object store (private network only)
      -> optional Redis (wake-up only; correctness does not depend on it)
Outbound HTTPS allowlist -> provider APIs (OCR + evaluation)
```

Recommended departmental pilot: 16 vCPU, 32–64 GB RAM, 1 TB SSD, no GPU.
The worker is CPU/network-bound when the providers are remote; local Ollama is
for development/offline demos only.

## 3. Required production environment

Copy `.env.example` to a root-only file (for example
`/etc/checkr/checkr.env`, `chmod 600`, owned by the service account). Never
commit it, never mount it into the frontend container, never print it in logs.

Minimum:

```
ENVIRONMENT=production
DEBUG=false
JWT_SECRET=<48+ random bytes>
DATABASE_URL=postgresql+asyncpg://checkr:<secret>@postgres:5432/checkr
DATABASE_URL_SYNC=postgresql+psycopg://checkr:<secret>@postgres:5432/checkr
STORAGE_PROVIDER=s3
S3_BUCKET=checkr-originals
S3_ENDPOINT_URL=https://minio.internal
S3_ACCESS_KEY_ID=...
S3_SECRET_ACCESS_KEY=...
SELF_REGISTRATION_ENABLED=false
# No demo seed exists. Provision accounts with scripts/bootstrap_accounts.py
FRONTEND_ORIGIN=https://checkr.university.edu
BACKEND_ORIGIN=https://checkr.university.edu
```

Provider routing (per capability; leave blank to use `AI_PROVIDER`):

```
AI_OCR_PROVIDER=gemini
AI_OCR_MODEL=<benchmarked OCR model id>
AI_EVALUATION_PROVIDER=anthropic
AI_EVALUATION_MODEL=<benchmarked evaluation model id>
AI_API_KEY=<injected from the university secret manager>
AI_PROVIDER_KILL_SWITCH=
AI_MONTHLY_BUDGET_USD=...
AI_EXAM_BUDGET_USD=...
AI_BATCH_BUDGET_USD=...
AI_INPUT_COST_PER_MILLION_USD=...
AI_OUTPUT_COST_PER_MILLION_USD=...
```

Model IDs are configuration, not source code. Benchmark the shortlist on the
institution's own scripts before setting production IDs. A real-provider smoke
test must use a dedicated, non-live test exam and an explicit opt-in flag; it
must never run in normal CI.

## 4. API key handling

1. Store keys in the university secret manager (Vault, AWS Secrets Manager,
   Azure Key Vault, or an equivalent). Inject them at process start.
2. If a root-only env file is unavoidable: `install -m 600 -o checkr -g checkr`.
3. Keys are server-side only. They are not in the SPA bundle, not returned by
   `/api/settings`, not written to `audit_logs`, and not included in error
   responses.
4. Rotate keys on a schedule and immediately after any suspected exposure.
   Restart the backend and worker after rotation.
5. Configure zero-retention / no-training settings with each provider where
   offered. Do not send real scripts until the provider contract/DPA is signed.

## 5. Network policy

- Public: nginx 443 only.
- Private: PostgreSQL 5432, object store 9000/9001, Redis 6379. Never publish
  these ports to the internet.
- Outbound HTTPS allowlist to the exact provider API hostnames, plus the
  package/OS update mirrors during maintenance. Deny all other egress.
- The backend and worker need no inbound ports except through nginx.
- Short-lived file access: existing local storage is streamed through the
  authenticated API. For S3, use short-lived presigned URLs (the current
  implementation streams through the API; presigning is a documented next
  step).

## 6. First boot

```bash
# 1. Create secrets and the database.
install -d -m 700 /etc/checkr
$EDITOR /etc/checkr/checkr.env
chmod 600 /etc/checkr/checkr.env

# 2. Build and start the private services.
docker compose -f docker-compose.pilot.yml up -d postgres minio redis
docker compose -f docker-compose.pilot.yml run --rm migrate
docker compose -f docker-compose.pilot.yml up -d backend worker frontend nginx

# 3. Verify.
curl -fsS https://checkr.university.edu/api/health
docker compose -f docker-compose.pilot.yml logs --tail=100 backend worker
```

Create the first institution administrator with the one-off bootstrap command
(after migrations; the password comes from an environment variable or prompt,
never a shell history argument):

```bash
docker compose -f docker-compose.pilot.yml run --rm backend \
  python -m app.db.bootstrap \
  --email controller@university.edu \
  --full-name "Controller of Examinations" \
  --institution "University of Example" \
  --slug university-of-example
```

Self-registration is off; accounts are provisioned by an administrator with an
explicit membership. In production, unprovisioned legacy accounts are denied
exam content and permissions; provision memberships for all real users.

## 7. Upgrade

```bash
# Always back up first.
pg_dump -Fc checkr > /backups/checkr-$(date +%F-%H%M).dump
# Snapshot/version the object store bucket as well.

docker compose -f docker-compose.pilot.yml run --rm migrate   # alembic upgrade head
docker compose -f docker-compose.pilot.yml up -d --no-deps backend worker frontend
curl -fsS https://checkr.university.edu/api/health
```

The revision is additive. It does not drop or retype existing columns.

## 8. Rollback

Prefer a forward fix. If a rollback is unavoidable and no new data must be
kept:

```bash
docker compose -f docker-compose.pilot.yml run --rm migrate \
  alembic downgrade c9f1d2a74b08
```

This removes the new tables and nullable columns. It destroys batches,
publications and usage rows; take a dump first. If new data must be retained,
restore the pre-upgrade dump instead of running the downgrade.

## 9. Backups and restore

- PostgreSQL: nightly `pg_dump -Fc`, retain 30 days, encrypt at rest, store
  off-host. Test a restore monthly.
- Object store: versioning + lifecycle policy. Originals are content-addressed
  and never overwritten; retain them for the institution's examination
  retention period.
- Restore drill:
  ```bash
  createdb checkr_restore
  pg_restore -d checkr_restore /backups/checkr-YYYY-MM-DD.dump
  # point a staging backend at checkr_restore, run /api/health and a read-only
  # exam/review smoke test, then destroy the restored copy.
  ```
- Audit logs are append-only in the application. Database-level permissions
  should deny UPDATE/DELETE on `audit_logs` to the application role if the
  deployment can support it.

## 10. Health and failure drills

- `GET /api/health` reports database, storage and AI status honestly.
- Kill a worker mid-job: the job is requeued after the stale-running cutoff;
  per-script state and `processing_events` show where it stopped.
- Provider outage: the script moves to the exception queue; siblings continue.
  Resume with the retry action after the provider recovers.
- Cap reached: no further calls are made; the script goes to exceptions.
  Raise the cap or pause/resume AI per exam after review.
- Redis down: processing continues on polling; only wake-up latency changes.
