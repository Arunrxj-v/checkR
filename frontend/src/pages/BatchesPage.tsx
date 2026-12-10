import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { useAuth } from "@/auth/AuthContext";
import { useCrumbs } from "@/components/layout/AppShell";
import { PageContainer, PageHeader } from "@/components/layout/PageHeader";
import { EmptyState } from "@/components/ui/EmptyState";
import { Icon } from "@/components/ui/Icon";
import { Modal } from "@/components/ui/Modal";
import { ProgressBar } from "@/components/ui/ProgressBar";
import { Skeleton, Spinner } from "@/components/ui/Spinner";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { useToast } from "@/components/ui/Toaster";
import { batchApi, examApi } from "@/lib/api";
import { batchSubmitBlockReason, buildBatchManifest, parsePageList, stageFiles } from "@/lib/batches";
import { formatDateTime, pluralize } from "@/lib/format";
import { canManageBatches } from "@/lib/navigation";
import {
  batchLabel,
  batchTone,
  exceptionLabel,
  exceptionTone,
  scriptLabel,
  scriptTone,
} from "@/lib/status";
import type {
  BatchException,
  BatchManifestEntry,
  BatchScript,
  BatchScriptUpdate,
  Exam,
} from "@/lib/types";

import { errorText } from "./ExamsPage";

const ACCEPT = ".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg";

const BATCH_STAGES = [
  "draft",
  "submitted",
  "ingesting",
  "ocr_running",
  "ocr_complete",
  "segmenting",
  "evaluation_running",
  "evaluation_complete",
  "ready_for_review",
  "teacher_review",
  "review_complete",
  "results_ready",
  "published",
] as const;

interface UploadDraft {
  key: string;
  file: File;
  studentName: string;
  studentRoll: string;
  pageCount: string;
  missingPages: string;
}

interface ScriptEditForm {
  studentName: string;
  studentRoll: string;
  pageCount: string;
  missingPages: string;
}

function isTerminalBatch(status: string): boolean {
  return status === "results_ready" || status === "published";
}

function batchPercent(status: string): number {
  const index = BATCH_STAGES.indexOf(status as (typeof BATCH_STAGES)[number]);
  if (index < 0) return 0;
  return Math.round((index / (BATCH_STAGES.length - 1)) * 100);
}

function draftKey(file: File): string {
  return `${file.name}-${file.size}-${file.lastModified}-${Math.random().toString(36).slice(2)}`;
}

export function BatchesPage() {
  useCrumbs([{ label: "Batches" }]);
  const { user } = useAuth();
  const canEdit = canManageBatches(user?.role);
  const queryClient = useQueryClient();
  const { notify } = useToast();
  const [searchParams, setSearchParams] = useSearchParams();

  const examFromUrl = searchParams.get("exam") ?? "";
  const batchFromUrl = searchParams.get("batch") ?? "";

  const [createOpen, setCreateOpen] = useState(false);
  const [batchName, setBatchName] = useState("");
  const [uploadDrafts, setUploadDrafts] = useState<UploadDraft[]>([]);
  const [uploadErrors, setUploadErrors] = useState<string[]>([]);
  const [actionError, setActionError] = useState<string | null>(null);
  const [editScript, setEditScript] = useState<BatchScript | null>(null);
  const [editForm, setEditForm] = useState<ScriptEditForm>({
    studentName: "",
    studentRoll: "",
    pageCount: "",
    missingPages: "",
  });
  const [editError, setEditError] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<BatchScript | null>(null);
  const [resolveTarget, setResolveTarget] = useState<BatchException | null>(null);
  const [resolutionNote, setResolutionNote] = useState("");
  const [resolveError, setResolveError] = useState<string | null>(null);

  const examsQuery = useQuery({
    queryKey: ["exams", "batch-picker"],
    queryFn: () => examApi.list({ limit: 200 }),
  });

  const allExams = examsQuery.data?.items ?? [];
  const lockedExams = useMemo(
    () => allExams.filter((exam) => exam.rubric_status === "locked"),
    [allExams],
  );

  const batchQuery = useQuery({
    queryKey: ["batch", batchFromUrl],
    queryFn: ({ signal }) => batchApi.get(batchFromUrl, signal),
    enabled: Boolean(batchFromUrl),
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status && !isTerminalBatch(status) && status !== "draft" ? 5_000 : false;
    },
  });

  const batch = batchQuery.data;
  const selectedExamId = examFromUrl || batch?.exam_id || "";
  const selectedExam: Exam | undefined =
    allExams.find((exam) => exam.id === selectedExamId) ??
    (batch ? allExams.find((exam) => exam.id === batch.exam_id) : undefined);
  const selectedExamLocked = selectedExam?.rubric_status === "locked";

  const batchesQuery = useQuery({
    queryKey: ["batches", selectedExamId],
    queryFn: ({ signal }) => batchApi.list(selectedExamId, signal),
    enabled: Boolean(selectedExamId),
    refetchInterval: 15_000,
  });

  const progressQuery = useQuery({
    queryKey: ["batch-progress", batchFromUrl],
    queryFn: ({ signal }) => batchApi.progress(batchFromUrl, signal),
    enabled: Boolean(batchFromUrl),
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status && !isTerminalBatch(status) && status !== "draft" ? 5_000 : false;
    },
  });

  useEffect(() => {
    if (examFromUrl || batchFromUrl || lockedExams.length === 0) return;
    setSearchParams({ exam: lockedExams[0].id }, { replace: true });
  }, [examFromUrl, batchFromUrl, lockedExams, setSearchParams]);

  useEffect(() => {
    setUploadDrafts([]);
    setUploadErrors([]);
    setActionError(null);
    setEditScript(null);
    setDeleteTarget(null);
    setResolveTarget(null);
  }, [batchFromUrl]);

  const createBatch = useMutation({
    mutationFn: (name: string) => batchApi.create(selectedExamId, name),
    onSuccess: (created) => {
      setBatchName("");
      setCreateOpen(false);
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["batches", selectedExamId] });
      notify("Batch created", { tone: "verified", detail: created.name });
      setSearchParams({ exam: selectedExamId, batch: created.id });
    },
    onError: (err) => {
      const detail = errorText(err);
      setActionError(detail);
      notify("Could not create batch", { tone: "critical", detail });
    },
  });

  const uploadScripts = useMutation({
    mutationFn: ({
      files,
      manifest,
    }: {
      files: File[];
      manifest: BatchManifestEntry[];
    }) => batchApi.uploadScripts(batchFromUrl, files, manifest),
    onSuccess: (_detail, variables) => {
      setUploadDrafts([]);
      setUploadErrors([]);
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["batch", batchFromUrl] });
      void queryClient.invalidateQueries({ queryKey: ["batches", selectedExamId] });
      void queryClient.invalidateQueries({ queryKey: ["batch-progress", batchFromUrl] });
      notify(`Uploaded ${pluralize(variables.files.length, "script")}`, {
        tone: "verified",
        detail: "Map the candidates below, then submit the batch for processing.",
      });
    },
    onError: (err) => {
      const detail = errorText(err);
      setActionError(detail);
      notify("Could not upload scripts", { tone: "critical", detail });
    },
  });

  const submitBatch = useMutation({
    mutationFn: () => batchApi.submit(batchFromUrl),
    onSuccess: (detail) => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["batch", batchFromUrl] });
      void queryClient.invalidateQueries({ queryKey: ["batches", selectedExamId] });
      void queryClient.invalidateQueries({ queryKey: ["batch-progress", batchFromUrl] });
      notify("Batch submitted", {
        tone: "verified",
        detail: `${pluralize(detail.total_scripts, "script")} queued for processing.`,
      });
    },
    onError: (err) => {
      const detail = errorText(err);
      setActionError(detail);
      notify("Cannot submit batch", { tone: "review", detail });
    },
  });

  const updateScript = useMutation({
    mutationFn: ({ scriptId, payload }: { scriptId: string; payload: BatchScriptUpdate }) =>
      batchApi.updateScript(batchFromUrl, scriptId, payload),
    onSuccess: () => {
      setEditScript(null);
      setEditError(null);
      void queryClient.invalidateQueries({ queryKey: ["batch", batchFromUrl] });
      void queryClient.invalidateQueries({ queryKey: ["batches", selectedExamId] });
      notify("Mapping updated", { tone: "verified" });
    },
    onError: (err) => {
      const detail = errorText(err);
      setEditError(detail);
      notify("Could not update mapping", { tone: "critical", detail });
    },
  });

  const deleteScript = useMutation({
    mutationFn: (scriptId: string) => batchApi.deleteScript(batchFromUrl, scriptId),
    onSuccess: () => {
      setDeleteTarget(null);
      void queryClient.invalidateQueries({ queryKey: ["batch", batchFromUrl] });
      void queryClient.invalidateQueries({ queryKey: ["batches", selectedExamId] });
      void queryClient.invalidateQueries({ queryKey: ["batch-progress", batchFromUrl] });
      notify("Script removed from draft", { tone: "neutral" });
    },
    onError: (err) => {
      const detail = errorText(err);
      setActionError(detail);
      setDeleteTarget(null);
      notify("Could not remove script", { tone: "critical", detail });
    },
  });

  const retryScript = useMutation({
    mutationFn: (scriptId: string) => batchApi.retryScript(batchFromUrl, scriptId),
    onSuccess: () => {
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["batch", batchFromUrl] });
      void queryClient.invalidateQueries({ queryKey: ["batch-progress", batchFromUrl] });
      notify("Script retry queued", {
        tone: "verified",
        detail: "The script was returned to the processing pipeline.",
      });
    },
    onError: (err) => {
      const detail = errorText(err);
      setActionError(detail);
      notify("Could not retry script", { tone: "critical", detail });
    },
  });

  const resolveException = useMutation({
    mutationFn: ({ exceptionId, note }: { exceptionId: string; note: string }) =>
      batchApi.resolveException(batchFromUrl, exceptionId, note),
    onSuccess: () => {
      setResolveTarget(null);
      setResolutionNote("");
      setResolveError(null);
      void queryClient.invalidateQueries({ queryKey: ["batch", batchFromUrl] });
      void queryClient.invalidateQueries({ queryKey: ["batch-progress", batchFromUrl] });
      notify("Exception resolved", { tone: "verified" });
    },
    onError: (err) => {
      const detail = errorText(err);
      setResolveError(detail);
      notify("Could not resolve exception", { tone: "critical", detail });
    },
  });

  const addFiles = (incoming: FileList | null) => {
    if (!incoming) return;
    // Snapshot the live FileList before React defers the state updater; the
    // input's onChange resets event.target.value immediately afterwards.
    const files = Array.from(incoming);
    if (files.length === 0) return;
    const staged = stageFiles(files, uploadDrafts.map((draft) => draft.file.name));
    setUploadErrors(staged.errors);
    if (staged.accepted.length === 0) return;
    setUploadDrafts((previous) => [
      ...previous,
      ...staged.accepted.map((file) => ({
        key: draftKey(file),
        file,
        studentName: "",
        studentRoll: "",
        pageCount: "",
        missingPages: "",
      })),
    ]);
  };

  const startUpload = () => {
    const result = buildBatchManifest(
      uploadDrafts.map((draft) => ({
        filename: draft.file.name,
        studentName: draft.studentName,
        studentRoll: draft.studentRoll,
        pageCount: draft.pageCount,
        missingPages: draft.missingPages,
      })),
    );
    setUploadErrors(result.errors);
    if (!result.valid) return;
    uploadScripts.mutate({
      files: uploadDrafts.map((draft) => draft.file),
      manifest: result.entries,
    });
  };

  const openEdit = (script: BatchScript) => {
    setEditError(null);
    setEditForm({
      studentName: script.student_name ?? "",
      studentRoll: script.student_roll ?? "",
      pageCount: String(script.page_count),
      missingPages: script.missing_pages.join(", "),
    });
    setEditScript(script);
  };

  const saveEdit = () => {
    if (!editScript) return;
    const pageCount = Number(editForm.pageCount);
    if (!Number.isInteger(pageCount) || pageCount < 1) {
      setEditError("Page count must be a whole number of at least 1.");
      return;
    }
    const pageList = parsePageList(editForm.missingPages);
    if (pageList.invalid.length > 0) {
      setEditError(`Invalid missing page(s): ${pageList.invalid.join(", ")}.`);
      return;
    }
    const outside = pageList.pages.filter((page) => page > pageCount);
    if (outside.length > 0) {
      setEditError(`Missing page(s) ${outside.join(", ")} fall outside the ${pageCount}-page script.`);
      return;
    }
    if (!editForm.studentRoll.trim()) {
      setEditError("A roll number is required before submission.");
      return;
    }
    setEditError(null);
    updateScript.mutate({
      scriptId: editScript.id,
      payload: {
        student_name: editForm.studentName.trim() || null,
        student_roll: editForm.studentRoll.trim(),
        page_count: pageCount,
        missing_pages: pageList.pages,
      },
    });
  };

  const openResolve = (exception: BatchException) => {
    setResolveTarget(exception);
    setResolutionNote(exception.resolution_note ?? "");
    setResolveError(null);
  };

  const batches = batchesQuery.data ?? [];
  const selectedBatch = batch && batch.id === batchFromUrl ? batch : null;
  const openExceptions = selectedBatch?.exceptions.filter((item) => item.status === "open") ?? [];
  const polling = Boolean(selectedBatch && selectedBatch.status !== "draft" && !isTerminalBatch(selectedBatch.status));
  const submitBlockReason = selectedBatch
    ? batchSubmitBlockReason({
        totalScripts: selectedBatch.total_scripts,
        scripts: selectedBatch.scripts,
        uploadsPending: uploadScripts.isPending,
        stagedFiles: uploadDrafts.length,
      })
    : null;

  return (
    <PageContainer>
      <PageHeader
        title="Batches"
        description="Group script intake against a locked rubric, map every candidate, then release the batch for processing."
        actions={
          canEdit && selectedExamId && selectedExamLocked ? (
            <button
              type="button"
              className="btn-primary h-8 px-space-md text-label-md"
              onClick={() => setCreateOpen(true)}
            >
              <Icon name="add" className="text-[16px]" /> New batch
            </button>
          ) : undefined
        }
      />

      {examsQuery.isLoading ? (
        <Skeleton className="h-12 w-full" />
      ) : lockedExams.length === 0 ? (
        <EmptyState
          icon="lock"
          title="No locked rubric yet"
          description={
            canEdit
              ? "Batches can only be created against an examination whose rubric is locked. Lock a rubric from the examination desk first."
              : "Batches appear here once an examination cell has locked a rubric and started intake."
          }
          action={
            canEdit ? (
              <Link to="/exams" className="btn-secondary px-space-md py-1.5 text-label-md">
                Open examinations
              </Link>
            ) : undefined
          }
        />
      ) : (
        <div className="flex flex-wrap items-end gap-space-sm border-b border-outline-variant pb-space-md">
          <label className="flex min-w-[260px] flex-1 flex-col gap-1 text-label-md text-on-surface-variant">
            Locked examination
            <select
              className="field"
              value={selectedExamId}
              onChange={(event) =>
                setSearchParams(event.target.value ? { exam: event.target.value } : {})
              }
            >
              <option value="">Select an examination…</option>
              {lockedExams.map((exam) => (
                <option key={exam.id} value={exam.id}>
                  {exam.title} · v{exam.rubric_version}
                </option>
              ))}
            </select>
          </label>
          {selectedExam ? (
            <div className="flex min-h-[2.5rem] flex-wrap items-center gap-space-sm pb-0.5 text-label-sm text-on-surface-variant">
              <StatusBadge tone="verified" label={`Rubric v${selectedExam.rubric_version} locked`} dot />
              {selectedExam.locked_at ? (
                <span className="font-mono text-outline">Since {formatDateTime(selectedExam.locked_at)}</span>
              ) : null}
              <span className="font-mono text-outline">{pluralize(selectedExam.question_count, "question")}</span>
            </div>
          ) : null}
        </div>
      )}

      {selectedExamId ? (
        <div className="grid grid-cols-1 gap-space-lg xl:grid-cols-[320px_minmax(0,1fr)]">
          <aside className="flex h-fit flex-col rounded border border-outline-variant bg-surface-container-lowest">
            <div className="flex items-center justify-between border-b border-outline-variant px-space-md py-space-sm">
              <h2 className="text-label-md font-semibold uppercase tracking-wider text-primary">
                Intake batches
              </h2>
              <span className="rounded border border-outline-variant bg-surface-container-low px-1.5 py-0.5 font-mono text-[10px] text-on-surface-variant">
                {batches.length}
              </span>
            </div>
            {batchesQuery.isLoading ? (
              <div className="flex flex-col gap-space-sm p-space-md">
                <Skeleton className="h-16 w-full" />
                <Skeleton className="h-16 w-full" />
              </div>
            ) : batchesQuery.isError ? (
              <p className="p-space-md text-body-sm text-critical-fg">
                {errorText(batchesQuery.error)}
              </p>
            ) : batches.length === 0 ? (
              <div className="p-space-md">
                <p className="text-body-sm text-on-surface-variant">
                  No batches yet for this examination.
                </p>
                {canEdit ? (
                  <button
                    type="button"
                    className="btn-secondary mt-space-sm px-space-sm py-1 text-label-md"
                    onClick={() => setCreateOpen(true)}
                  >
                    <Icon name="add" className="text-[16px]" /> Create the first batch
                  </button>
                ) : null}
              </div>
            ) : (
              <ul className="divide-y divide-outline-variant">
                {batches.map((item) => (
                  <li key={item.id}>
                    <button
                      type="button"
                      onClick={() => setSearchParams({ exam: selectedExamId, batch: item.id })}
                      className={`flex w-full flex-col gap-1 px-space-md py-space-sm text-left transition-colors ${
                        item.id === batchFromUrl
                          ? "bg-surface-container-low"
                          : "hover:bg-surface-container-low/50"
                      }`}
                    >
                      <span className="flex items-center justify-between gap-space-sm">
                        <span className="truncate text-body-sm font-medium text-on-surface">
                          {item.name}
                        </span>
                        <StatusBadge
                          tone={batchTone(item.display_status ?? item.status)}
                          label={batchLabel(item.display_status ?? item.status)}
                          dot
                        />
                      </span>
                      <span className="flex items-center gap-space-sm font-mono text-label-sm text-outline">
                        <span>{pluralize(item.total_scripts, "script")}</span>
                        <span>·</span>
                        <span>{item.ready_scripts} ready</span>
                        {item.exception_scripts > 0 ? (
                          <>
                            <span>·</span>
                            <span className="text-critical-fg">{item.exception_scripts} exception</span>
                          </>
                        ) : null}
                      </span>
                      <span className="font-mono text-[10px] text-outline">
                        {item.submitted_at
                          ? `Submitted ${formatDateTime(item.submitted_at)}`
                          : `Created ${formatDateTime(item.created_at)}`}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </aside>

          <section className="flex min-w-0 flex-col gap-space-lg">
            {!batchFromUrl ? (
              <EmptyState
                icon="inventory_2"
                title="Select a batch"
                description="Choose an intake batch on the left to map candidates, follow processing and clear exceptions."
                action={
                  canEdit ? (
                    <button
                      type="button"
                      className="btn-primary px-space-md py-1.5 text-label-md"
                      onClick={() => setCreateOpen(true)}
                    >
                      <Icon name="add" className="text-[16px]" /> New batch
                    </button>
                  ) : undefined
                }
              />
            ) : batchQuery.isLoading ? (
              <>
                <Skeleton className="h-28 w-full" />
                <Skeleton className="h-64 w-full" />
              </>
            ) : batchQuery.isError || !selectedBatch ? (
              <EmptyState
                icon="error"
                title="Batch unavailable"
                description={errorText(batchQuery.error)}
              />
            ) : (
              <>
                <div className="flex flex-col gap-space-md rounded border border-outline-variant bg-surface-container-lowest p-space-md">
                  <div className="flex flex-wrap items-start justify-between gap-space-sm">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-space-sm">
                        <h2 className="font-display text-headline-sm font-semibold text-primary">
                          {selectedBatch.name}
                        </h2>
                        <StatusBadge
                          tone={batchTone(
                            selectedBatch.display_status ?? selectedBatch.status,
                          )}
                          label={batchLabel(
                            selectedBatch.display_status ?? selectedBatch.status,
                          )}
                          dot
                        />
                        {polling ? (
                          <span className="flex items-center gap-1 font-mono text-[10px] uppercase tracking-[0.08em] text-outline">
                            <Spinner className="h-3 w-3" /> Live
                          </span>
                        ) : null}
                        {!canEdit ? (
                          <span className="rounded border border-outline-variant px-1.5 py-0.5 font-mono text-[10px] uppercase tracking-[0.08em] text-outline">
                            Read-only
                          </span>
                        ) : null}
                      </div>
                      <p className="mt-0.5 text-body-sm text-on-surface-variant">
                        {selectedExam?.title ?? "Examination"} ·{" "}
                        <span className="font-mono">
                          {pluralize(selectedBatch.total_scripts, "script")}
                        </span>
                        {selectedBatch.submitted_at
                          ? ` · submitted ${formatDateTime(selectedBatch.submitted_at)}`
                          : ""}
                      </p>
                    </div>
                    {canEdit && selectedBatch.status === "draft" ? (
                      <div className="flex flex-col items-end gap-1">
                        <button
                          type="button"
                          className="btn-primary px-space-md py-1.5 text-label-md"
                          onClick={() => submitBatch.mutate()}
                          disabled={submitBatch.isPending || Boolean(submitBlockReason)}
                          title={
                            submitBatch.isPending
                              ? "Submitting…"
                              : submitBlockReason ?? "Validate and submit the batch for processing"
                          }
                        >
                          {submitBatch.isPending ? (
                            <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" />
                          ) : (
                            <Icon name="send" className="text-[16px]" />
                          )}
                          Submit batch
                        </button>
                        {submitBlockReason ? (
                          <span className="text-right text-label-sm text-review-fg">
                            {submitBlockReason}
                          </span>
                        ) : null}
                      </div>
                    ) : null}
                  </div>

                  <div className="grid grid-cols-2 divide-y divide-outline-variant rounded border border-outline-variant lg:grid-cols-4 lg:divide-x lg:divide-y-0">
                    <BatchStat label="Scripts" value={selectedBatch.total_scripts} />
                    <BatchStat label="Ready" value={selectedBatch.ready_scripts} />
                    <BatchStat
                      label="Exceptions"
                      value={selectedBatch.exception_scripts}
                      tone={selectedBatch.exception_scripts > 0 ? "review" : undefined}
                    />
                    <BatchStat
                      label="Open exceptions"
                      value={progressQuery.data?.open_exceptions ?? openExceptions.length}
                      tone={(progressQuery.data?.open_exceptions ?? 0) > 0 ? "review" : undefined}
                    />
                  </div>

                  <div className="flex flex-col gap-space-xs">
                    <div className="flex items-center justify-between font-mono text-label-sm text-on-surface-variant">
                      <span>
                        {batchLabel(
                          selectedBatch.display_status ?? selectedBatch.status,
                        )}
                      </span>
                      <span>{batchPercent(selectedBatch.status)}% of intake flow</span>
                    </div>
                    <ProgressBar
                      value={batchPercent(selectedBatch.status)}
                      tone={batchTone(selectedBatch.status)}
                      height="h-1.5"
                    />
                    <div className="flex flex-wrap items-center gap-space-sm text-label-sm text-outline">
                      <span className="font-mono">
                        Progress updated {formatDateTime(progressQuery.data?.updated_at ?? null)}
                      </span>
                      {progressQuery.data ? (
                        <span className="flex flex-wrap gap-1">
                          {Object.entries(progressQuery.data.by_status).map(([status, count]) => (
                            <span
                              key={status}
                              className="rounded border border-outline-variant px-1.5 py-0.5 font-mono text-[10px] text-on-surface-variant"
                            >
                              {scriptLabel(status)} {count}
                            </span>
                          ))}
                        </span>
                      ) : null}
                    </div>
                  </div>

                  {actionError ? (
                    <div className="flex items-start gap-space-sm rounded border border-critical-border bg-critical-bg px-space-sm py-1.5 text-body-sm text-critical-fg">
                      <Icon name="error" className="mt-0.5 text-[16px]" />
                      <span>{actionError}</span>
                    </div>
                  ) : null}
                </div>

                {canEdit && selectedBatch.status === "draft" ? (
                  <div className="flex flex-col gap-space-md rounded border border-outline-variant bg-surface-container-lowest">
                    <div className="flex items-center justify-between border-b border-outline-variant px-space-md py-space-sm">
                      <h3 className="text-label-md font-semibold uppercase tracking-wider text-primary">
                        Upload scripts
                      </h3>
                      <span
                        className="text-label-sm text-outline"
                        aria-live="polite"
                      >
                        {pluralize(uploadDrafts.length, "file")} staged
                      </span>
                    </div>
                    <div className="flex flex-col gap-space-md p-space-md">
                      <div className="flex flex-wrap items-center gap-space-sm">
                        <label className="btn-secondary cursor-pointer px-space-md py-1.5 text-label-md">
                          <Icon name="upload_file" className="text-[16px]" /> Choose files
                          <input
                            type="file"
                            multiple
                            accept={ACCEPT}
                            className="hidden"
                            onChange={(event) => {
                              addFiles(event.target.files);
                              event.target.value = "";
                            }}
                          />
                        </label>
                        <span className="text-label-sm text-on-surface-variant">
                          One file per candidate. PDF, PNG or JPG.
                        </span>
                        {uploadDrafts.length > 0 ? (
                          <button
                            type="button"
                            className="text-label-sm text-secondary hover:underline"
                            onClick={() => {
                              setUploadDrafts([]);
                              setUploadErrors([]);
                            }}
                          >
                            Clear staged files
                          </button>
                        ) : null}
                      </div>

                      {uploadDrafts.length > 0 ? (
                        <div className="flex flex-col divide-y divide-outline-variant rounded border border-outline-variant">
                          {uploadDrafts.map((draft) => (
                            <div
                              key={draft.key}
                              className="grid grid-cols-1 gap-space-sm p-space-sm md:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)_8rem_7rem_6rem]"
                            >
                              <div className="min-w-0">
                                <div className="truncate font-mono text-label-sm text-on-surface" title={draft.file.name}>
                                  {draft.file.name}
                                </div>
                                <div className="font-mono text-[10px] text-outline">
                                  {(draft.file.size / 1024).toFixed(0)} KB
                                </div>
                              </div>
                              <input
                                className="field py-1"
                                value={draft.studentName}
                                placeholder="Student name"
                                onChange={(event) =>
                                  setUploadDrafts((previous) =>
                                    previous.map((item) =>
                                      item.key === draft.key
                                        ? { ...item, studentName: event.target.value }
                                        : item,
                                    ),
                                  )
                                }
                              />
                              <input
                                className="field py-1 font-mono"
                                value={draft.studentRoll}
                                placeholder="Roll *"
                                onChange={(event) =>
                                  setUploadDrafts((previous) =>
                                    previous.map((item) =>
                                      item.key === draft.key
                                        ? { ...item, studentRoll: event.target.value }
                                        : item,
                                    ),
                                  )
                                }
                              />
                              <input
                                className="field py-1 font-mono"
                                value={draft.pageCount}
                                placeholder="Pages *"
                                inputMode="numeric"
                                onChange={(event) =>
                                  setUploadDrafts((previous) =>
                                    previous.map((item) =>
                                      item.key === draft.key
                                        ? { ...item, pageCount: event.target.value }
                                        : item,
                                    ),
                                  )
                                }
                              />
                              <input
                                className="field py-1 font-mono"
                                value={draft.missingPages}
                                placeholder="Missing"
                                onChange={(event) =>
                                  setUploadDrafts((previous) =>
                                    previous.map((item) =>
                                      item.key === draft.key
                                        ? { ...item, missingPages: event.target.value }
                                        : item,
                                    ),
                                  )
                                }
                              />
                            </div>
                          ))}
                        </div>
                      ) : null}

                      {uploadErrors.length > 0 ? (
                        <div className="flex flex-col gap-1 rounded border border-critical-border bg-critical-bg px-space-sm py-1.5 text-body-sm text-critical-fg">
                          {uploadErrors.map((message) => (
                            <span key={message} className="flex items-start gap-1">
                              <Icon name="error" className="mt-0.5 text-[14px]" /> {message}
                            </span>
                          ))}
                        </div>
                      ) : null}

                      <div className="flex items-center justify-between gap-space-sm">
                        <span className="text-label-sm text-outline">
                          Missing pages accept commas or ranges, e.g. 2, 5-7.
                        </span>
                        <button
                          type="button"
                          className="btn-primary px-space-md py-1.5 text-label-md"
                          onClick={startUpload}
                          disabled={uploadScripts.isPending || uploadDrafts.length === 0}
                        >
                          {uploadScripts.isPending ? (
                            <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" />
                          ) : (
                            <Icon name="cloud_upload" className="text-[16px]" />
                          )}
                          Upload {uploadDrafts.length > 0 ? `(${uploadDrafts.length})` : ""}
                        </button>
                      </div>
                    </div>
                  </div>
                ) : null}

                <div className="flex flex-col rounded border border-outline-variant bg-surface-container-lowest">
                  <div className="flex items-center justify-between border-b border-outline-variant px-space-md py-space-sm">
                    <h3 className="text-label-md font-semibold uppercase tracking-wider text-primary">
                      Candidate mapping
                    </h3>
                    <span className="text-label-sm text-outline">
                      {selectedBatch.scripts.length} mapped
                    </span>
                  </div>
                  {selectedBatch.scripts.length === 0 ? (
                    <p className="p-space-md text-body-sm text-on-surface-variant">
                      No scripts in this batch yet. Upload files while the batch is a draft.
                    </p>
                  ) : (
                    <div className="overflow-x-auto">
                      <table className="w-full border-collapse text-left">
                        <thead>
                          <tr className="border-b border-outline-variant bg-surface-container-low/70 text-label-sm uppercase tracking-wider text-on-surface-variant">
                            <th className="px-space-md py-2 font-medium">File</th>
                            <th className="px-space-md py-2 font-medium">Candidate</th>
                            <th className="px-space-md py-2 font-medium">Roll</th>
                            <th className="px-space-md py-2 text-right font-medium">Pages</th>
                            <th className="px-space-md py-2 font-medium">Missing</th>
                            <th className="px-space-md py-2 font-medium">State</th>
                            <th className="px-space-md py-2 text-right font-medium">Actions</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-outline-variant text-body-sm">
                          {selectedBatch.scripts.map((script) => (
                            <tr key={script.id} className="transition-colors hover:bg-surface-container-low/40">
                              <td className="max-w-[220px] px-space-md py-2.5">
                                <span className="block truncate font-mono text-label-sm text-on-surface-variant" title={script.original_filename ?? undefined}>
                                  {script.original_filename ?? "script"}
                                </span>
                                {script.error_message ? (
                                  <span className="block text-label-sm text-critical-fg">
                                    {script.error_message}
                                  </span>
                                ) : null}
                              </td>
                              <td className="px-space-md py-2.5 text-on-surface">
                                {script.student_name ?? "Unnamed candidate"}
                              </td>
                              <td className="px-space-md py-2.5 font-mono text-on-surface-variant">
                                {script.student_roll ?? "—"}
                              </td>
                              <td className="px-space-md py-2.5 text-right font-mono tnum text-on-surface">
                                {script.page_count}
                              </td>
                              <td className="px-space-md py-2.5 font-mono text-label-sm text-on-surface-variant">
                                {script.missing_pages.length > 0 ? script.missing_pages.join(", ") : "—"}
                              </td>
                              <td className="px-space-md py-2.5">
                                <StatusBadge
                                  tone={scriptTone(script.status)}
                                  label={scriptLabel(script.status)}
                                  dot
                                />
                              </td>
                              <td className="whitespace-nowrap px-space-md py-2.5 text-right">
                                <div className="flex items-center justify-end gap-space-sm">
                                  {canEdit && script.status === "exception" ? (
                                    <button
                                      type="button"
                                      className="text-label-sm font-medium text-secondary hover:underline disabled:opacity-50"
                                      onClick={() => retryScript.mutate(script.id)}
                                      disabled={
                                        retryScript.isPending && retryScript.variables === script.id
                                      }
                                    >
                                      Retry
                                    </button>
                                  ) : null}
                                  {canEdit && selectedBatch.status === "draft" ? (
                                    <>
                                      <button
                                        type="button"
                                        className="text-label-sm font-medium text-secondary hover:underline"
                                        onClick={() => openEdit(script)}
                                      >
                                        Edit
                                      </button>
                                      <button
                                        type="button"
                                        className="text-label-sm font-medium text-critical-fg hover:underline"
                                        onClick={() => setDeleteTarget(script)}
                                      >
                                        Remove
                                      </button>
                                    </>
                                  ) : null}
                                </div>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>

                <div className="flex flex-col rounded border border-outline-variant bg-surface-container-lowest">
                  <div className="flex items-center justify-between border-b border-outline-variant px-space-md py-space-sm">
                    <h3 className="text-label-md font-semibold uppercase tracking-wider text-primary">
                      Exceptions
                    </h3>
                    <span className="text-label-sm text-outline">
                      {openExceptions.length} open
                    </span>
                  </div>
                  {selectedBatch.exceptions.length === 0 ? (
                    <p className="p-space-md text-body-sm text-on-surface-variant">
                      No intake exceptions recorded for this batch.
                    </p>
                  ) : (
                    <ul className="divide-y divide-outline-variant">
                      {selectedBatch.exceptions.map((exception) => (
                        <li
                          key={exception.id}
                          className="flex flex-col gap-space-sm p-space-md lg:flex-row lg:items-start lg:justify-between"
                        >
                          <div className="min-w-0">
                            <div className="flex flex-wrap items-center gap-space-sm">
                              <StatusBadge
                                tone={exceptionTone(exception.status)}
                                label={exceptionLabel(exception.status)}
                                dot
                              />
                              <span className="font-mono text-label-sm text-outline">
                                {exception.stage} · {exception.code}
                              </span>
                              {exception.severity ? (
                                <span className="rounded border border-outline-variant px-1.5 py-0.5 font-mono text-[10px] uppercase tracking-[0.08em] text-on-surface-variant">
                                  {exception.severity}
                                </span>
                              ) : null}
                            </div>
                            <p className="mt-1 text-body-sm text-on-surface">{exception.message}</p>
                            {exception.details &&
                            Object.keys(exception.details).length > 0 ? (
                              <p className="font-mono text-[10px] text-outline">
                                {Object.entries(exception.details)
                                  .map(([key, value]) => `${key}=${String(value)}`)
                                  .join(" · ")}
                              </p>
                            ) : null}
                            <p className="font-mono text-[10px] text-outline">
                              {formatDateTime(exception.created_at)}
                              {exception.resolution_note
                                ? ` · ${exception.resolution_note}`
                                : ""}
                            </p>
                          </div>
                          {canEdit && exception.status === "open" ? (
                            <button
                              type="button"
                              className="btn-secondary shrink-0 px-space-md py-1.5 text-label-md"
                              onClick={() => openResolve(exception)}
                            >
                              <Icon name="task_alt" className="text-[16px]" /> Resolve
                            </button>
                          ) : null}
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </>
            )}
          </section>
        </div>
      ) : null}

      <Modal
        open={createOpen}
        onClose={() => {
          setCreateOpen(false);
          setBatchName("");
        }}
        title="New intake batch"
        description={
          selectedExam
            ? `Scripts are checked against rubric v${selectedExam.rubric_version} of ${selectedExam.title}.`
            : undefined
        }
        footer={
          <>
            <button
              type="button"
              className="btn-secondary px-space-md py-1.5 text-label-md"
              onClick={() => {
                setCreateOpen(false);
                setBatchName("");
              }}
            >
              Cancel
            </button>
            <button
              type="button"
              className="btn-primary px-space-md py-1.5 text-label-md"
              onClick={() => createBatch.mutate(batchName.trim())}
              disabled={createBatch.isPending || batchName.trim().length === 0}
            >
              {createBatch.isPending ? (
                <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" />
              ) : null}
              Create batch
            </button>
          </>
        }
      >
        <label className="flex flex-col gap-1 text-label-md text-on-surface-variant">
          Batch name
          <input
            className="field"
            value={batchName}
            onChange={(event) => setBatchName(event.target.value)}
            placeholder="Midterm intake · Set A"
            autoFocus
          />
        </label>
      </Modal>

      <Modal
        open={Boolean(editScript)}
        onClose={() => {
          setEditScript(null);
          setEditError(null);
        }}
        title="Edit candidate mapping"
        description="Correct the candidate details before the batch is submitted."
        footer={
          <>
            <button
              type="button"
              className="btn-secondary px-space-md py-1.5 text-label-md"
              onClick={() => {
                setEditScript(null);
                setEditError(null);
              }}
            >
              Cancel
            </button>
            <button
              type="button"
              className="btn-primary px-space-md py-1.5 text-label-md"
              onClick={saveEdit}
              disabled={updateScript.isPending}
            >
              {updateScript.isPending ? (
                <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" />
              ) : null}
              Save mapping
            </button>
          </>
        }
      >
        <div className="grid grid-cols-2 gap-space-md">
          <label className="col-span-2 flex flex-col gap-1 text-label-md text-on-surface-variant">
            Student name
            <input
              className="field"
              value={editForm.studentName}
              onChange={(event) =>
                setEditForm((previous) => ({ ...previous, studentName: event.target.value }))
              }
            />
          </label>
          <label className="flex flex-col gap-1 text-label-md text-on-surface-variant">
            Roll number
            <input
              className="field font-mono"
              value={editForm.studentRoll}
              onChange={(event) =>
                setEditForm((previous) => ({ ...previous, studentRoll: event.target.value }))
              }
            />
          </label>
          <label className="flex flex-col gap-1 text-label-md text-on-surface-variant">
            Page count
            <input
              className="field font-mono"
              inputMode="numeric"
              value={editForm.pageCount}
              onChange={(event) =>
                setEditForm((previous) => ({ ...previous, pageCount: event.target.value }))
              }
            />
          </label>
          <label className="col-span-2 flex flex-col gap-1 text-label-md text-on-surface-variant">
            Missing pages
            <input
              className="field font-mono"
              value={editForm.missingPages}
              placeholder="2, 5-7"
              onChange={(event) =>
                setEditForm((previous) => ({ ...previous, missingPages: event.target.value }))
              }
            />
          </label>
          {editError ? (
            <p className="col-span-2 rounded border border-critical-border bg-critical-bg px-space-sm py-1.5 text-body-sm text-critical-fg">
              {editError}
            </p>
          ) : null}
        </div>
      </Modal>

      <Modal
        open={Boolean(deleteTarget)}
        onClose={() => setDeleteTarget(null)}
        title="Remove script from batch"
        description="The draft mapping and its uploaded file record are removed. This is not possible after submission."
        footer={
          <>
            <button
              type="button"
              className="btn-secondary px-space-md py-1.5 text-label-md"
              onClick={() => setDeleteTarget(null)}
            >
              Cancel
            </button>
            <button
              type="button"
              className="btn-destructive px-space-md py-1.5 text-label-md"
              onClick={() => deleteTarget && deleteScript.mutate(deleteTarget.id)}
              disabled={deleteScript.isPending}
            >
              {deleteScript.isPending ? (
                <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" />
              ) : null}
              Remove script
            </button>
          </>
        }
      />

      <Modal
        open={Boolean(resolveTarget)}
        onClose={() => {
          setResolveTarget(null);
          setResolutionNote("");
          setResolveError(null);
        }}
        title="Resolve exception"
        description={resolveTarget ? resolveTarget.message : undefined}
        footer={
          <>
            <button
              type="button"
              className="btn-secondary px-space-md py-1.5 text-label-md"
              onClick={() => {
                setResolveTarget(null);
                setResolutionNote("");
                setResolveError(null);
              }}
            >
              Cancel
            </button>
            <button
              type="button"
              className="btn-primary px-space-md py-1.5 text-label-md"
              onClick={() =>
                resolveTarget &&
                resolveException.mutate({
                  exceptionId: resolveTarget.id,
                  note: resolutionNote.trim(),
                })
              }
              disabled={resolveException.isPending || resolutionNote.trim().length < 3}
            >
              {resolveException.isPending ? (
                <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" />
              ) : null}
              Resolve exception
            </button>
          </>
        }
      >
        <label className="flex flex-col gap-1 text-label-md text-on-surface-variant">
          Resolution note
          <textarea
            className="field"
            rows={3}
            value={resolutionNote}
            onChange={(event) => setResolutionNote(event.target.value)}
            placeholder="What was checked, corrected or waived?"
          />
        </label>
        <p className="mt-1 text-label-sm text-outline">At least 3 characters. Stored in the audit trail.</p>
        {resolveError ? (
          <p className="mt-space-sm rounded border border-critical-border bg-critical-bg px-space-sm py-1.5 text-body-sm text-critical-fg">
            {resolveError}
          </p>
        ) : null}
      </Modal>
    </PageContainer>
  );
}

function BatchStat({
  label,
  value,
  tone,
}: {
  label: string;
  value: number;
  tone?: "review";
}) {
  return (
    <div className="flex flex-col p-space-md">
      <span className="text-label-sm uppercase tracking-wider text-outline">{label}</span>
      <span
        className={`mt-1 font-mono text-headline-sm font-semibold tnum ${
          tone === "review" ? "text-review-fg" : "text-primary"
        }`}
      >
        {value}
      </span>
    </div>
  );
}
