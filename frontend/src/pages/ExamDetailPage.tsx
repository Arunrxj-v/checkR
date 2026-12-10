import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";

import { useAuth } from "@/auth/AuthContext";
import { useCrumbs } from "@/components/layout/AppShell";
import { PageContainer } from "@/components/layout/PageHeader";
import { QuestionFormModal, type QuestionFormValues } from "@/components/exams/QuestionForm";
import { RubricExtractionReview } from "@/components/exams/RubricExtractionReview";
import { UploadModal } from "@/components/submissions/UploadModal";
import { EmptyState } from "@/components/ui/EmptyState";
import { Icon } from "@/components/ui/Icon";
import { Modal } from "@/components/ui/Modal";
import { ProgressBar } from "@/components/ui/ProgressBar";
import { Skeleton, Spinner } from "@/components/ui/Spinner";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { useToast } from "@/components/ui/Toaster";
import { examApi, extractionApi, submissionApi, systemApi } from "@/lib/api";
import { formatDate, formatDateTime } from "@/lib/format";
import {
  canExtractRubric,
  extractionIsActive,
  extractionStatusLabel,
  replacementErrorFrom,
} from "@/lib/extraction";
import {
  canLockRubric,
  canManageExams,
  canReview,
  canSeeMarks,
  canUploadPapers,
  canViewBatches,
} from "@/lib/navigation";
import {
  examLabel,
  examTone,
  isProcessing,
  rubricLabel,
  rubricTone,
  submissionLabel,
  submissionTone,
} from "@/lib/status";
import type {
  Exam,
  ExamStatus,
  PaperKind,
  Question,
  RubricDraft,
  RubricExtraction,
  Submission,
} from "@/lib/types";

import { errorText } from "./ExamsPage";

const PAPER_LABELS: Record<PaperKind, string> = {
  question_paper: "Question paper",
  answer_key: "Answer key",
};

const PAPER_ACCEPT = ".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg";

export function ExamDetailPage() {
  const { examId = "" } = useParams();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { notify } = useToast();
  const { user } = useAuth();
  const role = user?.role;
  const canManage = canManageExams(role);
  const canReviewExam = canReview(role);
  const marksVisible = canSeeMarks(role);
  const canViewBatch = canViewBatches(role);
  const canLock = canLockRubric(role);
  const canPapers = canUploadPapers(role);
  const legacyUpload = role === "admin";

  const [editing, setEditing] = useState<Question | null>(null);
  const [questionModalOpen, setQuestionModalOpen] = useState(false);
  const [editDetailsOpen, setEditDetailsOpen] = useState(false);
  const [uploadOpen, setUploadOpen] = useState(false);
  const [deleteTarget, setDeleteTarget] = useState<Question | null>(null);
  const [rubricError, setRubricError] = useState<string | null>(null);
  const [paperError, setPaperError] = useState<string | null>(null);
  const [paperFiles, setPaperFiles] = useState<Record<PaperKind, File | null>>({
    question_paper: null,
    answer_key: null,
  });
  const [paperInputVersion, setPaperInputVersion] = useState(0);
  const [extractionId, setExtractionId] = useState<string | null>(null);
  const [extractionOpen, setExtractionOpen] = useState(false);
  const [applyError, setApplyError] = useState<unknown>(null);

  const examQuery = useQuery({
    queryKey: ["exam", examId],
    queryFn: () => examApi.get(examId),
    enabled: Boolean(examId),
  });

  const statsQuery = useQuery({
    queryKey: ["exam-stats", examId],
    queryFn: () => examApi.stats(examId),
    enabled: Boolean(examId) && marksVisible,
    refetchInterval: 10_000,
  });

  const submissionsQuery = useQuery({
    queryKey: ["submissions", { examId }],
    queryFn: () => submissionApi.list({ exam_id: examId, limit: 100 }),
    enabled: Boolean(examId) && marksVisible,
    refetchInterval: (query) => {
      const items = query.state.data?.items ?? [];
      return items.some((s: Submission) => isProcessing(s.status)) ? 4_000 : false;
    },
  });

  const papersQuery = useQuery({
    queryKey: ["exam-papers", examId],
    queryFn: ({ signal }) => examApi.papers(examId, signal),
    enabled: Boolean(examId) && canPapers,
  });

  const settingsQuery = useQuery({
    queryKey: ["settings"],
    queryFn: ({ signal }) => systemApi.settings(signal),
    enabled: canManage,
    staleTime: 30_000,
  });
  const aiStatus = settingsQuery.data?.ai?.status;
  const aiAvailable =
    aiStatus == null
      ? null
      : !["unavailable", "error", "model_not_installed", "inference_error"].includes(aiStatus);

  const extractionHistoryQuery = useQuery({
    queryKey: ["extractions", examId],
    queryFn: ({ signal }) => extractionApi.list(examId, signal),
    enabled: Boolean(examId) && canManage,
  });

  const extractionQuery = useQuery({
    queryKey: ["extraction", examId, extractionId],
    queryFn: ({ signal }) => extractionApi.get(examId, extractionId!, signal),
    enabled: Boolean(examId && extractionId),
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status && extractionIsActive(status) ? 2_000 : false;
    },
  });

  const latestExtraction: RubricExtraction | null =
    extractionQuery.data ?? extractionHistoryQuery.data?.[0] ?? null;

  const exam = examQuery.data;

  useCrumbs([{ label: "Examinations", to: "/exams" }, { label: exam?.title ?? "Examination" }], [exam?.title]);

  const saveQuestion = useMutation({
    mutationFn: async (values: QuestionFormValues) => {
      if (editing) return examApi.updateQuestion(editing.id, values);
      return examApi.createQuestion(examId, { ...values, order_index: exam?.questions.length ?? 0 });
    },
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["exam", examId] });
      void queryClient.invalidateQueries({ queryKey: ["exam-stats", examId] });
      notify(editing ? "Question updated" : "Question added", { tone: "verified" });
      setQuestionModalOpen(false);
      setEditing(null);
    },
    onError: (err) => notify("Could not save question", { tone: "critical", detail: errorText(err) }),
  });

  const deleteQuestion = useMutation({
    mutationFn: (questionId: string) => examApi.removeQuestion(questionId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["exam", examId] });
      void queryClient.invalidateQueries({ queryKey: ["exam-stats", examId] });
      notify("Question removed", { tone: "neutral" });
      setDeleteTarget(null);
    },
    onError: (err) => notify("Could not remove question", { tone: "critical", detail: errorText(err) }),
  });

  const updateExam = useMutation({
    mutationFn: (payload: Parameters<typeof examApi.update>[1]) => examApi.update(examId, payload),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: ["exam", examId] });
      void queryClient.invalidateQueries({ queryKey: ["exams"] });
      notify("Examination updated", { tone: "verified" });
      setEditDetailsOpen(false);
    },
    onError: (err) => notify("Could not update examination", { tone: "critical", detail: errorText(err) }),
  });

  const lockRubric = useMutation({
    mutationFn: () => examApi.lockRubric(examId),
    onSuccess: (version) => {
      setRubricError(null);
      void queryClient.invalidateQueries({ queryKey: ["exam", examId] });
      void queryClient.invalidateQueries({ queryKey: ["exams"] });
      notify(`Rubric locked at version ${version.version}`, {
        tone: "verified",
        detail: "Question editing is now frozen. Create a new version to make changes.",
      });
    },
    onError: (err) => {
      const detail = errorText(err);
      setRubricError(detail);
      notify("Could not lock the rubric", { tone: "critical", detail });
    },
  });

  const newRubricVersion = useMutation({
    mutationFn: () => examApi.newRubricVersion(examId),
    onSuccess: (version) => {
      setRubricError(null);
      void queryClient.invalidateQueries({ queryKey: ["exam", examId] });
      void queryClient.invalidateQueries({ queryKey: ["exams"] });
      notify(`Draft rubric version ${version.version} created`, {
        tone: "verified",
        detail: "The previous snapshot is kept as superseded.",
      });
    },
    onError: (err) => {
      const detail = errorText(err);
      setRubricError(detail);
      notify("Could not create a new rubric version", { tone: "review", detail });
    },
  });

  const uploadPaper = useMutation({
    mutationFn: ({ kind, file }: { kind: PaperKind; file: File }) =>
      examApi.uploadPaper(examId, kind, file),
    onSuccess: (result) => {
      setPaperError(null);
      setPaperFiles((prev) => ({ ...prev, [result.kind]: null }));
      setPaperInputVersion((value) => value + 1);
      void queryClient.invalidateQueries({ queryKey: ["exam-papers", examId] });
      void queryClient.invalidateQueries({ queryKey: ["exam", examId] });
      notify(`${PAPER_LABELS[result.kind]} uploaded`, {
        tone: "verified",
        detail: result.filename ?? undefined,
      });
    },
    onError: (err) => {
      const detail = errorText(err);
      setPaperError(detail);
      notify("Could not upload paper", { tone: "critical", detail });
    },
  });

  const startExtraction = useMutation({
    mutationFn: () => extractionApi.start(examId),
    onSuccess: (extraction) => {
      setExtractionId(extraction.id);
      setExtractionOpen(false);
      void queryClient.invalidateQueries({ queryKey: ["extractions", examId] });
      notify("Rubric extraction queued", {
        tone: "info",
        detail: "The worker is reading the official papers. You will review the draft before applying it.",
      });
    },
    onError: (err) =>
      notify("Could not start extraction", { tone: "critical", detail: errorText(err) }),
  });

  const applyExtraction = useMutation({
    mutationFn: async ({
      draft,
      acceptWarnings,
      replaceExisting,
    }: {
      draft: RubricDraft;
      acceptWarnings: boolean;
      replaceExisting: boolean;
    }) => {
      if (!latestExtraction) throw new Error("Extraction draft is not loaded.");
      await extractionApi.update(examId, latestExtraction.id, draft);
      return extractionApi.apply(examId, latestExtraction.id, {
        accept_warnings: acceptWarnings,
        replace_existing: replaceExisting,
      });
    },
    onSuccess: () => {
      setApplyError(null);
      setExtractionOpen(false);
      setExtractionId(null);
      void queryClient.invalidateQueries({ queryKey: ["exam", examId] });
      void queryClient.invalidateQueries({ queryKey: ["exam-papers", examId] });
      void queryClient.invalidateQueries({ queryKey: ["exams"] });
      void queryClient.invalidateQueries({ queryKey: ["extractions", examId] });
      notify("Rubric draft applied", {
        tone: "verified",
        detail: "Questions are in the normal editor. The rubric remains unlocked.",
      });
    },
    onError: (err) => {
      setApplyError(err);
      // A structured replacement blocker is rendered inline with safe actions,
      // not as a generic toast.
      if (!replacementErrorFrom(err)) {
        notify("Could not apply extraction", { tone: "critical", detail: errorText(err) });
      }
    },
  });

  const discardExtraction = useMutation({
    mutationFn: async () => {
      if (!latestExtraction) return;
      await extractionApi.discard(examId, latestExtraction.id);
    },
    onSuccess: () => {
      setExtractionOpen(false);
      setExtractionId(null);
      void queryClient.invalidateQueries({ queryKey: ["extractions", examId] });
      notify("Extraction draft discarded", { tone: "neutral" });
    },
    onError: (err) =>
      notify("Could not discard extraction", { tone: "critical", detail: errorText(err) }),
  });

  const rubricLocked = exam?.rubric_status === "locked";
  const canEditQuestions = canManage && !rubricLocked;
  const extractionGate = canExtractRubric({
    role,
    hasQuestionPaper: Boolean(exam?.has_question_paper),
    rubricLocked,
    aiAvailable,
  });

  const totalCriteriaMarks = useMemo(
    () => (exam?.questions ?? []).reduce((sum, q) => sum + q.criteria.reduce((s, c) => s + c.max_marks, 0), 0),
    [exam],
  );

  if (examQuery.isLoading) {
    return (
      <PageContainer>
        <Skeleton className="h-16 w-full" />
        <Skeleton className="h-24 w-full" />
        <Skeleton className="h-96 w-full" />
      </PageContainer>
    );
  }

  if (examQuery.isError || !exam) {
    return (
      <PageContainer>
        <EmptyState
          icon="error"
          title="Examination unavailable"
          description={errorText(examQuery.error)}
          action={
            <Link to="/exams" className="btn-secondary px-space-md py-1.5  text-label-md">
              Back to examinations
            </Link>
          }
        />
      </PageContainer>
    );
  }

  const stats = statsQuery.data;
  const submissions = submissionsQuery.data?.items ?? [];

  return (
    <PageContainer>
      {/* Header */}
      <div className="flex flex-col gap-space-md border-b border-outline-variant pb-space-md lg:flex-row lg:items-end lg:justify-between">
        <div className="min-w-0">
          <div className="flex items-center gap-space-sm">
            <h1 className="truncate font-display text-headline-lg font-semibold tracking-tight text-primary">
              {exam.title}
            </h1>
            <StatusBadge tone={examTone(exam.status)} label={examLabel(exam.status)} />
          </div>
          <p className="mt-0.5  text-body-md text-on-surface-variant">
            {exam.subject}
            {exam.subject_code ? <span className="font-mono"> · {exam.subject_code}</span> : null}
            {exam.semester ? ` · ${exam.semester}` : ""}
            {exam.exam_date ? ` · ${formatDate(exam.exam_date)}` : ""}
            {exam.duration_minutes ? ` · ${exam.duration_minutes} min` : ""}
          </p>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-space-sm">
          {canManage ? (
            <button type="button" className="btn-secondary px-space-md py-1.5  text-label-md" onClick={() => setEditDetailsOpen(true)}>
              <Icon name="edit" className="text-[16px]" /> Edit details
            </button>
          ) : null}
          {canViewBatch ? (
            <Link
              to={`/batches?exam=${exam.id}`}
              className="btn-secondary px-space-md py-1.5  text-label-md"
            >
              <Icon name="inventory_2" className="text-[16px]" /> Batches
            </Link>
          ) : null}
          {legacyUpload ? (
            <button type="button" className="btn-secondary px-space-md py-1.5  text-label-md" onClick={() => setUploadOpen(true)} disabled={exam.questions.length === 0}>
              <Icon name="upload_file" className="text-[16px]" /> Upload scripts
            </button>
          ) : null}
          {canReviewExam ? (
            <button
              type="button"
              className="btn-primary px-space-md py-1.5  text-label-md"
              onClick={() => navigate(`/evaluation?exam=${exam.id}`)}
              disabled={(stats?.pending_review_count ?? 0) === 0 && (stats?.in_review_count ?? 0) === 0}
            >
              <Icon name="check_box" className="text-[16px]" /> Start evaluation
            </button>
          ) : null}
        </div>
      </div>

      {/* Metrics */}
      {marksVisible ? (
        <div className="grid grid-cols-2 divide-y divide-outline-variant rounded border border-outline-variant bg-surface-container-lowest lg:grid-cols-4 lg:divide-x lg:divide-y-0">
          <Metric label="Questions" value={exam.questions.length} />
          <Metric label="Total Marks" value={exam.total_marks.toFixed(0)} />
          <Metric label="Scripts" value={stats?.submission_count ?? 0} />
          <Metric label="Pending Review" value={stats?.pending_review_count ?? 0} />
        </div>
      ) : (
        <div className="grid grid-cols-2 divide-y divide-outline-variant rounded border border-outline-variant bg-surface-container-lowest lg:grid-cols-4 lg:divide-x lg:divide-y-0">
          <Metric label="Questions" value={exam.questions.length} />
          <Metric label="Rubric" value={rubricLabel(exam.rubric_status)} />
          <Metric label="Version" value={exam.rubric_version || "—"} />
          <Metric
            label="Official papers"
            value={`${(exam.has_question_paper ? 1 : 0) + (exam.has_answer_key ? 1 : 0)}/2`}
          />
        </div>
      )}

      {/* Rubric governance and official papers */}
      <div className="grid grid-cols-1 gap-space-lg lg:grid-cols-2">
        <section className="flex flex-col rounded border border-outline-variant bg-surface-container-lowest">
          <div className="flex items-center justify-between gap-space-sm border-b border-outline-variant px-space-md py-space-sm">
            <h2 className=" text-label-md font-semibold uppercase tracking-wider text-primary">
              Rubric Governance
            </h2>
            <StatusBadge
              tone={rubricTone(exam.rubric_status)}
              label={rubricLabel(exam.rubric_status)}
              dot
            />
          </div>
          <div className="flex flex-col gap-space-md p-space-md">
            <div className="grid grid-cols-3 divide-x divide-outline-variant">
              <GovernanceStat label="Version" value={exam.rubric_version ? `v${exam.rubric_version}` : "—"} />
              <GovernanceStat label="Locked" value={exam.locked_at ? formatDateTime(exam.locked_at) : "Not locked"} />
              <GovernanceStat label="Questions" value={String(exam.questions.length)} />
            </div>

            {rubricError ? (
              <div className="flex items-start gap-space-sm rounded border border-critical-border bg-critical-bg px-space-sm py-1.5 text-body-sm text-critical-fg">
                <Icon name="error" className="mt-0.5 text-[16px]" />
                <span>{rubricError}</span>
              </div>
            ) : null}

            {canLock ? (
              <div className="flex flex-wrap items-center gap-space-sm">
                <button
                  type="button"
                  className="btn-primary px-space-md py-1.5 text-label-md"
                  onClick={() => lockRubric.mutate()}
                  disabled={lockRubric.isPending || rubricLocked}
                  title={
                    rubricLocked
                      ? "This rubric is already locked."
                      : "Snapshot the questions and marking scheme for this batch."
                  }
                >
                  {lockRubric.isPending ? (
                    <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" />
                  ) : (
                    <Icon name="lock" className="text-[16px]" />
                  )}
                  {rubricLocked ? "Rubric locked" : "Lock rubric"}
                </button>
                {rubricLocked ? (
                  <button
                    type="button"
                    className="btn-secondary px-space-md py-1.5 text-label-md"
                    onClick={() => newRubricVersion.mutate()}
                    disabled={newRubricVersion.isPending}
                    title="Create the next draft version. Blocked while a batch is in progress."
                  >
                    {newRubricVersion.isPending ? (
                      <Spinner className="h-3.5 w-3.5" />
                    ) : (
                      <Icon name="lock_open" className="text-[16px]" />
                    )}
                    New version
                  </button>
                ) : null}
              </div>
            ) : (
              <p className=" text-body-sm text-on-surface-variant">
                The examination cell locks the rubric before intake. Question editing is
                {rubricLocked ? " disabled while this version is locked." : " currently open."}
              </p>
            )}

            <p className=" text-label-sm text-outline">
              {rubricLocked
                ? "Locked rubrics are immutable. A new version is required to change questions or criteria; batches in flight block that action."
                : "Locking snapshots the live questions and marking criteria. Batches can only be created against a locked rubric."}
            </p>
          </div>
        </section>

        <section className="flex flex-col rounded border border-outline-variant bg-surface-container-lowest">
          <div className="flex items-center justify-between gap-space-sm border-b border-outline-variant px-space-md py-space-sm">
            <h2 className=" text-label-md font-semibold uppercase tracking-wider text-primary">
              Official Papers
            </h2>
            <span className="font-mono text-label-sm text-outline">Originals retained</span>
          </div>
          <div className="flex flex-col gap-space-md p-space-md">
            {paperError ? (
              <div className="flex items-start gap-space-sm rounded border border-critical-border bg-critical-bg px-space-sm py-1.5 text-body-sm text-critical-fg">
                <Icon name="error" className="mt-0.5 text-[16px]" />
                <span>{paperError}</span>
              </div>
            ) : null}

            {(Object.keys(PAPER_LABELS) as PaperKind[]).map((kind) => {
              const paper = papersQuery.data?.[kind];
              const file = paperFiles[kind];
              return (
                <div key={kind} className="flex flex-col gap-space-xs rounded border border-outline-variant px-space-sm py-space-sm">
                  <div className="flex items-center justify-between gap-space-sm">
                    <div className="flex items-center gap-space-sm">
                      <Icon
                        name={paper?.uploaded ? "description" : "note_add"}
                        className={`text-[16px] ${paper?.uploaded ? "text-verified-fg" : "text-outline"}`}
                      />
                      <span className="text-body-sm font-medium text-on-surface">
                        {PAPER_LABELS[kind]}
                      </span>
                    </div>
                    <StatusBadge
                      tone={paper?.uploaded ? "verified" : "neutral"}
                      label={paper?.uploaded ? "Uploaded" : "Not uploaded"}
                      dot
                    />
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-space-sm">
                    <span className="min-w-0 truncate font-mono text-label-sm text-on-surface-variant">
                      {paper?.filename ?? "No official file on record"}
                    </span>
                    {canPapers ? (
                      <div className="flex shrink-0 items-center gap-space-xs">
                        <input
                          key={`${kind}-${paperInputVersion}`}
                          id={`paper-${kind}`}
                          type="file"
                          accept={PAPER_ACCEPT}
                          className="hidden"
                          onChange={(event) =>
                            setPaperFiles((prev) => ({
                              ...prev,
                              [kind]: event.target.files?.[0] ?? null,
                            }))
                          }
                        />
                        <label
                          htmlFor={`paper-${kind}`}
                          className="btn-secondary cursor-pointer px-space-sm py-1 text-label-md"
                        >
                          Choose file
                        </label>
                        <button
                          type="button"
                          className="btn-primary px-space-sm py-1 text-label-md"
                          disabled={!file || uploadPaper.isPending}
                          onClick={() => file && uploadPaper.mutate({ kind, file })}
                        >
                          {uploadPaper.isPending ? (
                            <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" />
                          ) : null}
                          {paper?.uploaded ? "Replace" : "Upload"}
                        </button>
                      </div>
                    ) : null}
                  </div>
                  {file ? (
                    <span className="truncate font-mono text-label-sm text-secondary">{file.name}</span>
                  ) : null}
                </div>
              );
            })}
          </div>

          {canManage ? (
          <div className="border-t border-outline-variant p-space-md">
            <div className="flex flex-wrap items-start justify-between gap-space-sm">
              <div>
                <h3 className="text-label-md font-semibold text-primary">Extract questions</h3>
                <p className="mt-1 text-body-sm text-on-surface-variant">
                  Read the official question paper and answer key into a reviewable draft.
                  Nothing is applied or locked automatically.
                </p>
              </div>
              <button
                type="button"
                className="btn-primary px-space-md py-1.5 text-label-md"
                onClick={() => startExtraction.mutate()}
                disabled={!extractionGate.enabled || startExtraction.isPending || Boolean(latestExtraction && extractionIsActive(latestExtraction.status))}
                title={extractionGate.reason ?? "Extract a draft rubric from the official papers"}
              >
                {startExtraction.isPending ? (
                  <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" />
                ) : (
                  <Icon name="auto_awesome" className="text-[16px]" />
                )}
                {latestExtraction?.status === "draft_ready" ? "Extract again" : "Extract questions"}
              </button>
            </div>

            {extractionGate.reason ? (
              <p className="mt-2 text-label-sm text-outline">{extractionGate.reason}</p>
            ) : null}

            {latestExtraction ? (
              <div className="mt-3 flex flex-wrap items-center gap-space-sm rounded border border-outline-variant bg-surface-container-low px-space-sm py-2 text-body-sm">
                <StatusBadge
                  tone={
                    latestExtraction.status === "failed"
                      ? "critical"
                      : latestExtraction.status === "draft_ready"
                        ? "review"
                        : latestExtraction.status === "applied"
                          ? "verified"
                          : "info"
                  }
                  label={extractionStatusLabel(latestExtraction.status)}
                  dot
                />
                <span className="font-mono text-label-sm text-outline">
                  {latestExtraction.provider ?? "—"} · {latestExtraction.model ?? "—"}
                </span>
                {latestExtraction.confidence != null ? (
                  <span className="font-mono text-label-sm text-outline">
                    confidence {Math.round(latestExtraction.confidence * 100)}%
                  </span>
                ) : null}
                {extractionIsActive(latestExtraction.status) ? <Spinner className="h-3.5 w-3.5" /> : null}
                {latestExtraction.status === "draft_ready" ? (
                  <button
                    type="button"
                    className="btn-secondary px-space-sm py-1 text-label-md"
                    onClick={() => setExtractionOpen(true)}
                  >
                    Review draft
                  </button>
                ) : null}
                {latestExtraction.status === "failed" ? (
                  <span className="text-critical-fg">{latestExtraction.error}</span>
                ) : null}
              </div>
            ) : null}
          </div>
          ) : null}
        </section>
      </div>

      <RubricExtractionReview
        open={extractionOpen}
        extraction={latestExtraction}
        hasExistingQuestions={exam.questions.length > 0}
        pending={applyExtraction.isPending || discardExtraction.isPending}
        applyError={applyError}
        onClearApplyError={() => setApplyError(null)}
        onClose={() => {
          setExtractionOpen(false);
          setApplyError(null);
        }}
        onApply={(draft, options) => {
          setApplyError(null);
          applyExtraction.mutate({
            draft,
            acceptWarnings: options.acceptWarnings,
            replaceExisting: options.replaceExisting,
          });
        }}
        onDiscard={() => {
          setApplyError(null);
          discardExtraction.mutate();
        }}
      />

      {marksVisible && totalCriteriaMarks !== exam.total_marks && exam.questions.length > 0 ? (
        <div className="flex items-center gap-space-sm rounded border border-review-border bg-review-bg px-space-md py-2  text-body-sm text-review-fg">
          <Icon name="warning" className="text-[16px]" />
          Marking criteria total ({totalCriteriaMarks.toFixed(1)}) does not match the examination total (
          {exam.total_marks.toFixed(1)}). Review the scheme before evaluating.
        </div>
      ) : null}

      <div
        className={`grid grid-cols-1 gap-space-lg ${
          marksVisible ? "xl:grid-cols-[minmax(0,1fr)_420px]" : ""
        }`}
      >
        {/* Questions & marking scheme */}
        <div className="flex flex-col rounded border border-outline-variant bg-surface-container-lowest">
          <div className="flex items-center justify-between border-b border-outline-variant px-space-md py-space-sm">
            <h2 className=" text-label-md font-semibold uppercase tracking-wider text-primary">
              Questions &amp; Marking Scheme
            </h2>
            {canManage ? (
              <button
                type="button"
                className="btn-secondary px-space-sm py-1  text-label-md"
                onClick={() => {
                  setEditing(null);
                  setQuestionModalOpen(true);
                }}
                disabled={!canEditQuestions}
                title={
                  rubricLocked
                    ? "The rubric is locked. Create a new version before editing questions."
                    : "Add a question"
                }
              >
                <Icon name="add" className="text-[16px]" /> Add question
              </button>
            ) : null}
          </div>

          {exam.questions.length === 0 ? (
            <div className="p-space-md">
              <EmptyState
                icon="quiz"
                title="No questions yet"
                description={
                  rubricLocked
                    ? "This rubric version has no questions. Create a new version to edit it."
                    : "Add the paper's questions and the criteria the AI should score against."
                }
                action={
                  canManage && canEditQuestions ? (
                    <button
                      type="button"
                      className="btn-primary px-space-md py-1.5  text-label-md"
                      onClick={() => {
                        setEditing(null);
                        setQuestionModalOpen(true);
                      }}
                    >
                      Add first question
                    </button>
                  ) : undefined
                }
              />
            </div>
          ) : (
            <ul className="divide-y divide-outline-variant">
              {[...exam.questions]
                .sort((a, b) => a.order_index - b.order_index || a.number - b.number)
                .map((question) => {
                  const criteriaTotal = question.criteria.reduce((s, c) => s + c.max_marks, 0);
                  const mismatch = Math.abs(criteriaTotal - question.max_marks) > 0.01;
                  return (
                    <li key={question.id} className="flex flex-col gap-space-sm p-space-md">
                      <div className="flex items-start justify-between gap-space-md">
                        <div className="min-w-0">
                          <div className="flex items-center gap-space-sm">
                            <span className="rounded border border-outline-variant bg-surface-container-low px-1.5 py-0.5 font-mono text-label-sm font-semibold text-primary">
                              {question.label ?? `Q${question.number}`}
                            </span>
                            <span className=" text-label-sm uppercase tracking-wide text-outline">
                              {question.question_type.replace(/_/g, " ")}
                            </span>
                          </div>
                          <p className="mt-1  text-body-md text-on-surface">{question.text}</p>
                        </div>
                        <div className="flex shrink-0 flex-col items-end gap-space-xs">
                          {marksVisible ? (
                            <span className="font-mono tnum text-label-md text-primary">Max {question.max_marks.toFixed(1)}</span>
                          ) : null}
                          <div className="flex items-center gap-1">
                            {canManage ? (
                              <>
                                <button
                                  type="button"
                                  aria-label="Edit question"
                                  className="rounded p-1 text-outline transition-colors hover:bg-surface-container-low hover:text-on-surface disabled:cursor-not-allowed disabled:opacity-40"
                                  disabled={!canEditQuestions}
                                  title={
                                    rubricLocked
                                      ? "The rubric is locked."
                                      : "Edit question"
                                  }
                                  onClick={() => {
                                    setEditing(question);
                                    setQuestionModalOpen(true);
                                  }}
                                >
                                  <Icon name="edit" className="text-[16px]" />
                                </button>
                                <button
                                  type="button"
                                  aria-label="Delete question"
                                  className="rounded p-1 text-outline transition-colors hover:bg-critical-bg hover:text-critical disabled:cursor-not-allowed disabled:opacity-40"
                                  disabled={!canEditQuestions}
                                  title={
                                    rubricLocked
                                      ? "The rubric is locked."
                                      : "Delete question"
                                  }
                                  onClick={() => setDeleteTarget(question)}
                                >
                                  <Icon name="delete" className="text-[16px]" />
                                </button>
                              </>
                            ) : null}
                          </div>
                        </div>
                      </div>

                      {question.criteria.length > 0 ? (
                        <div className="rounded border border-outline-variant">
                          <div className="flex items-center justify-between border-b border-outline-variant bg-surface-container-low px-space-sm py-1">
                            <span className=" text-label-sm font-semibold uppercase tracking-wider text-outline">
                              Criteria
                            </span>
                            {marksVisible ? (
                              <span className={`font-mono text-label-sm ${mismatch ? "text-review-fg" : "text-verified-fg"}`}>
                                Σ {criteriaTotal.toFixed(1)} / {question.max_marks.toFixed(1)}
                              </span>
                            ) : null}
                          </div>
                          <ul className="divide-y divide-outline-variant">
                            {question.criteria.map((criterion) => (
                              <li key={criterion.id} className="flex items-center justify-between gap-space-sm px-space-sm py-1.5">
                                <span className="min-w-0 truncate  text-body-sm text-on-surface-variant">
                                  {criterion.name}
                                  {criterion.description ? (
                                    <span className="text-outline"> — {criterion.description}</span>
                                  ) : null}
                                </span>
                                <span className="shrink-0 font-mono tnum text-label-sm text-on-surface">
                                  {marksVisible ? criterion.max_marks.toFixed(1) : null}
                                </span>
                              </li>
                            ))}
                          </ul>
                        </div>
                      ) : (
                        <p className="rounded border border-review-border bg-review-bg px-space-sm py-1.5  text-body-sm text-review-fg">
                          <Icon name="warning" className="mr-1 text-[14px] align-[-2px]" />
                          No criteria defined — the AI will score against the question alone. Add criteria for
                          precise, auditable marks.
                        </p>
                      )}
                    </li>
                  );
                })}
            </ul>
          )}
        </div>

        {/* Answer sheets */}
        {marksVisible ? (
          <div className="flex flex-col rounded border border-outline-variant bg-surface-container-lowest">
            <div className="flex items-center justify-between border-b border-outline-variant px-space-md py-space-sm">
              <h2 className=" text-label-md font-semibold uppercase tracking-wider text-primary">
                Answer Sheets
              </h2>
              {legacyUpload ? (
                <button type="button" className="btn-secondary px-space-sm py-1  text-label-md" onClick={() => setUploadOpen(true)} disabled={exam.questions.length === 0}>
                  <Icon name="add" className="text-[16px]" /> Upload
                </button>
              ) : null}
            </div>

          {submissionsQuery.isLoading ? (
            <div className="flex flex-col gap-space-sm p-space-md">
              {Array.from({ length: 3 }).map((_, i) => (
                <Skeleton key={i} className="h-12 w-full" />
              ))}
            </div>
          ) : submissions.length === 0 ? (
            <div className="p-space-md">
              <EmptyState
                icon="description"
                title="No scripts uploaded"
                description={
                  exam.questions.length === 0
                    ? "Add at least one question before uploading scripts."
                    : legacyUpload
                      ? "Upload candidate answer sheets to begin automated processing."
                      : "Scripts enter through the batch intake desk. Open Batches to add candidates against the locked rubric."
                }
                action={
                  canViewBatch ? (
                    <Link
                      to={`/batches?exam=${exam.id}`}
                      className="btn-secondary px-space-md py-1.5  text-label-md"
                    >
                      Open batches
                    </Link>
                  ) : undefined
                }
              />
            </div>
          ) : (
            <ul className="divide-y divide-outline-variant">
              {submissions.map((submission) => {
                const progress =
                  submission.max_total_marks > 0
                    ? Math.round((submission.final_total_marks / submission.max_total_marks) * 100)
                    : 0;
                return (
                  <li key={submission.id} className="flex flex-col gap-space-xs p-space-md">
                    <div className="flex items-center justify-between gap-space-sm">
                      <Link
                        to={submission.status === "ready_for_review" || submission.status === "reviewed" ? `/submissions/${submission.id}/evaluate` : `/submissions/${submission.id}`}
                        className="min-w-0 truncate  text-body-sm font-medium text-on-surface hover:text-secondary hover:underline"
                      >
                        {submission.student_name ?? "Unnamed candidate"}
                      </Link>
                      <StatusBadge tone={submissionTone(submission.status)} label={submissionLabel(submission.status)} dot />
                    </div>
                    <div className="flex items-center gap-space-sm font-mono text-label-sm text-outline">
                      <span>{submission.student_roll ?? "no roll"}</span>
                      <span>·</span>
                      <span>
                        {submission.processed_page_count}/{submission.page_count} pages
                      </span>
                    </div>
                    {isProcessing(submission.status) ? (
                      <ProgressBar
                        value={submission.page_count ? (submission.processed_page_count / submission.page_count) * 100 : 0}
                        tone="info"
                      />
                    ) : (
                      <div className="flex items-center gap-space-sm">
                        <ProgressBar value={progress} tone={submission.flagged_count ? "review" : "verified"} />
                        <span className="shrink-0 font-mono tnum text-label-sm text-on-surface-variant">
                          {submission.final_total_marks.toFixed(1)}/{submission.max_total_marks.toFixed(0)}
                        </span>
                      </div>
                    )}
                  </li>
                );
              })}
            </ul>
          )}
        </div>
        ) : null}
      </div>

      <QuestionFormModal
        open={questionModalOpen}
        onClose={() => {
          setQuestionModalOpen(false);
          setEditing(null);
        }}
        initial={editing}
        defaultNumber={exam.questions.length + 1}
        pending={saveQuestion.isPending}
        onSubmit={(values) => saveQuestion.mutate(values)}
      />

      <EditDetailsModal
        open={editDetailsOpen}
        exam={exam}
        pending={updateExam.isPending}
        onClose={() => setEditDetailsOpen(false)}
        onSubmit={(payload) => updateExam.mutate(payload)}
      />

      <UploadModal
        open={uploadOpen}
        onClose={() => setUploadOpen(false)}
        examId={exam.id}
        examTitle={exam.title}
        onUploaded={(created) => {
          void queryClient.invalidateQueries({ queryKey: ["submissions", { examId }] });
          void queryClient.invalidateQueries({ queryKey: ["exam-stats", examId] });
          notify(`Queued ${created.length} script${created.length === 1 ? "" : "s"} for processing`, {
            tone: "verified",
            detail: "Processing starts automatically in the background worker.",
          });
          if (created.length === 1) navigate(`/submissions/${created[0].id}`);
        }}
      />

      <Modal
        open={Boolean(deleteTarget)}
        onClose={() => setDeleteTarget(null)}
        title="Remove question"
        description="This also removes its marking criteria. Answers already evaluated against it are kept for audit."
        footer={
          <>
            <button type="button" className="btn-secondary px-space-md py-1.5  text-label-md" onClick={() => setDeleteTarget(null)}>
              Cancel
            </button>
            <button
              type="button"
              className="btn-destructive px-space-md py-1.5  text-label-md"
              onClick={() => deleteTarget && deleteQuestion.mutate(deleteTarget.id)}
              disabled={deleteQuestion.isPending}
            >
              {deleteQuestion.isPending ? <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" /> : null}
              Remove question
            </button>
          </>
        }
      />
    </PageContainer>
  );
}

function Metric({ label, value }: { label: string; value: number | string }) {
  return (
    <div className="flex flex-col p-space-md">
      <span className=" text-label-sm uppercase tracking-wider text-outline">{label}</span>
      <span className="mt-1 font-mono text-headline-lg font-semibold tnum text-primary">{value}</span>
    </div>
  );
}

function GovernanceStat({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex min-w-0 flex-col px-space-sm first:pl-0 last:pr-0">
      <span className=" text-label-sm uppercase tracking-wider text-outline">{label}</span>
      <span className="mt-0.5 truncate font-mono text-label-md text-on-surface" title={value}>
        {value}
      </span>
    </div>
  );
}

function EditDetailsModal({
  open,
  exam,
  pending,
  onClose,
  onSubmit,
}: {
  open: boolean;
  exam: Exam;
  pending: boolean;
  onClose: () => void;
  onSubmit: (payload: Parameters<typeof examApi.update>[1]) => void;
}) {
  const [form, setForm] = useState({
    title: exam.title,
    subject: exam.subject,
    subject_code: exam.subject_code ?? "",
    course: exam.course ?? "",
    academic_year: exam.academic_year ?? "",
    semester: exam.semester ?? "",
    exam_date: exam.exam_date ?? "",
    duration_minutes: exam.duration_minutes ? String(exam.duration_minutes) : "",
    instructions: exam.instructions ?? "",
    status: exam.status as ExamStatus,
  });

  const set = (key: keyof typeof form) => (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) =>
    setForm((prev) => ({ ...prev, [key]: e.target.value }));

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Edit examination"
      width="max-w-2xl"
      footer={
        <>
          <button type="button" className="btn-secondary px-space-md py-1.5  text-label-md" onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className="btn-primary px-space-md py-1.5  text-label-md"
            disabled={pending}
            onClick={() =>
              onSubmit({
                title: form.title.trim(),
                subject: form.subject.trim(),
                subject_code: form.subject_code.trim() || null,
                course: form.course.trim() || null,
                academic_year: form.academic_year.trim() || null,
                semester: form.semester.trim() || null,
                exam_date: form.exam_date || null,
                duration_minutes: form.duration_minutes ? Number(form.duration_minutes) : null,
                instructions: form.instructions.trim() || null,
                status: form.status,
              })
            }
          >
            {pending ? <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" /> : null}
            Save changes
          </button>
        </>
      }
    >
      <div className="grid grid-cols-2 gap-space-md">
        <label className="col-span-2 flex flex-col gap-1  text-label-md text-on-surface-variant">
          Title
          <input className="field" value={form.title} onChange={set("title")} />
        </label>
        <label className="flex flex-col gap-1  text-label-md text-on-surface-variant">
          Subject
          <input className="field" value={form.subject} onChange={set("subject")} />
        </label>
        <label className="flex flex-col gap-1  text-label-md text-on-surface-variant">
          Subject code
          <input className="field font-mono" value={form.subject_code} onChange={set("subject_code")} />
        </label>
        <label className="flex flex-col gap-1  text-label-md text-on-surface-variant">
          Course
          <input className="field" value={form.course} onChange={set("course")} />
        </label>
        <label className="flex flex-col gap-1  text-label-md text-on-surface-variant">
          Academic year
          <input className="field" value={form.academic_year} onChange={set("academic_year")} />
        </label>
        <label className="flex flex-col gap-1  text-label-md text-on-surface-variant">
          Semester
          <input className="field" value={form.semester} onChange={set("semester")} placeholder="Semester 2" />
        </label>
        <label className="flex flex-col gap-1  text-label-md text-on-surface-variant">
          Exam date
          <input type="date" className="field" value={form.exam_date} onChange={set("exam_date")} />
        </label>
        <label className="flex flex-col gap-1  text-label-md text-on-surface-variant">
          Duration (minutes)
          <input type="number" className="field font-mono" value={form.duration_minutes} onChange={set("duration_minutes")} />
        </label>
        <label className="flex flex-col gap-1  text-label-md text-on-surface-variant">
          Status
          <select className="field" value={form.status} onChange={set("status")}>
            <option value="draft">Draft</option>
            <option value="active">Active</option>
            <option value="archived">Archived</option>
          </select>
        </label>
        <label className="col-span-2 flex flex-col gap-1  text-label-md text-on-surface-variant">
          Instructions
          <textarea className="field" rows={2} value={form.instructions} onChange={set("instructions")} />
        </label>
      </div>
    </Modal>
  );
}
