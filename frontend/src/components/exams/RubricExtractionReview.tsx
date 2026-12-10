import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";

import { Modal } from "@/components/ui/Modal";
import { Icon } from "@/components/ui/Icon";
import { Spinner } from "@/components/ui/Spinner";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { useToast } from "@/components/ui/Toaster";
import { ApiError, batchApi, extractionApi } from "@/lib/api";
import {
  canApplyExtraction,
  canDeleteTestBatch,
  deleteConfirmationValid,
  deletableTestBatches,
  extractionProvenance,
  preflightBlocksApply,
  replacementErrorFrom,
  sourceMatchMeta,
} from "@/lib/extraction";
import { formatConfidence } from "@/lib/format";
import type {
  BatchReplacementInfo,
  RubricDraft,
  RubricExtraction,
  SourceReference,
} from "@/lib/types";

const QUESTION_TYPES = [
  "short_answer",
  "long_answer",
  "definition",
  "explanation",
  "numerical",
  "programming",
  "diagram",
  "essay",
  "other",
];

function SourceMatchBadge({ source }: { source: SourceReference }) {
  const meta = sourceMatchMeta(source.source_match, source.source_match_score);
  return (
    <span title={meta.detail}>
      <StatusBadge tone={meta.tone} label={meta.label} dot />
    </span>
  );
}

function errorMessage(error: unknown): string {
  if (error instanceof ApiError) return error.message;
  if (error instanceof Error) return error.message;
  return "Unexpected error.";
}

export function RubricExtractionReview({
  open,
  extraction,
  hasExistingQuestions,
  pending,
  applyError,
  onClearApplyError,
  onClose,
  onApply,
  onDiscard,
}: {
  open: boolean;
  extraction: RubricExtraction | null;
  hasExistingQuestions: boolean;
  pending: boolean;
  applyError?: unknown;
  onClearApplyError?: () => void;
  onClose: () => void;
  onApply: (
    draft: RubricDraft,
    options: { acceptWarnings: boolean; replaceExisting: boolean },
  ) => void;
  onDiscard: () => void;
}) {
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { notify } = useToast();
  const [draft, setDraft] = useState<RubricDraft | null>(extraction?.draft ?? null);
  const [acceptWarnings, setAcceptWarnings] = useState(false);
  const [replaceConfirmed, setReplaceConfirmed] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleteBatchId, setDeleteBatchId] = useState("");
  const [deleteConfirm, setDeleteConfirm] = useState("");
  const [deleteReason, setDeleteReason] = useState("");

  const examId = extraction?.exam_id ?? "";

  useEffect(() => {
    setDraft(extraction?.draft ?? null);
    setAcceptWarnings(false);
    setReplaceConfirmed(false);
    setDeleteOpen(false);
    setDeleteConfirm("");
    setDeleteReason("");
  }, [extraction?.id, extraction?.draft]);

  useEffect(() => {
    if (applyError) void preflightQuery.refetch();
    // Refetch only when the apply error changes; refetch is stable.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [applyError]);

  const preflightQuery = useQuery({
    queryKey: ["rubric-replacement-preflight", examId],
    queryFn: ({ signal }) => extractionApi.preflight(examId, signal),
    enabled: open && Boolean(examId),
  });
  const preflight = preflightQuery.data;
  const replacementBlocked = preflightBlocksApply(preflight);
  const deletableBatches = deletableTestBatches(preflight);
  const canDelete = canDeleteTestBatch(preflight);
  const structuredError = replacementErrorFrom(applyError);

  const cloneMutation = useMutation({
    mutationFn: async () => {
      if (!extraction || !draft) throw new Error("Extraction draft is not loaded.");
      await extractionApi.update(extraction.exam_id, extraction.id, draft);
      return extractionApi.applyToNewExam(extraction.exam_id, extraction.id);
    },
    onSuccess: (result) => {
      void queryClient.invalidateQueries({ queryKey: ["exams"] });
      void queryClient.invalidateQueries({ queryKey: ["extractions", examId] });
      notify("Draft applied to a new exam", {
        tone: "verified",
        detail: `${result.question_count} question(s), ${result.total_marks} marks. The new rubric is unlocked.`,
      });
      onClose();
      navigate(`/exams/${result.new_exam_id}`);
    },
    onError: (err) =>
      notify("Could not create the new exam", {
        tone: "critical",
        detail: errorMessage(err),
      }),
  });

  const deleteMutation = useMutation({
    mutationFn: (input: { batchId: string; confirm: string; reason?: string }) =>
      batchApi.deleteTestBatch(input.batchId, input.confirm, input.reason),
    onSuccess: (result) => {
      setDeleteOpen(false);
      setDeleteConfirm("");
      setDeleteReason("");
      onClearApplyError?.();
      void queryClient.invalidateQueries({
        queryKey: ["rubric-replacement-preflight", examId],
      });
      void queryClient.invalidateQueries({ queryKey: ["extractions", examId] });
      void queryClient.invalidateQueries({ queryKey: ["exam", examId] });
      void queryClient.invalidateQueries({ queryKey: ["exams"] });
      void queryClient.invalidateQueries({ queryKey: ["batches"] });
      notify(
        result.partial_failure
          ? "Batch deleted; storage cleanup incomplete"
          : "Test batch deleted",
        {
          tone: result.partial_failure ? "review" : "verified",
          detail: result.partial_failure
            ? `${result.object_delete_failures.length} storage object(s) could not be deleted. The database rows are gone; inspect storage manually.`
            : `${result.scripts_deleted} script(s) and ${result.submissions_deleted} submission(s) removed.`,
        },
      );
    },
    onError: (err) =>
      notify("Could not delete test batch", {
        tone: "critical",
        detail: errorMessage(err),
      }),
  });

  if (!extraction || !draft) return null;
  const validation = extraction.validation;
  const gate = canApplyExtraction({
    validation,
    acceptWarnings,
    hasExistingQuestions,
    replaceConfirmed,
  });
  const applyDisabled =
    !gate.enabled ||
    pending ||
    cloneMutation.isPending ||
    deleteMutation.isPending ||
    preflightQuery.isLoading ||
    !preflight ||
    replacementBlocked;
  const applyTitle = preflightQuery.isError
    ? "Could not verify attached scripts; retry the preflight."
    : !preflight
      ? "Checking attached scripts…"
      : replacementBlocked
        ? "Scripts are attached; use Apply to a new exam."
        : gate.reason ?? "Apply this draft and leave the rubric unlocked";

  const openDelete = () => {
    setDeleteBatchId(deletableBatches[0]?.id ?? "");
    setDeleteConfirm("");
    setDeleteReason("");
    setDeleteOpen(true);
  };
  const selectedDeleteBatch: BatchReplacementInfo | undefined =
    deletableBatches.find((batch) => batch.id === deleteBatchId) ??
    deletableBatches[0];
  const deleteConfirmed = deleteConfirmationValid(
    deleteConfirm,
    selectedDeleteBatch?.id,
  );

  const replacementActions = (
    <div className="mt-2 flex flex-wrap items-center gap-2">
      <button
        type="button"
        className="btn-primary px-space-md py-1.5 text-label-md"
        onClick={() => {
          onClearApplyError?.();
          cloneMutation.mutate();
        }}
        disabled={cloneMutation.isPending || deleteMutation.isPending}
      >
        {cloneMutation.isPending ? "Creating…" : "Apply to a new exam"}
      </button>
      <Link
        to={`/batches?exam=${examId}`}
        className="btn-secondary px-space-md py-1.5 text-label-md"
        onClick={onClose}
      >
        Go to batches
      </Link>
      {canDelete ? (
        <button
          type="button"
          className="rounded border border-critical-border px-space-md py-1.5 text-label-md text-critical-fg hover:bg-critical-bg"
          onClick={openDelete}
          disabled={deleteMutation.isPending}
        >
          Delete test batch
        </button>
      ) : null}
    </div>
  );

  const updateQuestion = (index: number, patch: Partial<RubricDraft["questions"][number]>) => {
    setDraft((current) => {
      if (!current) return current;
      const questions = current.questions.map((question, i) =>
        i === index ? { ...question, ...patch } : question,
      );
      return { ...current, questions };
    });
  };

  const updateCriterion = (
    questionIndex: number,
    criterionIndex: number,
    patch: Partial<RubricDraft["questions"][number]["criteria"][number]>,
  ) => {
    setDraft((current) => {
      if (!current) return current;
      const questions = current.questions.map((question, i) => {
        if (i !== questionIndex) return question;
        const criteria = question.criteria.map((criterion, ci) =>
          ci === criterionIndex ? { ...criterion, ...patch } : criterion,
        );
        return { ...question, criteria };
      });
      return { ...current, questions };
    });
  };

  const addCriterion = (questionIndex: number) => {
    setDraft((current) => {
      if (!current) return current;
      const questions = current.questions.map((question, i) =>
        i === questionIndex
          ? {
              ...question,
              criteria: [
                ...question.criteria,
                { description: "New criterion", max_marks: 0, source: null },
              ],
            }
          : question,
      );
      return { ...current, questions };
    });
  };

  const removeCriterion = (questionIndex: number, criterionIndex: number) => {
    setDraft((current) => {
      if (!current) return current;
      const questions = current.questions.map((question, i) =>
        i === questionIndex
          ? {
              ...question,
              criteria: question.criteria.filter((_, ci) => ci !== criterionIndex),
            }
          : question,
      );
      return { ...current, questions };
    });
  };

  const warnings = Array.from(
    new Set([...(extraction.warnings ?? []), ...(validation?.warnings ?? [])]),
  );

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Review extracted rubric"
      description="Nothing is applied or locked until you confirm. Source references and warnings are shown for every question."
      width="max-w-5xl"
      footer={
        <>
          <button
            type="button"
            className="btn-secondary px-space-md py-1.5 text-label-md"
            onClick={onDiscard}
            disabled={pending || cloneMutation.isPending || deleteMutation.isPending}
          >
            Discard draft
          </button>
          <button
            type="button"
            className="btn-primary px-space-md py-1.5 text-label-md"
            onClick={() =>
              onApply(draft, { acceptWarnings, replaceExisting: replaceConfirmed })
            }
            disabled={applyDisabled}
            title={applyTitle}
          >
            {pending ? <span className="mr-1 inline-block h-3 w-3 animate-spin rounded-full border-2 border-white/40 border-t-white" /> : null}
            Apply to exam
          </button>
        </>
      }
    >
      <div className="max-h-[70vh] overflow-y-auto pr-1">
        <div className="flex flex-wrap items-center gap-space-sm border-b border-outline-variant pb-space-sm">
          <StatusBadge tone="review" label={`${draft.questions.length} questions`} dot />
          {warnings.length > 0 ? (
            <StatusBadge tone="review" label={`${warnings.length} warning(s)`} dot />
          ) : null}
          <span className="font-mono text-label-sm text-outline">
            {validation?.computed_total_marks ?? 0} marks computed
          </span>
          <span className="font-mono text-label-sm text-outline">
            confidence {formatConfidence(extraction.confidence)}
          </span>
          <span className="font-mono text-label-sm text-outline">
            {extractionProvenance(extraction)}
          </span>
          <span className="font-mono text-label-sm text-outline">
            {extraction.provider ?? "—"} provider
          </span>
        </div>

        {preflightQuery.isLoading ? (
          <p className="mt-space-md flex items-center gap-2 text-body-sm text-on-surface-variant">
            <Spinner className="h-3.5 w-3.5" />
            Checking attached scripts…
          </p>
        ) : null}

        {preflightQuery.isError ? (
          <section className="mt-space-md rounded border border-critical-border bg-critical-bg p-space-sm text-critical-fg">
            <div className="flex items-center gap-1.5 text-label-md font-semibold">
              <Icon name="warning" className="text-[16px]" />
              Could not verify attached scripts
            </div>
            <p className="mt-1 text-body-sm">{errorMessage(preflightQuery.error)}</p>
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <button
                type="button"
                className="btn-secondary px-space-sm py-1 text-label-md"
                onClick={() => void preflightQuery.refetch()}
              >
                Retry
              </button>
              {replacementActions}
            </div>
          </section>
        ) : null}

        {replacementBlocked && preflight ? (
          <section className="mt-space-md rounded border border-critical-border bg-critical-bg p-space-sm text-critical-fg">
            <div className="flex items-center gap-1.5 text-label-md font-semibold">
              <Icon name="warning" className="text-[16px]" />
              Rubric replacement is blocked
            </div>
            <p className="mt-1 text-body-sm">
              {preflight.scripts_total > 0
                ? `This exam has ${preflight.scripts_total} script(s). Replacing the rubric would affect them, so the safe path is to apply the draft to a new exam.`
                : "The rubric cannot be replaced in place. Apply the draft to a new exam instead."}
            </p>
            {preflight.scripts_total > 0 ? (
              <div className="mt-2 grid grid-cols-3 gap-2 font-mono text-label-sm">
                <span>scripts {preflight.scripts_total}</span>
                <span>evaluations {preflight.scripts_with_evaluations}</span>
                <span>reviews {preflight.scripts_with_teacher_reviews}</span>
              </div>
            ) : null}
            <ul className="mt-2 list-disc space-y-0.5 pl-5 text-body-sm">
              {preflight.blockers.map((blocker) => (
                <li key={blocker.code}>{blocker.message}</li>
              ))}
            </ul>
            {replacementActions}
          </section>
        ) : null}

        {structuredError ? (
          <section className="mt-space-md rounded border border-critical-border bg-critical-bg p-space-sm text-critical-fg">
            <div className="flex items-center gap-1.5 text-label-md font-semibold">
              <Icon name="warning" className="text-[16px]" />
              Apply was refused
            </div>
            <p className="mt-1 text-body-sm">{structuredError.message}</p>
            {structuredError.scripts_total != null ? (
              <p className="mt-1 font-mono text-label-sm">
                scripts {structuredError.scripts_total} · evaluations{" "}
                {structuredError.scripts_with_evaluations ?? 0} · reviews{" "}
                {structuredError.scripts_with_teacher_reviews ?? 0}
              </p>
            ) : null}
            {replacementActions}
          </section>
        ) : null}

        {applyError && !structuredError ? (
          <section className="mt-space-md rounded border border-critical-border bg-critical-bg p-space-sm text-critical-fg">
            <div className="flex items-center gap-1.5 text-label-md font-semibold">
              <Icon name="warning" className="text-[16px]" />
              Could not apply this draft
            </div>
            <p className="mt-1 text-body-sm">{errorMessage(applyError)}</p>
          </section>
        ) : null}

        {deleteOpen && selectedDeleteBatch ? (
          <section className="mt-space-md rounded border border-critical-border bg-surface-container-low p-space-sm">
            <div className="text-label-md font-semibold text-critical-fg">
              Delete test batch
            </div>
            <p className="mt-1 text-body-sm text-on-surface-variant">
              This permanently removes the batch, its scripts, pages, OCR rows,
              answers and evaluations. It is only for disposable test batches.
            </p>
            {deletableBatches.length > 1 ? (
              <label className="mt-2 flex flex-col gap-1 text-label-sm text-on-surface-variant">
                Batch
                <select
                  className="field text-body-sm"
                  value={deleteBatchId}
                  onChange={(e) => setDeleteBatchId(e.target.value)}
                >
                  {deletableBatches.map((batch) => (
                    <option key={batch.id} value={batch.id}>
                      {batch.name} · {batch.scripts_total} script(s)
                    </option>
                  ))}
                </select>
              </label>
            ) : (
              <p className="mt-2 font-mono text-label-sm text-on-surface-variant">
                {selectedDeleteBatch.name} · {selectedDeleteBatch.scripts_total} script(s)
              </p>
            )}
            <label className="mt-2 flex flex-col gap-1 text-label-sm text-on-surface-variant">
              Type DELETE or the batch id to confirm
              <input
                className="field font-mono text-body-sm"
                value={deleteConfirm}
                onChange={(e) => setDeleteConfirm(e.target.value)}
                placeholder={selectedDeleteBatch.id}
              />
            </label>
            <label className="mt-2 flex flex-col gap-1 text-label-sm text-on-surface-variant">
              Reason (optional)
              <input
                className="field text-body-sm"
                value={deleteReason}
                onChange={(e) => setDeleteReason(e.target.value)}
                placeholder="Disposable test batch"
              />
            </label>
            <div className="mt-2 flex flex-wrap gap-2">
              <button
                type="button"
                className="rounded border border-critical-border bg-critical-bg px-space-md py-1.5 text-label-md font-semibold text-critical-fg disabled:opacity-50"
                disabled={!deleteConfirmed || deleteMutation.isPending}
                onClick={() =>
                  deleteMutation.mutate({
                    batchId: selectedDeleteBatch.id,
                    confirm: deleteConfirm.trim(),
                    reason: deleteReason.trim() || undefined,
                  })
                }
              >
                {deleteMutation.isPending ? "Deleting…" : "Delete batch permanently"}
              </button>
              <button
                type="button"
                className="btn-secondary px-space-md py-1.5 text-label-md"
                onClick={() => setDeleteOpen(false)}
                disabled={deleteMutation.isPending}
              >
                Cancel
              </button>
            </div>
          </section>
        ) : null}

        {warnings.length > 0 ? (
          <section className="mt-space-md rounded border border-review-border bg-review-bg p-space-sm text-review-fg">
            <div className="flex items-center gap-1.5 text-label-md font-semibold">
              <Icon name="warning" className="text-[16px]" />
              Review these warnings before applying
            </div>
            <ul className="mt-1 list-disc space-y-0.5 pl-5 text-body-sm">
              {warnings.map((warning) => (
                <li key={warning}>{warning}</li>
              ))}
            </ul>
          </section>
        ) : null}

        {draft.selection_rules.length > 0 ? (
          <section className="mt-space-md rounded border border-review-border bg-review-bg p-space-sm text-review-fg">
            <div className="text-label-md font-semibold">Choice rules preserved</div>
            <ul className="mt-1 space-y-0.5 text-body-sm">
              {draft.selection_rules.map((rule) => (
                <li key={`${rule.group}-${rule.choose}-${rule.of}`}>
                  Group {rule.group}: choose {rule.choose} of {rule.of}
                  {rule.marks != null ? ` (${rule.marks} marks)` : ""}
                </li>
              ))}
            </ul>
          </section>
        ) : null}

        <div className="mt-space-md flex flex-col gap-space-md">
          {draft.questions.map((question, questionIndex) => (
            <article key={`${question.number}-${questionIndex}`} className="rounded border border-outline-variant p-space-sm">
              <div className="flex flex-wrap items-start justify-between gap-space-sm">
                <div className="flex items-center gap-space-sm">
                  <input
                    aria-label={`Question ${questionIndex + 1} number`}
                    className="field w-20 font-mono text-label-md"
                    value={question.number}
                    onChange={(e) => updateQuestion(questionIndex, { number: e.target.value })}
                  />
                  <select
                    aria-label={`Question ${questionIndex + 1} type`}
                    className="field w-44 text-body-sm"
                    value={question.question_type}
                    onChange={(e) => updateQuestion(questionIndex, { question_type: e.target.value })}
                  >
                    {QUESTION_TYPES.map((type) => (
                      <option key={type} value={type}>
                        {type.replace(/_/g, " ")}
                      </option>
                    ))}
                  </select>
                  <input
                    aria-label={`Question ${questionIndex + 1} max marks`}
                    type="number"
                    min={0}
                    step={0.5}
                    className="field w-24 font-mono text-label-md"
                    value={question.max_marks}
                    onChange={(e) => updateQuestion(questionIndex, { max_marks: Number(e.target.value) })}
                  />
                </div>
                <span className="font-mono text-[10px] text-outline">
                  confidence {formatConfidence(question.confidence)} · source {question.source.document} p.{question.source.page}
                </span>
              </div>
              <textarea
                aria-label={`Question ${questionIndex + 1} text`}
                className="field mt-space-sm min-h-[4rem] text-body-sm"
                value={question.text}
                onChange={(e) => updateQuestion(questionIndex, { text: e.target.value })}
              />
              <div className="mt-space-sm grid gap-space-sm md:grid-cols-2">
                <label className="flex flex-col gap-1 text-label-sm text-on-surface-variant">
                  Expected answer
                  <textarea
                    className="field min-h-[4rem] text-body-sm"
                    value={question.expected_answer ?? ""}
                    onChange={(e) => updateQuestion(questionIndex, { expected_answer: e.target.value || null })}
                  />
                </label>
                <label className="flex flex-col gap-1 text-label-sm text-on-surface-variant">
                  Keywords (comma separated)
                  <input
                    className="field text-body-sm"
                    value={question.keywords.join(", ")}
                    onChange={(e) =>
                      updateQuestion(questionIndex, {
                        keywords: e.target.value.split(",").map((v) => v.trim()).filter(Boolean),
                      })
                    }
                  />
                </label>
              </div>
              <div className="mt-space-sm flex flex-wrap items-start gap-2 border-l-2 border-outline-variant pl-2">
                <p className="min-w-[12rem] flex-1 font-reading text-label-sm text-on-surface-variant">
                  Source excerpt: “{question.source.excerpt}”
                </p>
                <SourceMatchBadge source={question.source} />
              </div>
              {question.warnings.length > 0 ? (
                <p className="mt-1 text-label-sm text-review-fg">{question.warnings.join(" · ")}</p>
              ) : null}

              <div className="mt-space-sm border-t border-outline-variant pt-space-sm">
                <div className="flex items-center justify-between gap-space-sm">
                  <span className="label-overline">Marking criteria</span>
                  <button
                    type="button"
                    className="text-label-sm text-secondary hover:underline"
                    onClick={() => addCriterion(questionIndex)}
                  >
                    Add criterion
                  </button>
                </div>
                {question.criteria.length === 0 ? (
                  <p className="mt-1 text-body-sm text-review-fg">
                    No criterion-level split was found. Add criteria manually before locking.
                  </p>
                ) : (
                  <div className="mt-1 flex flex-col gap-1">
                    {question.criteria.map((criterion, criterionIndex) => (
                      <div key={criterionIndex} className="flex flex-wrap items-start gap-2">
                        <input
                          aria-label={`Criterion ${criterionIndex + 1} description`}
                          className="field min-w-[12rem] flex-1 text-body-sm"
                          value={criterion.description}
                          onChange={(e) =>
                            updateCriterion(questionIndex, criterionIndex, {
                              description: e.target.value,
                            })
                          }
                        />
                        <input
                          aria-label={`Criterion ${criterionIndex + 1} marks`}
                          type="number"
                          min={0}
                          step={0.5}
                          className="field w-20 font-mono text-label-sm"
                          value={criterion.max_marks}
                          onChange={(e) =>
                            updateCriterion(questionIndex, criterionIndex, {
                              max_marks: Number(e.target.value),
                            })
                          }
                        />
                        <button
                          type="button"
                          aria-label="Remove criterion"
                          className="rounded border border-outline-variant px-2 py-1 text-critical-fg"
                          onClick={() => removeCriterion(questionIndex, criterionIndex)}
                        >
                          <Icon name="close" className="text-[14px]" />
                        </button>
                        <div className="flex w-full flex-wrap items-start gap-1 font-mono text-[10px] text-outline">
                          <span className="min-w-[10rem] flex-1">
                            {criterion.source
                              ? `source ${criterion.source.document} p.${criterion.source.page}: “${criterion.source.excerpt}”`
                              : "no criterion source reference"}
                          </span>
                          {criterion.source ? (
                            <SourceMatchBadge source={criterion.source} />
                          ) : null}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            </article>
          ))}
        </div>

        <div className="mt-space-md flex flex-col gap-space-sm rounded border border-outline-variant p-space-sm">
          {validation?.requires_override ? (
            <label className="flex items-start gap-2 text-body-sm text-on-surface">
              <input
                type="checkbox"
                className="mt-0.5 h-4 w-4 accent-secondary"
                checked={acceptWarnings}
                onChange={(e) => setAcceptWarnings(e.target.checked)}
              />
              I reviewed the warnings above and want to apply this draft anyway.
            </label>
          ) : null}
          {hasExistingQuestions ? (
            <label className="flex items-start gap-2 text-body-sm text-on-surface">
              <input
                type="checkbox"
                className="mt-0.5 h-4 w-4 accent-critical"
                checked={replaceConfirmed}
                onChange={(e) => setReplaceConfirmed(e.target.checked)}
              />
              Replace the existing draft questions. The previous draft is kept in rubric history.
            </label>
          ) : null}
          <p className="text-label-sm text-outline">
            Applying never locks the rubric. Review the questions and use the existing Lock rubric action when ready.
          </p>
        </div>
      </div>
    </Modal>
  );
}
