# CheckR — University-Hosted Target Architecture (ADR)

Status: accepted for implementation by the lead, 2026-12-09.
Baseline: `d57d4eb` (clean). Verified: backend 208 passed / 2 skipped with
`PYTHONPATH=. pytest -q`; Alembic head `c9f1d2a74b08`; frontend 41/41,
`npm run build` and `tsc --noEmit` clean. Repo-root `ruff check .` reports 11
style errors in the two existing Alembic migration files; `ruff check app
tests` is clean.

This ADR evolves the existing modular monolith. It does not rewrite it. The
existing `Exam`, `Submission`, `SubmissionPage`, `Answer`, `OCRResult`,
`Evaluation`, `EvaluationCriterion`, `TeacherReview` and `AuditLog` tables
remain the processing and evidence core. New concepts wrap them.

## 1. Product invariants

- AI proposes; the examiner decides. `answers.ai_score` and
  `answers.teacher_score` are separate. Reviews never mutate AI scores.
- Results are computed from teacher scores only. AI totals remain visible for
  audit but never become a published result.
- Every awarded criterion must carry evidence that is an exact substring of the
  stored transcript. If it does not, the award is zeroed and flagged; only a
  teacher override can award marks without AI evidence.
- Originals are stored byte-for-byte and never overwritten.
- Publication is explicit, audited and separate from review completion.
- All new access is server-side scoped by institution and exam assignment.

## 2. Roles and migration

New `UserRole` values: `platform_operator`, `institution_admin`, `exam_cell`,
`uploader`, `teacher`, `chief_examiner`, `auditor`, `student`.

Legacy values remain accepted for existing rows and tests:
`admin` (treated as institution administrator plus legacy exam owner),
`evaluator` (treated as teacher), and `teacher`/`student`.

`users.institution_id` is nullable for legacy rows. `memberships` records the
authoritative institution/role link. New users get a membership; legacy users
are backfilled lazily by the service layer when they create an exam.

### RBAC matrix (exam content)

| Action | platform_operator | institution_admin | exam_cell | uploader | teacher | chief_examiner | auditor | student |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Create/lock exam & rubric | no | no (admin only) | yes (own institution) | no | no | no | no | no |
| Upload QP/answer key | no | no | yes | no | no | no | no | no |
| Create batch / upload scripts | no | no | yes | yes (assigned exam) | no | no | no | no |
| See marks / AI evaluation | no | no | yes | **no** | assigned only | assigned only | read-only, no marks by default | own published only |
| Review script | no | no | no | no | assigned only | moderation | no | no |
| Publish / reopen | no | no | yes | no | no | yes (sign-off) | no | no |
| Audit/retention export | no | yes | no | no | no | no | yes | no |

`platform_operator` never receives exam content. `auditor` is read-only and
receives audit/retention metadata, not answer text by default.

## 3. Additive data model

All columns are nullable or server-defaulted. No existing column is dropped or
retyped. One additive Alembic revision follows `c9f1d2a74b08`.

New tables:

- `institutions(id, name, slug, retention_days, created_at)`
- `memberships(id, institution_id, user_id, role, is_active, created_at,
  unique(institution_id, user_id))`
- `exam_assignments(id, exam_id, user_id, role, assigned_by_id, created_at,
  unique(exam_id, user_id, role))`
- `exam_sessions(id, exam_id, label, semester, exam_date, max_marks,
  created_at)` — scheduling envelope; the existing exam keeps its own fields.
- `rubric_versions(id, exam_id, version, status, snapshot, checksum,
  created_by_id, locked_by_id, locked_at, created_at,
  unique(exam_id, version))`
- `exam_batches(id, institution_id, exam_id, name, status, created_by_id,
  submitted_at, completed_at, error_message, created_at, updated_at)`
- `batch_scripts(id, batch_id, submission_id, student_name, student_roll,
  page_count, missing_pages, sort_order, status, assigned_teacher_id,
  error_message, created_at, updated_at, unique(batch_id, student_roll))`
- `batch_jobs(id, batch_id, script_id, stage, status, idempotency_key,
  processing_job_id, error_message, created_at, unique(idempotency_key))`
- `processing_events(id, batch_id, script_id, stage, from_status, to_status,
  detail, actor_id, created_at)`
- `provider_usage(id, institution_id, exam_id, batch_id, script_id, page_id,
  answer_id, stage, provider, model, prompt_version, input_tokens,
  output_tokens, latency_ms, estimated_cost_usd, output_hash, status,
  created_at)` — the per-call ModelRun ledger.
- `api_budgets(id, institution_id, scope, exam_id, period, limit_usd,
  spent_usd, alert_ratio, paused, created_at, updated_at)`
- `exceptions(id, batch_id, script_id, stage, code, message, severity, status,
  resolved_by_id, resolved_at, resolution_note, created_at)`
- `teacher_submissions(id, script_id, submission_id, teacher_id, status,
  submitted_at, total_score, created_at, unique(submission_id, teacher_id))`
- `result_publications(id, exam_id, institution_id, status, version,
  snapshot, published_by_id, published_at, reopened_by_id, reopened_at,
  reopen_reason, created_at)`
- `revaluation_requests(id, publication_id, exam_id, student_user_id,
  student_roll, reason, status, created_at, resolved_at)`

Additive columns on existing tables:

- `users`: `institution_id`, `student_roll`, `last_role_change_at`
- `exams`: `institution_id`, `semester`, `rubric_status`, `rubric_version`,
  `locked_at`, `locked_by_id`, `published_at`, `processing_policy`,
  `ai_enabled`, `blind_first_default`, `question_paper_storage_key`,
  `question_paper_filename`, `answer_key_storage_key`, `answer_key_filename`
- `submissions`: `batch_script_id` (nullable, unique), `review_state`
- `answers`: no new score columns; existing separation is preserved
- `processing_jobs`: `batch_id`, `batch_script_id`
- `audit_logs`: `institution_id`, `request_id`

Indexes: batch status/created, script batch/status, assignment user/exam,
publication exam/status, provider usage exam/batch/created, audit
institution/entity/created.

`answers.ai_score` is never written by a review. `evaluations` remain
immutable; a re-run marks the prior row `superseded` and inserts a new row.

## 4. Batch state machine

`draft -> submitted -> ingesting -> ocr_running -> ocr_complete -> segmenting
-> evaluation_running -> evaluation_complete -> ready_for_review ->
teacher_review -> review_complete -> results_ready -> published`.

Rules:

- Only forward transitions are accepted; same-state transitions are idempotent.
- The worker advances a script; the batch is derived from its scripts.
- A failed script moves to `exception` and does not block other scripts. The
  batch reaches `ready_for_review` when every script is either review-ready or
  in the exception queue.
- `published` is only reachable through the publication service.
- Every transition writes a `processing_events` row with actor (system/user)
  and detail. Re-running a stage is idempotent: OCR reuses the same
  prompt/model row; evaluation supersedes rather than mutates.
- Retry does not double-charge: a `batch_jobs.idempotency_key` is unique and a
  provider call is recorded once per successful attempt.

## 5. API contracts (frozen for this iteration)

All routes are under `/api`.

Auth/admin:
- `GET /auth/me` — includes `institution_id`, `student_roll`.
- `GET /admin/users`, `POST /admin/users`, `PATCH /admin/users/{id}` —
  institution_admin only. Role changes audited.
- `POST /exams/{id}/assignments`, `GET /exams/{id}/assignments`,
  `DELETE /exams/{id}/assignments/{assignment_id}` — exam_cell.

Exam setup:
- `POST /exams` — accepts `semester`, `processing_policy`,
  `blind_first_default`; requires at least one question and criteria when
  `status=active`.
- `POST /exams/{id}/papers?kind=question_paper|answer_key` — multipart;
  originals preserved; exam_cell.
- `GET /exams/{id}/papers` — metadata; `GET /exams/{id}/papers/{kind}` —
  authenticated stream (short-lived signed URL in S3 deployments).
- `POST /exams/{id}/rubric/lock` — validates questions, criteria and marks;
  writes an immutable `rubric_versions` snapshot; 400 if invalid.
- `GET /exams/{id}/rubric/versions` — history.
- `POST /exams/{id}/rubric/new-version` — creates a new draft version; 409
  while an active batch exists.
- Question/criteria mutations return 409 while the rubric is locked.

Batches:
- `POST /exams/{id}/batches`, `GET /exams/{id}/batches`,
  `GET /batches/{id}` — create/read; exam must be locked.
- `POST /batches/{id}/scripts` — multipart `files[]` plus manifest JSON
  (`filename`, `student_name`, `student_roll`, `page_count`, `missing_pages`).
- `PATCH /batches/{id}/scripts/{script_id}` — mapping/page fixes while draft.
- `POST /batches/{id}/submit` — rejects missing student, zero pages,
  duplicates, unlocked exam and invalid files; enqueues processing.
- `GET /batches/{id}/progress` — polling progress + exceptions.
- `POST /batches/{id}/scripts/{script_id}/retry`,
  `POST /batches/{id}/exceptions/{exception_id}/resolve`.

Review/results:
- `GET /reviews/queue` — only assigned, ready scripts.
- `PUT /answers/{id}/review` — existing contract, now assignment-checked.
  Override requires a reason in the batch flow. AI score untouched.
- `POST /submissions/{id}/review/submit` — all answers must have a teacher
  decision; creates/updates a `teacher_submissions` row.
- `POST /exams/{id}/publish` — exam_cell/chief_examiner; all scripts complete;
  writes a publication snapshot and audit. AI scores never enter the snapshot
  as final marks.
- `POST /exams/{id}/publication/reopen` — reason required; audited.
- `GET /exams/{id}/publication`, `GET /exams/{id}/results` — staff-scoped.
- `GET /my/results`, `GET /my/results/{exam_id}` — student’s own published
  result only; no scripts, rubric or AI reasoning.
- `POST /my/results/{exam_id}/revaluation` — only inside the open window.

Providers/admin:
- `GET /system/providers` — platform_operator; configured OCR/evaluation
  provider, model, kill switches, budget status. No exam content.
- `GET /system/usage` — platform_operator/institution_admin aggregate usage.

## 6. Provider and cost policy

- Model IDs live in settings/registry (`AI_OCR_PROVIDER`, `AI_OCR_MODEL`,
  `AI_EVALUATION_PROVIDER`, `AI_EVALUATION_MODEL`). No model ID is hardcoded in
  a route or service.
- `processing_policy` per exam: `local_only`, `hybrid_ocr_local`,
  `hybrid_escalation`, `cloud_full`. `local_only` refuses cloud providers.
- `mock` remains test-only and is refused outside `ENVIRONMENT=test`.
- Every provider call writes a `provider_usage` row. Token counts are
  estimates when the provider does not return usage, marked as such in
  detail; cost is computed from a configurable price table.
- `api_budgets` supports exam, batch and monthly scopes. Before a call, the
  router checks the cap; at/over cap the call is refused and the script goes to
  the exception queue. A kill switch (env provider list or `exams.ai_enabled`)
  refuses new calls immediately.
- Real-provider smoke tests are opt-in, use a dedicated test exam and never run
  in normal CI. CI uses the deterministic fake provider.

## 7. Slices and file ownership

1. **Contracts + schema** (lead): enums, models, migration, permissions,
   schemas, ADR. Acceptance: migration upgrade/downgrade on SQLite/Postgres,
   imports clean, baseline suite still green.
2. **Exam setup + rubric lock** (lead): paper upload, lock/new-version,
   assignment endpoints, admin user provisioning. Acceptance: lock validation,
   locked-edit 409, version history, RBAC.
3. **Batch intake + orchestrator** (lead): batch/script services, intake
   validation, progress/exceptions, worker hooks, retry idempotency.
4. **Teacher review + publication** (lead): assignment scoping, review submit,
   teacher-only totals, publication snapshot, student endpoint, reopen.
5. **Provider/cost hardening** (AI engineer): registry/router usage ledger,
   budget checks, evidence-substring validation, fake guard tests.
6. **Frontend** (frontend engineer): role-aware shell, exam lock/paper UI,
   batch console, review queue, publication/student result views. UI hides
   actions but server remains authoritative.
7. **QA, security review, independent review** (separate agents): negative
   RBAC, tenant isolation, idempotency, publication, cost cap, E2E API path;
   report findings; lead fixes.

## 8. Non-goals / deferred

- No rewrite of the OCR/segmentation/evaluation pipeline; it is extended with
  batch hooks and usage accounting.
- No browser Playwright suite is added unless the browser runtime is available;
  the end-to-end path is covered by an API-level integration test and the
  missing browser test is reported honestly.
- Local Ollama remains a development/offline provider. Production defaults to
  configured frontier APIs.
- Advanced moderation sampling, retention automation and DPA paperwork are
  operational deliverables, not code in this iteration.
