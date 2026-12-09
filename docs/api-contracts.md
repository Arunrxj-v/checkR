# CheckR API Contracts (current implementation)

Base prefix: `/api`. Authentication: `Authorization: Bearer <access token>`.
Errors are `{"detail": "..."}` (FastAPI validation errors use the standard
array shape). Out-of-scope reads return `404`; authenticated-but-forbidden
actions return `403`. Role checks are server-side.

## Auth and provisioning

| Method | Path | Who | Notes |
| --- | --- | --- | --- |
| POST | `/auth/login` | public | email + password → access/refresh tokens |
| POST | `/auth/refresh` | public | rotates refresh token |
| POST | `/auth/logout` | public | revokes refresh token |
| GET | `/auth/me` | authenticated | includes role, institution_id, student_roll |
| GET | `/admin/users` | institution_admin / legacy admin | institution-scoped |
| POST | `/admin/users` | institution_admin / legacy admin | provisions user + membership |
| PATCH | `/admin/users/{id}` | institution_admin / legacy admin | role/active/roll; audited |

`platform_operator` and `institution_admin` cannot be provisioned by an
institution administrator. The bootstrap administrator is created by the
deployment operator.

## Exam setup

| Method | Path | Who | Notes |
| --- | --- | --- | --- |
| GET | `/exams` | staff with exam read | institution/assignment scoped |
| POST | `/exams` | exam_cell | active exam requires questions, criteria and matching marks |
| GET | `/exams/{id}` | assigned staff | no student access |
| PATCH/DELETE | `/exams/{id}` | exam_cell | published exams cannot be deleted |
| POST | `/exams/{id}/papers?kind=question_paper|answer_key` | exam_cell | multipart `file`; originals preserved |
| GET | `/exams/{id}/papers` | marks-read staff (exam cell/teacher/chief) | metadata only; uploaders denied |
| GET | `/exams/{id}/papers/{kind}` | assigned staff | authenticated stream |
| POST | `/exams/{id}/rubric/lock` | exam_cell | validates rubric; immutable snapshot |
| GET | `/exams/{id}/rubric/versions` | assigned staff | history |
| POST | `/exams/{id}/rubric/new-version` | exam_cell | 409 while a batch is active |
| POST | `/exams/{id}/ai/pause` | exam_cell | per-exam kill switch, audited |
| POST | `/exams/{id}/ai/resume` | exam_cell | audited |
| POST | `/exams/{id}/assignments` | exam_cell | `{user_id, role: uploader|teacher|chief_examiner}` |
| GET | `/exams/{id}/assignments` | exam_cell / assigned staff | list |
| DELETE | `/exams/{id}/assignments/{assignment_id}` | exam_cell | audited |

Question/criteria edits return `409` while the rubric is locked. A new rubric
version is the only path to edit it. Active batches block a new version.

## Batches

| Method | Path | Who | Notes |
| --- | --- | --- | --- |
| POST | `/exams/{id}/batches` | exam_cell / assigned uploader | exam must be locked; idempotency key optional |
| GET | `/exams/{id}/batches` | assigned staff | list |
| GET | `/batches/{id}` | assigned staff | scripts and exceptions; teachers see assigned scripts |
| POST | `/batches/{id}/scripts` | uploader | multipart `files` + JSON `manifest` |
| PATCH | `/batches/{id}/scripts/{script_id}` | uploader | mapping/page metadata while draft |
| DELETE | `/batches/{id}/scripts/{script_id}` | uploader | draft only |
| POST | `/batches/{id}/submit` | uploader | 400 on missing roll, zero pages, duplicates, unlocked rubric |
| GET | `/batches/{id}/progress` | assigned staff | polling progress |
| POST | `/batches/{id}/scripts/{script_id}/retry` | uploader / exam_cell | only an exception script; idempotent refusal otherwise |
| GET | `/batches/{id}/exceptions` | assigned staff | exception queue |
| POST | `/batches/{id}/exceptions/{exception_id}/resolve` | uploader / exam_cell | resolution note required |

Manifest entry:
```json
{"filename":"alice.pdf","student_name":"Alice","student_roll":"CS-001","page_count":3,"missing_pages":[2]}
```
`page_count` must match the actual file page count; `missing_pages` must fall
inside the page range. One file = one student script. Duplicate SHA-256 files
and duplicate roll numbers are rejected.

Batch states: `draft → submitted → ingesting → ocr_running → ocr_complete →
segmenting → evaluation_running → evaluation_complete → ready_for_review →
teacher_review → review_complete → results_ready → published`. A failed script
moves to `exception` and does not block siblings. The batch reaches
`ready_for_review` when every script is review-ready or in the exception queue.

## Rubric extraction

| Method | Path | Who | Notes |
| --- | --- | --- | --- |
| POST | `/exams/{id}/extractions` | exam_cell/admin | Requires the question paper; returns 202 queued |
| GET | `/exams/{id}/extractions` | exam_cell/admin | History; drafts retained |
| GET | `/exams/{id}/extractions/{extraction_id}` | exam_cell/admin | Status, draft, warnings, validation |
| PATCH | `/exams/{id}/extractions/{extraction_id}` | exam_cell/admin | Edit staged draft only |
| POST | `/exams/{id}/extractions/{extraction_id}/apply` | exam_cell/admin | Explicit apply; rubric stays draft/unlocked |
| POST | `/exams/{id}/extractions/{extraction_id}/discard` | exam_cell/admin | Discard staged draft |

Drafts remain in `rubric_extractions` until applied. Source references, warnings and
confidence are preserved. Choice rules are stored in `exams.selection_rules`.
Teacher, uploader and student receive 403.

## Review and publication

| Method | Path | Who | Notes |
| --- | --- | --- | --- |
| GET | `/reviews/queue` | assigned teacher/chief | only assigned, ready scripts |
| GET | `/submissions/{id}/answers` | teacher/chief/exam_cell | marks; never uploader |
| PUT | `/answers/{id}/review` | assigned teacher/chief | accept/override/flag/unflag; batch override/flag requires reason |
| GET | `/answers/{id}`, `/evaluation`, `/evaluations`, `/reviews` | assigned teacher/chief/exam_cell | evidence/provenance |
| POST | `/submissions/{id}/review/submit` | assigned teacher/chief | 400 until every answer has a decision |
| GET | `/exams/{id}/publication` | exam_cell/chief | readiness + current publication |
| POST | `/exams/{id}/publish` | exam_cell/chief | 409 with reasons until ready; teacher-score-only snapshot |
| POST | `/exams/{id}/publication/reopen` | exam_cell/chief | reason required; audited; hides student results |
| GET | `/exams/{id}/results` | assigned staff with marks read | staff overview |
| GET | `/my/results` | student | own published results only |
| GET | `/my/results/{exam_id}` | student | 404 if not own/published |
| POST | `/my/results/{exam_id}/revaluation` | student | only inside the open window |

The AI score is never mutated by a review. Evaluations are immutable; a re-run
supersedes the old row. Publication sums `teacher_score` only.

## System / provider administration

| Method | Path | Who | Notes |
| --- | --- | --- | --- |
| GET | `/system/providers` | platform_operator / legacy admin | configured OCR/eval models, kill switch, caps |
| GET | `/system/usage` | platform_operator / institution_admin / auditor / legacy admin | month-to-date calls/tokens/cost; institution-scoped |
| GET/POST | `/system/budgets` | platform_operator / legacy admin | month/exam/batch caps |
| GET | `/audit-logs` | authenticated | own actions; admin/auditor institution scope |
| GET | `/health` | public | honest DB/storage/AI status |
| POST | `/system/ai/probe` | platform_operator / legacy admin | real provider probe, opt-in |

`mock` is accepted only when `ENVIRONMENT=test`. `AI_PROVIDER_KILL_SWITCH`
and per-exam `ai_enabled` are checked before every provider call. Budget caps
are checked before the call; the ledger is written after a successful call.
