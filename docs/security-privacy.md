# CheckR Security and Privacy Note

This is an engineering note for the pilot, not a substitute for the
university's DPA, DPIA, records-retention schedule or legal review.

## 1. Data flow

1. **Uploader** selects a locked exam, creates a batch and uploads one file per
   student script. The file is validated by magic bytes and size, hashed with
   SHA-256 and stored as an immutable original. A derivative page image is
   created separately; originals are never overwritten.
2. **Worker** extracts pages, preprocesses derivatives, sends the page image to
   the configured OCR provider, and stores transcript, confidence and regions
   with provenance. It then segments answers and sends the answer, question,
   rubric and (for vision evaluation models) page images to the configured
   evaluation provider.
3. Provider output is schema-validated, clamped, evidence-checked and stored as
   an immutable `evaluation` row. A re-run supersedes the old row rather than
   mutating it.
4. **Teacher** sees only assigned scripts after processing, records a separate
   teacher score, and submits the review. The AI score is never overwritten.
5. **Exam cell / chief examiner** publishes a separate, audited snapshot
   computed from teacher scores only.
6. **Student** sees only their own published total and percentage. They never
   receive scripts, rubric, AI reasoning or another student's result.

## 2. Authorisation and tenancy

- Server-side RBAC is authoritative; the UI only hides actions.
- Provisioned users are governed by `memberships`; legacy accounts without a
  membership keep the pre-migration owner-scoped path and must be provisioned
  before real use.
- Institution scope is checked on exams, batches, audit reads and publication.
  Out-of-scope reads return 404 to avoid confirming existence.
- Assignment scope limits uploaders, teachers and chief examiners to exams
  assigned to them. A per-script `assigned_teacher_id` narrows a teacher to that
  script.
- `platform_operator` has no access to exam content. `institution_admin` manages
  users/audit but is not granted exam content by default. `auditor` is
  read-only and does not receive marks by default.
- Negative cases are tested: uploader cannot read marks, teacher cannot publish,
  student cannot read another student's result, unassigned teacher cannot open a
  script, cross-institution exam read is 404, locked rubric edit is 409.

## 3. Secrets

- Provider keys are read from environment/secret manager server-side only.
- They are not in the SPA, git, audit payloads or error responses.
- The development `.env.example` contains placeholders only.
- Rotate keys after any suspected exposure and restart backend and worker.

## 4. Provider data handling

- Do not send real scripts until a provider contract/DPA is in place and the
  institution has approved the data residency and retention terms.
- Configure zero-retention / no-training settings where the provider supports
  them.
- The `processing_policy` field supports `local_only`, which refuses cloud
  providers. Use it for exams that must not leave the university network.
- A real-provider smoke test is opt-in only and must use a dedicated, non-live
  test exam. Normal CI uses the deterministic fake provider, which cannot be
  selected outside `ENVIRONMENT=test`.
- The fake provider is explicitly labelled `is_mock=true` everywhere.

## 5. Evidence and marks integrity

- Every AI-awarded criterion must quote an exact substring of the stored
  transcript. Missing or non-verbatim evidence zeroes the AI award and flags it.
- Only a separate teacher score can award marks without AI evidence.
- Marks are clamped to criterion/question maxima; contradictions and low
  confidence are flagged.
- Evaluations are immutable; re-runs add rows and supersede prior valid rows.
- Publication computes totals from `teacher_score` only and refuses if any
  answer is unreviewed or any script is in the exception queue.
- Reopening requires a reason and is audited; it hides results from students
  until republished.

## 6. Audit coverage

`audit_logs` records actor, role, time, action, entity, old/new values and
reason for: registration/provisioning, role changes, exam create/update/delete,
question/rubric changes, rubric lock/new version, paper upload, assignment
changes, batch create/submit/script delete/retry/exception resolution, AI
pause/resume, teacher accept/override/flag, review submission, publication,
reopen, and revaluation requests. Audit rows are append-only at the application
layer.

## 7. File access

- Files are private; every page/paper read is authorised against the exam and
  script assignment.
- Local storage streams through the authenticated API. S3 presigned short-lived
  URLs are a documented next step; the current S3 adapter also streams through
  the API.
- Upload validation checks size, magic bytes and declared content type.
- Originals are content-addressed for official papers and immutable for
  scripts. Derivatives are separate keys.

## 8. Retention

- `institutions.retention_days` exists, but automated deletion/export jobs are
  not implemented in this iteration. The university must operate retention
  manually until that job is built and tested.
- Suggested policy: retain originals and audit logs for the examination
  retention period; delete derivatives on the same schedule; never delete audit
  rows before the statutory period.

## 9. Known security gaps / next actions

1. No SSO/SAML/OIDC integration yet; passwords are bcrypt-hashed with JWT
   access/refresh rotation.
2. No fine-grained signed-URL token service for local storage (authenticated
   streaming only).
3. No four-eyes publication approval workflow (chief sign-off is a role, not a
   second-person constraint).
4. No automated retention/export job.
5. No browser Playwright security test; API-level negative tests cover the
   role matrix.
6. Real-provider DPA/no-retention settings must be confirmed before live scripts.
