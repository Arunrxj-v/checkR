# CheckR Cost-Control Runbook

The AI proposes; the examiner decides; the university owns the API bill.
Every provider call is recorded in `provider_usage` (one row per call) with
provider, model, prompt version, token estimates, latency, estimated cost and
output hash. Budget checks happen **before** the next call.

## 1. Controls in place

| Control | Where | Behaviour |
| --- | --- | --- |
| Monthly cap | `AI_MONTHLY_BUDGET_USD` | Refuses the next call once month-to-date spend reaches the cap |
| Exam cap | `AI_EXAM_BUDGET_USD` | Refuses the next call for that exam |
| Batch cap | `AI_BATCH_BUDGET_USD` | Refuses the next call for that batch |
| Operator budget rows | `api_budgets` | `scope=month/exam/batch`, `limit_usd`, `spent_usd`, `paused` |
| Provider kill switch | `AI_PROVIDER_KILL_SWITCH=gemini,openai` | Refuses that provider immediately |
| Exam kill switch | `exams.ai_enabled=false` | Refuses all AI calls for that exam |
| Processing policy | `exams.processing_policy` | `local_only` refuses cloud providers |
| Confirmation | `provider_usage` | Audit and reconciliation ledger |

The hard cap is authoritative even if no `api_budgets` row exists. A blocked
call raises a typed configuration error; the script moves to the exception
queue and the rest of the batch continues.

## 2. Budget setup

Set deployment-wide caps in the root-only env file:

```bash
AI_MONTHLY_BUDGET_USD=2500
AI_EXAM_BUDGET_USD=150
AI_BATCH_BUDGET_USD=40
AI_BUDGET_ALERT_RATIO=0.8
AI_INPUT_COST_PER_MILLION_USD=<contract input price>
AI_OUTPUT_COST_PER_MILLION_USD=<contract output price>
```

Create optional per-exam/batch rows through the platform operator API:

```bash
curl -X POST https://checkr.university.edu/api/system/budgets \
  -H "Authorization: Bearer $OPERATOR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"scope":"exam","exam_id":"...","period":"2026-12","limit_usd":150}'
```

List them with `GET /api/system/budgets`. Usage for the current month:
`GET /api/system/usage`.

Token counts are estimates when a provider does not return billing usage. Treat
the ledger as a conservative routing signal, not an invoice. Reconcile monthly
against the provider invoice and update the price settings when contract prices
change.

## 3. Alerting

`api_budgets.alert_ratio` is stored and the ledger is updated after every call.
There is no outbound email/Slack notifier in this iteration. Recommended
operational alert: query the ledger every 15 minutes and page the operator when
`spent_usd / limit_usd >= alert_ratio`. Example SQL:

```sql
SELECT scope, exam_id, batch_id, period, spent_usd, limit_usd,
       spent_usd / NULLIF(limit_usd, 0) AS ratio
FROM api_budgets
WHERE limit_usd > 0 AND spent_usd / NULLIF(limit_usd, 0) >= alert_ratio
ORDER BY ratio DESC;
```

## 4. Pause and resume

- **Provider-wide:** set `AI_PROVIDER_KILL_SWITCH` and restart backend/worker.
- **Exam-wide:** `POST /api/exams/{id}/ai/pause` (exam cell / chief examiner),
  and `POST /api/exams/{id}/ai/resume` when authorised. Both are audited.
- **Batch:** pause the exam or stop the worker; queued jobs remain in
  PostgreSQL. Do not delete jobs. A script can be retried after the cause is
  fixed.
- **Cap reached:** raise the cap only after reviewing the ledger; the next call
  is admitted immediately after the limit changes (no restart for env-row
  changes, restart for env-file changes).

## 5. Key rotation

1. Create the new key at the provider.
2. Put it in the secret manager / root-only env file.
3. Restart backend and worker (one at a time if behind a load balancer).
4. Revoke the old key at the provider after the new processes are healthy.
5. Check `GET /api/health` and run a dedicated test-exam smoke test.
6. Never paste keys into chat, tickets, logs or the SPA.

## 6. Kill-switch drill

1. Create a dedicated test exam with one script.
2. Set `AI_PROVIDER_KILL_SWITCH` to the configured provider; restart.
3. Submit the script. Expect an exception row with a config error; no provider
   call should appear in `provider_usage`.
4. Clear the switch; restart; retry the script; expect success.
5. Record the timestamps and the operator who performed the drill.

## 7. Cost anomalies

- A sudden jump in `provider_usage` calls with the same prompt version usually
  means a retry loop. Check `processing_jobs.max_attempts` and
  `batch_jobs.idempotency_key` for duplicates.
- Re-running OCR is avoided when the same prompt version and model already
  produced a row. Re-running evaluation supersedes the old evaluation and
  creates a new row; it does charge again.
- If a provider returns malformed output repeatedly, disable it via the kill
  switch instead of raising retries.
